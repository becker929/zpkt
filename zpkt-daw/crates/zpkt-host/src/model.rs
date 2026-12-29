//! A device of a project, as its file has it, and what a stage of the song is played with.

use serde::{Deserialize, Deserializer, Serialize};
use zpkt_base::json::{self, Value};
use zpkt_base::project::{get, list, text, yes};
use zpkt_base::{Error, Result};

/// Two sides of the same length.
pub type Sound = [Vec<f32>; 2];

/// A sound of silence.
pub fn silence(frames: usize) -> Sound {
    [vec![0.0; frames], vec![0.0; frames]]
}

/// These frames of a sound, with silence after its end.
pub fn seen(sound: &Sound, begin: usize, end: usize) -> Sound {
    [0, 1].map(|ch| {
        let there = sound[ch].len();
        let mut side = sound[ch][begin.min(there)..end.min(there)].to_vec();
        side.resize(end - begin, 0.0);
        side
    })
}

pub fn no<T>(why: impl Into<String>) -> Result<T> {
    Err(Error(why.into()))
}

/// Pitch, start beat, length in beats, velocity. Beats count from the stage's first frame.
pub type Note = [f64; 4];

/// A MIDI message and its frame, counted from the stage's first.
pub type Event = (i64, Midi);
pub type Midi = [u8; 3];

/// A parameter's new value: the frame, the parameter, the value from 0 to 1.
pub type Change = (i64, i64, f64);

/// One envelope of a device.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Move {
    #[serde(default)]
    pub path: Option<String>,
    /// The points: beat, value.
    #[serde(deserialize_with = "points")]
    pub events: Vec<(f64, f64)>,
    #[serde(default)]
    pub step: bool,
    /// A plug-in's own parameter: its number (VST2) or id (VST3).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub param: Option<i64>,
    /// The scale the values are on, as the plug-in shows it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub range: Option<Vec<f64>>,
}

impl Move {
    /// Are its values from 0 to 1?
    pub fn is_plain(&self) -> bool {
        self.range.as_ref().is_none_or(|range| range.is_empty() || range == &[0.0, 1.0])
    }
}

/// An envelope's points. A switch has true and false for values.
fn points<'de, D: Deserializer<'de>>(from: D) -> std::result::Result<Vec<(f64, f64)>, D::Error> {
    let number = |value: &Value| value.as_f64().or_else(|| value.as_bool().map(f64::from));
    Vec::<Vec<Value>>::deserialize(from)?
        .iter()
        .map(|point| match point.as_slice() {
            [beat, value, ..] => number(beat).zip(number(value)),
            _ => None,
        })
        .collect::<Option<_>>()
        .ok_or_else(|| serde::de::Error::custom("an envelope's point is a beat and a value"))
}

/// The envelopes of a device's settings (`moves`).
pub fn moves(device: &Value) -> Result<Vec<Move>> {
    let found = get(device, "moves");
    if found.is_null() { Ok(Vec::new()) } else { Ok(Vec::deserialize(found)?) }
}

/// The knobs that are turned on a device since its state was saved: each one's parameter, and its place from 0 to 1.
pub fn knobs(device: &Value) -> Vec<(i64, f64)> {
    // A plug-in never gets a place that is none.
    let real = |at: &f64| at.is_finite();
    let place =
        |row: &Value| Some((get(row, "param").as_i64()?, get(row, "value").as_f64().filter(real)?.clamp(0.0, 1.0)));
    list(device, "knobs").iter().filter_map(place).collect()
}

/// Does this plug-in take a knob only out of a whole state? (`turned`.)
pub fn by_state(device: &Value) -> bool {
    yes(device, "knobs_by_state")
}

/// One name for a plug-in as it is set: the same settings are the same name.
pub fn known_as(device: &Value) -> String {
    let mut said =
        ["path", "state", "program", "state_kind", "pdc_rate"].map(|what| get(device, what).clone()).to_vec();
    let knobs = knobs(device);
    if !knobs.is_empty() {
        said.push(json::json!([knobs, by_state(device)]));
    }
    let said = json::sha(json::dumps(&said.into(), json::PLAIN).as_bytes());
    format!("{} ({}) {}", text(device, "name"), text(device, "kind"), &said[..12])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_plug_in_has_the_name_that_python_gives_it() {
        let device = json::json!({
            "kind": "vst2", "name": "Décap", "path": "/Library/Größe 😀.vst", "state": "ab12", "index": 3,
            "state_kind": "FBCh", "pdc_rate": 48000
        });
        // The first 12 of the SHA-256 of json.dumps(["/Library/Größe 😀.vst", "ab12", None, "FBCh", 48000])
        assert_eq!(known_as(&device), "Décap (vst2) 885ff82ad42f");
        let mut turned = device.clone();
        turned["knobs"] = json::json!([{"param": 3, "value": 0.25, "name": "Mix", "shows": "25 %"}]);
        assert_ne!(known_as(&turned), known_as(&device));
    }

    #[test]
    fn a_switch_s_points_are_numbers_too() {
        let drawn: Move = serde_json::from_str(r#"{"path": null, "events": [[0, true], [4.5, 0.25]]}"#).unwrap();
        assert_eq!(drawn.events, [(0.0, 1.0), (4.5, 0.25)]);
        assert!(drawn.is_plain());
    }
}
