//! Live 12's Compressor (`native.run_compressor`).

use serde::Deserialize;

use crate::biquad::{LOW_CUT_12, cookbook};
use crate::{Memory, Num, Stereo};

const RMS_S: f64 = 0.024; // the RMS mode's window: one pole with this time, its state kept in single precision
const MAKEUP: f64 = 0.7; // makeup is this share of what a signal at 0 dB would lose
const LOOK_MS: [f64; 3] = [0.0, 1.0, 10.0];

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct Compressor {
    pub threshold: Num,
    pub ratio: Num,
    pub attack: f64,
    pub release: f64,
    pub knee: f64,
    pub peak: bool,
    pub look: usize,
    pub gain: Num,
    pub makeup: bool,
    pub wet: f64,
    pub key_cut: Option<[f64; 2]>,
    #[serde(default)]
    pub keyed: bool,
}

impl Compressor {
    /// `last`: no more of this sound comes. Before that, what a look ahead still needs the next piece for is kept, so
    /// fewer frames come out than went in.
    pub fn run(&self, sound: Stereo, key: Option<Stereo>, rate: f64, memory: &mut Memory, last: bool) -> Stereo {
        let frames = sound[0].len();
        let threshold = self.threshold.map(|threshold| 20.0 * threshold.max(1e-12).log10());
        let slope = self.ratio.map(|ratio| 1.0 - 1.0 / ratio);
        let mut reduction = self.level(&sound, key, rate, memory);
        let (attack, release) = (pole(self.attack * 1e-3 * rate), pole(self.release * 1e-3 * rate));
        let mut held = memory.reduction;
        for (i, level) in reduction.iter_mut().enumerate() {
            let target = self.curve(*level - threshold.at(i), slope.at(i));
            let keep = if target > held { attack } else { release };
            held = keep * held + (1.0 - keep) * target;
            *level = held;
        }
        memory.reduction = held;

        let ahead = (LOOK_MS[self.look] * rate / 1000.0).round_ties_even() as usize;
        let (mut sound, mut skip) = (sound, 0);
        let mut now = frames;
        if ahead > 0 {
            // The sound is held back that long: what is done to it, a gliding output gain too, is read ahead.
            let (before, early) = memory.waiting.take().unwrap_or_else(|| (Stereo::default(), ahead));
            skip = early.min(frames);
            for (side, mut waited) in sound.iter_mut().zip(before) {
                waited.append(side);
                *side = waited;
            }
            now = if last { sound[0].len() } else { frames - skip };
            let after = [sound[0].split_off(now), sound[1].split_off(now)];
            memory.waiting = Some((after, early - skip));
        }
        // Past the end of what there is to read ahead, the last of it holds.
        let end = reduction.last().copied().unwrap_or_default();
        let last_gain = |i: usize| if let Num::Each(gain) = &self.gain { (i + ahead).min(gain.len() - 1) } else { 0 };
        let [left, right] = &mut sound;
        for i in 0..now {
            let makeup = if self.makeup { -threshold.at(i) * slope.at(i) * MAKEUP } else { 0.0 };
            let up = self.gain.at(last_gain(i)) + makeup;
            let by = crate::pow(10.0, (up - reduction.get(i + skip).copied().unwrap_or(end)) / 20.0);
            for sample in [&mut left[i], &mut right[i]] {
                let wet = *sample * by;
                *sample = if self.wet >= 1.0 { wet } else { *sample * (1.0 - self.wet) + wet * self.wet };
            }
        }
        sound
    }

    /// The level in dB of what it listens to: the mean of the two sides, of their absolute values in peak mode, of
    /// their squares through a pole in RMS mode.
    fn level(&self, sound: &Stereo, key: Option<Stereo>, rate: f64, memory: &mut Memory) -> Vec<f64> {
        let silent = || [vec![0.0; sound[0].len()], vec![0.0; sound[0].len()]];
        let own = if self.keyed { key.or_else(|| Some(silent())) } else { None };
        let cut;
        let [left, right] = if let Some([freq, q]) = self.key_cut {
            let mut heard = own.unwrap_or_else(|| sound.clone());
            memory.both(&[cookbook(LOW_CUT_12, freq, 0.0, q, rate)], &mut heard);
            cut = heard;
            &cut
        } else if let Some(own) = own {
            cut = own;
            &cut
        } else {
            sound
        };
        if self.peak {
            let mean = left.iter().zip(right).map(|(l, r)| (l.abs() + r.abs()) / 2.0);
            return mean.map(|mean| 20.0 * mean.max(1e-12).log10()).collect();
        }
        let slow = pole(RMS_S * rate);
        let mut held = memory.mean;
        let squares = left.iter().zip(right).map(|(l, r)| (l * l + r * r) / 2.0);
        let level = squares
            .map(|square| {
                held = (slow * f64::from(held) + (1.0 - slow) * square) as f32;
                10.0 * f64::from(held).max(1e-24).log10()
            })
            .collect();
        memory.mean = held;
        level
    }

    /// The reduction in dB, so far over the threshold: a quadratic knee `knee` dB either side of it.
    #[inline]
    fn curve(&self, over: f64, slope: f64) -> f64 {
        let knee = self.knee;
        if knee <= 0.0 {
            slope * over.max(0.0)
        } else if over <= -knee {
            0.0
        } else if over >= knee {
            slope * over
        } else {
            slope * ((over + knee) * (over + knee)) / (4.0 * knee)
        }
    }
}

fn pole(samples: f64) -> f64 {
    (-1.0 / samples).exp()
}
