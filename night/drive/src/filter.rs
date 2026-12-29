//! Filters of the first and second order, in a row, for the left and right side at once.

use std::f64::consts::PI;

pub type Both = [f64; 2];

/// A filter with its frequencies in Hz.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Filter {
    /// First order: 6 dB an octave.
    LowCut(f64),
    HighCut(f64),
    /// First order: from `low` times far below to `high` times far above. The frequency is the middle of the two.
    Shelf {
        low: f64,
        high: f64,
        hz: f64,
    },
    /// Second order: 12 dB an octave.
    LowCut2 {
        hz: f64,
        q: f64,
    },
    HighCut2 {
        hz: f64,
        q: f64,
    },
    /// Second order: `low` times below the frequency, as it was above. The one with 1 / `low` undoes it.
    LowShelf2 {
        low: f64,
        hz: f64,
    },
}

/// b0 b1 b2 a1 a2 (a0 is 1).
pub type Section = [f64; 5];

impl Filter {
    /// Put from s into z by the bilinear transform, with the filter's frequency kept in place.
    pub fn section(self, rate: f64) -> Section {
        let at = |hz: f64| (PI * hz.clamp(1e-3, 0.49 * rate) / rate).tan();
        // (b0 s + b1) / (s + a1)
        let first = |b0: f64, b1: f64, a1: f64| {
            let a = 1.0 + a1;
            [(b0 + b1) / a, (b1 - b0) / a, 0.0, (a1 - 1.0) / a, 0.0]
        };
        match self {
            Filter::LowCut(hz) => first(1.0, 0.0, at(hz)),
            Filter::HighCut(hz) => first(0.0, at(hz), at(hz)),
            Filter::Shelf { low, high, hz } => {
                let ratio = (high / low).sqrt();
                first(high, high * at(hz / ratio), at(hz * ratio))
            }
            Filter::LowCut2 { hz, q } => second([1.0, -2.0, 1.0], at(hz), q),
            Filter::HighCut2 { hz, q } => second([1.0, 2.0, 1.0].map(|b| b * at(hz) * at(hz)), at(hz), q),
            Filter::LowShelf2 { low, hz } => {
                // The zeros lie at one frequency and the poles at another, both with a q of the root of a half.
                let (above, below, root) = (at(hz) * low.powf(0.25), at(hz) / low.powf(0.25), 2f64.sqrt());
                let b = [1.0 + root * above, 2.0 * above * above - 2.0, 1.0 - root * above];
                let a = above * above;
                second([b[0] + a, b[1], b[2] + a], below, 0.5f64.sqrt())
            }
        }
    }
}

fn second(b: [f64; 3], w: f64, q: f64) -> Section {
    let a = 1.0 + w / q + w * w;
    [b[0] / a, b[1] / a, b[2] / a, 2.0 * (w * w - 1.0) / a, (1.0 - w / q + w * w) / a]
}

/// Filters in a row, and what they remember.
#[derive(Clone, Debug, Default)]
pub struct Row {
    sections: Vec<Section>,
    held: Vec<[Both; 2]>,
}

impl Row {
    pub fn new(filters: &[Filter], rate: f64) -> Row {
        let mut sections: Vec<Section> = Vec::new();
        let mut half: Option<usize> = None;
        for section in filters.iter().map(|filter| filter.section(rate)) {
            let first = section[2] == 0.0 && section[4] == 0.0;
            match half {
                // Two of the first order make one of the second, at half the work.
                Some(at) if first => {
                    let ([a0, a1, _, a, _], [b0, b1, _, b, _]) = (sections[at], section);
                    sections[at] = [a0 * b0, a0 * b1 + a1 * b0, a1 * b1, a + b, a * b];
                    half = None;
                }
                _ => {
                    if first {
                        half = Some(sections.len());
                    }
                    sections.push(section);
                }
            }
        }
        let held = vec![[[0.0; 2]; 2]; sections.len()];
        Row { sections, held }
    }

    pub fn run(&mut self, sound: &mut [Both]) {
        let mut at = 0;
        while at < self.sections.len() {
            at += match self.sections.len() - at {
                1 => self.some::<1>(at, sound),
                2 => self.some::<2>(at, sound),
                3 => self.some::<3>(at, sound),
                _ => self.some::<4>(at, sound),
            };
        }
    }

    /// `N` sections in one pass, so the processor works on several at a time.
    fn some<const N: usize>(&mut self, at: usize, sound: &mut [Both]) -> usize {
        let sections: [Section; N] = std::array::from_fn(|i| self.sections[at + i]);
        let mut held: [[Both; 2]; N] = std::array::from_fn(|i| self.held[at + i]);
        for sample in sound {
            let mut x = *sample;
            for (&[b0, b1, b2, a1, a2], [z0, z1]) in sections.iter().zip(&mut held) {
                let y = [b0 * x[0] + z0[0], b0 * x[1] + z0[1]];
                *z0 = [b1 * x[0] - a1 * y[0] + z1[0], b1 * x[1] - a1 * y[1] + z1[1]];
                *z1 = [b2 * x[0] - a2 * y[0], b2 * x[1] - a2 * y[1]];
                x = y;
            }
            *sample = x;
        }
        self.held[at..at + N].copy_from_slice(&held);
        N
    }

    /// All that it remembers.
    pub fn memory(&mut self) -> impl Iterator<Item = &mut f64> {
        self.held.iter_mut().flatten().flatten()
    }
}

/// Takes a sound apart into what lies below a frequency and what lies above, at 24 dB an octave (Linkwitz and Riley's
/// filters). The two together are as loud as the sound at every frequency.
#[derive(Clone, Debug)]
pub struct Split {
    low: Section,
    high: Section,
    /// The first half of both filters, which have the same poles, and then the second half of each.
    first: [Both; 2],
    held: [[Both; 2]; 2],
}

impl Split {
    pub fn new(hz: f64, rate: f64) -> Split {
        let q = 0.5f64.sqrt();
        let (low, high) = (Filter::HighCut2 { hz, q }.section(rate), Filter::LowCut2 { hz, q }.section(rate));
        Split { low, high, first: Default::default(), held: Default::default() }
    }

    pub fn run(&mut self, sound: &[Both], lows: &mut Vec<Both>, highs: &mut Vec<Both>) {
        lows.resize(sound.len(), [0.0; 2]);
        highs.resize(sound.len(), [0.0; 2]);
        let ([l0, l1, l2, a1, a2], [h0, h1, h2, ..]) = (self.low, self.high);
        let [mut w1, mut w2] = self.first;
        let [[mut p1, mut p2], [mut q1, mut q2]] = self.held;
        for ((x, low), high) in sound.iter().zip(lows).zip(highs) {
            for i in 0..2 {
                let w = x[i] - a1 * w1[i] - a2 * w2[i];
                let (below, above) = (l0 * w + l1 * w1[i] + l2 * w2[i], h0 * w + h1 * w1[i] + h2 * w2[i]);
                (w2[i], w1[i]) = (w1[i], w);
                low[i] = l0 * below + p1[i];
                p1[i] = l1 * below - a1 * low[i] + p2[i];
                p2[i] = l2 * below - a2 * low[i];
                high[i] = h0 * above + q1[i];
                q1[i] = h1 * above - a1 * high[i] + q2[i];
                q2[i] = h2 * above - a2 * high[i];
            }
        }
        self.first = [w1, w2];
        self.held = [[p1, p2], [q1, q2]];
    }

    pub fn memory(&mut self) -> impl Iterator<Item = &mut f64> {
        self.first.iter_mut().chain(self.held.iter_mut().flatten()).flatten()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// How loud a tone comes out, against how loud it went in.
    fn gain(filters: &[Filter], hz: f64) -> f64 {
        let rate = 176_400.0;
        let mut row = Row::new(filters, rate);
        let mut sound: Vec<Both> = (0..176_400).map(|i| [(2.0 * PI * hz * f64::from(i) / rate).sin(); 2]).collect();
        row.run(&mut sound);
        sound[88_200..].iter().map(|v| v[0].abs()).fold(0.0, f64::max)
    }

    #[test]
    fn filters_do_what_they_are_called() {
        let q = 0.5f64.sqrt();
        for (filter, hz, want) in [
            (Filter::LowCut(100.0), 100.0, q),
            (Filter::HighCut(100.0), 100.0, q),
            (Filter::LowCut2 { hz: 300.0, q }, 300.0, q),
            (Filter::HighCut2 { hz: 300.0, q }, 300.0, q),
            (Filter::HighCut2 { hz: 300.0, q }, 3000.0, 0.01),
            (Filter::Shelf { low: 0.25, high: 4.0, hz: 1000.0 }, 1000.0, 1.0),
            (Filter::Shelf { low: 0.25, high: 4.0, hz: 1000.0 }, 5.0, 0.25),
            (Filter::LowShelf2 { low: 0.25, hz: 300.0 }, 5.0, 0.25),
            (Filter::LowShelf2 { low: 0.25, hz: 300.0 }, 300.0, 0.5),
            (Filter::LowShelf2 { low: 0.25, hz: 300.0 }, 9000.0, 1.0),
        ] {
            let got = gain(&[filter], hz);
            assert!((got / want - 1.0).abs() < 0.01, "{filter:?} at {hz}: {got}");
        }
    }

    #[test]
    fn pairs_sound_as_the_two_do() {
        let two = [Filter::LowCut(50.0), Filter::Shelf { low: 1.0, high: 3.0, hz: 2000.0 }];
        assert_eq!(Row::new(&two, 176_400.0).sections.len(), 1);
        for hz in [40.0, 1500.0] {
            let apart = gain(&two[..1], hz) * gain(&two[1..], hz);
            assert!((gain(&two, hz) / apart - 1.0).abs() < 1e-3);
        }
    }

    #[test]
    fn a_low_shelf_undoes_its_opposite() {
        let pair = [Filter::LowShelf2 { low: 0.25, hz: 300.0 }, Filter::LowShelf2 { low: 4.0, hz: 300.0 }];
        for hz in [40.0, 300.0, 700.0] {
            assert!((gain(&pair, hz) - 1.0).abs() < 1e-4);
        }
    }

    #[test]
    fn a_split_is_two_filters_twice() {
        let (hz, q, rate) = (330.0, 0.5f64.sqrt(), 176_400.0);
        let sound: Vec<Both> =
            (0..5000).map(|i| [((i * i) % 977) as f64 / 977.0 - 0.5, (i % 13) as f64 / 13.0]).collect();
        let (mut lows, mut highs) = (Vec::new(), Vec::new());
        Split::new(hz, rate).run(&sound, &mut lows, &mut highs);
        for (made, filter) in [(lows, Filter::HighCut2 { hz, q }), (highs, Filter::LowCut2 { hz, q })] {
            let mut want = sound.clone();
            Row::new(&[filter; 2], rate).run(&mut want);
            assert!(made.iter().flatten().zip(want.iter().flatten()).all(|(a, b)| (a - b).abs() < 1e-9));
        }
    }
}
