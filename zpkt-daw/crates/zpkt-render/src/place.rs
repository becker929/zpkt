//! Where an edit changed the song: what is listened to before the song is rendered (`zpkt.daw.first`, its first half).

use std::collections::BTreeMap;

use zpkt_base::plan::rack_devices;
use zpkt_base::project::{get, id, list, number, text, yes};
use zpkt_base::{Project, Result, Value, json};
use zpkt_project::edits;
use zpkt_project::py::{Num, same as equal};

use crate::render::expand_notes;

pub const BAR: f64 = 4.0; // beats
const MOST_BARS: f64 = 4.0; // of an edit are listened to, and one after it
const MOST_HEARD: f64 = 8.0; // and so many where somebody asks for more
const SAME: f64 = 1e-6; // beats, or anything else that is a number

/// The beats that an edit changed.
#[derive(Clone, Debug, PartialEq)]
pub struct Place {
    pub begin: f64,
    pub end: f64,
    /// It is heard in the whole song (a fader, a new device). `begin` is then where what was drawn leaves its first
    /// value, or only where the track that has it first plays.
    pub everywhere: bool,
    /// Each stretch of beats that it changed, in no order.
    pub spans: Vec<(f64, f64)>,
}

impl Place {
    /// The same as places that are so many beats from each other, or more.
    pub fn parts(&self, apart: f64) -> Vec<Place> {
        let mut spans = if self.spans.is_empty() { vec![(self.begin, self.end)] } else { self.spans.clone() };
        spans.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)));
        let mut out: Vec<Place> = Vec::new();
        for (begin, end) in spans {
            match out.last_mut() {
                Some(last) if begin - last.end < apart => last.end = last.end.max(end),
                _ => out.push(Place { begin, end, everywhere: false, spans: Vec::new() }),
            }
        }
        out
    }
}

fn as_number(value: &Value) -> Option<f64> {
    value.as_f64().or_else(|| value.as_bool().map(f64::from))
}

fn alike(one: &Value, other: &Value) -> bool {
    match (as_number(one), as_number(other)) {
        (Some(one), Some(other)) => (one - other).abs() < SAME,
        _ => equal(one, other),
    }
}

/// Do two pieces of clips that lie on the same beats play the same?
fn sounds_as(one: &Value, other: &Value) -> bool {
    const OTHER: [&str; 7] = ["edge_in", "edge_out", "fade_in", "fade_out", "id", "name", "color"];
    let names = [one, other].into_iter().filter_map(Value::as_object).flat_map(|clip| clip.keys());
    names.filter(|name| !OTHER.contains(&name.as_str())).all(|name| alike(get(one, name), get(other, name)))
}

type Spans = Vec<(f64, f64)>;

/// The beats on which two states of a track's audio clips do not play the same.
fn clips(before: &[&Value], after: &[&Value], tempo: f64) -> Result<Spans> {
    let only = |these: &[&Value], others: &[&Value]| -> Vec<Value> {
        let new = these.iter().filter(|clip| !others.iter().any(|other| equal(clip, other)));
        new.map(|clip| (*clip).clone()).collect()
    };
    let (before, after) = (only(before, after), only(after, before));
    let mut edges: Vec<f64> =
        before.iter().chain(&after).flat_map(|clip| [number(clip, "start"), number(clip, "end")]).collect();
    edges.sort_by(f64::total_cmp);
    edges.dedup();
    let mut out = Vec::new();
    for edge in edges.windows(2) {
        let (a, b) = (edge[0], edge[1]);
        if b - a <= SAME {
            continue;
        }
        let there = |clips: &[Value]| -> Result<Option<Value>> {
            let plays = |clip: &&Value| number(clip, "start") < b - SAME && number(clip, "end") > a + SAME;
            clips.iter().find(plays).map(|clip| edits::part(clip, Num::Float(a), Num::Float(b), tempo)).transpose()
        };
        let same = match (there(&before)?, there(&after)?) {
            (Some(one), Some(other)) => sounds_as(&one, &other),
            (one, other) => one.is_none() && other.is_none(),
        };
        if !same {
            out.push((a, b));
        }
    }
    Ok(out)
}

/// The beats of the notes that only one of two states of a track plays.
fn notes(before: &[&Value], after: &[&Value]) -> Spans {
    let played = |clips: &[&Value]| -> BTreeMap<String, (f64, f64)> {
        let end = clips.iter().map(|clip| number(clip, "end")).fold(0.0, f64::max);
        let clips: Vec<Value> = clips.iter().map(|clip| (*clip).clone()).collect();
        let six = |note: &Value, n: usize| {
            let value = note.get(n).and_then(as_number).unwrap_or_default();
            format!("{value:.6}").parse::<f64>().unwrap_or(value) + 0.0
        };
        expand_notes(&clips, 0.0, end)
            .iter()
            .map(|note| [0, 1, 2, 3].map(|n| six(note, n)))
            .map(|note| (format!("{note:?}"), (note[1], note[1] + note[2])))
            .collect()
    };
    let (before, after) = (played(before), played(after));
    let only = |one: &BTreeMap<String, (f64, f64)>, other: &BTreeMap<String, (f64, f64)>| -> Spans {
        one.iter().filter(|(note, _)| !other.contains_key(*note)).map(|(_, beats)| *beats).collect()
    };
    [only(&before, &after), only(&after, &before)].concat()
}

fn point(event: &Value) -> (f64, &Value) {
    (event.get(0).and_then(as_number).unwrap_or_default(), event.get(1).unwrap_or(&Value::Null))
}

/// What an envelope holds right after a beat, or right before it.
fn value(events: &[Value], beat: f64, after: bool) -> Value {
    let gone = |event: &&Value| {
        let at = point(event).0;
        if after { at <= beat + SAME } else { at < beat - SAME }
    };
    let past = events.iter().filter(gone).count();
    let (past, rest) = events.split_at(past);
    let (Some(last), Some(next)) = (past.last(), rest.first()) else {
        let known = past.last().or(rest.first());
        return known.map(|event| point(event).1.clone()).unwrap_or_default();
    };
    let ((t0, v0), (t1, v1)) = (point(last), point(next));
    let (Some(from), false) = (v0.as_f64(), t1 <= t0) else { return v0.clone() };
    let to = as_number(v1).unwrap_or_default();
    Value::from(from + (to - from) * (beat - t0) / (t1 - t0))
}

/// The beats on which two envelopes of one thing are apart.
fn drawn(before: &[Value], after: &[Value], end: f64) -> Spans {
    let points = before.iter().chain(after).map(|event| point(event).0).filter(|beat| 0.0 < *beat && *beat < end);
    let mut beats: Vec<f64> = [0.0, end].into_iter().chain(points).collect();
    beats.sort_by(f64::total_cmp);
    beats.dedup();
    let apart = |a: f64, b: f64| {
        !alike(&value(before, a, true), &value(after, a, true))
            || !alike(&value(before, b, false), &value(after, b, false))
    };
    beats.windows(2).map(|pair| (pair[0], pair[1])).filter(|(a, b)| apart(*a, *b)).collect()
}

/// A chain's devices, and after each Drum Rack those on its pads.
fn devices(track: &Value) -> Vec<&Value> {
    let its = list(track, "devices").iter();
    its.flat_map(|device| std::iter::once(device).chain(rack_devices(get(device, "rack")))).collect()
}

type Envelopes = BTreeMap<String, Vec<Value>>;

/// Every envelope of a track, by what it moves.
fn envelopes(track: &Value) -> Envelopes {
    let mut out = Envelopes::new();
    let mut put = |what: String, events: &Value| {
        if let Some(events) = events.as_array().filter(|events| !events.is_empty()) {
            out.insert(what, events.clone());
        }
    };
    for (kind, key) in [("mixer", "moves"), ("send", "send_moves")] {
        for (what, events) in get(track, key).as_object().into_iter().flatten() {
            put(format!("{kind} {what}"), events);
        }
    }
    for (k, device) in devices(track).into_iter().enumerate() {
        for drawn in list(device, "moves") {
            put(format!("{k} {} {}", get(drawn, "param"), get(drawn, "path")), get(drawn, "events"));
        }
        put(format!("{k} switch"), get(device, "switch"));
    }
    out
}

/// The beat at which an envelope first leaves the value it starts with.
fn leaves(events: &[Value]) -> Option<f64> {
    let first = point(events.first()?).1;
    events.iter().map(point).find(|(_, value)| !alike(value, first)).map(|(beat, _)| beat)
}

fn without(thing: &Value, names: &[&str]) -> Value {
    let kept = thing.as_object().into_iter().flatten().filter(|(name, _)| !names.contains(&name.as_str()));
    Value::Object(kept.map(|(name, value)| (name.clone(), value.clone())).collect())
}

/// What else a track sounds by.
fn rest(track: &Value) -> Value {
    const HELD: [&str; 7] = ["group", "out", "volume", "pan", "on", "sends", "pre"];
    const DROP: [&str; 9] = ["moves", "switch", "xml", "print", "drawn", "automated", "automation", "followed", "rack"];
    let held = track.as_object().into_iter().flatten().filter(|(name, _)| HELD.contains(&name.as_str()));
    let held: Value = held.map(|(name, value)| (name.clone(), value.clone())).collect();
    let racks = list(track, "devices").iter().filter_map(|device| device.get("rack"));
    json::json!([
        held,
        devices(track).iter().map(|device| without(device, &DROP)).collect::<Vec<_>>(),
        racks.map(bare).collect::<Vec<_>>()
    ])
}

/// A Drum Rack less the devices on its pads.
fn bare(rack: &Value) -> Value {
    let pad = |pad: &Value| {
        let mut out = without(pad, &["devices", "rack"]);
        if let Some(rack) = pad.get("rack") {
            out["rack"] = bare(rack);
        }
        out
    };
    list(rack, "pads").iter().map(pad).collect()
}

/// Where the second state of a project sounds different from the first (none: nowhere).
pub fn place(before: &Project, after: &Project) -> Result<Option<Place>> {
    let end = before.end_beat().max(after.end_beat());
    let (mut spans, mut everywhere, mut begins) = (Spans::new(), Vec::new(), Vec::new());
    for track in after.tracks() {
        let Some(old) = before.tracks().iter().rfind(|old| id(old) == id(track)) else {
            everywhere.push(track);
            continue;
        };
        let of = |track, kind| -> Vec<&Value> {
            list(track, "clips").iter().filter(|clip| text(clip, "kind") == kind).collect()
        };
        spans.extend(clips(&of(old, "audio"), &of(track, "audio"), after.tempo())?);
        let (was, now) = (of(old, "midi"), of(track, "midi"));
        if was.len() != now.len() || !was.iter().zip(&now).all(|(was, now)| equal(was, now)) {
            spans.extend(notes(&was, &now));
        }
        let (mut one, mut other) = (envelopes(old), envelopes(track));
        for what in ["volume", "pan", "on"] {
            // A fader that gets an envelope stood still until now.
            let name = format!("mixer {what}");
            if one.contains_key(&name) != other.contains_key(&name) {
                one.entry(name.clone()).or_insert_with(|| vec![json::json!([0.0, get(old, what)])]);
                other.entry(name).or_insert_with(|| vec![json::json!([0.0, get(track, what)])]);
            }
        }
        if !one.keys().eq(other.keys()) || !equal(&rest(old), &rest(track)) {
            everywhere.push(track);
            let new = other.iter().filter(|(what, _)| !one.contains_key(*what));
            begins.extend(new.filter_map(|(_, events)| leaves(events)));
        }
        for (what, one) in &one {
            if let Some(other) = other.get(what) {
                let same = one.len() == other.len() && one.iter().zip(other).all(|(one, other)| equal(one, other));
                if !same {
                    spans.extend(drawn(one, other, end));
                }
            }
        }
    }
    let least = |beats: Vec<f64>| beats.into_iter().reduce(f64::min);
    if !everywhere.is_empty() {
        begins.extend(spans.iter().map(|(begin, _)| *begin));
        let starts = everywhere.iter().flat_map(|track| list(track, "clips")).map(|clip| number(clip, "start"));
        let begin = least(begins).or_else(|| least(starts.collect())).unwrap_or(0.0);
        return Ok(Some(Place { begin, end, everywhere: true, spans: Vec::new() }));
    }
    let Some(begin) = least(spans.iter().map(|span| span.0).collect()) else { return Ok(None) };
    let end = spans.iter().map(|span| span.1).fold(f64::NEG_INFINITY, f64::max);
    Ok(Some(Place { begin, end, everywhere: false, spans }))
}

/// What of the song to listen to: from which beat, where in it the edit begins, and until which beat. It starts one to
/// two bars before the edit, on a bar. `until`: somebody listens to more than the edit, and has all of it.
pub fn stretch(place: &Place, hear: Option<f64>, until: Option<f64>) -> (f64, f64, f64) {
    let begin = hear.unwrap_or(place.begin);
    let long = if place.everywhere { 2.0 * BAR } else { (place.end - begin).max(0.0) }.min(MOST_BARS * BAR);
    let first = ((begin / BAR).floor() - 1.0).max(0.0) * BAR;
    (first, begin, (begin + long + BAR).max(until.unwrap_or(0.0).min(first + MOST_HEARD * BAR)))
}

/// Is there anything drawn on it?
pub fn moves(device: &Value) -> bool {
    yes(device, "moves") || yes(device, "switch")
}
