//! The third form of a model for `zpkt daw say`: one message in, several edits out.
//!
//! The first two forms read one sentence with one place in it. This one reads the message as it was typed, and answers
//! with every edit in order. Each edit says everything itself, its bars too:
//!
//! ```text
//! SONG:{"tracks":["Hats","Bass","Main"],"returns":[],"sections":{"Drop":[33,48]},"devices":{}}
//! "hats down 3 dB, and pull the bass out of the last 4 bars of the drop"
//! {"edits":[{"do":"level","track":"Hats","by":-3},{"do":"mute","track":"Bass","bars":[45,48]}]}
//! ```
//!
//! What the model says is held against the message ([`crate::message::Message`]). A track, a number, a side or a place
//! that the message does not say is refused. One such edit is turned down with its reason, and the others stay
//! ([`reading`]). The model may leave a part open itself: "ask" and "cannot" stand for that part alone.
//!
//! The checks are looser than for one sentence, because a message points back ("them", "the same bars") and works places
//! out ("the last 4 bars of the drop"). So they catch what is made up or swapped. They cannot tell every wrong meaning.

use std::collections::{HashMap, HashSet};

use serde_json::{Value, json};

use crate::adapters;
use crate::by_agent::does;
use crate::message::{HARD, Message, near, plainly, root_words, whole_song};
use crate::no::{self, No, cannot_yet, unclear};
use crate::orders::{self, Edit, edit as made_of, pair_of};
use crate::project::{self, Project, kind, named};
use crate::py::{self, Row};
use crate::rx;
use crate::rx::{Hit, Rx};
use crate::say::{self, Ask, Model};
use crate::say_daw::{forms, variant};
use crate::words::{self, Bars};

pub const FIRST: &str = "Write as JSON the edits this message asks for, in order. Copy its numbers. \
    If a part is unclear, ask. If zpkt has no edit for a part, say cannot.";

/// Each edit's fields in their order. "?" may be left out; "a|b" is one of the two.
const EDITS: [(&str, &str); 18] = [
    ("level", "track by|to bars?"),
    ("pan", "track side far? bars?"),
    ("send", "track return by|to bars?"),
    ("send_off", "track return bars?"),
    ("eq", "track band hz db?"),
    ("mute", "track bars?"),
    ("unmute", "track bars?"),
    ("cut", "track bars?"),
    ("fade", "track from? to bars"),
    ("fade_in", "track to? bars"),
    ("fade_out", "track bars"),
    ("fade_pan", "track from to bars"),
    ("move", "track goal bars"),
    ("copy", "track goal bars"),
    ("tempo", "by|to"),
    ("knob", "track device knob by|to bars?"),
    ("ask", "for part"),
    ("cannot", "part"),
];

fn fields(does: &str) -> Option<&'static str> {
    EDITS.iter().find(|(name, _)| *name == does).map(|(_, fields)| *fields)
}

/// The master, as a project calls it.
pub const MAIN: &str = "Main";
/// Edits in one answer: "everything except the kick" is one for each track.
const MOST: usize = 30;

/// Devices by their names, and the knobs of each.
pub type Devices = Vec<(String, Vec<String>)>;

/// What the model is told of a song, and what an answer may name.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Song {
    /// Main is the last one.
    pub tracks: Vec<String>,
    pub returns: Vec<String>,
    pub bars: i64,
    pub sections: Vec<(String, Bars)>,
    /// A track's devices, and the knobs of each.
    pub devices: Vec<(String, Devices)>,
}

impl Song {
    fn devices_of(&self, track: &str) -> &[(String, Vec<String>)] {
        self.devices.iter().find(|(name, _)| name == track).map_or(&[], |(_, held)| held.as_slice())
    }
}

/// A project knows neither its sections nor what the knobs of its plug-ins are called. Who knows them says so.
pub fn song_of(project: &Project) -> Song {
    let of = |fits: &dyn Fn(&str) -> bool| {
        project.tracks().iter().filter(|t| fits(kind(t))).map(|t| named(t).to_owned()).collect::<Vec<_>>()
    };
    let mut tracks = of(&|kind| !matches!(kind, "return" | "main"));
    tracks.extend(of(&|kind| kind == "main"));
    Song { tracks, returns: of(&|kind| kind == "return"), bars: words::bars_of(project), ..Song::default() }
}

/// The song as the model is told it: with a master only when the message speaks of it (`adapters::masters_name`).
pub fn shown(song: &Song, text: &str) -> Song {
    let mut tracks: Vec<String> = song.tracks.iter().filter(|name| *name != MAIN).cloned().collect();
    if tracks.len() < song.tracks.len()
        && let Some(master) = adapters::masters_name(text, tracks.iter().chain(&song.returns))
    {
        tracks.push(master.into());
    }
    Song { tracks, ..song.clone() }
}

fn told(song: &Song) -> String {
    let sections: Row = song.sections.iter().map(|(name, (a, b))| (name.clone(), json!([a, b]))).collect();
    let knobs =
        |held: &[(String, Vec<String>)]| held.iter().map(|(name, all)| (name.clone(), json!(all))).collect::<Row>();
    let devices: Row = song.devices.iter().map(|(track, held)| (track.clone(), knobs(held).into())).collect();
    let song = json!({"tracks": song.tracks, "returns": song.returns, "sections": sections, "devices": devices});
    format!("SONG:{}", py::compact(&song))
}

/// What the model reads. The words stay as they were typed. `song`: as it is `shown`.
pub fn messages(song: &Song, text: &str) -> Vec<(&'static str, String)> {
    vec![("system", format!("{FIRST}\n{}", told(song))), ("user", py::spaced(text))]
}

/// llama.cpp lets a field that may be left out come only after all the others. "from" stands before "to" in a fade, so a
/// model that wants to say it could not. Hence one form with it and one without.
fn last_what_may_go(form: &str) -> Vec<String> {
    let held: Vec<&str> = form.split(' ').collect();
    let needed = held.iter().rposition(|one| !one.ends_with('?')).unwrap_or(0);
    let Some(early) = held[..needed].iter().find(|one| one.ends_with('?')) else { return vec![form.to_owned()] };
    let with = form.replacen(early, early.trim_end_matches('?'), 1);
    let without: Vec<&str> = held.iter().filter(|one| one != &early).copied().collect();
    [with, without.join(" ")].iter().flat_map(|form| last_what_may_go(form)).collect()
}

/// The JSON schema of an answer: only these edits, and only names that this song has.
pub fn schema(song: &Song) -> Value {
    let everything: Vec<&String> = song.tracks.iter().chain(&song.returns).collect();
    let bands: Vec<&str> = orders::BANDS.iter().map(|(name, _)| *name).collect();
    let kind = |name: &str| match name {
        "track" => json!({"type": "string", "enum": everything}),
        "return" => json!({"type": "string", "enum": song.returns}),
        "goal" => json!({"type": "integer"}),
        "part" => json!({"type": "string"}),
        "bars" => json!({"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}),
        "side" => json!({"type": "string", "enum": ["left", "right", "center"]}),
        "band" => json!({"type": "string", "enum": bands}),
        "for" => json!({"type": "string", "enum": ["amount", "meaning"]}),
        _ => json!({"type": "number"}),
    };
    let mut variants = Vec::new();
    for (does, fields) in EDITS {
        if song.returns.is_empty() && fields.split(' ').any(|field| field == "return") {
            continue;
        }
        for form in forms(fields).iter().flat_map(|form| last_what_may_go(form)) {
            if does != "knob" {
                variants.push(variant(does, &form, kind));
                continue;
            }
            for (track, held) in &song.devices {
                for (device, knobs) in held.iter().filter(|(_, knobs)| !knobs.is_empty()) {
                    variants.push(variant(does, &form, |name| match name {
                        "track" => json!({"const": track}),
                        "device" => json!({"const": device}),
                        "knob" => json!({"type": "string", "enum": knobs}),
                        name => kind(name),
                    }));
                }
            }
        }
    }
    json!({
        "type": "object",
        "properties": {"edits": {"type": "array", "maxItems": MOST, "items": {"anyOf": variants}}},
        "required": ["edits"],
        "additionalProperties": false,
    })
}

// ---- an edit, held against the message --------------------------------------------------------------------------------

fn text_in<'a>(edit: &'a Edit, name: &str) -> &'a str {
    edit.get(name).and_then(Value::as_str).unwrap_or("")
}

fn number(edit: &Edit, name: &str) -> Option<f64> {
    edit.get(name).and_then(py::num)
}

/// The change or the new value, and whether it is a change.
fn size_of(edit: &Edit) -> (f64, bool) {
    match number(edit, "by") {
        Some(by) => (by, true),
        None => (number(edit, "to").unwrap_or(0.0), false),
    }
}

/// The edit with its fields as they should be.
fn shaped(given: &Value, song: &Song) -> Result<Edit, No> {
    let known = given.as_object().map(|edit| (edit, does(edit)));
    let Some((given, what, fields)) = known.and_then(|(edit, what)| Some((edit, what, fields(what)?))) else {
        return unclear("the model gave an edit that zpkt doesn't know");
    };
    let names: Vec<&str> = fields.split(' ').flat_map(|one| one.trim_end_matches('?').split('|')).collect();
    if let Some(extra) = given.keys().filter(|name| *name != "do" && !names.contains(&name.as_str())).min() {
        return unclear(format!("a {what} has no {}", py::repr(extra)));
    }
    if fields.contains("by|to") && given.contains_key("by") == given.contains_key("to") {
        return unclear("one of a change and a new value is needed");
    }
    for one in fields.split(' ').filter(|one| !one.contains('|') && !one.ends_with('?')) {
        if !given.contains_key(one) {
            return unclear(if one == "bars" {
                "over which bars?".to_owned()
            } else {
                format!("a {what} needs {}", py::repr(one))
            });
        }
    }
    let mut out = made_of(json!({"do": what}));
    for (name, value) in given.iter().filter(|(name, _)| *name != "do") {
        let value = match name.as_str() {
            "bars" => {
                let Some(bars) = pair_of(value) else { return unclear("the bars go from a first to a last one") };
                let needed = matches!(what, "cut" | "move" | "copy") || what.starts_with("fade");
                if bars == (1, song.bars) && !needed {
                    continue;
                }
                value.clone()
            }
            "by" | "to" | "from" | "far" | "hz" | "db" | "goal" => match py::num(value) {
                Some(n) => py::whole(n),
                None => return unclear(format!("{} needs a number", py::repr(name))),
            },
            _ => py::text_of(value).into(),
        };
        out.insert(name.clone(), value);
    }
    let there = |name: &str, all: &[&Vec<String>]| {
        !out.contains_key(name) || all.iter().any(|all| all.iter().any(|one| one == text_in(&out, name)))
    };
    if !there("track", &[&song.tracks, &song.returns]) {
        return unclear(format!("this song has no track {}", py::repr(text_in(&out, "track"))));
    }
    if !there("return", &[&song.returns]) {
        return unclear(format!("this song has no return {}", py::repr(text_in(&out, "return"))));
    }
    Ok(out)
}

/// The edit, complete (with its units), if the message backs it up. Else what the message doesn't say.
fn held(message: &Message, edit: &Edit, together: &HashSet<String>, beside: &[Bars]) -> Result<Edit, No> {
    let (what, track, mut out) = (does(edit), text_in(edit, "track"), edit.clone());
    let (size, by) = size_of(edit);
    if what == "tempo" {
        message.number("tempo", size, "", Some(by))?;
        return Ok(out);
    }
    if what == "knob" {
        knob_named(message, edit, together)?;
    } else {
        message.names(track, together)?;
    }
    if edit.contains_key("return") {
        let back = text_in(edit, "return").to_owned();
        let said: Vec<_> = message.hits.iter().filter(|hit| hit.names.contains(&back)).collect();
        let only = message.song.returns.len() == 1 && rx!(r"(?i)\b(?:sends?|wet\w*|return)\b").has(&message.text);
        if said.is_empty() && !only {
            return unclear(format!("the message doesn't name {back}"));
        }
        if !said.is_empty() && said.iter().all(|hit| hit.names.len() > 1) {
            return unclear(format!("which one: {}?", said[0].names.join(", ")));
        }
    }
    if let Some(bars) = edit.get("bars").and_then(pair_of) {
        message.bars(bars, beside)?;
    }
    if let Some(goal) = number(edit, "goal") {
        message.goal(goal as i64)?;
    }
    match what {
        "level" | "send" | "knob" => {
            let n = message.number(what, size, track, Some(by))?;
            if what == "send" {
                out.insert("unit".into(), if n.unit == "%" { "%" } else { "db" }.into());
                if by && n.unit == "%" {
                    return cannot_yet("a send changes by dB");
                }
            }
        }
        "pan" => {
            let side = text_in(edit, "side");
            let far = match number(edit, "far").filter(|far| *far != 0.0 && side != "center") {
                Some(far) => Some((far, message.number("pan", far, track, None)?)),
                None => None,
            };
            if side == "center" {
                out.shift_remove("far");
            } else if far.is_none() && !HARD.has(&message.text) {
                return unclear("how far to the side?");
            }
            message.side(side, far.map(|(_, n)| n.value), track)?;
            if let Some((far, n)) = far {
                out.insert("far".into(), py::whole(far.abs()));
                let share = n.unit == "%" || n.value > 1.0;
                if share {
                    out.insert("unit".into(), "%".into());
                }
                if n.value > if share { 100.0 } else { 1.0 } {
                    return unclear("a pan goes to 100% at most");
                }
            }
        }
        "eq" => eq(message, edit)?,
        "fade" | "fade_in" | "fade_pan" => {
            let pans = what == "fade_pan";
            for name in ["from", "to"] {
                let Some(value) = number(edit, name).filter(|value| !(pans && *value == 0.0)) else { continue };
                let n = message.number(if pans { "pan" } else { "level" }, value, track, None)?;
                if pans {
                    if n.unit == "%" || n.value > 1.0 {
                        out.insert("unit".into(), "%".into());
                    }
                    continue;
                }
                adapters::right_end(&message.text, name, value)?;
                if value != 0.0 && (value < 0.0) != (n.sign < 0) {
                    return unclear(format!("is that {0} or -{0}?", py::g(n.value)));
                }
            }
        }
        "unmute" if !rx!(r"(?i)\b(?:unmute\w*|back|return\w*|again|on|bring|open)\b").has(&message.text) => {
            return unclear(format!("the message doesn't say that {track} comes back"));
        }
        "mute" | "cut" if message.plays_alone(track) => return unclear(format!("{track} is what stays")),
        "mute" | "cut" if !crate::message::silences().has(&message.text) => {
            return unclear(format!("the message doesn't say that {track} goes"));
        }
        _ => {}
    }
    Ok(out)
}

fn eq(message: &Message, edit: &Edit) -> Result<(), No> {
    let band = text_in(edit, "band");
    let said = |band: &str| orders::speaks_of(band, &message.text) == Some(true);
    let other = match band {
        "hp" => Some("lp"),
        "lp" => Some("hp"),
        _ => None,
    };
    if other.is_some_and(said) && !said(band) {
        return unclear("a high-pass or a low-pass?");
    }
    let hz = number(edit, "hz").unwrap_or(0.0);
    let at = message.number("hz", hz, "", None)?.begin;
    let split = crate::words::split();
    let around = [split.after(&message.text[..at]), split.before(&message.text[at..])].concat();
    if band == "bell" && rx!(r"(?i)\bshel(?:f|v)").has(&around) {
        return unclear("a shelf, or a bell?");
    }
    let db = number(edit, "db");
    if other.is_some() == db.is_some() {
        return unclear(if db.is_none() {
            format!("by how much at {} Hz?", py::g(hz))
        } else {
            "a filter has no dB".into()
        });
    }
    if let Some(db) = db {
        message.number("gain", db, "", Some(true))?;
    }
    Ok(())
}

/// What people call a knob, whatever the device calls it.
const KNOBS: [&[&str]; 7] = [
    &["cutoff", "frequency", "freq", "filter"],
    &["mix", "wet", "dry", "amount", "blend"],
    &["decay", "time", "length", "tail"],
    &["resonance", "reso", "res", "q"],
    &["rate", "speed"],
    &["depth", "amount", "intensity"],
    &["drive", "gain", "saturation"],
];

fn knob_named(message: &Message, edit: &Edit, together: &HashSet<String>) -> Result<(), No> {
    let (track, device, knob) = (text_in(edit, "track"), text_in(edit, "device"), text_in(edit, "knob"));
    let held_by = message.song.devices_of(track);
    let has = |knobs: &[String]| knobs.iter().any(|one| one == knob);
    if !held_by.iter().any(|(name, knobs)| name == device && has(knobs)) {
        return unclear(format!("{track} has no {device} with a knob {}", py::repr(knob)));
    }
    let told = root_words(&message.text);
    let named = |name: &str| {
        let short = name.chars().count() < 3;
        let pieces: Vec<String> = words::parts(name).into_iter().filter(|p| p.chars().count() > 1 || short).collect();
        let called = pieces.iter().any(|p| {
            KNOBS
                .iter()
                .filter(|family| family.contains(&p.as_str()))
                .any(|family| family.iter().any(|w| told.contains(*w)))
        });
        called || pieces.iter().any(|p| told.iter().any(|w| near(p, w) >= 0.8))
    };
    if !named(knob) {
        return unclear(format!("the message doesn't name the knob {knob}"));
    }
    let twice: Vec<&str> = held_by.iter().filter(|(_, knobs)| has(knobs)).map(|(name, _)| name.as_str()).collect();
    if twice.len() > 1 && !named(device) {
        return unclear(format!("the {knob} of which one: {}?", twice.join(", ")));
    }
    let with_it = message.song.devices.iter().filter(|(_, held)| held.iter().any(|(name, _)| name == device));
    let only_here = with_it.map(|(name, _)| name.as_str()).eq([track]);
    if !only_here || !named(device) {
        message.names(track, together)?;
    }
    Ok(())
}

/// What an edit changes. Two edits of the same thing in the same bars can't both be meant.
fn target(edit: &Edit) -> Vec<String> {
    let what = match does(edit) {
        "unmute" => "mute",
        "send_off" => "send",
        other => other,
    };
    let of = |name: &&str| edit.get(*name).map(py::text_of).unwrap_or_default();
    let names = ["track", "return", "band", "hz", "device", "knob", "goal", "bars"];
    [what.to_owned()].into_iter().chain(names.iter().map(of)).collect()
}

/// One edit of an answer: the edit lines it stands for, or why there are none.
#[derive(Clone, Debug)]
pub struct Made {
    pub edit: Edit,
    pub lines: Vec<String>,
    pub why: String,
}

#[derive(Clone, Debug)]
pub struct Reading {
    pub made: Vec<Made>,
    /// The parts that the model left open, as questions.
    pub open: Vec<String>,
}

impl Reading {
    pub fn lines(&self) -> Vec<String> {
        self.made.iter().flat_map(|one| one.lines.iter().cloned()).collect()
    }
}

fn answered(answer: &str) -> Result<Vec<Value>, No> {
    let given = serde_json::from_str(answer).ok().and_then(|given: Value| given.get("edits")?.as_array().cloned());
    given.ok_or_else(|| No::Unclear("the model gave no answer that can be read. Say it in other words".into()))
}

/// The answer with what this model gets wrong again and again put right (`adapters`). Nothing is refused here.
fn adapted(message: &Message, mut given: Vec<Value>) -> Vec<Value> {
    let song = message.song;
    let has_main = song.tracks.iter().any(|name| name == MAIN);
    let master = shown(song, &message.asked).tracks.pop().filter(|_| has_main);
    for edit in given.iter_mut().filter_map(Value::as_object_mut) {
        if let Some(track) = edit.get("track").and_then(Value::as_str)
            && master.as_deref() == Some(track)
            && !song.tracks.iter().any(|name| name == track)
        {
            edit.insert("track".into(), MAIN.into());
        }
        if let (what @ ("mute" | "cut"), Some(track)) = (does(edit), edit.get("track").and_then(Value::as_str)) {
            let what = adapters::mute_or_cut_beside(&message.clause_of(track), what).to_owned();
            edit.insert("do".into(), what.into());
        }
    }
    given
}

/// An edit without its track: the tracks that get the same edit have the same one.
fn but_for_the_track(edit: &Row) -> String {
    let mut rest: Vec<(&String, &Value)> = edit.iter().filter(|(name, _)| *name != "track").collect();
    rest.sort_by_key(|(name, _)| *name);
    py::dumps(&json!(rest))
}

/// The model's answer, held against the message. No edit lines yet: this needs no project.
pub fn checked(song: &Song, asked: &str, answer: &str) -> Result<Reading, No> {
    let mut message = Message::new(song, asked);
    let (mut made, mut open) = (Vec::<Made>::new(), Vec::new());
    let given = adapted(&message, answered(answer)?);
    let mut together: HashMap<String, HashSet<String>> = HashMap::new();
    for one in given.iter().filter_map(Value::as_object) {
        if let Some(track) = one.get("track").and_then(Value::as_str) {
            together.entry(but_for_the_track(one)).or_default().insert(track.to_owned());
        }
    }
    let (nobody, beside) = (HashSet::new(), firm(&message, &given));
    for one in &given {
        let same = one.as_object().and_then(|one| together.get(&but_for_the_track(one))).unwrap_or(&nobody);
        let kept = shaped(one, song).and_then(|edit| {
            if matches!(does(&edit), "ask" | "cannot") {
                open.push(question(&message, &edit));
                return Ok(None);
            }
            held(&message, &edit, same, &beside).map(Some)
        });
        match kept {
            Ok(None) => {}
            Ok(Some(edit)) => made.push(Made { edit, lines: Vec::new(), why: String::new() }),
            Err(why) => {
                let edit = one.as_object().cloned().unwrap_or_else(|| made_of(json!({"do": py::text_of(one)})));
                made.push(Made { edit, lines: Vec::new(), why: why.to_string() });
            }
        }
    }
    let open_parts: Vec<String> = given.iter().filter_map(|one| Some(py::text_of(one.get("part")?))).collect();
    by_place(&mut message, &mut made, &open_parts);
    let targets: Vec<Vec<String>> = made.iter().map(|one| target(&one.edit)).collect();
    for (one, own) in made.iter_mut().zip(&targets) {
        if one.why.is_empty() && targets.iter().filter(|other| *other == own).count() > 1 {
            one.why = "two edits change the same thing".into();
        }
    }
    Ok(Reading { made, open })
}

/// The places of an answer that the message says by itself, and where a copy or a move goes.
fn firm(message: &Message, given: &[Value]) -> Vec<Bars> {
    let mut out = Vec::new();
    for edit in given.iter().filter_map(|one| shaped(one, message.song).ok()) {
        let Some((first, last)) = edit.get("bars").and_then(pair_of) else { continue };
        if message.bars((first, last), &[]).is_err() {
            continue;
        }
        out.push((first, last));
        let goal = number(&edit, "goal").filter(|goal| message.goal(*goal as i64).is_ok() && goal.fract() == 0.0);
        out.extend(goal.map(|goal| (goal as i64, goal as i64 + last - first)));
    }
    out
}

/// Where the message names a place and an edit has none, the edit would change the whole song. Not where the place is said
/// of a part that stays open: "add a tuba in the chorus, and the kick up 1".
fn by_place(message: &mut Message, made: &mut [Made], open_parts: &[String]) {
    let low = message.text.to_lowercase();
    for part in open_parts.iter().map(|part| plainly(part).to_lowercase()) {
        if let Some(at) = low.find(&part) {
            message.spots.retain(|spot| !(at..at + part.len()).contains(&spot.start));
        }
    }
    for (first, last) in made.iter().filter(|one| one.why.is_empty()).filter_map(|one| pair_of(one.edit.get("bars")?)) {
        // "for 19 and 20"
        let both = Rx::new(format!(r"\b{first}\s*(?:-|to|and|through|thru|till|until)\s*{last}\b"));
        message.spots.extend(both.all(&message.text).iter().map(Hit::range));
    }
    let some = made.iter().any(|one| one.edit.contains_key("bars"));
    let everywhere =
        !message.spots.is_empty() && (!(some || whole_song().has(&message.text)) || message.opens_with_a_place());
    for k in 0..made.len() {
        let (before, one) = made.split_at_mut(k);
        let one = &mut one[0];
        let can = fields(does(&one.edit)).is_some_and(|fields| fields.split(' ').any(|field| field == "bars?"));
        if !can || !one.why.is_empty() || one.edit.contains_key("bars") {
            continue;
        }
        if everywhere || message.said_in_a_place(&one.edit) {
            one.why = "the message names a place, and this edit would change the whole song".into();
        } else if does(&one.edit) != "knob" && !whole_song().has(&message.text) {
            // "copy it to bar 63, then pull that copy down 4 dB"
            let same = before.iter().map(|other| &other.edit).filter(|edit| edit.get("track") == one.edit.get("track"));
            let same: Vec<&str> = same.map(does).collect();
            if same.iter().any(|what| ["move", "copy"].contains(what)) {
                one.why = format!("only where the {} is, or the whole song?", same[same.len() - 1]);
            }
        }
    }
}

fn question(message: &Message, edit: &Edit) -> String {
    let part = py::spaced(text_in(edit, "part"));
    let there = py::spaced(&message.asked).to_lowercase().contains(&part.to_lowercase());
    let quoted = if !part.is_empty() && there { format!(": “{part}”") } else { String::new() };
    let what = match (does(edit), text_in(edit, "for")) {
        ("cannot", _) => "zpkt daw can't do this yet",
        (_, "amount") => "by how much?",
        _ => "what is meant?",
    };
    format!("{what}{quoted}")
}

// ---- the edit lines -------------------------------------------------------------------------------------------------

/// "ValhallaSupermassive (vst2)" to {"Mix": 0}: the number of each knob.
pub type Knobs = HashMap<String, HashMap<String, u32>>;

/// The parameters of plug-ins that were tried with an envelope (`zpkt.daw.host.PARAMS`).
fn tried(plugin: &str) -> &'static [u32] {
    match plugin {
        "ValhallaSupermassive (vst2)" => &[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13],
        "ValhallaSupermassive (vst3)" => &[48, 49, 51, 52, 54, 55, 56, 57, 1567, 1568, 1569, 1570],
        "kHs Transient Shaper (vst3)" => &[0, 1, 2, 3],
        "SSL Native FlexVerb (vst2)" => &[0, 1, 4, 5, 7, 8, 9, 10, 12, 13, 14, 15, 26, 29, 33, 37, 42],
        "Decapitator (vst2)" => &[2],
        _ => &[],
    }
}

/// A knob's new value as an edit line: an envelope of one point.
fn knob_line(project: &Project, edit: &Edit, knobs: &Knobs) -> Result<String, No> {
    let (track, device, knob) = (text_in(edit, "track"), text_in(edit, "device"), text_in(edit, "knob"));
    let devices = project.track(track)?["devices"].as_array().cloned().unwrap_or_default();
    let Some(found) = devices.iter().find(|d| named(d) == device) else {
        return no::project(format!("{track} has no device {}", py::repr(device)));
    };
    let (name, told) = (format!("{device} ({})", kind(found)), py::repr(knob));
    let Some(number) = knobs.get(&name).and_then(|knobs| knobs.get(knob)) else {
        return cannot_yet(format!("zpkt daw doesn't know which parameter of {name} is {told}"));
    };
    if !tried(&name).contains(number) {
        return cannot_yet(format!("zpkt daw can't move {told} of {name} yet: it was never tried"));
    }
    let Some(to) = self::number(edit, "to").filter(|_| !edit.contains_key("bars")) else {
        return cannot_yet(format!(
            "zpkt daw doesn't know where {told} stands now. Say its new value, for the whole song"
        ));
    };
    if !(0.0..=100.0).contains(&to) {
        return unclear("a knob goes from 0 to 100%");
    }
    Ok(format!("{track}/{device}.param{number}@ 0:{}", py::g(to / 100.0)))
}

fn lines_of(now: &Project, edit: &Edit, song: &Song, knobs: &Knobs) -> Result<Vec<String>, No> {
    match does(edit) {
        "tempo" => return cannot_yet("zpkt daw cannot change a song's tempo yet"),
        "knob" => return Ok(vec![knob_line(now, edit, knobs)?]),
        _ => {}
    }
    let mut edit = edit.clone();
    if does(&edit) == "cut" && !edit.contains_key("bars") {
        // Clips are cut from a bar to a bar, so without bars it is a cut of the whole song.
        edit.insert("bars".into(), json!([1, song.bars]));
    }
    say::lines(now, &[orders::step_of(&edit)?])
}

/// `checked`, and each edit as lines of zpkt daw, one after the other: "copy it, then mute the first one".
pub fn reading(project: &Project, song: &Song, asked: &str, answer: &str, knobs: &Knobs) -> Result<Reading, No> {
    let (mut out, mut now) = (checked(song, asked, answer)?, project.clone());
    for one in out.made.iter_mut().filter(|one| one.why.is_empty()) {
        let made = lines_of(&now, &one.edit, song, knobs).and_then(|made| {
            if made.iter().any(|line| line.contains(';')) {
                return cannot_yet("a track with ';' in its name cannot be edited this way");
            }
            // A new EQ changes no fader, and it needs the song's folder.
            if does(&one.edit) == "eq" {
                Ok((made, None))
            } else {
                project::apply(&now, &made).map(|next| (made, Some(next)))
            }
        });
        match made {
            Ok((lines, next)) => {
                one.lines = lines;
                now = next.unwrap_or(now);
            }
            Err(why) => one.why = why.to_string(),
        }
    }
    Ok(out)
}

pub fn understood(project: &Project, asked: &str, model: Model) -> Result<Reading, No> {
    understood_as(project, &song_of(project), asked, model)
}

/// The same where somebody knows more of the song than the project says.
pub fn understood_as(project: &Project, song: &Song, asked: &str, model: Model) -> Result<Reading, No> {
    let seen = shown(song, asked);
    let answer = model(&Ask::Messages(messages(&seen, asked)), &schema(&seen))?;
    reading(project, song, asked, &answer, &Knobs::new())
}

/// The lines, when all of the message was understood. For callers that can show no part of it.
pub fn or_nothing(got: &Reading) -> Result<Vec<String>, No> {
    let refused = got.made.iter().filter(|one| !one.why.is_empty());
    let whys: Vec<String> =
        refused.map(|one| format!("{}: {}", as_said(&one.edit), one.why)).chain(got.open.iter().cloned()).collect();
    if !whys.is_empty() {
        return unclear(whys.join("; "));
    }
    let lines = got.lines();
    if lines.is_empty() { unclear("the model found no edit in this") } else { Ok(lines) }
}

/// An edit as a person would say it, also one that is broken: then it is only named.
pub fn as_said(edit: &Edit) -> String {
    let what = does(edit);
    let broken = || edit.get("do").map_or_else(|| "an edit".to_owned(), py::text_of);
    let all_there = fields(what).is_some_and(|fields| {
        let there = |one: &str| one.split('|').any(|name| edit.contains_key(name));
        let numbers = ["by", "to", "from", "far", "hz", "db"];
        fields.split(' ').all(|one| one.ends_with('?') || matches!(one, "bars" | "for" | "part") || there(one))
            && edit.iter().all(|(name, value)| !numbers.contains(&name.as_str()) || value.is_number())
            && edit.get("bars").is_none_or(|bars| !py::truthy(bars) || bars.as_array().is_some_and(|b| b.len() == 2))
    });
    if !all_there {
        return broken();
    }
    if what == "knob" {
        let (size, by) = size_of(edit);
        let told = py::g(size.abs());
        let size = match (by, size > 0.0) {
            (true, true) => format!("{told}% up"),
            (true, false) => format!("{told}% down"),
            _ => format!("at {}%", py::g(size)),
        };
        return format!("{} {} {} {size}", text_in(edit, "track"), text_in(edit, "device"), text_in(edit, "knob"));
    }
    orders::plain(edit)
}
