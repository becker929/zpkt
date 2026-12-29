//! Live's Auto Filter, as it is since Live 12.2 (`AutoFilter2`).
//!
//! The manual says what there is: ten kinds of filter, 12 or 24 dB steep, four circuits, Drive, an LFO, an envelope
//! that follows the sound or a sidechain, Output, Soft Clip and Dry/Wet. The filters here are state-variable ones, the
//! steep one Butterworth's where there is no resonance. The circuits differ only in how their resonance is held back. A
//! guess: how much Q a resonance is, and how many octaves the LFO and the envelope move it. DJ, Comb, Resampling,
//! Notch+LP and Vowel have no stand-in yet.

use std::f64::consts::PI;

use serde::{Deserialize, Serialize};

use super::filters::{flushed, slow};
use crate::Stereo;
use crate::set::Dev;

const STEP: usize = 16; // samples between two places of a filter that moves
const LFO_OCTAVES: f64 = 4.0; // either way, at a full Amount
const ENVELOPE_OCTAVES: f64 = 8.0;

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct AutoFilter {
    /// 0 low-pass, 1 high-pass, 2 band-pass, 3 notch, 4 Morph.
    pub kind: i64,
    pub steep: bool,
    pub circuit: i64,
    pub freq: f64,
    pub resonance: f64,
    pub morph: f64,
    /// dB.
    pub drive: f64,
    /// Its amount, wave, Hz, phase between the sides in turns, and where it begins.
    pub lfo: Option<(f64, i64, f64, f64, f64)>,
    /// Its amount, attack and release in seconds.
    pub envelope: Option<(f64, f64, f64)>,
    pub output: f64,
    pub clip: bool,
    pub wet: f64,
    pub keyed: bool,
}

pub fn read(dev: &Dev) -> Option<AutoFilter> {
    let kind = dev.choice("Filter_Type", 0)?;
    if !(0..=4).contains(&kind) {
        return None;
    }
    let (amount, follow) = (dev.number("Lfo_Amount", 0.0)?, dev.number("Envelope_Amount", 0.0)?);
    if amount != 0.0 && dev.choice("Lfo_TimeMode", 0)? > 1 {
        return None; // its rate hangs on the song's tempo, which is not known here
    }
    let hz = if dev.choice("Lfo_TimeMode", 0)? == 1 {
        1.0 / dev.number("Lfo_Time", 1.0)?.max(1e-3)
    } else {
        dev.number("Lfo_Frequency", 1.0)?
    };
    let turns = |name: &str| dev.number(name, 0.0).map(|degrees| degrees / 360.0);
    Some(AutoFilter {
        kind,
        steep: dev.choice("Filter_Slope", 0)? == 1,
        circuit: dev.choice("Filter_Circuit", 0)?,
        freq: dev.number("Filter_Frequency", 1000.0)?,
        resonance: dev.number("Filter_Resonance", 0.0)?,
        morph: dev.number("Filter_Morph", 0.0)?,
        drive: dev.number("Filter_Drive", 0.0)?,
        lfo: if amount == 0.0 {
            None
        } else {
            Some((amount, dev.choice("Lfo_Waveform", 0)?, hz, turns("Lfo_Phase")?, turns("Lfo_PhaseOffset")?))
        },
        envelope: if follow == 0.0 {
            None
        } else {
            Some((follow, dev.number("Envelope_Attack", 0.001)?, dev.number("Envelope_Release", 0.25)?))
        },
        output: dev.number("Output", 1.0)?,
        clip: dev.on("SoftClipOn"),
        wet: dev.number("DryWet", 1.0)?,
        keyed: dev.keyed(),
    })
}

/// A state-variable filter of two poles, whose places may move at any sample.
#[derive(Clone, Copy, Debug, Default)]
pub struct Svf {
    held: [[f64; 2]; 2],
}

/// What it needs to know of a frequency and a Q.
#[derive(Clone, Copy, Debug)]
pub struct Bend {
    g: f64,
    k: f64,
}

impl Bend {
    pub fn new(freq: f64, q: f64, rate: f64) -> Bend {
        Bend { g: (PI * freq.clamp(10.0, 0.49 * rate) / rate).tan(), k: 1.0 / q }
    }
}

impl Svf {
    /// Its low-pass, band-pass (as loud as the sound at its middle) and high-pass.
    #[inline]
    pub fn step(&mut self, side: usize, x: f64, Bend { g, k }: Bend, held_back: bool) -> [f64; 3] {
        let [a, b] = &mut self.held[side];
        let high = (x - (g + k) * *a - *b) / (1.0 + g * (g + k));
        let band = g * high + *a;
        let low = g * band + *b;
        // An analog circuit's resonance does not grow without end.
        *a = if held_back {
            let next = g * high + band;
            next / (1.0 + 0.02 * next * next)
        } else {
            g * high + band
        };
        *a = flushed(*a);
        *b = flushed(g * band + low);
        [low, k * band, high]
    }
}

/// The filter's own waves: sine, triangle, up, down, square, and a step that is drawn anew each time.
pub fn wave(kind: i64, turns: f64) -> f64 {
    let at = turns.rem_euclid(1.0);
    match kind {
        0 => (2.0 * PI * at).sin(),
        1 => 1.0 - 4.0 * (at - 0.25).rem_euclid(1.0).min(1.0 - (at - 0.25).rem_euclid(1.0)),
        2 => 2.0 * at - 1.0,
        3 => 1.0 - 2.0 * at,
        4 => {
            if at < 0.5 {
                1.0
            } else {
                -1.0
            }
        }
        _ => 2.0 * super::chance(turns.floor() as i64 as u64) - 1.0,
    }
}

#[derive(Clone, Debug)]
pub struct State {
    set: AutoFilter,
    rate: f64,
    first: Svf,
    second: Svf,
    bends: [[Bend; 2]; 2],
    level: f64,
    count: usize,
    turns: f64,
}

impl State {
    pub fn new(set: &AutoFilter, rate: f64, from: u64) -> State {
        let still = Bend { g: 0.0, k: 1.0 };
        let mut state = State {
            set: set.clone(),
            rate,
            first: Svf::default(),
            second: Svf::default(),
            bends: [[still; 2]; 2],
            level: 0.0,
            count: from as usize,
            turns: set.lfo.map_or(0.0, |(_, _, hz, ..)| from as f64 * hz / rate),
        };
        state.place();
        state
    }

    pub fn late(&self) -> usize {
        0
    }

    pub fn turn(&mut self, set: &AutoFilter) {
        self.set = set.clone();
        self.place();
    }

    /// Where the filters are now, on each side.
    fn place(&mut self) {
        let set = &self.set;
        let res = set.resonance.clamp(0.0, 1.0);
        let more = crate::pow(40.0, res); // from no peak to one of 32 dB
        for side in 0..2 {
            let mut octaves = 0.0;
            if let Some((amount, kind, _, phase, begins)) = set.lfo {
                octaves += LFO_OCTAVES * amount * wave(kind, self.turns + begins + phase * side as f64);
            }
            if let Some((amount, ..)) = set.envelope {
                octaves += ENVELOPE_OCTAVES * amount * self.level.min(1.0);
            }
            let freq = (set.freq * crate::pow(2.0, octaves)).clamp(20.0, 20000.0);
            let half = std::f64::consts::FRAC_1_SQRT_2;
            self.bends[side] = if set.steep && matches!(set.kind, 0 | 1 | 4) {
                [Bend::new(freq, 0.5412 * more.sqrt(), self.rate), Bend::new(freq, 1.3066 * more.sqrt(), self.rate)]
            } else {
                [Bend::new(freq, half * more, self.rate); 2]
            };
        }
    }

    pub fn play(&mut self, sound: &mut Stereo, key: Option<&Stereo>) {
        let set = self.set.clone();
        let moves = set.lfo.is_some() || set.envelope.is_some();
        let (drive, warm) = (crate::pow(10.0, set.drive / 20.0), set.circuit != 0 && set.resonance > 0.0);
        let follow = set.envelope.map(|(_, attack, release)| [slow(attack, self.rate), slow(release, self.rate)]);
        let [left, right] = sound;
        for (n, (l, r)) in left.iter_mut().zip(right).enumerate() {
            if let Some([attack, release]) = follow {
                let heard = match (set.keyed, key) {
                    (true, Some(key)) => key.each_ref().map(|side| side.get(n).copied().unwrap_or(0.0)),
                    (true, None) => [0.0; 2],
                    _ => [*l, *r],
                };
                let loud = heard[0].abs().max(heard[1].abs());
                let by = if loud > self.level { attack } else { release };
                self.level = loud + (self.level - loud) * by;
            }
            if moves && self.count.is_multiple_of(STEP) {
                self.place();
            }
            self.count += 1;
            if let Some((_, _, hz, ..)) = set.lfo {
                self.turns += hz / self.rate;
            }
            for (side, sample) in [&mut *l, &mut *r].into_iter().enumerate() {
                let dry = *sample;
                let mut x = dry;
                if set.drive != 0.0 {
                    x = (x * drive).tanh() / drive.sqrt();
                }
                let pick = |[low, band, high]: [f64; 3], x: f64| match set.kind {
                    0 => low,
                    1 => high,
                    2 => band,
                    3 => x - band,
                    _ => {
                        // Morph: low, band, high, notch, and back to low.
                        let at = set.morph.rem_euclid(1.0) * 4.0;
                        let all = [low, band, high, x - band, low];
                        let from = (at as usize).min(3);
                        all[from] + (all[from + 1] - all[from]) * (at - from as f64)
                    }
                };
                let mut made = pick(self.first.step(side, x, self.bends[side][0], warm), x);
                if set.steep {
                    made = pick(self.second.step(side, made, self.bends[side][1], warm), made);
                }
                made *= set.output;
                if set.clip {
                    made = super::saturator::soft(made);
                }
                *sample = dry + (made - dry) * set.wet;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Memory;
    use crate::near::Near;

    fn plain(kind: i64, steep: bool) -> AutoFilter {
        AutoFilter {
            kind,
            steep,
            circuit: 0,
            freq: 1000.0,
            resonance: 0.0,
            morph: 0.0,
            drive: 0.0,
            lfo: None,
            envelope: None,
            output: 1.0,
            clip: false,
            wet: 1.0,
            keyed: false,
        }
    }

    /// dB at a frequency.
    fn at(set: &AutoFilter, freq: f64) -> f64 {
        let side: Vec<f64> = (0..44100).map(|n| (2.0 * PI * freq * f64::from(n) / 44100.0).sin()).collect();
        let made = Near::AutoFilter(set.clone()).run([side.clone(), side], None, 44100.0, &mut Memory::default(), true);
        let sum: f64 = made[0][22050..].iter().map(|sample| sample * sample).sum();
        10.0 * (sum / 22050.0 * 2.0).log10()
    }

    #[test]
    fn it_is_as_steep_as_it_says() {
        for (kind, steep, per_octave) in [(0, false, 12.0), (0, true, 24.0), (1, false, 12.0), (1, true, 24.0)] {
            let set = plain(kind, steep);
            assert!((at(&set, 1000.0) + 3.0).abs() < 0.1, "{}", at(&set, 1000.0));
            let (near, far) = if kind == 0 { (4000.0, 8000.0) } else { (250.0, 125.0) };
            let fell = at(&set, near) - at(&set, far);
            assert!(fell > per_octave - 1.0 && fell < per_octave + 6.0, "{kind} {steep}: {fell}");
        }
        assert!(at(&plain(2, false), 1000.0).abs() < 0.1);
        assert!(at(&plain(3, false), 1000.0) < -60.0);
    }

    #[test]
    fn its_lfo_and_its_envelope_move_it() {
        let still = at(&plain(0, false), 3000.0);
        let lfo = AutoFilter { lfo: Some((0.5, 0, 2.0, 0.0, 0.0)), ..plain(0, false) };
        let envelope = AutoFilter { envelope: Some((0.5, 0.001, 0.25)), ..plain(0, false) };
        assert!(at(&lfo, 3000.0) > still + 3.0);
        assert!(at(&envelope, 3000.0) > still + 6.0);
    }
}
