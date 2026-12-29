//! Filters whose settings move while they run.

use std::f64::consts::PI;

use crate::biquad::{Section, State, cookbook};

/// Biquads of the cookbook, both sides: a new set of numbers may come at any sample.
#[derive(Clone, Debug, Default)]
pub struct Biquads {
    sections: Vec<Section>,
    states: Vec<State>,
}

impl Biquads {
    pub fn set(&mut self, sections: Vec<Section>) {
        self.states.resize(sections.len(), State::default());
        self.sections = sections;
    }

    /// It holds nothing: silence stays silence.
    pub fn rests(&self, side: usize) -> bool {
        self.states.iter().all(|state| state[side] == [0.0; 2])
    }

    #[inline]
    pub fn step(&mut self, side: usize, mut sample: f64) -> f64 {
        for ([b0, b1, b2, a1, a2], state) in self.sections.iter().zip(&mut self.states) {
            let [z0, z1] = &mut state[side];
            let made = b0 * sample + *z0;
            *z0 = flushed(b1 * sample - a1 * made + *z1);
            *z1 = flushed(b2 * sample - a2 * made);
            sample = made;
        }
        sample
    }
}

/// A number too small to hear as nothing: a processor takes much longer over the very smallest ones, and a filter that
/// dies away in silence would hold them for the rest of the song.
#[inline]
pub fn flushed(held: f64) -> f64 {
    if held.abs() < 1e-18 { 0.0 } else { held }
}

/// `cookbook`, with a frequency that the rate can have.
pub fn section(mode: i64, freq: f64, gain_db: f64, q: f64, rate: f64) -> Section {
    cookbook(mode, freq.clamp(5.0, 0.49 * rate), gain_db, q.max(0.01), rate)
}

/// The step of a filter of one pole.
pub fn one_pole(freq: f64, rate: f64) -> f64 {
    1.0 - (-2.0 * PI * freq.min(0.49 * rate) / rate).exp()
}

/// How much of the way is left after a sample, where a level gets there in so many seconds (to within a third).
pub fn slow(seconds: f64, rate: f64) -> f64 {
    if seconds <= 0.0 { 0.0 } else { (-1.0 / (seconds * rate)).exp() }
}
