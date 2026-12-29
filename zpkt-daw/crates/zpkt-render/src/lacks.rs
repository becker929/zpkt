//! A render without Live: what the song still lacks for it, and what of its sound Live made before (`zpkt.daw.lacks`).

use std::collections::HashSet;

use zpkt_base::Project;
use zpkt_base::Value;
use zpkt_base::project::{get, id, list, text, yes};

use crate::plan;
use crate::render::{Job, Kind, Render};

/// The names Live shows, where the tag in its files is another word.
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

/// Names by track, in the order they were found.
pub type ByTrack = Vec<(String, Vec<String>)>;

/// A device by the name a person knows it by: "GlueCompressor" is "Glue Compressor".
pub fn shown(device: &Value) -> String {
    let tag = text(device, "tag");
    if text(device, "kind") != "live" || tag.starts_with("MxDevice") {
        return text(device, "name").to_owned(); // a plug-in, or a Max for Live device
    }
    if let Some((_, name)) = SHOWN.iter().find(|(known, _)| *known == tag) {
        return (*name).to_owned();
    }
    let mut spaced = String::new();
    for ch in tag.trim_end_matches(|ch: char| ch.is_ascii_digit()).chars() {
        if ch.is_ascii_uppercase() && spaced.ends_with(|last: char| last.is_ascii_lowercase()) {
            spaced.push(' ');
        }
        spaced.push(ch);
    }
    spaced
}

/// What about this stage the renderer cannot run.
fn reasons(project: &Project, job: &Job) -> Vec<String> {
    let Some(track) = project.by_id(job.track) else { return Vec::new() };
    if yes(&job.more, "whole") {
        return plan::whole(track).into_iter().map(str::to_owned).collect();
    }
    let its = list(&job.more, "devices");
    let devices = list(track, "devices").iter();
    let found: Vec<String> =
        devices.filter(|device| its.contains(get(device, "index")) && !plan::hosted(device)).map(shown).collect();
    if yes(&job.more, "source") && list(track, "clips").iter().all(|clip| text(clip, "kind") == "audio") {
        return [vec!["a stretched audio clip".to_owned()], found].concat();
    }
    if found.is_empty() { vec!["an instrument for its notes".to_owned()] } else { found }
}

/// What the renderer cannot run in these stages, by track.
pub fn missing<'a>(project: &Project, jobs: impl IntoIterator<Item = &'a Job>) -> ByTrack {
    let mut out: ByTrack = Vec::new();
    for job in jobs {
        let at = out.iter().position(|(name, _)| *name == job.track_name).unwrap_or_else(|| {
            out.push((job.track_name.clone(), Vec::new()));
            out.len() - 1
        });
        for name in reasons(project, job) {
            if !out[at].1.contains(&name) {
                out[at].1.push(name);
            }
        }
    }
    out
}

pub fn as_json(tracks: &ByTrack) -> Value {
    tracks.iter().map(|(name, what)| (name.clone(), Value::from(what.clone()))).collect()
}

fn listed(tracks: &ByTrack) -> String {
    tracks.iter().map(|(name, what)| format!("  {name}: {}", what.join(", "))).collect::<Vec<_>>().join("\n")
}

pub fn said(tracks: &ByTrack) -> String {
    let many = tracks.len();
    format!(
        "zpkt daw cannot play {many} track{} of this song yet, so nothing was rendered.\n{}\n\
         Give each device a stand-in in the project's substitutes.json, or switch it off with `zpkt daw set`.",
        if many == 1 { "" } else { "s" },
        listed(tracks)
    )
}

/// Of the sound of these jobs, what Live made in an earlier render, by track. It came out of the cache.
pub fn borrowed(render: &Render, goals: &[String]) -> ByTrack {
    let (mut seen, mut stack, mut lives) = (HashSet::new(), goals.to_vec(), Vec::new());
    while let Some(fp) = stack.pop() {
        if !seen.insert(fp.clone()) {
            continue;
        }
        let Some(job) = render.job(&fp) else { continue };
        stack.extend(job.deps.iter().cloned());
        if job.kind == Kind::Live {
            lives.push(job);
        }
    }
    lives.sort_by(|one, other| one.track_name.cmp(&other.track_name));
    missing(render.project(), lives.iter().map(AsRef::as_ref))
}

pub fn borrowed_said(tracks: &ByTrack) -> String {
    format!("Live made some of this sound in an earlier render, and it came from the cache:\n{}", listed(tracks))
}

/// Which of the song's tracks has this id.
pub fn named(project: &Project, track: i64) -> &str {
    project.tracks().iter().find(|one| id(one) == track).map_or("", |one| text(one, "name"))
}
