//! Edits that an agent can make and the small edit model cannot: notes, clips, a new track, a device and its knobs.
//!
//! A plan may hold any of them. "Add a riser before the drop" is a right step, though no small model writes notes. So an
//! edit of [`crate::orders`] may be of these kinds too, and `who` says who can make each:
//!
//! ```text
//! {"do": "notes", "track": "Bass", "bars": [1, 8]}                    notes were written there
//! {"do": "clips", "track": "Hats", "bars": [17, 32]}                  audio was placed, repeated, tuned or trimmed there
//! {"do": "track", "track": "Riser"}                                   a new track
//! {"do": "device", "track": "Kick", "device": "Saturator"}            a new device or sound on a track
//! {"do": "knob", "track": "Kick", "device": "Comp", "knob": "Threshold", "to": -18}
//! {"do": "device_off", "track": "Kick", "device": "Comp"}             and "device_on"
//! {"do": "draw", "track": "Lead", "what": "level", "bars": [9, 16]}   a move that is drawn over time
//! {"do": "agent", "wants": "a new part", "part": "add a riser"}       in a person's words: what is asked for, not how
//! {"do": "remove", "track": "Pad", "device": "Reverb"}                a track or a device is gone: no step of a plan yet
//! ```
//!
//! An edit that came from an edit line keeps it as `line`, and can be made again. The others say what was done, and an
//! agent has to work out how.

use std::sync::LazyLock;

use serde_json::{Value, json};

use crate::py::{self, Row};
use crate::rx;
use crate::rx::{Hit, Rx};
use crate::words::BAR;

/// What each must have, and what it may have.
pub fn fields(does: &str) -> Option<(&'static [&'static str], &'static [&'static str])> {
    Some(match does {
        "notes" | "clips" => (&["track"], &["bars", "line"]),
        "track" => (&["track"], &["line"]),
        "device" => (&["track", "device"], &["line"]),
        "knob" => (&["track", "device", "knob"], &["by", "to", "unit", "bars", "line"]),
        "device_on" | "device_off" => (&["track", "device"], &["bars", "line"]),
        "draw" => (&["track", "what"], &["bars", "line"]),
        "agent" => (&["part"], &["wants", "track"]),
        "remove" => (&["track"], &["device"]),
        _ => return None,
    })
}

/// Each kind in a few words, for "only the agent can do this: ...".
pub fn is(does: &str) -> Option<&'static str> {
    Some(match does {
        "notes" => "other notes",
        "clips" => "other audio",
        "track" => "a new track",
        "device" => "a new device",
        "knob" => "a device's knob",
        "device_on" | "device_off" => "a device's switch",
        "draw" => "a move over time",
        "line" => "a drawn edit",
        _ => return None,
    })
}

/// What an edit does: its "do".
pub fn does(edit: &Row) -> &str {
    edit.get("do").and_then(Value::as_str).unwrap_or("")
}

/// Who can make an edit: "model", the small edit model. "agent", only an agent. "nobody", nobody yet.
pub fn who(edit: &Row) -> &'static str {
    match does(edit) {
        "remove" | "cannot" | "other" => "nobody",
        what if what == "line" || fields(what).is_some() => "agent",
        _ => "model",
    }
}

/// " in bars 9 to 16", or nothing.
pub fn place_of(edit: &Row) -> String {
    let Some(bars) = edit.get("bars").and_then(Value::as_array).filter(|bars| bars.len() == 2) else {
        return String::new();
    };
    let (first, last) = (py::text_of(&bars[0]), py::text_of(&bars[1]));
    if first == last { format!(" in bar {first}") } else { format!(" in bars {first} to {last}") }
}

pub fn unit_of(edit: &Row) -> &'static str {
    match edit.get("unit").and_then(Value::as_str) {
        Some("%") => "%",
        Some("db") => " dB",
        _ => "",
    }
}

/// An edit of these kinds as a person would say it, or None for the other kinds.
pub fn plain(edit: &Row) -> Option<String> {
    let does = does(edit);
    fields(does)?;
    let text = |name: &str| edit.get(name).map_or_else(|| "None".to_owned(), py::text_of);
    let (track, place) = (text("track"), place_of(edit));
    Some(match does {
        "agent" => format!("“{}”", text("part")),
        "notes" => format!("New notes on {track}{place}"),
        "clips" => format!("Audio of {track} changed{place}"),
        "track" => format!("A new track, {track}"),
        "draw" => format!("{track}: {} drawn over time{place}", text("what")),
        "remove" if py::yes(edit, "device") => format!("{} taken off {track}", text("device")),
        "remove" => format!("The track {track} deleted"),
        "device" => format!("{} added to {track}", text("device")),
        "device_on" | "device_off" => format!("{} on {track} switched {}{place}", text("device"), &does[7..]),
        _ => {
            let (unit, number) = (unit_of(edit), |name: &str| edit.get(name).and_then(py::num));
            let size = if let Some(by) = number("by") {
                format!(" {} by {}{unit}", if by > 0.0 { "up" } else { "down" }, py::g(by.abs()))
            } else if let Some(to) = number("to") {
                format!(" at {}{unit}", py::g(to))
            } else {
                " changed".into()
            };
            format!("{} of {} on {track}{size}{place}", text("knob"), text("device"))
        }
    })
}

macro_rules! whole {
    ($pattern:expr) => {{
        static READY: LazyLock<Rx> = LazyLock::new(|| Rx::whole($pattern));
        &*READY
    }};
}

fn number(m: &Hit, n: usize) -> f64 {
    py::float(m.at(n)).unwrap_or(f64::NAN)
}

/// An edit line of zpkt daw as one of these edits, with the line itself.
pub fn of_line(line: &str) -> Option<Row> {
    let made = |edit: Value, bars: Option<[i64; 2]>, more: Option<f64>| {
        let mut row = edit.as_object().cloned().unwrap_or_default();
        if let Some(bars) = bars {
            row.insert("bars".into(), json!(bars));
        }
        if let Some(to) = more {
            row.insert("to".into(), json!(to));
        }
        row.insert("line".into(), line.into());
        Some(row)
    };
    if let Some(m) = whole!(r"(.+?): notes ([\d.]+) ([\d.]+)(?: .*)?").find(line) {
        return made(json!({"do": "notes", "track": m.at(1)}), around(number(&m, 2), number(&m, 3)), None);
    }
    if let Some(m) = whole!(r"(.+?): audio ([\d.]+) (.+)").find(line) {
        return made(json!({"do": "clips", "track": m.at(1)}), None, None);
    }
    if let Some(m) = whole!(r"\+track (.+?) (?:audio|midi)(?: (?:after|out)=.*)?").find(line) {
        return made(json!({"do": "track", "track": m.at(1).trim()}), None, None);
    }
    if let Some(m) = whole!(r"(.+?)/\+device (?:from=([^/]+)/(\S.*?)|(\w+).*?)(?: at=\d+)?").find(line) {
        let device = match m.get(4) {
            Some("utility") => "Utility".to_owned(),
            Some("eq") => "EQ Eight".to_owned(),
            Some("comp") => "Compressor".to_owned(),
            Some("drive") => "Saturator".to_owned(),
            Some(other) if !other.is_empty() => other.to_owned(),
            _ => format!("{}'s {}", m.at(2), m.at(3)),
        };
        return made(json!({"do": "device", "track": m.at(1), "device": device}), None, None);
    }
    if let Some(m) = whole!(r"([^@=]+?)@(?:\s+(.*))?").find(line) {
        let target = m.at(1);
        let cut = if target.contains('/') { target.split_once('.') } else { target.rsplit_once('.') };
        // Python's partition leaves a target without a dot whole, on the side that it starts from.
        let (owner, field) = cut.unwrap_or(if target.contains('/') { (target, "") } else { ("", target) });
        let (track, device) = owner.split_once('/').unwrap_or((owner, ""));
        let beats: Vec<f64> = rx!(r"(?:^|\s)([\d.]+):").all(m.at(2)).iter().map(|m| number(m, 1)).collect();
        let what = if device.is_empty() {
            match field {
                "volume" => "level".to_owned(),
                "on" => "mute".to_owned(),
                other => other.to_owned(),
            }
        } else {
            format!("{} of {device}", field.rsplit('/').next().unwrap_or(field))
        };
        if track.is_empty() || field.is_empty() {
            return None;
        }
        let bars = if beats.len() > 1 { around(beats[0], beats[beats.len() - 1]) } else { None };
        return made(json!({"do": "draw", "track": track, "what": what}), bars, None);
    }
    if let Some(m) = whole!(r"([^/=]+)/([^=]+?)\.([^.=]+)=(.+)").find(line) {
        let (track, device, knob, value) = (m.at(1), m.at(2), m.at(3), m.at(4));
        if knob == "on" {
            let on = matches!(value.trim().to_lowercase().as_str(), "true" | "on" | "yes" | "1");
            let does = if on { "device_on" } else { "device_off" };
            return made(json!({"do": does, "track": track, "device": device}), None, None);
        }
        let to = whole!(r"\s*(-?\d+(?:\.\d+)?)\s*(?:dB)?\s*").find(value).map(|hit| number(&hit, 1));
        return made(json!({"do": "knob", "track": track, "device": device, "knob": knob}), None, to);
    }
    None
}

/// The bars that a stretch of beats touches.
pub fn around(first: f64, last: f64) -> Option<[i64; 2]> {
    let begin = (first / BAR).floor() as i64 + 1;
    (0.0 <= first && first <= last).then(|| [begin, begin.max((last / BAR).ceil() as i64)])
}
