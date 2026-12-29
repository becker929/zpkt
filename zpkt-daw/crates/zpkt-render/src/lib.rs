//! A song made from its project (`zpkt.daw.render` and what is around it).

pub mod audiolog;
pub mod clips;
pub mod lacks;
pub mod place;
pub mod places;
pub use zpkt_base::plan;
pub mod rack;
pub mod render;
pub mod returns;
pub mod store;
pub mod wav;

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
