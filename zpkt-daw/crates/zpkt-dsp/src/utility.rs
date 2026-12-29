//! Utility (`native.run_utility`).

use std::f64::consts::PI;

use serde::Deserialize;

use crate::biquad::{LOW_CUT_12, butter_3_high, cookbook};
use crate::{Memory, Num, Stereo};

const DC_HZ: f64 = 5.0;

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct Utility {
    #[serde(default)]
    pub dc: bool,
    pub invert_l: bool,
    pub invert_r: bool,
    /// 0: left on both; 1: stereo; 2: right on both; 3: swapped.
    pub channels: i64,
    pub width: Num,
    pub ms_on: bool,
    pub ms: Num,
    pub mono: bool,
    pub bass_mono: bool,
    pub bass_freq: f64,
    pub balance: Num,
    pub gain: Num,
    pub mute: bool,
}

impl Utility {
    pub fn run(&self, mut sound: Stereo, rate: f64, memory: &mut Memory) -> Stereo {
        if self.dc {
            memory.both(&[cookbook(LOW_CUT_12, DC_HZ, 0.0, 0.5, rate)], &mut sound);
        }
        for (side, turned) in sound.iter_mut().zip([self.invert_l, self.invert_r]) {
            if turned {
                side.iter_mut().for_each(|sample| *sample = -*sample);
            }
        }
        match self.channels {
            0 => sound[1] = sound[0].clone(),
            2 => sound[0] = sound[1].clone(),
            3 => sound.swap(0, 1),
            _ => {}
        }
        let gain = if self.mute { Num::One(0.0) } else { self.gain.clone() };
        let shaped = self.mono || self.ms_on || self.bass_mono || !self.width.all(|width| width == 1.0);
        if !(shaped || self.dc || !self.balance.all(|balance| balance == 0.0)) {
            // Only a gain (and switches): one multiplication in single precision, as Live does it.
            for side in &mut sound {
                for (i, sample) in side.iter_mut().enumerate() {
                    *sample = f64::from(*sample as f32 * gain.at(i) as f32);
                }
            }
            return sound;
        }
        let [left, right] = &mut sound;
        for (i, (l, r)) in left.iter_mut().zip(right.iter_mut()).enumerate() {
            let (mut mid, mut side) = ((*l + *r) / 2.0, (*l - *r) / 2.0);
            if self.mono {
                side = 0.0;
            } else if self.ms_on {
                mid *= 1f64.min(2.0 - self.ms.at(i));
                side *= 1f64.min(self.ms.at(i));
            } else {
                side *= self.width.at(i);
            }
            (*l, *r) = (mid, side);
        }
        if self.bass_mono && !self.mono {
            memory.one(&butter_3_high(self.bass_freq, rate), right);
        }
        let place = |balance: f64| {
            let angle = (balance + 1.0) * PI / 4.0;
            (2f64.sqrt() * angle.cos(), 2f64.sqrt() * angle.sin())
        };
        let still = if let Num::One(balance) = self.balance { Some(place(balance)) } else { None };
        for (i, (mid, side)) in left.iter_mut().zip(right).enumerate() {
            let (l, r) = still.unwrap_or_else(|| place(self.balance.at(i)));
            (*mid, *side) = ((*mid + *side) * (l * gain.at(i)), (*mid - *side) * (r * gain.at(i)));
        }
        sound
    }
}
