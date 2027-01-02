//! The tracks themselves: "rename Fills 4 to Kick mid", "delete the empty tracks", "put the hats in a group called Tops".
//!
//! A kind of edit of `zpkt daw chat` (`crate::kinds`). It tells the model nothing new: the names of the tracks, and which lies in
//! which group. The lines that it makes are those of `zpkt_project::names`, which has the rules.
//!
//! ```text
//! {"do": "rename", "names": {"Fills 4": "Kick mid", "kick": "Old kick"}}
//! {"do": "delete", "tracks": ["Pad", "Break bus"]}        {"do": "delete", "empty": true}
//! {"do": "group", "tracks": ["Hats", "Clap"], "into": "Tops"}      into nothing: out of its group
//! {"do": "ungroup", "track": "Tops"}
//! ```
//!
//! **A track that is heard isn't deleted at once.** The person is told what would be missing, and a "yes" deletes it (`asks`).
//! **The answer says what went**, and which plug-ins were nowhere else. `undo` brings all of it back.
//! **A track that got another name still answers to the old one** (`now_called`), where that can mean nothing else.

use std::collections::{HashMap, HashSet};

use serde_json::{Value, json};
use zpkt_base::project::{get, id, list, text, truthy, yes};
use zpkt_project::edits;
use zpkt_words::orders::Edit;
use zpkt_words::rx::{Rx, escaped};
use zpkt_words::{Project, Row, py, rx};

use crate::ears::{self, listed, pairs, some};
use crate::kinds::Kind;
use crate::words::{self, rows, spread_out, track_of, tracks};
use crate::{Wrong, checks};

pub const WHOLE: [&str; 5] = ["add_track", "rename", "delete", "group", "ungroup"];

/// Such a message is about the tracks themselves.
fn wants() -> &'static Rx {
    const FOLDER: &str = r"(?:sub-?)?(?:group|folder)s?";
    const TRACK: &str = r"(?:tracks?|channels?|bus(?:es)?|groups?|folders?|ones?|lanes?)";
    const ROLE: &str = r"(?:kicks?|drums?|hats?|hi-?hats?|snares?|claps?|bass(?:es)?|subs?|synths?|leads?|chords?|pads?|keys?|pianos?|guitars?|vocals?|percs?|percussion|fx|risers?|samples?)";
    const GOES: &str =
        r"(?:delete|remove|erase|discard|get rid of|throw (?:out|away)|trash|clean ?(?:up|out)|clear out|tidy(?: up)?)";
    rx!(format!(
        concat!(
            r"(?i)\bre-?nam\w+|\b(?:call(?:ed)?|label)\b(?! (?:me|you))|\b(?:new|better|clear(?:er)?|other|different|proper|real|good) names?\b",
            r"|\bnam(?:e|es|ed|ing)\b|\bdelet\w+|\berase\b|\btrash\b|\bunused\b",
            r"|\b{GOES}\b[^.;!?]*\b{TRACK}\b|\bempty\b[^.;!?]*\b{TRACK}\b|\b{TRACK}\b[^.;!?]*\bempty\b",
            r"|\b(?:un-?group|re-?group|group (?:up|together|them|these|those|all|the))\b",
            r"|\b(?:put|move|take|pull|drag|get|bring|dissolve|bundle|gather|collect|new)\b[^.;!?]*\b{FOLDER}\b",
            r"|\b(?:make|create|add|need|want)\b[^.;!?]*\b(?:an?|new|into|two|three)\s+(?:\w+\s+)?{FOLDER}\b",
            r"|\b(?:add|create|make|new|insert)\b[^.;!?]*\b(?:{TRACK}|{ROLE})\b"
        ),
        GOES = GOES,
        TRACK = TRACK,
        ROLE = ROLE,
        FOLDER = FOLDER
    ))
}

fn do_of(edit: &Edit) -> &str {
    edit.get("do").and_then(Value::as_str).unwrap_or_default()
}

/// The names in a list of an edit.
fn names_in(edit: &Edit, field: &str) -> Vec<String> {
    edit.get(field).and_then(Value::as_array).into_iter().flatten().map(py::text_of).collect()
}

/// The tracks that go with this edit: those that it names, and all that is in them.
fn goes_of(edit: &Edit) -> Vec<String> {
    names_in(edit, if py::yes(edit, "goes") { "goes" } else { "tracks" })
}

pub struct Tracks;

impl Kind for Tracks {
    fn name(&self) -> &'static str {
        "tracks"
    }

    fn does(&self) -> &'static [&'static str] {
        &WHOLE
    }

    fn wanted(&self, message: &str, song: &Row, before: &[Row]) -> bool {
        if tracks(song).iter().all(|t| text(t, "kind") == "main" || text(t, "name").eq_ignore_ascii_case("Main")) {
            return true; // blank song: always offer add_track
        }
        let last = before.last().map(|row| [rows(row, "edits"), rows(row, "offer")].concat()).unwrap_or_default();
        if last.iter().any(|edit| WHOLE.contains(&do_of(edit))) {
            return true; // "and the crash too"
        }
        let groups = tracks(song).iter().filter(|t| text(t, "kind") == "group").map(|t| escaped(text(t, "name")));
        let groups = groups.collect::<Vec<_>>().join("|");
        let into =
            r"\b(?:put|move|take|pull|drag|get|bring)\b[^.;!?]*\b(?:in|into|inside|to|out of|from)\s+(?:the\s+|my\s+)?";
        if !groups.is_empty() && Rx::new(format!(r"(?i){into}(?:{groups})(?!\w)")).has(message) {
            return true;
        }
        wants().has(&checks::without_names(&checks::song_of(song), message, false))
    }

    fn forms(&self, _message: &str, project: &Project, _song: &Row, _before: &[Row]) -> String {
        let inside = |group: &Value| {
            let own = project.tracks().iter().filter(|one| get(one, "group").as_i64() == Some(id(group)));
            let own = own.map(|one| text(one, "name")).collect::<Vec<_>>().join(", ");
            format!("{} ({})", text(group, "name"), if own.is_empty() { "nothing in it" } else { &own })
        };
        let groups = project.tracks().iter().filter(|track| text(track, "kind") == "group").map(inside);
        let groups = groups.collect::<Vec<_>>().join("; ");
        format!(
            r#"{{"do":"add_track","name":"Kick","kind":"audio"}}  adds a new track to the song. "kind" is "audio" or "midi" (defaults to "audio" for drums/vocals/samples, "midi" for synth/bass/chords/keys). No / = @ : ; or " in the name, and no duplicate names.
{{"do":"rename","names":{{"Track 1":"Sub","Track 2":"Lead"}}}}  another name for a track, a bus, a group or a return: the name now, and the new one. All new names of the message in one edit. Two tracks can trade their names. No two have the same name, and none has / = @ : ; or " in it. When the message leaves the names to you, call each track by what it plays, in one to three words.
{{"do":"delete","tracks":["A","B"]}}  deletes whole tracks, buses, groups or returns by name. A group goes with all that is in it. {{"do":"delete","empty":true}} deletes all that hold nothing: the program finds them. Only for "delete" or "remove" of a track as a whole. For some bars write "cut", and to silence a track "mute".
{{"do":"group","tracks":["A","B"],"into":"Tops"}}  puts tracks into the group Tops. When there is no group of that name, it is made. "into":null takes them out of their group.
{{"do":"ungroup","track":"Tops"}}  the group goes, and its tracks stay
The groups now: {}."#,
            if groups.is_empty() { "none" } else { &groups }
        )
    }

    fn edits(&self, raw: &Edit, project: &Project, song: &Row) -> Result<Vec<Edit>, Wrong> {
        if py::yes(raw, "bars") {
            let does = do_of(raw);
            return Err(Wrong::new(format!(
                r#""{does}" is for the whole song and has no "bars". Write "cut" for some bars"#
            )));
        }
        let made = match do_of(raw) {
            "add_track" => added(raw, song),
            "rename" => renamed(raw, song),
            "delete" => deleted(raw, project, song),
            "group" => grouped(raw, song),
            _ => names_of(raw, song).map(|names| json!({"do": "ungroup", "track": names[0]})),
        }?;
        Ok(made.as_object().cloned().into_iter().collect())
    }

    fn lines(&self, edit: &Edit, _project: &Project) -> Result<Vec<String>, Wrong> {
        let short = |field: &str| py::compact(edit.get(field).unwrap_or(&Value::Null));
        Ok(match do_of(edit) {
            "add_track" => {
                let name = py::said(edit, "name");
                let kind = py::said(edit, "kind");
                let kind = if kind.is_empty() { "audio" } else { &kind };
                vec![format!("+track {name} {kind}")]
            }
            "rename" => vec![format!("+names {}", short("names"))],
            "delete" => vec![format!("-tracks {}", short("tracks"))],
            "ungroup" => vec![format!("-group {}", track_of(edit))],
            _ => {
                let into = py::said(edit, "into");
                let new = py::yes(edit, "new").then(|| format!("+group {into}"));
                let into = if into.is_empty() { "none" } else { &into };
                let each = names_in(edit, "tracks").into_iter().map(|name| format!("{name}.group={into}"));
                new.into_iter().chain(each).collect()
            }
        })
    }

    fn plain(&self, edit: &Edit) -> String {
        let tracks = names_in(edit, "tracks");
        match do_of(edit) {
            "add_track" => {
                let name = py::said(edit, "name");
                let kind = py::said(edit, "kind");
                let kind = if kind.is_empty() { "audio" } else { &kind };
                format!("Added {kind} track {name}")
            }
            "rename" => {
                let names = edit.get("names").and_then(Value::as_object).into_iter().flatten();
                let each = names.map(|(old, new)| format!("{old} is called {} now", py::text_of(new)));
                each.collect::<Vec<_>>().join("; ")
            }
            "ungroup" => format!("The group {} is gone, and its tracks stay", track_of(edit)),
            "group" if get_or_null(edit, "into").is_null() => {
                format!("{} taken out of {} group", listed(&tracks), if tracks.len() == 1 { "its" } else { "their" })
            }
            "group" => {
                let new = if py::yes(edit, "new") { "a new group, " } else { "" };
                format!("{} put into {new}{}", listed(&tracks), py::said(edit, "into"))
            }
            _ => {
                let goes = goes_of(edit);
                let empty = if py::yes(edit, "empty") { "empty " } else { "" };
                let count = format!("{} {empty}tracks and buses: ", goes.len());
                let count = if goes.len() > 2 { &count } else { "" };
                let mut said = vec![format!("Deleted {count}{}.", listed(&goes))];
                said.extend(names_in(edit, "notes"));
                let said = said.join(" ");
                said.strip_suffix('.').unwrap_or(&said).to_owned()
            }
        }
    }

    fn told(&self, edit: &Edit) -> Edit {
        let ungroups = do_of(edit) == "ungroup";
        let stays = |name: &str| {
            matches!(name, "do" | "name" | "kind" | "names" | "tracks" | "into") || (name == "track" && ungroups)
        };
        edit.iter().filter(|(name, _)| stays(name)).map(|(name, value)| (name.clone(), value.clone())).collect()
    }

    /// What is heard now, and wouldn't be without these tracks.
    fn asks(&self, edit: &Edit, project: &Project) -> String {
        if do_of(edit) != "delete" {
            return String::new();
        }
        let (goes, song): (HashSet<String>, Row) = (goes_of(edit).into_iter().collect(), words::state(project));
        let heard = |t: &&Value| truthy(get(t, "heard"));
        let sounds: Vec<&Value> =
            tracks(&song).iter().filter(heard).filter(|t| goes.contains(text(t, "name"))).collect();
        let with_clips: Vec<&Value> = sounds.iter().copied().filter(|t| truthy(get(t, "plays"))).collect();
        let own = if with_clips.is_empty() { sounds } else { with_clips };
        let names: Vec<&str> = own.iter().map(|t| text(t, "name")).collect();
        let is = |many: usize| if many == 1 { "is" } else { "are" };
        let mut out = Vec::new();
        if let [one] = own[..] {
            out.push(format!("{} is heard now, in {}", names[0], bars(&pairs(get(one, "heard")))));
        } else if !own.is_empty() {
            out.push(format!("{} are heard now", some(&names)));
        }
        let stays: HashSet<&str> =
            tracks(&song).iter().filter(heard).map(|t| text(t, "name")).filter(|name| !goes.contains(*name)).collect();
        let ids: HashSet<i64> =
            project.tracks().iter().filter(|track| goes.contains(text(track, "name"))).map(id).collect();
        let listens = |track: &&Value| {
            let keyed =
                |d: &Value| d.get("key").is_some_and(|key| ids.contains(&get(key, "track").as_i64().unwrap_or(-1)));
            list(track, "devices").iter().any(|d| yes(d, "on") && keyed(d))
        };
        let ducked = project.tracks().iter().filter(|track| stays.contains(text(track, "name"))).filter(listens);
        let ducked: Vec<&str> = ducked.map(|track| text(track, "name")).collect();
        if !ducked.is_empty() {
            out.push(format!("{} {} ducked by what would go", some(&ducked), is(ducked.len())));
        }
        if out.is_empty() {
            return String::new();
        }
        let named = names_in(edit, "tracks");
        let more = if goes.len() == named.len() { String::new() } else { format!(", {} tracks in all", goes.len()) };
        format!("{}. Should I delete {}{more}?", out.join(". "), some(&named))
    }
}

fn get_or_null<'a>(edit: &'a Edit, name: &str) -> &'a Value {
    edit.get(name).unwrap_or(&Value::Null)
}

/// The message with the new names of tracks that it calls by their old ones. Only for an old name that says for itself that it is
/// one ("Fills 4", "perc loop"), and that is no part of a name now. Not when names are given: there an old one may be meant.
pub fn now_called(message: &str, song: &Row) -> String {
    if rx!(r"(?i)\bre-?nam\w+|\bcall(?:ed)?\b|\bnam(?:e|es|ed|ing)\b").has(message) {
        return message.to_owned();
    }
    let now: Vec<String> = tracks(song).iter().map(|t| text(t, "name").to_lowercase()).collect();
    let mut old: Vec<(String, &str)> = Vec::new();
    for t in tracks(song) {
        let was = text(t, "was");
        let low = was.to_lowercase();
        if rx!(r"\d|\w\W+\w").has(was) && !now.iter().any(|name| name.contains(&low)) {
            old.retain(|(own, _)| *own != low);
            old.push((low, text(t, "name")));
        }
    }
    if old.is_empty() {
        return message.to_owned();
    }
    old.sort_by_key(|(name, _)| std::cmp::Reverse(name.chars().count()));
    let some = old.iter().map(|(name, _)| escaped(name)).collect::<Vec<_>>().join("|");
    let new = |low: String| old.iter().find(|(name, _)| *name == low).map(|(_, new)| (*new).to_owned());
    Rx::new(format!(r"(?i)(?<!\w)(?:{some})(?!\w)"))
        .sub(message, |found| new(found.all().to_lowercase()).unwrap_or_else(|| found.all().to_owned()))
}

/// Earlier messages and their edits, with the names that the tracks have now. The model goes on from them, and once it edited a
/// track by a name that was gone (December 29, 2026).
pub fn with_names_of_now(turns: &[Row], song: &Row) -> Vec<Row> {
    type Names = HashMap<String, String>;
    let now: HashSet<&str> = tracks(song).iter().map(|t| text(t, "name")).collect();
    let was = tracks(song).iter().filter(|t| !text(t, "was").is_empty() && !now.contains(text(t, "was")));
    let was: Names = was.map(|t| (text(t, "was").to_owned(), text(t, "name").to_owned())).collect();
    let renamed = |edits: Vec<Edit>, names: &Names| -> Value {
        let one = |mut edit: Edit| {
            if !WHOLE.contains(&do_of(&edit)) {
                for field in ["track", "of", "return", "into"] {
                    let new = edit.get(field).and_then(Value::as_str).and_then(|old| names.get(old));
                    if let Some(new) = new.cloned() {
                        edit.insert(field.into(), new.into());
                    }
                }
            }
            edit
        };
        json!(edits.into_iter().map(one).collect::<Vec<_>>())
    };
    let mut out = Vec::new();
    for (at, turn) in turns.iter().enumerate() {
        let mut names = was.clone();
        for edit in turns[at + 1..].iter().flat_map(|later| rows(later, "edits")) {
            if do_of(&edit) != "rename" {
                continue;
            }
            let given = edit.get("names").and_then(Value::as_object).into_iter().flatten();
            let given: Names = given.map(|(old, new)| (old.clone(), py::text_of(new))).collect();
            for new in names.values_mut() {
                if let Some(newer) = given.get(new) {
                    *new = newer.clone();
                }
            }
            for (old, new) in given {
                names.entry(old).or_insert(new);
            }
        }
        names.retain(|old, new| !now.contains(old.as_str()) && now.contains(new.as_str()));
        let mut row = turn.clone();
        if !names.is_empty() {
            row.insert("edits".into(), renamed(rows(turn, "edits"), &names));
            if py::yes(turn, "message") {
                row.insert("message".into(), now_called(&py::said(turn, "message"), song).into());
            }
            if py::yes(turn, "versions") {
                let mut versions = rows(turn, "versions");
                for version in &mut versions {
                    let edits = renamed(rows(version, "edits"), &names);
                    version.insert("edits".into(), edits);
                }
                row.insert("versions".into(), json!(versions));
            }
        }
        out.push(row);
    }
    out
}

/// The tracks that an edit names, by "track", a list or a rule.
fn names_of(raw: &Edit, song: &Row) -> Result<Vec<String>, Wrong> {
    let with =
        |track: &Value| Row::from_iter([("do".to_owned(), raw["do"].clone()), ("track".to_owned(), track.clone())]);
    let each: Vec<Edit> = match raw.get("tracks") {
        Some(Value::Array(some)) => some.iter().map(with).collect(),
        _ => {
            let own = raw.iter().filter(|(name, _)| matches!(name.as_str(), "do" | "track" | "tracks"));
            vec![own.map(|(name, value)| (name.clone(), value.clone())).collect()]
        }
    };
    let mut out: Vec<String> = Vec::new();
    for part in &each {
        for one in spread_out(part, song)? {
            if !out.iter().any(|name| name == track_of(&one)) {
                out.push(track_of(&one).to_owned());
            }
        }
    }
    if out.is_empty() { Err(Wrong::new("\"tracks\" names no track")) } else { Ok(out) }
}

fn added(raw: &Edit, song: &Row) -> Result<Value, Wrong> {
    let raw_name =
        raw.get("name").or_else(|| raw.get("track")).and_then(Value::as_str).map(py::spaced).unwrap_or_default();
    if raw_name.is_empty() {
        return Err(Wrong::new("\"add_track\" needs a track \"name\""));
    }
    if raw_name.chars().any(|c| matches!(c, '/' | '=' | '@' | ':' | ';' | '"')) {
        return Err(Wrong::new(format!("track name {raw_name:?} cannot contain / = @ : ; or \"")));
    }
    if tracks(song).iter().any(|t| text(t, "name").eq_ignore_ascii_case(&raw_name)) {
        return Err(Wrong::never(format!("a track called {raw_name} is already in the song")));
    }
    let kind_raw = raw.get("kind").and_then(Value::as_str).unwrap_or("audio").trim().to_ascii_lowercase();
    let kind = match kind_raw.as_str() {
        "" | "audio" => "audio",
        "midi" => "midi",
        other => return Err(Wrong::new(format!("track kind must be \"audio\" or \"midi\", not {other:?}"))),
    };
    Ok(json!({"do": "add_track", "name": raw_name, "kind": kind}))
}

fn renamed(raw: &Edit, song: &Row) -> Result<Value, Wrong> {
    let names = raw.get("names").ok_or_else(|| Wrong::new(py::repr("names")))?;
    let names = names.as_object().ok_or_else(|| Wrong::new("\"names\" has no names"))?;
    let mut out = Row::new();
    for (old, new) in names {
        let new = new.as_str().ok_or_else(|| Wrong::new(format!("the new name of {old} is no text")))?;
        let one = Row::from_iter([("do".to_owned(), "rename".into()), ("track".to_owned(), old.as_str().into())]);
        out.insert(names_of(&one, song)?.remove(0), py::spaced(new).into());
    }
    out.retain(|old, new| new != old.as_str());
    let Some(first) = out.keys().next().cloned() else { return Err(Wrong::never("they are called so already")) };
    Ok(json!({"do": "rename", "track": first, "names": out}))
}

fn deleted(raw: &Edit, project: &Project, song: &Row) -> Result<Value, Wrong> {
    let empty = raw.get("empty") == Some(&Value::Bool(true)) && !py::yes(raw, "tracks") && !py::yes(raw, "track");
    let names: Vec<String> = if empty {
        let kept = edits::change(&mut project.clone(), "-empty").map_err(|why| {
            let why = why.to_string();
            Wrong::never(if why.contains("is empty") { "no track, bus or group is empty".into() } else { why })
        })?;
        serde_json::from_str(kept.strip_prefix("-tracks ").unwrap_or(&kept)).unwrap_or_default()
    } else {
        names_of(raw, song)?
    };
    let goes = with_all_in_them(project, &names);
    if project.tracks().iter().any(|t| text(t, "kind") == "main" && goes.iter().any(|name| name == text(t, "name"))) {
        return Err(Wrong::never("the master can't be deleted"));
    }
    let mut out = json!({
        "do": "delete", "track": names.first(), "tracks": names, "goes": goes, "notes": lost(song, &goes),
    });
    if empty {
        out["empty"] = true.into();
    }
    Ok(out)
}

fn grouped(raw: &Edit, song: &Row) -> Result<Value, Wrong> {
    let mut names = names_of(raw, song)?;
    let into = raw.get("into").ok_or_else(|| Wrong::new(py::repr("into")))?;
    if into.is_null() {
        return Ok(json!({"do": "group", "track": names[0], "tracks": names, "into": null}));
    }
    let into = py::spaced(&py::text_of(into));
    let row = tracks(song).iter().find(|t| text(t, "name").to_lowercase() == into.to_lowercase());
    if let Some(row) = row.filter(|row| text(row, "kind") != "group") {
        let name = text(row, "name");
        return Err(Wrong::new(format!("{name} is a track and no group. A new group needs a name that no track has")));
    }
    let into = row.map_or(into, |row| text(row, "name").to_owned());
    names.retain(|name| *name != into);
    let first = names.first().ok_or_else(|| Wrong::new("a group can't go into itself"))?;
    let mut out = json!({"do": "group", "track": first, "tracks": names, "into": into});
    if row.is_none() {
        out["new"] = true.into();
    }
    Ok(out)
}

fn with_all_in_them(project: &Project, names: &[String]) -> Vec<String> {
    let all = project.tracks();
    let named = |track: &&Value| names.iter().any(|name| name == text(track, "name"));
    let mut ids: HashSet<i64> = all.iter().filter(named).map(id).collect();
    loop {
        let inside = |track: &&Value| get(track, "group").as_i64().is_some_and(|group| ids.contains(&group));
        let more: Vec<i64> = all.iter().filter(inside).map(id).filter(|one| !ids.contains(one)).collect();
        if more.is_empty() {
            break;
        }
        ids.extend(more);
    }
    all.iter().filter(|track| ids.contains(&id(track))).map(|track| text(track, "name").to_owned()).collect()
}

/// What a person has to know of what goes: clips that are only muted, and plug-ins that no other track has.
fn lost(song: &Row, goes: &[String]) -> Vec<String> {
    let (gone, left): (Vec<&Value>, Vec<&Value>) =
        tracks(song).iter().partition(|t| goes.iter().any(|name| name == text(t, "name")));
    let quiet = gone.iter().filter(|t| truthy(get(t, "plays")) && !truthy(get(t, "heard")));
    let quiet: Vec<&str> = quiet.map(|t| text(t, "name")).collect();
    let mut out = Vec::new();
    if !quiet.is_empty() {
        let were = if quiet.len() == 1 { "it was" } else { "they were" };
        out.push(format!("{} had clips, and nobody heard them: {were} off.", some(&quiet)));
    }
    let left: HashSet<&str> = left.iter().flat_map(|t| list(t, "plugs")).filter_map(Value::as_str).collect();
    let mut only: Vec<String> = Vec::new();
    for t in gone {
        let mut seen = HashSet::new();
        for name in list(t, "plugs").iter().filter_map(Value::as_str) {
            if !left.contains(name) && seen.insert(name) {
                only.push(format!("{name} ({})", text(t, "name")));
            }
        }
    }
    if !only.is_empty() {
        out.push(format!("Plug-ins that no other track has: {}.", listed(&only)));
    }
    out
}

fn bars(spans: &[(i64, i64)]) -> String {
    let one = |(a, b): &(i64, i64)| if a == b { a.to_string() } else { format!("{a} to {b}") };
    let first: Vec<String> = spans.iter().take(3).map(one).collect();
    let many = first.len() > 1 || first.first().is_some_and(|one| one.contains("to"));
    let more = if spans.len() > 3 { " and more" } else { "" };
    format!("bar{} {}{more}", if many { "s" } else { "" }, ears::listed(&first))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn add_track_matches_validates_and_renders_lines() {
        let empty_song = json!({"bars": 16, "tracks": []}).as_object().cloned().unwrap();
        assert!(Tracks.wanted("Add kick track", &empty_song, &[]));
        assert!(Tracks.wanted("create a new midi bass track", &empty_song, &[]));

        let raw: Edit = json!({"do": "add_track", "name": "Kick"}).as_object().cloned().unwrap();
        let made = added(&raw, &empty_song).unwrap();
        assert_eq!(made, json!({"do": "add_track", "name": "Kick", "kind": "audio"}));
        let edit = made.as_object().cloned().unwrap();
        assert_eq!(Tracks.plain(&edit), "Added audio track Kick");

        let midi_raw: Edit = json!({"do": "add_track", "name": "Bass", "kind": "midi"}).as_object().cloned().unwrap();
        let midi_made = added(&midi_raw, &empty_song).unwrap();
        assert_eq!(midi_made, json!({"do": "add_track", "name": "Bass", "kind": "midi"}));

        let with_kick =
            json!({"bars": 16, "tracks": [{"name": "Kick", "kind": "audio"}]}).as_object().cloned().unwrap();
        assert!(added(&raw, &with_kick).is_err());

        let bad: Edit = json!({"do": "add_track", "name": "Kick/Sub"}).as_object().cloned().unwrap();
        assert!(added(&bad, &empty_song).is_err());
    }
}
