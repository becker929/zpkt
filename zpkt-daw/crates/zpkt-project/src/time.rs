//! Time taken out of the whole song: "delete time", and "keep only these bars".
//!
//! ```text
//! -time 32 64           beats 32 to 64 go, and what follows closes up
//! -time but 272 304     all but beats 272 to 304 goes, and these are the song from beat 0 on
//! ```
//!
//! **Every track goes along**, a muted one, a helper and a sidechain's trigger too. Else what ducks and what is ducked would come
//! apart.
//!
//! **So does everything that is drawn over time**: a fader, a balance, a switch, a send, a device's settings, and those of the
//! devices on a Drum Rack's pads. What plays at the new edge has the value that it had there. A fader, a balance, a switch or a
//! send that doesn't move any more is just set to its value.
//!
//! **A note that is held over an edge begins anew behind it**, if a beat of it or more is left. Not on a track with a Drum Rack:
//! there it would be one more hit.
//!
//! **The song is as long as the time that is left**, also where that ends in silence.
//!
//! What is not in the project stays behind: an envelope that only the Live set has ([`stays_behind`]).
//!
//! An edit that was made after such a line says its beats as they were then. [`as_before`] says them as they are without the line,
//! for who takes the line out again.

use serde_json::{Value, json};
use zpkt_base::json::sha;
use zpkt_base::project::{get, list, number, quoted, text, yes};
use zpkt_base::{Error, Project, Result};
use zpkt_dsp::envelope::{self, Scale};

use crate::edits::{self, BEFORE, no, object, part};
use crate::importer::sorted;
use crate::py::{self, Num};
use crate::xml::Tree;
use crate::{native, notes};

const WORD: &str = "-time ";
/// Beats that have to be left of a held note.
const HELD: f64 = 1.0;
/// A piece of a clip that is shorter than its two fades is none.
const SHORTEST_S: f64 = 0.008;
/// What the Compressor's rule needs between two points (`native::follows`), and a little more.
const APART_S: f64 = 0.012;

/// What a line takes out, in beats.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Time {
    Out(f64, f64),
    /// All but these.
    But(f64, f64),
}

pub fn is_one(line: &str) -> bool {
    line.starts_with(WORD) && !line.contains(['=', '@', ':']) // a track may be called so
}

/// A line of this kind, read. None: it is none, or can't be read.
pub fn read(line: &str) -> Option<Time> {
    let rest = py::strip(line).strip_prefix(WORD)?;
    let words = py::words(rest);
    let (but, words) = match words.as_slice() {
        ["but", rest @ ..] => (true, rest),
        rest => (false, rest),
    };
    let [begin, end] = words else { return None };
    let (begin, end) = (py::finite(begin).ok()?, py::finite(end).ok()?);
    (0.0 <= begin && begin < end).then_some(if but { Time::But(begin, end) } else { Time::Out(begin, end) })
}

impl Time {
    pub fn line(self) -> String {
        match self {
            Time::Out(a, b) => format!("{WORD}{} {}", py::g(a), py::g(b)),
            Time::But(a, b) => format!("{WORD}but {} {}", py::g(a), py::g(b)),
        }
    }

    /// The stretches that go, the last one first, so that each still says the beats of the song as it was.
    fn gone(self) -> Vec<(f64, f64)> {
        match self {
            Time::Out(a, b) => vec![(a, b)],
            Time::But(a, b) if a > 0.0 => vec![(b, f64::INFINITY), (0.0, a)],
            Time::But(_, b) => vec![(b, f64::INFINITY)],
        }
    }

    /// Where these beats are now. None: they went. What went of them at an end is left out.
    pub fn now(self, begin: f64, end: f64) -> Option<(f64, f64)> {
        let mut at = (begin, end);
        for (a, b) in self.gone() {
            let one = |x: f64| if x <= a { x } else { (x - (b - a)).max(a) };
            at = (one(at.0), one(at.1));
        }
        (at.0 < at.1).then_some(at)
    }

    /// Where these beats were. None: no one stretch of the song before was all of them and no more.
    pub fn before(self, begin: f64, end: f64) -> Option<(f64, f64)> {
        match self {
            Time::Out(a, _) if end <= a => Some((begin, end)),
            Time::Out(a, b) if begin >= a => Some((begin + b - a, end + b - a)),
            Time::Out(..) => None,
            Time::But(a, b) => (end <= b - a).then_some((begin + a, end + a)),
        }
    }
}

pub fn change(project: &mut Project, line: &str) -> Result<String> {
    let Some(time) = read(line) else {
        return no(line, "write -time <from> <until>, or -time but <from> <until>, in beats");
    };
    let end = project.end_beat();
    let (Time::Out(from, _) | Time::But(from, _)) = time;
    if from >= end {
        return no(line, format!("the song ends at beat {}", py::g(end)));
    }
    let time = if let Time::Out(a, b) = time { Time::Out(a, b.min(end)) } else { time };
    let had = has_clips(project);
    for (a, b) in time.gone() {
        out(project, a, b)?;
    }
    if had && !has_clips(project) {
        return no(line, "nothing would be left of the song");
    }
    let long = time.now(0.0, end).map_or(0.0, |(_, end)| end);
    if number(&project.data, "beats") > 0.0 || project.end_beat() != long {
        project.data["beats"] = long.into();
    }
    Ok(time.line())
}

fn has_clips(project: &Project) -> bool {
    project.tracks().iter().any(|track| !list(track, "clips").is_empty())
}

/// Takes beats [a, b) out of all that lies in time. `b` may be without end.
fn out(project: &mut Project, a: f64, b: f64) -> Result<()> {
    let tempo = project.tempo();
    let mut tracks = std::mem::take(project.tracks_mut());
    let mut done = Ok(());
    for track in &mut tracks {
        done = done.and_then(|()| clips(track, a, b, tempo)).and_then(|()| {
            mixer(track, a, b);
            let devices = track["devices"].as_array_mut();
            devices.into_iter().flatten().try_for_each(|device| moved(project, device, a, b).map(drop))
        });
    }
    *project.tracks_mut() = tracks;
    done
}

// ---- clips ---------------------------------------------------------------------------------------------------------------

fn clips(track: &mut Value, a: f64, b: f64, tempo: f64) -> Result<()> {
    if list(track, "clips").iter().all(|clip| number(clip, "end") <= a) {
        return Ok(());
    }
    let holds = !drums(track);
    let shortest = SHORTEST_S * tempo / 60.0;
    let mut kept = Vec::new();
    for clip in list(track, "clips") {
        let (from, until) = (Num::of(clip, "start")?, Num::of(clip, "end")?);
        if until.get() <= a {
            kept.push(clip.clone());
            continue;
        }
        if a - from.get() >= shortest {
            kept.push(part(clip, from, a.into(), tempo)?);
        }
        if until.get() - from.get().max(b) < shortest {
            continue;
        }
        let mut piece = if from.get() >= b {
            clip.clone()
        } else {
            let mut piece = part(clip, b.into(), until, tempo)?;
            if holds && let Some(notes) = piece["notes"].as_array_mut() {
                notes.splice(0..0, held(clip, b)?);
            }
            piece
        };
        if text(clip, "kind") == "audio" && yes(clip, "warped") && get(clip, "bpm").is_null() {
            // Its markers are found in the set by where it began there (`near`).
            let began = piece.get("began").unwrap_or(&piece["start"]).clone();
            piece["began"] = began;
        }
        for side in ["start", "end"] {
            piece[side] = (number(&piece, side) - (b - a)).into();
        }
        kept.push(piece);
    }
    track["clips"] = kept.into();
    track["clips_edited"] = true.into();
    Ok(())
}

fn drums(track: &Value) -> bool {
    list(track, "devices").iter().any(|device| yes(device, "rack") || text(device, "tag") == "DrumGroupDevice")
}

/// The notes of a clip that sound at this beat since earlier, and go on for a while. They count from it.
fn held(clip: &Value, at: f64) -> Result<Vec<Value>> {
    if text(clip, "kind") != "midi" || number(clip, "start") >= at {
        return Ok(Vec::new());
    }
    let from = Num::of(clip, "start")?;
    let end = Num::of(clip, "end")?;
    let of = |note: &Value, n: usize| note[n].as_f64().unwrap_or_default();
    let next = notes::expand([clip], at.into(), end)?;
    let mut out: Vec<Value> = Vec::new();
    for note in notes::expand([clip], from, at.into())? {
        let left = from.get() + of(&note, 1) + of(&note, 2) - at;
        // until the same key is hit again
        let hit = next.iter().filter(|one| one[0] == note[0]).map(|one| of(one, 1));
        let left = hit.fold(left, f64::min);
        if left >= HELD {
            out.retain(|one| one[0] != note[0]);
            out.push(json!([note[0], 0.0, left, note[3]]));
        }
    }
    Ok(out)
}

// ---- what is drawn --------------------------------------------------------------------------------------------------------

fn same(one: &Value, other: &Value) -> bool {
    envelope::number(one) == envelope::number(other)
}

fn beat(event: &Value) -> f64 {
    event[0].as_f64().unwrap_or_default()
}

/// What an envelope is at a beat: `behind` it, or as it gets there. `scale`: that of its lines. None: it only jumps.
fn value(events: &[Value], at: f64, behind: bool, scale: Option<Scale>) -> Value {
    let (past, rest) = events.split_at(events.partition_point(|e| if behind { beat(e) <= at } else { beat(e) < at }));
    let (Some(last), Some(next)) = (past.last(), rest.first()) else {
        return past.last().or(rest.first()).map_or(Value::Null, |event| event[1].clone());
    };
    let Some(scale) = scale.filter(|_| beat(next) > beat(last) && !same(&last[1], &next[1])) else {
        return last[1].clone();
    };
    let (from, to) = (scale.to(envelope::number(&last[1])), scale.to(envelope::number(&next[1])));
    let way = (at - beat(last)) / (beat(next) - beat(last));
    if way >= 1.0 { next[1].clone() } else { scale.back(from + (to - from) * way).into() }
}

/// An envelope without beats [a, b).
fn without(events: &[Value], a: f64, b: f64, scale: Option<Scale>) -> Vec<Value> {
    if events.iter().all(|event| beat(event) <= a) {
        return events.to_vec();
    }
    let (left, right) = (value(events, a, false, scale), value(events, b, true, scale));
    let mut out: Vec<Value> = Vec::new();
    if a > 0.0 {
        out.extend(events.iter().filter(|event| beat(event) < a).cloned());
        if scale.is_some() {
            out.push(json!([a, left]));
        }
    } else {
        out.push(json!([BEFORE, right]));
    }
    if b.is_finite() {
        if if a > 0.0 { !same(&left, &right) } else { scale.is_some() } {
            out.push(json!([a, right]));
        }
        let later = events.iter().filter(|event| beat(event) > b);
        out.extend(later.map(|event| json!([beat(event) - (b - a), event[1]])));
    }
    out
}

/// The one value that an envelope has.
fn still(events: &[Value]) -> Option<&Value> {
    let first = &events.first()?[1];
    events.iter().all(|event| same(&event[1], first)).then_some(first)
}

fn mixer(track: &mut Value, a: f64, b: f64) {
    let mut set: Vec<(String, Value)> = Vec::new();
    for (home, scale) in [("moves", None), ("send_moves", Some(Scale::Send))] {
        let Some(moves) = track.get_mut(home).and_then(Value::as_object_mut) else { continue };
        moves.retain(|what, events| {
            let scale = scale.or(match what.as_str() {
                "volume" => Some(Scale::Fader),
                "pan" => Some(Scale::Same),
                _ => None,
            });
            let new = without(events.as_array().map_or(&[], Vec::as_slice), a, b, scale);
            if let Some(value) = still(&new) {
                set.push((what.clone(), value.clone()));
                return false;
            }
            *events = new.into();
            true
        });
        if !yes(track, home) {
            object(track).shift_remove(home);
        }
    }
    for (what, value) in set {
        match what.parse::<usize>() {
            Ok(number) => {
                if let Some(send) = track["sends"].as_array_mut().and_then(|sends| sends.get_mut(number)) {
                    *send = value;
                }
                edits::note(track, &format!("send{}", number + 1), false);
            }
            Err(_) => {
                track[what.as_str()] = if what == "on" { (envelope::number(&value) != 0.0).into() } else { value };
                edits::note(track, &what, false);
            }
        }
    }
}

/// How a device's setting goes from point to point.
fn scale(device: &Value, one: &Value) -> Option<Scale> {
    if yes(one, "step") {
        return None;
    }
    let path = text(one, "path");
    let knob = path.rsplit('/').next().unwrap_or(path);
    Some(match (text(device, "tag"), knob) {
        ("Compressor2", "Threshold") => Scale::Fader,
        ("Compressor2", "Ratio") => Scale::Slope,
        ("StereoGain", "Gain") => Scale::Db,
        ("StereoGain", "StereoWidth") => Scale::Root,
        ("Eq8", "Freq" | "Q") => Scale::Log,
        ("Eq8" | "Compressor2" | "StereoGain" | "PluginDevice" | "AuPluginDevice", _) => Scale::Same,
        _ => zpkt_dsp::near::scale(path),
    })
}

/// Closes up what is drawn on a device, and on those in its Drum Rack. Was there anything?
fn moved(project: &Project, device: &mut Value, a: f64, b: f64) -> Result<bool> {
    let its = list(device, "automation").to_vec();
    let mut new = Vec::new();
    let mut set = None;
    for one in &its {
        let events = without(list(one, "events"), a, b, scale(device, one));
        if let Some(value) = still(&events).filter(|_| text(one, "path") == "On" && !yes(device, "rack")) {
            set = Some(envelope::number(value) != 0.0);
            continue;
        }
        let mut one = one.clone();
        one["events"] = events.into();
        new.push(one);
    }
    let inside = match device.get_mut("rack") {
        Some(rack) => pads(project, rack, a, b)?,
        None => false,
    };
    if its.is_empty() && !inside {
        return Ok(false);
    }
    if let Some(on) = set {
        device["on"] = on.into();
        edits::note(device, "on", false);
    }
    if !inside && !yes(device, "rack") {
        apart(project, device, &mut new);
    }
    // another sound, by another name
    let was = if yes(device, "print") { text(device, "print") } else { text(device, "xml") };
    let mark = get(device, "rack");
    device["print"] = sha(format!("{was} time {a} {b} {}{}", sorted(&json!(new)), sorted(mark)).as_bytes()).into();
    if !yes(device, "rack") {
        let follows = yes(device, "followed");
        for key in ["switch", "fade_s", "moves"] {
            object(device).shift_remove(key);
        }
        let (switch, rest): (Vec<Value>, Vec<Value>) = new.iter().cloned().partition(|one| text(one, "path") == "On");
        if let Some(switch) = switch.first().filter(|_| follows) {
            device["switch"] = switch["events"].clone();
            if let Some(fade) = switch.get("fade") {
                device["fade_s"] = fade.clone();
            }
        }
        if follows && !rest.is_empty() {
            device["moves"] = rest.into();
        }
        device["automated"] = (!new.is_empty()).into();
    }
    if new.is_empty() {
        object(device).shift_remove("automation");
    } else {
        device["automation"] = new.into();
    }
    Ok(true)
}

fn pads(project: &Project, rack: &mut Value, a: f64, b: f64) -> Result<bool> {
    let mut any = false;
    for pad in rack["pads"].as_array_mut().into_iter().flatten() {
        if yes(pad, "switch") {
            pad["switch"] = without(list(pad, "switch"), a, b, None).into();
            any = true;
        }
        for device in pad["devices"].as_array_mut().into_iter().flatten() {
            any |= moved(project, device, a, b)?;
        }
        if let Some(rack) = pad.get_mut("rack").filter(|rack| rack.is_object()) {
            any |= pads(project, rack, a, b)?;
        }
    }
    Ok(any)
}

/// The renderer plays a Compressor's envelope only where its points are apart. Where two came too close at the new edge, the
/// later one's value counts for both, and a jump there takes a hundredth of a second.
fn apart(project: &Project, device: &Value, moves: &mut [Value]) {
    if !yes(device, "followed") || text(device, "tag") != "Compressor2" || !yes(device, "xml") {
        return;
    }
    let tree = project.blob(text(device, "xml")).and_then(|xml| Tree::parse(&xml));
    let Ok(tree) = tree else { return };
    let follows = |moves: &[Value]| {
        let rest: Vec<Value> = moves.iter().filter(|one| text(one, "path") != "On").cloned().collect();
        native::follows(tree.root(), &rest, project.tempo()).unwrap_or(false)
    };
    if follows(moves) {
        return;
    }
    let gap = APART_S * project.tempo() / 60.0;
    for one in moves.iter_mut().filter(|one| !yes(one, "step")) {
        let mut out: Vec<Value> = Vec::new();
        for event in list(one, "events") {
            let mut event = event.clone();
            if let Some(last) = out.last_mut() {
                if beat(&event) == beat(last) {
                    event[0] = (beat(last) + gap).into();
                } else if beat(&event) - beat(last) < gap {
                    last[1] = event[1].clone();
                    continue;
                }
            }
            out.push(event);
        }
        one["events"] = out.into();
    }
}

// ---- what a person has to know ----------------------------------------------------------------------------------------------

/// The tracks that have a held note begin anew behind the edge.
pub fn begins_anew(project: &Project, time: Time) -> Vec<&str> {
    let edge = match time {
        Time::Out(_, b) => b,
        Time::But(a, _) => a,
    };
    let holds = |track: &&Value| {
        let mut clips = list(track, "clips").iter().filter(|clip| number(clip, "end") > edge);
        !drums(track) && clips.any(|clip| held(clip, edge).is_ok_and(|notes| !notes.is_empty()))
    };
    project.tracks().iter().filter(holds).map(|track| text(track, "name")).collect()
}

/// The tracks with something drawn that only the Live set has, so it stays where it was.
pub fn stays_behind(project: &Project) -> Vec<&str> {
    let flagged = |track: &&Value| list(track, "flags").iter().any(|flag| flag == "mixer automation");
    project.tracks().iter().filter(flagged).map(|track| text(track, "name")).collect()
}

// ---- back ------------------------------------------------------------------------------------------------------------------

/// Lines that were made after `times`, as they are to be made in the song without those. One whose place can't be told is an error.
pub fn as_before(times: &[Time], since: &[String]) -> Result<Vec<String>> {
    let one = |line: &String| {
        times.iter().rev().try_fold(line.clone(), |line, time| {
            back(&line, *time).ok_or_else(|| Error(format!("{} was made for the shorter song", quoted(&line))))
        })
    };
    since.iter().map(one).collect()
}

fn back(line: &str, time: Time) -> Option<String> {
    let span = |a: &str, b: &str| {
        let (a, b) = time.before(py::finite(a).ok()?, py::finite(b).ok()?)?;
        Some((py::g(a), py::g(b)))
    };
    if let Some(own) = read(line) {
        let (Time::Out(a, b) | Time::But(a, b)) = own;
        let (a, b) = time.before(a, b)?;
        return Some(if matches!(own, Time::Out(..)) { Time::Out(a, b) } else { Time::But(a, b) }.line());
    }
    if line.starts_with("bars=") || edits::draws(line) {
        return None;
    }
    if let Some(beats) = crate::parts::beats_of(line) {
        let (a, b) = line[beats.clone()].split_once('-')?;
        let (a, b) = span(a, b)?;
        return Some(format!("{}{a}-{b}{}", &line[..beats.start], &line[beats.end..]));
    }
    let Some((track, verb, rest)) = edits::arranged(line) else { return Some(line.to_owned()) };
    let words = py::words(rest);
    let said = match (verb, words.as_slice()) {
        ("clips", _) => rest.to_owned(),
        ("cut" | "notes", [a, b, more @ ..]) => {
            let (a, b) = span(a, b)?;
            [&[a.as_str(), b.as_str()], more].concat().join(" ")
        }
        ("audio", [at, more @ ..]) => {
            let long = more.iter().find_map(|word| word.strip_prefix("length="))?;
            let end = py::finite(at).ok()? + py::finite(long).ok()?;
            let (at, _) = span(at, &end.to_string())?;
            [&[at.as_str()], more].concat().join(" ")
        }
        ("move" | "copy", [a, b, "to", to, more @ ..]) => {
            let long = py::finite(b).ok()? - py::finite(a).ok()?;
            let (until, on) = match more {
                ["until", until, on @ ..] => (py::finite(until).ok()?, on),
                on => (py::finite(to).ok()? + long, on),
            };
            let ((a, b), (to, until)) = (span(a, b)?, span(to, &until.to_string())?);
            let mut out = format!("{a} {b} to {to}");
            if more.first() == Some(&"until") {
                out += &format!(" until {until}");
            }
            on.iter().fold(out, |out, word| format!("{out} {word}"))
        }
        _ => return None,
    };
    Some(format!("{track}: {verb} {said}").trim_end().to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::edits::apply;

    fn audio(start: f64, end: f64) -> Value {
        json!({"kind": "audio", "name": "", "start": start, "end": end, "file": "a.wav", "warped": false, "mode": 0,
            "from_s": 0.0, "to_s": (end - start) / 2.0, "gain": 1.0, "pitch": 0.0, "fade_in": 0.0, "fade_out": 0.0,
            "edge_in": true, "edge_out": true, "loop": false, "rel": 0.0, "bpm": null, "at_s": 0.0, "plain": true})
    }

    fn midi(start: f64, end: f64, notes: Value) -> Value {
        json!({"kind": "midi", "name": "", "start": start, "end": end, "loop_start": 0.0, "loop_end": end - start,
            "start_rel": 0.0, "loop_on": false, "notes": notes})
    }

    fn track(id: i64, name: &str, kind: &str, clips: Value) -> Value {
        json!({"id": id, "name": name, "kind": kind, "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": true,
            "sends": [0.0], "clips": clips, "devices": [], "flags": [], "xml": "", "print": name})
    }

    /// 120 BPM, so a beat is half a second, and 64 beats long.
    fn song() -> Project {
        let mut vox = track(1, "Vox", "audio", json!([audio(0.0, 24.0), audio(24.0, 64.0)]));
        vox["moves"] = json!({
            "volume": [[BEFORE, 1.0], [16.0, 1.0], [32.0, 0.25], [40.0, 0.25], [40.0, 0.5]],
            "on": [[BEFORE, true], [8.0, false], [12.0, true]],
        });
        vox["send_moves"] = json!({"0": [[BEFORE, 0.0], [48.0, 0.0], [64.0, 0.5]]});
        let mut pad = track(
            2,
            "Pad",
            "midi",
            json!([midi(0.0, 64.0, json!([[60, 0.0, 30.0, 90.0], [62, 30.0, 1.0, 90.0], [64, 29.0, 3.5, 80.0]]))]),
        );
        pad["on"] = false.into(); // muted, and it goes along
        let mut drums = track(3, "Drums", "midi", json!([midi(28.0, 40.0, json!([[36, 0.0, 12.0, 100.0]]))]));
        drums["devices"] = json!([{"kind": "live", "tag": "DrumGroupDevice", "index": 0, "automated": false, "print": "r",
            "rack": {"pads": [{"note": 36, "volume": 1.0, "switch": [[BEFORE, true], [32.0, false]], "devices": []}]}}]);
        let main = track(-2, "Main", "main", json!([]));
        Project {
            dir: "/nowhere".into(),
            data: json!({"name": "s", "tempo": 120.0, "tracks": [vox, pad, drums, main]}),
        }
    }

    fn made(lines: &[&str]) -> Project {
        apply(&song(), lines).expect("made")
    }

    fn at<'a>(song: &'a Project, name: &str) -> &'a Value {
        song.track(name).expect("it is there")
    }

    fn places(track: &Value) -> Vec<(f64, f64, f64, f64)> {
        let of = |clip: &Value| ["start", "end", "from_s", "to_s"].map(|key| number(clip, key));
        list(track, "clips").iter().map(of).map(|[a, b, c, d]| (a, b, c, d)).collect()
    }

    fn drawn(track: &Value, home: &str, what: &str) -> Vec<(f64, f64)> {
        list(get(track, home), what).iter().map(|e| (beat(e), envelope::number(&e[1]))).collect()
    }

    #[test]
    fn what_follows_closes_up() {
        let song = made(&["-time 8 16"]);
        assert_eq!(places(at(&song, "Vox")), [(0.0, 8.0, 0.0, 4.0), (8.0, 16.0, 8.0, 12.0), (16.0, 56.0, 0.0, 20.0)]);
        let vox = at(&song, "Vox");
        let volume = drawn(vox, "moves", "volume");
        assert_eq!(volume, [(BEFORE, 1.0), (8.0, 1.0), (24.0, 0.25), (32.0, 0.25), (32.0, 0.5)]);
        assert!(get(vox, "moves").get("on").is_none() && vox["on"] == true); // it was only muted in what went
        let send = drawn(vox, "send_moves", "0");
        assert_eq!(send, [(BEFORE, 0.0), (8.0, 0.0), (40.0, 0.0), (56.0, 0.5)]);
        assert_eq!(song.end_beat(), 56.0);
        assert!(song.data.get("beats").is_none());
    }

    #[test]
    fn only_some_bars_are_left() {
        let song = made(&["-time but 32 48"]);
        assert_eq!(places(at(&song, "Vox")), [(0.0, 16.0, 4.0, 12.0)]);
        let vox = at(&song, "Vox");
        let volume = drawn(vox, "moves", "volume");
        assert_eq!(volume, [(BEFORE, 0.25), (0.0, 0.25), (8.0, 0.25), (8.0, 0.5)]);
        assert!(vox.get("send_moves").is_none() && vox["sends"][0] == 0.0);
        // The key 60 ends at beat 30, 62 at 31. 64 has half a beat left at 32, which is too little.
        assert!(list(&at(&song, "Pad")["clips"][0], "notes").is_empty() && at(&song, "Pad")["on"] == false);
        // On a rack a held hit is none, and its pad is off now.
        let drums = at(&song, "Drums");
        assert!(list(&drums["clips"][0], "notes").is_empty());
        assert_eq!(drums["devices"][0]["rack"]["pads"][0]["switch"], json!([[BEFORE, false]]));
        assert_ne!(drums["devices"][0]["print"], "r");
        assert_eq!((song.end_beat(), &song.data["edits"]), (16.0, &Value::Null));
    }

    #[test]
    fn a_line_between_two_points_is_cut_on_the_faders_own_scale() {
        let song = made(&["-time but 24 28"]);
        let volume = drawn(at(&song, "Vox"), "moves", "volume");
        let half = Scale::Fader.back((Scale::Fader.to(1.0) + Scale::Fader.to(0.25)) / 2.0);
        assert!((volume[0].1 - half).abs() < 1e-12 && volume[0].1 == volume[1].1, "{volume:?}");
        assert_eq!((volume[1].0, volume[2].0), (0.0, 4.0));
        assert!(volume[2].1 < half && volume[2].1 > 0.25);
    }

    #[test]
    fn a_held_note_begins_anew() {
        let song = made(&["-time but 16 48"]);
        let notes = &at(&song, "Pad")["clips"][0]["notes"];
        assert_eq!(notes, &json!([[60, 0.0, 14.0, 90.0], [64, 13.0, 3.5, 80.0], [62, 14.0, 1.0, 90.0]]));
        assert_eq!(begins_anew(&self::song(), Time::But(16.0, 48.0)), ["Pad"]);
        // It ends where the same key is hit again.
        let mut twice = self::song();
        twice.tracks_mut()[1]["clips"] =
            json!([midi(0.0, 32.0, json!([[60, 0.0, 30.0, 90.0], [60, 18.0, 4.0, 90.0]]))]);
        let twice = apply(&twice, &["-time 0 16"]).expect("made");
        assert_eq!(at(&twice, "Pad")["clips"][0]["notes"], json!([[60, 0.0, 2.0, 90.0], [60, 2.0, 4.0, 90.0]]));
    }

    fn song_ends(song: &Project, line: &str) -> Result<f64> {
        Ok(apply(song, &[line])?.end_beat())
    }

    #[test]
    fn the_song_is_as_long_as_what_is_left() {
        let mut long = song();
        long.tracks_mut().iter_mut().for_each(|track| track["clips"] = json!([]));
        long.tracks_mut()[0]["clips"] = json!([audio(0.0, 4.0), audio(60.0, 64.0)]);
        let ends = |line: &str| song_ends(&long, line);
        assert_eq!(ends("-time 32 64"), Ok(32.0)); // it ends in silence
        assert_eq!(ends("-time but 0 16"), Ok(16.0));
        assert_eq!(ends("-time 4 60"), Ok(8.0));
        assert_eq!(ends("-time 60 9999"), Ok(60.0));
        for line in [
            "-time 64 72",
            "-time 8 8",
            "-time 9 8",
            "-time -4 8",
            "-time 8",
            "-time but 8",
            "-time but 8 40",
            "-time 0 64",
            "-time a b",
        ] {
            assert!(ends(line).is_err(), "{line}");
        }
        long.data["beats"] = 80.0.into();
        assert_eq!(song_ends(&long, "-time 4 60"), Ok(24.0));
    }

    #[test]
    fn a_line_is_kept_so_that_it_makes_the_same_again() {
        for (said, kept) in [("-time 60 999", "-time 60 64"), ("-time  but 8.5  16", "-time but 8.5 16")] {
            assert_eq!(edits::change(&mut song(), said).expect("made"), kept);
        }
        assert!(edits::variants::<&str, _>(&[], &["-time 0 8; Vox.volume=-3dB"]).is_ok());
        assert!(!is_one("-time out.volume=0.5") && !is_one("-timer") && is_one("-time x"));
    }

    #[test]
    fn where_beats_are_and_were() {
        let (out, but) = (Time::Out(8.0, 16.0), Time::But(8.0, 16.0));
        assert_eq!(
            [out.now(0.0, 8.0), out.now(4.0, 20.0), out.now(20.0, 24.0), out.now(9.0, 15.0)],
            [Some((0.0, 8.0)), Some((4.0, 12.0)), Some((12.0, 16.0)), None]
        );
        assert_eq!(
            [but.now(0.0, 8.0), but.now(4.0, 20.0), but.now(20.0, 24.0), but.now(9.0, 15.0)],
            [None, Some((0.0, 8.0)), None, Some((1.0, 7.0))]
        );
        assert_eq!(
            [out.before(0.0, 8.0), out.before(8.0, 9.0), out.before(7.0, 9.0)],
            [Some((0.0, 8.0)), Some((16.0, 17.0)), None]
        );
        assert_eq!([but.before(0.0, 8.0), but.before(2.0, 9.0)], [Some((8.0, 16.0)), None]);
    }

    /// An edit that came after, said for the song without the line, and then the line: the same song.
    #[test]
    fn a_later_edit_is_made_where_its_bars_were() {
        let later = [
            "Vox: cut 4 6",
            "Vox: move 0 2 to 4",
            "Pad: copy 1 2 to 3 until 7 on Pad",
            "Pad: notes 2 4 60@0+1 62@1+0.5v90",
            "Vox.volume=-3dB",
            "-track Drums",
            "Vox.name=Voice",
        ];
        for (line, time) in [
            ("-time but 16 32", Time::But(16.0, 32.0)),
            ("-time 0 16", Time::Out(0.0, 16.0)),
            ("-time 8 24", Time::Out(8.0, 24.0)),
        ] {
            for one in later {
                let now = made(&[line, one]);
                let back = as_before(&[time], &[one.to_owned()]).expect("it has a place");
                let then = made(&[&back[0], line]);
                for (now, then) in now.tracks().iter().zip(then.tracks()) {
                    assert_eq!(places(now), places(then), "{line} {one} {back:?}");
                }
            }
        }
        let back = |time: Time, one: &str| as_before(&[time], &[one.to_owned()]).ok().map(|mut lines| lines.remove(0));
        let but = Time::But(16.0, 32.0);
        assert_eq!(back(but, "Vox/+device eq hp=80 beats=4-8").as_deref(), Some("Vox/+device eq hp=80 beats=20-24"));
        assert_eq!(back(but, "-time 4 8").as_deref(), Some("-time 20 24"));
        assert_eq!(
            back(but, "Vox: audio 4 length=2 my file.wav").as_deref(),
            Some("Vox: audio 20 length=2 my file.wav")
        );
        for one in ["Vox: cut 12 20", "Vox.volume@ 0:1 4:0.5", "bars=8", "Vox: audio 4 a.wav", "Vox: copy 0 8 to 16"] {
            assert_eq!(back(but, one), None, "{one}");
        }
        assert_eq!(back(Time::Out(8.0, 16.0), "Vox: cut 4 9"), None);
        let twice = [Time::Out(8.0, 16.0), Time::But(8.0, 16.0)];
        assert_eq!(as_before(&twice, &["Vox: cut 0 4".into()]), Ok(vec!["Vox: cut 16 20".into()]));
    }
}
