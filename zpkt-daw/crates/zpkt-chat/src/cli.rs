//! `zpkt daw chat` on the command line: one message, or a conversation ([`crate::chat`] does the work).

use std::cell::{Cell, RefCell};
use std::io::{BufRead, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Arc;

use serde_json::Value;
use zpkt_base::rig::Rig;
use zpkt_project::args::Args;
use zpkt_project::{commands, versions};
use zpkt_words::{Row, py, rx};

use crate::Wrong;
use crate::chat::{Chat, How, OLD, Turn, named};
use crate::words::rows;

const HELP: &str = "  say what to change, as in: hats down 2 dB in bars 17 to 32
  a, b      hear the same bars before the last edit (a), and with it (b)
  undo      keep the song as it was before it
  now, a, b, c    after a vague message: the song as it is, and each version of it
  keep c    make that version. keep before, keep after, keep now: another one after all
  versions: ...   offers several versions of any message
  careful: ...   a slower and stronger model reads this message
  show ...  what this message would send away. Nothing is sent
  save, save as ...   keep the song as it is now, under a name if you like
  saved     what you saved. open 3 puts number 3 into the song
  new       forget the messages so far
  ctrl-D    the end";

/// Plays one file at a time, with the Mac's own player: the next one ends it.
struct Player {
    with: Option<PathBuf>,
    now: RefCell<Option<Child>>,
}

impl Player {
    fn new(on: bool) -> Player {
        let paths = std::env::var_os("PATH").unwrap_or_default();
        let found = || std::env::split_paths(&paths).map(|folder| folder.join("afplay")).find(|file| file.is_file());
        Player { with: on.then(found).flatten(), now: RefCell::default() }
    }

    fn there(&self) -> bool {
        self.with.is_some()
    }

    fn play(&self, file: &str) -> bool {
        self.stop();
        let Some(with) = self.with.as_ref().filter(|_| !file.is_empty()) else { return false };
        let made = Command::new(with).arg(file).stdout(Stdio::null()).stderr(Stdio::null()).spawn();
        *self.now.borrow_mut() = made.ok();
        true
    }

    fn stop(&self) {
        if let Some(mut plays) = self.now.borrow_mut().take() {
            let _ = plays.kill(); // it may have ended by itself
            let _ = plays.wait();
        }
    }
}

fn say(line: &str) {
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "{line}").and_then(|()| out.flush()); // who read it may have gone
}

/// The message, and how many versions it asks for.
fn wanted(message: &str) -> (&str, Option<usize>) {
    match rx!(r"(?i)\A\s*versions?\s*:\s*").find(message) {
        Some(forced) => (&message[forced.end()..], Some(3)),
        None => (message, None),
    }
}

fn joined(of: &[String], by: &str) -> String {
    of.join(by)
}

fn or<'a>(text: &'a str, other: &'a str) -> &'a str {
    if text.is_empty() { other } else { text }
}

/// The one line for a field that is long, or all of it.
fn in_short(turn: &Turn, name: &str, whole: &str) -> String {
    or(&py::said(&turn.short, name), whole).to_owned()
}

/// Tells what comes of a message while it happens.
struct Talk {
    chat: Arc<Chat>,
    player: Player,
    last: RefCell<Option<Turn>>,
}

impl Talk {
    fn tell(&self, what: &str, turn: &Turn) {
        match what {
            "edits" => {
                say(&in_short(turn, "changed", &joined(&turn.changed, "\n")));
                for doubt in &turn.doubts {
                    let (edit, why) = (py::said(doubt, "edit"), py::said(doubt, "why"));
                    say(&format!("LOOK AT THIS: {edit}\n  {why}. Undo takes it back"));
                }
            }
            "starting" => say("no internet. The small model on this Mac starts"),
            "version" => self.version(turn),
            "whole" if !turn.solos.is_empty() => {
                say(&turn.changed[0]);
                for one in &turn.solos {
                    say(&format!("  {}: {}", py::said(one, "name"), py::said(one, "file")));
                }
            }
            "playing" => {
                if !turn.silent.is_empty() {
                    say(&format!("NOT HEARD: {}", in_short(turn, "silent", &turn.silent)));
                }
                if !turn.missing.is_empty() {
                    say(&in_short(turn, "missing", &joined(&turn.missing, "; ")));
                }
                let bars = named(turn.bars);
                if self.player.play(&turn.after) {
                    let none = if turn.before.is_empty() { ". There is no sound of the song before" } else { "" };
                    say(&format!("  {bars} play{none}"));
                    return;
                }
                say(&format!("  {bars}, new: {}", turn.after));
                say(&format!("  {bars}, old: {}", or(&turn.before, "there is none")));
            }
            _ => {}
        }
    }

    /// The newest of the versions that can be heard. The first one plays.
    fn version(&self, turn: &Turn) {
        let made = |version: &&Row| py::yes(version, "after") || py::yes(version, "no_sound");
        let done: Vec<&Row> = turn.versions.iter().filter(made).collect();
        let Some(one) = done.last() else { return };
        if done.len() == 1 {
            let count = match turn.versions.len() {
                1 => "1 version, and it is not".to_owned(),
                n => format!("{n} versions, none of them"),
            };
            say(&format!("{count} made yet. {} of each.", py::capitalized(&named(turn.bars))));
            if !self.player.there() {
                say(&format!("  now: {}", or(&turn.before, "there is no sound of the song as it is")));
            }
        }
        let changed: Vec<String> = one["changed"].as_array().into_iter().flatten().map(py::text_of).collect();
        let says = Some(py::said(one, "says")).filter(|says| !says.is_empty());
        let says = says.map_or_else(String::new, |says| format!("{says}. "));
        say(&format!("{}: {says}{}", py::said(one, "name"), joined(&changed, "; ")));
        for doubt in rows(one, "doubts") {
            say(&format!("  look at this: {}, {}", py::said(&doubt, "edit"), py::said(&doubt, "why")));
        }
        let after = py::said(one, "after");
        if py::yes(one, "no_sound") {
            say(&format!("  there is no sound of it: {}", py::said(one, "no_sound")));
        } else if !(done.len() == 1 && self.player.play(&after)) && !self.player.there() {
            say(&format!("  {after}"));
        }
    }

    fn say(&self, message: &str) -> Result<Turn, Wrong> {
        self.player.stop();
        let (words, versions) = wanted(message);
        let how = How { versions, ..How::default() };
        let turn = self.chat.say(words, &|what, turn| self.tell(what, turn), &how)?;
        self.told(&turn);
        Ok(turn)
    }

    fn keep(&self, name: &str) -> Result<Turn, Wrong> {
        self.player.stop();
        let history = self.chat.history();
        let offered = history.iter().rfind(|turn| py::yes(turn, "versions") || py::yes(turn, "lines"));
        let id = offered.and_then(|turn| turn["id"].as_i64());
        let id = id.ok_or_else(|| Wrong::new("there is nothing to choose from in this conversation"))?;
        let made = Cell::new(false);
        let tell = |what: &str, turn: &Turn| {
            made.set(made.get() || what == "edits");
            self.tell(what, turn);
        };
        let turn = self.chat.keep(id, name, &tell)?;
        if made.get() {
            self.told(&turn);
            return Ok(turn);
        }
        // it was made before, or it is the old song
        let old = OLD.contains(&turn.kept.as_str());
        say(&if old { "the song is as it was before that message".to_owned() } else { joined(&turn.changed, "\n") });
        if self.player.play(if old { &turn.before } else { &turn.after }) {
            say(&format!("  {} play", named(turn.bars)));
        }
        *self.last.borrow_mut() = Some(turn.clone());
        Ok(turn)
    }

    fn told(&self, turn: &Turn) {
        if !turn.edits.is_empty() || !turn.versions.is_empty() {
            *self.last.borrow_mut() = Some(turn.clone());
        }
        for row in &turn.left_out {
            say(&format!("NOT done: {}, {}", py::said(row, "edit"), py::said(row, "why")));
        }
        if !turn.said.is_empty() {
            say(&turn.said);
        }
        if !turn.plays.is_empty() && !self.player.play(&turn.before) {
            say(&format!("  {}: {}", named(turn.bars), turn.before));
        }
        if !turn.failed.is_empty() {
            say(&turn.failed);
        }
        if !turn.no_sound.is_empty() {
            say(&format!("the edit is made, but there is no sound of it: {}", turn.no_sound));
        }
        if !turn.model.is_empty() {
            let each = [("edits", "made in"), ("playing", "heard after"), ("whole", "the whole song after")];
            let took = each
                .iter()
                .filter_map(|(key, what)| Some(format!("{what} {:.2} s", turn.seconds.get(*key)?.as_f64()?)));
            let took = took.collect::<Vec<_>>().join(", ");
            let took = if took.is_empty() { took } else { took + ". " };
            let host = if turn.host.is_empty() { String::new() } else { format!(" at {}", turn.host) };
            say(&format!("  {took}{}{host}, ${:.4}", turn.model, turn.dollars));
        }
        for row in &turn.asked_before {
            let of = |name: &str| py::text_of(&row[name]);
            say(&format!("  asked before: {} at {}, {}", of("model"), of("host"), of("why")));
        }
        for line in turn.options.lines() {
            say(&format!("  {line}"));
        }
    }

    fn undo(&self) -> Result<(), Wrong> {
        let turn = self.chat.undo()?;
        self.player.play(&turn.after);
        say(&format!("as before: {} is taken back", joined(&turn.changed, "; ")));
        *self.last.borrow_mut() = None;
        Ok(())
    }

    fn save(&self, name: &str) -> Result<(), Wrong> {
        let row = self.chat.save(name)?;
        let how = if row["new"] == true { "saved as" } else { "it is saved already, as" };
        say(&format!("{how} {}", versions::label(&row)));
        Ok(())
    }

    fn saved(&self) -> Result<(), Wrong> {
        let one = |row: &Value| {
            let now = if row["now"] == true { ", the song now" } else { "" };
            format!("  {}{now}", versions::label(row))
        };
        let all: Vec<String> = self.chat.saved()?.iter().map(one).collect();
        say(or(&joined(&all, "\n"), "nothing is saved yet"));
        Ok(())
    }

    fn open(&self, key: &str) -> Result<(), Wrong> {
        self.player.stop();
        let done = self.chat.open(key)?;
        *self.last.borrow_mut() = None;
        say(&format!("the song is {} now", versions::label(&done["opened"])));
        if zpkt_base::project::truthy(&done["saved"]) {
            say(&format!("  what was there is {}", versions::label(&done["saved"])));
        }
        for note in done["notes"].as_array().into_iter().flatten() {
            say(&format!("  {}", py::text_of(note)));
        }
        Ok(())
    }

    /// Plays the last edit's bars, old (a) or new (b). Or the song and the versions that were offered.
    fn ab(&self, which: &str) {
        let last = self.last.borrow();
        let Some(last) = last.as_ref() else { return say("there is no edit to compare yet") };
        let mut files = vec![("a".to_owned(), last.before.clone()), ("b".to_owned(), last.after.clone())];
        if !last.versions.is_empty() {
            files = vec![("now".to_owned(), last.before.clone())];
            let each = last.versions.iter();
            files.extend(each.map(|version| (py::said(version, "name").to_lowercase(), py::said(version, "after"))));
        }
        match files.iter().find(|(name, _)| name == which) {
            None => say(&format!("there is no {which} here")),
            Some((_, file)) if file.is_empty() => say(&format!("there is no sound of {which}")),
            Some((_, file)) if self.player.play(file) => {}
            Some((_, file)) => say(&format!("{which}: {file}")),
        }
    }
}

/// What would leave, as a person can read it.
fn show(chat: &Arc<Chat>, message: &str) -> Result<(), Wrong> {
    let (words, versions) = wanted(message);
    let bodies = chat.shown(words, versions, false)?;
    let runs = py::text_of(&bodies[0]["model"]);
    say(&format!("This would go to OpenRouter, and from there to who runs {runs}. Nothing was sent."));
    for (n, body) in bodies.iter().enumerate() {
        let mut head = body.as_object().cloned().unwrap_or_default();
        let messages = head.shift_remove("messages").unwrap_or_default();
        let messages = messages.as_array().map(Vec::as_slice).unwrap_or_default();
        say(&format!("\n---- question {} of {}: {}", n + 1, bodies.len(), py::dumps(&Value::Object(head))));
        for said in if n == 0 { messages } else { &messages[messages.len().saturating_sub(1)..] } {
            let text = match &said["content"] {
                Value::Array(parts) => {
                    parts.iter().map(|part| py::text_of(&part["text"])).collect::<Vec<_>>().join("\n\n")
                }
                text => py::text_of(text),
            };
            say(&format!("[{}]\n{text}", py::text_of(&said["role"])));
        }
    }
    Ok(())
}

/// `zpkt daw chat`. Answers the code to end with.
pub fn run(rig: &Rig, args: &Args) -> i32 {
    let code = ran(rig, args).unwrap_or_else(|why| {
        eprintln!("{}", why.why);
        1
    });
    crate::offline::end_all();
    code
}

fn ran(rig: &Rig, args: &Args) -> Result<i32, Wrong> {
    let key = args.text("project").unwrap_or_default().to_owned();
    let (own, name) = (rig.clone(), key.clone());
    let load = move || commands::current(&own, &name).map_err(|why| Wrong::new(why.0));
    let chat = Chat::new(rig.clone(), Box::new(load))?;
    let words = args.texts("words").join(" ");
    let player = Player::new(!args.yes("quiet") && !args.yes("as_json"));
    let talk = Talk { chat: chat.clone(), player, last: RefCell::default() };
    let code = |turn: &Turn| i32::from(!turn.ok());
    if args.yes("show") {
        show(&chat, or(&words, "hats down 2 dB"))?;
        return Ok(0);
    }
    if args.yes("undo") {
        talk.undo()?;
        return Ok(0);
    }
    if let Some(name) = args.text("keep").filter(|name| !name.is_empty()) {
        return Ok(code(&talk.keep(name)?));
    }
    if args.yes("new") {
        chat.begin_anew()?;
        if words.is_empty() {
            say("the next message begins a new conversation");
            return Ok(0);
        }
    }
    if args.yes("as_json") {
        let (words, versions) = wanted(&words);
        let turn = chat.say(words, &|_, _| {}, &How { versions, ..How::default() })?;
        say(&serde_json::to_string_pretty(&turn.row()).unwrap_or_default());
        return Ok(code(&turn));
    }
    if words.is_empty() {
        return converse(&chat, &talk);
    }
    let turn = talk.say(&words)?;
    if !turn.edits.is_empty() {
        if talk.player.there() {
            say(&format!("  before: {}\n  after:  {}", or(&turn.before, "no sound"), or(&turn.after, "no sound")));
        }
        say(&format!("  to keep the old one: zpkt daw chat {key} --undo"));
    } else if !turn.versions.is_empty() {
        say(&format!("  to make one of them: zpkt daw chat {key} --keep A"));
    }
    Ok(code(&turn))
}

fn converse(chat: &Arc<Chat>, talk: &Talk) -> Result<i32, Wrong> {
    chat.begin_anew()?; // words of yesterday are not meant any more. `undo` still goes back further
    chat.get_ready()?;
    let name = chat.book.id.rsplit_once('-').map_or("", |(name, _)| name);
    say(&format!("{name}: say what to change. help shows what else there is."));
    let mut lines = std::io::stdin().lock().lines();
    loop {
        print!("> ");
        let _ = std::io::stdout().flush();
        let Some(Ok(words)) = lines.next() else {
            talk.player.stop();
            println!();
            return Ok(0);
        };
        let words = words.trim();
        if ["quit", "exit"].contains(&words.to_lowercase().as_str()) {
            talk.player.stop();
            return Ok(0);
        }
        if let Err(why) = one(chat, talk, words) {
            eprintln!("{}", why.why);
        }
    }
}

/// One line of a conversation.
fn one(chat: &Arc<Chat>, talk: &Talk, words: &str) -> Result<(), Wrong> {
    match words.to_lowercase().as_str() {
        "" => return Ok(()),
        which @ ("a" | "b" | "c" | "d" | "e" | "f" | "g" | "h" | "now") => {
            talk.ab(which);
            return Ok(());
        }
        "undo" => return talk.undo(),
        "save" => return talk.save(""),
        "saved" => return talk.saved(),
        "new" => return chat.begin_anew(),
        "help" => {
            say(HELP);
            return Ok(());
        }
        _ => {}
    }
    if let Some(message) = words.strip_prefix("show ") {
        return show(chat, message);
    }
    if let Some(found) = rx!(r"(?i)\Akeep ([a-h]|now|before|after)\z").find(words) {
        return talk.keep(found.at(1)).map(drop);
    }
    if let Some(found) = rx!(r"(?i)\Asave as (.+)\z").find(words) {
        return talk.save(found.at(1));
    }
    if let Some(found) = rx!(r"(?i)\Aopen (\d+)\z").find(words) {
        return talk.open(found.at(1)); // "open the filter" is a message
    }
    let turn = talk.say(words)?;
    if !turn.edits.is_empty() {
        say("  a: before, b: after, undo: keep the old one");
    } else if !turn.versions.is_empty() {
        say("  now: as it is, a, b, c: the versions, keep a: make that one");
    }
    Ok(())
}
