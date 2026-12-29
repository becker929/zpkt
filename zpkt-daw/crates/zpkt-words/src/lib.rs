//! What `zpkt daw` does with a person's words.
//!
//! - [`words`] reads off a sentence what it says for certain: its tracks, its numbers and its bars.
//! - [`say`], [`say_daw`] and [`say_several`] ask the small edit model what is meant, and hold its answer against the
//!   words. [`adapters`] puts right what the model gets wrong again and again.
//! - [`orders`] takes a whole message apart into edits. [`by_agent`] has the edits that only an agent can make.
//!
//! Each does what the Python module of the same name in `zpkt.daw` does, with the same words to the person: that is
//! tested on every sentence of the repo (`tests/daw/test_words_in_rust.py`). The edit model itself stays behind
//! `llama-server`.

pub mod adapters;
pub mod by_agent;
pub mod message;
pub mod no;
pub mod orders;
pub mod project;
pub mod py;
pub mod rig;
pub mod rx;
pub mod say;
pub mod say_daw;
pub mod say_several;
pub mod words;

pub use no::No;
pub use project::Project;
pub use py::Row;
