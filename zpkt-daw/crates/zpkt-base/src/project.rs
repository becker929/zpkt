//! The project that zpkt daw owns: one folder, a project.json and the blobs it names (`zpkt.daw.model`).
//!
//! What is in it is plain JSON (`data`), in the order it was read. The functions here only save a few words: a track is
//! a `Value`, and `text(track, "name")` its name.

use std::cell::RefCell;
use std::collections::HashMap;
use std::path::{Path, PathBuf};

use serde_json::{Map, Value, json};

use crate::json::{FILE, dumps, sha};
use crate::{Error, Result};

pub const VERSION: i64 = 10;
/// The main track's id. Live gives it none, and a track of the set may well have the id 0.
pub const MAIN_ID: i64 = -2;
/// How many beats of silence a song without any clip is.
pub const EMPTY: f64 = 32.0;
pub const PLUGIN_KINDS: [&str; 3] = ["vst2", "vst3", "au"];

thread_local! {
    static LOOSE: RefCell<Option<HashMap<String, Vec<u8>>>> = const { RefCell::new(None) };
}

/// Do this with new blobs held in memory alone: for a look at a song, which leaves its folder as it is.
pub fn loosely<T>(work: impl FnOnce() -> T) -> T {
    let before = LOOSE.replace(Some(HashMap::new()));
    let out = work();
    LOOSE.set(before);
    out
}

static NOTHING: Value = Value::Null;

#[derive(Clone, Debug)]
pub struct Project {
    pub dir: PathBuf,
    pub data: Value,
}

/// What every track, clip, device and pad of a project says. A song that lacks one would play, and not as it is.
const TRACK: [&str; 12] =
    ["id", "name", "kind", "volume", "pan", "on", "sends", "flags", "group", "out", "clips", "devices"];
const CLIP: [&str; 3] = ["kind", "start", "end"];
const AUDIO: [&str; 7] = ["from_s", "to_s", "gain", "warped", "mode", "bpm", "at_s"];
const NOTES: [&str; 5] = ["notes", "start_rel", "loop_on", "loop_start", "loop_end"];
const DEVICE: [&str; 3] = ["kind", "index", "automated"];
const PAD: [&str; 3] = ["note", "volume", "devices"];

/// The first thing missing from a project, in words. Python meets it as a `KeyError`.
type Whole = std::result::Result<(), String>;

fn whole(data: &Value) -> Whole {
    says(data, "the song", &["tempo", "tracks"])?;
    if data["tempo"].as_f64().is_none_or(|tempo| !tempo.is_finite() || tempo <= 0.0) {
        return Err("its tempo is no number above 0".into());
    }
    for (n, track) in held_list(data, "the song", "tracks")?.iter().enumerate() {
        let of = format!("track {n}");
        says(track, &of, &TRACK)?;
        for (at, clip) in held_list(track, &of, "clips")?.iter().enumerate() {
            let clip_of = format!("clip {at} of {of}");
            says(clip, &clip_of, &CLIP)?;
            says(clip, &clip_of, if clip["kind"] == "midi" { &NOTES } else { &AUDIO })?;
        }
        devices(held_list(track, &of, "devices")?, &of)?;
    }
    Ok(())
}

fn devices(held: &[Value], of: &str) -> Whole {
    for (at, device) in held.iter().enumerate() {
        let name = format!("device {at} of {of}");
        says(device, &name, &DEVICE)?;
        if device.get("rack").is_some_and(Value::is_object) {
            for (n, pad) in held_list(&device["rack"], &name, "pads")?.iter().enumerate() {
                let pad_of = format!("pad {n} of {name}");
                says(pad, &pad_of, &PAD)?;
                devices(held_list(pad, &pad_of, "devices")?, &pad_of)?;
            }
        }
        for chain in device.get("parallel").and_then(Value::as_array).into_iter().flatten() {
            devices(chain.as_array().ok_or_else(|| format!("a chain in {name} is no list"))?, &name)?;
        }
    }
    Ok(())
}

fn says(held: &Value, name: &str, keys: &[&str]) -> Whole {
    if !held.is_object() {
        return Err(format!("{name} is no object"));
    }
    match keys.iter().find(|key| held.get(**key).is_none()) {
        Some(key) => Err(format!("{name} has no {key:?}")),
        None => Ok(()),
    }
}

fn held_list<'a>(held: &'a Value, name: &str, key: &str) -> std::result::Result<&'a [Value], String> {
    held[key].as_array().map(Vec::as_slice).ok_or_else(|| format!("{name} has no list of {key}"))
}

impl Project {
    pub fn new(folder: impl Into<PathBuf>, name: &str, tempo: f64) -> Result<Project> {
        let dir = folder.into();
        for sub in ["blobs", "cache", "renders"] {
            std::fs::create_dir_all(dir.join(sub))?;
        }
        let data = json!({"version": VERSION, "name": name, "tempo": tempo, "tracks": [], "source": {}});
        Ok(Project { dir, data })
    }

    pub fn load(folder: impl Into<PathBuf>) -> Result<Project> {
        let dir = folder.into();
        let file = dir.join("project.json");
        if !file.is_file() {
            return Err(Error(format!(
                "{} holds no project.json: make one with `zpkt daw new` or `zpkt daw import`",
                dir.display()
            )));
        }
        Ok(Project { data: serde_json::from_slice(&std::fs::read(file)?)?, dir })
    }

    /// Refuses a song that lacks what a render reads. It would play without that part, and not say so.
    pub fn whole(&self) -> Result<()> {
        whole(&self.data)
            .map_err(|what| Error(format!("{} is damaged: {what}", self.dir.join("project.json").display())))
    }

    pub fn save(&self) -> Result<PathBuf> {
        let file = self.dir.join("project.json");
        put_file(&file, dumps(&self.data, FILE).as_bytes())?;
        Ok(file)
    }

    /// A blob never changes: its name is its content's.
    pub fn put(&self, data: &[u8]) -> Result<String> {
        let name = sha(data);
        let file = self.dir.join("blobs").join(&name);
        let is_loose = |loose: &RefCell<Option<HashMap<_, _>>>| {
            loose.borrow_mut().as_mut().map(|held| held.insert(name.clone(), data.to_vec())).is_some()
        };
        if !file.exists() && !LOOSE.with(is_loose) {
            std::fs::create_dir_all(self.dir.join("blobs"))?;
            std::fs::write(file, data)?;
        }
        Ok(name)
    }

    pub fn blob(&self, name: &str) -> Result<Vec<u8>> {
        let file = self.dir.join("blobs").join(name);
        if let Some(held) = LOOSE.with(|loose| loose.borrow().as_ref()?.get(name).cloned()) {
            return Ok(held);
        }
        if !file.is_file() {
            let short: String = name.chars().take(12).collect();
            return Err(Error(format!("the project names blob {short} and does not hold it")));
        }
        Ok(std::fs::read(file)?)
    }

    pub fn name(&self) -> &str {
        text(&self.data, "name")
    }

    pub fn tempo(&self) -> f64 {
        number(&self.data, "tempo")
    }

    pub fn tracks(&self) -> &[Value] {
        list(&self.data, "tracks")
    }

    pub fn tracks_mut(&mut self) -> &mut Vec<Value> {
        if !self.data["tracks"].is_array() {
            self.data["tracks"] = json!([]);
        }
        self.data["tracks"].as_array_mut().expect("it was made one")
    }

    /// Where a track is, by its id or its name.
    pub fn find(&self, key: &str) -> Result<usize> {
        find_track_index(self.tracks(), key).map_err(Error)
    }

    pub fn track(&self, key: &str) -> Result<&Value> {
        self.find(key).map(|at| &self.tracks()[at])
    }

    pub fn by_id(&self, key: i64) -> Option<&Value> {
        self.tracks().iter().find(|track| id(track) == key)
    }

    pub fn main(&self) -> Option<&Value> {
        self.tracks().iter().find(|track| text(track, "kind") == "main")
    }

    pub fn returns(&self) -> Vec<&Value> {
        self.tracks().iter().filter(|track| text(track, "kind") == "return").collect()
    }

    /// The tracks that play into this one: a group's members, a bus's senders, everything routed to the main.
    pub fn feeders(&self, into: &Value) -> Vec<&Value> {
        track_feeders(self.tracks(), into)
    }

    /// Where the song ends: behind its last clip, and not before the length that somebody gave it (`beats`). A song with
    /// neither is `EMPTY` long.
    pub fn end_beat(&self) -> f64 {
        end_beat_of(&self.data)
    }
}

/// Find a track's index in `tracks` by exact name or stringified numeric id.
fn find_track_index(tracks: &[Value], key: &str) -> std::result::Result<usize, String> {
    tracks.iter().position(|track| text(track, "name") == key || id(track).to_string() == key).ok_or_else(|| {
        let names: Vec<&str> = tracks.iter().map(|track| text(track, "name")).collect();
        format!("no track {}: {}", quoted(key), names.join(", "))
    })
}

/// All tracks in `tracks` that route audio into `into` (group members, bus senders, or main-routed tracks).
fn track_feeders<'a>(tracks: &'a [Value], into: &Value) -> Vec<&'a Value> {
    let bus = format!("track:{}", id(into));
    tracks
        .iter()
        .filter(|track| {
            let out = text(track, "out");
            id(track) != id(into)
                && text(track, "kind") != "main"
                && ((out == "main" && text(into, "kind") == "main")
                    || (out == "group" && track["group"] == into["id"])
                    || out == bus)
        })
        .collect()
}

/// End beat of a project JSON document (max of explicit `beats` and all clip ends, defaulting to `EMPTY`).
fn end_beat_of(data: &Value) -> f64 {
    let ends = list(data, "tracks").iter().flat_map(|track| list(track, "clips")).map(|clip| number(clip, "end"));
    let end = ends.fold(number(data, "beats"), f64::max);
    if end.is_finite() && end > 0.0 { end } else { EMPTY }
}

/// Temporary sibling path used for atomic writes.
fn tmp_path(file: &Path, pid: u32) -> PathBuf {
    let mut name = file.file_name().unwrap_or_default().to_owned();
    name.push(format!(".{pid}.tmp"));
    file.with_file_name(name)
}

/// Write a file under a name of this process first, so that nobody ever reads half of it.
pub fn put_file(file: &Path, data: &[u8]) -> Result<()> {
    let tmp = tmp_path(file, std::process::id());
    std::fs::write(&tmp, data)?;
    Ok(std::fs::rename(tmp, file)?)
}

/// `repr` of a text, as far as a message needs it.
pub fn quoted(text: &str) -> String {
    let mark = if text.contains('\'') && !text.contains('"') { '"' } else { '\'' };
    let inside: String = text
        .chars()
        .map(|ch| match ch {
            '\\' => "\\\\".to_owned(),
            '\n' => "\\n".to_owned(),
            '\t' => "\\t".to_owned(),
            ch if ch == mark => format!("\\{ch}"),
            ch => ch.to_string(),
        })
        .collect();
    format!("{mark}{inside}{mark}")
}

// ---- what a dict holds ------------------------------------------------------------------------------------------------

/// `of.get(key)`, where nothing is null.
pub fn get<'a>(of: &'a Value, key: &str) -> &'a Value {
    of.get(key).unwrap_or(&NOTHING)
}

pub fn text<'a>(of: &'a Value, key: &str) -> &'a str {
    get(of, key).as_str().unwrap_or_default()
}

pub fn number(of: &Value, key: &str) -> f64 {
    get(of, key).as_f64().unwrap_or_default()
}

pub fn list<'a>(of: &'a Value, key: &str) -> &'a [Value] {
    get(of, key).as_array().map(Vec::as_slice).unwrap_or_default()
}

pub fn yes(of: &Value, key: &str) -> bool {
    truthy(get(of, key))
}

/// What `if value` says in Python.
pub fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(yes) => *yes,
        Value::Number(number) => number.as_f64() != Some(0.0),
        Value::String(text) => !text.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(map) => !map.is_empty(),
    }
}

/// A track's id.
pub fn id(track: &Value) -> i64 {
    get(track, "id").as_i64().unwrap_or_default()
}

/// A dict of these pairs, in their order.
pub fn dict<'a>(pairs: impl IntoIterator<Item = (&'a str, Value)>) -> Value {
    Value::Object(pairs.into_iter().map(|(key, value)| (key.to_owned(), value)).collect::<Map<_, _>>())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_damaged_project_is_told_and_not_played() {
        let mut clip = json!({"kind": "audio", "start": 0.0, "end": 1.0});
        AUDIO.iter().for_each(|key| clip[*key] = json!(0));
        let rack = json!({"kind": "live", "index": 0, "automated": false, "rack": {"pads": []}});
        let mut track = json!({"id": 1, "name": "a", "kind": "audio", "volume": 1.0, "pan": 0.0, "on": true,
            "group": null, "out": null});
        for list in ["sends", "flags"] {
            track[list] = json!([]);
        }
        (track["clips"], track["devices"]) = (json!([clip]), json!([rack]));
        let song = json!({"tempo": 120.0, "tracks": [track]});
        assert_eq!(whole(&song), Ok(()));
        let cases = [
            ("/tempo", "tempo", "the song has no \"tempo\""),
            ("/tracks/0/pan", "pan", "track 0 has no \"pan\""),
            ("/tracks/0/clips/0/end", "end", "clip 0 of track 0 has no \"end\""),
            ("/tracks/0/devices/0/rack/pads", "pads", "device 0 of track 0 has no list of pads"),
        ];
        for (at, key, said) in cases {
            let mut bad = song.clone();
            let up = &at[..at.len() - key.len() - 1];
            bad.pointer_mut(up).unwrap().as_object_mut().unwrap().remove(key);
            assert_eq!(whole(&bad), Err(said.into()));
        }
        assert_eq!(whole(&json!({"tempo": 0, "tracks": []})), Err("its tempo is no number above 0".into()));
    }

    #[test]
    fn pure_project_helpers_handle_lookup_routing_and_paths() {
        let tracks = vec![
            json!({"id": 1, "name": "Kick", "kind": "audio", "out": "group", "group": 10, "clips": [{"end": 16.0}]}),
            json!({"id": 10, "name": "Drums", "kind": "group", "out": "main", "group": -1, "clips": []}),
            json!({"id": MAIN_ID, "name": "Main", "kind": "main", "out": "none", "group": -1, "clips": []}),
        ];
        assert_eq!(find_track_index(&tracks, "Kick"), Ok(0));
        assert_eq!(find_track_index(&tracks, "10"), Ok(1));
        assert!(find_track_index(&tracks, "Missing").is_err());

        let group_feeders = track_feeders(&tracks, &tracks[1]);
        assert_eq!(group_feeders.len(), 1);
        assert_eq!(id(group_feeders[0]), 1);

        let main_feeders = track_feeders(&tracks, &tracks[2]);
        assert_eq!(main_feeders.len(), 1);
        assert_eq!(id(main_feeders[0]), 10);

        assert_eq!(end_beat_of(&json!({"tracks": tracks})), 16.0);
        assert_eq!(end_beat_of(&json!({"tracks": []})), EMPTY);
        assert_eq!(tmp_path(Path::new("/tmp/project.json"), 42), PathBuf::from("/tmp/project.json.42.tmp"));
    }

    #[test]
    fn fuzz_project_pure_helpers() {
        let mut rng = crate::fuzz::Rng::new(0x5a50_4b54_1999_0007);
        for _ in 0..1_000 {
            let s = rng.string(6);
            let q = quoted(&s);
            assert!(q.len() >= 2);
            assert_eq!(q.chars().next(), q.chars().last());
            assert!(!q.contains('\n') && !q.contains('\t'));

            let v = match rng.usize(6) {
                0 => Value::Null,
                1 => json!(rng.bool()),
                2 => json!(rng.usize(3)),
                3 => json!(s),
                4 => json!([1, 2]),
                _ => json!({"a": 1}),
            };
            let _ = truthy(&v);
            let _ = whole(&v);
            let end = end_beat_of(&v);
            assert!(end.is_finite() && end > 0.0);

            let tracks = vec![
                json!({"id": rng.usize(4) as i64, "name": rng.string(3), "kind": "audio", "out": "main", "group": -1}),
                json!({"id": MAIN_ID, "name": "Main", "kind": "main", "out": "none", "group": -1}),
            ];
            let _ = find_track_index(&tracks, &rng.string(3));
            let _ = track_feeders(&tracks, &tracks[1]);
            let p = tmp_path(Path::new(&format!("/tmp/{}", rng.string(3))), rng.next_u64() as u32);
            assert!(p.to_string_lossy().ends_with(".tmp"));
        }
    }
}
