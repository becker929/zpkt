//! Which tracks of a song are heard, and in which bars, as `zpkt daw chat` tells it to its model and to the person.
//!
//! Which they are, by the project alone, `zpkt_words::audible` says, for this chat and for `zpkt daw hear` alike. What a
//! plug-in makes of it nobody knows before the render, so the last word is the sound's own (`compared`).

use std::collections::HashSet;

use serde_json::{Value, json};
use zpkt_base::audio::Sides;
use zpkt_base::project::{get, text, truthy};
pub use zpkt_words::audible::{heard, spans};
use zpkt_words::orders::Edit;
use zpkt_words::{Row, py, rx};

/// The loudest sample of a sound that nobody hears: -80 dB.
const SILENT: f32 = 1e-4;
/// Of the difference between two sounds that nobody can tell apart: -90 dB.
const ALIKE: f32 = 3.162_277_7e-5;

/// Tracks that a sentence names. Of more it gives the count, and their names are behind it.
pub const FEW: usize = 4;

pub fn listed<S: AsRef<str>>(names: &[S]) -> String {
    let names: Vec<&str> = names.iter().map(AsRef::as_ref).collect();
    match names.as_slice() {
        [first @ .., last] if !first.is_empty() => format!("{} and {last}", first.join(", ")),
        names => names.concat(),
    }
}

/// The first of many names, and how many more there are.
pub fn some<S: AsRef<str>>(names: &[S]) -> String {
    if names.len() <= FEW {
        return listed(names);
    }
    let first: Vec<&str> = names[..3].iter().map(AsRef::as_ref).collect();
    format!("{} and {} more", first.join(", "), names.len() - 3)
}

/// The names of a song's tracks (`words::state`) that have clips and are heard in these bars.
pub fn at(song: &Row, first: i64, last: i64) -> Vec<String> {
    let heard = |t: &&Value| truthy(get(t, "plays")) && within(get(t, "heard"), first, last);
    crate::words::tracks(song).iter().filter(heard).map(|t| text(t, "name").to_owned()).collect()
}

/// Two whole numbers, as bars stand in an edit and in a song.
pub fn pair(value: &Value) -> Option<(i64, i64)> {
    match value.as_array()?.as_slice() {
        [a, b] => Some((a.as_i64()?, b.as_i64()?)),
        _ => None,
    }
}

/// The pairs of a list of them.
pub fn pairs(value: &Value) -> Vec<(i64, i64)> {
    value.as_array().into_iter().flatten().filter_map(pair).collect()
}

pub fn within(those: &Value, first: i64, last: i64) -> bool {
    pairs(those).iter().any(|(a, b)| *a <= last && first <= *b)
}

/// The tracks of edits that nobody will hear there, each with why. One that is heard before or after is none.
pub fn unheard(edits: &[Edit], before: &Row, after: &Row) -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = Vec::new();
    for edit in edits {
        let name = edit.get("track").and_then(Value::as_str).unwrap_or_default();
        let whole = (1, after["bars"].as_i64().unwrap_or(1));
        let (mut first, mut last) = edit.get("bars").and_then(pair).unwrap_or(whole);
        if let Some(goal) = edit.get("goal").and_then(Value::as_i64) {
            (first, last) = (goal, goal + last - first);
        }
        let rows = [before, after].map(|song| crate::words::track(song, name));
        if rows.iter().any(|row| row.is_none_or(|row| within(get(row, "heard"), first, last))) {
            out.retain(|(own, _)| own != name);
            continue;
        }
        let hush = rows[1].map_or("", |row| text(row, "hush"));
        let why = match hush {
            "" if first == last => format!("nothing plays on it in bar {first}"),
            "" => format!("nothing plays on it in bars {first} to {last}"),
            hush => hush.to_owned(),
        };
        match out.iter_mut().find(|(own, _)| own == name) {
            Some(own) => own.1 = why,
            None => out.push((name.to_owned(), why)),
        }
    }
    out
}

/// What `unheard` found, in words, and in one line where that is long. Of many tracks nobody has to hear that the empty ones
/// are silent.
pub fn hushed(rows: &[(String, String)], edited: usize) -> (String, String) {
    let told = |(_, why): &&(String, String)| edited <= FEW || !why.starts_with("nothing plays on it");
    let rows: Vec<&(String, String)> = rows.iter().filter(told).collect();
    if rows.is_empty() {
        return Default::default();
    }
    let every: Vec<String> = rows.iter().map(|(name, why)| format!("{name}: {why}")).collect();
    let names: Vec<&String> = rows.iter().map(|(name, _)| name).collect();
    let line =
        if rows.len() > 2 { format!("{} of these tracks: {}.", rows.len(), some(&names)) } else { String::new() };
    (every.join("; ") + ".", line)
}

/// A track that a render had to go without (`heard` false), or a bus that it played without some of its devices.
#[derive(Clone, Debug, PartialEq)]
pub struct Gone {
    pub track: String,
    pub what: String,
    pub heard: bool,
}

impl Gone {
    pub fn row(&self) -> Value {
        json!({"track": self.track, "what": self.what, "heard": self.heard})
    }

    pub fn of(row: &Row) -> Gone {
        Gone { track: py::said(row, "track"), what: py::said(row, "what"), heard: py::yes(row, "heard") }
    }
}

/// `zpkt daw render --rest` says so in a line (`zpkt_render::lacks`).
pub fn gone(line: &str) -> Option<Gone> {
    let says = rx!(
        r"\A(?:(?P<out>left out, zpkt daw cannot play it yet)|played without what zpkt daw cannot play yet): (?P<name>.+): (?P<what>.+?)\z"
    );
    let found = says.find(line)?;
    Some(Gone {
        track: found.name("name")?.into(),
        what: found.name("what")?.into(),
        heard: found.name("out").is_none(),
    })
}

/// What a person has to know of `gone`: a line for each, and one line for all. `before`: what the last sound went without. That
/// is named once, and again when one of them is edited.
pub fn missing(rows: &[Gone], before: &[Gone], edited: &HashSet<String>) -> (Vec<String>, String) {
    if rows.is_empty() {
        return Default::default();
    }
    let mut out: Vec<&Gone> = rows.iter().filter(|row| !row.heard).collect();
    out.sort_by_key(|row| !edited.contains(&row.track));
    let less: Vec<&Gone> = rows.iter().filter(|row| row.heard).collect();
    let mut every: Vec<String> = out.iter().map(|row| format!("{}: {}", row.track, row.what)).collect();
    let without = |row: &&Gone| {
        let what: Vec<&str> = row.what.split(", ").collect();
        format!("{} plays without its {}", row.track, listed(&what))
    };
    every.extend(less.iter().map(without));
    let names: Vec<&String> = out.iter().map(|row| &row.track).collect();
    let buses: Vec<&String> = less.iter().map(|row| &row.track).collect();
    let count = format!("{} track{} can't be played yet", names.len(), if names.len() == 1 { "" } else { "s" });
    if rows == before && !rows.iter().any(|row| edited.contains(&row.track)) {
        let line = match (names.len(), less.len()) {
            (0, 1) => format!("{}, as before", every[0]),
            (0, _) => format!("Still without some effects of {}", some(&buses)),
            _ => format!("Still left out: {count}"),
        };
        return (every, line);
    }
    if names.is_empty() {
        let line =
            if less.len() == 1 { every[0].clone() } else { format!("{} play without some effects", some(&buses)) };
        return (every, line);
    }
    let own = match names.as_slice() {
        [one] => format!("{one} can't be played yet, so it's left out"),
        names => format!("{count}: {}", some(names)),
    };
    let also = match less.len() {
        0 => String::new(),
        n => format!(". {} play{} without some effects", some(&buses), if n == 1 { "s" } else { "" }),
    };
    (every, own + &also)
}

/// The loudest sample.
fn peak<'a>(samples: impl Iterator<Item = &'a f32>) -> f32 {
    samples.fold(0.0, |most, x| x.abs().max(most))
}

/// What the sound itself says of an edit: "silent" before and after, the "same", or "".
pub fn compared(old: Option<&Sides>, new: Option<&Sides>) -> &'static str {
    let long = |sound: &Sides| sound.first().map_or(0, Vec::len);
    let Some(new) = new.filter(|new| long(new) > 0) else { return "" };
    let loudest = [old, Some(new)].into_iter().flatten().map(|sound| peak(sound.iter().flatten())).fold(0.0, f32::max);
    if loudest < SILENT {
        return "silent";
    }
    let Some(old) = old.filter(|old| old.len() == new.len() && long(old) == long(new)) else { return "" };
    let apart = old.iter().flatten().zip(new.iter().flatten()).fold(0f32, |most, (a, b)| (a - b).abs().max(most));
    if apart < ALIKE { "same" } else { "" }
}

/// The renderer's own words, in one line for a person.
pub fn short(why: &str) -> String {
    let unplayed = rx!(r"(?s)zpkt daw cannot play \d+ tracks? of this song yet[^\n]*\n(?P<list>.*?)(?:\nGive each|\Z)");
    let bare = |text: &str| text.lines().map(str::trim).filter(|line| !line.is_empty()).map(str::to_owned).collect();
    if let Some(found) = unplayed.find(why) {
        let names: Vec<String> = bare(found.name("list").unwrap_or(""));
        return format!("zpkt daw can't play this yet. {}", names.join("; "));
    }
    let lines: Vec<String> = bare(why);
    lines.last().map_or_else(|| "the render said nothing".into(), |last| py::first(last, 200).to_owned())
}
