//! A song made from its project (`zpkt.daw.render` and what is around it).

pub mod clips;
pub mod command;
pub mod first;
pub mod house;
pub mod keeper;
pub mod knobs;
pub mod lacks;
pub mod place;
pub mod places;
pub mod pool;
pub mod prover;
pub mod rack;
pub mod render;
pub mod returns;
mod shelf;
pub mod store;
pub mod wav;

pub use zpkt_base::plan;

pub use render::{Crew, Options, Render};

/// Two sides of the same length, as every sound between two jobs is.
pub type Sound = [Vec<f32>; 2];

pub fn silence(frames: usize) -> Sound {
    [vec![0.0; frames], vec![0.0; frames]]
}

/// `round(x)` of Python: half goes to the even one.
pub(crate) fn round(x: f64) -> i64 {
    x.round_ties_even() as i64
}
