//! Live's Channel EQ: a high-pass at 80 Hz, a low shelf at 100 Hz, a bell, a high shelf and Output, as the manual says.
//! A guess: the Q of each, and where the high shelf lies.

use std::f64::consts::FRAC_1_SQRT_2;

use serde::{Deserialize, Serialize};

use super::filters::{Biquads, section};
use crate::Stereo;
use crate::biquad::{BELL, HIGH_SHELF, LOW_CUT_12, LOW_SHELF};
use crate::set::Dev;

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct ChannelEq {
    pub cut: bool,
    /// Levels: 1 changes nothing.
    pub low: f64,
    pub mid: f64,
    pub mid_freq: f64,
    pub high: f64,
    pub gain: f64,
}

pub fn read(dev: &Dev) -> Option<ChannelEq> {
    Some(ChannelEq {
        cut: dev.on("HighpassOn"),
        low: dev.number("LowShelfGain", 1.0)?,
        mid: dev.number("MidGain", 1.0)?,
        mid_freq: dev.number("MidFrequency", 1500.0)?,
        high: dev.number("HighShelfGain", 1.0)?,
        gain: dev.number("Gain", 1.0)?,
    })
}

#[derive(Clone, Debug)]
pub struct State {
    rate: f64,
    gain: f64,
    filters: Biquads,
}

impl State {
    pub fn new(set: &ChannelEq, rate: f64, _from: u64) -> State {
        let mut state = State { rate, gain: 1.0, filters: Biquads::default() };
        state.turn(set);
        state
    }

    pub fn late(&self) -> usize {
        0
    }

    pub fn turn(&mut self, set: &ChannelEq) {
        let db = |level: f64| 20.0 * level.max(1e-4).log10();
        // Always the same four, so that each keeps what it holds as the settings move.
        let first =
            if set.cut { section(LOW_CUT_12, 80.0, 0.0, FRAC_1_SQRT_2, self.rate) } else { [1.0, 0.0, 0.0, 0.0, 0.0] };
        self.filters.set(vec![
            first,
            section(LOW_SHELF, 100.0, db(set.low), FRAC_1_SQRT_2, self.rate),
            section(BELL, set.mid_freq, db(set.mid), FRAC_1_SQRT_2, self.rate),
            section(HIGH_SHELF, 5000.0, db(set.high), FRAC_1_SQRT_2, self.rate),
        ]);
        self.gain = set.gain;
    }

    pub fn play(&mut self, sound: &mut Stereo, _key: Option<&Stereo>) {
        for (side, samples) in sound.iter_mut().enumerate() {
            samples.iter_mut().for_each(|sample| *sample = self.filters.step(side, *sample) * self.gain);
        }
    }
}
