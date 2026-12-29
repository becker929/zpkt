//! Live's Gate: it lets a sound through while it, or another one, is loud enough.
//!
//! The manual says what each control does: it opens above Threshold, and closes once the level has been under
//! Threshold less Return for as long as Hold; closed, the sound is Floor quieter; Flip turns that round; Lookahead
//! lets it open before the sound that opens it. A guess: the level is the louder side's sample, and the gate opens and
//! closes along a straight line of decibels.

use std::collections::VecDeque;

use serde::{Deserialize, Serialize};

use super::filters::{Biquads, section};
use crate::Stereo;
use crate::set::Dev;

/// The three choices of Lookahead, in seconds.
const LOOKS: [f64; 3] = [0.0, 0.0015, 0.010];
const NOTHING_DB: f64 = -90.0;

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Gate {
    /// A level: 1 is full.
    pub threshold: f64,
    /// dB under it, where it closes.
    pub back: f64,
    /// dB; at the lowest nothing comes through.
    pub floor: f64,
    /// Seconds.
    pub attack: f64,
    pub hold: f64,
    pub release: f64,
    pub look: f64,
    pub flip: bool,
    /// It listens to another track.
    pub keyed: bool,
    pub key_gain: f64,
    pub key_wet: f64,
    /// The filter before the ear: its kind, frequency, gain and Q.
    pub key_filter: Option<(i64, f64, f64, f64)>,
}

pub fn read(dev: &Dev) -> Option<Gate> {
    if dev.on("SideListen") || dev.on("SideChainListen") {
        return None;
    }
    let filter = |name: &str, default: f64| dev.number(&format!("SideChainEq/{name}"), default);
    Some(Gate {
        threshold: dev.number("Threshold", 0.1)?,
        back: dev.number("Return", 3.0)?.max(0.0),
        floor: dev.number("Gain", -40.0)?,
        attack: dev.number("Attack", 0.5)? / 1000.0,
        hold: dev.number("Hold", 10.0)? / 1000.0,
        release: dev.number("Release", 100.0)? / 1000.0,
        look: *LOOKS.get(usize::try_from(dev.choice("LookAhead", 0)?).ok()?)?,
        flip: dev.text("FlipMode").is_some_and(|flip| flip == "true" || flip == "1"),
        keyed: dev.keyed(),
        key_gain: dev.number("SideChain/RoutedInput/Volume", 1.0)?,
        key_wet: dev.number("SideChain/DryWet", 1.0)?,
        key_filter: if dev.on("SideChainEq/On") {
            Some((
                dev.choice("SideChainEq/Mode", 5)?,
                filter("Freq", 200.0)?,
                filter("Gain", 0.0)?,
                filter("Q", std::f64::consts::FRAC_1_SQRT_2)?,
            ))
        } else {
            None
        },
    })
}

#[derive(Clone, Debug)]
pub struct State {
    set: Gate,
    rate: f64,
    ear: Biquads,
    waiting: VecDeque<[f64; 2]>,
    open: bool,
    /// Samples that it stays open for.
    left: f64,
    /// 0 is closed, 1 is open.
    way: f64,
}

/// The kinds of the sidechain's filter, as Live lists them.
pub fn ear(kind: i64, freq: f64, gain: f64, q: f64, rate: f64) -> crate::biquad::Section {
    use crate::biquad::{BELL, HIGH_CUT_12, HIGH_SHELF, LOW_CUT_12, LOW_SHELF};
    match kind {
        0 => section(LOW_SHELF, freq, gain, q, rate),
        1 => section(BELL, freq, gain, q, rate),
        2 => section(HIGH_SHELF, freq, gain, q, rate),
        3 => section(HIGH_CUT_12, freq, 0.0, q, rate),
        4 => {
            // A band-pass: what a bell adds to the sound itself, as loud as that at its middle.
            let [_, _, _, a1, a2] = section(BELL, freq, 0.0, q, rate);
            let half = (1.0 - a2) / 2.0;
            [half, 0.0, -half, a1, a2]
        }
        _ => section(LOW_CUT_12, freq, 0.0, q, rate),
    }
}

impl State {
    pub fn new(set: &Gate, rate: f64, _from: u64) -> State {
        let late = (set.look * rate).round() as usize;
        let mut state = State {
            set: set.clone(),
            rate,
            ear: Biquads::default(),
            waiting: vec![[0.0; 2]; late].into(),
            open: false,
            left: 0.0,
            way: 0.0,
        };
        state.turn(set);
        state
    }

    /// The look ahead is what it was at the beginning.
    pub fn late(&self) -> usize {
        self.waiting.len()
    }

    pub fn turn(&mut self, set: &Gate) {
        let filter = set.key_filter.map(|(kind, freq, gain, q)| ear(kind, freq, gain, q, self.rate));
        self.ear.set(filter.into_iter().collect());
        self.set = set.clone();
    }

    pub fn play(&mut self, sound: &mut Stereo, key: Option<&Stereo>) {
        let set = self.set.clone();
        let shut = set.threshold * crate::pow(10.0, -set.back / 20.0);
        let floor = set.floor.max(NOTHING_DB);
        let step = |seconds: f64| if seconds * self.rate > 1.0 { 1.0 / (seconds * self.rate) } else { 1.0 };
        let (up, down) = (step(set.attack), step(set.release));
        let [left, right] = sound;
        for (n, (l, r)) in left.iter_mut().zip(right).enumerate() {
            let mut heard = [*l, *r];
            if set.keyed {
                for (side, heard) in heard.iter_mut().enumerate() {
                    let key = key.and_then(|key| key[side].get(n)).copied().unwrap_or(0.0) * set.key_gain;
                    *heard = key * set.key_wet + *heard * (1.0 - set.key_wet);
                }
            }
            let loud = self.ear.step(0, heard[0]).abs().max(self.ear.step(1, heard[1]).abs());
            if loud >= set.threshold || (self.open && loud >= shut) {
                (self.open, self.left) = (true, set.hold * self.rate);
            } else if self.left > 0.0 {
                self.left -= 1.0;
            } else {
                self.open = false;
            }
            let opens = self.open != set.flip;
            self.way = if opens { (self.way + up).min(1.0) } else { (self.way - down).max(0.0) };
            let gain = if self.way >= 1.0 {
                1.0
            } else if self.way <= 0.0 && set.floor <= NOTHING_DB {
                0.0
            } else {
                crate::pow(10.0, floor * (1.0 - self.way) / 20.0)
            };
            self.waiting.push_back([*l, *r]);
            let out = self.waiting.pop_front().unwrap_or_default();
            [*l, *r] = out.map(|sample| sample * gain);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Memory;
    use crate::near::Near;

    #[test]
    fn the_loud_comes_through_and_the_quiet_does_not() {
        let rate = 44100.0;
        let side: Vec<f64> =
            (0..44100).map(|n| (n as f64 * 0.1).sin() * if (11025..22050).contains(&n) { 0.5 } else { 0.05 }).collect();
        let set = Gate {
            threshold: 0.25,
            back: 3.0,
            floor: -40.0,
            attack: 0.0035,
            hold: 0.010,
            release: 0.015,
            look: 0.0015,
            flip: false,
            keyed: false,
            key_gain: 1.0,
            key_wet: 1.0,
            key_filter: None,
        };
        let run = |set: &Gate| {
            Near::Gate(set.clone()).run([side.clone(), side.clone()], None, rate, &mut Memory::default(), true)
        };
        let made = run(&set);
        assert_eq!(made[0].len(), 44100);
        let peak = |made: &Stereo, from: usize, to: usize| made[0][from..to].iter().fold(0.0f64, |m, s| m.max(s.abs()));
        assert!((peak(&made, 5000, 10000) - 0.0005).abs() < 1e-5);
        assert!((peak(&made, 12000, 22000) - 0.5).abs() < 1e-3);
        assert!((peak(&made, 24000, 40000) - 0.0005).abs() < 1e-5); // hold and release are over by then
        assert!((made[0][15000] - side[15000]).abs() < 1e-12, "in step");
        let flipped = run(&Gate { flip: true, ..set });
        assert!(peak(&flipped, 15000, 20000) < 0.006 && peak(&flipped, 30000, 40000) > 0.049);
    }
}
