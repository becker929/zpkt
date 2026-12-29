//! What a rendered file's short sheet holds (`zpkt.audio.brief`, `checks.crush`), and the loudness of each bar
//! (`audiolog.bar_blocks`): about twenty numbers for a reader that does not load the audio.

use std::collections::BTreeMap;
use std::f64::consts::PI;

use serde::Serialize;

use crate::biquad::{HIGH_SHELF, LOW_CUT_12, Section, State, cookbook, run};

const BANDS: [(&str, f64, f64); 5] = [
    ("sub", 0.0, 60.0),
    ("low", 60.0, 250.0),
    ("mid", 250.0, 2000.0),
    ("high", 2000.0, 6000.0),
    ("air", 6000.0, f64::INFINITY),
];
const SILENCE_DB: f64 = -120.0;
const SILENT_BELOW_DB: f64 = -60.0;
const NFFT: usize = 16384;
const NEAR_CEILING_PCT: f64 = 0.5;
const FLAT_TOPS_PER_S: f64 = 1.0;
const STEADY_CREST_DB: f64 = 3.5;
const NEAR_DB: f64 = 0.5;
const FLAT_DB: f64 = 0.1;
pub(crate) const LUFS_OFFSET: f64 = -0.691;
const BLOCK_S: f64 = 0.1;

/// The sides of a file, one or two.
pub type Sides<'a> = &'a [Vec<f64>];

#[derive(Debug, Serialize)]
pub struct Sheet {
    pub seconds: f64,
    pub lufs: Option<f64>,
    pub true_peak_db: Option<f64>,
    pub peak_db: f64,
    pub rms_db: f64,
    pub crest_db: f64,
    pub bands_db: BTreeMap<&'static str, f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stereo: Option<Width>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub channels: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub silent: Option<bool>,
    pub crush: Crush,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub notes: Vec<String>,
}

#[derive(Debug, Serialize)]
pub struct Width {
    pub correlation: f64,
    pub side_vs_mid_db: f64,
}

#[derive(Debug, Serialize)]
#[serde(untagged)]
pub enum Crush {
    Silent {
        ceiling_db: Option<f64>,
    },
    Heard {
        ceiling_db: f64,
        near_ceiling_pct: f64,
        flat_tops_per_s: f64,
        crest_400ms_db: Option<f64>,
        worst: &'static str,
    },
}

fn rounded(value: f64, digits: usize) -> f64 {
    format!("{value:.digits$}").parse().unwrap_or(value)
}

fn db(power: f64) -> f64 {
    if power > 1e-12 { rounded(10.0 * power.log10(), 1) } else { SILENCE_DB }
}

fn amp_db(amp: f64) -> f64 {
    if amp > 1e-6 { rounded(20.0 * amp.log10(), 1) } else { SILENCE_DB }
}

fn loudest(side: &[f64]) -> f64 {
    side.iter().fold(0.0, |peak, sample| sample.abs().max(peak))
}

fn energy(side: &[f64]) -> f64 {
    side.iter().map(|sample| sample * sample).sum()
}

fn median(mut values: Vec<f64>) -> f64 {
    values.sort_by(f64::total_cmp);
    match values.len() {
        0 => 0.0,
        long if long % 2 == 1 => values[long / 2],
        long => f64::midpoint(values[long / 2 - 1], values[long / 2]),
    }
}

/// `brief.short_sheet`, given the sound.
pub fn sheet(sides: Sides, rate: f64) -> Sheet {
    let frames = sides[0].len();
    let (power, lufs, true_peak, crush) = std::thread::scope(|work| {
        let power = work.spawn(|| powers(sides));
        let lufs = work.spawn(|| lufs(sides, rate));
        let crush = work.spawn(|| crush(sides, rate));
        let true_peak = true_peak_of(sides, rate, true);
        let failed = "a measurement failed";
        (power.join().expect(failed), lufs.join().expect(failed), true_peak, crush.join().expect(failed))
    });
    let mean_square = sides.iter().map(|side| energy(side)).sum::<f64>() / (sides.len() * frames) as f64;
    let peak = sides.iter().map(|side| loudest(side)).fold(0.0, f64::max);
    let of = |from: f64, to: f64| {
        let hz = |bin: usize| bin as f64 * rate / NFFT as f64;
        power.iter().enumerate().filter(|(bin, _)| (from..to).contains(&hz(*bin))).map(|(_, power)| power).sum::<f64>()
    };
    let rms_db = db(mean_square);
    let stereo = if let [left, right] = sides { Some(width(left, right)) } else { None };
    Sheet {
        seconds: rounded(frames as f64 / rate, 2),
        lufs,
        true_peak_db: true_peak.map(|db| rounded(db, 1)),
        peak_db: amp_db(peak),
        rms_db,
        crest_db: if peak > 1e-6 { rounded(amp_db(peak) - rms_db, 1) } else { 0.0 },
        bands_db: BANDS.iter().map(|&(name, from, to)| (name, db(of(from, to)))).collect(),
        channels: if stereo.is_none() { Some(sides.len()) } else { None },
        stereo,
        silent: (rms_db < SILENT_BELOW_DB).then_some(true),
        notes: note(&crush).into_iter().collect(),
        crush,
    }
}

fn width(left: &[f64], right: &[f64]) -> Width {
    let frames = left.len() as f64;
    let both = (energy(left) * energy(right)).sqrt();
    let pairs = || left.iter().zip(right);
    let mid = pairs().map(|(l, r)| ((l + r) / 2.0).powi(2)).sum::<f64>() / frames;
    let side = pairs().map(|(l, r)| ((l - r) / 2.0).powi(2)).sum::<f64>() / frames;
    let together = pairs().map(|(l, r)| l * r).sum::<f64>();
    Width {
        correlation: if both > 1e-12 { rounded(together / both, 2) } else { 0.0 },
        side_vs_mid_db: if mid > 1e-12 && side > 1e-12 { rounded(db(side) - db(mid), 1) } else { SILENCE_DB },
    }
}

/// The power at each frequency, in parts that add up to the mean square. Hann windows that overlap by half, so a strong
/// tone does not leak into bands far from it; every sample is under two of them, the ends too.
pub(crate) fn powers(sides: Sides) -> Vec<f64> {
    let hop = NFFT / 2;
    let transform = realfft::RealFftPlanner::<f64>::new().plan_fft_forward(NFFT);
    let window: Vec<f64> = (0..NFFT).map(|n| 0.5 - 0.5 * (2.0 * PI * n as f64 / NFFT as f64).cos()).collect();
    let (mut part, mut spectrum) = (transform.make_input_vec(), transform.make_output_vec());
    let mut scratch = transform.make_scratch_vec();
    let mut power = vec![0.0; NFFT / 2 + 1];
    let frames = sides[0].len();
    for side in sides {
        for start in 0..=frames.div_ceil(hop) {
            // The window begins half its length before the sound.
            for (n, (sample, window)) in part.iter_mut().zip(&window).enumerate() {
                let at = (start * hop + n).checked_sub(hop);
                *sample = at.and_then(|at| side.get(at)).copied().unwrap_or(0.0) * window;
            }
            if transform.process_with_scratch(&mut part, &mut spectrum, &mut scratch).is_ok() {
                power.iter_mut().zip(&spectrum).for_each(|(power, bin)| *power += bin.norm_sqr());
            }
        }
    }
    let total: f64 = power.iter().sum();
    if total > 0.0 {
        let mean_square = sides.iter().map(|side| energy(side)).sum::<f64>() / (sides.len() * frames) as f64;
        power.iter_mut().for_each(|power| *power *= mean_square / total);
    }
    power
}

/// A side as the ear weighs it.
fn weighted(side: &[f64], filters: &[Section; 2]) -> Vec<f64> {
    let mut out = side.to_vec();
    run(filters, &mut [State::default(); 2], 0, &mut out);
    out
}

/// The two filters of BS.1770 as pyloudnorm has them, for the sheet's LUFS.
fn weighting_of_pyloudnorm(rate: f64) -> [Section; 2] {
    [cookbook(HIGH_SHELF, 1500.0, 4.0, 1.0 / 2f64.sqrt(), rate), cookbook(LOW_CUT_12, 38.0, 0.0, 0.5, rate)]
}

/// The same as the standard has them, for the loudness of the bars (`meters.loudness.k_weighting`).
fn weighting(rate: f64) -> [Section; 2] {
    let (k, q) = ((PI * 1681.974450955533 / rate).tan(), 0.7071752369554196);
    let high = crate::pow(10.0, 3.999843853973347 / 20.0);
    let band = high.powf(0.4996667741545416);
    let a0 = 1.0 + k / q + k * k;
    let shelf = [
        (high + band * k / q + k * k) / a0,
        2.0 * (k * k - high) / a0,
        (high - band * k / q + k * k) / a0,
        2.0 * (k * k - 1.0) / a0,
        (1.0 - k / q + k * k) / a0,
    ];
    let (k, q) = ((PI * 38.13547087602444 / rate).tan(), 0.5003270373238773);
    let a0 = 1.0 + k / q + k * k;
    [shelf, [1.0, -2.0, 1.0, 2.0 * (k * k - 1.0) / a0, (1.0 - k / q + k * k) / a0]]
}

/// Integrated loudness: blocks of 400 ms every 100 ms, the absolute gate and the relative one.
fn lufs(sides: Sides, rate: f64) -> Option<f64> {
    let frames = sides[0].len();
    if (frames as f64) < 0.5 * rate {
        return None;
    }
    let (block, step) = (0.4, 0.25);
    let count = ((frames as f64 / rate - block) / (block * step)).round_ties_even() as usize + 1;
    let filters = weighting_of_pyloudnorm(rate);
    let mut heard = vec![0.0; count];
    for side in sides {
        let mut so_far = Vec::with_capacity(frames + 1);
        so_far.push(0.0);
        let mut sum = 0.0;
        for sample in weighted(side, &filters) {
            sum += sample * sample;
            so_far.push(sum);
        }
        for (n, heard) in heard.iter_mut().enumerate() {
            let at = |blocks: f64| ((block * blocks * rate) as usize).min(frames);
            let from = n as f64 * step;
            *heard += (so_far[at(from + 1.0)] - so_far[at(from)]) / (block * rate);
        }
    }
    let level = |power: f64| LUFS_OFFSET + 10.0 * power.log10();
    let mean = |over: f64| {
        let some: Vec<f64> = heard.iter().copied().filter(|power| level(*power) > over).collect();
        some.iter().sum::<f64>() / some.len() as f64
    };
    let relative = level(mean(-70.0)) - 10.0;
    let found = level(mean(relative.max(-70.0)));
    found.is_finite().then(|| rounded(found, 1))
}

/// BS.1770 true peak in dB: each side read at four times the rate (twice from 96 kHz on), as scipy's `resample_poly`
/// does it. None for silence. `ends`: with the steps from silence and to it.
pub(crate) fn true_peak_of(sides: Sides, rate: f64, ends: bool) -> Option<f64> {
    let factor = if rate < 96000.0 { 4 } else { 2 };
    let taps = between_samples(factor);
    let of = |side: &[f64]| {
        let mut peak = loudest(side);
        for taps in &taps {
            let reach = taps.len() - 1;
            let mut look = |sound: &[f64]| {
                for part in sound.windows(taps.len()) {
                    peak = peak.max(dot(part, taps).abs());
                }
            };
            look(side);
            if !ends {
                continue;
            }
            // The ends, with silence before and after.
            let ends = side.len().min(reach);
            look(&[vec![0.0; reach], side[..ends].to_vec()].concat());
            look(&[side[side.len() - ends..].to_vec(), vec![0.0; reach]].concat());
        }
        peak
    };
    let peak = std::thread::scope(|work| {
        let each: Vec<_> = sides.iter().map(|side| work.spawn(|| of(side))).collect();
        each.into_iter().map(|side| side.join().unwrap_or(f64::NAN)).fold(0.0, f64::max)
    });
    (peak > 0.0).then(|| 20.0 * peak.log10())
}

/// For each place between two samples, what it takes of the samples around it: a sinc under a Kaiser window (beta 5),
/// ten samples to each side.
fn between_samples(factor: usize) -> Vec<Vec<f64>> {
    let half = 10 * factor;
    let bessel = |x: f64| {
        let (mut term, mut sum, mut k) = (1.0, 1.0, 1.0);
        while term > 1e-17 * sum {
            term *= (x / (2.0 * k)).powi(2);
            sum += term;
            k += 1.0;
        }
        sum
    };
    let filter: Vec<f64> = (0..=2 * half)
        .map(|n| {
            let from = n as f64 - half as f64;
            let x = PI * from / factor as f64;
            let sinc = if from == 0.0 { 1.0 } else { x.sin() / x };
            sinc * bessel(5.0 * (1.0 - (from / half as f64).powi(2)).max(0.0).sqrt())
        })
        .collect();
    let scale = factor as f64 / filter.iter().sum::<f64>();
    (0..factor).map(|phase| filter.iter().skip(phase).step_by(factor).rev().map(|tap| tap * scale).collect()).collect()
}

fn dot(sound: &[f64], taps: &[f64]) -> f64 {
    let mut lanes = [0.0; 4];
    let ((parts, rest), (taps, last)) = (sound.as_chunks::<4>(), taps.as_chunks::<4>());
    for (part, taps) in parts.iter().zip(taps) {
        for ((lane, x), tap) in lanes.iter_mut().zip(part).zip(taps) {
            *lane += x * tap;
        }
    }
    lanes.iter().sum::<f64>() + rest.iter().zip(last).map(|(x, tap)| x * tap).sum::<f64>()
}

/// How hard something holds the file down: samples near the ceiling, flat tops, and the crest in short windows, read
/// on the middle and on each side; the worst of them counts.
fn crush(sides: Sides, rate: f64) -> Crush {
    let middle: Vec<f64> = match sides {
        [left, right] => left.iter().zip(right).map(|(l, r)| (l + r) / 2.0).collect(),
        _ => sides[0].clone(),
    };
    let peak = loudest(&middle);
    if peak < 1e-6 {
        return Crush::Silent { ceiling_db: None };
    }
    let mut reads = vec![("mid", ceiling(&middle, rate))];
    if let [left, right] = sides {
        reads.push(("left", ceiling(left, rate)));
        reads.push(("right", ceiling(right, rate)));
    }
    let bad = |(near, flat): (f64, f64)| (near / NEAR_CEILING_PCT).max(flat / FLAT_TOPS_PER_S);
    let mut worst = reads[0];
    for read in &reads {
        if bad(read.1) > bad(worst.1) {
            worst = *read;
        }
    }
    let crests: Vec<f64> = middle
        .chunks_exact((0.4 * rate) as usize)
        .filter_map(|part| {
            let mean = energy(part) / part.len() as f64;
            (mean > 1e-8).then(|| 10.0 * (loudest(part).powi(2) / mean).log10())
        })
        .collect();
    Crush::Heard {
        ceiling_db: rounded(20.0 * peak.log10(), 1),
        near_ceiling_pct: rounded(reads.iter().map(|read| read.1.0).fold(0.0, f64::max), 2),
        flat_tops_per_s: rounded(reads.iter().map(|read| read.1.1).fold(0.0, f64::max), 1),
        crest_400ms_db: if crests.is_empty() { None } else { Some(rounded(median(crests), 1)) },
        worst: worst.0,
    }
}

/// The percentage of samples near the ceiling, and flat tops a second: medians over windows of two seconds, each
/// against its own peak.
fn ceiling(side: &[f64], rate: f64) -> (f64, f64) {
    let step = side.len().min(2 * rate as usize);
    let (mut near, mut flat) = (Vec::new(), Vec::new());
    for part in side.chunks_exact(step) {
        let top = loudest(part);
        if top < 1e-6 {
            continue;
        }
        let (close, level) = (top * crate::pow(10.0, -NEAR_DB / 20.0), top * crate::pow(10.0, -FLAT_DB / 20.0));
        near.push(part.iter().filter(|sample| sample.abs() >= close).count() as f64 / step as f64 * 100.0);
        let tops = part.chunk_by(|one, next| (one.abs() >= level) == (next.abs() >= level));
        let tops = tops.filter(|run| run.len() >= 3 && run[0].abs() >= level).count();
        flat.push(tops as f64 / (step as f64 / rate));
    }
    (median(near), median(flat))
}

fn note(crush: &Crush) -> Option<String> {
    let Crush::Heard { near_ceiling_pct, flat_tops_per_s, crest_400ms_db, worst, .. } = crush else { return None };
    let steady = crest_400ms_db.unwrap_or(0.0) < STEADY_CREST_DB;
    if steady || !(*near_ceiling_pct > NEAR_CEILING_PCT || *flat_tops_per_s > FLAT_TOPS_PER_S) {
        return None;
    }
    let side = if *worst == "mid" { String::new() } else { format!(" Worst on the {worst} channel.") };
    Some(format!(
        "{near_ceiling_pct:?} % of samples sit within {NEAR_DB:?} dB of the ceiling and there are {flat_tops_per_s:?} \
         flat tops a second: something is clipping or limiting hard. Listen for flattened hits.{side}"
    ))
}

/// Each side as the standard weighs it.
pub(crate) fn weighted_sides(sides: Sides, rate: f64) -> Vec<Vec<f64>> {
    let filters = weighting(rate);
    std::thread::scope(|work| {
        let each: Vec<_> = sides.iter().map(|side| work.spawn(|| weighted(side, &filters))).collect();
        each.into_iter().map(|side| side.join().unwrap_or_default()).collect()
    })
}

/// `audiolog.bar_blocks`: each bar's weighted mean squares of its blocks of 100 ms, and its sample peak, of a sound that
/// starts on the first beat of `first_bar`. A block belongs to the bar that it starts in.
pub fn bars(sides: Sides, rate: f64, first_bar: i64, bar_s: f64) -> Vec<(i64, Vec<f64>, f64)> {
    let long = (BLOCK_S * rate).round_ties_even() as usize;
    let mut out: Vec<(i64, Vec<f64>, f64)> = Vec::new();
    let weighted = weighted_sides(sides, rate);
    for n in 0..sides[0].len() / long {
        let here = n * long..(n + 1) * long;
        let power = weighted.iter().map(|side| energy(&side[here.clone()]) / long as f64).sum();
        let peak = sides.iter().map(|side| loudest(&side[here.clone()])).fold(0.0, f64::max);
        let bar = first_bar + (n as f64 * BLOCK_S / bar_s + 1e-9).floor() as i64;
        match out.last_mut() {
            Some(last) if last.0 == bar => {
                last.1.push(power);
                last.2 = last.2.max(peak);
            }
            _ => out.push((bar, vec![power], peak)),
        }
    }
    out
}
