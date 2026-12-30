//! Edits to a project, one line each (`zpkt.daw.edits`, where the lines are explained). What cannot be done is said in
//! the words that Python uses.

use std::sync::LazyLock;

use regex::Regex;
use serde_json::{Map, Value, json};
use zpkt_base::json::sha;
use zpkt_base::project::{dict, get, list, number, quoted, text, yes};
use zpkt_base::{Error, Project, Result};

use crate::importer::{order, sort_notes, sorted};
use crate::py::{self, Num};
use crate::xml::Tree;
use crate::{importer, names, notes, parts, song, time, turns};
use zpkt_base::plan;

pub const AS_IS: &str = "as is";
pub const BEFORE: f64 = -63072000.0; // where Live puts the point that says what the value is before the first one
/// What makes a track one stem of Live's, fader and all.
pub const MIXER_FLAGS: [&str; 4] = ["mixer automation", "track delay", "frozen", "clip envelopes"];

fn regex(pattern: &str) -> Regex {
    Regex::new(pattern).expect("a pattern of ours")
}

static ARRANGE: LazyLock<Regex> =
    LazyLock::new(|| regex(r"^(?P<track>.+?):\s+(?P<verb>cut|move|copy|audio|notes|clips)\b\s*(?P<rest>.*)$"));
static COPIES: LazyLock<Regex> = LazyLock::new(|| {
    regex(r"^(?P<begin>\S+) (?P<end>\S+) to (?P<to>\S+)(?: until (?P<until>\S+))?(?: on (?P<on>.+))?$")
});
const MOST_COPIES: f64 = 4000.0;
static NOTE: LazyLock<Regex> = LazyLock::new(|| regex(r"^(\d+)@([\d.]+)\+([\d.]+)(?:v([\d.]+))?$"));
static DRAW: LazyLock<Regex> = LazyLock::new(|| regex(r"^(?P<target>[^:=@]+)@(?P<points>(?:\s+\S+:\S+)*)\s*$"));

pub(crate) fn no<T>(line: &str, why: impl std::fmt::Display) -> Result<T> {
    Err(Error(format!("{}: {why}", quoted(line))))
}

/// A level: "-6dB", a plain gain, or "-inf".
pub fn gain(text: &str) -> Result<f64> {
    let word = py::strip(text).to_lowercase().replace(' ', "");
    if matches!(word.as_str(), "-inf" | "-infdb" | "off") {
        return Ok(0.0);
    }
    match word.strip_suffix("db") {
        Some(level) => py::finite(level).map(|level| zpkt_dsp::pow(10.0, level / 20.0)).and_then(whole_number),
        None => py::finite(&word),
    }
}

/// Python refuses a power that is past every number.
fn whole_number(value: f64) -> Result<f64> {
    if value.is_finite() { Ok(value) } else { Err("a level past every number".into()) }
}

/// A number that is held to a range next, so it may be without end.
fn any_number(text: &str) -> Result<f64> {
    py::float(text).filter(|value| value.is_infinite()).map_or_else(|| py::finite(text), Ok)
}

/// "on" or "off".
pub fn switch(text: &str) -> Result<bool> {
    match py::strip(text).to_lowercase().as_str() {
        "true" | "on" | "yes" | "1" => Ok(true),
        "false" | "off" | "no" | "0" => Ok(false),
        _ => Err(Error(format!("{} is not on or off", quoted(text)))),
    }
}

/// `<track>.<field>=<value>` or `<track>/<device>.<field>=<value>`, taken apart.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Edit {
    pub track: String,
    pub device: Option<String>,
    pub field: String,
    pub value: String,
}

pub fn parse(line: &str) -> Result<Edit> {
    let strip = |text: &str| py::strip(text).to_owned();
    let taken = line.split_once('=').and_then(|(left, value)| {
        let (target, field) = py::strip(left).rsplit_once('.')?;
        (!target.is_empty() && !field.is_empty()).then_some((target, field, value))
    });
    let Some((target, field, value)) = taken else {
        return Err(Error(format!("{} is not an edit: write <track>.<field>=<value>", quoted(line))));
    };
    let (track, device) = target.split_once('/').unwrap_or((target, ""));
    let device = Some(strip(device)).filter(|device| !device.is_empty());
    Ok(Edit { track: strip(track), device, field: strip(field), value: strip(value) })
}

/// Is this the device's place, as somebody wrote it?
fn at_index(device: &Value, key: &str) -> bool {
    get(device, "index").as_i64().is_some_and(|index| index.to_string() == *key)
}

/// Is this the device that somebody named: by its name, its place, or what Live calls its kind?
pub(crate) fn placed(device: &Value, key: &str) -> bool {
    let shown = match text(device, "tag") {
        "Eq8" => "EQ Eight",
        "StereoGain" => "Utility",
        "Compressor2" => "Compressor",
        _ => "",
    };
    text(device, "name") == key || at_index(device, key) || (!shown.is_empty() && shown == key)
}

/// Where in a list of a track the one device is that somebody named, by its name or its place.
pub fn device_at(track: &Value, key: &str) -> Result<usize> {
    let devices = list(track, "devices");
    let named = |device: &Value| text(device, "name") == key || at_index(device, key);
    let found: Vec<usize> = (0..devices.len()).filter(|at| named(&devices[*at])).collect();
    if let [one] = found[..] {
        return Ok(one);
    }
    let names: Vec<String> = devices.iter().map(shown).collect();
    let (track, n) = (text(track, "name"), found.len());
    Err(Error(format!("{track} has {n} devices called {}: {}", quoted(key), names.join(", "))))
}

fn shown(device: &Value) -> String {
    format!("{} {}", device["index"], text(device, "name"))
}

// ---- the arrangement ---------------------------------------------------------------------------------------------------

/// What the clip plays in beats [start, end), as a clip of its own.
pub fn part(clip: &Value, start: Num, end: Num, tempo: f64) -> Result<Value> {
    let (from, until) = (Num::of(clip, "start")?, Num::of(clip, "end")?);
    let (start, end) = (start.max(from), end.min(until));
    let (head, tail) = (start - from, until - end);
    let mut out = clip.clone();
    out["start"] = start.into();
    out["end"] = end.into();
    if text(clip, "kind") == "midi" {
        // The notes it plays there, loops played out.
        out["loop_start"] = 0.0.into();
        out["loop_end"] = (end - start).into();
        out["start_rel"] = 0.0.into();
        out["loop_on"] = false.into();
        out["notes"] = notes::expand([clip], start, end)?.into();
        return Ok(out);
    }
    if head.get() != 0.0 {
        out["edge_in"] = true.into();
        out["fade_in"] = 0.0.into();
    }
    if tail.get() != 0.0 {
        out["edge_out"] = true.into();
        out["fade_out"] = 0.0.into();
    }
    let (first, last) = (Num::of(clip, "from_s")?, Num::of(clip, "to_s")?);
    if !yes(clip, "warped") {
        // The file's seconds, at the clip's speed.
        let speed = Num::Float(60.0 / tempo * zpkt_dsp::pow(2.0, number(clip, "pitch") / 12.0));
        out["from_s"] = (first + head * speed).into();
        out["to_s"] = (last - tail * speed).into();
    } else if yes(clip, "loop") {
        // The loop stays; the clip starts further into it.
        let round = last - first;
        let into = Num::of(clip, "rel")? + head;
        if round.get() == 0.0 {
            return Err("a loop without a length".into());
        }
        out["rel"] = match (into, round) {
            (Num::Int(into), Num::Int(round)) => {
                let left = into % round;
                Num::Int(if left != 0 && (left < 0) != (round < 0) { left + round } else { left })
            }
            (into, round) => Num::Float(py::modulo(into.get(), round.get())),
        }
        .into();
    } else {
        // The clip's own beats.
        out["from_s"] = (first + head).into();
        out["to_s"] = (last - tail).into();
    }
    Ok(out)
}

fn clear(track: &mut Value, start: Num, end: Num, tempo: f64) -> Result<()> {
    let mut kept = Vec::new();
    for clip in list(track, "clips") {
        let (from, until) = (Num::of(clip, "start")?, Num::of(clip, "end")?);
        if until.get() <= start.get() || from.get() >= end.get() {
            kept.push(clip.clone());
            continue;
        }
        if from.get() < start.get() {
            kept.push(part(clip, from, start, tempo)?);
        }
        if until.get() > end.get() {
            kept.push(part(clip, end, until, tempo)?);
        }
    }
    track["clips"] = kept.into();
    Ok(())
}

fn numbers<const N: usize>(line: &str, words: &[&str]) -> Result<[f64; N]> {
    let read: Option<Vec<f64>> = words.iter().take(N).map(|word| py::finite(word).ok()).collect();
    match read.and_then(|read| read.try_into().ok()) {
        Some(read) => Ok(read),
        None => no(line, format!("{N} beat(s) are needed")),
    }
}

fn audio(line: &str, words: &[&str], tempo: f64) -> Result<Value> {
    let [at] = numbers(line, words)?;
    let (mut length, mut level, mut pitch, mut name) = (None, "1", "0", Vec::new());
    for word in &words[1..] {
        match word.split_once('=') {
            Some(("length", said)) => length = Some(said),
            Some(("gain", said)) => level = said,
            Some(("pitch", said)) => pitch = said,
            _ => name.push(*word),
        }
    }
    let file = name.join(" ");
    let info = match zpkt_base::audio::info(std::path::Path::new(&file)) {
        Ok(info) => info,
        Err(why) => return no(line, format!("{} is not a sound file ({why})", quoted(&file))),
    };
    let pitch = py::finite(pitch)?;
    let speed = zpkt_dsp::pow(2.0, pitch / 12.0);
    let whole = info.frames as f64 / info.rate as f64 / speed * tempo / 60.0;
    let beats = length.map(py::finite).transpose()?.map_or(whole, |asked| if whole < asked { whole } else { asked });
    Ok(dict([
        ("kind", "audio".into()),
        ("name", file.rsplit('/').next().unwrap_or("").into()),
        ("start", at.into()),
        ("end", (at + beats).into()),
        ("file", file.as_str().into()),
        ("warped", false.into()),
        ("mode", 0.into()),
        ("from_s", 0.0.into()),
        ("to_s", (beats * 60.0 / tempo * speed).into()),
        ("gain", gain(level)?.into()),
        ("pitch", pitch.into()),
        ("fade_in", 0.0.into()),
        ("fade_out", 0.0.into()),
        ("edge_in", true.into()),
        ("edge_out", true.into()),
        ("off", false.into()),
        ("fades", true.into()),
        ("loop", false.into()),
        ("rel", 0.0.into()),
        ("bpm", Value::Null),
        ("at_s", 0.0.into()),
        ("free", (pitch != 0.0).into()),
        ("stretchable", false.into()),
        ("plain", true.into()),
    ]))
}

/// What plays in some beats of a track, again and again, or onto another track.
fn copies(project: &mut Project, from: usize, line: &str, rest: &str) -> Result<()> {
    let Some(hit) = COPIES.captures(rest) else {
        return no(line, "write copy <from> <until> to <beat> until <beat> on <track>");
    };
    let [start, end, to] = numbers(line, &[&hit["begin"], &hit["end"], &hit["to"]])?;
    let until = match hit.name("until") {
        Some(said) => numbers::<1>(line, &[said.as_str()])?[0],
        None => to + end - start,
    };
    let goal = match hit.name("on") {
        Some(name) => named(project, name.as_str()),
        None => named(project, text(&project.tracks()[from], "name")),
    };
    let Some(goal) = goal else { return no(line, format!("no track {}", quoted(&hit["on"]))) };
    let kind = text(&project.tracks()[goal], "kind");
    if kind != text(&project.tracks()[from], "kind") {
        return no(line, format!("{} is a {kind} track", text(&project.tracks()[goal], "name")));
    }
    if end <= start || until <= to {
        return no(line, "it would have no length");
    }
    if (until - to) / (end - start) > MOST_COPIES {
        return no(line, format!("more than {MOST_COPIES} copies"));
    }
    let tempo = project.tempo();
    let mut taken = Vec::new();
    for clip in list(&project.tracks()[from], "clips") {
        if number(clip, "end") > start && number(clip, "start") < end {
            taken.push(part(clip, start.into(), end.into(), tempo)?);
        }
    }
    let goal = &mut project.tracks_mut()[goal];
    clear(goal, to.into(), until.into(), tempo)?;
    let (mut place, mut count, mut made) = (to, 0.0, Vec::new());
    while place < until {
        for one in &taken {
            let mut clip = one.clone();
            for side in ["start", "end"] {
                clip[side] = (number(one, side) + place - start).into();
            }
            if number(&clip, "start") >= until {
                continue;
            }
            if number(&clip, "end") > until {
                clip = part(&clip, Num::of(&clip, "start")?, until.into(), tempo)?;
            }
            made.push(clip);
        }
        count += 1.0;
        place = to + count * (end - start);
    }
    if let Some(clips) = goal["clips"].as_array_mut() {
        clips.extend(made);
        clips.sort_by(|a, b| order(number(a, "start"), number(b, "start")));
    }
    goal["clips_edited"] = true.into();
    Ok(())
}

fn midi(line: &str, words: &[&str]) -> Result<Value> {
    let [start, end] = numbers(line, words)?;
    let mut notes = Vec::new();
    for word in &words[2..] {
        let Some(hit) = NOTE.captures(word) else {
            return no(
                line,
                format!("{} is not a note: write pitch@beat+length, or pitch@beat+lengthv100", quoted(word)),
            );
        };
        let velocity = hit.get(4).map_or("100", |hit| hit.as_str());
        notes.push(json!([py::int(&hit[1])?, py::finite(&hit[2])?, py::finite(&hit[3])?, py::finite(velocity)?]));
    }
    sort_notes(&mut notes);
    Ok(dict([
        ("kind", "midi".into()),
        ("name", "".into()),
        ("start", start.into()),
        ("end", end.into()),
        ("loop_start", 0.0.into()),
        ("loop_end", (end - start).into()),
        ("start_rel", 0.0.into()),
        ("loop_on", false.into()),
        ("off", false.into()),
        ("notes", notes.into()),
    ]))
}

/// The track's clips, a line each.
pub fn listed(track: &Value) -> Vec<String> {
    let clips = list(track, "clips").iter();
    clips
        .map(|clip| {
            let kind = text(clip, "kind");
            let what = if kind == "midi" {
                format!("{} notes", list(clip, "notes").len())
            } else {
                text(clip, "file").rsplit('/').next().unwrap_or("").to_owned()
            };
            let off = if yes(clip, "off") { " (off)" } else { "" };
            format!("{}-{} {kind} {what}{off}", py::g(number(clip, "start")), py::g(number(clip, "end")))
        })
        .collect()
}

/// One edit of a track's clips.
fn arrange(track: &mut Value, tempo: f64, line: &str, verb: &str, rest: &str) -> Result<()> {
    if verb == "clips" {
        return Ok(());
    }
    let words = py::words(rest);
    let (name, kind) = (text(track, "name").to_owned(), text(track, "kind").to_owned());
    if !matches!(kind.as_str(), "audio" | "midi") {
        return no(line, format!("{name} is a {kind} track: it has no clips"));
    }
    match verb {
        "cut" => {
            let [start, end] = numbers(line, &words)?;
            clear(track, start.into(), end.into(), tempo)?;
        }
        "move" | "copy" => {
            if words.len() != 4 || words[2] != "to" {
                return no(line, format!("write {verb} <from> <until> to <beat>"));
            }
            let [start, end] = numbers(line, &words)?;
            let [to] = numbers(line, &words[3..])?;
            let mut taken = Vec::new();
            for clip in list(track, "clips") {
                if number(clip, "end") > start && number(clip, "start") < end {
                    taken.push(part(clip, start.into(), end.into(), tempo)?);
                }
            }
            if verb == "move" {
                clear(track, start.into(), end.into(), tempo)?;
            }
            clear(track, to.into(), (to + end - start).into(), tempo)?;
            for mut clip in taken {
                for side in ["start", "end"] {
                    clip[side] = (number(&clip, side) + to - start).into();
                }
                track["clips"].as_array_mut().into_iter().for_each(|clips| clips.push(clip.take()));
            }
        }
        _ => {
            let new = if verb == "audio" { audio(line, &words, tempo)? } else { midi(line, &words)? };
            if text(&new, "kind") != kind {
                return no(line, format!("{name} is a {kind} track"));
            }
            let (start, end) = (Num::of(&new, "start")?, Num::of(&new, "end")?);
            if end.get() <= start.get() {
                return no(line, "the clip would have no length");
            }
            clear(track, start, end, tempo)?;
            track["clips"].as_array_mut().into_iter().for_each(|clips| clips.push(new.clone()));
        }
    }
    if let Some(clips) = track["clips"].as_array_mut() {
        clips.sort_by(|a, b| order(number(a, "start"), number(b, "start")));
    }
    track["clips_edited"] = true.into(); // no longer the set's own clips
    Ok(())
}

// ---- envelopes ---------------------------------------------------------------------------------------------------------

/// Why a word is no value: it does not read as one, or it does and the control cannot do it.
enum Bad {
    Word,
    Said(Error),
}

type Read<'a> = &'a dyn Fn(&str) -> std::result::Result<Value, Bad>;

/// The points of a drawn envelope as the importer keeps one, and before them the point that Live puts before the song.
fn points(line: &str, text: &str, read: Read) -> Result<Vec<Value>> {
    let mut points: Vec<Value> = Vec::new();
    for word in py::words(text) {
        let (beat, value) = word.split_once(':').unwrap_or((word, ""));
        let made = py::finite(beat).map_err(|_| Bad::Word).and_then(|beat| Ok((beat, read(value)?)));
        let (beat, value) = match made {
            Ok(made) => made,
            Err(Bad::Said(why)) => return Err(why),
            Err(Bad::Word) => return no(line, format!("{} is not a point: write <beat>:<value>", quoted(word))),
        };
        if points.last().is_some_and(|last| beat < last[0].as_f64().unwrap_or_default()) {
            let why = format!("the points must go on in time ({} is before the one before it)", quoted(word));
            return no(line, why);
        }
        points.push(json!([beat, value]));
    }
    if let Some(first) = points.first() {
        points.insert(0, json!([BEFORE, first[1]]));
    }
    Ok(points)
}

fn within(
    line: &str,
    low: f64,
    high: f64,
    read: fn(&str) -> Result<f64>,
) -> impl Fn(&str) -> std::result::Result<Value, Bad> {
    move |word| {
        let value = read(word).map_err(|_| Bad::Word)?;
        if !(low..=high).contains(&value) {
            let range = format!("({} to {})", py::g(low), py::g(high));
            let why = format!("{}: {} is outside what the control can do {range}", quoted(line), quoted(word));
            return Err(Bad::Said(Error(why)));
        }
        Ok(value.into())
    }
}

fn on_or_off(word: &str) -> std::result::Result<Value, Bad> {
    switch(word).map(Value::Bool).map_err(Bad::Said)
}

pub(crate) fn object(value: &mut Value) -> &mut Map<String, Value> {
    if !value.is_object() {
        *value = json!({});
    }
    value.as_object_mut().expect("it was made one")
}

/// `send3` as 3.
fn send_number(field: &str) -> Option<usize> {
    let digits = field.strip_prefix("send")?;
    let good = !digits.is_empty() && digits.bytes().all(|byte| byte.is_ascii_digit());
    good.then(|| digits.parse().ok()).flatten()
}

/// An envelope on the track's fader, balance, switch or a send.
fn draw_mixer(project: &mut Project, at: usize, line: &str, field: &str, text_of: &str) -> Result<()> {
    let track = &project.tracks()[at];
    let name = text(track, "name");
    let stem = list(track, "flags").iter().filter_map(Value::as_str);
    if let Some(flag) = stem.into_iter().find(|flag| MIXER_FLAGS.iter().any(|start| flag.starts_with(start))) {
        return no(line, format!("{name} is played by Live as one stem ({flag}), mixer and all"));
    }
    let kind = text(track, "kind");
    let send = send_number(field);
    let events = if field == "volume" {
        points(line, text_of, &within(line, 0.0, 2.0, gain))?
    } else if field == "pan" {
        points(line, text_of, &within(line, -1.0, 1.0, any_number))?
    } else if field == "on" && kind != "main" {
        points(line, text_of, &on_or_off)?
    } else if let Some(number) = send.filter(|n| (1..=list(track, "sends").len()).contains(n))
        && !matches!(kind, "main" | "return")
    {
        if let Some(back) = project.returns().get(number - 1).filter(|back| yes(back, "pre")) {
            return no(line, format!("{} is set to Pre: such a send is Live's", text(back, "name")));
        }
        points(line, text_of, &within(line, 0.0, 1.0, gain))?
    } else {
        return no(line, "an envelope can be drawn on a track's volume, pan, on or send<N>");
    };
    let track = &mut project.tracks_mut()[at];
    let (home, name) = match send {
        Some(number) => ("send_moves", (number - 1).to_string()),
        None => ("moves", field.to_owned()),
    };
    let there = !events.is_empty();
    let held = object(object(track).entry(home).or_insert_with(|| json!({})));
    held.shift_remove(&name);
    if there {
        held.insert(name, events.into());
        if field == "on" {
            track["on"] = true.into(); // at some point of the song, as the importer says it
        }
    }
    for key in ["moves", "send_moves"] {
        if !yes(track, key) {
            object(track).shift_remove(key);
        }
    }
    note(track, field, there);
    Ok(())
}

/// What was drawn here is the project's only: the write-back says so.
pub(crate) fn note(owner: &mut Value, what: &str, there: bool) {
    let mut drawn: Vec<Value> = list(owner, "drawn").iter().filter(|held| *held != what).cloned().collect();
    if there {
        drawn.push(what.into());
    }
    object(owner).shift_remove("drawn");
    if !drawn.is_empty() {
        owner["drawn"] = drawn.into();
    }
}

/// What an envelope of a device moves: `param3`, or where in the device's XML it is.
fn moved(one: &Value) -> Option<String> {
    match one.get("param") {
        Some(param) => Some(format!("param{param}")),
        None => one["path"].as_str().map(str::to_owned),
    }
}

/// An envelope on a device's switch or on one of its settings. One that the renderer cannot play is refused.
fn draw_device(project: &Project, device: &mut Value, line: &str, field: &str, text_of: &str) -> Result<()> {
    let tree = Tree::parse(&project.blob(text(device, "xml"))?)?;
    let dev = tree.root();
    let kind = text(device, "kind");
    let param = field.strip_prefix("param").filter(|n| !n.is_empty() && n.chars().all(char::is_numeric));
    let mut new = json!({"path": field, "events": [], "step": true});
    if field == "on" {
        new["path"] = "On".into();
        new["events"] = points(line, text_of, &on_or_off)?.into();
    } else if let Some(param) = param.filter(|_| matches!(kind, "vst2" | "vst3")) {
        let events = points(line, text_of, &within(line, 0.0, 1.0, any_number))?;
        new = json!({"path": null, "events": events, "step": false, "param": py::int(param)?, "range": [0.0, 1.0]});
    } else {
        let plain = field.chars().all(|ch| ch.is_alphanumeric() || matches!(ch, '_' | '.' | '/')) && !field.is_empty();
        let found = if plain { dev.findall_any(field).unwrap_or_default() } else { Vec::new() };
        let one = if let [one] = found[..] { Some(one) } else { None };
        let manual = one.filter(|one| one.find("AutomationTarget").is_some()).and_then(|one| one.find("Manual"));
        let (Some(one), Some(manual)) = (one, manual) else {
            let name = text(device, "name");
            return no(line, format!("{name} has no setting {} an envelope can be drawn on", quoted(field)));
        };
        let switched = matches!(manual.get("Value"), Some("true" | "false"));
        let read = |word: &str| {
            if switched { on_or_off(word) } else { setting(line, dev.tag(), field, word).map(Value::from) }
        };
        new["events"] = points(line, text_of, &read)?.into();
        new["step"] = one.find("ModulationTarget").is_none().into(); // a switch or a choice only jumps
    }
    let there = yes(&new, "events");
    let instead = new["param"].as_i64().filter(|_| there);
    let mut moves: Vec<Value> =
        list(device, "automation").iter().filter(|one| moved(one) != moved(&new)).cloned().collect();
    if there {
        moves.push(new);
    }
    let ours = kind == "live" && !get(device, "native").is_null() && text(device, "tag") != "DrumGroupDevice";
    let any = !moves.is_empty();
    for key in ["followed", "switch", "fade_s", "moves", "automation"] {
        object(device).shift_remove(key);
    }
    device["automated"] = any.into();
    importer::followed(device, dev, moves, ours, project.tempo())?;
    if !any {
        object(device).shift_remove("automation");
    }
    let mut stands = device.clone();
    stands["substitute"] = true.into();
    if (any && !yes(device, "followed")) || !plan::hosted(&stands) {
        let why = if any {
            "the renderer has no rule for it (README, Automation)"
        } else {
            "Live would still play the set's"
        };
        return no(line, format!("{why}, and Live does not know of an envelope drawn here"));
    }
    if let Some(param) = instead {
        turns::drop_param(device, param);
    }
    note(device, field, there);
    Ok(())
}

/// A device's number as the set keeps it. "-6dB" is fine where the set keeps dB, or a gain.
fn setting(line: &str, tag: &str, path: &str, said: &str) -> std::result::Result<f64, Bad> {
    static BAND: LazyLock<Regex> = LazyLock::new(|| regex(r"^Bands\.\d/Parameter[AB]/Gain$"));
    let word = py::strip(said).to_lowercase();
    let Some(level) = word.strip_suffix("db") else { return py::finite(&word).map_err(|_| Bad::Word) };
    if (tag == "Eq8" && (path == "GlobalGain" || BAND.is_match(path))) || (tag == "Compressor2" && path == "Gain") {
        return py::finite(level).map_err(|_| Bad::Word);
    }
    if (tag == "StereoGain" && path == "Gain") || (tag == "Compressor2" && path == "Threshold") {
        return gain(&word).map_err(|_| Bad::Word);
    }
    let why = format!("{}: {path} is not kept in dB: write the number as the set has it", quoted(line));
    Err(Bad::Said(Error(why)))
}

/// A device on a pad of one of the track's Drum Racks.
pub(crate) struct OnPad {
    /// Which of the track's devices the rack is.
    pub rack: usize,
    /// Where the device is, from the track's rack on, as a JSON pointer.
    pub place: String,
    /// "<pad>/<device>".
    pub name: String,
    pub own: String,
}

pub(crate) fn on_pads(track: &Value) -> Vec<OnPad> {
    fn inside(rack: &Value, at: usize, place: &str, before: &str, out: &mut Vec<OnPad>) {
        for (k, pad) in list(rack, "pads").iter().enumerate() {
            let name = format!("{before}{}/", text(pad, "name"));
            let here = format!("{place}/pads/{k}");
            for (i, device) in list(pad, "devices").iter().enumerate() {
                let own = text(device, "name").to_owned();
                let place = format!("{here}/devices/{i}");
                out.push(OnPad { rack: at, place, name: format!("{name}{own}"), own });
            }
            if let Some(rack) = pad.get("rack") {
                inside(rack, at, &format!("{here}/rack"), &name, out);
            }
        }
    }
    let mut out = Vec::new();
    for (at, device) in list(track, "devices").iter().enumerate() {
        if let Some(rack) = device.get("rack") {
            inside(rack, at, "/rack", "", &mut out);
        }
    }
    out
}

/// One envelope: `<track>.<field>@ points` or `<track>/<device>.<setting>@ points`.
fn draw(project: &mut Project, line: &str, target: &str, text_of: &str) -> Result<()> {
    let target = py::strip(target);
    let slash = target.split_once('/');
    let (name, rest) = slash.unwrap_or_else(|| target.rsplit_once('.').unwrap_or(("", target)));
    let name = py::strip(name);
    let Some(at) = named(project, name) else { return no(line, format!("no track {}", quoted(name))) };
    if slash.is_none() {
        return draw_mixer(project, at, line, py::strip(rest), text_of);
    }
    let track = &project.tracks()[at];
    let pads = on_pads(track);
    // A device's name may hold a dot, and so may a setting.
    for (dot, _) in rest.match_indices('.') {
        let (key, field) = (py::strip(&rest[..dot]), py::strip(&rest[dot + 1..]));
        let devices = list(track, "devices");
        let found: Vec<usize> = (0..devices.len()).filter(|i| placed(&devices[*i], key)).collect();
        if let [one] = found[..] {
            let mut device = devices[one].clone();
            draw_device(project, &mut device, line, field, text_of)?;
            project.tracks_mut()[at]["devices"][one] = device;
            return Ok(());
        }
        let inside: Vec<&OnPad> = pads.iter().filter(|pad| pad.own == key || pad.name == key).collect();
        if let ([], [one]) = (&found[..], &inside[..]) {
            let mut holder = devices[one.rack].clone();
            let Some(device) = holder.pointer_mut(&one.place) else { continue };
            draw_device(project, device, line, field, text_of)?;
            let (moves, any) = (sorted(device.get("automation").unwrap_or(&json!([]))), yes(device, "automation"));
            // Another sound of the rack too.
            let was = if yes(&holder, "print") { text(&holder, "print") } else { text(&holder, "xml") };
            holder["print"] = sha(format!("{was} {key} {moves}").as_bytes()).into();
            note(&mut holder, &format!("{key} {field}"), any);
            project.tracks_mut()[at]["devices"][one.rack] = holder;
            return Ok(());
        }
    }
    let names: Vec<String> =
        list(track, "devices").iter().map(shown).chain(pads.iter().map(|pad| pad.name.clone())).collect();
    let name = text(track, "name");
    no(line, format!("write <track>/<device>.<setting>@ points; {name} has: {}", names.join(", ")))
}

// ---- the whole ---------------------------------------------------------------------------------------------------------

/// Where the track of this name is.
pub fn named(project: &Project, name: &str) -> Option<usize> {
    project.tracks().iter().position(|track| text(track, "name") == name)
}

/// `<track>: <verb> ...`: the track and the verb of an edit of clips.
pub fn arranges(line: &str) -> Option<(&str, &str)> {
    let hit = ARRANGE.captures(line)?;
    Some((hit.name("track")?.as_str(), hit.name("verb")?.as_str()))
}

/// The same, with what is behind the verb.
pub(crate) fn arranged(line: &str) -> Option<(&str, &str, &str)> {
    let hit = ARRANGE.captures(line)?;
    Some((hit.name("track")?.as_str(), hit.name("verb")?.as_str(), hit.name("rest")?.as_str()))
}

/// Does the line draw an envelope?
pub(crate) fn draws(line: &str) -> bool {
    !parts::is_part(line) && !ARRANGE.is_match(line) && DRAW.is_match(line)
}

/// Make one edit in the project's data. Answers the line as it is kept: one that makes the same again.
pub fn change(project: &mut Project, line: &str) -> Result<String> {
    let line = py::strip(line);
    if names::is_one(line) {
        return names::change(project, line);
    }
    if time::is_one(line) {
        return time::change(project, line);
    }
    if let Some((track, rest, value)) = device_line(line)
        && let Some(at) = named(project, track)
    {
        return turns::turn(project, at, line, rest, value);
    }
    make(project, line)?;
    Ok(line.to_owned())
}

/// `<track>/<device>.<knob>=<value>` as the track, `<device>.<knob>` and the value. A device's switch is none.
fn device_line(line: &str) -> Option<(&str, &str, &str)> {
    if line.starts_with("+track") || parts::is_device(line) || ARRANGE.is_match(line) || DRAW.is_match(line) {
        return None;
    }
    let (left, value) = line.split_once('=')?;
    let (track, rest) = left.split_once('/')?;
    let (_, field) = rest.rsplit_once('.')?;
    (py::strip(field) != "on").then_some((py::strip(track), rest, py::strip(value)))
}

fn make(project: &mut Project, line: &str) -> Result<()> {
    if line.starts_with("+track") {
        return parts::add_track(project, line);
    }
    if parts::is_device(line) {
        return parts::add_device(project, line);
    }
    if let Some(hit) = ARRANGE.captures(line) {
        let Some(at) = named(project, &hit["track"]) else {
            return no(line, format!("no track {}", quoted(&hit["track"])));
        };
        let words = py::words(&hit["rest"]);
        let takes = matches!(text(&project.tracks()[at], "kind"), "audio" | "midi");
        if &hit["verb"] == "copy" && words.len() > 4 && takes {
            return copies(project, at, line, &words.join(" "));
        }
        let tempo = project.tempo();
        return arrange(&mut project.tracks_mut()[at], tempo, line, &hit["verb"], &hit["rest"]);
    }
    if let Some(hit) = DRAW.captures(line) {
        return draw(project, line, &hit["target"], &hit["points"]);
    }
    if let Some(bars) = line.strip_prefix("bars=") {
        let Ok(bars) = py::strip(bars).parse() else {
            return no(line, "write bars=64, or bars=0 for no length of its own");
        };
        let beats = if bars == 0 { 0.0 } else { song::beats(bars)? };
        project.data["beats"] = beats.into();
        return Ok(());
    }
    let edit = parse(line)?;
    let Some(at) = named(project, &edit.track) else { return no(line, format!("no track {}", quoted(&edit.track))) };
    let track = &mut project.tracks_mut()[at];
    let (field, value) = (edit.field.as_str(), edit.value.as_str());
    if let Some(device) = &edit.device {
        let on = switch(value)?;
        let device = device_at(track, device)?;
        track["devices"][device]["on"] = on.into();
        return Ok(());
    }
    match (field, send_number(field)) {
        ("volume", _) => track["volume"] = gain(value)?.into(),
        ("pan", _) => {
            // Python's `max(-1.0, min(1.0, value))`.
            let value = any_number(value)?;
            track["pan"] = if value >= 1.0 {
                1.0
            } else if value > -1.0 {
                value
            } else {
                -1.0
            }
            .into();
        }
        ("on", _) => track["on"] = switch(value)?.into(),
        (_, Some(number)) if (1..=list(track, "sends").len()).contains(&number) => {
            track["sends"][number - 1] = gain(value)?.into();
        }
        _ => return no(line, format!("{} is not volume, pan, on or send<N>", quoted(field))),
    }
    Ok(())
}

/// A copy of the project with the edits made. It shares the folder (blobs and cache) and is never saved.
pub fn apply<L: AsRef<str>>(project: &Project, lines: &[L]) -> Result<Project> {
    let mut variant = project.clone();
    for line in lines {
        change(&mut variant, line.as_ref())?;
    }
    Ok(variant)
}

/// Make the edits in the project itself, list them in it and save it.
pub fn keep<L: AsRef<str>>(project: &mut Project, lines: &[L]) -> Result<()> {
    let mut made = Vec::new();
    for line in lines {
        made.push(change(project, line.as_ref())?);
    }
    let told = |line: &String| arranges(line).is_none_or(|(_, verb)| verb != "clips");
    let lines: Vec<Value> = made.into_iter().filter(told).map(Value::from).collect();
    let held = object(&mut project.data).entry("edits").or_insert_with(|| json!([]));
    if let Some(held) = held.as_array_mut() {
        held.extend(lines);
    }
    project.save()?;
    Ok(())
}

/// The variants that a render was asked for, as (label, edits). `variant` is one variant each ("a.volume=-6dB;
/// b.on=false", or "as is"); `vary` is one edit with several values: a variant per value.
pub fn variants<V: AsRef<str>, W: AsRef<str>>(vary: &[V], variant: &[W]) -> Result<Vec<(String, Vec<String>)>> {
    let mut out = Vec::new();
    for text in variant.iter().map(AsRef::as_ref) {
        let lines: Vec<String> = if py::strip(text).to_lowercase() == AS_IS {
            Vec::new()
        } else {
            text.split(';').map(py::strip).filter(|part| !part.is_empty()).map(str::to_owned).collect()
        };
        let label = if lines.is_empty() { AS_IS.to_owned() } else { lines.join("; ") };
        out.push((label, lines));
    }
    for text in vary.iter().map(AsRef::as_ref) {
        let (left, values) = text.split_once('=').unwrap_or((text, ""));
        for value in values.split(',') {
            let line = format!("{}={}", py::strip(left), py::strip(value));
            out.push((line.clone(), vec![line]));
        }
    }
    for line in out.iter().flat_map(|(_, lines)| lines) {
        if !(line.starts_with("bars=")
            || names::is_one(line)
            || time::is_one(line)
            || ARRANGE.is_match(line)
            || parts::is_part(line)
            || DRAW.is_match(line))
        {
            parse(line)?;
        }
    }
    Ok(out)
}
