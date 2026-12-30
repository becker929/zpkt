//! What a song's tracks are called, which group each lies in, and which are there at all.
//!
//! ```text
//! Fills 4.name=Kick mid                           one track, group, bus or return
//! +names {"Kick 1":"Kick 2","Kick 2":"Kick 1"}    several at once: two can trade their names
//! +group Tops                                     a new group with nothing in it, in front of the returns
//! Hats.group=Tops                                 the track goes into that group, to its end. `none`: out of its group
//! -group Tops                                     the group alone goes, and its tracks stay
//! -track Noise                                    the track is deleted. A group: with everything in it
//! -tracks ["Noise","Crash"]                       several
//! -empty                                          every track, bus and group that holds nothing (`empty`)
//! ```
//!
//! **A new name changes nothing else.** Tracks name each other by number: groups, buses, sends and sidechains. A render
//! names its files by what is played, and no name is in that. Edits are lines that are made again in their order, so
//! one from before the new name says the old one, and still fits.
//!
//! **Who still says the old name:** substitutes.json, which has a device's stand-in by the name of its track in the Live
//! set. So a track keeps that name as `was` (`in_set`). The file stays as it is, and a version from before still fits it.
//!
//! **A track that goes into a group plays into it**, as in any DAW, so the group's fader moves it. One that plays into a bus of
//! its own choice goes on doing so. A new group takes the place of its first track, and what that played into, so making a
//! group changes no sound. One that leaves plays where its group does, without the group's fader and effects.
//!
//! **What played into a deleted track** plays where that one did. Who was ducked by it is ducked by nothing.
//!
//! **An empty track** has no clip, or only clips without a note. Nothing that is not empty plays into it, lies in it or is ducked by it. A return is never
//! empty: it waits for what is sent to it.

use std::collections::HashSet;

use serde_json::{Map, Value, json};
use zpkt_base::json::{PLAIN, Style, dumps, sha};
use zpkt_base::plan::rack_devices;
use zpkt_base::project::{dict, get, id, list, quoted, text, yes};
use zpkt_base::{Project, Result};

use crate::edits::{named, no, object};
use crate::parts::family;
use crate::py;

const SEVERAL: &str = "+names";
const GROUP: &str = "+group";
/// Letters of a name.
const LONGEST: usize = 60;
/// What an edit's line is built with. A name with one of these could not be edited.
const SIGNS: [char; 7] = ['/', '=', '@', ':', ';', '"', '\\'];
const NONE: &str = "none";
const NO_GROUP: &str = "-group";
const GONE: &str = "-track";
const ALL_GONE: &str = "-tracks";
const EMPTY: &str = "-empty";
/// In the project's data: what the Live set calls the tracks that were deleted.
const DELETED: &str = "deleted";

/// Is it one of these lines? `<track>.name=` and `<track>.group=` are: a device's setting has a `/` in front.
pub fn is_one(line: &str) -> bool {
    line == EMPTY
        || [SEVERAL, GROUP, NO_GROUP, GONE, ALL_GONE].iter().any(|word| begins(line, word).is_some())
        || of_one(line).is_some()
}

/// What stands behind this word at the line's beginning.
fn begins<'a>(line: &'a str, word: &str) -> Option<&'a str> {
    // "-group A.volume=-3dB" is about a track that is called so.
    let is = |rest: &&str| rest.starts_with([' ', '{', '[']) && (rest.contains(['{', '[']) || !rest.contains(SIGNS));
    line.strip_prefix(word).filter(is).map(py::strip)
}

/// (track, "name" or "group", value)
fn of_one(line: &str) -> Option<(&str, &str, &str)> {
    let (left, value) = line.split_once('=')?;
    let (track, field) = left.rsplit_once('.')?;
    let field = py::strip(field);
    let plain = !track.contains(['/', '@']) && matches!(field, "name" | "group");
    plain.then_some((py::strip(track), field, py::strip(value)))
}

/// Make one of these edits. Answers the line as it is kept.
pub fn change(project: &mut Project, line: &str) -> Result<String> {
    if let Some(said) = begins(line, SEVERAL) {
        let Ok(names) = serde_json::from_str::<Map<String, Value>>(said) else {
            return no(line, r#"write +names {"old name":"new name","another":"its new name"}"#);
        };
        let mut pairs = Vec::new();
        for (old, new) in &names {
            let Some(new) = new.as_str() else { return no(line, format!("the new name of {old} is no text")) };
            pairs.push((old.clone(), py::words(new).join(" ")));
        }
        rename(project, line, &pairs)?;
        let kept: Map<String, Value> = pairs.into_iter().map(|(old, new)| (old, new.into())).collect();
        return Ok(format!("{SEVERAL} {}", Value::Object(kept)));
    }
    if let Some(name) = begins(line, GROUP) {
        let name = py::words(name).join(" ");
        keeping_late(project, |project| add_group(project, line, &name))?;
        return Ok(format!("{GROUP} {name}"));
    }
    if let Some(name) = begins(line, NO_GROUP) {
        keeping_late(project, |project| ungroup(project, line, name))?;
        return Ok(format!("{NO_GROUP} {name}"));
    }
    if line == EMPTY {
        let names: Vec<String> = empty(project).into_iter().map(str::to_owned).collect();
        return all_gone(project, line, &names);
    }
    if let Some(said) = begins(line, ALL_GONE) {
        let Ok(names) = serde_json::from_str::<Vec<String>>(said) else {
            return no(line, r#"write -tracks ["one track","another"]"#);
        };
        return all_gone(project, line, &names);
    }
    if let Some(name) = begins(line, GONE) {
        keeping_late(project, |project| delete(project, line, &[name.to_owned()]))?;
        return Ok(format!("{GONE} {name}"));
    }
    let Some((track, field, value)) = of_one(line) else { return no(line, "write <track>.name=<new name>") };
    let value = py::words(value).join(" ");
    if field == "name" {
        rename(project, line, &[(track.to_owned(), value.clone())])?;
    } else {
        keeping_late(project, |project| into_group(project, line, track, &value))?;
    }
    Ok(format!("{track}.{field}={value}"))
}

// ---- names -------------------------------------------------------------------------------------------------------------

/// Did the track that the Live set calls so go away?
pub fn is_deleted(project: &Project, name: &str) -> bool {
    list(&project.data, DELETED).iter().any(|one| one.as_str() == Some(name))
}

/// Where the track is that the Live set calls so.
pub fn in_set(project: &Project, name: &str) -> Option<usize> {
    if is_deleted(project, name) {
        return None;
    }
    let tracks = project.tracks();
    let was = |track: &Value| track.get("was").and_then(Value::as_str).map(str::to_owned);
    tracks
        .iter()
        .position(|track| was(track).as_deref() == Some(name))
        .or_else(|| tracks.iter().position(|track| was(track).is_none() && text(track, "name") == name))
}

/// What the Live set calls this track.
pub fn set_name(track: &Value) -> &str {
    track.get("was").and_then(Value::as_str).unwrap_or_else(|| text(track, "name"))
}

/// All these new names at once, or none of them.
fn rename(project: &mut Project, line: &str, pairs: &[(String, String)]) -> Result<()> {
    let mut found = Vec::new();
    for (old, new) in pairs {
        let at = the_one(project, line, old)?;
        if text(&project.tracks()[at], "kind") == "main" {
            return no(line, format!("{old} is the master, and stays called so"));
        }
        if let Some(why) = wrong(new) {
            return no(line, format!("{} can't be a track's name: {why}", quoted(new)));
        }
        found.push((at, new));
    }
    let new: HashSet<usize> = found.iter().map(|(at, _)| *at).collect();
    let others = project.tracks().iter().enumerate().filter(|(at, _)| !new.contains(at));
    let mut taken: HashSet<String> = others.map(|(_, track)| text(track, "name").to_lowercase()).collect();
    for (_, name) in &found {
        if !taken.insert(name.to_lowercase()) {
            return no(line, format!("two tracks would be called {}", quoted(name)));
        }
    }
    for (at, name) in found {
        let track = &mut project.tracks_mut()[at];
        let was = set_name(track).to_owned();
        track["name"] = name.as_str().into();
        if was == *name {
            object(track).shift_remove("was");
        } else {
            track["was"] = was.into();
        }
    }
    Ok(())
}

/// Why no track can be called so.
fn wrong(name: &str) -> Option<String> {
    let low = name.to_lowercase();
    if name.is_empty() {
        return Some("it is empty".into());
    }
    if name.chars().count() > LONGEST {
        return Some(format!("it has more than {LONGEST} letters"));
    }
    if name.contains(char::is_control) || name.contains(SIGNS) {
        return Some("an edit is written with / = @ : ; \" and \\, so a name has none of them".into());
    }
    if name.starts_with(['+', '-']) {
        return Some("it begins like an edit".into());
    }
    if ["main", "master", NONE].contains(&low.as_str()) {
        return Some("the word means something else in an edit".into());
    }
    name.chars().all(|ch| ch.is_ascii_digit()).then(|| "a number alone means a track's place".into())
}

fn the_one(project: &Project, line: &str, name: &str) -> Result<usize> {
    let Some(at) = named(project, name) else { return no(line, format!("no track {}", quoted(name))) };
    if project.tracks().iter().skip(at + 1).any(|track| text(track, "name") == name) {
        return no(line, format!("two tracks are called {}, so nobody knows which one is meant", quoted(name)));
    }
    Ok(at)
}

// ---- groups ------------------------------------------------------------------------------------------------------------

/// Where the tracks end: the returns and the master come last.
fn end(tracks: &[Value]) -> usize {
    tracks.iter().position(|track| matches!(text(track, "kind"), "return" | "main")).unwrap_or(tracks.len())
}

fn add_group(project: &mut Project, line: &str, name: &str) -> Result<()> {
    if let Some(why) = wrong(name) {
        return no(line, format!("{} can't be a group's name: {why}", quoted(name)));
    }
    let tracks = project.tracks();
    if tracks.iter().any(|track| text(track, "name").to_lowercase() == name.to_lowercase()) {
        return no(line, format!("there is a track {} already", quoted(name)));
    }
    let returns = tracks.iter().filter(|track| text(track, "kind") == "return").count();
    let new = dict([
        ("id", (tracks.iter().map(id).max().unwrap_or(0).max(0) + 1).into()),
        ("name", name.into()),
        ("kind", "group".into()),
        ("group", (-1).into()),
        ("out", "main".into()),
        ("volume", 1.0.into()),
        ("pan", 0.0.into()),
        ("on", true.into()),
        ("sends", vec![0.0; returns].into()),
        ("clips", json!([])),
        ("devices", json!([])),
        ("xml", "".into()), // the Live set has no such group
        ("print", sha(b"a new group track").into()),
        ("flags", json!([])),
        ("added", true.into()),
    ]);
    let at = end(tracks);
    project.tracks_mut().insert(at, new);
    Ok(())
}

/// What the track plays into, said without its folder: a track that leaves its group says it so.
fn into_of(track: &Value) -> String {
    let out = text(track, "out");
    if out == "group" { format!("track:{}", track["group"].as_i64().unwrap_or(-1)) } else { out.to_owned() }
}

/// Is it a group that was made just now?
fn is_new(project: &Project, group: &Value) -> bool {
    yes(group, "added")
        && project.feeders(group).is_empty()
        && !project.tracks().iter().any(|track| track["group"] == group["id"])
}

/// The track goes into the group, with all that lies in it itself.
fn into_group(project: &mut Project, line: &str, name: &str, group: &str) -> Result<()> {
    let at = the_one(project, line, name)?;
    let tracks = project.tracks();
    if matches!(text(&tracks[at], "kind"), "return" | "main") {
        return no(line, format!("{name} can't lie in a group"));
    }
    let its: HashSet<usize> = family(project, at).into_iter().collect();
    let into = if group == NONE {
        None
    } else {
        let to = the_one(project, line, group)?;
        if text(&tracks[to], "kind") != "group" {
            return no(line, format!("{group} is no group. `+group <name>` makes one"));
        }
        if its.contains(&to) {
            return no(line, format!("{group} lies in {name} itself"));
        }
        Some(to)
    };
    let was = tracks[at]["group"].as_i64().unwrap_or(-1);
    if into.map_or(-1, |to| id(&tracks[to])) == was {
        return Ok(());
    }
    let (its_own, plays) = (text(&tracks[at], "out").to_owned(), into_of(&tracks[at]));
    if let Some(to) = into.filter(|to| is_new(project, &tracks[*to])) {
        // The new group stands where its first track stood.
        let mut new = project.tracks_mut().remove(to);
        new["group"] = was.into();
        new["out"] = its_own.into();
        let at = if to < at { at - 1 } else { at };
        let its = id(&new);
        project.tracks_mut().insert(at, new);
        let track = &mut project.tracks_mut()[at + 1];
        track["group"] = its.into();
        track["out"] = "group".into();
        return Ok(());
    }
    let (of, out) = match into {
        Some(to) => {
            let same = plays == into_of(&tracks[to]);
            let out = if same || matches!(its_own.as_str(), "main" | "group") { "group".to_owned() } else { its_own };
            (id(&tracks[to]), out)
        }
        None if its_own == "group" => (-1, project.by_id(was).map_or_else(|| "main".to_owned(), into_of)),
        None => (-1, its_own),
    };
    // Behind the last one in the group, or behind the group that it leaves, which may lie in others itself.
    let outermost = {
        let mut now = was;
        while let Some(next) = project.by_id(now).and_then(|group| group["group"].as_i64()).filter(|next| *next != -1) {
            now = next;
        }
        tracks.iter().position(|track| id(track) == now)
    };
    let behind = into
        .or(outermost)
        .map_or_else(|| end(tracks), |group| family(project, group).into_iter().max().unwrap_or(group) + 1);
    let goes = its.iter().filter(|place| **place < behind).count();
    let (mut moved, mut stay) = (Vec::new(), Vec::new());
    for (place, track) in std::mem::take(project.tracks_mut()).into_iter().enumerate() {
        if its.contains(&place) { moved.push(track) } else { stay.push(track) }
    }
    if let Some(track) = moved.first_mut() {
        track["out"] = out.into();
        track["group"] = of.into();
    }
    let place = behind - goes;
    stay.splice(place..place, moved);
    *project.tracks_mut() = stay;
    Ok(())
}

/// The group goes, and what lies in it stays where it is.
fn ungroup(project: &mut Project, line: &str, name: &str) -> Result<()> {
    let at = the_one(project, line, name)?;
    let group = &project.tracks()[at];
    if text(group, "kind") != "group" {
        return no(line, format!("{name} is no group. `-track {name}` deletes a track"));
    }
    let (its, of) = (id(group), group["group"].clone());
    take_out(project, &[at]);
    for track in project.tracks_mut().iter_mut().filter(|track| track["group"].as_i64() == Some(its)) {
        track["group"] = of.clone();
        if of.as_i64().is_some_and(|of| text(track, "out") == format!("track:{of}")) {
            track["out"] = "group".into();
        }
    }
    Ok(())
}

// ---- what goes -----------------------------------------------------------------------------------------------------------

/// The tracks, buses and groups that hold nothing, in the song's order.
pub fn empty(project: &Project) -> Vec<&str> {
    let tracks = project.tracks();
    let mut full: HashSet<i64> = tracks
        .iter()
        .filter(|track| matches!(text(track, "kind"), "return" | "main") || list(track, "clips").iter().any(holds_some))
        .map(id)
        .collect();
    loop {
        let more: Vec<i64> = tracks
            .iter()
            .filter(|track| !full.contains(&id(track)))
            .filter(|track| {
                let its = id(track);
                let holds = |one: &Value| {
                    full.contains(&id(one)) && (one["group"].as_i64() == Some(its) || ducked_by(one).contains(&its))
                };
                project.feeders(track).into_iter().any(|one| full.contains(&id(one))) || tracks.iter().any(holds)
            })
            .map(id)
            .collect();
        if more.is_empty() {
            break;
        }
        full.extend(more);
    }
    tracks.iter().filter(|track| !full.contains(&id(track))).map(|track| text(track, "name")).collect()
}

/// Is there anything in the clip? One that is switched off still has it.
fn holds_some(clip: &Value) -> bool {
    text(clip, "kind") != "midi" || !list(clip, "notes").is_empty()
}

/// The tracks that its devices listen to, also those in a rack.
fn ducked_by(track: &Value) -> Vec<i64> {
    let mut found = Vec::new();
    for device in list(track, "devices") {
        for one in std::iter::once(device).chain(rack_devices(get(device, "rack"))) {
            found.extend(get(get(one, "key"), "track").as_i64());
        }
    }
    found
}

/// Several tracks go. The line that is kept names each, so what it does later doesn't hang on what is empty then.
fn all_gone(project: &mut Project, line: &str, names: &[String]) -> Result<String> {
    keeping_late(project, |project| delete(project, line, names))?;
    Ok(format!("{ALL_GONE} {}", Value::from(names)))
}

fn delete(project: &mut Project, line: &str, names: &[String]) -> Result<()> {
    if names.is_empty() {
        return no(line, "no track is empty");
    }
    let mut gone = Vec::new();
    for name in names {
        let at = the_one(project, line, name)?;
        if text(&project.tracks()[at], "kind") == "main" {
            return no(line, format!("{name} is the master, and stays"));
        }
        gone.extend(family(project, at));
    }
    gone.sort_unstable();
    gone.dedup();
    let of_the_set = gone.iter().map(|at| &project.tracks()[*at]).filter(|track| !yes(track, "added"));
    let mut deleted: Vec<Value> = list(&project.data, DELETED).to_vec();
    deleted.extend(of_the_set.map(|track| Value::from(set_name(track))));
    if !deleted.is_empty() {
        project.data[DELETED] = deleted.into();
    }
    take_out(project, &gone);
    Ok(())
}

/// These tracks go. Everything that spoke of them speaks of what is left.
fn take_out(project: &mut Project, gone: &[usize]) {
    let tracks = project.tracks();
    let ids: HashSet<i64> = gone.iter().map(|at| id(&tracks[*at])).collect();
    // Where each track that stays plays now: on along the way, past all that goes.
    let onward = |track: &Value| -> Option<String> {
        let mut out = into_of(track);
        for _ in 0..tracks.len() {
            let next = out.strip_prefix("track:").and_then(|to| to.parse().ok()).filter(|to| ids.contains(to));
            let Some(next) = next.and_then(|to| project.by_id(to)) else { return Some(out) };
            out = into_of(next);
        }
        Some("main".to_owned()) // they played in a circle
    };
    let moved: Vec<Option<String>> = tracks
        .iter()
        .map(|track| {
            let into = into_of(track).strip_prefix("track:").and_then(|to| to.parse().ok());
            into.filter(|to| ids.contains(to)).and_then(|_: i64| onward(track))
        })
        .collect();
    let returns: Vec<bool> = project.returns().iter().map(|back| ids.contains(&id(back))).collect();
    for (track, out) in project.tracks_mut().iter_mut().zip(moved) {
        if let Some(out) = out {
            track["out"] = out.into();
        }
        without_returns(track, &returns);
        for device in track["devices"].as_array_mut().into_iter().flatten() {
            unduck(device, &ids);
        }
    }
    let mut at = 0;
    project.tracks_mut().retain(|_| {
        at += 1;
        !gone.contains(&(at - 1))
    });
}

/// Its sends without those into the returns that go. Sends are by number, so those behind them move up.
fn without_returns(track: &mut Value, gone: &[bool]) {
    if !gone.contains(&true) {
        return;
    }
    let goes = |at: usize| gone.get(at).copied().unwrap_or(false);
    if let Some(sends) = track.get_mut("sends").and_then(Value::as_array_mut) {
        let mut at = 0;
        sends.retain(|_| {
            at += 1;
            !goes(at - 1)
        });
    }
    if let Some(moves) = track.get("send_moves").and_then(Value::as_object) {
        let up = |at: usize| (at - (0..at).filter(|before| goes(*before)).count()).to_string();
        let left: Map<String, Value> = moves
            .iter()
            .filter_map(|(at, points)| Some((at.parse().ok()?, points)))
            .filter(|(at, _)| !goes(*at))
            .map(|(at, points): (usize, _)| (up(at), points.clone()))
            .collect();
        if left.is_empty() {
            object(track).shift_remove("send_moves");
        } else {
            track["send_moves"] = left.into();
        }
    }
}

/// A device that listened to a track that goes hears nothing now. Nobody else may get that track's number.
fn unduck(device: &mut Value, gone: &HashSet<i64>) {
    match device {
        Value::Object(its) => {
            if let Some(key) =
                its.get_mut("key").filter(|key| key["track"].as_i64().is_some_and(|by| gone.contains(&by)))
            {
                key["track"] = Value::Null;
            }
            its.values_mut()
                .filter(|value| value.is_object() || value.is_array())
                .for_each(|value| unduck(value, gone));
        }
        Value::Array(some) => some.iter_mut().for_each(|value| unduck(value, gone)),
        _ => {}
    }
}

// ---- how late a return is ------------------------------------------------------------------------------------------------

/// Names the set as far as the delays of its returns go: every track's place and its devices as they were imported.
/// Live's delay of a return was measured for the set of this name (`late` in the project).
pub fn delays_of(project: &Project) -> String {
    let rows = project.tracks().iter().map(|track| {
        let devices = list(track, "devices").iter().map(|device| {
            let named = if yes(device, "print") { get(device, "print") } else { get(device, "name") };
            Value::from(vec![get(device, "kind").clone(), named.clone()])
        });
        let its = ["id", "kind", "out", "group"].map(|name| get(track, name).clone());
        Value::from([its.to_vec(), vec![devices.collect()]].concat())
    });
    let mut name = sha(dumps(&rows.collect(), Style { sort_keys: true, ..PLAIN }).as_bytes());
    name.truncate(16);
    name
}

/// None of these edits changes how a return is played, so what was measured holds after this change too.
fn keeping_late(project: &mut Project, change: impl FnOnce(&mut Project) -> Result<()>) -> Result<()> {
    let holds = get(get(&project.data, "late"), "key").as_str() == Some(&delays_of(project));
    change(project)?;
    if holds {
        project.data["late"]["key"] = delays_of(project).into();
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::edits;

    fn track(id: i64, name: &str, kind: &str, group: i64, out: &str) -> Value {
        json!({"id": id, "name": name, "kind": kind, "group": group, "out": out, "clips": [], "devices": []})
    }

    fn song() -> Project {
        let tracks = vec![
            track(1, "Drums", "group", -1, "main"),
            track(2, "Kick", "audio", 1, "group"),
            track(3, "Hats", "audio", 1, "group"),
            track(4, "Tops", "group", 1, "group"),
            track(5, "Ride", "audio", 4, "group"),
            track(6, "Bass", "audio", -1, "main"),
            track(7, "Verb", "return", -1, "main"),
            track(-2, "Main", "main", -1, "none"),
        ];
        Project { dir: "/nowhere".into(), data: json!({"tempo": 120.0, "tracks": tracks}) }
    }

    fn names(project: &Project) -> Vec<&str> {
        project.tracks().iter().map(|track| text(track, "name")).collect()
    }

    fn made(lines: &[&str]) -> Project {
        edits::apply(&song(), lines).unwrap_or_else(|why| panic!("{}", why.0))
    }

    fn refused(lines: &[&str]) -> String {
        edits::apply(&song(), lines).expect_err("it is refused").0
    }

    #[test]
    fn several_names_at_once_and_two_that_trade() {
        let song = made(&[r#"+names {"Kick":"Hats","Hats":"Kick","Bass":"Sub  bass"}"#, "Drums.name=All drums"]);
        assert_eq!(names(&song), ["All drums", "Hats", "Kick", "Tops", "Ride", "Sub bass", "Verb", "Main"]);
        // A stand-in's row has the name in the set.
        assert_eq!((in_set(&song, "Kick"), in_set(&song, "Hats"), in_set(&song, "Bass")), (Some(1), Some(2), Some(5)));
        let back = edits::apply(&song, &[r#"+names {"Kick":"Hats","Hats":"Kick"}"#]).expect("names");
        assert!(back.tracks()[1].get("was").is_none() && back.tracks()[2].get("was").is_none());
        assert_eq!(set_name(&back.tracks()[5]), "Bass");
    }

    #[test]
    fn a_new_track_with_a_freed_name_is_not_the_old_one() {
        let song = made(&["Kick.name=Old kick", "+track Kick audio"]);
        assert_eq!(in_set(&song, "Kick"), Some(1));
    }

    #[test]
    fn a_name_that_would_confuse_is_refused() {
        for (line, why) in [
            ("Kick.name=hats", "two tracks would be called"),
            (r#"+names {"Kick":"A","Hats":"a"}"#, "two tracks would be called"),
            ("Kick.name=", "it is empty"),
            ("Kick.name=a/b", "can't be a track's name"),
            ("Kick.name=a: cut", "can't be a track's name"),
            ("Kick.name=12", "a number alone"),
            ("Kick.name=main", "means something else"),
            ("Main.name=Master bus", "is the master"),
            ("Snare.name=Clap", "no track"),
            ("+names Kick Hats", "write +names"),
            ("+group Bass", "already"),
            ("Kick.group=Bass", "is no group"),
            ("Drums.group=Tops", "lies in Drums itself"),
            ("Verb.group=Drums", "can't lie in a group"),
            ("-track Snare", "no track"),
            ("-track Main", "is the master"),
            ("-group Bass", "is no group"),
            ("-tracks Kick", "write -tracks"),
            ("-tracks []", "no track is empty"),
        ] {
            assert!(refused(&[line]).contains(why), "{line}: {}", refused(&[line]));
        }
    }

    /// Each track with what it plays into, by name.
    fn ways(project: &Project) -> Vec<String> {
        let into = |track: &Value| {
            let by = |project: &Project, out: &str| -> Option<String> {
                let to = project.by_id(out.strip_prefix("track:")?.parse().ok()?)?;
                Some(text(to, "name").to_owned())
            };
            let out = into_of(track);
            by(project, &out).unwrap_or(out)
        };
        project.tracks().iter().map(|track| format!("{} > {}", text(track, "name"), into(track))).collect()
    }

    #[test]
    fn a_new_group_stands_where_its_first_track_did() {
        let mut was = song();
        was.data["late"] = json!({"key": delays_of(&was), "7": {"44100": 64}});
        let song =
            edits::apply(&was, &["+group Low", "Bass.group=Low", "+group Pair", "Hats.group=Pair", "Kick.group=Pair"])
                .expect("groups");
        let now = ["Drums > main", "Pair > Drums", "Hats > Pair", "Kick > Pair", "Tops > Drums", "Ride > Tops"];
        assert_eq!(ways(&song), [&now[..], &["Low > main", "Bass > Low", "Verb > main", "Main > none"]].concat());
        assert_eq!(song.data["late"]["key"].as_str(), Some(delays_of(&song).as_str()));
    }

    #[test]
    fn a_track_in_a_group_plays_into_it_but_for_one_with_a_bus_of_its_own() {
        let mut was = song();
        was.tracks_mut()[4]["out"] = "track:6".into(); // Ride plays into Bass
        let made = |lines: &[&str]| ways(&edits::apply(&was, lines).expect("made"));
        let song = made(&["Bass.group=Drums", "Ride.group=Drums", "Kick.group=none"]);
        assert_eq!(song[..5], ["Drums > main", "Hats > Drums", "Tops > Drums", "Bass > Drums", "Ride > Bass"]);
        assert_eq!(song[5..], ["Kick > main", "Verb > main", "Main > none"]);
        assert_eq!(made(&["Tops.group=none"])[3..6], ["Tops > main", "Ride > Bass", "Bass > main"]);
        assert_eq!(made(&["-group Tops"])[3], "Ride > Bass");
        assert_eq!(ways(&self::made(&["-group Tops"]))[3], "Ride > Drums");
        assert_eq!(text(&self::made(&["-group Tops"]).tracks()[3], "out"), "group");
    }

    #[test]
    fn who_played_into_what_goes_plays_where_that_did() {
        let mut was = song();
        was.tracks_mut()[5]["out"] = "track:4".into(); // Bass plays into Tops, that plays into Drums
        was.tracks_mut()[5]["devices"] = json!([{"index": 0, "key": {"track": 5, "tap": "PostFxOut"}}]);
        let song = edits::apply(&was, &["-track Tops"]).expect("gone");
        assert_eq!(
            ways(&song),
            ["Drums > main", "Kick > Drums", "Hats > Drums", "Bass > Drums", "Verb > main", "Main > none"]
        );
        assert!(song.tracks()[3]["devices"][0]["key"]["track"].is_null());
        assert!(is_deleted(&song, "Ride") && in_set(&song, "Ride").is_none());
        // A track that is added gets the free name, and no stand-in of the old one.
        let song = edits::apply(&song, &["+track Ride audio", "-track Drums"]).expect("made");
        assert_eq!(ways(&song), ["Bass > main", "Ride > main", "Verb > main", "Main > none"]);
        assert!(in_set(&song, "Ride").is_none());
    }

    #[test]
    fn the_sends_behind_a_return_that_goes_move_up() {
        let mut was = song();
        was.tracks_mut().insert(7, track(8, "Echo", "return", -1, "main"));
        was.tracks_mut()[1]["sends"] = json!([0.1, 0.2]);
        was.tracks_mut()[1]["send_moves"] = json!({"0": [[0.0, 0.1]], "1": [[0.0, 0.2]]});
        let song = edits::apply(&was, &["-track Verb"]).expect("gone");
        assert_eq!(
            (&song.tracks()[1]["sends"], &song.tracks()[1]["send_moves"]),
            (&json!([0.2]), &json!({"0": [[0.0, 0.2]]}))
        );
        let song = edits::apply(&song, &["-track Echo"]).expect("gone");
        assert_eq!(song.tracks()[1]["sends"], json!([]));
        assert!(song.tracks()[1].get("send_moves").is_none());
    }

    #[test]
    fn empty_is_what_holds_nothing_and_serves_nobody() {
        let mut song = song();
        song.tracks_mut()[4]["clips"] = json!([{"start": 0.0, "end": 4.0}]); // Ride, in Tops, in Drums
        song.tracks_mut()[5]["clips"] = json!([{"kind": "midi", "start": 0.0, "end": 4.0, "notes": []}]); // Bass
        assert_eq!(empty(&song), ["Kick", "Hats", "Bass"]);
        song.tracks_mut()[4]["devices"] = json!([{"index": 0, "key": {"track": 2, "tap": "PostFxOut"}}]);
        assert_eq!(empty(&song), ["Hats", "Bass"]);
        song.tracks_mut()[4]["out"] = "track:6".into(); // it plays into Bass, and still lies in Tops
        assert_eq!(empty(&song), ["Hats"]);
        assert_eq!(edits::change(&mut song, "-empty").expect("made"), r#"-tracks ["Hats"]"#);
        assert_eq!(names(&song), ["Drums", "Kick", "Tops", "Ride", "Bass", "Verb", "Main"]);
    }

    #[test]
    fn a_line_is_kept_so_that_it_makes_the_same_again() {
        let mut song = song();
        let kept: Vec<String> = [r#"+names { "Kick" : " Low  kick" }"#, "+group  Not used", "Hats.name =  High hats"]
            .iter()
            .map(|line| edits::change(&mut song, line).expect("made"))
            .collect();
        assert_eq!(kept, [r#"+names {"Kick":"Low kick"}"#, "+group Not used", "Hats.name=High hats"]);
        assert!(edits::variants::<&str, _>(&[], &[kept.join("; ")]).is_ok());
        assert!(edits::variants::<&str, _>(&[], &["-track Kick; -group Drums; -tracks [\"a: b\"]"]).is_ok());
    }

    #[test]
    fn other_edits_are_none_of_these() {
        for line in [
            "Kick.volume=0.5",
            "Kick/EQ.name=3",
            "+track names audio",
            "Kick: cut 0 4",
            "Kick.on@ 0:on",
            "-track A.volume=1",
            "-tracks",
        ] {
            assert!(!is_one(line), "{line}");
        }
    }
}
