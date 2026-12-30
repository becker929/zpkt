//! Stand-ins that every song has without a table: a device of Live's, or a clip that Live stretches, played by what zpkt
//! has of its own for it. They sound like Live's, and are not the same samples (`zpkt_dsp::near`).
//!
//! The project's own table (`substitute`) comes first: what is here only takes what would else stop the song. It is made
//! anew for each render and never saved, so the project stays what Python reads too.

mod rack;

use std::collections::{HashMap, HashSet};

use serde_json::{Value, json};
use zpkt_base::json::sha;
use zpkt_base::plan;
use zpkt_base::project::{get, id, list, number, text, yes};
use zpkt_base::{Project, Result};
use zpkt_dsp::near;
use zpkt_dsp::set::Dev;

use crate::importer::sorted;
use crate::xml::{Tree, value};

/// What stands in, or why nothing can: a few words with no comma, and with no name of a sample, a preset or a pad.
type Made<T> = std::result::Result<T, String>;

/// The notes that a chain is given. None: it may be any.
type Notes = Option<HashSet<i64>>;

/// A copy of the song with these stand-ins on the tracks that `on` names by their id. A device that only Live plays is
/// marked with what `lacks` in it. None: they need none, or nothing is known of what they lack (a damaged file
/// included: that is said where the song is read).
pub fn added(project: &Project, on: impl Fn(i64) -> bool) -> Option<Project> {
    let mut out = None::<Project>;
    for (at, track) in project.tracks().iter().enumerate().filter(|(_, track)| on(id(track))) {
        let mut new = None::<Value>;
        for (place, clip) in clips(project, track).unwrap_or_default() {
            new.get_or_insert_with(|| track.clone())["clips"][place] = clip;
        }
        let notes = played(track);
        for (place, one) in list(track, "devices").iter().enumerate() {
            // What cannot be read has no stand-in.
            match device(project, one, &notes).ok().flatten() {
                Some(Ok(stand)) => new.get_or_insert_with(|| track.clone())["devices"][place] = stand,
                Some(Err(why)) if !why.is_empty() => {
                    new.get_or_insert_with(|| track.clone())["devices"][place]["lacks"] = why.into();
                }
                _ => (),
            }
        }
        if let Some(new) = new {
            out.get_or_insert_with(|| project.clone()).tracks_mut()[at] = new;
        }
    }
    out
}

/// The pitches of the track's notes.
fn played(track: &Value) -> Notes {
    let notes = list(track, "clips").iter().flat_map(|clip| list(clip, "notes"));
    Some(notes.filter_map(|note| Some(note.get(0)?.as_f64()? as i64)).collect())
}

/// What `added` put in, for a person: "Synth: Saturator; Vocal: a stretched clip".
pub fn said(before: &Project, after: &Project) -> String {
    let mut out = Vec::new();
    for (was, is) in before.tracks().iter().zip(after.tracks()) {
        let mut names: Vec<String> = Vec::new();
        if list(was, "clips").iter().zip(list(is, "clips")).any(|(was, is)| yes(was, "plain") != yes(is, "plain")) {
            names.push("a stretched clip".into());
        }
        for (was, is) in list(was, "devices").iter().zip(list(is, "devices")) {
            let name = plan::shown(is);
            if text(was, "print") != text(is, "print") && !names.contains(&name) {
                names.push(name);
            }
        }
        if !names.is_empty() {
            out.push(format!("{}: {}", text(is, "name"), names.join(", ")));
        }
    }
    out.join("; ")
}

/// Does the renderer play it already? (Whom a person trusts with it is another question.)
fn plays(device: &Value) -> bool {
    let moving = yes(device, "automated") && !yes(device, "followed");
    !yes(device, "on") || text(device, "kind") != "live" || (!get(device, "native").is_null() && !moving)
}

/// What stands in for a device. None: it needs nothing.
fn device(project: &Project, one: &Value, notes: &Notes) -> Result<Option<Made<Value>>> {
    if plays(one) || yes(one, "missing") {
        return Ok(None);
    }
    let rack = get(one, "rack");
    if !rack.is_null() {
        return Ok(pads(project, rack, notes)?.map(|rack| rack.map(|rack| with_rack(one, rack))));
    }
    let bytes = project.blob(text(one, "xml"))?;
    if let Some(made) = rack::read(project, one, &bytes, notes)? {
        return Ok(Some(made));
    }
    let Ok(dev) = Dev::parse(&String::from_utf8_lossy(&bytes)) else { return Ok(Some(Err(String::new()))) };
    let Some(set) = near::read(&dev) else { return Ok(Some(Err(near::lacks(&dev)))) };
    let set = json!(set);
    let native = json!({"device": "near", "keyed": yes(&set, "keyed"), "set": set});
    let mut out = one.clone();
    out["print"] = marked(one, &native);
    out["native"] = native;
    out["substitute"] = "of our own".into();
    if yes(one, "automated") {
        let moves = list(one, "automation");
        // An envelope without a place in the device moves something that nobody can name.
        if moves.iter().any(|one| get(one, "path").is_null()) {
            return Ok(Some(Err("an envelope on it".into())));
        }
        let of = |own: bool| moves.iter().filter(move |one| (text(one, "path") == "On") == own);
        out["followed"] = true.into();
        if let Some(switch) = of(true).next() {
            out["switch"] = switch["events"].clone();
        }
        let rest: Vec<Value> = of(false).cloned().collect();
        if !rest.is_empty() {
            out["moves"] = rest.into();
        }
    }
    Ok(Some(Ok(out)))
}

/// The device as a rack of ours.
pub(crate) fn with_rack(one: &Value, rack: Value) -> Value {
    let mut out = one.clone();
    out["print"] = marked(one, &rack);
    out["rack"] = rack;
    out["substitute"] = "of our own".into();
    out
}

/// What the sound of a device with a stand-in is known by.
pub(crate) fn marked(one: &Value, set: &Value) -> Value {
    sha(format!("{}{}{}", text(one, "print"), near::VERSION, sorted(set)).as_bytes()).into()
}

/// A device of a chain inside a rack, as it is when nothing is missing: ours, a plug-in, or with a stand-in. If not, what
/// only Live can play.
pub(crate) fn whole(project: &Project, one: Value) -> Result<Made<Value>> {
    if let Some(stand) = device(project, &one, &None)? {
        return Ok(stand.map_err(|why| because(&plan::shown(&one), &why)));
    }
    let plays = !yes(&one, "missing") && plan::hosted(&one);
    Ok(if plays { Ok(one) } else { Err(plan::shown(&one)) })
}

/// "Simpler: it plays slices", or only the name.
fn because(name: &str, why: &str) -> String {
    if why.is_empty() { name.to_owned() } else { format!("{name}: {why}") }
}

/// The pads of a Drum Rack, with stand-ins for the devices on them. None: they need none.
fn pads(project: &Project, rack: &Value, notes: &Notes) -> Result<Option<Made<Value>>> {
    let mut out = None::<Value>;
    for (at, pad) in list(rack, "pads").iter().enumerate() {
        let hears = get(pad, "note").as_f64().map(|note| note as i64);
        let silent = notes.as_ref().is_some_and(|notes| hears.is_some_and(|note| !notes.contains(&note)));
        let place = hears.map_or("a pad".to_owned(), |note| format!("the pad on note {note}"));
        for (place_in, one) in list(pad, "devices").iter().enumerate() {
            let lacks = match device(project, one, &None)? {
                Some(Ok(stand)) => {
                    out.get_or_insert_with(|| rack.clone())["pads"][at]["devices"][place_in] = stand;
                    continue;
                }
                Some(Err(why)) => because(&plan::shown(one), &why),
                None if !plan::active(one) || plan::hosted(one) => continue,
                None => plan::shown(one),
            };
            if !silent {
                return Ok(Some(Err(because(&place, &lacks))));
            }
            // Nobody hears this pad, so nothing on it has to play.
            out.get_or_insert_with(|| rack.clone())["pads"][at]["devices"] = json!([]);
            break;
        }
        if yes(pad, "rack") {
            let inner = Some(HashSet::from([number(pad, "plays") as i64]));
            match pads(project, get(pad, "rack"), &inner)? {
                Some(Ok(inside)) => out.get_or_insert_with(|| rack.clone())["pads"][at]["rack"] = inside,
                Some(Err(why)) if !silent => return Ok(Some(Err(because(&place, &why)))),
                Some(Err(_)) => {
                    let pad = &mut out.get_or_insert_with(|| rack.clone())["pads"][at];
                    pad["rack"]["pads"] = json!([]);
                }
                None => (),
            }
        }
    }
    Ok(out.map(Ok))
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

/// The markers of each clip in the set, by its file and name. An edit cuts a clip and moves it, and they stay. Where time was taken
/// out of the song, `began` says where the clip was (`time`).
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
    let begins = number(clip, if clip.get("began").is_some() { "began" } else { "start" });
    let far = |at: f64| if at <= begins + 1e-6 { begins - at } else { 1e9 + at - begins };
    let one = all.iter().filter(|(_, marks)| marks.len() > 1).min_by(|a, b| far(a.0).total_cmp(&far(b.0)))?;
    Some(&one.1)
}
