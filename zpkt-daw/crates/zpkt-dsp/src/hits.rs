//! What a track plays, from its sound alone: where in the bar it hits, and what kind of sound it is (`zpkt daw parts`).
//!
//! A track's name says little about it. On December 29, 2026, the kick of a song was three layers, on tracks that were named
//! for other things. These are plain rules on plain numbers, and each is held against made-up sounds (`tests/hits.rs`).

use crate::hear::Spectrum;
use crate::measure::Sides;

/// Steps that a bar has here: sixteenths.
pub const STEPS: usize = 16;
/// Seconds between two looks at how loud a sound is.
const HOP: f64 = 0.004;
/// Half a wave of the lowest sound, in seconds.
const WIDE: f64 = 0.02;
/// A hit is at least so much of the strongest one.
const HIT: f64 = 0.2;
/// And nothing begins again so soon after a hit, in seconds.
const REST: f64 = 0.05;
/// A step has a hit where one falls on it in so many of the bars.
const OFTEN: f64 = 0.6;

/// What one stretch of a sound holds.
#[derive(Clone, Debug, PartialEq)]
pub struct Plays {
    /// The steps of the bar that are hit in most bars, 0 to 15.
    pub steps: Vec<usize>,
    /// Hits in a bar, on average.
    pub each_bar: f64,
    pub kind: &'static str,
}

impl Plays {
    /// Where it hits, for a person.
    pub fn beat(&self) -> String {
        let on = |step: usize| self.steps.contains(&step);
        let these = |want: &[usize]| want.iter().all(|step| on(*step));
        let (beats, eighths) = ([0, 4, 8, 12], [0, 2, 4, 6, 8, 10, 12, 14]);
        let few = |more: usize, want: &[usize]| these(want) && self.steps.len() <= want.len() + more;
        match self.steps.len() {
            0 if self.each_bar < 1.0 => "held".into(),
            0 => format!("{} hits a bar, in changing places", tenth(self.each_bar)),
            _ if few(1, &beats) => "on every beat".into(),
            _ if few(1, &[2, 6, 10, 14]) => "between the beats".into(),
            _ if few(2, &eighths) => "in eighths".into(),
            14.. => "in sixteenths".into(),
            _ if few(0, &[4, 12]) => "on beats 2 and 4".into(),
            _ if few(0, &[0]) => "on the first beat of each bar".into(),
            many => format!("{many} hits a bar"),
        }
    }
}

fn tenth(number: f64) -> String {
    let text = format!("{number:.1}");
    text.strip_suffix(".0").map_or(text.clone(), str::to_owned)
}

/// What a sound of whole bars plays, `bar` seconds each, from the first one's beginning. None: it is silent.
pub fn plays(sides: Sides, rate: f64, bar: f64) -> Option<Plays> {
    let mono: Vec<f64> =
        (0..sides[0].len()).map(|n| sides.iter().map(|side| side[n]).sum::<f64>() / sides.len() as f64).collect();
    if mono.iter().all(|sample| sample.abs() < 1e-4) {
        return None;
    }
    let loud = envelope(&mono, rate);
    let (hits, many) = (hits(&loud), (mono.len() as f64 / rate / bar).round().max(1.0));
    let mut on = [0.0; STEPS];
    let step = bar / STEPS as f64;
    for hit in &hits {
        let at = (hit * HOP / step).round();
        if (hit * HOP / step - at).abs() < 0.4 && at < many * STEPS as f64 {
            on[at as usize % STEPS] += 1.0 / many;
        }
    }
    let steps: Vec<usize> = (0..STEPS).filter(|n| on[*n] >= OFTEN).collect();
    let spectrum = Spectrum::of(&[mono], rate);
    let all = spectrum.between(20.0, 20000.0).max(1e-20);
    let share = |from: f64, to: f64| spectrum.between(from, to) / all;
    let (low, high) = (share(20.0, 150.0), share(5000.0, 20000.0));
    // Short sounds have silence between them.
    let peak = loud.iter().copied().fold(0.0, f64::max);
    let filled = loud.iter().filter(|level| **level > peak * 0.1).count() as f64 / loud.len() as f64;
    let short = !hits.is_empty() && filled < 0.7;
    let beats = [0, 4, 8, 12].iter().filter(|step| steps.contains(step)).count();
    let clap = steps.contains(&4) && steps.contains(&12) && !steps.contains(&0);
    let few = beats == 4 && steps.len() <= 5; // a kick with a click on top
    let kind = match (low, high) {
        (0.12.., 0.12..) if short && steps.len() >= 4 && !few => "drum loop",
        (0.4.., _) if short && beats >= 2 && beats * 2 >= steps.len() => "kick",
        (0.4.., _) => "bass",
        _ if short && clap && steps.len() <= 4 => "clap or snare",
        (_, 0.35..) if short => "hats",
        (_, 0.35..) => "noise",
        _ if short => "short hits or notes",
        _ => "long notes",
    };
    Some(Plays { steps, each_bar: hits.len() as f64 / many, kind })
}

/// The loudest sample from each look on, in the next `WIDE` seconds. That is half a wave of the lowest sounds, so the
/// waves themselves don't show.
fn envelope(mono: &[f64], rate: f64) -> Vec<f64> {
    let hop = (HOP * rate).round() as usize;
    let each: Vec<f64> =
        mono.chunks(hop).map(|part| part.iter().fold(0.0, |most: f64, sample| most.max(sample.abs()))).collect();
    let wide = (WIDE / HOP).round() as usize;
    (0..each.len()).map(|n| each[n..(n + wide).min(each.len())].iter().copied().fold(0.0, f64::max)).collect()
}

/// Where it gets louder all at once, in looks.
fn hits(loud: &[f64]) -> Vec<f64> {
    let peak = loud.iter().copied().fold(0.0, f64::max);
    let wide = (WIDE / HOP).round() as usize;
    let rise = |n: usize| if n < wide { loud[n] } else { loud[n] - loud[n - wide] };
    let rises: Vec<f64> = (0..loud.len()).map(rise).collect();
    let most = rises.iter().copied().fold(0.0, f64::max);
    if most < peak * 0.3 {
        return Vec::new(); // it goes on and on
    }
    let (rest, mut out) = ((REST / HOP) as usize, Vec::<f64>::new());
    let mut n = 0;
    while n < rises.len() {
        if rises[n] < most * HIT {
            n += 1;
            continue;
        }
        let end = (n + rest).min(rises.len());
        let best = (n..end).max_by(|a, b| rises[*a].total_cmp(&rises[*b])).unwrap_or(n);
        out.push(best as f64);
        n = best + rest;
        // It has to fall first, before another one can begin.
        while n < rises.len() && rises[n] >= rises[best] * 0.8 {
            n += 1;
        }
    }
    out
}
