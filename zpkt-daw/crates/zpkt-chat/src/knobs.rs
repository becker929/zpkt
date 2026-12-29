//! A knob of a plug-in that is in the song already: "Decapitator's drive to 40%", "open the filter of the bass synth".
//!
//! A kind of edit of `zpkt daw chat` (`crate::kinds`). The plug-in itself says what its knobs are called and show
//! (`zpkt_project::knobs`), and `zpkt_project::turns` turns them. A knob is turned for the whole song.
//!
//! **What newly leaves this machine**, once "knobs" stands in `daw_chat_tells`: for the tracks that the message is about, the
//! names of their plug-ins and of at most 16 knobs each, with where each knob stands and what it goes from and to. No path, no
//! preset, no sample's or wavetable's name, no saved state and no sound: such a knob is left out (`Knobs::about`).
//!
//! ```text
//! {"do": "knob", "track": "Bass", "device": "Decapitator", "knob": "Drive", "to": "40 %"}      or "by": "+10 %"
//! ```

use std::collections::HashSet;

use serde_json::Value;
use zpkt_base::project::{get, list, text, truthy};
use zpkt_host::model;
use zpkt_project::{edits, knobs};
use zpkt_words::message::Message;
use zpkt_words::orders::Edit;
use zpkt_words::{Project, Row, py, rx};

use crate::kinds::Kind;
use crate::words::{rows, track_of, tracks};
use crate::{Wrong, checks, punch};

/// Plug-ins whose knobs are told for one message.
const MOST_PLUGS: usize = 8;
/// So many plug-ins are opened at once to be asked.
const AT_ONCE: usize = 4;
const PANS: &str = r#"The edit "pan" moves a whole track. A pan in this list moves only its part of the sound, such as one oscillator: that is a "knob"."#;
const LOOSE: [&str; 17] =
    ["a", "at", "bit", "by", "in", "it", "little", "more", "less", "of", "off", "on", "out", "the", "to", "turn", "up"];
/// Words in the names of plug-ins that people use for other things.
const GENERIC: [&str; 55] = [
    "audio",
    "band",
    "bass",
    "bit",
    "bus",
    "chorus",
    "clip",
    "clipper",
    "compressor",
    "crush",
    "delay",
    "desk",
    "dist",
    "distortion",
    "drum",
    "drums",
    "dynamics",
    "effect",
    "eq",
    "filter",
    "flanger",
    "free",
    "gain",
    "gate",
    "glue",
    "kick",
    "lead",
    "limiter",
    "master",
    "mix",
    "multi",
    "multiband",
    "native",
    "pad",
    "phaser",
    "plate",
    "pro",
    "reverb",
    "room",
    "sat",
    "saturator",
    "shaper",
    "sound",
    "stereo",
    "synth",
    "tape",
    "the",
    "transient",
    "tremolo",
    "tube",
    "utility",
    "verb",
    "vintage",
    "vocal",
    "wide",
];

fn words(text: &str) -> Vec<String> {
    rx!(r"\w+").words(text).into_iter().map(str::to_lowercase).collect()
}

/// Does the message name this plug-in: all of its name, or a word that is no other thing's?
fn is_named(message: &str, name: &str) -> bool {
    let (said, its) = (words(message), words(name));
    if its.is_empty() {
        return false;
    }
    let own = |word: &String| !GENERIC.contains(&word.as_str());
    let whole = said.windows(its.len()).any(|some| some == its);
    (whole && its.iter().any(own))
        || its.iter().any(|word| word.chars().count() > 3 && own(word) && said.contains(word))
}

fn plugs(track: &Value) -> impl Iterator<Item = &str> {
    list(track, "plugs").iter().filter_map(Value::as_str)
}

/// The tracks whose knobs the last message turned.
fn turned_last(before: &[Row]) -> Vec<String> {
    let last = before.last().map(|row| rows(row, "edits")).unwrap_or_default();
    let knob = |edit: &&Edit| edit.get("do").is_some_and(|does| does == "knob");
    last.iter().filter(knob).map(|edit| track_of(edit).to_owned()).collect()
}

/// The words that name the knobs that the last message turned.
fn words_of_turned(before: &[Row]) -> HashSet<String> {
    let last = before.last().map(|row| rows(row, "edits")).unwrap_or_default();
    let knob = |edit: &&Edit| edit.get("do").is_some_and(|does| does == "knob");
    last.iter()
        .filter(knob)
        .flat_map(|edit| long_words(edit.get("knob").and_then(Value::as_str).unwrap_or("")))
        .collect()
}

fn long_words(text: &str) -> HashSet<String> {
    let small = text.to_lowercase();
    small.split(|ch: char| !ch.is_ascii_lowercase()).filter(|word| word.len() > 2).map(str::to_owned).collect()
}

/// A knob as the model is told of it.
struct Shown {
    name: String,
    group: String,
    shows: String,
    goes: String,
}

/// The knobs of a plug-in that a message may be about.
struct Plug {
    track: String,
    key: String,
    /// Its name, and that of what it stands in for.
    called: String,
    knobs: Vec<Shown>,
}

/// Those of a track, or of the one of them that is called so. One that can't be opened has none.
fn asked(project: &Project, track: &str, device: Option<&str>, about: &str) -> Vec<Plug> {
    let Ok(own) = project.track(track) else { return vec![] };
    let Ok(all) = knobs::heard(project, own) else { return vec![] };
    let (some, blobs) =
        (all.iter().filter(|its| device.is_none_or(|key| its.is_called(key))), project.dir.join("blobs"));
    let ask = |its: &knobs::Heard| -> Option<Plug> {
        let read = knobs::of(&its.device, &blobs).ok()?;
        let turned: Vec<i64> = model::knobs(&its.device).iter().map(|knob| knob.0).collect();
        let shown = |knob: &knobs::Knob| Shown {
            name: knob.name.clone(),
            group: knob.group.clone(),
            shows: knob.shows.clone(),
            goes: knob.scale.range(),
        };
        let knobs: Vec<Shown> = read.about(about, &turned).into_iter().map(shown).collect();
        let plug = Plug { track: text(own, "name").into(), key: its.key(&all), called: its.called(), knobs };
        Some(plug).filter(|plug| !plug.knobs.is_empty())
    };
    let mut out = Vec::new();
    for few in some.collect::<Vec<_>>().chunks(AT_ONCE) {
        std::thread::scope(|scope| {
            let each: Vec<_> = few.iter().map(|its| scope.spawn(|| ask(its))).collect();
            out.extend(each.into_iter().filter_map(|one| one.join().ok().flatten()));
        });
    }
    out
}

/// The tracks that a message is about: those with a plug-in that it names, those that it names and what they play into, those of
/// the message before, or else all that are heard.
pub fn about(message: &str, song: &Row, before: Vec<String>) -> Vec<String> {
    let all: Vec<&Value> = tracks(song).iter().collect();
    let of = |name: &str| all.iter().rfind(|t| text(t, "name") == name).copied();
    let name = |t: &&Value| text(t, "name").to_owned();
    let with_named: Vec<String> =
        all.iter().filter(|t| plugs(t).any(|plug| is_named(message, plug))).map(name).collect();
    let its = checks::song_of(song);
    let mut out: Vec<String> = Vec::new();
    for hit in Message::new(&its, message).hits {
        for name in hit.names.into_iter().filter(|name| of(name).is_some()) {
            if !out.contains(&name) {
                out.push(name);
            }
        }
    }
    if !out.is_empty() {
        let mut at = 0;
        while at < out.len() {
            // it grows: the kick, its bus, and what that plays into
            let into = of(&out[at]).map(|t| text(t, "into")).unwrap_or_default();
            if of(into).is_some_and(|t| text(t, "kind") != "main") && !out.iter().any(|name| name == into) {
                out.push(into.to_owned());
            }
            at += 1;
        }
        let both: Vec<String> = out.iter().filter(|name| with_named.contains(name)).cloned().collect();
        return if both.is_empty() { out } else { both };
    }
    if !with_named.is_empty() {
        return with_named;
    }
    if !before.is_empty() {
        return before;
    }
    let has = |t: &&&Value| truthy(get(t, "plugs")) && truthy(get(t, "heard"));
    all.iter().filter(has).map(name).collect()
}

/// The plug-ins that the message is about with their knobs, and how many more there would be.
fn plugs_about(message: &str, project: &Project, song: &Row, before: &[Row]) -> (Vec<Plug>, usize) {
    let some = about(message, song, turned_last(before));
    let mut out: Vec<Plug> = some.iter().flat_map(|track| asked(project, track, None, message)).collect();
    let said: HashSet<String> = words(message).into_iter().filter(|word| !LOOSE.contains(&word.as_str())).collect();
    let named = |plug: &Plug| {
        let last = plug.called.rsplit('/').next().unwrap_or_default();
        is_named(message, &plug.key) || is_named(message, last)
    };
    let with_it = |plug: &Plug| plug.knobs.iter().any(|knob| words(&knob.name).iter().any(|word| said.contains(word)));
    // a plug-in without the knob that the message names is none of the model's business
    if out.iter().any(named) {
        out.retain(named);
    } else if out.iter().any(with_it) {
        out.retain(with_it);
    }
    let more = out.len().saturating_sub(MOST_PLUGS);
    out.truncate(MOST_PLUGS);
    (out, more)
}

/// What a knob shows now, "" where that cannot be said.
fn place(project: &Project, track: &str, device: &str, knob: &str) -> String {
    let low = knob.to_lowercase();
    for one in asked(project, track, Some(device), knob).into_iter().flat_map(|plug| plug.knobs) {
        if low == one.name.to_lowercase() || low == format!("{} ({})", one.name, one.group).to_lowercase() {
            return one.shows;
        }
    }
    String::new()
}

/// "40 %" of `"to": "40 %"`, "+10 %" of `"by": "+10 %"`.
fn value_of(raw: &Edit) -> String {
    raw.get("to").or(raw.get("by")).map(py::text_of).unwrap_or_default()
}

pub struct Knobs;

impl Kind for Knobs {
    fn name(&self) -> &'static str {
        "knobs"
    }

    fn does(&self) -> &'static [&'static str] {
        &["knob"]
    }

    fn leaves(&self) -> &'static str {
        "the names of the plug-ins on the tracks you talk about, and the names and values of up to 16 knobs of each"
    }

    fn wanted(&self, message: &str, song: &Row, before: &[Row]) -> bool {
        let goes_on = rx!(concat!(
            r"(?i)\A\W*(?:and |a |an |now |even |still |just |make (?:it|that) )*(?:bit |little |lot |touch |much |way |too )*",
            r"(?:more|less|again|further|higher|lower|up|down|back|half|twice|too much|not enough)\b"
        ));
        let same_knob = || !words_of_turned(before).is_disjoint(&long_words(message));
        if !turned_last(before).is_empty() && (goes_on.has(message) || same_knob()) {
            return true;
        }
        if !tracks(song).iter().any(|t| truthy(get(t, "plugs"))) {
            return false;
        }
        let names: HashSet<String> = tracks(song).iter().map(|t| text(t, "name").to_lowercase()).collect();
        let mut known = tracks(song).iter().flat_map(plugs);
        if known.any(|name| is_named(message, name) && !names.contains(&name.to_lowercase())) {
            return true;
        }
        let bare = checks::without_names(&checks::song_of(song), message, true);
        if punch::compress().has(&bare) || punch::drive().has(&bare) {
            // it is there already. "Drive the kick" and "more drive" add a device (`crate::punch`), by dB
            return rx!(
                r"(?i)\bknobs?\b|\d\s*(?:%|percent)|(?:\bthe|\bits|\bless|'s) (?:drive|saturation)\b|\b(?:drive|saturation) (?:of|up|down|at|to \d)"
            )
            .has(&bare);
        }
        // what a knob is called, and hardly anything else in a song
        rx!(concat!(
            r"(?i)\b(?:knobs?|drive|cut-?off|resonance|threshold|ratio|attack|release time|decay|sustain|detune|unison|saturation|feedback",
            r"|depth|lfo|dry/?wet|portamento|glide|ceiling|knee|osc(?:illator)?s?)\b|\bmix\b(?= (?:to|at|up|down)\b)"
        ))
        .has(&bare)
    }

    fn forms(&self, message: &str, project: &Project, song: &Row, before: &[Row]) -> String {
        let (some, more) = plugs_about(message, project, song, before);
        let mut told: Vec<String> = some.iter().map(said).collect();
        if some.iter().flat_map(|plug| &plug.knobs).any(|knob| long_words(&knob.name).contains("pan")) {
            told.push(PANS.into());
        }
        if more > 0 {
            told.push(format!("(and {more} more plug-ins: say which one is meant, if it is none of these)"));
        }
        if told.is_empty() {
            told.push("No plug-in on these tracks has a knob.".into());
        }
        format!(
            r#"{{"do":"knob","track":T,"device":D,"knob":K,"to":"40 %"}}  a knob of a plug-in, for the whole song. "to" is a value as the knob shows it, or in percent of its way
{{"do":"knob","track":T,"device":D,"knob":K,"by":"+10 %"}}  from where it is now
Only these knobs are there, each with its value now and what it goes from and to. Use their names to the letter. A knob can't change for some bars only.
{}"#,
            told.join("\n")
        )
    }

    fn edits(&self, raw: &Edit, project: &Project, _song: &Row) -> Result<Vec<Edit>, Wrong> {
        let need = |name: &str| {
            let value = raw.get(name).ok_or_else(|| Wrong::new(py::repr(name)))?;
            Ok::<_, Wrong>(py::text_of(value).trim().to_owned())
        };
        let (track, device, knob) = (need("track")?, need("device")?, need("knob")?);
        if py::yes(raw, "bars") {
            return Err(Wrong::never("a plug-in's knob can be turned for the whole song only, not for some bars"));
        }
        let to = raw.contains_key("to");
        if to == raw.contains_key("by") {
            return Err(Wrong::new("a knob has either \"to\" or \"by\""));
        }
        let said = value_of(raw).trim().replace('\u{2212}', "-");
        let (sign, value) = match to {
            true => ("=", py::text_of(&raw["to"]).trim().to_owned()),
            false => {
                (if said.starts_with('-') { "-=" } else { "+=" }, said.trim_start_matches(['+', '-']).trim().to_owned())
            }
        };
        let line = format!("{track}/{device}.{knob}{sign}{value}");
        if line.contains(';') {
            return Err(Wrong::new("a knob's name and value have no ';' in them"));
        }
        let now = place(&Project::load(&project.dir)?, &track, &device, &knob);
        let kept = edits::change(&mut project.clone(), &line)?;
        let hit = rx!(r"\((.*): ([^:]*)\)$").find(&kept);
        let (called, shows) = hit.map_or((knob, value), |hit| (hit.at(1).to_owned(), hit.at(2).to_owned()));
        if now == shows {
            return Err(Wrong::new(format!("{called} is at {shows} already")));
        }
        let mut edit = Edit::new();
        edit.insert("do".into(), "knob".into());
        edit.insert("track".into(), track.into());
        edit.insert("device".into(), device.into());
        edit.insert("knob".into(), called.into());
        if !now.is_empty() {
            edit.insert("from".into(), now.into());
        }
        edit.insert("to".into(), shows.into());
        let line = if kept.contains(';') { kept.split(" (").next().unwrap_or_default() } else { &kept };
        edit.insert("line".into(), line.into());
        Ok(vec![edit])
    }

    fn lines(&self, edit: &Edit, _project: &Project) -> Result<Vec<String>, Wrong> {
        Ok(vec![py::said(edit, "line")])
    }

    fn plain(&self, edit: &Edit) -> String {
        let of = |name: &str| py::said(edit, name);
        let was = if py::yes(edit, "from") { format!(" (it was {})", of("from")) } else { String::new() };
        format!("{} of {} on {} at {}{was}", of("knob"), of("device"), of("track"), of("to"))
    }

    /// A plug-in that is switched off, or a value that the message has otherwise.
    fn doubt(&self, message: &str, raw: &Edit, edit: &Edit, project: &Project) -> String {
        let device = py::said(edit, "device");
        let its = project.track(track_of(edit)).map(|t| list(t, "devices")).unwrap_or_default();
        let mut its = its.iter().filter(|one| text(one, "name") == device).peekable();
        if its.peek().is_some() && !its.any(|one| truthy(get(one, "on"))) {
            return format!("{device} is switched off, so nobody hears it");
        }
        let size = rx!(r"(?i)(\d+(?:\.\d+)?)\s*(?:%|percent|db|k?hz|m?s\b)");
        let said: Vec<f64> = size.all(message).iter().filter_map(|m| py::float(m.at(1))).collect();
        let raw = value_of(raw);
        let wrote: Vec<f64> = rx!(r"\d+(?:\.\d+)?").words(&raw).into_iter().filter_map(py::float).collect();
        let other = !said.is_empty() && !wrote.is_empty() && !said.iter().any(|n| wrote.contains(n));
        if other { format!("you didn't say {raw}") } else { String::new() }
    }

    fn told(&self, edit: &Edit) -> Edit {
        edit.iter().filter(|(name, _)| *name != "line").map(|(name, value)| (name.clone(), value.clone())).collect()
    }
}

fn said(plug: &Plug) -> String {
    let one = |knob: &Shown| {
        let group = if knob.group.is_empty() { String::new() } else { format!(" ({})", knob.group) };
        format!("{}{group} {} [{}]", knob.name, knob.shows, knob.goes)
    };
    format!("{}, {}: {}", plug.track, plug.key, plug.knobs.iter().map(one).collect::<Vec<_>>().join("; "))
}
