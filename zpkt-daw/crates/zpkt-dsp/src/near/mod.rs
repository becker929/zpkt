//! Stand-ins of our own for Live's devices: with the same settings they sound like them, and are not the same samples.
//!
//! What is measured to the last bits is elsewhere (`eq8`, `utility`, `compressor`). What is here is built from what
//! Live's manual says of each control, and from what was heard of the device in Live's own prints, where there were some.
//! Each says in its own file what is known and what is a guess.
//!
//! A new one is a module and a line in `devices!`: its settings (`read` from the device's part of a set), and a `State`
//! that is made for them (`new`), gets others on the way (`turn`), says how late it answers (`late`), and plays.

pub mod auto_filter;
pub mod channel_eq;
pub mod colour;
pub mod dynamics;
pub mod filters;
pub mod gate;
pub mod half;
pub mod reverb;
pub mod sampler;
pub mod saturator;
pub mod wavetable;

use serde::{Deserialize, Serialize};

use std::sync::atomic::{AtomicBool, Ordering};

use colour::{erosion, overdrive, redux};
use dynamics::{drum_buss, glue, limiter};

use crate::envelope::Scale;
use crate::set::Dev;
use crate::{Memory, Stereo};

/// Raise it when the sound of any of these changes: what the cache holds of them is then left behind.
pub const VERSION: i64 = 2;

/// Samples between two settings of one whose controls glide.
pub const STEP: usize = 32;

const PIECE: usize = 1 << 16;

static STOPPED: AtomicBool = AtomicBool::new(false);

/// Have everything here that plays end soon, and wrong: what it answers is to be thrown away. Until it is told `false`.
pub fn stop(yes: bool) {
    STOPPED.store(yes, Ordering::SeqCst);
}

pub fn stopped() -> bool {
    STOPPED.load(Ordering::SeqCst)
}

macro_rules! devices {
    ($($tag:literal => $module:ident::$Set:ident),* $(,)?) => {
        const TAGS: &[&str] = &[$($tag),*];

        /// What one of them is set to.
        #[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
        #[serde(tag = "device")]
        pub enum Near {
            $($Set($module::$Set),)*
        }

        /// One that runs: what it keeps from one sample to the next.
        #[derive(Clone, Debug)]
        enum State {
            $($Set(Box<$module::State>),)*
        }

        /// What a device of Live's is set to, for its stand-in. None: it has none, or none for these settings.
        pub fn read(dev: &Dev) -> Option<Near> {
            match dev.tag.as_str() {
                $($tag => $module::read(dev).map(Near::$Set),)*
                _ => None,
            }
        }

        impl State {
            /// It, and how many samples late it answers.
            fn new(set: &Near, rate: f64, from: u64) -> (State, usize) {
                match set {
                    $(Near::$Set(set) => {
                        let state = $module::State::new(set, rate, from);
                        let late = state.late();
                        (State::$Set(Box::new(state)), late)
                    })*
                }
            }

            /// Its settings are others from here on.
            fn turn(&mut self, to: &Near) {
                match (self, to) {
                    $((State::$Set(state), Near::$Set(set)) => state.turn(set),)*
                    #[allow(unreachable_patterns)] // a device stays what it is
                    _ => {}
                }
            }

            fn play(&mut self, sound: &mut Stereo, key: Option<&Stereo>) {
                match self {
                    $(State::$Set(state) => state.play(sound, key),)*
                }
            }
        }
    };
}

devices! {
    "AutoFilter2" => auto_filter::AutoFilter,
    "ChannelEq" => channel_eq::ChannelEq,
    "DrumBuss" => drum_buss::DrumBuss,
    "Erosion2" => erosion::Erosion,
    "Gate" => gate::Gate,
    "GlueCompressor" => glue::GlueCompressor,
    "Limiter" => limiter::Limiter,
    "Overdrive" => overdrive::Overdrive,
    "Redux2" => redux::Redux,
    "Reverb" => reverb::Reverb,
    "Saturator" => saturator::Saturator,
}

/// A setting that does not read as what it should be.
pub const ODD: &str = "a setting that zpkt does not know";

/// Why `read` has nothing for this device, in a few words. Empty: zpkt has no such device.
pub fn lacks(dev: &Dev) -> String {
    let number = |name: &str| dev.choice(name, 0).unwrap_or(-1);
    match dev.tag.as_str() {
        "AutoFilter2" => match number("Filter_Type") {
            0..=4 => ODD.into(),
            kind => format!("filter type {kind}"),
        },
        "Gate" if dev.on("SideListen") || dev.on("SideChainListen") => "it plays its sidechain".into(),
        "Saturator" if !(0..=7).contains(&number("Type")) => format!("curve type {}", number("Type")),
        tag if TAGS.contains(&tag) => ODD.into(),
        _ => String::new(),
    }
}

/// A number from 0 to 1 that looks like chance, and is the same each time.
pub fn chance(of: u64) -> f64 {
    let mut x = of.wrapping_mul(0x9E37_79B9_7F4A_7C15).wrapping_add(0x1234_5678_9ABC_DEF1);
    x = (x ^ (x >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    ((x ^ (x >> 31)) >> 11) as f64 / (1u64 << 53) as f64
}

/// Left and right gain of a balance from -1 to 1, as a track of Live's has it: nothing changes in the middle.
pub fn pan_gains(pan: f64) -> [f64; 2] {
    let angle = (pan + 1.0) * std::f64::consts::FRAC_PI_4;
    [angle.cos() * std::f64::consts::SQRT_2, angle.sin() * std::f64::consts::SQRT_2]
}

/// An instrument of ours in place of one of Live's: what plays the notes of a pad, or of a track.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(tag = "device")]
pub enum Player {
    Sampler(sampler::Sampler),
    Wavetable(wavetable::Wavetable),
}

/// The scale that a control glides on, by its name.
pub fn scale(path: &str) -> Scale {
    let name = path.rsplit('/').next().unwrap_or(path);
    if name.contains("Freq") { Scale::Log } else { Scale::Same }
}

#[derive(Clone, Debug)]
pub struct Running {
    state: State,
    set: Near,
    /// It answers so many samples late, and so many of them are still to be left out.
    late: usize,
    early: usize,
}

impl Near {
    /// The device's sound, in step with what it was given. With a memory that is used again, `sound` is a piece of a
    /// longer one: until its `last` piece fewer frames come out than went in, where the device answers late.
    pub fn run(&self, sound: Stereo, key: Option<Stereo>, rate: f64, memory: &mut Memory, last: bool) -> Stereo {
        let from = memory.from;
        let running = memory.near.get_or_insert_with(|| {
            let (state, late) = State::new(self, rate, from);
            Running { state, set: self.clone(), late, early: late }
        });
        if running.set != *self {
            running.state.turn(self);
            running.set = self.clone();
        }
        running.on(sound, key.as_ref(), last)
    }
}

impl Running {
    fn on(&mut self, mut sound: Stereo, key: Option<&Stereo>, last: bool) -> Stereo {
        let frames = sound[0].len();
        if frames <= PIECE {
            self.state.play(&mut sound, key);
        }
        let part = |of: &Stereo, at: usize| {
            of.each_ref().map(|side| side.get(at..frames.min(at + PIECE).min(side.len())).unwrap_or_default().to_vec())
        };
        for at in (0..frames).step_by(PIECE).filter(|_| frames > PIECE).take_while(|_| !stopped()) {
            let mut piece = part(&sound, at);
            self.state.play(&mut piece, key.map(|key| part(key, at)).as_ref());
            for (side, piece) in sound.iter_mut().zip(piece) {
                side[at..at + piece.len()].copy_from_slice(&piece);
            }
        }
        if last && self.late > 0 {
            let mut rest = [vec![0.0; self.late], vec![0.0; self.late]];
            self.state.play(&mut rest, None);
            sound.iter_mut().zip(rest).for_each(|(side, rest)| side.extend(rest));
        }
        let skip = self.early.min(sound[0].len());
        self.early -= skip;
        sound.iter_mut().for_each(|side| drop(side.drain(..skip)));
        sound
    }
}
