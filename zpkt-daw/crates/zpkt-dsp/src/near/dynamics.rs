//! Live's Glue Compressor, Limiter and Drum Buss, simply made: for a kit that has them on its return chains, where the
//! project's table names no plug-in for them.
//!
//! What each control does is in the manual. A guess: the Glue Compressor's knee and the steps of its Attack and Release
//! (those of the desk that it is modelled on), and all of Drum Buss' curves and levels.

pub mod glue {
    use serde::{Deserialize, Serialize};

    use super::super::filters::{flushed, slow};
    use crate::Stereo;
    use crate::set::Dev;

    const ATTACK_MS: [f64; 7] = [0.01, 0.1, 0.3, 1.0, 3.0, 10.0, 30.0];
    const RELEASE_S: [f64; 7] = [0.1, 0.2, 0.4, 0.6, 0.8, 1.2, 0.3]; // the last is "A": by itself
    const RATIO: [f64; 3] = [2.0, 4.0, 10.0];
    const KNEE_DB: f64 = 6.0;

    #[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
    pub struct GlueCompressor {
        pub threshold: f64,
        pub ratio: f64,
        pub attack: f64,
        pub release: f64,
        pub range: f64,
        pub makeup: f64,
        pub clip: bool,
        pub wet: f64,
        pub keyed: bool,
    }

    pub fn read(dev: &Dev) -> Option<GlueCompressor> {
        let one =
            |name: &str, default: i64, of: &[f64]| of.get(usize::try_from(dev.choice(name, default)?).ok()?).copied();
        Some(GlueCompressor {
            threshold: dev.number("Threshold", 0.0)?,
            ratio: one("Ratio", 0, &RATIO)?,
            attack: one("Attack", 0, &ATTACK_MS)? / 1000.0,
            release: one("Release", 0, &RELEASE_S)?,
            range: dev.number("Range", 70.0)?.abs(),
            makeup: dev.number("Makeup", 0.0)?,
            clip: dev.on("PeakClipIn"),
            wet: dev.number("DryWet", 1.0)?,
            keyed: dev.keyed(),
        })
    }

    #[derive(Clone, Debug)]
    pub struct State {
        set: GlueCompressor,
        rate: f64,
        down: f64,
    }

    impl State {
        pub fn new(set: &GlueCompressor, rate: f64, _from: u64) -> State {
            State { set: set.clone(), rate, down: 0.0 }
        }

        pub fn late(&self) -> usize {
            0
        }

        pub fn turn(&mut self, set: &GlueCompressor) {
            self.set = set.clone();
        }

        pub fn play(&mut self, sound: &mut Stereo, key: Option<&Stereo>) {
            let set = &self.set;
            let (attack, release) = (slow(set.attack, self.rate), slow(set.release, self.rate));
            let makeup = crate::pow(10.0, set.makeup / 20.0);
            let [left, right] = sound;
            for (n, (l, r)) in left.iter_mut().zip(right).enumerate() {
                let heard = if set.keyed {
                    key.map_or([0.0; 2], |key| key.each_ref().map(|side| side.get(n).copied().unwrap_or(0.0)))
                } else {
                    [*l, *r]
                };
                let level = 20.0 * heard[0].abs().max(heard[1].abs()).max(1e-6).log10();
                let over = level - set.threshold;
                let over = if over <= -KNEE_DB / 2.0 {
                    0.0
                } else if over < KNEE_DB / 2.0 {
                    (over + KNEE_DB / 2.0).powi(2) / (2.0 * KNEE_DB)
                } else {
                    over
                };
                let want = (over * (1.0 - 1.0 / set.ratio)).min(set.range);
                let by = if want > self.down { attack } else { release };
                self.down = flushed(want + (self.down - want) * by);
                let gain = makeup * crate::pow(10.0, -self.down / 20.0);
                for sample in [l, r] {
                    let mut made = *sample * gain;
                    if set.clip {
                        made = super::super::saturator::soft(made);
                    }
                    *sample += (made - *sample) * set.wet;
                }
            }
        }
    }
}

pub mod limiter {
    use std::collections::VecDeque;

    use serde::{Deserialize, Serialize};

    use super::super::filters::slow;
    use crate::Stereo;
    use crate::set::Dev;

    const LOOKS: [f64; 3] = [0.0015, 0.003, 0.006];

    #[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
    pub struct Limiter {
        pub gain: f64,
        pub ceiling: f64,
        pub release: f64,
        pub look: f64,
        pub linked: f64,
    }

    pub fn read(dev: &Dev) -> Option<Limiter> {
        let auto = dev.on("AutoRelease");
        Some(Limiter {
            gain: dev.number("Gain", 0.0)?,
            ceiling: dev.number("Ceiling", -0.3)?,
            release: if auto { 0.1 } else { dev.number("Release", 300.0)? / 1000.0 },
            look: *LOOKS.get(usize::try_from(dev.choice("Lookahead", 1)?).ok()?)?,
            linked: dev.number("LinkAmount", 1.0)?,
        })
    }

    #[derive(Clone, Debug)]
    pub struct State {
        set: Limiter,
        rate: f64,
        waiting: VecDeque<[f64; 2]>,
        /// The gains that the samples that wait ask for, the lowest first, by when they came.
        lows: [VecDeque<(u64, f64)>; 2],
        smooth: [VecDeque<f64>; 2],
        sums: [f64; 2],
        held: [f64; 2],
        count: u64,
    }

    impl State {
        pub fn new(set: &Limiter, rate: f64, _from: u64) -> State {
            let late = (set.look * rate).round().max(1.0) as usize;
            State {
                set: set.clone(),
                rate,
                waiting: vec![[0.0; 2]; late].into(),
                lows: [VecDeque::new(), VecDeque::new()],
                smooth: [vec![1.0; late].into(), vec![1.0; late].into()],
                sums: [late as f64; 2],
                held: [1.0; 2],
                count: 0,
            }
        }

        pub fn late(&self) -> usize {
            self.waiting.len()
        }

        pub fn turn(&mut self, set: &Limiter) {
            self.set = set.clone();
        }

        pub fn play(&mut self, sound: &mut Stereo, _key: Option<&Stereo>) {
            let late = self.late();
            let gain = crate::pow(10.0, self.set.gain / 20.0);
            let ceiling = crate::pow(10.0, self.set.ceiling / 20.0);
            let release = slow(self.set.release, self.rate);
            let [left, right] = sound;
            for (l, r) in left.iter_mut().zip(right) {
                let fed = [*l * gain, *r * gain];
                let both = fed[0].abs().max(fed[1].abs());
                self.count += 1;
                let mut gains = [1.0; 2];
                for (side, out) in gains.iter_mut().enumerate() {
                    let loud = fed[side].abs() + (both - fed[side].abs()) * self.set.linked;
                    let want = if loud > ceiling { ceiling / loud } else { 1.0 };
                    let lows = &mut self.lows[side];
                    while lows.back().is_some_and(|(_, low)| *low >= want) {
                        lows.pop_back();
                    }
                    lows.push_back((self.count, want));
                    while lows.front().is_some_and(|(came, _)| came + (late as u64) < self.count) {
                        lows.pop_front();
                    }
                    let low = lows.front().map_or(1.0, |(_, low)| *low);
                    self.held[side] = low.min(1.0 + (self.held[side] - 1.0) * release);
                    // The mean over the look ahead: it is down when the loud sample comes out.
                    self.smooth[side].push_back(self.held[side]);
                    self.sums[side] += self.held[side] - self.smooth[side].pop_front().unwrap_or(1.0);
                    *out = self.sums[side] / late as f64;
                }
                self.waiting.push_back(fed);
                let out = self.waiting.pop_front().unwrap_or_default();
                *l = (out[0] * gains[0]).clamp(-ceiling, ceiling);
                *r = (out[1] * gains[1]).clamp(-ceiling, ceiling);
            }
        }
    }
}

pub mod drum_buss {
    use std::f64::consts::{FRAC_1_SQRT_2, PI};

    use serde::{Deserialize, Serialize};

    use super::super::auto_filter::{Bend, Svf};
    use super::super::filters::{flushed, one_pole, slow};
    use crate::Stereo;
    use crate::set::Dev;

    #[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
    pub struct DrumBuss {
        pub trim: f64,
        pub comp: bool,
        pub drive: f64,
        /// 0 Soft, 1 Medium, 2 Hard.
        pub kind: i64,
        pub crunch: f64,
        pub damp: f64,
        /// From -1 to 1.
        pub transients: f64,
        pub boom: f64,
        pub boom_freq: f64,
        pub boom_decay: f64,
        pub output: f64,
        pub wet: f64,
    }

    pub fn read(dev: &Dev) -> Option<DrumBuss> {
        Some(DrumBuss {
            trim: dev.number("InputTrim", 1.0)?,
            comp: dev.on("EnableCompression"),
            drive: dev.number("DriveAmount", 0.0)?,
            kind: dev.choice("DriveType", 0)?,
            crunch: dev.number("CrunchAmount", 0.0)?,
            damp: dev.number("DampingFrequency", 20000.0)?,
            transients: dev.number("TransientShaping", 0.0)?,
            boom: dev.number("BoomAmount", 0.0)?,
            boom_freq: dev.number("BoomFrequency", 50.0)?,
            boom_decay: dev.number("BoomDecay", 0.5)?,
            output: dev.number("OutputGain", 1.0)?,
            wet: dev.number("DryWet", 1.0)?,
        })
    }

    #[derive(Clone, Debug)]
    pub struct State {
        set: DrumBuss,
        rate: f64,
        split: Svf,
        crunched: [f64; 2],
        damp: [f64; 2],
        /// The level, quickly and slowly followed, and that of the Comp.
        levels: [f64; 3],
        ring: [[f64; 2]; 2],
    }

    impl State {
        pub fn new(set: &DrumBuss, rate: f64, _from: u64) -> State {
            State {
                set: set.clone(),
                rate,
                split: Svf::default(),
                crunched: [0.0; 2],
                damp: [0.0; 2],
                levels: [0.0; 3],
                ring: [[0.0; 2]; 2],
            }
        }

        pub fn late(&self) -> usize {
            0
        }

        pub fn turn(&mut self, set: &DrumBuss) {
            self.set = set.clone();
        }

        pub fn play(&mut self, sound: &mut Stereo, _key: Option<&Stereo>) {
            let set = &self.set;
            let rate = self.rate;
            let gain = 1.0 + 3.0 * set.drive;
            let split = Bend::new(500.0, FRAC_1_SQRT_2, rate);
            let (dark, crisp) = (one_pole(set.damp, rate), one_pole(6000.0, rate));
            let late = slow(0.03, rate);
            let [comp_up, comp_down] = [0.005, 0.06].map(|seconds| slow(seconds, rate));
            // A resonance that a hit sets off.
            let ring_s = 0.05 + 1.5 * set.boom_decay * set.boom_decay;
            let (turn, stay) = (2.0 * PI * set.boom_freq / rate, (-1.0 / (ring_s * rate)).exp());
            let (across, along) = (stay * turn.sin(), stay * turn.cos());
            let [left, right] = sound;
            for (l, r) in left.iter_mut().zip(right) {
                let dry = [*l, *r];
                let mut x = dry.map(|sample| sample * set.trim);
                let loud = x[0].abs().max(x[1].abs());
                if set.comp {
                    let by = if loud > self.levels[2] { comp_up } else { comp_down };
                    self.levels[2] = loud + (self.levels[2] - loud) * by;
                    let over = (self.levels[2] / 0.18).max(1.0);
                    x = x.map(|sample| sample * crate::pow(over, -0.6) * 1.6);
                }
                self.levels[0] =
                    flushed(loud + (self.levels[0] - loud) * if loud > self.levels[0] { 0.0 } else { late });
                self.levels[1] = flushed(self.levels[1] + (self.levels[0] - self.levels[1]) * (1.0 - late));
                let snap = ((self.levels[0] - self.levels[1]) / (self.levels[0] + 1e-6)).clamp(0.0, 1.0);
                for (side, x) in x.iter_mut().enumerate() {
                    let driven = *x * gain;
                    let bent = match set.kind {
                        0 => driven.tanh(),
                        1 => super::super::saturator::soft(driven),
                        _ => driven.clamp(-1.0, 1.0),
                    };
                    let mut made = *x + (bent - *x) * set.drive.min(1.0).sqrt();
                    let [_, _, high] = self.split.step(side, made, split, false);
                    if set.transients != 0.0 {
                        let more = if set.transients > 0.0 { snap } else { 1.0 - snap };
                        made += high * set.transients * more;
                    }
                    if set.crunch > 0.0 {
                        let sine = (high * (1.0 + 4.0 * set.crunch)).sin();
                        self.crunched[side] = flushed(self.crunched[side] + crisp * (sine - self.crunched[side]));
                        made += (self.crunched[side] - high) * 0.7 * set.crunch;
                    }
                    self.damp[side] = flushed(self.damp[side] + dark * (made - self.damp[side]));
                    made = self.damp[side];
                    if set.boom > 0.0 {
                        let [a, b] = self.ring[side];
                        self.ring[side] =
                            [flushed(along * a - across * b + *x * turn), flushed(across * a + along * b)];
                        made += self.ring[side][0] * set.boom * 1.5;
                    }
                    *x = dry[side] + (made * set.output - dry[side]) * set.wet;
                }
                [*l, *r] = x;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Memory;
    use crate::near::Near;

    #[test]
    fn nothing_gets_over_the_ceiling() {
        let set = Near::Limiter(limiter::Limiter { gain: 12.0, ceiling: -1.0, release: 0.1, look: 0.003, linked: 1.0 });
        let side: Vec<f64> =
            (0..30000).map(|n| (f64::from(n) * 0.05).sin() * if n > 9000 { 0.9 } else { 0.1 }).collect();
        let made = set.run([side.clone(), side.clone()], None, 44100.0, &mut Memory::default(), true);
        let top = crate::pow(10.0, -1.0 / 20.0);
        assert_eq!(made[0].len(), 30000);
        assert!(made[0].iter().all(|sample| sample.abs() <= top + 1e-12));
        let gain = crate::pow(10.0, 12.0 / 20.0);
        assert!((made[0][5000] - side[5000] * gain).abs() < 1e-9, "a quiet sound is only louder, and in step");
    }

    #[test]
    fn a_glue_compressor_turns_the_loud_down() {
        let set = |threshold| {
            Near::GlueCompressor(glue::GlueCompressor {
                threshold,
                ratio: 4.0,
                attack: 0.001,
                release: 0.1,
                range: 70.0,
                makeup: 0.0,
                clip: false,
                wet: 1.0,
                keyed: false,
            })
        };
        let run = |threshold| {
            let side: Vec<f64> = (0..22050).map(|n| (f64::from(n) * 0.05).sin()).collect();
            let made = set(threshold).run([side.clone(), side], None, 44100.0, &mut Memory::default(), true);
            20.0 * made[0][11025..].iter().fold(0.0f64, |most, sample| most.max(sample.abs())).log10()
        };
        assert!(run(20.0).abs() < 0.01);
        assert!((run(-20.0) + 15.0).abs() < 2.0, "{}", run(-20.0));
    }
}
