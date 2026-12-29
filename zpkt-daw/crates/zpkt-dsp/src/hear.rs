//! What a question about the sound needs (`zpkt daw hear`): how loud a stretch is, how its energy is spread, and how one
//! sound stands against another while it plays. Nothing is rounded here. Each is held against `zpkt.audio.meters` and
//! against sounds whose answer is known (`tests/daw/test_hear.py`).

use std::f64::consts::PI;

use crate::measure::{self, Sides};

/// Four windows a tenth of a second long, at 44.1 kHz: short enough for one hit of a kick, long enough to tell 30 Hz from 60.
/// A hit that is shorter than the window reads weaker than it is: by 1.6 dB at 80 ms.
const HIT: f64 = 4096.0 / 44100.0;
/// A sound plays where it is at most so far under its loudest moments.
const PLAYS_DB: f64 = 10.0;

/// Integrated loudness in LUFS (BS.1770, as `meters.loudness.integrated`). None: silent, or shorter than 0.4 s.
pub fn loudness(sides: Sides, rate: f64) -> Option<f64> {
    let (block, step) = ((0.4 * rate).round_ties_even() as usize, (0.1 * rate).round_ties_even() as usize);
    let frames = sides[0].len();
    if frames < block {
        return None;
    }
    let mut heard = vec![0.0; (frames - block) / step + 1];
    let weighted = measure::weighted_sides(sides, rate);
    for side in weighted {
        let mut so_far = Vec::with_capacity(frames + 1);
        so_far.push(0.0);
        let mut sum = 0.0;
        for sample in side {
            sum += sample * sample;
            so_far.push(sum);
        }
        for (n, heard) in heard.iter_mut().enumerate() {
            *heard += (so_far[n * step + block] - so_far[n * step]) / block as f64;
        }
    }
    let level = |power: f64| measure::LUFS_OFFSET + 10.0 * power.log10();
    let mean = |over: f64| {
        let some: Vec<f64> = heard.iter().copied().filter(|power| level(*power) > over).collect();
        some.iter().sum::<f64>() / some.len() as f64
    };
    let found = level(mean((level(mean(-70.0)) - 10.0).max(-70.0)));
    found.is_finite().then_some(found)
}

/// The true peak in dB. The stretch is cut out of a song, so its ends are not taken for steps to silence.
pub fn peak(sides: Sides, rate: f64) -> Option<f64> {
    measure::true_peak_of(sides, rate, false)
}

/// The power at each frequency, in parts that add up to the mean square of a side.
pub struct Spectrum {
    power: Vec<f64>,
    each: f64,
}

pub fn db(power: f64) -> f64 {
    if power > 1e-14 { 10.0 * power.log10() } else { -140.0 }
}

impl Spectrum {
    pub fn of(sides: Sides, rate: f64) -> Spectrum {
        let power = measure::powers(sides);
        let each = rate / (2.0 * (power.len() - 1) as f64);
        Spectrum { power, each }
    }

    /// The power from one frequency to another. A bin that an edge cuts counts in part.
    pub fn between(&self, from: f64, to: f64) -> f64 {
        let part = |bin: usize| {
            let (low, high) = ((bin as f64 - 0.5) * self.each, (bin as f64 + 0.5) * self.each);
            ((high.min(to) - low.max(from)) / self.each).clamp(0.0, 1.0)
        };
        let (first, last) = ((from / self.each - 1.0).max(0.0) as usize, (to / self.each + 2.0) as usize);
        (first..last.min(self.power.len())).map(|bin| self.power[bin] * part(bin)).sum()
    }

    /// Where the sound stands out most from what is around it: the frequency, and by how much in dB. A sixth of an octave
    /// against the octave around it, both by the power that each hertz has.
    pub fn stands_out(&self, from: f64, to: f64) -> Option<(f64, f64)> {
        let dense = |hz: f64, wide: f64| {
            let (low, high) = (hz * 2f64.powf(-wide / 2.0), hz * 2f64.powf(wide / 2.0));
            self.between(low, high) / (high - low)
        };
        let steps = ((to / from).log2() * 24.0).round() as usize;
        let at = (0..=steps).map(|n| from * 2f64.powf(n as f64 / 24.0));
        let found = at.map(|hz| (hz, db(dense(hz, 1.0 / 6.0)) - db(dense(hz, 1.0))));
        found.filter(|(hz, _)| dense(*hz, 1.0) > 1e-16).max_by(|a, b| a.1.total_cmp(&b.1))
    }

    /// The loudest frequency there.
    pub fn top(&self, from: f64, to: f64) -> f64 {
        let bins = ((from / self.each).ceil() as usize)..=((to / self.each) as usize).min(self.power.len() - 1);
        let best = bins.max_by(|a, b| self.power[*a].total_cmp(&self.power[*b]));
        best.map_or((from * to).sqrt(), |bin| bin as f64 * self.each)
    }
}

/// The sides against the middle in dB, for the whole of it and between these frequencies.
pub fn width(sides: Sides, rate: f64, bands: &[(f64, f64)]) -> Option<(f64, Vec<f64>)> {
    let [left, right] = sides else { return None };
    let both = |sign: f64| vec![left.iter().zip(right).map(|(l, r)| (l + sign * r) / 2.0).collect::<Vec<f64>>()];
    let (middle, side) = (Spectrum::of(&both(1.0), rate), Spectrum::of(&both(-1.0), rate));
    let of = |from: f64, to: f64| db(side.between(from, to)) - db(middle.between(from, to));
    Some((of(20.0, 20000.0), bands.iter().map(|(from, to)| of(*from, *to)).collect()))
}

/// The moments in which a sound plays, and what is there: of itself, and of any other sound of the same length. A moment
/// counts by the sound's energy in it, so one that holds only the end of a hit counts little.
pub struct Moments {
    long: usize,
    /// Where each begins, and its share of all.
    frames: Vec<(usize, f64)>,
}

impl Moments {
    /// None: it is silent.
    pub fn of(sides: Sides, rate: f64) -> Option<Moments> {
        let long = ((HIT * rate).log2().round() as u32).clamp(8, 16);
        let long = 1usize << long;
        let hop = long / 4;
        let count = sides[0].len().saturating_sub(long) / hop + 1;
        let energy = |n: usize| -> f64 {
            let part =
                |side: &Vec<f64>| -> f64 { side.iter().skip(n * hop).take(long).map(|sample| sample * sample).sum() };
            sides.iter().map(part).sum()
        };
        let each: Vec<f64> = (0..count).map(energy).collect();
        let mut sorted = each.clone();
        sorted.sort_by(f64::total_cmp);
        let loud = sorted[(sorted.len() - 1) * 19 / 20].max(sorted[sorted.len() - 1] * 0.1);
        if loud / (long as f64) < 1e-9 {
            return None;
        }
        let least = loud * 10f64.powf(-PLAYS_DB / 10.0);
        let some: Vec<(usize, f64)> = (0..count).filter(|n| each[*n] >= least).map(|n| (n * hop, each[n])).collect();
        let all: f64 = some.iter().map(|(_, energy)| energy).sum();
        Some(Moments { long, frames: some.into_iter().map(|(start, energy)| (start, energy / all)).collect() })
    }

    /// The power of a sound at each frequency in these moments alone.
    pub fn heard(&self, sides: Sides, rate: f64) -> Spectrum {
        let long = self.long;
        let transform = realfft::RealFftPlanner::<f64>::new().plan_fft_forward(long);
        let window: Vec<f64> = (0..long).map(|n| 0.5 - 0.5 * (2.0 * PI * n as f64 / long as f64).cos()).collect();
        let (mut part, mut spectrum) = (transform.make_input_vec(), transform.make_output_vec());
        let mut scratch = transform.make_scratch_vec();
        let mut power = vec![0.0; long / 2 + 1];
        for side in sides {
            for (start, share) in &self.frames {
                for (n, (sample, window)) in part.iter_mut().zip(&window).enumerate() {
                    *sample = side.get(start + n).copied().unwrap_or(0.0) * window;
                }
                if transform.process_with_scratch(&mut part, &mut spectrum, &mut scratch).is_ok() {
                    power.iter_mut().zip(&spectrum).for_each(|(power, bin)| *power += share * bin.norm_sqr());
                }
            }
        }
        // Parseval: both halves of the spectrum, the window's own power, and the mean of the sides.
        let scale = 2.0 / (long as f64 * 0.375 * long as f64 * sides.len() as f64);
        power.iter_mut().for_each(|power| *power *= scale);
        Spectrum { power, each: rate / long as f64 }
    }
}
