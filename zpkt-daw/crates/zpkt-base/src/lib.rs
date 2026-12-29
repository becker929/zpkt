//! What the other crates share.
//!
//! A project, a track, a device and a job are plain JSON values here, as they are plain dicts in Python: a key that
//! one crate does not know stays where it is, and a fingerprint is the one that Python makes (`json`).

pub mod audio;
#[cfg(test)]
pub(crate) mod fuzz;
pub mod json;
mod packed;
pub mod plan;
pub mod project;
pub mod rig;
pub mod scale;
pub mod shown;

pub use json::{Value, fingerprint, sha};
pub use project::Project;

/// Something that a person can put right. Its text is shown as it is.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Error(pub String);

pub type Result<T> = std::result::Result<T, Error>;

impl std::fmt::Display for Error {
    fn fmt(&self, to: &mut std::fmt::Formatter) -> std::fmt::Result {
        to.write_str(&self.0)
    }
}

impl std::error::Error for Error {}

impl From<std::io::Error> for Error {
    fn from(why: std::io::Error) -> Self {
        Error(why.to_string())
    }
}

impl From<serde_json::Error> for Error {
    fn from(why: serde_json::Error) -> Self {
        Error(why.to_string())
    }
}

impl From<String> for Error {
    fn from(why: String) -> Self {
        Error(why)
    }
}

impl From<&str> for Error {
    fn from(why: &str) -> Self {
        Error(why.to_owned())
    }
}
