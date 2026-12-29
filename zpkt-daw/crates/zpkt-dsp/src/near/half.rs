//! Twice and four times the rate and back, by half-band filters with a straight phase: for what bends a sound, so that
//! the overtones it makes past half the rate don't fold back.

use std::f64::consts::PI;

/// A half-band low-pass of `4 * half - 1` taps. Every second one is nothing, but for the one in the middle.
#[derive(Clone, Debug)]
struct Band {
    /// The taps beside the middle, from the nearest on.
    taps: Vec<f64>,
}

/// The modified Bessel function of order nothing.
fn bessel(x: f64) -> f64 {
    let (mut sum, mut term) = (1.0, 1.0);
    for k in 1..40 {
        term *= (x / 2.0 / f64::from(k)).powi(2);
        sum += term;
    }
    sum
}

impl Band {
    fn new(half: usize, beta: f64) -> Band {
        let long = 2.0 * half as f64;
        let mut taps: Vec<f64> = (0..half)
            .map(|n| {
                let at = (2 * n + 1) as f64;
                let window = bessel(beta * (1.0 - (at / long).powi(2)).sqrt()) / bessel(beta);
                (PI * at / 2.0).sin() / (PI * at) * window
            })
            .collect();
        let sum: f64 = taps.iter().sum(); // both sides of the middle add up to a half
        taps.iter_mut().for_each(|tap| *tap *= 0.25 / sum);
        Band { taps }
    }

    /// Everything but the middle tap, over a row of samples that are two apart.
    #[inline(always)]
    fn beside(&self, held: &[f64]) -> f64 {
        let (old, new) = held.split_at(self.taps.len());
        self.taps.iter().zip(old.iter().rev().zip(new)).map(|(tap, (a, b))| tap * (a + b)).sum()
    }
}

/// The last samples, as one row: written twice, so that a stretch of them is always in one piece.
#[derive(Clone, Debug)]
struct Line {
    held: Vec<f64>,
    long: usize,
    at: usize,
}

impl Line {
    fn new(long: usize) -> Line {
        Line { held: vec![0.0; 2 * long], long, at: 0 }
    }

    /// The new sample goes in, and out come the last ones, the oldest first.
    #[inline(always)]
    fn push(&mut self, sample: f64) -> &[f64] {
        self.held[self.at] = sample;
        self.held[self.at + self.long] = sample;
        self.at += 1;
        if self.at == self.long {
            self.at = 0;
        }
        &self.held[self.at..self.at + self.long]
    }
}

/// One step up: a sample in, two out.
#[derive(Clone, Debug)]
struct Up {
    band: Band,
    line: Line,
}

impl Up {
    fn new((half, beta): (usize, f64)) -> Up {
        Up { band: Band::new(half, beta), line: Line::new(2 * half) }
    }

    #[inline(always)]
    fn step(&mut self, sample: f64) -> [f64; 2] {
        let held = self.line.push(sample);
        [2.0 * self.band.beside(held), held[self.band.taps.len()]]
    }
}

/// One step down: two samples in, one out.
#[derive(Clone, Debug)]
struct Down {
    band: Band,
    /// The middle tap falls on the first of the two samples, and the others on the second. Or the other way round.
    first: bool,
    middle: Line,
    beside: Line,
}

impl Down {
    fn new((half, beta): (usize, f64), first: bool) -> Down {
        let middle = Line::new(half + usize::from(!first));
        Down { band: Band::new(half, beta), first, middle, beside: Line::new(2 * half) }
    }

    #[inline(always)]
    fn step(&mut self, [one, other]: [f64; 2]) -> f64 {
        let (middle, beside) = if self.first { (one, other) } else { (other, one) };
        0.5 * self.middle.push(middle)[0] + self.band.beside(self.beside.push(beside))
    }
}

/// A sample goes up to four times the rate, is bent there, and comes back.
#[derive(Clone, Debug)]
pub struct Four {
    up: [Up; 2],
    down: [Down; 2],
}

const STEEP: (usize, f64) = (24, 8.0);
const SHORT: (usize, f64) = (6, 7.0);

impl Default for Four {
    fn default() -> Four {
        Four {
            up: [Up::new(STEEP), Up::new(SHORT)],
            // One of them a step earlier, so that all of it is late by whole samples.
            down: [Down::new(SHORT, false), Down::new(STEEP, true)],
        }
    }
}

impl Four {
    #[inline(always)]
    pub fn bend(&mut self, sample: f64, mut curve: impl FnMut(f64) -> f64) -> f64 {
        let mut twice = [0.0; 2];
        for (out, sample) in twice.iter_mut().zip(self.up[0].step(sample)) {
            *out = self.down[0].step(self.up[1].step(sample).map(&mut curve));
        }
        self.down[1].step(twice)
    }
}

/// So many samples late is what comes back: twice the middle of the steep filter, and the middle of the short one less
/// that one step, at twice the rate.
pub const LATE: usize = (2 * (2 * STEEP.0 - 1) + (2 * SHORT.0 - 1) - 1) / 2;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn it_is_late_and_nothing_else() {
        let mut four = Four::default();
        let sound: Vec<f64> =
            (0..4000).map(|n| (f64::from(n) * 0.31).sin() + 0.4 * (f64::from(n) * 1.9).sin()).collect();
        let made: Vec<f64> = sound.iter().map(|sample| four.bend(*sample, |x| x)).collect();
        let far = |late: usize| (500..3500).map(|n| (made[n + late] - sound[n]).abs()).fold(0.0, f64::max);
        let best = (0..200).min_by(|a, b| far(*a).total_cmp(&far(*b))).unwrap();
        eprintln!("late {best}: {}", far(best));
        assert!(far(best) < 1e-4, "{} at {best}", far(best));
        assert_eq!(best, LATE);
    }
}
