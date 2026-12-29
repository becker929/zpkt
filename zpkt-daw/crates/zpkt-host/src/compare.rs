//! When are two takes of one place the same sound? (`zpkt.daw.kept` says how each number was found.)

use crate::steps::all_under;

/// Two takes are compared in pieces of this length.
pub const SEAM_S: f64 = 0.5;
/// What counts as the same at a join: stricter than the whole has to be, since a piece can be lucky.
pub const JOIN_DB: f64 = -100.0;
/// Both have been silent for so long: a drum pad that is not hit any more never sounds the same again.
pub const QUIET_S: f64 = 4.0;
/// -100 dB: below it a seam is silent and proves nothing.
pub const HEARD: f64 = 1e-5;
/// -140 dB of full scale: the last bit or two.
pub const HEARD_AS_ONE: f32 = 1e-7;

/// A piece of a sound: its two sides, of one length.
pub type Piece<'a> = [&'a [f32]; 2];

pub fn piece(sound: &crate::model::Sound) -> Piece<'_> {
    [&sound[0], &sound[1]]
}

/// These frames of a piece, as far as it goes.
pub fn part(of: Piece<'_>, begin: usize, end: usize) -> Piece<'_> {
    of.map(|side| &side[begin.min(side.len())..end.min(side.len()).max(begin.min(side.len()))])
}

fn power(values: impl Iterator<Item = f32>) -> f64 {
    values.map(|value| f64::from(value) * f64::from(value)).sum()
}

fn decibels(ratio: f64) -> f64 {
    20.0 * ratio.log10()
}

/// How far two takes of one place are from each other, against the first's level. None: both are silent, and nothing is
/// known.
pub fn apart_db(one: Piece, other: Piece) -> Option<f64> {
    let count = (2 * one[0].len()).max(1) as f64;
    let level = (one.iter().map(|side| power(side.iter().copied())).sum::<f64>() / count).sqrt();
    let left = one.iter().zip(&other).map(|(a, b)| power(a.iter().zip(*b).map(|(a, b)| a - b))).sum::<f64>();
    let left = (left / count).sqrt();
    if level <= HEARD {
        return if left <= HEARD { None } else { Some(0.0) };
    }
    Some(decibels(left.max(1e-15) / level))
}

/// How far `other` is from `right` as a whole, and where it is furthest.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Compared {
    pub apart_db: Option<f64>,
    /// Seconds in, the start of half a second that is `worst_db` off.
    pub worst_s: f64,
    pub worst_db: Option<f64>,
}

pub fn compared(right: Piece, other: Piece, rate: u32) -> Compared {
    let size = seconds(SEAM_S, rate).max(1);
    let mut worst = (0, -1.0);
    for at in (0..right[0].len()).step_by(size) {
        let (a, b) = (part(right, at, at + size), part(other, at, at + size));
        let left: f64 = a.iter().zip(&b).map(|(a, b)| power(a.iter().zip(*b).map(|(a, b)| a - b))).sum();
        if left > worst.1 {
            worst = (at, left);
        }
    }
    let at = worst.0;
    Compared {
        apart_db: apart_db(right, other).map(tenth),
        worst_s: tenth(at as f64 / f64::from(rate)),
        worst_db: apart_db(part(right, at, at + size), part(other, at, at + size)).map(tenth),
    }
}

/// Are two takes the same here, in each `SEAM_S`? Silence proves nothing: some of it has to sound, but for one who asks
/// for `silence` too.
pub fn alike_for(one: Piece, other: Piece, rate: u32, limit: f64, silence: bool) -> bool {
    let size = seconds(SEAM_S, rate).max(1);
    let found = (0..one[0].len())
        .step_by(size)
        .filter_map(|at| apart_db(part(one, at, at + size), part(other, at, at + size)))
        .reduce(f64::max);
    found.map_or(silence, |worst| worst < limit)
}

/// Have two takes come to rest: both silent for the last `QUIET_S`, and no further apart than that? Nothing sounds that
/// could show it, but what a plug-in still remembers of an edit has died away with its tail.
pub fn gone_quiet(one: Piece, other: Piece, rate: u32, exacting: bool) -> bool {
    let (long, frames) = (seconds(QUIET_S, rate), one[0].len());
    if frames < long {
        return false;
    }
    let least = if exacting { 1e-9 } else { HEARD as f32 };
    let (one, other) = (part(one, frames - long, frames), part(other, frames - long, frames));
    one.iter().zip(&other).all(|(a, b)| {
        let rests = |side: &[f32]| side.iter().all(|x| x.abs() <= HEARD as f32);
        rests(a) && rests(b) && a.iter().zip(*b).all(|(a, b)| (a - b).abs() <= least)
    })
}

/// Do these differ by more than `least` anywhere?
pub fn differ(one: &[f32], other: &[f32], least: f32) -> bool {
    let (a, rest_a) = one.as_chunks::<32>();
    let (b, rest_b) = other.as_chunks::<32>();
    a.iter().zip(b).any(|(a, b)| a.iter().zip(b).fold(false, |any, (a, b)| any | ((a - b).abs() > least)))
        || rest_a.iter().zip(rest_b).any(|(a, b)| (a - b).abs() > least)
}

/// Is the piece silent? (-100 dB)
pub fn is_silent(of: Piece) -> bool {
    of.iter().all(|side| all_under(side, HEARD as f32))
}

pub fn seconds(long: f64, rate: u32) -> usize {
    (long * f64::from(rate)) as usize
}

/// To one place after the point, as Python rounds.
pub fn tenth(value: f64) -> f64 {
    format!("{value:.1}").parse().unwrap_or(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    const RATE: u32 = 44100;

    #[test]
    fn two_that_rest_are_as_before_unless_a_plug_in_makes_much_of_the_last_bit() {
        let quiet = vec![0f32; 10 * RATE as usize];
        let near = |by: f32| vec![by; 10 * RATE as usize];
        assert!(gone_quiet([&quiet; 2], [&quiet; 2], RATE, false));
        assert!(!gone_quiet([&quiet; 2], [&near(1e-3); 2], RATE, false));
        assert!(gone_quiet([&quiet; 2], [&near(1e-7); 2], RATE, false));
        assert!(!gone_quiet([&quiet; 2], [&near(1e-7); 2], RATE, true));
        assert!(!gone_quiet([&quiet[..100]; 2], [&quiet[..100]; 2], RATE, false));
    }

    #[test]
    fn silence_proves_nothing() {
        let (quiet, loud) = (vec![0f32; 44100], vec![0.5f32; 44100]);
        assert_eq!(apart_db([&quiet; 2], [&quiet; 2]), None);
        assert_eq!(apart_db([&quiet; 2], [&loud; 2]), Some(0.0));
        assert_eq!(apart_db([&loud; 2], [&loud; 2]).map(f64::round), Some(-294.0));
        assert!(alike_for([&loud; 2], [&loud; 2], RATE, JOIN_DB, false));
        assert!(!alike_for([&quiet; 2], [&quiet; 2], RATE, JOIN_DB, false));
        assert!(alike_for([&quiet; 2], [&quiet; 2], RATE, JOIN_DB, true));
    }

    #[test]
    fn the_worst_place_is_named() {
        let loud = vec![0.5f32; 5 * RATE as usize];
        let mut off = loud.clone();
        off[3 * RATE as usize + 100] = 0.6;
        let found = compared([&loud; 2], [&off, &loud], RATE);
        assert_eq!(found.worst_s, 3.0);
        assert!(found.worst_db > found.apart_db);
    }
}
