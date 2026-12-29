//! Stand-ins of our own for Live's devices: with the same settings they sound like them, and are not the same samples.
//!
//! What is measured to the last bits is elsewhere (`eq8`, `utility`, `compressor`). What is here is built from what
//! Live's manual says of each control, and from what was heard of the device in Live's own prints, where there were some.
//! Each says in its own file what is known and what is a guess.
//!
//! A new one is a module and a line in `devices!`: its settings (`read` from the device's part of a set), and a `State`
//! that is made for them (`new`), gets others on the way (`turn`), says how late it answers (`late`), and plays.

pub mod filters;
pub mod half;
pub mod saturator;

use serde::{Deserialize, Serialize};

use crate::envelope::Scale;
use crate::set::Dev;
use crate::{Memory, Stereo};

/// Raise it when the sound of any of these changes: what the cache holds of them is then left behind.
pub const VERSION: i64 = 1;

/// Samples between two settings of one whose controls glide.
pub const STEP: usize = 32;

macro_rules! devices {
    ($($tag:literal => $module:ident::$Set:ident),* $(,)?) => {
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
            fn new(set: &Near, rate: f64) -> (State, usize) {
                match set {
                    $(Near::$Set(set) => {
                        let state = $module::State::new(set, rate);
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
    "Saturator" => saturator::Saturator,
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
        let running = memory.near.get_or_insert_with(|| {
            let (state, late) = State::new(self, rate);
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
        self.state.play(&mut sound, key);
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
