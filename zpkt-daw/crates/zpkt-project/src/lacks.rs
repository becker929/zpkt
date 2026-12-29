//! A render without Live: what the song still lacks for it, and what of its sound Live made before
//! (`zpkt.daw.lacks`).

use std::collections::HashSet;

use serde_json::{Map, Value};
use zpkt_base::project::{list, text, yes};
use zpkt_base::{Project, Result};

use crate::plan::{Trust, whole};

/// The names that Live shows, where the tag in its files is another word.
const SHOWN: [(&str, &str); 11] = [
    ("AudioEffectGroupDevice", "Audio Effect Rack"),
    ("DrumGroupDevice", "Drum Rack"),
    ("Eq8", "EQ Eight"),
    ("FilterEQ3", "EQ Three"),
    ("InstrumentGroupDevice", "Instrument Rack"),
    ("InstrumentVector", "Wavetable"),
    ("MidiEffectGroupDevice", "MIDI Effect Rack"),
    ("MultiSampler", "Sampler"),
    ("OriginalSimpler", "Simpler"),
    ("StereoGain", "Utility"),
    ("UltraAnalog", "Analog"),
];

/// A device by the name that a person knows it by: "GlueCompressor" is "Glue Compressor".
pub fn shown(device: &Value) -> String {
    let tag = text(device, "tag");
    if text(device, "kind") != "live" || tag.starts_with("MxDevice") {
        return text(device, "name").to_owned(); // a plug-in, or a Max for Live device
    }
    if let Some((_, name)) = SHOWN.iter().find(|(known, _)| *known == tag) {
        return (*name).to_owned();
    }
    let mut out = String::new();
    let mut before = ' ';
    for ch in tag.chars() {
        if before.is_ascii_lowercase() && ch.is_ascii_uppercase() {
            out.push(' ');
        }
        out.push(ch);
        before = ch;
    }
    out.trim_end_matches(|ch: char| ch.is_ascii_digit()).to_owned()
}

/// What about this stage the renderer cannot run.
fn reasons(project: &Project, trust: &Trust, job: &Value) -> Result<Vec<String>> {
    let track = project.track(text(job, "track_name"))?;
    if yes(job, "whole") {
        return Ok(whole(track).into_iter().map(str::to_owned).collect());
    }
    let named = list(job, "devices");
    let lacking = |device: &&Value| named.contains(&device["index"]) && !trust.hosted(device);
    let mut found: Vec<String> = list(track, "devices").iter().filter(lacking).map(shown).collect();
    if yes(job, "source") && list(track, "clips").iter().all(|clip| text(clip, "kind") == "audio") {
        found.insert(0, "a stretched audio clip".into());
    }
    if found.is_empty() {
        found.push("an instrument for its notes".into());
    }
    Ok(found)
}

/// What the renderer cannot run in these stages, by track: {"Kick bus": ["Saturator", "Glue Compressor"]}.
pub fn missing<'a>(project: &Project, trust: &Trust, jobs: impl IntoIterator<Item = &'a Value>) -> Result<Value> {
    let mut out: Map<String, Value> = Map::new();
    for job in jobs {
        let names = out.entry(text(job, "track_name")).or_insert_with(|| Value::Array(Vec::new()));
        let Some(names) = names.as_array_mut() else { continue };
        for name in reasons(project, trust, job)?.into_iter().map(Value::from) {
            if !names.contains(&name) {
                names.push(name);
            }
        }
    }
    Ok(Value::Object(out))
}

/// A line for each track.
pub fn listed(tracks: &Value) -> String {
    let rows = tracks.as_object().into_iter().flatten().map(|(name, what)| {
        let what: Vec<&str> = what.as_array().into_iter().flatten().filter_map(Value::as_str).collect();
        format!("  {name}: {}", what.join(", "))
    });
    rows.collect::<Vec<_>>().join("\n")
}

pub fn said(tracks: &Value) -> String {
    let n = tracks.as_object().map_or(0, Map::len);
    format!(
        "zpkt daw cannot play {n} track{} of this song yet, so nothing was rendered.\n{}\nGive each device a stand-in in \
         the project's substitutes.json, or switch it off with `zpkt daw set`.",
        if n == 1 { "" } else { "s" },
        listed(tracks)
    )
}

/// Of the sound of these jobs, what Live made in an earlier render, by track. It came out of the cache. `jobs`: every
/// job of the render, by its fingerprint.
pub fn borrowed(project: &Project, trust: &Trust, jobs: &Map<String, Value>, goals: &[&str]) -> Result<Value> {
    let (mut seen, mut lives) = (HashSet::new(), Vec::new());
    let mut stack: Vec<&str> = goals.iter().copied().filter(|goal| !goal.is_empty()).collect();
    while let Some(name) = stack.pop() {
        let Some(job) = jobs.get(name).filter(|_| seen.insert(name)) else { continue };
        if text(job, "kind") == "live" {
            lives.push(job);
        }
        stack.extend(list(job, "deps").iter().filter_map(Value::as_str));
    }
    lives.sort_by_key(|job| text(job, "track_name"));
    missing(project, trust, lives)
}

pub fn borrowed_said(tracks: &Value) -> String {
    format!("Live made some of this sound in an earlier render, and it came from the cache:\n{}", listed(tracks))
}
