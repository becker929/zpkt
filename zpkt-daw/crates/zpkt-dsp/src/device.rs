//! A project's device in the renderer's own version: as it is set, or as its automation moves it and switches it on
//! and off (`native.run_device`).

use std::sync::Arc;

use serde::Deserialize;
use serde_json::Value;

use crate::compressor::Compressor;
use crate::envelope::{Clock, EQ_LATE_S, Scale, eased, gate, glide, held};
use crate::eq8::{Eq8, Moving};
use crate::near::{self, Near};
use crate::set::Dev;
use crate::utility::Utility;
use crate::{Memory, Num, Stereo};

const EQ_BLOCK: usize = 32; // samples between two settings of a gliding EQ

#[derive(Clone, Debug, Deserialize, PartialEq)]
#[serde(tag = "device")]
pub enum Settings {
    Eq8(Eq8),
    StereoGain(Utility),
    Compressor2(Compressor),
    /// Only one that is all dry: it hands its input on.
    Saturator {
        wet: f64,
    },
    /// One that is not measured to the last bits: it sounds like Live's.
    #[serde(rename = "near")]
    Near {
        set: Near,
    },
}

impl Settings {
    /// The device's sound. Double precision inside, as Live does it. With a memory that is used again, `sound` is a
    /// piece of a longer one, and goes on from the piece before.
    pub fn run(&self, sound: Stereo, key: Option<Stereo>, rate: f64, memory: &mut Memory, last: bool) -> Stereo {
        memory.turn = 0;
        match self {
            Settings::Eq8(eq) => eq.run(sound, rate, memory),
            Settings::StereoGain(utility) => utility.run(sound, rate, memory),
            Settings::Compressor2(compressor) => compressor.run(sound, key, rate, memory, last),
            Settings::Saturator { .. } => sound,
            Settings::Near { set } => set.run(sound, key, rate, memory, last),
        }
    }
}

/// An envelope on one of a device's settings.
#[derive(Clone, Debug, Deserialize)]
pub struct Move {
    pub path: Option<String>,
    /// A switch or a choice: each point holds until the next.
    pub step: bool,
    pub events: Vec<(f64, Value)>,
}

/// What of a project's device its sound is made from.
#[derive(Debug, Deserialize)]
pub struct Device {
    pub native: Settings,
    #[serde(default)]
    pub moves: Option<Vec<Move>>,
    /// The envelope on the device's own switch.
    #[serde(default)]
    pub switch: Option<Vec<(f64, Value)>>,
    /// The seconds that the switch takes, where that isn't Live's own time.
    #[serde(default)]
    pub fade_s: Option<f64>,
}

impl Device {
    /// `xml`: the device's own part of the set, for one with `moves`.
    pub fn run(&self, xml: Option<&str>, sound: Stereo, key: Option<Stereo>, clock: Clock) -> Result<Stereo, String> {
        let moving = match self.moves.as_deref() {
            Some(moves) if !moves.is_empty() => {
                Some((Dev::parse(xml.ok_or("its settings move and its XML was not handed in")?)?, moves))
            }
            _ => None,
        };
        let play = |sound: Stereo, key: Option<Stereo>, at: &At| match &moving {
            Some((dev, moves)) if matches!(self.native, Settings::Near { .. }) => {
                near_moving(dev, moves, sound, key, clock, at)
            }
            Some((dev, moves)) => run_moving(dev, moves, sound, key, clock, at),
            None => Ok(self.native.run(sound, key, clock.rate, &mut Memory::from(clock.song_frame()), true)),
        };
        let frames = sound[0].len();
        let Some(switch) = self.switch.as_deref().filter(|switch| !switch.is_empty()) else {
            return play(sound, key, &At::whole(frames));
        };
        let (stretches, weight) = gate(switch, frames, clock, self.fade_s);
        if stretches.iter().map(ExactSizeIterator::len).sum::<usize>() == frames && weight.iter().all(|w| *w == 1.0) {
            return play(sound, key, &At::whole(frames));
        }
        // It is given only the stretches that it runs on, so it goes on where it stopped. Live's Compressor starts anew
        // each time it is switched on; its EQ does not.
        let parts: Vec<At> = if matches!(self.native, Settings::Compressor2(_)) {
            stretches.into_iter().map(|stretch| At(vec![stretch])).collect()
        } else {
            vec![At(stretches)]
        };
        let mut wet = sound.clone();
        for part in parts.iter().filter(|part| part.len() > 0) {
            let made = play(part.of(&sound), key.as_ref().map(|key| part.of(key)), part)?;
            for (side, made) in wet.iter_mut().zip(made) {
                let mut from = 0;
                for stretch in &part.0 {
                    // What a device answers is in single precision, as every sound between two devices.
                    for (sample, new) in side[stretch.clone()].iter_mut().zip(&made[from..]) {
                        *sample = f64::from(*new as f32);
                    }
                    from += stretch.len();
                }
            }
        }
        for (side, dry) in wet.iter_mut().zip(&sound) {
            for (i, (sample, dry)) in side.iter_mut().zip(dry).enumerate() {
                *sample = *sample * weight[i] + dry * (1.0 - weight[i]);
            }
        }
        Ok(wet)
    }
}

/// Which frames of the render a piece of sound is: its stretches, in order.
struct At(Vec<std::ops::Range<usize>>);

impl At {
    fn whole(frames: usize) -> At {
        At(vec![0..frames; usize::from(frames > 0)])
    }

    fn len(&self) -> usize {
        self.0.iter().map(ExactSizeIterator::len).sum()
    }

    fn of(&self, sound: &Stereo) -> Stereo {
        sound.each_ref().map(|side| self.pick(side))
    }

    fn pick(&self, values: &[f64]) -> Vec<f64> {
        self.0.iter().flat_map(|stretch| &values[stretch.clone()]).copied().collect()
    }

    /// The frame of the render that a sample is.
    fn frames(&self) -> Vec<usize> {
        self.0.iter().cloned().flatten().collect()
    }
}

/// What a number that glides is in the settings of an EQ Eight.
#[derive(Clone, Copy)]
enum Knob {
    Freq(usize, usize),
    Gain(usize, usize),
    Q(usize, usize),
    GlobalGain,
    Scale,
}

fn knob(path: &str) -> Option<(Knob, Scale)> {
    match path {
        "GlobalGain" => return Some((Knob::GlobalGain, Scale::Same)),
        "Scale" => return Some((Knob::Scale, Scale::Same)),
        _ => {}
    }
    let mut parts = path.strip_prefix("Bands.")?.splitn(3, '/');
    let number = parts.next()?.parse().ok()?;
    let side = ["ParameterA", "ParameterB"].iter().position(|side| parts.clone().next() == Some(side))?;
    match parts.nth(1)? {
        "Freq" => Some((Knob::Freq(side, number), Scale::Log)),
        "Gain" => Some((Knob::Gain(side, number), Scale::Same)),
        "Q" => Some((Knob::Q(side, number), Scale::Log)),
        _ => None,
    }
}

impl Knob {
    fn turn(self, eq: &mut Eq8, value: f64) {
        let (side, number) = match self {
            Knob::GlobalGain => return eq.gain_db = value,
            Knob::Scale => return eq.scale = value,
            Knob::Freq(side, number) | Knob::Gain(side, number) | Knob::Q(side, number) => (side, number),
        };
        let bands = if side == 0 { &mut eq.bands } else { &mut eq.bands_b };
        if let Some(band) = bands.iter_mut().find(|band| band.number == number) {
            match self {
                Knob::Freq(..) => band.freq = value,
                Knob::Gain(..) => band.gain = value,
                _ => band.q = value,
            }
        }
    }
}

/// A device's switches and choices as they are from a frame on.
struct Jumps<'a> {
    dev: Dev,
    flips: Vec<(&'a str, Vec<(usize, Value)>)>,
}

impl Jumps<'_> {
    fn at(&mut self, frame: usize) -> Result<Settings, String> {
        for (path, flips) in &self.flips {
            if let Some((_, value)) = flips.iter().rev().find(|(at, _)| *at <= frame) {
                self.dev.put(path, value);
            }
        }
        self.dev.read().ok_or_else(|| format!("{} is set to something that was not measured", self.dev.tag))
    }
}

/// A device with envelopes on its settings (`native.follows` said yes).
fn run_moving(
    dev: &Dev,
    moves: &[Move],
    sound: Stereo,
    key: Option<Stereo>,
    clock: Clock,
    at: &At,
) -> Result<Stereo, String> {
    let frames = sound[0].len();
    let total = at.0.last().map_or(0, |last| last.end);
    let place = at.frames();
    let unknown = |path: &str| format!("{}: nothing is known of how {path} glides", dev.tag);
    let (mut flips, mut curves) = (Vec::new(), Vec::new());
    for (path, one) in moves.iter().filter_map(|one| Some((one.path.as_deref()?, one))) {
        if one.step {
            flips.push((path, held(&one.events, total, clock)));
            continue;
        }
        let curve = match (dev.tag.as_str(), path) {
            ("Compressor2", "Threshold") => eased(&one.events, total, clock, Scale::Fader),
            ("Compressor2", "Ratio") => eased(&one.events, total, clock, Scale::Slope),
            ("Compressor2", "Gain") => eased(&one.events, total, clock, Scale::Same),
            ("StereoGain", "Gain") => glide(&one.events, total, clock, Scale::Db, 0.0),
            ("StereoGain", "StereoWidth") => glide(&one.events, total, clock, Scale::Root, 0.0),
            ("StereoGain", "Balance" | "MidSideBalance") => glide(&one.events, total, clock, Scale::Same, 0.0),
            ("Eq8", _) => {
                let (_, scale) = knob(path).ok_or_else(|| unknown(path))?;
                glide(&one.events, total, clock, scale, EQ_LATE_S)
            }
            _ => return Err(unknown(path)),
        };
        curves.push((path, at.pick(&curve)));
    }
    let mut cuts: Vec<usize> = flips
        .iter()
        .flat_map(|(_, flips)| flips.iter().map(|(frame, _)| place.partition_point(|place| place < frame)))
        .chain([0])
        .filter(|cut| *cut < frames)
        .collect();
    cuts.sort_unstable();
    cuts.dedup();
    let mut jumps = Jumps { dev: dev.clone(), flips };
    if dev.tag == "Eq8" {
        return moving_eq8(&mut jumps, &curves, cuts, &place, sound, clock.rate);
    }
    // Utility and the Compressor: each state of the switches plays the whole sound (their filters and envelopes run on
    // whatever the switches say) and is heard for its stretch; their gliding numbers go in sample by sample.
    let mut out = [vec![0.0; frames], vec![0.0; frames]];
    let mut made: Vec<(Settings, Stereo)> = Vec::new();
    for (i, &start) in cuts.iter().enumerate() {
        let stop = cuts.get(i + 1).copied().unwrap_or(frames);
        let settings = jumps.at(place[start])?;
        let which = made.iter().position(|(other, _)| *other == settings).unwrap_or(made.len());
        if which == made.len() {
            let glides = with_curves(&settings, &curves);
            let new = glides.run(sound.clone(), key.clone(), clock.rate, &mut Memory::default(), true);
            made.push((settings, new));
        }
        for (side, new) in out.iter_mut().zip(&made[which].1) {
            side[start..stop].copy_from_slice(&new[start..stop]);
        }
    }
    Ok(out)
}

/// A stand-in as its settings move: it is told of them every `near::STEP` samples of the song.
fn near_moving(
    dev: &Dev,
    moves: &[Move],
    sound: Stereo,
    key: Option<Stereo>,
    clock: Clock,
    at: &At,
) -> Result<Stereo, String> {
    let frames = sound[0].len();
    let total = at.0.last().map_or(0, |last| last.end);
    let place = at.frames();
    let (mut flips, mut curves) = (Vec::new(), Vec::new());
    for (path, one) in moves.iter().filter_map(|one| Some((one.path.as_deref()?, one))) {
        if one.step {
            flips.push((path, held(&one.events, total, clock)));
        } else {
            curves.push((path, glide(&one.events, total, clock, near::scale(path), 0.0)));
        }
    }
    let mut dev = dev.clone();
    let mut memory = Memory::from(clock.song_frame());
    let mut out: Stereo = Stereo::default();
    let (mut start, mut set, mut last) = (0, None::<Near>, Vec::new());
    while start < frames {
        // A stretch ends with the step, and where the next one of the device's own begins.
        let grid = place[start] / near::STEP * near::STEP + near::STEP;
        let stop = start + place[start..frames.min(start + near::STEP)].partition_point(|frame| *frame < grid);
        let frame = place[start];
        let now: Vec<Value> = flips
            .iter()
            .map(|(_, flips)| flips.iter().rev().find(|(at, _)| *at <= frame).map_or(Value::Null, |(_, v)| v.clone()))
            .chain(curves.iter().map(|(_, curve)| Value::from(curve[frame])))
            .collect();
        if set.is_none() || now != last {
            for (path, value) in flips.iter().map(|(path, _)| path).chain(curves.iter().map(|(path, _)| path)).zip(&now)
            {
                if !value.is_null() {
                    dev.put(path, value);
                }
            }
            set = Some(
                near::read(&dev).ok_or_else(|| format!("{} is moved to something that has no stand-in", dev.tag))?,
            );
            last = now;
        }
        let Some(set) = &set else { break };
        let piece = |of: &Stereo| of.each_ref().map(|side| side[start..stop].to_vec());
        let made = set.run(piece(&sound), key.as_ref().map(piece), clock.rate, &mut memory, stop == frames);
        out.iter_mut().zip(made).for_each(|(out, made)| out.extend(made));
        start = stop;
    }
    Ok(out)
}

fn with_curves(settings: &Settings, curves: &[(&str, Vec<f64>)]) -> Settings {
    let mut settings = settings.clone();
    for (path, curve) in curves {
        let target = match (&mut settings, *path) {
            (Settings::StereoGain(utility), "Gain") => &mut utility.gain,
            (Settings::StereoGain(utility), "StereoWidth") => &mut utility.width,
            (Settings::StereoGain(utility), "Balance") => &mut utility.balance,
            (Settings::StereoGain(utility), "MidSideBalance") => &mut utility.ms,
            (Settings::Compressor2(compressor), "Threshold") => &mut compressor.threshold,
            (Settings::Compressor2(compressor), "Ratio") => &mut compressor.ratio,
            (Settings::Compressor2(compressor), "Gain") => &mut compressor.gain,
            _ => continue,
        };
        *target = Num::Each(Arc::new(curve.clone()));
    }
    settings
}

/// EQ Eight as its settings move: a new set of filters every `EQ_BLOCK` samples while a number glides. The grid is the
/// song's, so a render of a part of it changes its filters on the same samples.
fn moving_eq8(
    jumps: &mut Jumps,
    curves: &[(&str, Vec<f64>)],
    cuts: Vec<usize>,
    place: &[usize],
    sound: Stereo,
    rate: f64,
) -> Result<Stereo, String> {
    let frames = place.len();
    let mut edges = cuts.clone();
    if !curves.is_empty() {
        let moving = |i: usize| i > 0 && curves.iter().any(|(_, curve)| curve[i] != curve[i - 1]);
        let on_grid: Vec<usize> = (0..frames).filter(|&i| place[i].is_multiple_of(EQ_BLOCK) && moving(i)).collect();
        if !on_grid.is_empty() {
            let last = (0..frames).rev().find(|&i| moving(i)).unwrap_or(0);
            edges.push(frames.min(last + 1));
        }
        edges.extend(on_grid);
    }
    edges.push(frames);
    edges.sort_unstable();
    edges.dedup();
    let knobs: Vec<(Knob, &[f64])> =
        curves.iter().filter_map(|(path, curve)| Some((knob(path)?.0, curve.as_slice()))).collect();
    let mut state = Moving::default();
    let mut settings = None;
    let mut out = sound;
    for edge in edges.windows(2) {
        let (start, stop) = (edge[0], edge[1]);
        if settings.is_none() || cuts.binary_search(&start).is_ok() {
            settings = Some(jumps.at(place[start])?);
        }
        let Some(Settings::Eq8(eq)) = &mut settings else { return Err("not an EQ Eight".into()) };
        let middle = if curves.is_empty() { start } else { (stop - 1).min(start + EQ_BLOCK / 2) };
        for (knob, curve) in &knobs {
            knob.turn(eq, curve[middle]);
        }
        if !eq.known() {
            return Err("a band glides to where there is no filter".into());
        }
        let mut piece = out.each_ref().map(|side| side[start..stop].to_vec());
        state.play(eq, &mut piece, rate);
        for (side, new) in out.iter_mut().zip(&piece) {
            side[start..stop].copy_from_slice(new);
        }
    }
    Ok(out)
}
