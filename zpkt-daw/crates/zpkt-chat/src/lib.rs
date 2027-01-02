//! `zpkt daw chat`: a message in plain words becomes edits of a song, and the changed bars play.
//!
//! [`chat`] is the conversation, [`page`] its page and [`cli`] its command. [`words`] is what the model reads and writes,
//! [`checks`] holds its edits against the message, [`ears`] knows what is heard where, and [`kinds`] is where a new kind of
//! edit joins: [`arrange`], [`punch`], [`knobs`] and [`tracks`] are four. [`hears`] answers questions about the sound. Some messages need no model at
//! all: [`play`], [`solo`] and [`heard`] say which. [`order`] knows who "the third" is. [`openrouter`] is the only way out of this
//! machine beside [`claude`], which asks Claude Code. [`offline`] what is done without it. [`timeline`] is the song as the page draws it. [`home`] has the homepage, and
//! starts zpkt's app when one of its pages is opened.
//!
//! Each does what the Python module of its name does (`zpkt.daw.chat`, `chat_words`, `chat_checks` and so on).

pub mod arrange;
pub mod beats;
pub mod build_queue;
pub mod called;
pub mod chat;
pub mod checks;
pub mod claude;
pub mod cli;
pub mod ears;
pub mod heard;
pub mod hears;
pub mod home;
pub mod kinds;
pub mod knobs;
pub mod offline;
pub mod ontology;
pub mod openrouter;
pub mod order;
pub mod page;
pub mod play;
pub mod punch;
pub mod reference;
pub mod solo;
pub mod sound;
pub mod standing;
pub mod time;
pub mod timeline;
pub mod tracks;
pub mod words;

use zpkt_words::No;

/// Why an answer didn't come that the person stopped.
pub const STOPPED: &str = "you stopped it";

/// Why something can't be done, in words for the person. `never`: this song or zpkt daw doesn't have it, so asking another
/// model is no use.
#[derive(Clone, Debug, PartialEq)]
pub struct Wrong {
    pub why: String,
    pub never: bool,
}

impl Wrong {
    pub fn new(why: impl Into<String>) -> Wrong {
        Wrong { why: why.into(), never: false }
    }

    pub fn never(why: impl Into<String>) -> Wrong {
        Wrong { why: why.into(), never: true }
    }
}

impl From<No> for Wrong {
    fn from(no: No) -> Wrong {
        Wrong::new(no.to_string())
    }
}

impl From<zpkt_base::Error> for Wrong {
    fn from(why: zpkt_base::Error) -> Wrong {
        Wrong::new(why.0)
    }
}

impl From<std::io::Error> for Wrong {
    fn from(why: std::io::Error) -> Wrong {
        Wrong::new(why.to_string())
    }
}
