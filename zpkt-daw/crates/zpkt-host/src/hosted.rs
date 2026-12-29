//! One way to open a project's device with its saved state and run it.
//!
//! Every `run` answers audio as long as it was asked for, with the plug-in's own reported delay taken out, as Live's
//! delay compensation does. Opening is its own step (`open_chain`), so it can be done before there is sound to run on.
//! Drum Racks are made elsewhere: who opens a chain says how (`Racks`).

use std::any::Any;
use std::path::Path;

use zpkt_base::json::{Map, Value, json};
use zpkt_base::project::{get, list, number, text, yes};
use zpkt_base::{Error, Result, audio};
use zpkt_dsp::device::Device as Settings;
use zpkt_dsp::envelope;

use crate::model::{Change, Note, Sound, no, seen, silence};
use crate::plugin::{Clock, Plugin, heard, settle, sides};
use crate::steps::{self, PARAM_AHEAD, PARAM_BLOCK, short_first};

/// The stage that a device is run on.
#[derive(Clone, Copy, Debug)]
pub struct Play<'a> {
    pub frames: usize,
    pub tempo: f64,
    pub start_beat: f64,
    pub notes: &'a [Note],
    /// The song's sample position of the first frame.
    pub song_frame: i64,
}

impl<'a> Play<'a> {
    pub fn new(frames: usize, tempo: f64, start_beat: f64, notes: &'a [Note]) -> Play<'a> {
        Play { frames, tempo, start_beat, notes, song_frame: 0 }
    }
}

/// A device that is open.
pub trait Hosted: Send {
    fn name(&self) -> &str;

    fn is_instrument(&self) -> bool {
        false
    }

    /// What it holds the sound back by, in samples (taken out of what `run` answers).
    fn delay(&self) -> usize {
        0
    }

    /// How late the sound reaches it: the delay of the plug-ins before it in its chain (`steps::param_steps`).
    fn set_lag(&mut self, _lag: usize) {}

    fn run(&mut self, audio: Option<&Sound>, play: &Play) -> Result<Sound>;

    /// More about the last `run`, for the render's record.
    fn did(&mut self) -> Map<String, Value> {
        let inside: Vec<Value> = self
            .inner()
            .into_iter()
            .filter_map(|fx| {
                let did = fx.did();
                (!did.is_empty())
                    .then(|| Map::from_iter([("name".to_owned(), fx.name().into())]).into_iter().chain(did).collect())
            })
            .collect();
        if inside.is_empty() { Map::new() } else { Map::from_iter([("inside".to_owned(), inside.into())]) }
    }

    /// The plug-ins it holds that are loaded and not yet run warm (`settle`).
    fn plugins(&mut self) -> Vec<&mut Plugin> {
        Vec::new()
    }

    /// The devices inside this one (a rack's, a row of chains').
    fn inner(&mut self) -> Vec<&mut Box<dyn Hosted>> {
        Vec::new()
    }

    fn as_any(&mut self) -> &mut dyn Any;
}

/// Who opens a Drum Rack.
pub type Racks<'a> = &'a (dyn Fn(&Value, &Path, u32) -> Result<Box<dyn Hosted>> + Sync);

/// Nobody does.
pub fn no_racks(device: &Value, _blobs: &Path, _rate: u32) -> Result<Box<dyn Hosted>> {
    no(format!("{} is a {} device: the renderer does not host it", text(device, "name"), text(device, "kind")))
}

/// A plug-in open in this process.
pub struct Open {
    pub plug: Plugin,
    pub lag: usize,
}

impl Hosted for Open {
    fn name(&self) -> &str {
        &self.plug.name
    }

    fn is_instrument(&self) -> bool {
        self.plug.is_instrument
    }

    fn delay(&self) -> usize {
        self.plug.delay
    }

    fn set_lag(&mut self, lag: usize) {
        self.lag = lag;
    }

    fn run(&mut self, audio: Option<&Sound>, play: &Play) -> Result<Sound> {
        let (plug, lag) = (&mut self.plug, self.lag);
        // Some plug-ins know their delay only once they have been run.
        let delay = if plug.is_vst3() { plug.latency() } else { plug.delay };
        let total = play.frames + delay;
        let fed = audio.map(|audio| seen(audio, 0, total));
        let changes = steps::param_changes(&plug.moves, total, plug.rate, play.tempo, play.start_beat, lag);
        let begins = changes.partition_point(|change| change.0 <= 0);
        let first: Vec<Change> = changes[..begins]
            .iter()
            .map(|change| ((steps::LEAD_FRAMES - PARAM_AHEAD) as i64, change.1, change.2))
            .collect();
        lead_in(plug, play.tempo, play.start_beat, &first)?;
        let events = steps::events(play.notes, play.tempo, plug.rate);
        let mut out = silence(total);
        let clock = Clock { first_frame: play.song_frame, ..Clock::new(play.tempo, play.start_beat) };
        let short = if changes.is_empty() { 0 } else { short_first(lag % PARAM_BLOCK) };
        // SAFETY: both are `total` long.
        unsafe {
            let fed = fed.as_ref().map(heard);
            plug.span(fed, sides(&mut out), (0, total), &events, &changes[begins..], short, clock)?;
        }
        if fed.is_some() {
            steps::live_silence(&mut out);
        }
        out.iter_mut().for_each(|side| {
            side.drain(..delay);
        });
        Ok(out)
    }

    fn plugins(&mut self) -> Vec<&mut Plugin> {
        vec![&mut self.plug]
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }
}

/// The silence Live runs a plug-in on before a render's first sample, at this beat. In it the plug-in is told `values`.
pub fn lead_in(plug: &mut Plugin, tempo: f64, start_beat: f64, values: &[Change]) -> Result<()> {
    let (lead, beat) = steps::lead_in(tempo, start_beat, plug.rate);
    let mut out = silence(lead);
    // SAFETY: `out` is that long.
    unsafe { plug.span(None, sides(&mut out), (0, lead), &[], values, 0, Clock::new(tempo, beat)) }
}

/// Chains side by side: each is fed the same sound and their outputs are summed, as an Audio Effect Rack of Live's
/// does it. The chains run at once, a thread each.
pub struct Parallel {
    name: String,
    pub chains: Vec<Vec<Box<dyn Hosted>>>,
}

impl Parallel {
    /// `load`: how each device inside of it is opened.
    pub fn load(device: &Value, load: &dyn Fn(&Value) -> Result<Box<dyn Hosted>>) -> Result<Parallel> {
        let chain = |chain: &Value| chain.as_array().into_iter().flatten().map(load).collect::<Result<Vec<_>>>();
        let chains = list(device, "parallel").iter().map(chain).collect::<Result<Vec<_>>>()?;
        Ok(Parallel { name: text(device, "name").to_owned(), chains })
    }
}

impl Hosted for Parallel {
    fn name(&self) -> &str {
        &self.name
    }

    fn run(&mut self, audio: Option<&Sound>, play: &Play) -> Result<Sound> {
        let fed = audio.map_or_else(|| silence(play.frames), |audio| seen(audio, 0, play.frames));
        let play = Play { notes: &[], ..*play };
        let one = |chain: &mut Vec<Box<dyn Hosted>>| -> Result<Sound> {
            let mut sound = fed.clone();
            for fx in chain {
                sound = fx.run(Some(&sound), &play)?;
            }
            Ok(sound)
        };
        let made: Vec<Result<Sound>> = if let [chain] = self.chains.as_mut_slice() {
            vec![one(chain)]
        } else {
            std::thread::scope(|scope| {
                let one = &one;
                let all: Vec<_> = self.chains.iter_mut().map(|chain| scope.spawn(move || one(chain))).collect();
                all.into_iter().map(|made| made.join().unwrap_or_else(|_| no("a chain of a rack failed"))).collect()
            })
        };
        let mut out = silence(play.frames);
        for sound in made {
            for (sum, side) in out.iter_mut().zip(sound?) {
                sum.iter_mut().zip(side).for_each(|(sum, sample)| *sum += sample);
            }
        }
        Ok(out)
    }

    fn plugins(&mut self) -> Vec<&mut Plugin> {
        self.chains.iter_mut().flatten().flat_map(|fx| fx.plugins()).collect()
    }

    fn inner(&mut self) -> Vec<&mut Box<dyn Hosted>> {
        self.chains.iter_mut().flatten().collect()
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }
}

/// A device of Live's in the renderer's own version (`zpkt_dsp::device`): arithmetic, no plug-in to open.
pub struct Native {
    name: String,
    pub settings: Settings,
    /// The device's own part of the set, for one whose settings move.
    pub xml: Option<String>,
    pub rate: u32,
    /// What a keyed Compressor listens to: set before `run`.
    pub key: Option<Sound>,
}

impl Native {
    pub fn load(device: &Value, blobs: &Path, rate: u32) -> Result<Native> {
        let xml = if yes(device, "moves") {
            let file = blobs.join(text(device, "xml"));
            Some(std::fs::read_to_string(&file).map_err(|why| Error(format!("{}: {why}", file.display())))?)
        } else {
            None
        };
        let settings = serde_json::from_value(device.clone())?;
        Ok(Native { name: text(device, "name").to_owned(), settings, xml, rate, key: None })
    }
}

impl Hosted for Native {
    fn name(&self) -> &str {
        &self.name
    }

    fn run(&mut self, audio: Option<&Sound>, play: &Play) -> Result<Sound> {
        let fed = audio.map_or_else(|| silence(play.frames), |audio| seen(audio, 0, play.frames));
        let key = self.key.as_ref().map(|key| wide(&seen(key, 0, play.frames)));
        let clock = envelope::Clock { rate: f64::from(self.rate), tempo: play.tempo, start_beat: play.start_beat };
        let made = self.settings.run(self.xml.as_deref(), wide(&fed), key, clock)?;
        if zpkt_dsp::near::stopped() {
            return no("stopped");
        }
        Ok(seen(&narrow(&made), 0, play.frames))
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }
}

fn wide(sound: &Sound) -> zpkt_dsp::Stereo {
    sound.each_ref().map(|side| side.iter().map(|sample| f64::from(*sample)).collect())
}

fn narrow(sound: &zpkt_dsp::Stereo) -> Sound {
    sound.each_ref().map(|side| side.iter().map(|sample| *sample as f32).collect())
}

/// A project's device loaded with its state, its plug-ins not yet ready to run (`settle`).
pub fn load_device(device: &Value, blobs: &Path, rate: u32, racks: Racks) -> Result<Box<dyn Hosted>> {
    if !get(device, "parallel").is_null() {
        return Ok(Box::new(Parallel::load(device, &|inner| load_device(inner, blobs, rate, racks))?));
    }
    if text(device, "kind") == "live" {
        if !get(device, "rack").is_null() {
            return racks(device, blobs, rate);
        }
        if !get(device, "native").is_null() {
            return Ok(Box::new(Native::load(device, blobs, rate)?));
        }
    }
    Ok(Box::new(Open { plug: Plugin::load(device, blobs, rate, None)?, lag: 0 }))
}

/// A stage's devices, all open and ready to run. One turn of the run loop serves them all.
pub fn open_chain(devices: &[Value], blobs: &Path, rate: u32, racks: Racks) -> Result<Vec<Box<dyn Hosted>>> {
    let mut opened =
        devices.iter().map(|device| load_device(device, blobs, rate, racks)).collect::<Result<Vec<_>>>()?;
    settle(opened.iter_mut().flat_map(|fx| fx.plugins()).collect())?;
    Ok(opened)
}

/// A file of the cache as stereo of `frames`: an array of ours (.npy) or a file Live exported (.wav).
pub fn read_audio(file: &Path, frames: usize) -> Result<Sound> {
    let mut sides = if file.extension().is_some_and(|kind| kind == "wav") {
        audio::read(file, 0, frames)?.0
    } else {
        audio::read_npy(file, 0, frames)?
    };
    sides.truncate(2);
    match <[Vec<f32>; 2]>::try_from(sides) {
        Ok(both) => Ok(seen(&both, 0, frames)),
        Err(mut one) => {
            let one = one.pop().unwrap_or_default();
            Ok(seen(&[one.clone(), one], 0, frames))
        }
    }
}

/// An open device over the sound. A plug-in whose own switch has an envelope (`switch`) is given only the stretches it
/// runs on, so it goes on where it stopped, as in Live. Its clock skips what it missed. Our own devices do that
/// themselves.
pub fn play(fx: &mut Box<dyn Hosted>, device: &Value, audio: Option<&Sound>, rate: u32, play: &Play) -> Result<Sound> {
    let (Some(audio), true, false) = (audio, yes(device, "switch"), fx.as_any().is::<Native>()) else {
        return fx.run(audio, play);
    };
    let audio = seen(audio, 0, play.frames);
    let switch: Vec<(f64, Value)> = serde_json::from_value(get(device, "switch").clone())?;
    let clock = envelope::Clock { rate: f64::from(rate), tempo: play.tempo, start_beat: play.start_beat };
    let (stretches, weight) = envelope::gate(&switch, play.frames, clock, None);
    let runs: usize = stretches.iter().map(ExactSizeIterator::len).sum();
    let part = |sound: &Sound| {
        sound.each_ref().map(|side| stretches.iter().flat_map(|s| &side[s.clone()]).copied().collect::<Vec<f32>>())
    };
    let some = Play { frames: runs, notes: &[], ..*play };
    if runs == play.frames && weight.iter().all(|w| *w == 1.0) {
        return fx.run(Some(&audio), &some);
    }
    let made = if runs > 0 { fx.run(Some(&part(&audio)), &some)? } else { silence(0) };
    let mut out = audio.clone();
    for ((side, dry), made) in out.iter_mut().zip(&audio).zip(&made) {
        let frames = stretches.iter().cloned().flatten();
        frames.zip(made).for_each(|(frame, sample)| side[frame] = *sample);
        for ((sample, dry), w) in side.iter_mut().zip(dry).zip(&weight) {
            *sample = (f64::from(*sample) * w + f64::from(*dry) * (1.0 - w)) as f32;
        }
    }
    Ok(out)
}

/// A stage: a job's `devices` in order over the audio in `input` (a file, or none for an instrument fed `notes`),
/// written to `output`. `keys` names the file that a keyed device listens to, by its place. `opened` is the devices,
/// open already (`open_chain`). Answers what ran and how long each took, for the render's record.
pub fn run_chain(job: &Value, opened: &mut [Box<dyn Hosted>]) -> Result<Value> {
    let began = std::time::Instant::now();
    for (key, right) in [
        ("rate", number(job, "rate") > 0.0),
        ("frames", get(job, "frames").is_u64()),
        ("tempo", number(job, "tempo") > 0.0),
        ("start_beat", get(job, "start_beat").is_number()),
        ("devices", get(job, "devices").is_array()),
    ] {
        if !right {
            return no(format!("a chain's job has no {key} that can be used: {}", get(job, key)));
        }
    }
    let (rate, frames) = (number(job, "rate") as u32, number(job, "frames") as usize);
    let mut sound = match text(job, "input") {
        "" => None,
        file => Some(read_audio(Path::new(file), frames)?),
    };
    let notes: Vec<Note> = match get(job, "notes") {
        Value::Null => Vec::new(),
        notes => serde_json::from_value(notes.clone())?,
    };
    let whole = Play::new(frames, number(job, "tempo"), number(job, "start_beat"), &notes);
    let mut ran = Vec::<Value>::new();
    let mut lag = 0; // Live counts a plug-in's blocks from when the sound reaches it
    for (i, (device, fx)) in list(job, "devices").iter().zip(opened).enumerate() {
        let started = std::time::Instant::now();
        fx.set_lag(lag);
        lag += fx.delay();
        let mut kind = text(device, "kind");
        if kind == "live" && !get(device, "rack").is_null() {
            kind = "rack";
        } else if let Some(native) = fx.as_any().downcast_mut::<Native>() {
            kind = "native";
            let key = text(get(job, "keys"), &i.to_string());
            if !key.is_empty() {
                native.key = Some(read_audio(Path::new(key), frames)?);
            }
        }
        let now = if i == 0 { whole } else { Play { notes: &[], ..whole } };
        sound = Some(play(fx, device, sound.as_ref(), rate, &now)?);
        let mut row = json!({"name": fx.name(), "kind": kind, "transport": true, "seconds": rounded(started, 3)});
        row.as_object_mut().into_iter().for_each(|row| row.extend(fx.did()));
        ran.push(row);
    }
    let sound = sound.unwrap_or_else(|| silence(frames));
    let out = Path::new(text(job, "output"));
    // This process's own: another run may be making the same sound.
    let part = out.with_extension(format!("{}.{:?}.tmp.npy", std::process::id(), std::thread::current().id()));
    audio::write_npy(&part, &sound.each_ref().map(Vec::as_slice))?;
    std::fs::rename(&part, out)?;
    Ok(json!({"output": text(job, "output"), "devices": ran, "opening": 0.0, "seconds": rounded(began, 3)}))
}

/// Seconds since then, as a record has them.
pub fn rounded(since: std::time::Instant, places: i32) -> f64 {
    let ten = 10f64.powi(places);
    (since.elapsed().as_secs_f64() * ten).round() / ten
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn what_a_job_lacks_is_said_and_not_guessed() {
        let whole = json!({"rate": 44100, "frames": 0, "tempo": 120.0, "start_beat": -2, "devices": []});
        for key in ["rate", "frames", "tempo", "start_beat", "devices"] {
            for bad in [Value::Null, json!([]), json!("x"), json!({})] {
                if key == "devices" && bad.is_array() {
                    continue;
                }
                let mut job = whole.clone();
                job[key] = bad;
                assert!(run_chain(&job, &mut []).unwrap_err().to_string().contains(&format!("no {key} ")));
            }
        }
        let device = json!({"kind": "vst2", "name": "toy", "path": "/", "state": true});
        let said = load_device(&device, Path::new("/"), 44100, &no_racks).err().unwrap().to_string();
        assert_eq!(said, "toy: the name of its saved state is no text");
    }
}
