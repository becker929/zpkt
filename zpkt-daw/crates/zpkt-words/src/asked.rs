//! What the person typed before an agent ran a `zpkt daw` command, read from the agent's own transcript on this machine.
//!
//! Nobody has to pass the message along. An agent's program writes down what is said to it, before it runs a command:
//!
//! ```text
//! zpkt's own app     <ask_dir>/sessions/<id>.jsonl          the session is in ZPKT_APP_SESSION, or the app names it
//! zpkt daw chat      <data_dir>/daw/chat/<id>.jsonl         the session is in ZPKT_CHAT_SESSION
//! Claude Code        ~/.claude/projects/*/<id>.jsonl        the session is in CLAUDE_CODE_SESSION_ID
//! Gemini CLI         ~/.gemini/tmp/*/chats/session-*.jsonl  it names none: found by a prompt of the command, in it
//! ```
//!
//! `now` answers the newest message that was typed by the time of the command, and its id. Every command that came from
//! one message gets the same id, so they belong together. **It never guesses:** without a transcript, or with one that
//! does not say who typed, it answers None. A message that a program sent is marked as one, and its words are left out.
//!
//! Keys, tokens, addresses and what programs put around a message are taken out (`clean`, `typed`).

use std::collections::HashSet;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};

use crate::no::No;
use crate::py::{self, Row, first};
use crate::{clock, rx};

const MOST: usize = 2000; // letters of a message that are kept
const FAR: u64 = 64 << 20; // bytes that are read from a transcript's end, at most
pub const RECENT_S: f64 = 2.0 * 86400.0; // a Gemini chat that is older was not the one

/// Reads a variable of the environment of who sent the command.
pub type Env<'a> = &'a dyn Fn(&str) -> Option<String>;

// ---- a person's words -----------------------------------------------------------------------------------------------

pub fn clean(text: &str) -> String {
    let secrets = rx!(r"(?sx)-----BEGIN[ ][^-]+-----.*?(?:-----END[ ][^-]+-----|\z)     # a private key
        | \b(?:sk|pk|rk|xox[a-z]|gh[pousr]|github_pat|glpat|hf|npm|AIza|AKIA|ya29)[-_.]?[A-Za-z0-9_\-.]{12,}
        | \beyJ[\w-]+\.[\w-]+(?:\.[\w-]+)?                              # a signed token
        | \b[\w.+-]+@[\w-]+\.[\w.]+                                     # a mail address
        | https?://\S+[?\#]\S+                                          # a link with something in it
        | \b(?=\w*\d)(?=\w*[A-Za-z])[A-Za-z0-9_]{28,}\b                 # long letters and digits: some key
        | \+?\d[\d\s().-]{8,}\d                                         # a phone or card number
        ");
    let named = rx!(r"(?i)\b(pass(?:word|code|phrase)|secret|token|api[ _-]?key|bearer)\b(\s*(?:is|=|:)?\s*)\S+");
    let out = secrets.sub(text, |_| "[removed]".into());
    named.sub(&out, |hit| format!("{}{}[removed]", hit.at(1), hit.at(2)))
}

/// What a person typed of a message, without what programs put around it.
pub fn typed(content: &Value) -> String {
    let text = match content {
        Value::Array(blocks) => {
            let answers = |b: &Value| b.get("functionResponse").is_some() || b["type"] == "tool_result";
            if blocks.iter().any(answers) {
                return String::new();
            }
            let told = |b: &Value| match b {
                Value::Object(row) => py::said(row, "text"),
                other => py::text_of(other),
            };
            blocks.iter().map(told).collect::<Vec<_>>().join("\n")
        }
        other if py::truthy(other) => py::text_of(other),
        _ => String::new(),
    };
    let text = match text.split_once("<USER_REQUEST>") {
        Some((_, inside)) => inside.split("</USER_REQUEST>").next().unwrap_or("").to_owned(), // Antigravity's wrapping
        None => text,
    };
    // what a program wrapped into a message
    let wrapped = rx!(r"(?s)<([a-zA-Z][\w-]*)(?:\s[^<>]*)?>.*?</\1>");
    let text = wrapped.sub(first(&text, 100_000), |_| " ".into());
    let not_typed = rx!(
        r"\A\s*(?:Caveat:|\[Request interrupted|This session is being continued|Base directory for this skill|API Error|\[SYSTEM NOTIFICATION|\[Image|/[a-z][\w:-]*\s*$|<)"
    );
    if not_typed.has(text.trim()) { String::new() } else { text.trim().to_owned() }
}

fn names_a_thing(text: &str) -> bool {
    rx!(
        r"(?i)\b(?:kicks?|(?:hi-?)?hats?|claps?|snares?|rides?|crash(?:es)?|cymbals?|perc\w*|toms?|rumble|bass(?:line)?|sub|leads?|pads?|synths?|arps?|acid|vocals?|vox|voice|chops?|risers?|stabs?|drums?|melody|chords?|mix|master|reverb|delay|echo|eq|compress\w*|saturat\w*|distort\w*|sidechain\w*|volume|faders?|db|hz|khz|groove|swing|filter|cutoff|transients?|low end|high end|highs|mids|lows|breakdown|intro|outro|stereo|bars?|drop)\b"
    )
    .has(text)
}

fn is_about_code(text: &str) -> bool {
    rx!(
        r"(?i)\b(?:prs?|pull requests?|commits?|branch(?:es)?|merge\w*|refactor\w*|tests?|ci|lint\w*|repo\w*|functions?|modules?|readme|docs?|apis?|bugs?|endpoints?|css|html|buttons?|pages?|servers?|scripts?|install\w*|codebase|deploy\w*|python|json|ui|ux|screens?|agents?|claude|gemini|sessions?|plugins? host\w*|training|datasets?|models?)\b|\.(?:py|js|ts|md|toml|json)\b|```"
    )
    .has(text)
}

/// A rule of thumb: a part of a song and a change are named, and nothing of the work on code is.
pub fn asks_for_sound(text: &str) -> bool {
    let changes = rx!(
        r"(?i)\b(?:lower|raise|drop|cut|boost|loud(?:er)?|quiet(?:er)?|soft(?:er)?|mute|unmute|solo|add|remove|take|bring|push|pull|pan|send|high-?pass|low-?pass|fade|automate|copy|move|repeat|duplicate|shorten|tighten|warmer|bright(?:er)?|dark(?:er)?|punch(?:y|ier)|clean(?:er)?|wet(?:ter)?|dr(?:y|ier)|harsh|muddy|thin|more|less|too|turn|swap|replace|change|make|give|put|start|stop|extend|widen|wider|narrow(?:er)?|louder|heavier|tame|duck)\b"
    );
    let long = text.chars().count();
    if !(names_a_thing(text) && changes.has(text)) || long > 1200 {
        return false;
    }
    !is_about_code(text) || (rx!(r"(?i)\d\s*(?:db|hz|khz|bpm)\b").has(text) && long < 300)
}

/// A looser rule: a part of a song is named, and nothing of the work on code is. "Does the kick need a layer?"
pub fn about_music(text: &str) -> bool {
    let music =
        rx!(r"(?i)\b(?:songs?|tracks?|tunes?|versions?|bounces?|renders?|sounds?|beats?|build(?:up)?|play it|hear)\b");
    text.chars().count() <= 1200 && !is_about_code(text) && (names_a_thing(text) || music.has(text))
}

// ---- the messages of a transcript -----------------------------------------------------------------------------------

/// One message to an agent. One that a program sent is known as such, and its words are not kept.
#[derive(Clone, Debug, PartialEq)]
pub struct Message {
    pub text: String,
    pub t: f64,
    pub ident: String,
    pub by_a_person: bool,
}

fn is(value: &Value) -> bool {
    py::truthy(value)
}

fn ident(value: &Value) -> String {
    if is(value) { py::text_of(value) } else { String::new() }
}

/// The message in a line of a Claude Code transcript. None: it has none, or a subagent got it.
fn of_claude(row: &Value) -> Option<Message> {
    let more = &row["attachment"];
    let content = if row["type"] == "attachment" && more["type"] == "queued_command" {
        &more["prompt"] // typed while the agent was at work
    } else if row["type"] == "user" {
        &row["message"]["content"]
    } else {
        return None;
    };
    let text = typed(content);
    if text.is_empty() || is(&row["isSidechain"]) || is(&row["isMeta"]) || is(&row["isCompactSummary"]) {
        return None;
    }
    let origin = &row["origin"];
    let origin = if origin.is_object() { py::text_of(&origin["kind"]) } else { ident(origin) };
    let program = ident(&row["entrypoint"]).starts_with("sdk") || !matches!(origin.as_str(), "" | "human" | "user");
    Some(Message { text, t: clock::of(&row["timestamp"]), ident: ident(&row["uuid"]), by_a_person: !program })
}

fn of_gemini(row: &Value) -> Option<Message> {
    let text = if row["type"] == "user" { typed(&row["content"]) } else { String::new() };
    let message = Message { text, t: clock::of(&row["timestamp"]), ident: ident(&row["id"]), by_a_person: true };
    Some(message).filter(|m| !m.text.is_empty())
}

fn of_app(row: &Value) -> Option<Message> {
    let text = if row["type"] == "prompt" { typed(&row["text"]) } else { String::new() };
    let message = Message { text, t: clock::of(&row["t"]), ident: ident(&row["seq"]), by_a_person: !is(&row["auto"]) };
    Some(message).filter(|m| !m.text.is_empty())
}

fn message_of(source: Source, row: &Value) -> Option<Message> {
    match source {
        Source::App | Source::Chat => of_app(row),
        Source::ClaudeCode => of_claude(row),
        Source::Gemini => of_gemini(row),
    }
}

/// The lines of a file, the last one first, with no more of it read than is asked for.
struct Backwards {
    file: File,
    at: u64,
    end: u64,
    rest: Vec<u8>,
    lines: Vec<Vec<u8>>,
    over: bool,
}

impl Backwards {
    fn of(file: &Path) -> std::io::Result<Backwards> {
        let mut file = File::open(file)?;
        let at = file.seek(SeekFrom::End(0))?;
        Ok(Backwards { file, at, end: at.saturating_sub(FAR), rest: vec![], lines: vec![], over: false })
    }

    fn more(&mut self) -> std::io::Result<()> {
        let size = (1 << 20).min(self.at - self.end);
        self.at -= size;
        self.file.seek(SeekFrom::Start(self.at))?;
        let mut some = Vec::new();
        (&mut self.file).take(size).read_to_end(&mut some)?;
        some.append(&mut self.rest);
        let mut parts = some.split(|b| *b == b'\n').map(<[u8]>::to_vec);
        self.rest = parts.next().unwrap_or_default();
        self.lines = parts.collect();
        Ok(())
    }
}

impl Iterator for Backwards {
    type Item = Vec<u8>;

    fn next(&mut self) -> Option<Vec<u8>> {
        loop {
            if let Some(line) = self.lines.pop() {
                return Some(line);
            }
            if self.at > self.end {
                self.more().ok()?;
            } else {
                let whole = self.at == 0 && !std::mem::replace(&mut self.over, true);
                return whole.then(|| std::mem::take(&mut self.rest)); // else the first one read may be half a line
            }
        }
    }
}

fn holds(line: &[u8], part: &[u8]) -> bool {
    part.is_empty() || line.windows(part.len()).any(|some| some == part)
}

/// The messages of a transcript, the newest first.
fn messages(place: &Place) -> Option<impl Iterator<Item = Message> + use<>> {
    let source = place.source;
    let mut seen = HashSet::new();
    Some(Backwards::of(&place.file).ok()?.filter_map(move |line| {
        // most of it is what tools answered: not worth reading as JSON
        let other: &[u8] = if source == Source::ClaudeCode { b"queued_command" } else { b"\"prompt\"" };
        if !holds(&line, b"\"user\"") && !holds(&line, other) {
            return None;
        }
        let row: Value = serde_json::from_slice(&line).ok()?;
        let message = message_of(source, &row)?;
        // Gemini writes a turn again as it grows
        (message.ident.is_empty() || seen.insert(message.ident.clone())).then_some(message)
    }))
}

// ---- which transcript -----------------------------------------------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Source {
    App,
    Chat,
    ClaudeCode,
    Gemini,
}

impl Source {
    pub fn name(self) -> &'static str {
        match self {
            Source::App => "app",
            Source::Chat => "zpkt daw chat",
            Source::ClaudeCode => "claude code",
            Source::Gemini => "gemini cli",
        }
    }
}

#[derive(Clone, Debug)]
pub struct Place {
    pub source: Source,
    pub session: String,
    pub file: PathBuf,
    /// How we know that it is this one.
    pub how: &'static str,
}

pub fn person() -> PathBuf {
    std::env::home_dir().unwrap_or_default()
}

/// The files at `folder/*/<rest>`, in the order of their names.
fn under(folder: &Path, rest: &str) -> Vec<PathBuf> {
    let mut found: Vec<PathBuf> = std::fs::read_dir(folder)
        .into_iter()
        .flatten()
        .filter_map(|entry| Some(entry.ok()?.path().join(rest)))
        .filter(|file| file.exists())
        .collect();
    found.sort();
    found
}

fn only(mut found: Vec<PathBuf>) -> Option<PathBuf> {
    found.pop().filter(|_| found.is_empty())
}

fn session_file(session: &str) -> Result<PathBuf, No> {
    Ok(zpkt_base::rig::Rig::now()?.ask_dir.join("sessions").join(format!("{session}.jsonl")))
}

fn chat_file(session: &str) -> Result<PathBuf, No> {
    Ok(crate::home()?.join("chat").join(format!("{session}.jsonl")))
}

/// The transcript of the agent that runs this command, in the environment `env`.
pub fn place(prompts: &[String], app_session: &str, env: Env) -> Option<Place> {
    let said = |name: &str| env(name).filter(|value| !value.is_empty());
    let plain = |session: &str| rx!(r"\A[\w-]{8,80}\z").has(session);
    let app = Some(app_session.to_owned()).filter(|own| !own.is_empty()).or_else(|| said("ZPKT_APP_SESSION"));
    if let Some(session) = app {
        let file = session_file(&session).ok()?;
        let good = plain(&session) && file.is_file();
        return good.then_some(Place { source: Source::App, session, file, how: "the app's own session" });
    }
    if let Some(session) = said("ZPKT_CHAT_SESSION") {
        let file = chat_file(&session).ok()?;
        let how = "the conversation that made the edit";
        return (plain(&session) && file.is_file()).then_some(Place { source: Source::Chat, session, file, how });
    }
    if let Some(session) = said("CLAUDE_CODE_SESSION_ID") {
        if !plain(&session) {
            return None;
        }
        let file = only(under(&person().join(".claude/projects"), &format!("{session}.jsonl")))?;
        return Some(Place { source: Source::ClaudeCode, session, file, how: "the session that ran the command" });
    }
    said("GEMINI_CLI").and_then(|_| gemini(prompts, &person(), clock::now()))
}

/// The one Gemini chat that has a command with these prompts in it. Two of them, or none: nobody knows.
pub fn gemini(prompts: &[String], home: &Path, around: f64) -> Option<Place> {
    let marks: Vec<String> = prompts.iter().filter(|p| !p.is_empty()).map(|p| py::dumps(&json!(p))).collect();
    let marks: Vec<&[u8]> = marks.iter().map(|mark| &mark.as_bytes()[1..mark.len() - 1]).collect();
    if marks.is_empty() {
        return None;
    }
    let mut found = Vec::new();
    for chats in under(&home.join(".gemini/tmp"), "chats") {
        for file in std::fs::read_dir(chats).into_iter().flatten().filter_map(|entry| Some(entry.ok()?.path())) {
            let changed = file.metadata().and_then(|m| m.modified()).unwrap_or(SystemTime::UNIX_EPOCH);
            let changed = changed.duration_since(UNIX_EPOCH).map_or(0.0, |t| t.as_secs_f64());
            if file.extension().is_none_or(|end| end != "jsonl") || changed <= around - RECENT_S {
                continue;
            }
            let hit = |line: Vec<u8>| holds(&line, b"zpkt") && marks.iter().all(|mark| holds(&line, mark));
            if Backwards::of(&file).is_ok_and(|mut lines| lines.any(hit)) {
                found.push(file);
            }
        }
    }
    let file = only(found)?;
    let session = file.file_stem()?.to_string_lossy().into_owned();
    Some(Place { source: Source::Gemini, session, file, how: "a command with these prompts is in it" })
}

/// The newest message in that transcript, or the newest that was there at a time, as the log keeps it. Three of the
/// messages before it go with it, because "yes, do that" says nothing alone.
pub fn now(place: &Place, before: Option<f64>) -> Option<Row> {
    let those = messages(place)?.filter(|m| before.is_none_or(|t| m.t <= t));
    let mut some: Vec<Message> = those.take(4).collect();
    some.reverse();
    let newest = some.pop()?;
    Some(kept(place, &newest, &some))
}

/// The id that everything which came from a message shares.
fn ident_of(place: &Place, message: &Message) -> String {
    let own = if message.ident.is_empty() {
        format!("{}", (message.t * 1000.0).round_ties_even() as i64)
    } else {
        message.ident.clone()
    };
    format!("{}/{}/{own}", place.source.name(), place.session)
}

pub fn short(message: &Message) -> String {
    first(&clean(first(&message.text, 600)), 300).to_owned()
}

/// A message as the log keeps it. `earlier`: the ones before it, the oldest first.
pub fn kept(place: &Place, message: &Message, earlier: &[Message]) -> Row {
    let words = if message.by_a_person {
        first(&clean(first(&message.text, 2 * MOST)), MOST).to_owned()
    } else {
        String::new()
    };
    crate::orders::edit(json!({
        "id": ident_of(place, message), "by": if message.by_a_person { "person" } else { "program" },
        "said_at": message.t, "words": words,
        "earlier": earlier.iter().filter(|m| m.by_a_person).map(short).collect::<Vec<_>>(),
        "source": place.source.name(), "session": place.session, "how": place.how,
    }))
}

/// What the person typed after the message with this id, the oldest first. []: that message is not found either.
pub fn since(place: &Place, ident: &str) -> Vec<Message> {
    let mut out = Vec::new();
    for message in messages(place).into_iter().flatten() {
        if ident_of(place, &message) == ident {
            out.reverse();
            out.retain(|m: &Message| m.by_a_person);
            return out;
        }
        out.push(message);
    }
    vec![]
}

/// The transcript of a message that was written down earlier.
pub fn again(source: &str, session: &str, home: &Path) -> Option<Place> {
    if !rx!(r"\A[\w.-]{4,120}\z").has(session) {
        return None;
    }
    let file = format!("{session}.jsonl");
    let (source, found) = match source {
        "app" => (Source::App, session_file(session).ok().filter(|file| file.exists()).into_iter().collect()),
        "zpkt daw chat" => (Source::Chat, chat_file(session).ok().filter(|file| file.exists()).into_iter().collect()),
        "claude code" => (Source::ClaudeCode, under(&home.join(".claude/projects"), &file)),
        "gemini cli" => (Source::Gemini, under(&home.join(".gemini/tmp"), &format!("chats/{file}"))),
        _ => return None,
    };
    Some(Place { source, session: session.to_owned(), file: only(found)?, how: "the message's own session" })
}
