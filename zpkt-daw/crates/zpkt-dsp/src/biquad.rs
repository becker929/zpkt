//! Filters: the Audio EQ Cookbook's biquads (`native.cookbook`), scipy's `sosfilt` and its third-order `butter`.

use std::f64::consts::PI;

use crate::{Memory, Stereo};

pub const LOW_CUT_48: i64 = 0;
pub const LOW_CUT_12: i64 = 1;
pub const LOW_SHELF: i64 = 2;
pub const BELL: i64 = 3;
pub const NOTCH: i64 = 4;
pub const HIGH_SHELF: i64 = 5;
pub const HIGH_CUT_12: i64 = 6;
pub const HIGH_CUT_48: i64 = 7;

/// b0 b1 b2 a1 a2 (a0 is 1).
pub type Section = [f64; 5];

/// What a section keeps, for each side.
pub type State = [[f64; 2]; 2];

/// One biquad of the cookbook. The modes of 48 dB are made of several (`eq8`).
pub fn cookbook(mode: i64, freq: f64, gain_db: f64, q: f64, rate: f64) -> Section {
    let w = 2.0 * PI * freq / rate;
    let (cs, alpha, a) = (w.cos(), w.sin() / (2.0 * q), crate::pow(10.0, gain_db / 40.0));
    let (b, den) = match mode {
        LOW_CUT_12 => (
            [(1.0 + cs) / 2.0, -(1.0 + cs), (1.0 + cs) / 2.0], //
            [1.0 + alpha, -2.0 * cs, 1.0 - alpha],
        ),
        HIGH_CUT_12 => ([(1.0 - cs) / 2.0, 1.0 - cs, (1.0 - cs) / 2.0], [1.0 + alpha, -2.0 * cs, 1.0 - alpha]),
        BELL => ([1.0 + alpha * a, -2.0 * cs, 1.0 - alpha * a], [1.0 + alpha / a, -2.0 * cs, 1.0 - alpha / a]),
        NOTCH => ([1.0, -2.0 * cs, 1.0], [1.0 + alpha, -2.0 * cs, 1.0 - alpha]),
        LOW_SHELF | HIGH_SHELF => {
            let s = 2.0 * a.sqrt() * alpha;
            let (up, down) = (a + 1.0, a - 1.0);
            if mode == LOW_SHELF {
                (
                    [a * (up - down * cs + s), 2.0 * a * (down - up * cs), a * (up - down * cs - s)],
                    [up + down * cs + s, -2.0 * (down + up * cs), up + down * cs - s],
                )
            } else {
                (
                    [a * (up + down * cs + s), -2.0 * a * (down + up * cs), a * (up + down * cs - s)],
                    [up - down * cs + s, 2.0 * (down - up * cs), up - down * cs - s],
                )
            }
        }
        _ => unreachable!("no cookbook filter for band mode {mode}"),
    };
    [b[0] / den[0], b[1] / den[0], b[2] / den[0], den[1] / den[0], den[2] / den[0]]
}

/// One step of a section (the transposed direct form II, as scipy's `sosfilt` has it).
#[inline(always)]
fn step(section: &Section, state: &mut [f64; 2], x: f64) -> f64 {
    // The scipy that is made for Apple's processors rounds a product and its sum once, not twice: its compiler does so.
    if cfg!(target_arch = "aarch64") { fused(section, state, x) } else { plain(section, state, x) }
}

#[inline(always)]
fn plain(&[b0, b1, b2, a1, a2]: &Section, [z0, z1]: &mut [f64; 2], x: f64) -> f64 {
    let y = b0 * x + *z0;
    *z0 = b1 * x - a1 * y + *z1;
    *z1 = b2 * x - a2 * y;
    y
}

/// Read in the machine code of scipy 1.18.1: `fmadd` where a sum follows `b`'s product, and `fmul` for `a`'s.
#[inline(always)]
fn fused(&[b0, b1, b2, a1, a2]: &Section, [z0, z1]: &mut [f64; 2], x: f64) -> f64 {
    let y = b0.mul_add(x, *z0);
    *z0 = b1.mul_add(x, -(a1 * y)) + *z1;
    *z1 = b2.mul_add(x, -(a2 * y));
    y
}

/// One side through sections, one after another, each with its state (`side` of it). Sample by sample and not section
/// by section: the processor then works on several sections at once.
pub fn run(sections: &[Section], state: &mut [State], side: usize, sound: &mut [f64]) {
    for sample in sound {
        for (section, state) in sections.iter().zip(state.iter_mut()) {
            *sample = step(section, &mut state[side], *sample);
        }
    }
}

/// Both sides through the same sections, at once.
pub fn run_both(sections: &[Section], state: &mut [State], [left, right]: [&mut [f64]; 2]) {
    for (l, r) in left.iter_mut().zip(right) {
        let mut both = [*l, *r];
        for (section, state) in sections.iter().zip(state.iter_mut()) {
            for (sample, state) in both.iter_mut().zip(state) {
                *sample = step(section, state, *sample);
            }
        }
        [*l, *r] = both;
    }
}

impl Memory {
    /// The states of the filter whose turn it is: nothing the first time.
    pub(crate) fn filter(&mut self, sections: usize) -> &mut Vec<State> {
        if self.turn == self.filters.len() {
            self.filters.push(vec![State::default(); sections]);
        }
        self.turn += 1;
        &mut self.filters[self.turn - 1]
    }

    /// Both sides through the same sections (none: nothing is done, and nothing kept).
    pub(crate) fn both(&mut self, sections: &[Section], sound: &mut Stereo) {
        if !sections.is_empty() {
            run_both(sections, self.filter(sections.len()), sound.each_mut().map(Vec::as_mut_slice));
        }
    }

    pub(crate) fn one(&mut self, sections: &[Section], sound: &mut [f64]) {
        if !sections.is_empty() {
            run(sections, self.filter(sections.len()), 0, sound);
        }
    }
}

/// `scipy.signal.butter(3, freq, "highpass", fs=rate, output="sos")`: a section of one pole, then one of two.
pub fn butter_3_high(freq: f64, rate: f64) -> [Section; 2] {
    let warped = 4.0 * (PI * (2.0 * freq / rate) / 2.0).tan();
    // The analog poles are -1 and e^(±2πi/3); as a high-pass each is `warped` over it; then the bilinear transform.
    let real = {
        let p = -warped;
        (4.0 + p) / (4.0 - p)
    };
    let (re, im) = (-warped * (PI / 3.0).cos(), warped * (PI / 3.0).sin());
    let (up, down) = ((4.0 + re, im), (4.0 - re, -im));
    let size = down.0 * down.0 + down.1 * down.1;
    let (zr, zi) = ((up.0 * down.0 + up.1 * down.1) / size, (up.1 * down.0 - up.0 * down.1) / size);
    let gain = 64.0 / ((4.0 + warped) * size);
    [[gain, -gain, 0.0, -real, 0.0], [1.0, -2.0, 1.0, -2.0 * zr, zr * zr + zi * zi]]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn both_ways_to_round_are_the_same_filter() {
        let section = cookbook(BELL, 900.0, 7.0, 1.2, 44_100.0);
        let (mut one, mut other) = ([0.0; 2], [0.0; 2]);
        let (mut apart, mut same) = (0.0_f64, 0);
        for n in 0..10_000 {
            let x = (f64::from(n) * 0.37).sin() * 0.5;
            let (a, b) = (plain(&section, &mut one, x), fused(&section, &mut other, x));
            apart = apart.max((a - b).abs());
            same += i32::from(a == b);
        }
        assert!(apart < 1e-14, "{apart}");
        assert!(same < 10_000, "they round in the same way, so nothing was tried");
    }
}
