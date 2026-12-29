//! EQ Eight (`native.run_eq8`, `native._moving_eq8`).

use std::collections::HashMap;

use serde::Deserialize;

use crate::biquad::{
    self, BELL, HIGH_CUT_12, HIGH_CUT_48, HIGH_SHELF, LOW_CUT_12, LOW_CUT_48, LOW_SHELF, Section, State,
};
use crate::{Memory, Stereo};

const STEEP_Q: f64 = 0.6060485; // measured: the 48 dB cuts' section Qs grow by this per decade of Q

#[derive(Clone, Debug, Default, Deserialize, PartialEq)]
pub struct Band {
    /// Which of the eight it is, where that matters (`Moving`).
    #[serde(default, rename = "band")]
    pub number: usize,
    pub mode: i64,
    pub freq: f64,
    pub gain: f64,
    pub q: f64,
}

#[derive(Clone, Debug, Default, Deserialize, PartialEq)]
pub struct Eq8 {
    /// 0: the same on both sides; 1: left and right; 2: middle and side.
    pub channels: i64,
    pub scale: f64,
    pub gain_db: f64,
    #[serde(default)]
    pub adaptive: bool,
    #[serde(default)]
    pub factor: f64,
    #[serde(default)]
    pub shelves: bool,
    #[serde(default)]
    pub legacy: bool,
    pub bands: Vec<Band>,
    #[serde(default)]
    pub bands_b: Vec<Band>,
}

fn root_half() -> f64 {
    1.0 / 2f64.sqrt()
}

impl Eq8 {
    pub fn known(&self) -> bool {
        let fits = |band: &Band| (0..=7).contains(&band.mode) && band.q > 0.0 && band.freq > 0.0;
        (0..=2).contains(&self.channels) && self.bands.iter().chain(&self.bands_b).all(fits)
    }

    /// The biquads of one band: none when it does nothing.
    fn sections(&self, band: &Band, rate: f64, out: &mut Vec<Section>) {
        let (mode, freq, mut q) = (band.mode, band.freq, band.q);
        let gain = band.gain * self.scale;
        if mode == LOW_CUT_48 || mode == HIGH_CUT_48 {
            let k = 1.0 + STEEP_Q * (q / root_half()).log10();
            let one = if mode == LOW_CUT_48 { LOW_CUT_12 } else { HIGH_CUT_12 };
            out.extend((0..4).map(|n| {
                let section = 1.0 / (2.0 * (std::f64::consts::PI * f64::from(2 * n + 1) / 16.0).cos());
                biquad::cookbook(one, freq, 0.0, section * k, rate)
            }));
            return;
        }
        let shelf = mode == LOW_SHELF || mode == HIGH_SHELF;
        if (mode == BELL || shelf) && gain == 0.0 {
            return;
        }
        if shelf {
            q = if self.legacy { q / 4.0 } else { root_half() + (q + 1.0 - root_half()).log10() };
        }
        if self.adaptive && (mode == BELL || (shelf && self.shelves)) {
            q *= self.factor.powf(gain.abs() - 6.0);
        }
        out.push(biquad::cookbook(mode, freq, gain, q, rate));
    }

    fn all(&self, bands: &[Band], rate: f64) -> Vec<Section> {
        let mut out = Vec::new();
        bands.iter().for_each(|band| self.sections(band, rate, &mut out));
        out
    }

    /// The output gain is a multiplication in single precision, as Live does it: with no band on, the result is Live's
    /// bit for bit.
    fn at_last(&self, sound: &mut Stereo) {
        if self.gain_db != 0.0 {
            let gain = crate::pow(10.0, self.gain_db / 20.0) as f32;
            sound.iter_mut().flatten().for_each(|sample| *sample = f64::from(*sample as f32 * gain));
        }
    }

    pub fn run(&self, mut sound: Stereo, rate: f64, memory: &mut Memory) -> Stereo {
        let first = self.all(&self.bands, rate);
        if self.channels == 0 {
            memory.both(&first, &mut sound);
        } else {
            let second = self.all(&self.bands_b, rate);
            if self.channels == 2 {
                to_middle(&mut sound);
            }
            memory.one(&first, &mut sound[0]);
            memory.one(&second, &mut sound[1]);
            if self.channels == 2 {
                from_middle(&mut sound);
            }
        }
        self.at_last(&mut sound);
        sound
    }
}

fn to_middle([left, right]: &mut Stereo) {
    for (l, r) in left.iter_mut().zip(right) {
        (*l, *r) = ((*l + *r) / 2.0, (*l - *r) / 2.0);
    }
}

fn from_middle([mid, side]: &mut Stereo) {
    for (m, s) in mid.iter_mut().zip(side) {
        (*m, *s) = (*m + *s, *m - *s);
    }
}

/// An EQ Eight whose settings move: every stretch has settings of its own, and each filter keeps its state. A band that
/// was not there starts from nothing; one that is gone, or whose gain is nothing, is forgotten.
#[derive(Default)]
pub struct Moving {
    /// By the settings it has (0: the first, 1: the second), the band's number, and which of its sections it is.
    states: HashMap<(u8, usize, usize), (State, bool)>,
    sections: Vec<Section>,
    together: bool,
}

impl Moving {
    pub fn play(&mut self, eq: &Eq8, sound: &mut Stereo, rate: f64) {
        if self.together != (eq.channels == 0) {
            self.together = !self.together; // filters of both sides are not those of one
            self.states.clear();
        }
        if eq.channels == 2 {
            to_middle(sound);
        }
        let [left, right] = sound;
        if eq.channels == 0 {
            self.through(eq, 0, rate, &mut [left, right]);
        } else {
            self.through(eq, 0, rate, &mut [left]);
            self.through(eq, 1, rate, &mut [right]);
        }
        if eq.channels == 2 {
            from_middle(sound);
        }
        self.states.retain(|_, (_, used)| std::mem::take(used));
        eq.at_last(sound);
    }

    fn through(&mut self, eq: &Eq8, which: u8, rate: f64, sides: &mut [&mut Vec<f64>]) {
        for band in if which == 0 { &eq.bands } else { &eq.bands_b } {
            self.sections.clear();
            eq.sections(band, rate, &mut self.sections);
            for (n, section) in self.sections.iter().enumerate() {
                let (state, used) = self.states.entry((which, band.number, n)).or_default();
                *used = true;
                for (side, sound) in sides.iter_mut().enumerate() {
                    biquad::run(std::slice::from_ref(section), std::slice::from_mut(state), side, sound);
                }
            }
        }
    }
}
