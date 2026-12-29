//! The sound that `zpkt daw` makes itself.
//!
//! Each part does what its Python does, in the same order, so that both give the same samples: `zpkt.daw.native`
//! (Live's EQ Eight, Utility and Compressor, and envelopes) and `zpkt.daw.drumrack` (a pad's sample). How they were
//! measured in Live is written there. `ffi` has the C functions that Python calls.
//!
//! No multiplication and addition is fused here, on any processor: what a Mac makes is what Linux makes, as far as the
//! system's own `exp`, `pow`, `log10`, `sin` and `cos` agree.

pub mod biquad;
pub mod compressor;
pub mod device;
pub mod envelope;
pub mod eq8;
pub mod ffi;
pub mod hear;
pub mod hits;
pub mod measure;
pub mod near;
pub mod set;
pub mod simpler;
pub mod utility;

/// `base` to the power of `to`, by the system's own `pow`, as Python has it. The compiler would make `exp2` of a power
/// of two, and that is another number in the last bit now and then.
#[inline]
pub fn pow(base: f64, to: f64) -> f64 {
    std::hint::black_box(base).powf(to)
}

/// Two sides of the same length.
pub type Stereo = [Vec<f64>; 2];

/// A setting: one number, or one for every sample where an envelope moves it.
#[derive(Clone, Debug, PartialEq)]
pub enum Num {
    One(f64),
    Each(std::sync::Arc<Vec<f64>>),
}

impl Num {
    #[inline]
    pub fn at(&self, frame: usize) -> f64 {
        match self {
            Num::One(value) => *value,
            Num::Each(values) => values[frame],
        }
    }

    pub fn all(&self, same: impl Fn(f64) -> bool) -> bool {
        match self {
            Num::One(value) => same(*value),
            Num::Each(values) => values.iter().all(|value| same(*value)),
        }
    }

    pub fn map(&self, to: impl Fn(f64) -> f64) -> Num {
        match self {
            Num::One(value) => Num::One(to(*value)),
            Num::Each(values) => Num::Each(values.iter().map(|value| to(*value)).collect::<Vec<_>>().into()),
        }
    }
}

impl<'de> serde::Deserialize<'de> for Num {
    fn deserialize<D: serde::Deserializer<'de>>(from: D) -> Result<Self, D::Error> {
        f64::deserialize(from).map(Num::One)
    }
}

/// What a device keeps from one piece of a sound to the next: its filters in the order in which it comes to them, and
/// the Compressor's envelopes and waiting sound. The pieces one after another are then the whole sound to the last bit.
#[derive(Clone, Debug, Default)]
pub struct Memory {
    pub(crate) filters: Vec<Vec<biquad::State>>,
    pub(crate) turn: usize,
    pub(crate) mean: f32,
    pub(crate) reduction: f64,
    pub(crate) waiting: Option<(Stereo, usize)>,
    pub(crate) near: Option<near::Running>,
    pub(crate) from: u64,
}

impl Memory {
    /// For a sound that begins at this sample of the song: what turns by itself in a device is then where it would be.
    pub fn from(song_frame: u64) -> Memory {
        Memory { from: song_frame, ..Memory::default() }
    }
}

#[cfg(test)]
mod tests {
    unsafe extern "C" {
        safe fn pow(base: f64, to: f64) -> f64;
    }

    #[test]
    fn a_power_is_the_systems_own() {
        for cents in -4800..=4800 {
            let to = f64::from(cents) / 1200.0;
            for base in [2.0, 10.0] {
                assert_eq!(super::pow(base, to), pow(std::hint::black_box(base), to), "{base} to the {to}");
            }
        }
    }
}
