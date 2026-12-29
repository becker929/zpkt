//! Kinds of edits that `zpkt daw chat` knows beside levels, pans, mutes and the like (`crate::words` has those).
//!
//! **A kind is one module with one object** that is a [`Kind`]. Its place is in [`every`], and nothing else is changed. A kind
//! turns what the model writes into lines of `zpkt daw set`. From these lines come undo, versions, before and after, and the
//! sound, as for any other edit.
//!
//! **The model hears of a kind only when a message needs it** (`Kind::wanted`, by words alone). What it is told then stands
//! behind the message. The rules and the song before it stay the same to the letter.
//!
//! **What a kind newly tells the model needs a word of the person.** `daw_chat_tells` in `rig.toml` names the kinds whose facts
//! may leave this machine. A kind that has something to tell (`Kind::leaves`) and isn't named there is not told, and the chat
//! says what it would have needed.

use zpkt_words::orders::Edit;
use zpkt_words::{Project, Row, py};

use crate::Wrong;
use crate::openrouter::{CAREFUL, Mind, QUICK};

const MORE: &str = "For this message there are more edits than those above. The same rules hold for them.";

/// What the song itself says to a question. `again`: the model reads it and answers once more. Else the person does.
pub struct Look {
    pub text: String,
    pub again: bool,
}

/// One kind of edit.
pub trait Kind: Sync {
    /// One word, for `daw_chat_tells` too.
    fn name(&self) -> &'static str;
    /// The "do" words of its edits. No other kind has them.
    fn does(&self) -> &'static [&'static str];
    /// What newly leaves this machine, for the person. "": nothing does, so it needs no switch.
    fn leaves(&self) -> &'static str {
        ""
    }
    /// "do" words that only ask something of the song.
    fn looks(&self) -> &'static [&'static str] {
        &[]
    }
    /// Is the stronger model asked first?
    fn careful(&self) -> bool {
        false
    }
    /// Does this message need it? By words alone, and rather no. `song`: `words::state`. `before`: earlier turns.
    fn wanted(&self, message: &str, song: &Row, before: &[Row]) -> bool;
    /// How the model writes these edits, and what it has to know for that. Only this and a `Look` leave the machine.
    fn forms(&self, message: &str, project: &Project, song: &Row) -> String;
    /// What the model wrote as edits that are whole.
    fn edits(&self, raw: &Edit, project: &Project, song: &Row) -> Result<Vec<Edit>, Wrong>;
    /// The lines of `zpkt daw set`, always the same ones for the same edit. No `;` is in them.
    fn lines(&self, edit: &Edit, project: &Project) -> Result<Vec<String>, Wrong>;
    /// The edit as a person would say it.
    fn plain(&self, edit: &Edit) -> String;
    /// Why the message doesn't say so, or "". Place, bars and names of tracks are held against it already.
    fn doubt(&self, _message: &str, _raw: &Edit, _edit: &Edit, _project: &Project) -> String {
        String::new()
    }
    /// The edit as it stands in the conversation, for the messages after it. Short.
    fn told(&self, edit: &Edit) -> Edit {
        edit.clone()
    }
    /// How several versions should differ: the model is asked once for each. None: as `checks` says.
    fn ways(&self, _message: &str, _song: &Row) -> Vec<String> {
        vec![]
    }
    /// Several edits that this one can become, the best first, as when a search finds three. The person hears them.
    fn choices(&self, edit: &Edit, _project: &Project, _message: &str) -> Vec<Edit> {
        vec![edit.clone()]
    }
    /// The answer to one of `looks`. `sound` gives the file of the whole song as it is now, "" when there is none.
    fn look(&self, _raw: &Edit, _project: &Project, _sound: &dyn Fn() -> String) -> Result<Look, Wrong> {
        Ok(Look { text: String::new(), again: false })
    }
}

/// All kinds there are.
pub fn every() -> &'static [&'static dyn Kind] {
    &[]
}

/// The kind that an edit is of, None for the plain ones.
pub fn of(edit: &Edit) -> Option<&'static dyn Kind> {
    let does = edit.get("do")?.as_str()?;
    every().iter().copied().find(|kind| kind.does().contains(&does))
}

/// The kinds that a message needs. `shut`: those whose facts may not leave this machine.
#[derive(Default)]
pub struct Needed {
    pub told: Vec<&'static dyn Kind>,
    pub shut: Vec<&'static dyn Kind>,
}

impl Needed {
    pub fn by(message: &str, song: &Row, before: &[Row], tells: &[String]) -> Needed {
        let some = every().iter().copied().filter(|kind| kind.wanted(message, song, before));
        let may = |kind: &&dyn Kind| kind.leaves().is_empty() || tells.iter().any(|own| own == kind.name());
        let (told, shut) = some.partition(may);
        Needed { told, shut }
    }

    /// What stands behind the message, "" for a plain one.
    pub fn forms(&self, message: &str, project: &Project, song: &Row) -> String {
        if self.told.is_empty() {
            return String::new();
        }
        let each: String = self.told.iter().map(|kind| format!("\n{}", kind.forms(message, project, song))).collect();
        format!("\n\n{MORE}{each}")
    }

    pub fn ways(&self, message: &str, song: &Row) -> Vec<String> {
        self.told.iter().map(|kind| kind.ways(message, song)).find(|ways| !ways.is_empty()).unwrap_or_default()
    }

    /// Who is asked, the first one first. Some kinds are the stronger model's.
    pub fn minds(&self, minds: Vec<&'static Mind>) -> Vec<&'static Mind> {
        let turn = self.told.iter().any(|kind| kind.careful()) && minds[0].name == QUICK.name;
        if turn { vec![&CAREFUL, &QUICK] } else { minds }
    }

    pub fn takes(&self, raw: &Edit) -> Option<&'static dyn Kind> {
        let does = raw.get("do")?.as_str()?;
        self.told.iter().copied().find(|kind| kind.does().contains(&does) || kind.looks().contains(&does))
    }

    /// What the person hears of a kind that is shut.
    pub fn notice(&self) -> String {
        let one = |kind: &&dyn Kind| {
            format!(
                "zpkt can do more here once \"{}\" stands in daw_chat_tells in rig.toml. Then this goes to the model too: {}.",
                kind.name(),
                kind.leaves()
            )
        };
        self.shut.iter().map(one).collect::<Vec<_>>().join(" ")
    }
}

/// The lines of an edit of these kinds, None for a plain one.
pub fn lines(project: &Project, edit: &Edit) -> Result<Option<Vec<String>>, Wrong> {
    let Some(kind) = of(edit) else { return Ok(None) };
    let made = kind.lines(edit, project)?;
    match made.iter().find(|line| line.contains(';')) {
        Some(wrong) => {
            Err(Wrong::new(format!("an edit line can't have a ';' in it: {}", py::repr(py::first(wrong, 80)))))
        }
        None => Ok(Some(made)),
    }
}

pub fn plain(edit: &Edit) -> Option<String> {
    of(edit).map(|kind| kind.plain(edit))
}

pub fn told(edit: &Edit) -> Edit {
    of(edit).map_or_else(|| edit.clone(), |kind| kind.told(edit))
}
