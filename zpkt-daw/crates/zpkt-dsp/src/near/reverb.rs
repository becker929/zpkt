//! Live's Reverb.
//!
//! The manual says what there is: a delay before it, a filter on what goes in, early reflections that Spin moves,
//! a diffusion network with a high and a low shelf that take from the sound as it dies away, Decay as the time to
//! -60 dB, Size, Density, Stereo and the two levels. The room itself is ours: allpasses in a row, then eight delays that
//! feed each other. A guess: the lengths of all of them, and how loud the room is against the sound that goes in. It is
//! 3 dB quieter than the dry sound for a sound that lasts, at a decay of 1.2 s, which Live begins with.

use std::f64::consts::PI;

use serde::{Deserialize, Serialize};

use super::filters::{Biquads, flushed, one_pole, section};
use crate::Stereo;
use crate::biquad::{HIGH_CUT_12, LOW_CUT_12};
use crate::set::Dev;

/// Milliseconds at a Size of 100: eight lengths with no common beat.
const LINES_MS: [f64; 8] = [31.71, 37.11, 40.23, 44.14, 47.63, 53.47, 58.91, 63.31];
const SPREAD_MS: [[f64; 4]; 2] = [[4.77, 3.59, 12.73, 9.30], [5.03, 3.83, 12.11, 9.79]];
/// Early reflections: milliseconds and level, a side each.
const EARLY: [[(f64, f64); 6]; 2] = [
    [(4.3, 0.84), (11.7, 0.61), (19.1, 0.50), (26.9, 0.43), (37.3, 0.33), (49.7, 0.24)],
    [(5.9, 0.80), (13.1, 0.64), (17.3, 0.47), (29.3, 0.41), (35.1, 0.35), (53.3, 0.22)],
];
const SPIN_MS: f64 = 0.02; // that a Spin Amount of 1 moves the early reflections by
const CHORUS_MS: f64 = 0.35;
const STEP: usize = 64; // samples between two places of a delay that moves: straight lines lie between

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Reverb {
    /// Milliseconds.
    pub before: f64,
    pub decay: f64,
    /// Of what goes in: is there a low cut, a high cut, and the middle and width (octaves) of what is left.
    pub cuts: (bool, bool, f64, f64),
    /// How often and how far the early reflections move.
    pub spin: Option<(f64, f64)>,
    pub chorus: Option<(f64, f64)>,
    /// Is it a shelf (else a cut), its frequency, and what is left above it.
    pub high: Option<(bool, f64, f64)>,
    pub low: Option<(f64, f64)>,
    pub size: f64,
    pub diffusion: f64,
    pub scale: f64,
    pub freeze: bool,
    /// Degrees: 0 is one sound for both sides.
    pub stereo: f64,
    pub reflect: f64,
    pub diffuse: f64,
    pub wet: f64,
}

pub fn read(dev: &Dev) -> Option<Reverb> {
    let pair = |on: &str, one: &str, other: &str, default: [f64; 2]| {
        Some(if dev.on(on) { Some((dev.number(one, default[0])?, dev.number(other, default[1])?)) } else { None })
    };
    let high = pair("ShelfHighOn", "ShelfHiFreq", "ShelfHiGain", [4500.0, 0.7])?;
    let shelf = dev.choice("HighFilterType", 0)? == 0;
    Some(Reverb {
        before: dev.number("PreDelay", 2.5)?,
        decay: dev.number("DecayTime", 1200.0)?,
        cuts: (
            dev.on("BandLowOn"),
            dev.on("BandHighOn"),
            dev.number("BandFreq", 830.0)?,
            dev.number("BandWidth", 5.85)?,
        ),
        spin: pair("SpinOn", "EarlyReflectModFreq", "EarlyReflectModDepth", [0.3, 17.5])?,
        chorus: pair("ChorusOn", "SizeModFreq", "SizeModDepth", [0.02, 0.02])?,
        high: high.map(|(freq, gain)| (shelf, freq, gain)),
        low: pair("ShelfLowOn", "ShelfLoFreq", "ShelfLoGain", [90.0, 0.75])?,
        size: dev.number("RoomSize", 100.0)?,
        diffusion: dev.number("AllPassGain", 0.6)?,
        scale: dev.number("AllPassSize", 0.4)?,
        freeze: dev.on("FreezeOn"),
        stereo: dev.number("StereoSeparation", 100.0)?,
        reflect: dev.number("MixReflect", 1.0)?,
        diffuse: dev.number("MixDiffuse", 1.0)?,
        wet: dev.number("MixDirect", 0.55)?,
    })
}

/// A sound that is waited for.
#[derive(Clone, Debug)]
struct Line {
    held: Vec<f64>,
    at: usize,
}

impl Line {
    fn new(most: usize) -> Line {
        Line { held: vec![0.0; (most + 2).next_power_of_two()], at: 0 }
    }

    #[inline]
    fn put(&mut self, sample: f64) {
        self.at = (self.at + 1) & (self.held.len() - 1);
        self.held[self.at] = sample;
    }

    /// What was put in so many samples ago (0: the last one).
    #[inline]
    fn ago(&self, samples: usize) -> f64 {
        self.held[(self.at + self.held.len() - samples.min(self.held.len() - 1)) & (self.held.len() - 1)]
    }

    #[inline]
    fn between(&self, samples: f64) -> f64 {
        let whole = samples as usize;
        let part = samples - whole as f64;
        self.ago(whole) * (1.0 - part) + self.ago(whole + 1) * part
    }
}

/// What stays of a sound each time it goes round: less of its highs and its lows.
#[derive(Clone, Copy, Debug, Default)]
struct Loss {
    high: f64,
    low: f64,
}

#[derive(Clone, Debug)]
pub struct State {
    set: Reverb,
    rate: f64,
    cut: Biquads,
    before: Line,
    early: [Line; 2],
    spread: [[Line; 4]; 2],
    lines: [Line; 8],
    loss: [Loss; 8],
    turns: [f64; 2],
    count: usize,
    fresh: bool,
    /// How far the early reflections and the lines are moved: now, and a sample's part of the way.
    moved: [[f64; 2]; 20],
    /// Worked out from the settings.
    long: [f64; 8],
    keep: [f64; 8],
    keep_high: [f64; 8],
    keep_low: [f64; 8],
    loud: f64,
}

impl State {
    pub fn new(set: &Reverb, rate: f64, from: u64) -> State {
        let steps = (from / STEP as u64 * STEP as u64) as f64; // the places are the song's, wherever a render begins
        let ms = |ms: f64| Line::new((ms * rate / 1000.0).ceil() as usize + 4);
        let mut state = State {
            set: set.clone(),
            rate,
            cut: Biquads::default(),
            before: ms(260.0),
            early: [ms(120.0), ms(120.0)],
            spread: SPREAD_MS.map(|side| side.map(|long| ms(3.0 * long))),
            lines: LINES_MS.map(|long| ms(4.0 * long)),
            loss: [Loss::default(); 8],
            turns: [
                set.spin.map_or(0.0, |(hz, _)| (steps * hz / rate).fract()),
                set.chorus.map_or(0.0, |(hz, _)| (steps * 20.0 * hz / rate).fract()),
            ],
            count: from as usize,
            fresh: true,
            moved: [[0.0; 2]; 20],
            long: [1.0; 8],
            keep: [0.0; 8],
            keep_high: [0.0; 8],
            keep_low: [0.0; 8],
            loud: 0.0,
        };
        state.turn(set);
        state
    }

    pub fn late(&self) -> usize {
        0
    }

    pub fn turn(&mut self, set: &Reverb) {
        let (low, high, middle, width) = set.cuts;
        let (from, to) = (middle * crate::pow(2.0, -width / 2.0), middle * crate::pow(2.0, width / 2.0));
        let q = std::f64::consts::FRAC_1_SQRT_2;
        // The set's names are of what each button lets through, or of what it cuts: here it cuts what it is named for.
        self.cut.set(
            [(low, LOW_CUT_12, from), (high, HIGH_CUT_12, to)]
                .into_iter()
                .filter(|(on, ..)| *on)
                .map(|(_, kind, freq)| section(kind, freq, 0.0, q, self.rate))
                .collect(),
        );
        // A Size of 100 is a large room already; ten times less is a box.
        let size = (set.size.clamp(0.2, 500.0) / 100.0).powf(0.35).clamp(0.12, 1.8);
        let decay = if set.freeze { 1e6 } else { (set.decay / 1000.0).max(0.05) };
        for (n, ms) in LINES_MS.into_iter().enumerate() {
            let seconds = ms * size / 1000.0;
            self.long[n] = seconds * self.rate;
            self.keep[n] = crate::pow(10.0, -3.0 * seconds / decay);
            // A shelf's gain is what is left after a second or so of going round, so a long delay takes more at once.
            let taken = |gain: f64| crate::pow(gain.clamp(0.02, 1.0), seconds / 0.045);
            self.keep_high[n] = match set.high {
                Some((true, _, gain)) if !set.freeze => taken(gain),
                Some((false, ..)) if !set.freeze => 0.0,
                _ => 1.0,
            };
            self.keep_low[n] = match set.low {
                Some((_, gain)) if !set.freeze => taken(gain),
                _ => 1.0,
            };
        }
        // The power that is in the room for one that goes in, so that a long decay isn't much louder than a short one.
        let mean = self.keep.iter().map(|keep| 1.0 / (1.0 - keep * keep).max(1e-3)).sum::<f64>() / 8.0;
        let usual = LINES_MS.iter().map(|ms| 1.0 / (1.0 - crate::pow(10.0, -6.0 * ms / 1200.0))).sum::<f64>() / 8.0;
        self.loud = 1.4 * (usual / mean).powf(0.25) / usual.sqrt();
        self.set = set.clone();
    }

    /// Where the delays that move will be `STEP` samples on. Both are how often a sample turns them, and how far.
    fn drift(&mut self, spin: Option<(f64, f64)>, chorus: Option<(f64, f64)>) {
        let ms = |ms: f64| ms * self.rate / 1000.0;
        let on = |turns: f64, moves: Option<(f64, f64)>, by: f64| {
            (turns + by * STEP as f64 * moves.map_or(0.0, |(hz, _)| hz)).fract()
        };
        self.turns = [on(self.turns[0], spin, 1.0), on(self.turns[1], chorus, 20.0)];
        let wave = |turns: f64| 1.0 + (2.0 * PI * turns).sin();
        for (n, [now, part]) in self.moved.iter_mut().enumerate() {
            let to = if n < 12 {
                let turn = self.turns[0] + 0.25 * (n / 6) as f64 + (n % 6) as f64 / 6.0;
                spin.map_or(0.0, |(_, far)| ms(SPIN_MS) * far * wave(turn))
            } else {
                let line = n - 12;
                let turn = self.turns[1] * (1 + line % 3) as f64 + line as f64 / 8.0;
                chorus.map_or(0.0, |_| ms(CHORUS_MS) * wave(turn))
            };
            if self.fresh {
                *now = to;
            }
            *part = (to - *now) / STEP as f64;
        }
        self.fresh = false;
    }

    pub fn play(&mut self, sound: &mut Stereo, _key: Option<&Stereo>) {
        let set = self.set.clone();
        let ms = |ms: f64| ms * self.rate / 1000.0;
        let (before, spread_by) = (ms(set.before.clamp(0.0, 250.0)) as usize, set.diffusion.clamp(0.0, 0.96) * 0.8);
        let spread = SPREAD_MS.map(|side| side.map(|long| ms(long * (0.4 + set.scale.clamp(0.0, 1.0) * 1.5)) as usize));
        let early = EARLY.map(|side| side.map(|(at, level)| (ms(at), level)));
        let [spin, chorus] = [set.spin, set.chorus].map(|moves| moves.map(|(hz, far)| (hz / self.rate, far)));
        let high_step = set.high.map_or(1.0, |(_, freq, _)| one_pole(freq, self.rate));
        let low_step = set.low.map_or(0.0, |(freq, _)| one_pole(freq, self.rate));
        let wide = (set.stereo / 120.0).clamp(0.0, 1.0);
        let [left, right] = sound;
        for (l, r) in left.iter_mut().zip(right) {
            if self.fresh || self.count.is_multiple_of(STEP) {
                self.drift(spin, chorus);
            }
            self.count += 1;
            self.moved.iter_mut().for_each(|[now, part]| *now += *part);
            let dry = [*l, *r];
            let feed = if set.freeze { [0.0; 2] } else { dry };
            let mono = 0.5 * (self.cut.step(0, feed[0]) + self.cut.step(1, feed[1]));
            self.before.put(mono);
            let x = self.before.ago(before);
            // The first echoes.
            let mut first = [0.0; 2];
            for (side, first) in first.iter_mut().enumerate() {
                self.early[side].put(x);
                for (k, (at, level)) in early[side].iter().enumerate() {
                    *first += level * self.early[side].between(at + self.moved[6 * side + k][0]);
                }
            }
            // Each echo made into many.
            let mut many = [first[0] * 0.35 + x * 0.35, first[1] * 0.35 + x * 0.35];
            for (side, many) in many.iter_mut().enumerate() {
                for (line, long) in self.spread[side].iter_mut().zip(spread[side]) {
                    let held = line.ago(long.saturating_sub(1));
                    let inside = *many - spread_by * held;
                    line.put(flushed(inside));
                    *many = held + spread_by * inside;
                }
            }
            // The room.
            let mut out = [0.0; 8];
            for (n, out) in out.iter_mut().enumerate() {
                let held = self.lines[n].between(self.long[n] + self.moved[12 + n][0]);
                let loss = &mut self.loss[n];
                loss.high = flushed(loss.high + high_step * (held - loss.high));
                let mut made = loss.high + (held - loss.high) * self.keep_high[n];
                if low_step > 0.0 {
                    loss.low = flushed(loss.low + low_step * (made - loss.low));
                    made -= loss.low * (1.0 - self.keep_low[n]);
                }
                *out = made * self.keep[n];
            }
            let around = out.iter().sum::<f64>() * 0.25;
            for (n, line) in self.lines.iter_mut().enumerate() {
                line.put(flushed(many[n % 2] * if n % 4 < 2 { 1.0 } else { -1.0 } + around - out[n]));
            }
            let room = [out[0] - out[2] + out[4] - out[6], out[1] - out[3] + out[5] - out[7]];
            let early_by = 0.42 * set.reflect;
            let mut wet = [0.0; 2];
            for side in 0..2 {
                wet[side] = first[side] * early_by + room[side] * self.loud * set.diffuse;
            }
            let (middle, apart) = ((wet[0] + wet[1]) * 0.5, (wet[0] - wet[1]) * 0.5 * wide);
            *l = dry[0] * (1.0 - set.wet) + (middle + apart) * set.wet;
            *r = dry[1] * (1.0 - set.wet) + (middle - apart) * set.wet;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Memory;
    use crate::near::Near;

    fn plain() -> Reverb {
        Reverb {
            before: 2.5,
            decay: 1200.0,
            cuts: (false, false, 830.0, 5.85),
            spin: Some((0.3, 17.5)),
            chorus: Some((0.02, 0.02)),
            high: None,
            low: None,
            size: 100.0,
            diffusion: 0.6,
            scale: 0.4,
            freeze: false,
            stereo: 100.0,
            reflect: 1.0,
            diffuse: 1.0,
            wet: 1.0,
        }
    }

    fn noise(frames: usize, until: usize) -> Stereo {
        let side = |seed: u64| {
            (0..frames)
                .map(|n| if n < until { 2.0 * crate::near::chance(seed + n as u64) - 1.0 } else { 0.0 })
                .collect::<Vec<f64>>()
        };
        [side(0), side(1 << 32)]
    }

    fn db(part: &[f64]) -> f64 {
        10.0 * (part.iter().map(|sample| sample * sample).sum::<f64>() / part.len() as f64).log10()
    }

    #[test]
    fn it_dies_away_in_its_time() {
        for decay in [600.0, 1200.0, 3000.0] {
            let set = Near::Reverb(Reverb { decay, ..plain() });
            let made = set.run(noise(88200, 11025), None, 44100.0, &mut Memory::default(), true);
            let level = |at: f64| db(&made[0][(at * 44100.0) as usize..((at + 0.1) * 44100.0) as usize]);
            let far = decay / 1000.0 * 0.4;
            let fell = level(0.3) - level(0.3 + far);
            assert!((fell - 24.0).abs() < 5.0, "{decay}: {fell} dB in {far} s");
        }
    }

    #[test]
    fn a_sound_that_lasts_is_a_little_quieter_wet_than_dry() {
        let sound = noise(132_300, 132_300);
        let made = Near::Reverb(plain()).run(sound.clone(), None, 44100.0, &mut Memory::default(), true);
        let apart = db(&made[0][88_200..]) - db(&sound[0][88_200..]);
        assert!((-6.0..-1.0).contains(&apart), "{apart}");
        let dry = Near::Reverb(Reverb { wet: 0.0, ..plain() });
        assert_eq!(dry.run(sound.clone(), None, 44100.0, &mut Memory::default(), true), sound);
    }

    #[test]
    fn its_shelf_takes_the_highs_first() {
        let set = Reverb { high: Some((true, 4500.0, 0.7)), ..plain() };
        let highs = |set: &Reverb| {
            let made = Near::Reverb(set.clone()).run(noise(66150, 11025), None, 44100.0, &mut Memory::default(), true);
            let part = &made[0][33_000..55_000];
            let apart: Vec<f64> = part.windows(2).map(|two| two[1] - two[0]).collect();
            db(&apart) - db(part)
        };
        assert!(highs(&set) < highs(&plain()) - 6.0);
    }
}
