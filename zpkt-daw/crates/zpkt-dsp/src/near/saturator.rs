//! Live's Saturator.
//!
//! Known from Live (`native.py`: its answers to a ramp, without oversampling): the curves have no memory. Soft Sine is
//! sin(pi/2 x), Sinoid Fold the same without a ceiling, and Analog Clip is the input itself up to 0.3. The manual says
//! what the controls do: Color is a pair of filters before the curve and the opposite ones behind it, Soft Clip is the
//! Analog Clip curve once more. A guess: how Analog Clip gets from 0.3 to its ceiling, the two curves between Soft Sine
//! and Digital Clip, the Waveshaper's numbers, and where Base's shelf lies.

use std::f64::consts::FRAC_PI_2;

use serde::{Deserialize, Serialize};

use super::filters::{Biquads, section};
use super::half::{Four, LATE};
use crate::Stereo;
use crate::biquad::{BELL, LOW_CUT_12, LOW_SHELF};
use crate::set::Dev;

/// Up to here Analog Clip and Soft Clip change nothing.
const LINEAR: f64 = 0.3;
const BASE_HZ: f64 = 110.0;
const DC_HZ: f64 = 5.0;
const HELD: usize = 512; // samples after which nothing is left of a sound in the oversampler, or on its way

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
pub enum Curve {
    AnalogClip,
    SoftSine,
    MediumCurve,
    HardCurve,
    SinoidFold,
    DigitalClip,
    Waveshaper,
    BassShaper,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Saturator {
    pub curve: Curve,
    /// Both in dB.
    pub drive: f64,
    pub output: f64,
    pub wet: f64,
    pub dc: bool,
    /// Four times the rate inside.
    pub fine: bool,
    /// 0: nothing; 1: Soft Clip; 2: Hard Clip.
    pub clip: i64,
    /// Color: the Base shelf in dB; the bell's frequency, width and depth in dB.
    pub color: Option<[f64; 4]>,
    /// The Waveshaper's Drive, Curve, Depth, Lin, Damp and Period, or the Bass Shaper's threshold in dB.
    pub shape: [f64; 6],
}

/// The settings, from the device's part of a set.
pub fn read(dev: &Dev) -> Option<Saturator> {
    let curve = match dev.choice("Type", 0)? {
        0 => Curve::AnalogClip,
        1 => Curve::SoftSine,
        2 => Curve::MediumCurve,
        3 => Curve::HardCurve,
        4 => Curve::SinoidFold,
        5 => Curve::DigitalClip,
        6 => Curve::Waveshaper,
        7 => Curve::BassShaper,
        _ => return None,
    };
    let clip = match dev.text("PostClip") {
        Some("true") => 1,
        Some("false") | None => 0,
        Some(_) => dev.choice("PostClip", 0)?,
    };
    let color = [
        dev.number("BaseDrive", 0.0)?,
        dev.number("ColorFrequency", 1000.0)?,
        dev.number("ColorWidth", 0.3)?,
        dev.number("ColorDepth", 0.0)?,
    ];
    let mut shape = [0.0; 6];
    if curve == Curve::BassShaper {
        shape[0] = dev.number("BassShaperThreshold", -50.0)?;
    } else if curve == Curve::Waveshaper {
        for (value, name) in shape.iter_mut().zip(["WsDrive", "WsCurve", "WsDepth", "WsLin", "WsDamp", "WsPeriod"]) {
            *value = dev.number(name, 0.0)?;
        }
    }
    Some(Saturator {
        curve,
        drive: dev.number("PreDrive", 0.0)?,
        output: dev.number("PostDrive", 0.0)?,
        wet: dev.number("DryWet", 1.0)?,
        dc: dev.on("PreDcFilter"),
        fine: dev.on("Oversampling"),
        clip,
        color: dev.on("ColorOn").then_some(color),
        shape,
    })
}

#[derive(Clone, Debug)]
pub struct State {
    set: Saturator,
    rate: f64,
    four: Option<[Four; 2]>,
    before: Biquads,
    after: Biquads,
    /// The sound as it came, as late as what is made of it.
    dry: [Vec<f64>; 2],
    at: usize,
    /// For so many samples nothing has come, on each side.
    quiet: [usize; 2],
    into: f64,
    out: f64,
}

fn gain(db: f64) -> f64 {
    crate::pow(10.0, db / 20.0)
}

/// The input itself at first, then ever less of it, up to 1.
#[inline]
pub fn soft(x: f64) -> f64 {
    let over = x.abs() - LINEAR;
    if over <= 0.0 {
        return x;
    }
    let way = 2.0 * (1.0 - LINEAR); // where a parabola that begins as steep as the line is level
    let over = over.min(way);
    (LINEAR + over - over * over / (2.0 * way)).copysign(x)
}

impl Saturator {
    #[inline]
    fn bend(&self, x: f64) -> f64 {
        match self.curve {
            Curve::AnalogClip => soft(x),
            Curve::SoftSine => (FRAC_PI_2 * x.clamp(-1.0, 1.0)).sin(),
            Curve::MediumCurve => (2.0 * x).tanh(),
            Curve::HardCurve => (4.0 * x).tanh(),
            Curve::SinoidFold => (FRAC_PI_2 * x).sin(),
            Curve::DigitalClip => x.clamp(-1.0, 1.0),
            Curve::Waveshaper => self.waveshaper(x),
            Curve::BassShaper => {
                let from = gain(self.shape[0]);
                let over = x.abs() - from;
                if over <= 0.0 {
                    x
                } else {
                    (from + (1.0 - from).max(0.05) * (over / (1.0 - from).max(0.05)).tanh()).copysign(x)
                }
            }
        }
    }

    /// Lin is the slope, Curve bends it by an overtone of the third order, Depth lays a sine of Period waves over it,
    /// and Damp flattens it around nothing. Drive is how much of all this there is.
    fn waveshaper(&self, x: f64) -> f64 {
        let [drive, curve, depth, lin, damp, period] = self.shape;
        let at = x.clamp(-1.0, 1.0);
        let line = lin * at + curve * (1.5 * at - 0.5 * at * at * at) * (1.0 - lin).max(0.0);
        let wave = depth * (FRAC_PI_2 * 4.0 * period.max(0.0) * at).sin();
        let near = if damp > 0.0 { 1.0 - (-(at / (0.2 * damp)).powi(2)).exp() } else { 1.0 };
        let shaped = ((line + wave) * near).clamp(-1.0, 1.0);
        at + (shaped - at) * drive
    }
}

impl State {
    pub fn new(set: &Saturator, rate: f64, _from: u64) -> State {
        let four = set.fine.then(|| [Four::default(), Four::default()]);
        let late = if set.fine { LATE } else { 0 };
        let mut out = State {
            set: set.clone(),
            rate,
            four,
            before: Biquads::default(),
            after: Biquads::default(),
            dry: [vec![0.0; late], vec![0.0; late]],
            at: 0,
            quiet: [0; 2],
            into: 0.0,
            out: 0.0,
        };
        out.turn(set);
        out
    }

    pub fn late(&self) -> usize {
        self.dry[0].len()
    }

    pub fn turn(&mut self, set: &Saturator) {
        self.set = Saturator { fine: self.set.fine, ..set.clone() };
        (self.into, self.out) = (gain(set.drive), gain(set.output));
        let (mut before, mut after) = (Vec::new(), Vec::new());
        if set.dc {
            before.push(section(LOW_CUT_12, DC_HZ, 0.0, 0.5, self.rate));
        }
        if let Some([base, freq, width, depth]) = set.color {
            // A width of nothing is a narrow bell, one of 1 some four octaves.
            let q = crate::pow(2.0, 2.5 - 4.5 * width.clamp(0.0, 1.0));
            for (row, way) in [(&mut before, 1.0), (&mut after, -1.0)] {
                row.push(section(LOW_SHELF, BASE_HZ, way * base, 0.7, self.rate));
                row.push(section(BELL, freq, way * depth, q, self.rate));
            }
        }
        self.before.set(before);
        self.after.set(after);
    }

    pub fn play(&mut self, sound: &mut Stereo, _key: Option<&Stereo>) {
        let State { set, four, before, after, dry, into, out, quiet, .. } = self;
        let (set, late, wet) = (&*set, dry[0].len(), set.wet.clamp(0.0, 1.0));
        let start = self.at;
        let still = set.bend(0.0) == 0.0;
        for (side, (sound, dry)) in sound.iter_mut().zip(dry).enumerate() {
            let (mut at, quiet) = (start, &mut quiet[side]);
            for sample in sound.iter_mut() {
                if still && *sample == 0.0 && *quiet > HELD && before.rests(side) && after.rests(side) {
                    at = if at + 1 >= late { 0 } else { at + 1 }; // nothing in, and nothing left inside
                    continue;
                }
                let mut came = *sample;
                if late > 0 {
                    std::mem::swap(&mut came, &mut dry[at]);
                    at = if at + 1 == late { 0 } else { at + 1 };
                }
                let fed = before.step(side, *sample * *into);
                *quiet = if fed == 0.0 { *quiet + 1 } else { 0 };
                let bent = match four {
                    Some(four) => four[side].bend(fed, |x| set.bend(x)),
                    None => set.bend(fed),
                };
                let made = after.step(side, bent) * *out;
                let made = match set.clip {
                    1 => soft(made),
                    2 => made.clamp(-1.0, 1.0),
                    _ => made,
                };
                *sample = came * (1.0 - wet) + made * wet;
            }
            self.at = at;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Memory;
    use crate::near::Near;

    fn plain(curve: Curve, fine: bool) -> Saturator {
        Saturator { curve, drive: 0.0, output: 0.0, wet: 1.0, dc: false, fine, clip: 0, color: None, shape: [0.0; 6] }
    }

    fn sine(freq: f64, level: f64, frames: usize) -> Stereo {
        let side: Vec<f64> =
            (0..frames).map(|n| level * (2.0 * std::f64::consts::PI * freq * n as f64 / 44100.0).sin()).collect();
        [side.clone(), side]
    }

    #[test]
    fn each_curve_begins_as_the_input_and_ends_at_its_ceiling() {
        for (curve, slope) in [
            (Curve::AnalogClip, 1.0),
            (Curve::SoftSine, FRAC_PI_2),
            (Curve::DigitalClip, 1.0),
            (Curve::SinoidFold, FRAC_PI_2),
        ] {
            let set = plain(curve, false);
            assert!((set.bend(1e-4) / 1e-4 - slope).abs() < 1e-3, "{curve:?}");
            assert!((-300..=300).all(|n| set.bend(f64::from(n) / 50.0).abs() <= 1.0 + 1e-12), "{curve:?}");
        }
        assert_eq!(soft(0.3), 0.3);
        assert_eq!(soft(-9.0), -1.0);
    }

    #[test]
    fn a_quiet_sound_comes_out_in_step() {
        let sound = sine(500.0, 0.2, 9000);
        let set = Near::Saturator(plain(Curve::AnalogClip, true));
        let made = set.run(sound.clone(), None, 44100.0, &mut Memory::default(), true);
        assert_eq!(made[0].len(), 9000);
        let far = (1000..8000).map(|n| (made[0][n] - sound[0][n]).abs()).fold(0.0, f64::max);
        assert!(far < 1e-5, "{far}");
    }

    #[test]
    fn in_pieces_it_is_the_same() {
        let sound = sine(700.0, 1.4, 7000);
        for fine in [false, true] {
            let mut set = plain(Curve::HardCurve, fine);
            (set.wet, set.color, set.dc) = (0.6, Some([3.0, 900.0, 0.3, 6.0]), true);
            let set = Near::Saturator(set);
            let whole = set.run(sound.clone(), None, 44100.0, &mut Memory::default(), true);
            let (mut memory, mut left) = (Memory::default(), Vec::new());
            for (from, to) in [(0, 20), (20, 3000), (3000, 7000)] {
                let piece = sound.each_ref().map(|side| side[from..to].to_vec());
                left.extend(set.run(piece, None, 44100.0, &mut memory, to == 7000)[0].iter().copied());
            }
            assert_eq!(left, whole[0]);
        }
    }

    #[test]
    fn it_goes_on_after_a_silence_as_if_it_had_run_through_it() {
        let mut sound = sine(700.0, 1.4, 9000);
        sound.iter_mut().for_each(|side| side[2000..6000].fill(0.0));
        let mut set = plain(Curve::HardCurve, true);
        (set.wet, set.color) = (0.6, Some([3.0, 900.0, 0.3, 6.0]));
        let made = Near::Saturator(set.clone()).run(sound.clone(), None, 44100.0, &mut Memory::default(), true);
        let later = sound.each_ref().map(|side| side[5900..].to_vec());
        let alone = Near::Saturator(set).run(later, None, 44100.0, &mut Memory::default(), true);
        let far =
            made[0][5900..].iter().zip(&alone[0]).fold(0.0f64, |most, (one, other)| most.max((one - other).abs()));
        assert!(far < 1e-9, "{far}");
    }

    #[test]
    fn overtones_do_not_fold_back() {
        // 9 kHz bent hard: its fifth overtone would come back at 900 Hz.
        let made = |fine| {
            let set = Near::Saturator(plain(Curve::DigitalClip, fine));
            let out = set.run(sine(9000.0, 4.0, 44100), None, 44100.0, &mut Memory::default(), true);
            let turn = 2.0 * std::f64::consts::PI * 900.0 / 44100.0;
            let (re, im) = out[0].iter().enumerate().fold((0.0, 0.0), |(re, im), (n, sample)| {
                (re + sample * (turn * n as f64).cos(), im + sample * (turn * n as f64).sin())
            });
            (re * re + im * im).sqrt() / 22050.0
        };
        assert!(made(false) > 0.05, "{}", made(false));
        assert!(made(true) < 1e-3, "{}", made(true));
    }
}
