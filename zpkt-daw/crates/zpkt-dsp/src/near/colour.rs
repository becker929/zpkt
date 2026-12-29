//! Small effects that bend a sound: Live's Overdrive, Erosion and Redux. What each control does is in the manual.
//!
//! A guess in Overdrive: how much gain a Drive of 100 % is, and that it bends the band alone. In Erosion: how far an
//! Amount of 1 moves the sound. In Redux: Jitter is left out, and so are its filters' exact places.

pub mod overdrive {
    use serde::{Deserialize, Serialize};

    use super::super::auto_filter::{Bend, Svf};
    use super::super::filters::{flushed, one_pole, slow};
    use crate::Stereo;
    use crate::set::Dev;

    const MOST_DB: f64 = 40.0;

    #[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
    pub struct Overdrive {
        pub freq: f64,
        /// Octaves.
        pub width: f64,
        /// Each from 0 to 1.
        pub drive: f64,
        pub tone: f64,
        pub dynamics: f64,
        pub wet: f64,
    }

    pub fn read(dev: &Dev) -> Option<Overdrive> {
        Some(Overdrive {
            freq: dev.number("MidFreq", 1250.0)?,
            width: dev.number("BandWidth", 6.5)?,
            drive: dev.number("Drive", 50.0)? / 100.0,
            tone: dev.number("Tone", 50.0)? / 100.0,
            dynamics: dev.number("PreserveDynamics", 0.5)?,
            wet: dev.number("DryWet", 50.0)? / 100.0,
        })
    }

    #[derive(Clone, Debug)]
    pub struct State {
        set: Overdrive,
        rate: f64,
        cuts: [Svf; 2],
        tone: [f64; 2],
        levels: [f64; 2],
    }

    impl State {
        pub fn new(set: &Overdrive, rate: f64, _from: u64) -> State {
            State { set: set.clone(), rate, cuts: [Svf::default(); 2], tone: [0.0; 2], levels: [0.0; 2] }
        }

        pub fn late(&self) -> usize {
            0
        }

        pub fn turn(&mut self, set: &Overdrive) {
            self.set = set.clone();
        }

        pub fn play(&mut self, sound: &mut Stereo, _key: Option<&Stereo>) {
            let set = &self.set;
            let q = std::f64::consts::FRAC_1_SQRT_2;
            let edge = |octaves: f64| Bend::new(set.freq * crate::pow(2.0, octaves), q, self.rate);
            let (from, to) = (edge(-set.width / 2.0), edge(set.width / 2.0));
            let gain = crate::pow(10.0, MOST_DB * set.drive / 20.0);
            let dark = one_pole(1000.0 * crate::pow(20.0, set.tone), self.rate);
            let follow = slow(0.02, self.rate);
            let [left, right] = sound;
            for (l, r) in left.iter_mut().zip(right) {
                let mut made = [0.0; 2];
                for (side, x) in [*l, *r].into_iter().enumerate() {
                    let [_, _, high] = self.cuts[0].step(side, x, from, false);
                    let [band, _, _] = self.cuts[1].step(side, high, to, false);
                    let bent = (band * gain).tanh();
                    self.tone[side] = flushed(self.tone[side] + dark * (bent - self.tone[side]));
                    made[side] = self.tone[side];
                }
                let loud = |[l, r]: [f64; 2]| l * l + r * r;
                self.levels[0] = flushed(self.levels[0] + (1.0 - follow) * (loud([*l, *r]) - self.levels[0]));
                self.levels[1] = flushed(self.levels[1] + (1.0 - follow) * (loud(made) - self.levels[1]));
                // Dynamics gives the bent sound the level of the one that came, as far as it is turned up.
                let as_before = ((self.levels[0] + 1e-9) / (self.levels[1] + 1e-9)).min(1.0);
                let by = crate::pow(as_before, 0.5 * set.dynamics);
                *l += (made[0] * by - *l) * set.wet;
                *r += (made[1] * by - *r) * set.wet;
            }
        }
    }
}

pub mod erosion {
    use std::f64::consts::PI;

    use serde::{Deserialize, Serialize};

    use super::super::auto_filter::{Bend, Svf};
    use super::super::chance;
    use crate::Stereo;
    use crate::set::Dev;

    const MOST_S: f64 = 0.0004; // that an Amount of 1 moves the sound by, either way
    const HELD: usize = 128;

    #[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
    pub struct Erosion {
        pub amount: f64,
        pub freq: f64,
        pub width: f64,
        /// 0 is a sine, 1 is noise.
        pub noise: f64,
        pub stereo: f64,
    }

    pub fn read(dev: &Dev) -> Option<Erosion> {
        Some(Erosion {
            amount: dev.number("Amount", 0.0)?,
            freq: dev.number("Frequency", 1000.0)?,
            width: dev.number("FilterWidth", 0.5)?,
            noise: dev.number("NoiseBlend", 0.0)?,
            stereo: dev.number("StereoWidth", 0.0)?,
        })
    }

    #[derive(Clone, Debug)]
    pub struct State {
        set: Erosion,
        rate: f64,
        band: Svf,
        held: [[f64; HELD]; 2],
        count: u64,
        turns: f64,
    }

    impl State {
        pub fn new(set: &Erosion, rate: f64, from: u64) -> State {
            State {
                set: set.clone(),
                rate,
                band: Svf::default(),
                held: [[0.0; HELD]; 2],
                count: from,
                turns: (from as f64 * set.freq / rate).fract(),
            }
        }

        /// The delay that moves lies around this one.
        pub fn late(&self) -> usize {
            ((MOST_S * self.rate).ceil() as usize + 2).min(HELD / 2 - 2)
        }

        pub fn turn(&mut self, set: &Erosion) {
            self.set = set.clone();
        }

        pub fn play(&mut self, sound: &mut Stereo, _key: Option<&Stereo>) {
            let set = &self.set;
            let far = set.amount.clamp(0.0, 1.0) * MOST_S * self.rate;
            let around = self.late() as f64;
            let q = 1.0 / (0.05 + 1.5 * set.width.clamp(0.0, 1.0));
            let bend = Bend::new(set.freq, q, self.rate);
            // A narrow band of noise has little of its power, so it is made as loud as the sine.
            let loud = 1.6 * (self.rate / (PI * set.freq.max(20.0) / q)).sqrt().min(40.0) * 0.5;
            let [left, right] = sound;
            for (l, r) in left.iter_mut().zip(right) {
                let noise = [0u64, 1 << 40].map(|seed| 2.0 * chance(self.count + seed) - 1.0);
                let sine = (2.0 * PI * self.turns).sin();
                self.turns = (self.turns + set.freq / self.rate).fract();
                let [one, other] = [0, 1].map(|side| {
                    let [_, band, _] = self.band.step(side, noise[side], bend, false);
                    (band * loud).clamp(-1.0, 1.0)
                });
                let at = (self.count % HELD as u64) as usize;
                self.count += 1;
                let moved = [one, one + (other - one) * set.stereo.clamp(0.0, 1.0)];
                for (side, sample) in [&mut *l, &mut *r].into_iter().enumerate() {
                    self.held[side][at] = *sample;
                    let ago = around + far * (sine * (1.0 - set.noise) + moved[side] * set.noise);
                    let whole = ago as usize;
                    let part = ago - whole as f64;
                    let get = |ago: usize| self.held[side][(at + HELD - ago) % HELD];
                    *sample = get(whole) * (1.0 - part) + get(whole + 1) * part;
                }
            }
        }
    }
}

pub mod redux {
    use serde::{Deserialize, Serialize};

    use crate::Stereo;
    use crate::set::Dev;

    #[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
    pub struct Redux {
        pub rate: f64,
        pub bits: f64,
        pub wet: f64,
    }

    pub fn read(dev: &Dev) -> Option<Redux> {
        Some(Redux {
            rate: dev.number("SampleRate", 40000.0)?,
            bits: dev.number("BitDepth", 16.0)?,
            wet: dev.number("DryWet", 1.0)?,
        })
    }

    #[derive(Clone, Debug)]
    pub struct State {
        set: Redux,
        rate: f64,
        way: f64,
        held: [f64; 2],
    }

    impl State {
        pub fn new(set: &Redux, rate: f64, _from: u64) -> State {
            State { set: set.clone(), rate, way: 1.0, held: [0.0; 2] }
        }

        pub fn late(&self) -> usize {
            0
        }

        pub fn turn(&mut self, set: &Redux) {
            self.set = set.clone();
        }

        pub fn play(&mut self, sound: &mut Stereo, _key: Option<&Stereo>) {
            // As it is when it is put in, it takes 40 kHz and 16 bits: nothing that is heard.
            let step = if self.set.rate >= 0.9 * self.rate { 1.0 } else { self.set.rate / self.rate };
            let steps = crate::pow(2.0, self.set.bits.clamp(1.0, 24.0) - 1.0);
            let [left, right] = sound;
            for (l, r) in left.iter_mut().zip(right) {
                self.way += step;
                if self.way >= 1.0 {
                    self.way = self.way.fract();
                    self.held = [*l, *r].map(|sample| (sample * steps).round() / steps);
                }
                *l += (self.held[0] - *l) * self.set.wet;
                *r += (self.held[1] - *r) * self.set.wet;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::near::Near;
    use crate::{Memory, Stereo};

    fn tone(freq: f64, level: f64) -> Stereo {
        let turn = 2.0 * std::f64::consts::PI * freq / 44100.0;
        let side: Vec<f64> = (0..22050).map(|n| level * (turn * f64::from(n)).sin()).collect();
        [side.clone(), side]
    }

    fn run(set: Near, sound: Stereo) -> Stereo {
        set.run(sound, None, 44100.0, &mut Memory::default(), true)
    }

    #[test]
    fn an_overdrive_bends_its_band() {
        let set = overdrive::Overdrive { freq: 2000.0, width: 4.0, drive: 0.8, tone: 1.0, dynamics: 0.0, wet: 1.0 };
        let made = run(Near::Overdrive(set.clone()), tone(2000.0, 0.3));
        let peak = made[0][10000..].iter().fold(0.0f64, |most, sample| most.max(sample.abs()));
        assert!((0.8..1.05).contains(&peak), "{peak}");
        let dry = run(Near::Overdrive(overdrive::Overdrive { wet: 0.0, ..set }), tone(2000.0, 0.3));
        assert_eq!(dry, tone(2000.0, 0.3));
    }

    #[test]
    fn an_erosion_of_nothing_is_the_sound_itself_in_step() {
        let set =
            |amount| Near::Erosion(erosion::Erosion { amount, freq: 775.0, width: 0.1, noise: 0.3, stereo: 0.25 });
        let sound = tone(500.0, 0.5);
        let still = run(set(0.0), sound.clone());
        assert!(still[0].iter().zip(&sound[0]).skip(100).all(|(made, was)| (made - was).abs() < 1e-9));
        let moved = run(set(0.5), sound.clone());
        let apart = moved[0].iter().zip(&sound[0]).map(|(made, was)| (made - was).powi(2)).sum::<f64>() / 22050.0;
        assert!((1e-3..0.15).contains(&apart.sqrt()), "{}", apart.sqrt());
        assert!(moved[0] != moved[1]);
    }
}
