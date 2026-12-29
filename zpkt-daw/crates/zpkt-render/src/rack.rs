//! The renderer's own Drum Rack: each pad's sample, through the pad's devices and its fader (`zpkt.daw.drumrack`).
//!
//! A pad may have more, where `zpkt_project::near` made the rack: an instrument of ours (`player`), keys and velocities
//! that it is for, a place between the sides, a choke group. A pad with `takes` is a return chain: it hears the pads
//! before it, as much of each as it says.

use std::any::Any;
use std::collections::HashMap;
use std::path::Path;
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::SystemTime;

use zpkt_base::project::{get, list, number, text, yes};
use zpkt_base::{Error, Result, Value, audio};
use zpkt_dsp::Stereo;
use zpkt_dsp::envelope::{Clock, MixerMoves, mixer_gains};
use zpkt_dsp::near::{self, Player};
use zpkt_dsp::simpler::{Hit, Simpler};
use zpkt_host::hosted::{self, Hosted, Play, load_device};
use zpkt_host::model::Note;
use zpkt_host::plugin::Plugin;

use crate::Sound;

/// A pad's devices, open.
pub struct Pad {
    pub devices: Vec<Box<dyn Hosted>>,
    pub rack: Option<Vec<Pad>>,
    /// It is a return chain of the rack.
    pub returns: bool,
}

impl Pad {
    fn all(&mut self) -> Vec<&mut Box<dyn Hosted>> {
        let mut out: Vec<_> = self.devices.iter_mut().collect();
        out.extend(self.rack.iter_mut().flatten().flat_map(Pad::all));
        out
    }
}

/// What a pad's sample made of the frames before, for when the same notes are asked for a little further.
#[derive(Clone, Default)]
pub struct Held {
    made: Stereo,
    done: usize,
    inside: Vec<Held>,
}

/// A Drum Rack that is open.
pub struct Rack {
    name: String,
    rate: u32,
    pub settings: Value,
    pub pads: Vec<Pad>,
}

/// Opens one, for `zpkt_host`.
pub fn open(device: &Value, blobs: &Path, rate: u32) -> Result<Box<dyn Hosted>> {
    open_with(device, rate, &|inner| load_device(inner, blobs, rate, &open))
}

/// `load`: how each device on a pad is opened. `hosted::open_chain` makes them ready.
pub fn open_with(
    device: &Value,
    rate: u32,
    load: &dyn Fn(&Value) -> Result<Box<dyn Hosted>>,
) -> Result<Box<dyn Hosted>> {
    let settings = get(device, "rack").clone();
    let pads = open_pads(&settings, load)?;
    Ok(Box::new(Rack { name: text(device, "name").to_owned(), rate, settings, pads }))
}

/// Every pad's devices loaded, pad by pad.
fn open_pads(settings: &Value, load: &dyn Fn(&Value) -> Result<Box<dyn Hosted>>) -> Result<Vec<Pad>> {
    let open_pad = |pad: &Value| {
        let devices = list(pad, "devices").iter().map(load).collect::<Result<Vec<_>>>()?;
        let rack = if yes(pad, "rack") { Some(open_pads(get(pad, "rack"), load)?) } else { None };
        Ok(Pad { devices, rack, returns: yes(pad, "takes") })
    };
    list(settings, "pads").iter().map(open_pad).collect()
}

/// A sample on both sides, and its rate.
type Sample = Arc<(Stereo, u32)>;

/// A sample on both sides, read once in this process, and again when the file has changed.
fn sample(file: &str) -> Result<Sample> {
    type Read = HashMap<String, (Option<(SystemTime, u64)>, Sample)>;
    static READ: LazyLock<Mutex<Read>> = LazyLock::new(Mutex::default);
    let is = std::fs::metadata(file).ok().and_then(|is| Some((is.modified().ok()?, is.len())));
    if let Some((was, known)) = READ.lock().unwrap_or_else(PoisonError::into_inner).get(file)
        && *was == is
    {
        return Ok(known.clone());
    }
    let (mut sides, info) = audio::read_f64(Path::new(file), 0, usize::MAX)?;
    sides.truncate(2);
    let right = if sides.len() > 1 { sides.pop() } else { None };
    let left = sides.pop().unwrap_or_default();
    let right = right.unwrap_or_else(|| left.clone());
    let read = Arc::new(([left, right], info.rate));
    READ.lock().unwrap_or_else(PoisonError::into_inner).insert(file.to_owned(), (is, read.clone()));
    Ok(read)
}

fn silence(frames: usize) -> Stereo {
    [vec![0.0; frames], vec![0.0; frames]]
}

/// The pad's sample at every note.
fn simpler(settings: &Value, notes: &[Note], play: &Play, frames: usize, gone: f64, rate: u32) -> Result<Stereo> {
    let read = sample(text(settings, "file"))?;
    let player: Simpler = serde_json::from_value(settings.clone())?;
    let per_beat = 60.0 / play.tempo * f64::from(rate);
    let mut hits: Vec<Hit> = notes
        .iter()
        .map(|[pitch, start, _, velocity]| Hit { at: (start - gone) * per_beat, pitch: *pitch, velocity: *velocity })
        .collect();
    let (whole, its_rate) = (&read.0, f64::from(read.1));
    Ok(player.play([&whole[0], &whole[1]], its_rate, &mut hits, frames, f64::from(rate)))
}

/// An instrument of ours, at every note. `cuts`: the beats at which a pad of the same choke group is hit.
#[allow(clippy::too_many_arguments)]
fn player(
    settings: &Value,
    notes: &[Note],
    cuts: &[f64],
    play: &Play,
    frames: usize,
    gone: f64,
    rate: u32,
) -> Result<Stereo> {
    let per_beat = 60.0 / play.tempo * f64::from(rate);
    let frame = |beat: f64| (beat - gone) * per_beat;
    let hits: Vec<near::sampler::Hit> = notes
        .iter()
        .map(|[pitch, start, long, velocity]| near::sampler::Hit {
            at: frame(*start),
            long: long * per_beat,
            pitch: *pitch,
            velocity: *velocity,
            cut: cuts.get(cuts.partition_point(|cut| *cut <= *start)).map(|cut| frame(*cut)),
        })
        .collect();
    match serde_json::from_value(settings.clone())? {
        Player::Sampler(sampler) => {
            let read = sampler.zones.iter().map(|zone| sample(&zone.file)).collect::<Result<Vec<_>>>()?;
            let samples: Vec<(&Stereo, f64)> = read.iter().map(|read| (&read.0, f64::from(read.1))).collect();
            Ok(sampler.play(&samples, &hits, frames, f64::from(rate)))
        }
        Player::Wavetable(wavetable) => Ok(wavetable.play(&hits, frames, f64::from(rate))),
    }
}

/// The notes that a pad hears, as it plays them.
fn heard(pad: &Value, notes: &[Note]) -> Vec<Note> {
    let within = |key: &str, value: f64| match list(pad, key) {
        [low, high] => (low.as_f64().unwrap_or(0.0)..=high.as_f64().unwrap_or(127.0)).contains(&value),
        _ => true,
    };
    let mine = notes.iter().filter(|note| within("keys", note[0]) && within("velocities", note[3].round()));
    match get(pad, "note").as_f64() {
        None => mine.copied().collect(),
        Some(one) => {
            let mine = mine.filter(|played| played[0] == one);
            mine.map(|[_, start, long, velocity]| [number(pad, "plays"), *start, *long, *velocity]).collect()
        }
    }
}

/// The rack's sound for these notes from frame `since` on: every pad that hears one, summed. The pads run at once.
pub fn render(
    settings: &Value,
    pads: &mut [Pad],
    play: &Play,
    rate: u32,
    since: usize,
    held: &mut Vec<Held>,
) -> Result<Stereo> {
    held.resize(pads.len(), Held::default());
    let rows = list(settings, "pads");
    let returns = rows.iter().any(|pad| yes(pad, "takes"));
    let from = if returns { 0 } else { since }; // a return's devices are given the whole of what they hear
    let made: Vec<Result<Option<Stereo>>> = std::thread::scope(|threads| {
        let all: Vec<_> = rows
            .iter()
            .zip(&mut *pads)
            .zip(held.iter_mut())
            .map(|((pad, open), held)| {
                let notes = if yes(pad, "takes") { Vec::new() } else { heard(pad, play.notes) };
                let group = get(pad, "choke").as_i64();
                let others = rows.iter().filter(|other| group.is_some() && get(other, "choke").as_i64() == group);
                let others = others.filter(|other| !std::ptr::eq(*other, pad));
                let mut cuts: Vec<f64> =
                    others.flat_map(|other| heard(other, play.notes)).map(|note| note[1]).collect();
                cuts.sort_by(f64::total_cmp);
                (!notes.is_empty())
                    .then(|| threads.spawn(move || pad_sound(pad, open, &notes, &cuts, play, rate, from, held)))
            })
            .collect();
        let ended = |pad: std::thread::ScopedJoinHandle<Result<Stereo>>| {
            pad.join().unwrap_or_else(|_| Err(Error::from("a pad of a Drum Rack failed"))).map(Some)
        };
        all.into_iter().map(|pad| pad.map_or(Ok(None), ended)).collect()
    });
    let made = if returns { with_returns(rows, pads, made, play, rate, since)? } else { made };
    let mut out = silence(play.frames - since);
    for sound in made {
        // Summed in the pads' own order, whichever was done first.
        for (out, side) in out.iter_mut().zip(sound?.into_iter().flatten()) {
            out.iter_mut().zip(side).for_each(|(out, sample)| *out += sample);
        }
    }
    Ok(out)
}

/// The return chains too, each after the pads that it hears. `made` has the pads from the first frame on.
fn with_returns(
    rows: &[Value],
    pads: &mut [Pad],
    made: Vec<Result<Option<Stereo>>>,
    play: &Play,
    rate: u32,
    since: usize,
) -> Result<Vec<Result<Option<Stereo>>>> {
    let mut made = made.into_iter().collect::<Result<Vec<_>>>()?;
    for (at, (pad, open)) in rows.iter().zip(pads).enumerate().filter(|(_, (pad, _))| yes(pad, "takes")) {
        let mut sound = silence(play.frames);
        for (by, from) in list(pad, "takes").iter().zip(&made) {
            let (by, Some(from)) = (by.as_f64().unwrap_or(0.0), from) else { continue };
            for (sum, side) in sound.iter_mut().zip(from) {
                sum.iter_mut().zip(side).for_each(|(sum, sample)| *sum += sample * by);
            }
        }
        let sound = through(pad, open, sound, play, rate)?;
        made[at] = Some(faded(pad, sound, play, rate, 0)?);
    }
    let cut = |sound: Stereo| sound.map(|side| side[since..].to_vec());
    Ok(made.into_iter().map(|sound| Ok(sound.map(cut))).collect())
}

/// A sound through the pad's devices.
fn through(pad: &Value, open: &mut Pad, mut sound: Stereo, play: &Play, rate: u32) -> Result<Stereo> {
    for (device, fx) in list(pad, "devices").iter().zip(&mut open.devices) {
        let fed: Sound = sound.map(|side| side.into_iter().map(|sample| sample as f32).collect());
        let made = hosted::play(fx, device, Some(&fed), rate, &Play { notes: &[], ..*play })?;
        sound = made.map(|side| side.into_iter().map(f64::from).collect());
    }
    Ok(sound)
}

/// Behind the pad's own fader and switch, from a frame on.
fn faded(pad: &Value, sound: Stereo, play: &Play, rate: u32, since: usize) -> Result<Stereo> {
    let (frames, volume, pan) = (play.frames, number(pad, "volume"), number(pad, "pan"));
    if yes(pad, "switch") {
        // The pad's own switch with an envelope: faded as a track's is.
        let moves = MixerMoves { on: serde_json::from_value(get(pad, "switch").clone())?, ..MixerMoves::default() };
        let clock = Clock { rate: f64::from(rate), tempo: play.tempo, start_beat: play.start_beat };
        let gains = mixer_gains(&moves, volume, pan, frames, clock);
        let sides = sound.iter().zip(&gains);
        let mut out = sides.map(|(side, gain)| side[since..].iter().zip(&gain[since..]).map(|(a, b)| a * b).collect());
        return Ok([out.next().unwrap_or_default(), out.next().unwrap_or_default()]);
    }
    let mut gains = [volume; 2];
    if pan != 0.0 {
        let (left, right) = crate::clips::pan_gains(pan);
        gains = [volume * left, volume * right];
    }
    let mut sides =
        sound.iter().zip(gains).map(|(side, gain)| side[since..].iter().map(|sample| sample * gain).collect());
    Ok([sides.next().unwrap_or_default(), sides.next().unwrap_or_default()])
}

#[allow(clippy::too_many_arguments)]
fn pad_sound(
    pad: &Value,
    open: &mut Pad,
    notes: &[Note],
    cuts: &[f64],
    play: &Play,
    rate: u32,
    since: usize,
    held: &mut Held,
) -> Result<Stereo> {
    let frames = play.frames;
    let sound = if let Some(rack) = &mut open.rack {
        render(get(pad, "rack"), rack, &Play { notes, ..*play }, rate, 0, &mut held.inside)?
    } else {
        if held.made[0].len() < frames {
            let room = frames.max(2 * held.done);
            for side in &mut held.made {
                side.truncate(held.done);
                side.resize(room, 0.0);
            }
        }
        if held.done < frames {
            let gone = held.done as f64 / f64::from(rate) * play.tempo / 60.0;
            let new = if yes(pad, "player") {
                player(get(pad, "player"), notes, cuts, play, frames - held.done, gone, rate)?
            } else {
                simpler(get(pad, "simpler"), notes, play, frames - held.done, gone, rate)?
            };
            for (side, new) in held.made.iter_mut().zip(new) {
                side[held.done..frames].copy_from_slice(&new);
            }
            if near::stopped() {
                return Err("stopped".into());
            }
            held.done = frames;
        }
        held.made.each_ref().map(|side| side[..frames].to_vec())
    };
    let sound = through(pad, open, sound, play, rate)?;
    faded(pad, sound, play, rate, since)
}

impl Rack {
    /// The same as `run` from frame `since` on. What was played before is in `held`, for the next time.
    pub fn onward(&mut self, since: usize, held: &mut Vec<Held>, play: &Play) -> Result<Sound> {
        let made = render(&self.settings, &mut self.pads, play, self.rate, since, held)?;
        Ok(made.map(|side| side.into_iter().map(|sample| sample as f32).collect()))
    }
}

impl Hosted for Rack {
    fn name(&self) -> &str {
        &self.name
    }

    fn is_instrument(&self) -> bool {
        true
    }

    fn run(&mut self, _audio: Option<&Sound>, play: &Play) -> Result<Sound> {
        self.onward(0, &mut Vec::new(), play)
    }

    fn plugins(&mut self) -> Vec<&mut Plugin> {
        self.pads.iter_mut().flat_map(Pad::all).flat_map(|fx| fx.plugins()).collect()
    }

    fn inner(&mut self) -> Vec<&mut Box<dyn Hosted>> {
        self.pads.iter_mut().flat_map(Pad::all).collect()
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }
}
