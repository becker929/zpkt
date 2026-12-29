//! Why something was not done, in words for the person.

use std::fmt;

#[derive(Clone, Debug, PartialEq)]
pub enum No {
    /// The sentence leaves something open. Says what, so that the next try can say it.
    Unclear(String),
    /// The sentence is clear, and zpkt daw has no edit for it.
    CannotYet(String),
    /// The project has no such thing, or the model gives no answer.
    Project(String),
    /// What was handed in has not the form that it should have.
    Form(String),
}

pub fn unclear<T>(why: impl Into<String>) -> Result<T, No> {
    Err(No::Unclear(why.into()))
}

pub fn cannot_yet<T>(why: impl Into<String>) -> Result<T, No> {
    Err(No::CannotYet(why.into()))
}

pub fn project<T>(why: impl Into<String>) -> Result<T, No> {
    Err(No::Project(why.into()))
}

impl No {
    /// Is it an answer to the sentence, and no trouble with the model or the project?
    pub fn is_an_answer(&self) -> bool {
        matches!(self, No::Unclear(_) | No::CannotYet(_))
    }
}

impl fmt::Display for No {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let (No::Unclear(why) | No::CannotYet(why) | No::Project(why) | No::Form(why)) = self;
        f.write_str(why)
    }
}

impl std::error::Error for No {}

impl From<std::io::Error> for No {
    fn from(why: std::io::Error) -> No {
        No::Project(why.to_string())
    }
}

impl From<zpkt_base::Error> for No {
    fn from(why: zpkt_base::Error) -> No {
        No::Project(why.0)
    }
}
