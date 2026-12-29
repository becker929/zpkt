//! Stand-ins that every song has without a table: a clip that Live stretches, played by what zpkt has of its own for it.
//! They sound like Live's, and are not the same samples.
//!
//! The project's own table (`substitute`) comes first: what is here only takes what would else stop the song. It is made
//! anew for each render and never saved, so the project stays what Python reads too.

use std::collections::HashMap;

use serde_json::{Value, json};
use zpkt_base::plan;
use zpkt_base::project::{get, id, list, number, text, yes};
use zpkt_base::{Project, Result};

use crate::xml::{Tree, value};

/// A copy of the song with these stand-ins on the tracks that `on` names by their id. None: they need none, or there is
/// none for what they lack (a damaged file included: that is said where the song is read).
pub fn added(project: &Project, on: impl Fn(i64) -> bool) -> Option<Project> {
    let mut out = None::<Project>;
    for (at, track) in project.tracks().iter().enumerate().filter(|(_, track)| on(id(track))) {
        let mut new = None::<Value>;
        for (place, clip) in clips(project, track).unwrap_or_default() {
            new.get_or_insert_with(|| track.clone())["clips"][place] = clip;
        }
        if let Some(new) = new {
            out.get_or_insert_with(|| project.clone()).tracks_mut()[at] = new;
        }
    }
    out
}

/// What `added` put in, for a person: "Vocal: a stretched clip".
pub fn said(before: &Project, after: &Project) -> String {
    let mut out = Vec::new();
    for (was, is) in before.tracks().iter().zip(after.tracks()) {
        let mut names: Vec<String> = Vec::new();
        if list(was, "clips").iter().zip(list(is, "clips")).any(|(was, is)| yes(was, "plain") != yes(is, "plain")) {
            names.push("a stretched clip".into());
        }
        if !names.is_empty() {
            out.push(format!("{}: {}", text(is, "name"), names.join(", ")));
        }
    }
    out.join("; ")
}

/// The track's audio clips that only Live would play, by their place, as zpkt plays them.
fn clips(project: &Project, track: &Value) -> Result<Vec<(usize, Value)>> {
    let lacking = |clip: &&(usize, &Value)| text(clip.1, "kind") == "audio" && !yes(clip.1, "plain");
    let mut found: Vec<(usize, &Value)> =
        list(track, "clips").iter().enumerate().filter(|clip| lacking(&clip)).collect();
    found.retain(|(_, clip)| std::path::Path::new(text(clip, "file")).extension().is_some());
    if found.is_empty() || !plan::whole(track).is_empty() {
        return Ok(Vec::new());
    }
    let marks = if found.iter().any(|(_, clip)| yes(clip, "warped") && get(clip, "bpm").is_null()) {
        markers(&Tree::parse(&project.blob(text(track, "xml"))?)?)
    } else {
        HashMap::new()
    };
    let mut out = Vec::new();
    for (place, clip) in found {
        let mut new = clip.clone();
        new["plain"] = true.into();
        if yes(clip, "warped") {
            new["free"] = true.into();
            new["stretch"] = true.into();
            if get(clip, "bpm").is_null() {
                let Some(marks) = its(&marks, clip) else { continue };
                new["marks"] = json!(marks);
            }
        } else {
            new["free"] = (number(clip, "pitch") != 0.0 || !yes(clip, "fades")).into();
        }
        out.push((place, new));
    }
    Ok(out)
}

/// The warp markers of a clip: (second of the file, beat).
type Marks = Vec<(f64, f64)>;

/// The markers of each clip in the set, by its file and name. An edit cuts a clip and moves it, and they stay.
fn markers(track: &Tree) -> HashMap<(String, String), Vec<(f64, Marks)>> {
    let mut out: HashMap<_, Vec<_>> = HashMap::new();
    for clip in track.root().findall("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip") {
        let read = |name: &str, of: crate::xml::Elem| of.get(name).and_then(crate::py::float);
        let mut marks: Marks = clip
            .findall("WarpMarkers/WarpMarker")
            .into_iter()
            .filter_map(|mark| Some((read("SecTime", mark)?, read("BeatTime", mark)?)))
            .collect();
        marks.sort_by(|a, b| a.1.total_cmp(&b.1));
        marks.dedup_by(|b, a| b.1 - a.1 < 1e-6 || b.0 <= a.0);
        let named = (value(Some(clip), "SampleRef/FileRef/Path", ""), value(Some(clip), "Name", ""));
        out.entry((named.0.to_owned(), named.1.to_owned()))
            .or_default()
            .push((read("Time", clip).unwrap_or_default(), marks));
    }
    out
}

/// The markers of this clip. Where the set has several of its name, those of the one that began nearest before it.
fn its<'a>(marks: &'a HashMap<(String, String), Vec<(f64, Marks)>>, clip: &Value) -> Option<&'a Marks> {
    let all = marks.get(&(text(clip, "file").to_owned(), text(clip, "name").to_owned()))?;
    let begins = number(clip, "start");
    let far = |at: f64| if at <= begins + 1e-6 { begins - at } else { 1e9 + at - begins };
    let one = all.iter().filter(|(_, marks)| marks.len() > 1).min_by(|a, b| far(a.0).total_cmp(&far(b.0)))?;
    Some(&one.1)
}
