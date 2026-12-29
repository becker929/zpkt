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
pub mod asked;
pub mod audible;
pub mod by_agent;
pub mod clock;
pub mod commands;
pub mod examples;
pub mod files;
pub mod flac;
pub mod hear;
pub mod locked;
pub mod message;
pub mod model;
pub mod net;
pub mod no;
pub mod orders;
pub mod pages;
pub mod parts;
pub mod planlog;
pub mod plans;
pub mod project;
pub mod py;
pub mod rounds;
pub mod rx;
pub mod say;
pub mod say_daw;
pub mod say_several;
pub mod shadow;
pub mod sheet;
pub mod web;
pub mod words;

pub use no::No;
pub use py::Row;
pub use zpkt_base::Project;

/// The folder of zpkt daw's own files (`runs.home()`).
pub fn home() -> Result<std::path::PathBuf, No> {
    Ok(zpkt_base::rig::Rig::now()?.home())
}
