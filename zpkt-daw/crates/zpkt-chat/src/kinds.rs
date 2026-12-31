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

use crate::openrouter::{CAREFUL, Mind, QUICK};
use crate::sound::Sound;
use crate::words::{self, Meaning};
use crate::{Wrong, arrange, beats, knobs, punch, time, tracks};

const MORE: &str = "For this message there are more edits than those above. The same rules hold for them.";

/// What the song itself says to a question. `again`: the model reads it and answers once more. Else the person does.
pub struct Look {
    pub text: String,
    pub again: bool,
}

/// Gives a track by itself, before its fader and with the edits before this one. None: it can't be played.
pub type Hear<'a> = &'a mut dyn FnMut(&str) -> Option<Sound>;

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
    /// Does the model need to know where the clips begin and end?
    fn clips(&self) -> bool {
        false
    }
    /// Does this message need it? By words alone, and rather no. `song`: `words::state`. `before`: earlier turns.
    fn wanted(&self, message: &str, song: &Row, before: &[Row]) -> bool;
    /// How the model writes these edits, and what it has to know for that. Only this and a `Look` leave the machine.
    /// `before`: earlier turns, for who "a bit more" is about.
    fn forms(&self, message: &str, project: &Project, song: &Row, before: &[Row]) -> String;
    /// What the model wrote as edits that are whole.
    fn edits(&self, raw: &Edit, project: &Project, song: &Row) -> Result<Vec<Edit>, Wrong>;
    /// The lines of `zpkt daw set`, always the same ones for the same edit. No `;` is in them.
    fn lines(&self, edit: &Edit, project: &Project) -> Result<Vec<String>, Wrong>;
    /// The edit as a person would say it.
    fn plain(&self, edit: &Edit) -> String;
    /// The edit with what only the sound can say. What comes of it stays here: `told` leaves it out.
    fn fits(&self, edit: Edit, _hear: Hear) -> Edit {
        edit
    }
    /// Why the message doesn't say so, or "". Place, bars and names of tracks are held against it already.
    fn doubt(&self, _message: &str, _raw: &Edit, _edit: &Edit, _project: &Project) -> String {
        String::new()
    }
    /// The edit as `crate::checks` holds it against the message. "placed": the kind looks at the place itself.
    fn checked(&self, _raw: &Edit, edit: &Edit) -> Edit {
        let mut edit = edit.clone();
        edit.shift_remove("goal"); // nobody has to say where it begins to sound
        edit
    }
    /// The meanings of a message (`words::readings`), for a kind that knows better which ones there are.
    fn readings(&self, _message: &str, meant: Vec<Meaning>, _project: &Project, _song: &Row) -> Vec<Meaning> {
        meant
    }
    /// What the person has to say yes to before it is made, or "". For what they would miss.
    fn asks(&self, _edit: &Edit, _project: &Project) -> String {
        String::new()
    }
    /// What the person has to know after it was made, or "".
    fn tells(&self, _edit: &Edit, _before: &Project, _after: &Project, _message: &str) -> String {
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

/// Validates that none of the generated `zpkt daw set` lines contain a semicolon separator.
fn validate_edit_lines(made: Vec<String>) -> Result<Vec<String>, Wrong> {
    match made.iter().find(|line| line.contains(';')) {
        Some(wrong) => {
            Err(Wrong::new(format!("an edit line can't have a ';' in it: {}", py::repr(py::first(wrong, 80)))))
        }
        None => Ok(made),
    }
}

/// Formats the user-facing notice for a shut kind that requires opt-in in `daw_chat_tells`.
fn format_shut_notice(name: &str, leaves: &str) -> String {
    format!(
        "zpkt can do more here once \"{name}\" stands in daw_chat_tells in rig.toml. Then this goes to the model too: {leaves}."
    )
}

/// Redacts a shut kind's edit down to only its `"do"` and `"track"` fields.
fn redact_edit(edit: &Edit) -> Edit {
    ["do", "track"].iter().filter_map(|name| Some(((*name).to_owned(), edit.get(*name)?.clone()))).collect()
}

/// All kinds there are.
pub fn every() -> &'static [&'static dyn Kind] {
    &[&arrange::Arrange, &punch::Punch, &knobs::Knobs, &tracks::Tracks, &beats::Beats, &time::Times]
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
        let (told, shut) = some.partition(|kind| may_leave(*kind, tells));
        Needed { told, shut }
    }

    /// What stands behind the message, "" for a plain one.
    pub fn forms(&self, message: &str, project: &Project, song: &Row, before: &[Row]) -> String {
        if self.told.is_empty() {
            return String::new();
        }
        let own = |kind: &&dyn Kind| format!("\n{}", kind.forms(message, project, song, before));
        let each: String = self.told.iter().map(own).collect();
        let clips = self.told.iter().any(|kind| kind.clips()).then(|| words::clips_of(message, project, song));
        let clips = clips.filter(|clips| !clips.is_empty()).map_or_else(String::new, |clips| format!("\n{clips}"));
        format!("\n\n{MORE}{each}{clips}")
    }

    pub fn readings(&self, message: &str, meant: Vec<Meaning>, project: &Project, song: &Row) -> Vec<Meaning> {
        self.told.iter().fold(meant, |meant, kind| kind.readings(message, meant, project, song))
    }

    pub fn ways(&self, message: &str, song: &Row) -> Vec<String> {
        self.told.iter().map(|kind| kind.ways(message, song)).find(|ways| !ways.is_empty()).unwrap_or_default()
    }

    /// Who is asked, the first one first. Some kinds are the stronger model's.
    pub fn minds(&self, minds: Vec<&'static Mind>) -> Vec<&'static Mind> {
        let turn =
            self.told.iter().any(|kind| kind.careful()) && minds.first().is_some_and(|mind| mind.name == QUICK.name);
        if turn { vec![&CAREFUL, &QUICK] } else { minds }
    }

    pub fn takes(&self, raw: &Edit) -> Option<&'static dyn Kind> {
        let does = raw.get("do")?.as_str()?;
        self.told.iter().copied().find(|kind| kind.does().contains(&does) || kind.looks().contains(&does))
    }

    /// What the person hears of a kind that is shut.
    pub fn notice(&self) -> String {
        self.shut.iter().map(|kind| format_shut_notice(kind.name(), kind.leaves())).collect::<Vec<_>>().join(" ")
    }
}

/// The lines of an edit of these kinds, None for a plain one.
pub fn lines(project: &Project, edit: &Edit) -> Result<Option<Vec<String>>, Wrong> {
    let Some(kind) = of(edit) else { return Ok(None) };
    validate_edit_lines(kind.lines(edit, project)?).map(Some)
}

/// What the person has to say yes to before these edits are made, or "".
pub fn asks(project: &Project, edits: &[Edit]) -> String {
    let whys = edits.iter().filter_map(|edit| Some(of(edit)?.asks(edit, project)));
    whys.filter(|why| !why.is_empty()).collect::<Vec<_>>().join(" ")
}

/// What the person has to know after these edits were made, or "".
pub fn tells(edits: &[Edit], before: &Project, after: &Project, message: &str) -> String {
    let lines = edits.iter().filter_map(|edit| Some(of(edit)?.tells(edit, before, after, message)));
    lines.filter(|line| !line.is_empty()).collect::<Vec<_>>().join(" ")
}

pub fn plain(edit: &Edit) -> Option<String> {
    of(edit).map(|kind| kind.plain(edit))
}

fn may_leave(kind: &dyn Kind, tells: &[String]) -> bool {
    kind.leaves().is_empty() || tells.iter().any(|own| own == kind.name())
}

/// The edit as it stands in the conversation. Of a kind that isn't to be told any more, only that there was one. `tells`:
/// `daw_chat_tells`.
pub fn told(edit: &Edit, tells: &[String]) -> Edit {
    match of(edit) {
        None => edit.clone(),
        Some(kind) if may_leave(kind, tells) => kind.told(edit),
        Some(_) => redact_edit(edit),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn pure_helpers_and_empty_minds_safety() {
        assert!(validate_edit_lines(vec!["track Bass gain -2".into()]).is_ok());
        assert!(validate_edit_lines(vec!["a; b".into()]).is_err());

        let notice = format_shut_notice("knobs", "plug-in parameter names");
        assert!(notice.contains("\"knobs\""));
        assert!(notice.contains("plug-in parameter names"));

        let edit = Edit::from_iter([
            ("do".to_owned(), json!("knob")),
            ("track".to_owned(), json!("Bass")),
            ("secret".to_owned(), json!(42)),
        ]);
        let redacted = redact_edit(&edit);
        assert_eq!(redacted.len(), 2);
        assert!(redacted.get("secret").is_none());

        let needed = Needed { told: every().to_vec(), shut: vec![] };
        assert!(needed.minds(vec![]).is_empty());
    }

    struct Rng(u64);
    impl Rng {
        fn next_u64(&mut self) -> u64 {
            let mut x = self.0;
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            self.0 = x;
            x
        }
        fn range(&mut self, max: usize) -> usize {
            if max == 0 { 0 } else { (self.next_u64() as usize) % max }
        }
        fn text(&mut self, max_len: usize) -> String {
            const ALPHABET: &[u8] = b"abcde01234 ;_-";
            let len = self.range(max_len + 1);
            (0..len).map(|_| ALPHABET[self.range(ALPHABET.len())] as char).collect()
        }
    }

    #[test]
    fn fuzz_kinds_pure_core() {
        let mut rng = Rng(0x6b69_6e64_7366_757a);
        for _ in 0..1000 {
            let line = rng.text(40);
            let has_semi = line.contains(';');
            assert_eq!(validate_edit_lines(vec![line]).is_err(), has_semi);

            let name = rng.text(12);
            let leaves = rng.text(20);
            let _ = format_shut_notice(&name, &leaves);

            let edit = Edit::from_iter([
                ("do".to_owned(), json!(rng.text(10))),
                ("track".to_owned(), json!(rng.text(10))),
                ("extra".to_owned(), json!(rng.next_u64())),
            ]);
            let redacted = redact_edit(&edit);
            assert!(redacted.len() <= 2);
            let _ = of(&edit);
            let _ = told(&edit, &[name]);
        }
    }
}
