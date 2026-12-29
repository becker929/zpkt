//! An order in whole: every edit that it asks for, one by one, each complete in itself.
//!
//! The model for `zpkt daw say` reads one sentence with one place in it, and a person does not write that way: "Drop the
//! hats 3 dB and the clap needs to go in bars 9 to 16. Then pan them left a bit." So this module takes a message apart
//! into the pieces that the model can read ([`taken`]), and lists what each piece can mean ([`readings`]). What it finds
//! is a list of edits. An edit here says everything itself, its bars too:
//!
//! ```text
//! {"do": "level", "track": "Hats", "by": -3, "bars": [17, 24]}
//! ```
//!
//! The model's own answers do not ([`crate::say_daw`]): they leave the bars to the sentence. [`explicit`] turns one into
//! the other, [`lines`] gives the edit lines of zpkt daw, and [`plain`] says an edit as a person would. Edits that only
//! an agent can make are there too ([`crate::by_agent`]). Two kinds are only kept, not understood: `line`, an edit line
//! that has no plain form, and `other`, a person's words that zpkt cannot read.

use std::collections::{BTreeSet, HashSet};
use std::sync::LazyLock;

use serde_json::{Value, json};

use crate::adapters;
use crate::by_agent::{self, does, place_of, unit_of};
use crate::no::{No, cannot_yet, project as wrong};
use crate::project::{self, MAIN_ID, Project, kind, named};
use crate::py::{self, Row, whole};
use crate::rx;
use crate::rx::Rx;
use crate::say::{self, PANS, Step};
use crate::say_daw;
use crate::words::{self, BAR, Bars, Said, once};

/// An edit: what it does under "do", and what that needs.
pub type Edit = Row;

/// An edit written out: `edit(json!({...}))`.
pub fn edit(of: Value) -> Edit {
    match of {
        Value::Object(row) => row,
        _ => Row::new(),
    }
}

fn with(mut edit: Edit, more: Value) -> Edit {
    edit.extend(self::edit(more));
    edit
}

fn number(edit: &Edit, name: &str) -> Option<f64> {
    edit.get(name).and_then(py::num)
}

fn text<'a>(edit: &'a Edit, name: &str) -> &'a str {
    edit.get(name).and_then(Value::as_str).unwrap_or("")
}

// ---- the song an order was said about -------------------------------------------------------------------------------

pub fn tracks_of(mix: &Row) -> &[Value] {
    mix.get("tracks").and_then(Value::as_array).map_or(&[], Vec::as_slice)
}

pub fn is_stand_in(mix: &Row) -> bool {
    py::yes(mix, "stand_in")
}

fn bars_in(mix: &Row) -> i64 {
    mix.get("bars").and_then(Value::as_f64).unwrap_or(0.0) as i64
}

/// A project with this mix (`say::mix_of`) and a clip on each track over the whole song: enough to try edits on.
pub fn song_of(mix: &Row) -> Project {
    let gain = |level: Option<&Value>| level.and_then(py::num).map_or(0.0, |db| zpkt_dsp::pow(10.0, db / 20.0));
    let shown = tracks_of(mix);
    let names = shown.iter().filter(|t| kind(t) == "return").count();
    let end = bars_in(mix) as f64 * BAR;
    let tracks: Vec<Value> = shown
        .iter()
        .zip(1..)
        .map(|(t, n)| {
            let kind = kind(t);
            let mut sends: Vec<f64> =
                t.get("sends").and_then(Value::as_array).into_iter().flatten().map(|db| gain(Some(db))).collect();
            sends.resize(names, 0.0);
            if matches!(kind, "main" | "return") {
                sends.clear();
            }
            let clip = json!({
                "kind": "midi", "name": t["name"], "start": 0.0, "end": end, "loop_start": 0.0, "loop_end": end,
                "start_rel": 0.0, "loop_on": false, "notes": [],
            });
            json!({
                "id": if kind == "main" { MAIN_ID } else { n }, "name": t["name"], "kind": kind, "group": -1, "out": "main",
                "volume": gain(t.get("db")), "pan": t["pan"], "on": true, "xml": "", "flags": [], "devices": [],
                "sends": sends, "clips": if matches!(kind, "audio" | "midi") { vec![clip] } else { vec![] },
            })
        })
        .collect();
    let data = json!({"version": 1, "name": "", "tempo": mix["tempo"], "tracks": tracks, "source": {}});
    let home = crate::home().unwrap_or_default();
    Project { dir: home.join("examples/song"), data } // the folder is only for what a new EQ writes
}

/// A mix with the sounds that the words name, for an order whose song is not known, and `more` tracks, which are real
/// ones: "the hats" are then the one track of these with hats in its name. The model reads only those names of a song, so
/// the example is as good. What it cannot show is how loud they were.
pub fn stand_in(text: &str, more: impl IntoIterator<Item = String>) -> Row {
    // "hat" and "hats" are one track.
    let one_each = |names: Vec<String>| {
        let mut seen = HashSet::new();
        names.into_iter().filter(|name| seen.insert(words::parts(name).concat())).collect::<Vec<_>>()
    };
    let sounds = rx!(
        r"(?i)\b(?:kicks?|(?:hi-?)?hats?|claps?|snares?|rides?|crash(?:es)?|cymbals?|percs?|percussion|toms?|rumble|bass(?:line)?|sub|leads?|pads?|synths?|arps?|acid|vocals?|vox|risers?|stabs?|drums?|melody|chords?|plucks?|fx)\b"
    );
    let effects = rx!(r"(?i)\b(?:reverb|delay|echo)\b");
    let real: Vec<String> = one_each(more.into_iter().collect()).into_iter().filter(|name| name != "Main").collect();
    let known = |name: &String| words::find(name, &real).iter().any(|found| found.names.len() == 1);
    let said = sounds.words(text).into_iter().map(py::capitalized).filter(|name| !known(name));
    let all = one_each(real.iter().cloned().chain(said).collect());
    let back = one_each(effects.words(text).into_iter().map(py::capitalized).collect());
    let sends = vec![-24.0; back.len()];
    let mut tracks: Vec<Value> = all
        .iter()
        .filter(|name| !back.contains(name) && *name != "Main")
        .map(|name| json!({"name": name, "kind": "midi", "db": -6.0, "pan": 0.0, "sends": sends}))
        .collect();
    tracks.extend(back.iter().map(|name| json!({"name": name, "kind": "return", "db": 0.0, "pan": 0.0, "sends": []})));
    tracks.push(json!({"name": "Main", "kind": "main", "db": 0.0, "pan": 0.0, "sends": []}));
    edit(json!({"tempo": 130.0, "bars": 256, "tracks": tracks, "stand_in": true}))
}

// ---- what the words can mean ----------------------------------------------------------------------------------------

/// Do the words speak for this edit, or for this kind of EQ? None: no words of their own.
pub fn speaks_of(kind: &str, text: &str) -> Option<bool> {
    let rule = match kind {
        "mute" => rx!(
            r"(?i)\b(?:muted?|silen\w+|kill|off|no|without|(?<!poking )(?<!sticking )(?<!standing )(?<!stands )(?<!sticks )out|lose|rid|gone|(?:to|should|must|can) go)\b"
        ),
        "unmute" => rx!(r"(?i)\b(?:unmute|back (?:in|on))\b"),
        "cut" => rx!(r"(?i)\b(?:cut|remove|take|delete)\b"),
        "move" => rx!(r"(?i)\bmove\b"),
        "copy" => rx!(r"(?i)\b(?:copy|repeat|duplicate)\b"),
        "fade" => rx!(r"(?i)\b(?:fade|slowly|gradual\w*|automate|ramp|sweep|glide|from [-\d])"),
        "fade_in" => rx!(r"(?i)\bfade\b.*\bin\b(?!\s+bars?\b)"),
        "fade_out" => rx!(r"(?i)\bfade\b.*\b(?:out|silence)\b"),
        "send_off" => rx!(r"(?i)\b(?:no|off|remove|without)\b"),
        "fade_pan" => rx!(r"(?i)\bpan\w*\b"),
        "hp" => rx!(r"(?i)\b(?:high-? ?pass|hpf?|below|under|roll off)\b"),
        "lp" => rx!(r"(?i)\b(?:low-? ?pass|lpf?|above|over)\b"),
        "ls" => rx!(r"(?i)\blow shelf\b"),
        "hs" => rx!(r"(?i)\bhigh shelf\b"),
        _ => return None,
    };
    Some(rule.has(text))
}

/// Combinations of edits for one sentence.
const MOST_TRIED: usize = 6000;

/// Every single edit of this track that the sentence's numbers and bars allow, right or not.
fn alone(said: &Said, track: &str) -> Vec<Edit> {
    let unique = |all: Vec<f64>| {
        let mut out = Vec::<f64>::new();
        all.into_iter().for_each(|v| {
            if !out.contains(&v) {
                out.push(v)
            }
        });
        out
    };
    let of = |fits: &dyn Fn(&words::Number) -> bool| {
        said.numbers.iter().filter(|n| fits(n)).map(|n| n.value).collect::<Vec<f64>>()
    };
    let values = unique(of(&|n| !matches!(n.unit.as_str(), "bpm" | "bars" | "beats")));
    let levels = of(&|n| n.unit == "db" || (n.unit.is_empty() && n.value <= 40.0));
    let db = of(&|n| n.unit == "db");
    // "high-pass the pad at 200"
    let passes = ["hp", "lp"].iter().any(|band| speaks_of(band, &said.text) == Some(true));
    let hz = unique(of(&|n| n.unit == "hz" || (passes && n.unit.is_empty() && n.value >= 20.0)));
    let (own, mut out) = (edit(json!({"do": "", "track": track})), Vec::new());
    let mut add = |what: &str, more: Value| {
        let mut one = with(own.clone(), more);
        one.insert("do".into(), what.into());
        out.push(one);
    };
    let one = |name: &str, x: f64| Value::Object(Row::from_iter([(name.to_owned(), whole(x))]));
    for &v in &values {
        if levels.contains(&v) {
            for by in ["by", "to"] {
                [-v, v].into_iter().for_each(|x| add("level", one(by, x)));
            }
        }
        ["left", "right"].into_iter().for_each(|side| add("pan", json!({"side": side, "far": whole(v)})));
        for name in &said.returns {
            let into = |by: &str, x: f64| Value::Object(with(edit(json!({"return": name})), one(by, x)));
            if db.contains(&v) {
                for by in ["by", "to"] {
                    [-v, v].into_iter().for_each(|x| add("send", into(by, x)));
                }
            } else {
                add("send", into("to", v));
            }
        }
    }
    for &f in &hz {
        ["hp", "lp"].into_iter().for_each(|band| add("eq", json!({"band": band, "hz": whole(f)})));
        for band in ["bell", "ls", "hs"] {
            for v in values.iter().filter(|v| **v != f) {
                [-v, *v].into_iter().for_each(|x| add("eq", json!({"band": band, "hz": whole(f), "db": whole(x)})));
            }
        }
    }
    if said.any(&PANS) {
        ["left", "right", "center"].into_iter().for_each(|side| add("pan", json!({"side": side})));
    }
    said.returns.iter().for_each(|name| add("send_off", json!({"return": name})));
    ["mute", "unmute"].into_iter().for_each(|what| add(what, json!({})));
    if !said.places.is_empty() {
        let signed: Vec<f64> = values.iter().flat_map(|v| [-v, *v]).collect();
        let pairs: Vec<Value> = signed
            .iter()
            .flat_map(|a| signed.iter().filter(move |b| *b != a).map(|b| json!({"from": whole(*a), "to": whole(*b)})))
            .collect();
        signed.iter().for_each(|x| add("fade", one("to", *x)));
        pairs.iter().for_each(|both| add("fade", both.clone()));
        add("fade_in", json!({}));
        signed.iter().for_each(|x| add("fade_in", one("to", *x)));
        ["fade_out", "cut"].into_iter().for_each(|what| add(what, json!({})));
        pairs.into_iter().for_each(|both| add("fade_pan", both));
        if said.goal.is_some() {
            ["move", "copy"].into_iter().for_each(|what| add(what, json!({})));
        }
    }
    out
}

pub fn of_tempo(said: &Said) -> Vec<Edit> {
    if !said.any(&["tempo", "bpm", "faster", "slower", "speed"]) && !said.numbers.iter().any(|n| n.unit == "bpm") {
        return Vec::new();
    }
    let mut out = Vec::new();
    for n in &said.numbers {
        let by = |x: f64| edit(json!({"do": "tempo", "by": whole(x)}));
        let level = edit(json!({"do": "tempo", "to": whole(n.value)}));
        let steps = if n.way > 0 && n.value != 0.0 { [by(n.value), by(-n.value)] } else { [by(-n.value), by(n.value)] };
        if n.step == Some(true) {
            out.extend(steps);
            out.push(level);
        } else {
            out.push(level);
            out.extend(steps);
        }
    }
    out
}

fn fits(said: &Said, op: &Edit) -> bool {
    let what = does(op);
    if !said.places.is_empty() && matches!(what, "mute" | "cut") && adapters::muted_or_cut(said, what) != what {
        return false; // the words say the other one, so a model should learn that one
    }
    say_daw::meant(said, std::slice::from_ref(op)).is_ok()
}

/// One thing that a sentence can mean.
#[derive(Clone, Debug)]
pub struct Reading {
    /// The answer that a model may give and that the code takes.
    pub edits: Vec<Edit>,
    /// None: this song cannot have that edit, as when less of a send is asked for that is off already.
    pub lines: Vec<String>,
    pub speaks: i32,
    /// The words speak for each of its edits.
    pub sure: bool,
    /// The edits, each complete in itself (`explicit`).
    pub whole: Vec<Edit>,
}

/// Every way to take `size` of `n` things, in their order.
fn combinations(n: usize, size: usize) -> impl Iterator<Item = Vec<usize>> {
    let mut now = (size <= n).then(|| (0..size).collect::<Vec<usize>>());
    std::iter::from_fn(move || {
        let this = now.clone()?;
        now = (0..size).rev().find(|&i| this[i] + size - i < n).map(|i| {
            let mut next = this.clone();
            next[i] += 1;
            (i + 1..size).for_each(|k| next[k] = next[k - 1] + 1);
            next
        });
        Some(this)
    })
}

/// What the sentence can mean, the likeliest first.
pub fn readings(project: &Project, said: &Said) -> Vec<Reading> {
    let mut tracks = say::shown(said);
    if tracks.is_empty() && said.tracks.iter().any(|name| name == "Main") {
        tracks.push("Main".into());
    }
    let single: Vec<Edit> = tracks.iter().flat_map(|track| alone(said, track)).filter(|op| fits(said, op)).collect();
    let least = tracks.len().max(1);
    let most = said.numbers.len().max(least).min(3);
    let (mut out, mut seen) = (Vec::<Reading>::new(), HashSet::new());
    for picked in (least..=most).flat_map(|size| combinations(single.len(), size)).take(MOST_TRIED) {
        let ops: Vec<Edit> = picked.iter().map(|&i| single[i].clone()).collect();
        if tracks.iter().any(|track| slots(&ops, track) > said.numbers.len().max(1)) {
            continue; // one number, twice for the same track: "pan it left 20%" goes from nowhere to nowhere
        }
        let Ok(steps) = say_daw::steps_of(said, &ops, project.tempo()) else { continue };
        // Where the words are right, but this song has nothing to change there, there are no lines.
        let lines = say::lines(project, &steps).unwrap_or_default();
        let same_as = if lines.is_empty() { vec![py::compact(&json!(ops))] } else { lines.clone() };
        if seen.insert((lines.is_empty(), same_as)) {
            let points: Vec<i32> = ops.iter().map(|op| speaks(said, op)).collect();
            let sure = points.iter().all(|n| *n > 0);
            out.push(Reading { edits: ops, lines, speaks: points.iter().sum(), sure, whole: Vec::new() });
        }
    }
    out.sort_by_key(|row| (!row.sure, -row.speaks, row.edits.len()));
    let tempo = |op| Reading { edits: vec![op], lines: Vec::new(), speaks: 1, sure: true, whole: Vec::new() };
    out.extend(of_tempo(said).into_iter().map(tempo));
    out
}

/// How many numbers these edits say of a track.
fn slots(ops: &[Edit], track: &str) -> usize {
    ops.iter().filter(|op| text(op, "track") == track).flat_map(Row::values).filter(|v| v.is_number()).count()
}

/// How much the words speak for this edit: so the likeliest reading is offered first.
fn speaks(said: &Said, op: &Edit) -> i32 {
    let what = does(op);
    let kind = if op.contains_key("band") { text(op, "band") } else { what };
    let bands = rx!(
        r"(?i)\b(?:lows?|low end|bottom|highs?|top end|mids?|mud\w*|frequenc\w+|everything (?:below|above|under|over))\b"
    );
    if (matches!(kind, "mute" | "cut") && bands.has(&said.text))
        || (kind.starts_with("fade") && !said.returns.is_empty())
    {
        return 0; // "take the lows out" takes no track out, and a send does not fade yet
    }
    let worth = if kind.starts_with("fade_") { 3 } else { 2 };
    let mut points = worth * i32::from(speaks_of(kind, &said.text) == Some(true));
    points += i32::from(kind == "cut" && said.any(&["cut"]));
    let loose = said.any(&["drop", "lose", "kill", "take", "pull", "ditch", "dump"]);
    let bare = !said.places.is_empty() && said.numbers.is_empty() && !said.any(&["bit", "little", "touch"]);
    if kind == "mute" && loose && bare {
        points = points.max(2); // "drop the hats in bars 17 to 24" (`adapters`)
    }
    let value = ["far", "db", "by"].iter().find(|name| op.contains_key(**name)).and_then(|name| number(op, name));
    let told = |of_it: bool| {
        let same = |n: &&words::Number| value.is_some_and(|v| n.value == v.abs());
        said.numbers.iter().filter(same).find(|n| n.about.contains(text(op, "track")) == of_it).map(|n| n.way)
    };
    let way = told(true).or_else(|| told(false)).unwrap_or(0);
    let far = op.contains_key("far");
    if what == "pan" {
        let (side, named): (i32, &[&str]) = match text(op, "side") {
            "left" => (-1, &["left"]),
            "right" => (1, &["right"]),
            _ => (0, &["center", "centre", "middle", "centered", "centred"]),
        };
        points += if far { i32::from(way == side) } else { 2 * i32::from(said.any(named)) };
    } else if let Some(value) = value.filter(|v| *v != 0.0 && way != 0) {
        points += i32::from((value > 0.0) == (way > 0));
    }
    points + i32::from(matches!(what, "level" | "send" | "bell") || far || kind == "bell")
}

/// Do these edit lines make the same song?
pub fn same(project: &Project, one: &[String], other: &[String]) -> bool {
    if one == other {
        return true;
    }
    match (say::heard_as(project, one), say::heard_as(project, other)) {
        (Ok(one), Ok(other)) => say::all_alike(&one, &other),
        _ => false,
    }
}

// ---- edits that are complete in themselves --------------------------------------------------------------------------

/// The bands of an EQ, and what a person calls them.
pub const BANDS: [(&str, &str); 5] =
    [("hp", "high-pass"), ("lp", "low-pass"), ("bell", "EQ"), ("ls", "low shelf"), ("hs", "high shelf")];
const NUMBERS: [&str; 6] = ["by", "to", "from", "far", "hz", "db"];

/// What each edit must have, and what it may have.
pub fn fields(does: &str) -> Option<(&'static [&'static str], &'static [&'static str])> {
    Some(match does {
        "level" => (&["track"], &["by", "to", "bars"]),
        "pan" => (&["track", "side"], &["far", "unit", "bars"]),
        "send" => (&["track", "return"], &["by", "to", "unit", "bars"]),
        "send_off" => (&["track", "return"], &["bars"]),
        "eq" => (&["track", "band", "hz"], &["db", "bars"]),
        "fade" => (&["track", "to", "bars"], &["from"]),
        "fade_in" => (&["track", "bars"], &["to"]),
        "fade_out" | "cut" => (&["track", "bars"], &[]),
        "fade_pan" => (&["track", "from", "to", "bars"], &["unit"]),
        "mute" | "unmute" => (&["track"], &["bars"]),
        "move" | "copy" => (&["track", "bars", "goal"], &[]),
        "tempo" => (&[], &["by", "to"]),
        "ask" => (&["for"], &["part"]),
        "cannot" => (&[], &["part"]),
        "line" => (&["line"], &[]),
        "other" => (&["text"], &[]),
        other => return by_agent::fields(other),
    })
}

fn choices(name: &str) -> Option<&'static [&'static str]> {
    Some(match name {
        "side" => &["left", "right", "center"],
        "band" => &["hp", "lp", "bell", "ls", "hs"],
        "unit" => &["%", "db"],
        "for" => &["amount", "meaning"],
        _ => return None,
    })
}

/// Two whole numbers, as bars have them.
pub fn pair_of(value: &Value) -> Option<Bars> {
    let both = value.as_array().filter(|both| both.len() == 2)?;
    Some((py::int(&both[0])?, py::int(&both[1])?))
}

/// An edit that came from the page, or what is missing in it.
pub fn checked(given: &Value, mix: &Row) -> Result<Edit, No> {
    let known = given.as_object().and_then(|edit| Some((edit, edit.get("do")?.as_str()?)));
    let Some((given, what, (must, may))) = known.and_then(|(edit, what)| Some((edit, what, fields(what)?))) else {
        return wrong("this is no edit that the page knows");
    };
    let agents = by_agent::fields(what).is_some();
    let mut out = edit(json!({"do": what}));
    for (name, value) in given.iter().filter(|(name, value)| *name != "do" && !value.is_null()) {
        let name = name.as_str();
        if !must.contains(&name) && !may.contains(&name) {
            return wrong(format!("an edit of this kind has no {}", py::repr(name)));
        }
        let value = if NUMBERS.contains(&name) {
            match py::num(value).filter(|n| n.abs() <= 40_000.0) {
                Some(n) => whole(n),
                None => return wrong("this needs a number"),
            }
        } else if name == "bars" {
            let most = if agents { 9999 } else { bars_in(mix) }; // a new part can make a song longer
            match pair_of(value).filter(|(first, last)| 1 <= *first && first <= last && *last <= most) {
                Some((first, last)) => json!([first, last]),
                None => return wrong(format!("the bars go from a first to a last one, up to {most}")),
            }
        } else if name == "goal" {
            match py::int(value).filter(|bar| (1..=9999).contains(bar)) {
                Some(bar) => json!(bar),
                None => return wrong("say the bar that it goes to"),
            }
        } else if let Some(all) = choices(name) {
            if !value.as_str().is_some_and(|value| all.contains(&value)) {
                return wrong(format!("{} is no {name}", py::repr_of(value)));
            }
            value.clone()
        } else {
            py::first(&py::spaced(&py::text_of(value)), 1000).into()
        };
        out.insert(name.into(), value);
    }
    if let Some(gone) = must.iter().filter(|name| out.get(**name).is_none_or(|value| value == "")).min() {
        let asked = match *gone {
            "bars" => "the bars",
            "goal" => "the bar that it goes to",
            "to" | "from" => "a number",
            "hz" => "the Hz",
            other => other,
        };
        return wrong(format!("it still needs {asked}"));
    }
    if matches!(what, "level" | "send" | "tempo") && out.contains_key("by") == out.contains_key("to") {
        return wrong("it still needs a number");
    }
    if matches!(text(&out, "band"), "bell" | "ls" | "hs") && !out.contains_key("db") {
        return wrong("it still needs the dB");
    }
    let there = |name: &str| is_stand_in(mix) || tracks_of(mix).iter().any(|t| named(t) == text(&out, name));
    if out.contains_key("track") && !agents && !there("track") {
        return wrong(format!("this song has no track {}", py::repr(text(&out, "track"))));
    }
    if out.contains_key("return") && !there("return") {
        return wrong(format!("this song has no return {}", py::repr(text(&out, "return"))));
    }
    Ok(out)
}

/// The model's answer with what it leaves to the sentence: the bars, the unit, and the others of "hats and clap".
pub fn explicit(ops: &[Edit], said: &Said) -> Vec<Edit> {
    let mut out = Vec::new();
    for op in ops {
        let (mut one, what) = (op.clone(), does(op));
        if !op.contains_key("track") {
            out.push(one); // a tempo, a question, a part for an agent
            continue;
        }
        if let Some((first, last)) = said.places.first().filter(|_| what != "eq") {
            one.insert("bars".into(), json!([first, last]));
        }
        if let Some(goal) = said.goal.filter(|_| matches!(what, "move" | "copy")) {
            one.insert("goal".into(), json!(goal));
        }
        if matches!(what, "pan" | "send" | "fade_pan") {
            let size = ["far", "to", "by"].iter().find_map(|name| op.get(*name)).and_then(py::num).unwrap_or(0.0).abs();
            let has_one = |n: &&words::Number| n.value == size && matches!(n.unit.as_str(), "%" | "db");
            if let Some(n) = said.numbers.iter().find(has_one) {
                one.insert("unit".into(), json!(n.unit));
            }
        }
        let track = text(op, "track").to_owned();
        out.push(one.clone());
        for name in said.others(&track) {
            out.push(with(one.clone(), json!({"track": name})));
        }
    }
    out
}

fn share_of(edit: &Edit) -> f64 {
    if text(edit, "unit") == "%" { 0.01 } else { 1.0 }
}

/// Two edits with the same key are the same edit, whatever their numbers are written as.
pub fn key(edit: &Edit) -> String {
    let own = |name: &str| name != "unit" && (name != "line" || does(edit) == "line");
    let mut names: Vec<&String> = edit.keys().filter(|name| own(name)).collect();
    names.sort();
    let value = |name: &str| {
        if NUMBERS.contains(&name) {
            let share = if name == "hz" { 1.0 } else { share_of(edit) };
            return json!(py::round(number(edit, name).unwrap_or(f64::NAN) * share, 6) + 0.0);
        }
        edit[name].clone()
    };
    py::compact(&names.iter().map(|name| json!([name, value(name)])).collect())
}

pub fn step_of(edit: &Edit) -> Result<Step, No> {
    let gone = |name: &str| No::Form(py::repr(name));
    let need = |name: &str| number(edit, name).ok_or_else(|| gone(name));
    let (what, share) = (does(edit), share_of(edit));
    let track = edit.get("track").map(py::text_of).ok_or_else(|| gone("track"))?;
    let bars = edit.get("bars").filter(|bars| py::truthy(bars)).map(|bars| pair_of(bars).ok_or_else(|| gone("bars")));
    let bars = bars.transpose()?;
    let step = |does: &str| Step { bars, ..Step::new(does, &track) };
    let back = || edit.get("return").map(py::text_of).ok_or_else(|| gone("return"));
    let (by, to) = (number(edit, "by"), number(edit, "to"));
    Ok(match what {
        "level" => Step { to, by, ..step("volume") },
        "pan" => {
            let side = match text(edit, "side") {
                "left" => -1.0,
                "center" => 0.0,
                "right" => 1.0,
                _ => return Err(gone("side")),
            };
            let far = number(edit, "far").map_or(1.0, |far| far * share);
            Step { to: Some(side * far), ..step("pan") }
        }
        "send_off" => Step { to: Some(0.0), db: false, back: back()?, ..step("send") },
        "send" => {
            let unit = text(edit, "unit");
            let db = unit != "%" && (unit == "db" || by.is_some() || !(0.0..=1.0).contains(&need("to")?));
            if !db && to.is_none() {
                return cannot_yet("a send changes by dB");
            }
            let to = if db { to } else { to.map(|to| to * share) };
            Step { to, by: if db { by } else { None }, db, back: back()?, ..step("send") }
        }
        "eq" => {
            let db = number(edit, "db").map(|db| format!(",{}", py::g(db))).unwrap_or_default();
            let band = format!("{}={}{db}", text(edit, "band"), py::g(need("hz")?));
            Step { band, ..step("eq") }
        }
        "fade_pan" => Step {
            to: Some(need("to")? * share),
            begin: Some(need("from")? * share),
            db: false,
            what: "pan",
            ..step("fade")
        },
        "fade_out" => Step { to: Some(f64::NEG_INFINITY), ..step("fade") },
        "fade_in" => Step { to, by: to.is_none().then_some(0.0), begin: Some(f64::NEG_INFINITY), ..step("fade") },
        "fade" => Step { to: Some(need("to")?), begin: number(edit, "from"), ..step("fade") },
        other => Step { goal: edit.get("goal").and_then(py::int), ..step(other) },
    })
}

/// The edits as lines of zpkt daw, or None when one of them cannot be made in this song.
pub fn lines(project: &Project, edits: &[Edit]) -> Option<Vec<String>> {
    let (mut out, mut song) = (Vec::new(), project.clone());
    for edit in edits {
        let line = edit.get("line").map(py::text_of);
        if line.is_none() && by_agent::who(edit) != "model" {
            return None; // an agent has to work out how
        }
        let made = match line {
            Some(line) => vec![line],
            None => say::lines(&song, &[step_of(edit).ok()?]).ok()?,
        };
        if does(edit) != "eq" {
            // A new EQ changes no fader, and it needs the song's folder. The next edit may change the same fader.
            song = project::apply(&song, &made).ok()?;
        }
        out.extend(made);
    }
    Some(out)
}

macro_rules! full {
    ($pattern:expr) => {{
        static READY: LazyLock<Rx> = LazyLock::new(|| Rx::whole($pattern));
        &*READY
    }};
}

/// What a mixer's edit line sets, as an edit without its bars.
fn switched(track: &str, field: &str, value: &str, returns: &[&str]) -> Option<Edit> {
    let made = |of: Value| Some(edit(of));
    if field == "on" {
        let on = matches!(value.to_lowercase().as_str(), "true" | "on");
        return made(json!({"do": if on { "unmute" } else { "mute" }, "track": track}));
    }
    let hit = full!(r"(-?[\d.]+|-inf)\s*(dB)?").find(value)?;
    let (silent, db) = (hit.at(1) == "-inf", hit.get(2).is_some());
    let size: f64 = if silent { 0.0 } else { py::float(hit.at(1))? };
    match field {
        "volume" => db.then(|| edit(json!({"do": "level", "track": track, "to": whole(size)}))),
        "pan" if size == 0.0 => made(json!({"do": "pan", "track": track, "side": "center"})),
        "pan" => {
            let side = if size < 0.0 { "left" } else { "right" };
            made(json!({"do": "pan", "track": track, "side": side, "far": size.abs()}))
        }
        _ => {
            let back = returns.get(field.strip_prefix("send")?.parse::<usize>().ok()?.checked_sub(1)?)?;
            if silent {
                return made(json!({"do": "send_off", "track": track, "return": back}));
            }
            db.then(|| edit(json!({"do": "send", "track": track, "return": back, "to": whole(size), "unit": "db"})))
        }
    }
}

/// An edit line of zpkt daw as an edit, or as `line` when it is not of the usual kinds.
pub fn of_line(line: &str, mix: &Row) -> Edit {
    let raw = || edit(json!({"do": "line", "line": line}));
    let returns: Vec<&str> = tracks_of(mix).iter().filter(|t| kind(t) == "return").map(named).collect();
    if let Some(m) = full!(r"([^/]+)\.(volume|pan|on|send\d+)=(.+)").find(line) {
        return switched(m.at(1), m.at(2), m.at(3).trim(), &returns).unwrap_or_else(raw);
    }
    if let Some(m) = full!(r"([^/]+)\.(volume|pan|on|send\d+)@\s*(.+)").find(line) {
        let (name, field) = (m.at(1), m.at(2));
        let points: Option<Vec<(f64, &str)>> = m
            .at(3)
            .split_whitespace()
            .map(|point| point.split_once(':').unwrap_or((point, "")))
            .map(|(at, value)| Some((py::float(at)?, value)))
            .collect();
        let made = |value: &str| switched(name, field, value, &returns);
        let mut points = points.unwrap_or_default();
        if field == "on" && !points.is_empty() {
            // A switch jumps where a fader would glide.
            let before = [points[0].1].into_iter().chain(points.iter().map(|point| point.1));
            points = points.iter().zip(before).flat_map(|(&(at, value), old)| [(at, old), (at, value)]).collect();
        }
        let stretch = stretch(points, made, before(name, field, mix), bars_in(mix));
        return stretch.or_else(|| by_agent::of_line(line)).unwrap_or_else(raw);
    }
    if let Some(m) = full!(r"(.+): (cut|move|copy) ([\d.]+) ([\d.]+)(?: to ([\d.]+))?").find(line) {
        let beat = |n: usize| m.get(n).map_or(Some(0.0), py::float);
        if let (Some(begin), Some(end), Some(to)) = (beat(3), beat(4), beat(5)) {
            let goal = to / BAR + 1.0;
            if let Some(bars) = bars_from(begin, end).filter(|_| goal.fract() == 0.0) {
                let one = edit(json!({"do": m.at(2), "track": m.at(1), "bars": bars}));
                return if m.get(5).is_some() { with(one, json!({"goal": goal as i64})) } else { one };
            }
        }
    }
    if let Some(m) =
        full!(r"(.+)/\+device eq (\w+)=([\d.]+)(?:,([-\d.]+))?(?: beats=(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?))?").find(line)
    {
        let (band, db) = (m.at(2), m.get(4));
        if let (true, Some(hz)) = (BANDS.iter().any(|(name, _)| *name == band), py::float(m.at(3)))
            && matches!(band, "hp" | "lp") == db.is_none()
        {
            let one = edit(json!({"do": "eq", "track": m.at(1), "band": band, "hz": whole(hz)}));
            let one = match db.map(py::float) {
                None => Some(one),
                Some(Some(db)) => Some(with(one, json!({"db": whole(db)}))),
                Some(None) => None,
            };
            let place = m.get(5).map(|begin| bars_from(py::float(begin)?, py::float(m.at(6))?));
            match (one, place) {
                (Some(one), None) => return one,
                (Some(one), Some(Some(bars))) => return with(one, json!({ "bars": bars })),
                _ => {}
            }
        }
    }
    by_agent::of_line(line).unwrap_or_else(raw)
}

fn bars_from(begin: f64, end: f64) -> Option<[i64; 2]> {
    let (first, last) = (begin / BAR + 1.0, end / BAR);
    (first.fract() == 0.0 && last.fract() == 0.0 && first <= last).then_some([first as i64, last as i64])
}

/// How a fader stood, as the edit that would put it there. A mix does not say who is muted: nobody, mostly.
fn before(track: &str, field: &str, mix: &Row) -> Option<Edit> {
    let level = tracks_of(mix).iter().find(|t| named(t) == track).and_then(|t| t["db"].as_f64());
    match (field, level) {
        ("volume", Some(db)) => Some(edit(json!({"do": "level", "track": track, "to": whole(db)}))),
        ("on", _) => Some(edit(json!({"do": "unmute", "track": track}))),
        _ => None,
    }
}

fn same_edit(one: Option<&Edit>, other: Option<&Edit>) -> bool {
    match (one, other) {
        (Some(one), Some(other)) => py::equal(&Value::Object(one.clone()), &Value::Object(other.clone())),
        (one, other) => one.is_none() && other.is_none(),
    }
}

/// An envelope that stands at one value, but at another for some bars: that value, there.
fn stretch(
    mut points: Vec<(f64, &str)>,
    made: impl Fn(&str) -> Option<Edit>,
    was: Option<Edit>,
    bars: i64,
) -> Option<Edit> {
    if points.windows(2).any(|two| two[0].1 != two[1].1 && two[0].0 != two[1].0) {
        return None; // it glides somewhere
    }
    points.push((bars as f64 * BAR, points.last()?.1));
    let flat: Vec<(f64, f64, &str)> =
        points.windows(2).filter(|two| two[0].0 < two[1].0).map(|two| (two[0].0, two[1].0, two[0].1)).collect();
    let (begin, end, value) = match flat.as_slice() {
        [one, other, last] if one.2 == last.2 => *other,
        // One of the two is how it was.
        [one, other] => {
            if same_edit(made(one.2).as_ref(), was.as_ref()) {
                *other
            } else {
                *one
            }
        }
        _ => return None,
    };
    let (place, edit) = (bars_from(begin, end)?, made(value)?);
    Some(with(edit, json!({"bars": place})))
}

/// What an agent or the model did, as edits. Each is held against its line: it makes the same song, or stays a line.
pub fn of_lines(project: &Project, made: &[String], mix: &Row) -> Vec<Edit> {
    let (mut out, mut song) = (Vec::new(), project.clone());
    for line in made {
        let own = std::slice::from_ref(line);
        let mut one = of_line(line, mix);
        if !one.contains_key("line") {
            let again = lines(&song, std::slice::from_ref(&one)).filter(|again| !again.is_empty());
            if !again.is_some_and(|again| same(&song, &again, own)) {
                one = by_agent::of_line(line).unwrap_or_else(|| edit(json!({"do": "line", "line": line})));
            }
        }
        out.push(one);
        if let Ok(next) = project::apply(&song, own) {
            song = next;
        }
    }
    out
}

fn sized(edit: &Edit, name: &str) -> String {
    py::g(number(edit, name).unwrap_or(f64::NAN))
}

/// The change without its sign, and whether it is more.
fn change(edit: &Edit) -> Option<(String, bool)> {
    number(edit, "by").map(|by| (py::g(by.abs()), by > 0.0))
}

/// An edit as a person would say it.
pub fn plain(edit: &Edit) -> String {
    if let Some(special) = by_agent::plain(edit) {
        return special;
    }
    let (what, place, unit) = (does(edit), place_of(edit), unit_of(edit));
    let (who, back) = (text(edit, "track"), text(edit, "return"));
    let to = || sized(edit, "to");
    match what {
        "ask" if text(edit, "for") == "amount" => "zpkt should ask by how much".into(),
        "ask" => "zpkt should ask what is meant".into(),
        "cannot" => "zpkt daw can't do this yet".into(),
        "other" => format!("“{}”", py::said(edit, "text")),
        "line" => {
            let line = py::said(edit, "line");
            let Some(m) = rx!(r"\A(.+)\.(volume|pan|on|send\d+)@").find(&line) else { return line };
            let what = match m.at(2) {
                "volume" => "level",
                "on" => "mute",
                other => other,
            };
            format!("{} {what} drawn over the song", m.at(1))
        }
        "tempo" => match change(edit).filter(|_| !edit.contains_key("to")) {
            Some((by, up)) => format!("Tempo {by} BPM {}", if up { "up" } else { "down" }),
            None => format!("Tempo to {} BPM", to()),
        },
        "level" => match change(edit) {
            Some((by, up)) => format!("{who} {by} dB {}{place}", if up { "louder" } else { "quieter" }),
            None => format!("{who} level at {} dB{place}", to()),
        },
        "pan" if text(edit, "side") == "center" => format!("{who} panned to the middle{place}"),
        "pan" => {
            let far = if edit.contains_key("far") { sized(edit, "far") + unit } else { "hard".into() };
            format!("{who} panned {far} {}{place}", text(edit, "side"))
        }
        "send" => match change(edit) {
            Some((by, up)) => {
                let unit = if unit.is_empty() { " dB" } else { unit };
                format!("{who} into {back}: {by}{unit} {}{place}", if up { "more" } else { "less" })
            }
            None => format!("{who} into {back} at {}{unit}{place}", to()),
        },
        "send_off" => format!("{who} no longer into {back}{place}"),
        "eq" => {
            let band = BANDS.iter().find(|(name, _)| *name == text(edit, "band")).map_or("EQ", |(_, called)| called);
            let db = number(edit, "db").map(|db| format!(", {} dB", py::signed_g(db))).unwrap_or_default();
            format!("{who} {band} at {} Hz{db}{place}", sized(edit, "hz"))
        }
        "fade" => {
            let from = if edit.contains_key("from") { format!(" from {}", sized(edit, "from")) } else { String::new() };
            format!("Fade {who}{from} to {} dB{place}", to())
        }
        "fade_in" => {
            let end = if edit.contains_key("to") { format!(" to {} dB", to()) } else { String::new() };
            format!("Fade {who} in{end}{place}")
        }
        "fade_out" => format!("Fade {who} out{place}"),
        "fade_pan" => format!("Move the pan of {who} from {}{unit} to {}{unit}{place}", sized(edit, "from"), to()),
        _ => {
            let done = match what {
                "mute" => "muted",
                "unmute" => "on again",
                "cut" => "taken out",
                "move" => "moved",
                _ => "copied",
            };
            let goal = if matches!(what, "move" | "copy") {
                format!(" to bar {}", edit.get("goal").map(py::text_of).unwrap_or_default())
            } else {
                String::new()
            };
            format!("{who} {done}{place}{goal}")
        }
    }
}

/// An edit as an order that the edit model can read, and that is read back as the same edit (`taken`).
pub fn sentence(edit: &Edit) -> String {
    let (what, place, unit) = (does(edit), place_of(edit), unit_of(edit));
    let (who, back) = (text(edit, "track"), text(edit, "return"));
    let the = if who == "Main" { "the whole song".to_owned() } else { format!("the {who}") };
    let (to, change, side) = (|| sized(edit, "to"), change(edit), text(edit, "side"));
    let db_of = |name: &str, front: &str| {
        if edit.contains_key(name) { format!(" {front} {} dB", sized(edit, name)) } else { String::new() }
    };
    match (what, change) {
        ("level", Some((by, up))) => format!("{} {the} by {by} dB{place}", if up { "Raise" } else { "Lower" }),
        ("level", None) => format!("Set {the} to {} dB{place}", to()),
        ("pan", _) if side == "center" => format!("Pan {the} to the middle{place}"),
        ("pan", _) if unit != "%" && edit.contains_key("far") => {
            format!("Pan {the} {side} to {}{place}", sized(edit, "far"))
        }
        ("pan", _) => {
            let far = if edit.contains_key("far") { format!("{}%", sized(edit, "far")) } else { "hard".into() };
            format!("Pan {the} {far} {side}{place}")
        }
        ("send", Some((by, up))) => format!("{by} dB {} {back} on {the}{place}", if up { "more" } else { "less" }),
        ("send", None) => format!("Send {the} to the {back} at {}{unit}{place}", to()),
        ("send_off", _) => format!("No {back} on {the}{place}"),
        ("eq", _) => {
            let hz = sized(edit, "hz");
            let shelf = match text(edit, "band") {
                "hp" => return format!("High-pass {the} at {hz} Hz{place}"),
                "lp" => return format!("Low-pass {the} at {hz} Hz{place}"),
                "ls" => " with a low shelf",
                "hs" => " with a high shelf",
                _ => "",
            };
            let db = number(edit, "db").unwrap_or(0.0);
            let way = if db > 0.0 { "Boost" } else { "Cut" };
            format!("{way} {} dB at {hz} Hz{shelf} on {the}{place}", py::g(db.abs()))
        }
        ("fade", _) => format!("Fade {the}{} to {} dB{place}", db_of("from", "from"), to()),
        ("fade_in", _) => format!("Fade {the} in{}{place}", db_of("to", "to")),
        ("fade_out", _) => format!("Fade {the} out{place}"),
        ("mute" | "unmute", _) => format!("{} {the}{place}", py::capitalized(what)),
        ("cut", _) => format!("Cut the clips of {the}{place}"),
        ("move" | "copy", _) => format!(
            "{} {the}{place} to bar {}",
            py::capitalized(what),
            edit.get("goal").map(py::text_of).unwrap_or_default()
        ),
        ("tempo", _) if edit.contains_key("to") => format!("Set the tempo to {} BPM", to()),
        _ => {
            let own = py::said(edit, "text");
            if !own.is_empty() {
                own
            } else if what == "agent" {
                py::said(edit, "part")
            } else {
                plain(edit)
            }
        }
    }
}

// ---- a message, taken apart -----------------------------------------------------------------------------------------

const JOIN: &str = r"(?:and|then|but|also|while|plus(?!\s+\S+\s*(?:dbs?|decibels?)\b))(?:\s+(?:then|also))?\s+";

fn between() -> &'static Rx {
    rx!(format!(r"(?i)\s*[,;]\s+(?:{JOIN})?|\s+{JOIN}|\s+[&+\u{{2013}}\u{{2014}}-]\s+"))
}

/// A clause with one of these asks for something of its own.
fn does_something() -> &'static Rx {
    rx!(
        r"(?i)\b(?:lower|raise|drop|cut|boost|bump|tuck|dip|loud\w*|quiet\w*|soft\w*|mute\w*|unmute|silence|solo|remove|delete|kill|take|bring|push|pull|pan\w*|send|fade|copy|move|repeat|duplicate|turn|swap|replace|high-? ?pass|low-? ?pass|hpf?|lpf?|eq|roll off|dark\w*|bright\w*|warm\w*|wid\w*|narrow\w*|dr(?:y|ier)|wet\w*|punch\w*|tight\w*|short\w*|long\w*|fat\w*|thin\w*|crisp\w*|harsh\w*|mudd\w*|compress\w*|distort\w*|saturat\w*|sidechain\w*|swing|automate|sweep|reduce|increase|decrease|lift|attenuate|nudge|knock|shave|trim|give|shift|flip|cent(?:er|re)\w*|duck\w*|lose|get rid|comes? in|fix|adjust|tweak|rework|change|(?:to|should|must|can) go|low shelf|high shelf|tempo|bpm|faster|slower)\b"
    )
}

fn leans() -> &'static Rx {
    rx!(r"(?i)\b(?:up|down|left|right|more|less|off|higher|out|back|add|give|set|put|make)\b")
}

fn amount() -> &'static Rx {
    rx!(r"(?i)\d\s*(?:dbs?|decibels?|k?hz|hertz|%|percent|bpm)\b|(?<!\w)[+\u{2212}-]\d")
}

fn it() -> &'static Rx {
    rx!(r"(?i)\b(?:it|them|they|those|these)\b(?:'(?:s|re))?")
}

/// It asks about the song, or wants an edit back.
fn asks_or_undoes() -> &'static Rx {
    rx!(
        r"(?is)\A\s*(?:(?:why|what|how|which|where|when|who|is|are|was|were|do|does|did|has|have)\b.*\?\s*$|(?:undo|revert)\b)"
    )
}

/// Said about a program, not about a song.
fn of_code() -> &'static Rx {
    rx!(
        r"[`{}<>]|https?://|\b[\w/-]+\.(?:py|ts|js|md|json|html|toml|txt|ya?ml)\b|--\w|\b(?:PRs?|commits?|branch(?:es)?|repo|pytest|README|CLI|UI|API|codebase|refactor\w*|endpoint|script|buttons?)\b"
    )
}

/// Letters of a sentence.
const LONGEST: usize = 600;

fn names_in(project: &Project) -> Vec<String> {
    project.tracks().iter().filter(|t| kind(t) != "main").map(|t| named(t).to_owned()).collect()
}

/// The pieces of a sentence that each ask for something. What asks for nothing by itself ("in bars 9 to 16", "the clap")
/// stays with the piece in front of it, or behind it when it comes first.
pub fn clauses<'t>(text: &'t str, project: &Project) -> Vec<&'t str> {
    let names = names_in(project);
    let (mut spans, mut at, mut comma) = (Vec::new(), 0, true);
    let marks = between().all(text);
    for m in marks.iter().map(Some).chain([None]) {
        let piece = &text[at..m.map_or(text.len(), |m| m.start())];
        let weak = leans().has(piece) || amount().has(piece);
        let own = does_something().has(piece) || (weak && (!comma || !words::find(piece, &names).is_empty()));
        spans.push((at, at + piece.len(), own));
        if let Some(m) = m {
            at = m.end();
            comma = matches!(m.all().trim(), "," | ";");
        }
    }
    let (mut out, mut begin, mut stop, mut held) = (Vec::new(), 0, 0, false);
    for (start, end, own) in spans {
        if own && held {
            out.push(&text[begin..stop]);
            begin = start;
        }
        held |= own;
        stop = end;
    }
    if !held {
        return Vec::new();
    }
    out.push(&text[begin..stop]);
    out
}

pub const HOW_MUCH: &str = "by how much?";

fn degree() -> &'static Rx {
    rx!(
        r"(?i)\b(?:more|less|bit|little|touch|slightly|lot|loud\w*|quiet\w*|soft\w*|up|down|lower|raise|drop|turn|boost|reduce|increase|bright\w*|dark\w*|warm\w*|harsh\w*|wid\w*|narrow\w*|dr(?:y|ier)|wet\w*|punch\w*|pan)\b"
    )
}

/// One piece of a message, as the model gets to read it.
#[derive(Clone, Debug)]
pub struct Piece {
    pub text: String,
    pub said: Option<Said>,
    pub rows: Vec<Reading>,
    pub edits: Vec<Edit>,
    /// What is open, when no edit can be told from the words for certain.
    pub why: String,
    /// The piece as it stands in the message: "pan them left 20%" is read as "pan Hats left 20%".
    pub was: String,
}

fn read(project: &Project, text: &str) -> Piece {
    let piece =
        |said, rows, edits, why: String| Piece { text: text.into(), said, rows, edits, why, was: String::new() };
    let said = match words::read(project, text) {
        Ok(said) => said,
        Err(why) => return piece(None, vec![], vec![], why.to_string()),
    };
    let known = !said.tracks.is_empty() || !of_tempo(&said).is_empty();
    let mut rows = if known { readings(project, &said) } else { Vec::new() };
    rows.iter_mut().for_each(|row| row.whole = explicit(&row.edits, &said));
    // "2 dB louder than the bass" is no edit of the bass, and nobody knows how loud that is
    let beside = said.tracks.len() > 1 && rx!(r"\b(?:than|as)\b").has(&said.text);
    if let Some(first) = rows.first().filter(|row| row.sure && !beside) {
        let edits = first.whole.clone();
        return piece(Some(said), rows, edits, String::new());
    }
    let asks = if said.tracks.is_empty() {
        "which track?"
    } else if said.numbers.is_empty() && degree().has(text) {
        HOW_MUCH
    } else {
        "what is meant?"
    };
    piece(Some(said), rows, vec![], asks.into())
}

/// What a piece without an edit asks for, by its words: the first rule that fits.
fn wanted(text: &str) -> Option<&'static str> {
    let rules: [(&str, &Rx); 5] = [
        (
            "a new part",
            rx!(
                r"(?i)\b(?:add|write|create|compose|generate|make|build|try|want|need|give|have|put|insert)\b(?:\s+\w+){0,4}?\s+(?:an?|another|some|new|extra|different)\s+(?:[\w-]+\s+){0,3}(?:kicks?|hats?|claps?|snares?|rides?|cymbals?|crash|percs?|percussion|toms?|rumble|bass(?:line)?|sub|leads?|pads?|synths?|arps?|acid|vocals?|vox|risers?|stabs?|melod\w+|chords?|plucks?|sounds?|parts?|sections?|loops?|layers?|tracks?|patterns?|fills?|grooves?|variations?|intro|outro|break\w*|build\w*|transition|hook|sweep|samples?)\b"
            ),
        ),
        (
            "other notes or sounds",
            rx!(
                r"(?i)\b(?:swap|replace\w*|instead|different|notes?|melod\w+|chords?|rhythm\w*|patterns?|groov\w*|swing|syncopat\w*|pitch\w*|tun(?:e|ed|ing)|octaves?|semitones?|presets?|samples?|velocit\w+|humani\w+|off-?beat|triplets?|16ths?|8ths?|arrange\w*|longer|shorter|extend\w*|variation\w*|repetitive|boring|interesting)\b"
            ),
        ),
        (
            "an effect",
            rx!(
                r"(?i)\b(?:compress\w*|side-?chain\w*|duck\w*|saturat\w*|distort\w*|overdrive|drive|chorus|flang\w*|phas\w*|limiter|gat(?:e|ed|ing)|bitcrush\w*|transients?|attack|decay|release|sustain|cutoff|resonan\w*|lfo|detun\w*|vocoder|glitch\w*|stutter\w*|chop\w*)\b"
            ),
        ),
        (
            "how it sounds",
            rx!(
                r"(?i)\b(?:dark\w*|bright\w*|warm\w*|punch\w*|tight\w*|fat\w*|thin\w*|crisp\w*|harsh\w*|mudd?\w*|clean\w*|clear\w*|wid\w*|narrow\w*|dry|drier|wet\w*|hard\w*|heav\w*|full\w*|big\w*|deep\w*|boomy|dull|sharp\w*|smooth\w*|gritty|dirt\w*|airy|roll\w*|driv\w*|energ\w*|pump\w*|hypnotic|spac\w*|present|presence|stand out|cut through|better)\b"
            ),
        ),
        (HOW_MUCH, degree()),
    ];
    rules.into_iter().find(|(_, rule)| rule.has(text)).map(|(name, _)| name)
}

/// No small model makes these, but an agent can.
pub const FOR_AN_AGENT: [&str; 3] = ["a new part", "other notes or sounds", "an effect"];

/// What a piece asks for: "an edit" when it was read, else a guess from its words, or what could not be read.
pub fn wants(piece: &Piece) -> &'static str {
    if !piece.edits.is_empty() {
        return "an edit";
    }
    let found = wanted(&piece.was);
    if let Some(found) = found.filter(|found| FOR_AN_AGENT.contains(found)) {
        return found;
    }
    match &piece.said {
        None if piece.why.contains("does not know where") => "a place in the song",
        None => "words that fit two things",
        Some(said) => {
            found.unwrap_or(if said.numbers.is_empty() { "something else" } else { "an edit that is not read" })
        }
    }
}

/// A piece that only an agent can do, as an edit in the person's own words. None for any other.
pub fn for_an_agent(piece: &Piece) -> Option<Edit> {
    let want = wants(piece);
    FOR_AN_AGENT.contains(&want).then(|| edit(json!({"do": "agent", "wants": want, "part": piece.was})))
}

/// Words of ours: which of them stand in a text can be told without telling the text.
pub fn known_words(text: &str) -> BTreeSet<String> {
    let known = rx!(
        r"(?i)\b(?:add|make|change|fix|tweak|adjust|give|have|put|try|use|want|need|should|could|can|keep|start|stop|end|come|bring|take|remove|delete|cut|drop|mute|unmute|kill|lower|raise|boost|reduce|turn|push|pull|pan|send|fade|automate|move|copy|repeat|swap|replace|shorten|extend|slow|loud|louder|quiet|quieter|soft|softer|more|less|too|bit|little|much|up|down|left|right|in|out|off|on|from|to|until|before|after|between|during|over|bar|bars|beat|beats|second|seconds|minute|db|hz|khz|bpm|break|breakdown|build|buildup|intro|outro|chorus|verse|section|part|kick|kicks|hat|hats|clap|claps|snare|snares|ride|cymbal|perc|percussion|tom|toms|rumble|bass|bassline|sub|lead|leads|pad|pads|synth|synths|arp|acid|vocal|vocals|vox|riser|stab|stabs|drum|drums|melody|chord|chords|pluck|fx|reverb|delay|echo|eq|filter|cutoff|compressor|sidechain|saturation|distortion|groove|swing|note|notes|sample|volume|level|mix|master|song|track|what|why|how|is|are|not|no|it|them|this|that|and|then|but|also|so|because|if|when|where|than|like|sound|sounds|feel|feels|better|good|love|great|nice)\b"
    );
    let mut found: BTreeSet<String> = known.words(text).into_iter().map(str::to_lowercase).collect();
    if rx!(r"\d").has(text) {
        found.insert("(a number)".into());
    }
    if text.contains('?') {
        found.insert("(a question mark)".into());
    }
    found
}

/// The tracks a piece is about, those of "hats and clap" too.
pub fn names_of(said: Option<&Said>) -> Vec<String> {
    let Some(said) = said else { return Vec::new() };
    let mut others: Vec<(usize, &(String, Vec<String>))> = said.alike.iter().enumerate().collect();
    others.sort_by_key(|(at, _)| *at);
    said.tracks.iter().chain(others.into_iter().flat_map(|(_, (_, others))| others)).cloned().collect()
}

/// An order without a word that sounds like one: "Sub to -9", "no hats in bars 1 to 16".
fn tells(project: &Project, sentence: &str) -> bool {
    let one = read(project, sentence);
    let Some(said) = &one.said else { return false };
    let sized = said.numbers.iter().any(|n| n.step.is_some() || matches!(n.unit.as_str(), "db" | "hz" | "%"));
    !one.edits.is_empty() && (sized || one.rows[0].speaks > 1)
}

/// Has each edit of it a number of its own? Of "drop the kick and raise the bass 2 dB" only one has. In "make the hats
/// quieter and mute the clap" the word for the one is not said of the other.
fn numbered(piece: &Piece) -> bool {
    let (Some(row), Some(said)) = (piece.rows.first(), &piece.said) else { return false };
    row.edits.iter().all(|op| NUMBERS.iter().any(|name| op.contains_key(*name)))
        && row.edits.len() <= said.numbers.len()
}

/// Takes "drop the hats 3 dB, and the clap" as two orders that say the same of each. None when it is not like that.
fn and_the(project: &Project, sentence: &str) -> Vec<String> {
    let Some(mark) = between().last(sentence) else { return Vec::new() };
    let names = names_in(project);
    let (first, tail) = (&sentence[..mark.start()], &sentence[mark.end()..]);
    let (spots, other) = (words::find(first, &names), words::find(tail, &names));
    let ([spot], [other]) = (spots.as_slice(), other.as_slice()) else { return Vec::new() };
    if tail.split_whitespace().count() > 4 {
        return Vec::new();
    }
    let second = format!("{}{}{}", &first[..spot.begin], &tail[other.begin..other.end], &first[spot.end..]);
    vec![first.to_owned(), second]
}

/// Reads "the clap up 1" as "the clap up 1 dB". The code takes a lone 1 for a pan, too. None when that is not it.
fn in_db(one: &Piece) -> Option<String> {
    let said = one.said.as_ref()?;
    let [n] = said.numbers.as_slice() else { return None };
    let bare = n.unit.is_empty() && 0.0 < n.value && n.value <= 24.0;
    if !bare || !said.returns.is_empty() || said.any(&PANS) || said.any(&["pass", "hz"]) {
        return None;
    }
    // Python takes the dot of "1.5" here for any letter.
    let there = Rx::new(format!(r"(?<![\w.]){}(?![\w.%])(?!.*\d)", py::g(n.value)));
    Some(there.sub_first(&one.text, |m| format!("{} dB", m.all()))).filter(|text| !text.is_empty())
}

/// A message while it is taken apart: which tracks it was about last.
struct Taking<'a> {
    project: &'a Project,
    last: Vec<String>,
    all_of_it: bool,
}

impl Taking<'_> {
    fn add(&mut self, was: &str, text: &str) -> Piece {
        let mut one = read(self.project, text);
        let Some(said) = &one.said else {
            // "The ride is too loud in the break. Take it down 2 dB."
            let sounds = |t: &&Value| matches!(kind(t), "audio" | "midi" | "group");
            let names: Vec<String> = self.project.tracks().iter().filter(sounds).map(|t| named(t).to_owned()).collect();
            let found: Vec<String> = words::find(text, &names)
                .into_iter()
                .filter(|spot| spot.names.len() == 1)
                .map(|spot| spot.names[0].clone())
                .collect();
            if !found.is_empty() {
                self.last = found;
            }
            return Piece { was: was.into(), ..one };
        };
        if said.tracks.is_empty() && !self.last.is_empty() && of_tempo(said).is_empty() {
            let who = self.last.join(" and ");
            let named = if it().has(text) { it().sub_first(text, |_| who.clone()) } else { format!("{who} {text}") };
            one = read(self.project, &named);
        }
        if one.edits.is_empty()
            && let Some(in_db) = in_db(&one)
        {
            let again = read(self.project, &in_db);
            if !again.edits.is_empty() {
                one = again;
            }
        }
        self.about(one.said.as_ref(), true);
        Piece { was: was.into(), ..one }
    }

    /// The next sentence may be about the same tracks.
    fn about(&mut self, said: Option<&Said>, not_main: bool) {
        let names: Vec<String> = names_of(said).into_iter().filter(|name| !not_main || name != "Main").collect();
        if !names.is_empty() {
            self.last = names;
        }
    }

    fn talk(&self, text: &str) -> bool {
        let state = rx!(
            r"(?i)\b(?:is|are|was|were)\s+(?:now\s+|still\s+|already\s+)?(?:hard\s+)?(?:panned|muted|cut|off|out|gone)\b"
        );
        let wanted = rx!(r"(?i)\b(?:should|must|sure|until|till|want|needs?)\b");
        !self.all_of_it && (asks_or_undoes().has(text) || (state.has(text) && !wanted.has(text)))
    }

    fn sentence(&mut self, sentence: &str, out: &mut Vec<Piece>) {
        let project = self.project;
        let mut parts = clauses(sentence, project);
        let points = |of: &Self| amount().has(sentence) && (of.all_of_it || it().has(sentence));
        if parts.is_empty() && (tells(project, sentence) || (!self.last.is_empty() && points(self))) {
            parts = vec![sentence];
        }
        let (said, names_one) = match words::read(project, sentence) {
            Ok(said) => {
                let back = !self.last.is_empty() && (it().has(sentence) || amount().has(sentence));
                let names_one = !said.tracks.is_empty() || !of_tempo(&said).is_empty() || back;
                (Some(said), names_one)
            }
            Err(_) => (None, true),
        };
        let chat = self.talk(sentence) && (parts.len() == 1 || asks_or_undoes().has(sentence));
        if parts.is_empty() || chat || !(names_one || self.all_of_it) {
            self.about(said.as_ref(), false);
            return;
        }
        let before = self.last.clone();
        let whole = self.add(sentence, sentence);
        if parts.len() == 1 {
            let also = if whole.edits.is_empty() { and_the(project, sentence) } else { Vec::new() };
            let twice: Vec<Piece> = also.iter().map(|text| self.add(sentence, text)).collect();
            if !twice.is_empty() && twice.iter().all(|row| !row.edits.is_empty()) {
                out.extend(twice);
            } else {
                out.push(whole);
            }
            return;
        }
        self.last = before;
        let mut rows = Vec::new();
        // "In bars 9 to 16 drop the hats 3 dB, pan the ride left 20% and mute the clap"
        let place = rx!(
            r"(?i)\A\W*(?:(?:in|from|over|for|at|during|between)\s+)?bars?\s+\d+(?:\s*(?:to|-|\u{2013}|and)\s*\d+)?\b"
        );
        let place = place
            .find(parts[0])
            .filter(|m| !rx!(r"(?i)\bbars?\b").has(&sentence[m.end()..]))
            .map_or("", |m| m.all().trim());
        for part in &parts {
            if self.talk(part) {
                self.about(read(project, part).said.as_ref(), false);
                continue;
            }
            let bare = place.is_empty() || part.starts_with(place);
            rows.push(if bare { self.add(part, part) } else { self.add(part, &format!("{place} {part}")) });
        }
        if rows.iter().any(|row| row.edits.is_empty()) && whole.edits.len() >= parts.len() && numbered(&whole) {
            rows = vec![whole]; // "kick up 1 dB, hats down 2" says dB once
        }
        out.extend(rows);
    }
}

/// `re.split` at `(?<=[.!?;])\s+|\n+`.
fn sentences(message: &str) -> Vec<&str> {
    rx!(r"(?<=[.!?;])\s+|\n+").split(message)
}

/// A message as the pieces that each ask for an edit, in its order, with the edits that each one means. `about`: the
/// tracks it is about when it names none. `all_of_it`: it is an answer, so no sentence is taken for talk.
pub fn taken(project: &Project, message: &str, about: &[String], all_of_it: bool) -> Vec<Piece> {
    let mut taking = Taking { project, last: about.to_vec(), all_of_it };
    let mut out = Vec::new();
    for piece in sentences(message) {
        let sentence = rx!(r"\A(?:[-*\u{2022}]|\d+[.)])\s+").sub_first(piece.trim(), |_| String::new());
        let long = sentence.chars().count() > LONGEST;
        if !sentence.is_empty() && !long && (all_of_it || !of_code().has(&sentence)) {
            taking.sentence(&sentence, &mut out);
        }
    }
    let level: HashSet<String> = out
        .iter()
        .flat_map(|row| &row.edits)
        .filter(|e| does(e) == "level")
        .map(|e| text(e, "track").to_owned())
        .collect();
    // Why, not what.
    let too = rx!(r"(?i)\btoo (?:loud|quiet|soft|low|high|much)\b|\bn[o']t loud enough\b");
    let told = |row: &Piece| row.said.is_some() && names_of(row.said.as_ref()).iter().any(|name| level.contains(name));
    out.retain(|row| !row.edits.is_empty() || !(too.has(&row.was) && told(row)));
    out
}

/// A pair to train on: an order in plain words, and the edits that it means.
fn pair(names: &[String], said: &Said, ops: &[Edit]) -> Row {
    let plainly = |op: &Edit| -> Edit {
        op.iter()
            .map(|(k, v)| (k.clone(), if v.is_f64() { whole(v.as_f64().unwrap_or(0.0)) } else { v.clone() }))
            .collect()
    };
    let ops: Vec<Edit> = ops.iter().map(plainly).collect();
    let mut messages: Vec<Value> =
        say_daw::messages(said).iter().map(|(role, content)| json!({"role": role, "content": content})).collect();
    messages.push(json!({"role": "assistant", "content": py::compact(&json!({"edits": ops}))}));
    edit(json!({"text": said.asked, "names": names, "do": ops.first().map_or("", |op| does(op)), "messages": messages}))
}

/// The pairs to train on that a message and its right edits make: {"text", "names", "messages", "do"}. One for each piece
/// whose words say all that is right for its tracks. The model copies numbers and never makes one up, so for "make it
/// quieter", answered with 3 dB, there is no pair.
pub fn examples_of(project: &Project, message: &str, edits: &[Edit], about: &[String]) -> Vec<Row> {
    let left: Vec<String> = edits.iter().map(key).collect();
    let names: Vec<String> = project.tracks().iter().map(|t| named(t).to_owned()).collect();
    let all = taken(project, message, about, false);
    if let [only] = edits
        && matches!(does(only), "ask" | "cannot")
    {
        let asked: Vec<&Said> =
            all.iter().filter_map(|row| row.said.as_ref()).filter(|said| !said.tracks.is_empty()).collect();
        return if let [said] = asked.as_slice() { vec![pair(&names, said, edits)] } else { Vec::new() };
    }
    let pieces: Vec<Piece> = all.into_iter().filter(|row| !row.rows.is_empty()).collect();
    // The first of the longest: the likeliest.
    let fits = |piece: &Piece| -> Option<Reading> {
        let right = piece.rows.iter().filter(|row| row.whole.iter().all(|e| left.contains(&key(e))));
        right
            .fold(None, |best: Option<&Reading>, row| match best {
                Some(best) if best.whole.len() >= row.whole.len() => Some(best),
                _ => Some(row),
            })
            .cloned()
    };
    // The tracks that need more than what is said of them.
    let open_for = |pieces: &[Piece]| -> HashSet<String> {
        let told: HashSet<String> =
            pieces.iter().filter_map(&fits).flat_map(|row| row.whole.iter().map(key).collect::<Vec<_>>()).collect();
        let open = edits.iter().filter(|e| !told.contains(&key(e)));
        open.map(|e| e.get("track").map_or_else(|| "None".into(), py::text_of)).collect()
    };
    let needs =
        |more: &HashSet<String>, piece: &Piece| names_of(piece.said.as_ref()).iter().any(|name| more.contains(name));
    let more = open_for(&pieces);
    let mut smaller = Vec::new();
    for piece in pieces {
        // Of "drop the hats 3 dB, and mute the clap" one half can be right by itself.
        let parts =
            if fits(&piece).is_none() || needs(&more, &piece) { clauses(&piece.text, project) } else { Vec::new() };
        if parts.len() > 1 {
            smaller.extend(parts.into_iter().map(|part| read(project, part)));
        } else {
            smaller.push(piece);
        }
    }
    let more = open_for(&smaller);
    let mut out = Vec::new();
    for piece in &smaller {
        if let (Some(row), Some(said)) = (fits(piece), &piece.said)
            && !needs(&more, piece)
        {
            out.push(pair(&names, said, &row.edits));
        }
    }
    out
}

/// Each name once.
pub fn unique(names: impl IntoIterator<Item = String>) -> Vec<String> {
    once(names)
}
