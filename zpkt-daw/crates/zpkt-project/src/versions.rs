//! Versions of a song (`zpkt.daw.versions`): a version holds what the song is, and no sound.
//!
//! ```text
//! <project>/versions/0003.gz     line 1: its number, name, time and what it needs. Then project.json, as it was
//! ```
//!
//! It opens as it was, whatever was changed since: project.json to the last letter, and the stand-ins for Live's devices
//! with their states. The set of today counts as seen (`source.sha`), so a set that was saved since doesn't mix into it.
//! The one that the version came from is kept as `source.was`.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use serde_json::{Value, json};
use zpkt_base::json::{FILE, PLAIN, dumps, sha};
use zpkt_base::project::{VERSION, get, list, put_file, quoted, text};
use zpkt_base::{Error, Project, Result, rig};

use crate::places::resolved;
use crate::{py, runs, substitute};

const FORM: i64 = 1;
/// The song as it is, where a version is asked for.
pub const NOW: &str = "now";
/// Letters of a name.
const LONGEST: usize = 80;

fn folder(project: &Project) -> PathBuf {
    project.dir.join("versions")
}

/// The song as it is.
struct Now {
    text: Vec<u8>,
    stand_ins: Option<String>,
    states: BTreeMap<String, Vec<u8>>,
    /// The same for two versions that are the same song.
    mark: String,
}

fn parsed(held: &[u8]) -> Result<Value> {
    Ok(serde_json::from_slice(held)?)
}

impl Now {
    fn of(project: &Project) -> Result<Now> {
        let mut held = fs::read(project.dir.join("project.json"))?;
        let mut data = parsed(&held)?;
        // An opened version's set is the one that it came from again.
        if let Some(source) = data["source"].as_object_mut()
            && let Some(was) = source.shift_remove("was")
        {
            source.insert("sha".into(), was);
            held = dumps(&data, FILE).into_bytes();
        }
        let stand_ins = fs::read_to_string(project.dir.join(substitute::FILE)).ok();
        let states = states(stand_ins.as_deref())?;
        let shas = states.iter().map(|(state, held)| (state.clone(), sha(held))).collect();
        let mark = mark(&held, stand_ins.as_deref(), &shas)?;
        Ok(Now { text: held, stand_ins, states, mark })
    }
}

/// A stand-in's state counts by what is in it, not by its file.
fn mark(text: &[u8], stand_ins: Option<&str>, states: &BTreeMap<String, String>) -> Result<String> {
    let table = match stand_ins {
        Some(table) => with_states(&parsed(table.as_bytes())?, states),
        None => Value::Null,
    };
    Ok(sha(&[text, b"\0", dumps(&table, PLAIN).as_bytes()].concat()))
}

/// A table of stand-ins, with other names for some states.
fn with_states(held: &Value, states: &BTreeMap<String, String>) -> Value {
    match held {
        Value::Object(map) => {
            let one = |(key, value): (&String, &Value)| {
                let named = value.as_str().filter(|_| key == "state");
                let new = named.map_or_else(
                    || with_states(value, states),
                    |state| states.get(state).map_or_else(|| value.clone(), |to| to.clone().into()),
                );
                (key.clone(), new)
            };
            Value::Object(map.iter().map(one).collect())
        }
        Value::Array(items) => items.iter().map(|item| with_states(item, states)).collect(),
        _ => held.clone(),
    }
}

/// The states that the table names and that are there. The song plays without another one, and says so.
fn states(stand_ins: Option<&str>) -> Result<BTreeMap<String, Vec<u8>>> {
    let mut found = BTreeSet::new();
    named(&parsed(stand_ins.unwrap_or("[]").as_bytes())?, "state", &mut found);
    let read = |state: String| Some((fs::read(rig::expanded(&state, &rig::env)).ok()?, state));
    Ok(found.into_iter().filter_map(read).map(|(held, state)| (state, held)).collect())
}

/// Every file that `held` names under this key, however deep.
fn named(held: &Value, key: &str, out: &mut BTreeSet<String>) {
    match held {
        Value::Object(map) => {
            for (name, value) in map {
                match value.as_str().filter(|_| name == key) {
                    Some(file) => drop(out.insert(file.to_owned())),
                    None => named(value, key, out),
                }
            }
        }
        Value::Array(items) => items.iter().for_each(|item| named(item, key, out)),
        _ => {}
    }
}

/// The sound files that a song plays.
pub fn sounds(data: &Value) -> BTreeSet<String> {
    let mut out = BTreeSet::new();
    named(get(data, "tracks"), "file", &mut out);
    out
}

/// A file's size and when it was written, in nanoseconds. Null where it is not there.
fn stamp(file: &str) -> Value {
    let found = fs::metadata(file).ok().filter(fs::Metadata::is_file).and_then(|found| {
        let made = found.modified().ok()?.duration_since(UNIX_EPOCH).unwrap_or_default();
        Some(json!([found.len(), made.as_nanos() as i64]))
    });
    found.unwrap_or_default()
}

/// What each version says of itself, the oldest first. A damaged one is left out: the others can still be opened.
pub fn heads(project: &Project) -> Vec<Value> {
    let files = fs::read_dir(folder(project)).into_iter().flatten().flatten().map(|entry| entry.path());
    let is_one = |file: &PathBuf| {
        let stem = file.file_stem().unwrap_or_default().as_encoded_bytes();
        file.extension().is_some_and(|kind| kind == "gz") && stem.iter().all(u8::is_ascii_digit)
    };
    let head = |file: PathBuf| -> Option<Value> {
        let mut line = Vec::new();
        BufReader::new(flate2::read::GzDecoder::new(fs::File::open(file).ok()?)).read_until(b'\n', &mut line).ok()?;
        serde_json::from_slice::<Value>(&line).ok().filter(|head| number(head) > 0)
    };
    let mut out: Vec<Value> = files.filter(is_one).filter_map(head).collect();
    out.sort_by_key(number);
    out
}

fn number(head: &Value) -> i64 {
    get(head, "n").as_i64().unwrap_or(0)
}

fn told(head: &Value, now: &str) -> Value {
    json!({
        "n": head["n"], "name": head["name"], "saved": head["saved"], "edits": head["edits"],
        "now": text(head, "mark") == now,
    })
}

/// `[{"n", "name", "saved": seconds since 1970, "edits": how many, "now": is it the song as it is?}]`
pub fn listed(project: &Project) -> Result<Vec<Value>> {
    let now = Now::of(project)?.mark;
    Ok(heads(project).iter().map(|head| told(head, &now)).collect())
}

pub fn label(row: &Value) -> String {
    match text(row, "name") {
        "" => row["n"].to_string(),
        name => format!("{} \"{name}\"", row["n"]),
    }
}

fn a_name(name: &str) -> Result<String> {
    let name = py::words(name).join(" ");
    if !name.is_empty() && name.bytes().all(|byte| byte.is_ascii_digit()) || name.to_lowercase() == NOW {
        return Err(Error(format!("a version can't be called {}: that already means another one", quoted(&name))));
    }
    if name.chars().count() > LONGEST {
        return Err(Error(format!("a version's name has at most {LONGEST} letters")));
    }
    Ok(name)
}

/// Keep the song as it is as a version, and answer its row. A song that is kept already is not kept twice, unless it gets
/// another name.
pub fn save(project: &Project, name: &str) -> Result<Value> {
    let (name, known, now) = (a_name(name)?, heads(project), Now::of(project)?);
    let row = |head: &Value, new: bool| {
        let mut row = told(head, &now.mark);
        row["new"] = new.into();
        row
    };
    let is_it = |head: &&Value| text(head, "mark") == now.mark && ["", text(head, "name")].contains(&name.as_str());
    if let Some(same) = known.iter().rfind(is_it) {
        return Ok(row(same, false));
    }
    let data = parsed(&now.text)?;
    let mut states = serde_json::Map::new();
    for (state, held) in &now.states {
        states.insert(state.clone(), project.put(held)?.into());
    }
    let sounds: serde_json::Map<String, Value> =
        sounds(&data).into_iter().map(|file| (file.clone(), stamp(&file))).collect();
    let n = 1 + known.last().map_or(0, number);
    let head = json!({
        "form": FORM, "n": n, "name": name, "saved": runs::now(), "edits": list(&data, "edits").len(), "mark": now.mark,
        "stand_ins": now.stand_ins, "states": states, "sounds": sounds,
    });
    fs::create_dir_all(folder(project))?;
    let mut packed = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::best());
    packed.write_all(&[dumps(&head, PLAIN).as_bytes(), b"\n", &now.text].concat())?;
    put_file(&folder(project).join(format!("{n:04}.gz")), &packed.finish()?)?;
    Ok(row(&head, true))
}

/// The version of this number, or the newest of this name: what it says of itself, and its project.json.
fn held(project: &Project, key: &str) -> Result<(Value, Vec<u8>)> {
    let (asked, known) = (py::words(key).join(" "), heads(project));
    let is_it = |head: &&Value| [head["n"].to_string().as_str(), text(head, "name")].contains(&asked.as_str());
    let Some(head) = known.iter().rfind(is_it) else {
        let names: Vec<String> = known.iter().map(label).collect();
        let names = if names.is_empty() { "none: zpkt daw save SONG".to_owned() } else { names.join(", ") };
        return Err(Error(format!("there is no version {asked}. The versions are {names}")));
    };
    if head["form"] != FORM {
        return Err(Error(format!("version {} was saved by a newer zpkt", label(head))));
    }
    let damaged = || Error(format!("version {} is damaged, so the song stays as it is", label(head)));
    let mut all = Vec::new();
    let file = fs::File::open(folder(project).join(format!("{:04}.gz", number(head))))?;
    flate2::read::GzDecoder::new(file).read_to_end(&mut all).map_err(|_| damaged())?;
    let at = all.iter().position(|byte| *byte == b'\n').ok_or_else(damaged)?;
    let song = all.split_off(at + 1);
    if mark(&song, head["stand_ins"].as_str(), &blobs(head))? != text(head, "mark") {
        return Err(damaged());
    }
    Ok((head.clone(), song))
}

/// The blob of each state.
fn blobs(head: &Value) -> BTreeMap<String, String> {
    let named = head["states"].as_object().into_iter().flatten();
    named.filter_map(|(state, blob)| Some((state.clone(), blob.as_str()?.to_owned()))).collect()
}

/// Can it be opened as it was? Answers the fingerprint of the Live set as it is now, where that is there.
fn checked(head: &Value, data: &Value) -> Result<Option<String>> {
    let source = get(data, "source");
    let now = source["als"].as_str().and_then(|als| fs::read(als).ok()).map(|held| sha(&held));
    if data["version"] != VERSION && now.as_deref().is_some_and(|now| now != text(source, "sha")) {
        return Err(Error(format!(
            "version {} is from an older zpkt, which has to read the Live set again. The set was changed since, so the \
             version can't be made as it was",
            label(head)
        )));
    }
    Ok(now)
}

/// The table of stand-ins. A state whose file is another one by now is read from its blob.
fn their_stand_ins(project: &Project, head: &Value) -> Result<Option<String>> {
    let Some(table) = head["stand_ins"].as_str() else { return Ok(None) };
    let there = states(Some(table))?;
    let mut moved = blobs(head);
    moved.retain(|state, blob| there.get(state).is_none_or(|held| sha(held) != *blob));
    if moved.is_empty() {
        return Ok(Some(table.to_owned()));
    }
    let home = resolved(&project.dir).join("blobs");
    moved.values_mut().for_each(|blob| *blob = home.join(&*blob).to_string_lossy().into_owned());
    Ok(Some(dumps(&with_states(&parsed(table.as_bytes())?, &moved), FILE)))
}

/// What is said of the sound files that are not as they were.
fn changed(head: &Value) -> Vec<String> {
    let mut out = Vec::new();
    for (file, was) in head["sounds"].as_object().into_iter().flatten().filter(|(_, was)| !was.is_null()) {
        let now = stamp(file);
        if now != *was {
            out.push(format!("{file} {}", if now.is_null() { "is not there any more" } else { "was changed since" }));
        }
    }
    out
}

/// A version to be rendered, and the song stays as it is.
pub struct Taken {
    pub row: Value,
    /// The version, in the song's folder.
    pub project: Project,
    /// The rows of its stand-ins.
    pub table: Vec<Value>,
    /// What is not as it was.
    pub changed: Vec<String>,
}

pub fn taken(project: &Project, key: &str) -> Result<Taken> {
    let (head, song) = held(project, key)?;
    let data = parsed(&song)?;
    let now = checked(&head, &data)?;
    if data["version"] != VERSION && now.is_some() {
        let name = label(&head);
        return Err(Error(format!(
            "version {name} is from an older zpkt. Open it once: that reads the Live set again"
        )));
    }
    let table = their_stand_ins(project, &head)?.unwrap_or_else(|| "[]".into());
    let project = Project { dir: project.dir.clone(), data };
    Ok(Taken { row: told(&head, ""), project, table: substitute::rows(table.as_bytes())?, changed: changed(&head) })
}

/// Put a version into the song: `{"opened": its row, "saved": the row of the song as it was, or null where a version had it
/// already, "notes": what is not as it was}`.
pub fn put_back(project: &Project, key: &str) -> Result<Value> {
    let (head, mut song) = held(project, key)?;
    let (mut data, mut notes) = (parsed(&song)?, changed(&head));
    let now = checked(&head, &data)?;
    let mut kept = Value::Null;
    if !listed(project)?.iter().any(|row| row["now"] == true) {
        kept = save(project, &format!("before opening {}", head["n"]))?;
    }
    if let Some(now) = now.filter(|now| data["source"]["sha"] != *now) {
        data["source"]["was"] = data["source"]["sha"].take();
        data["source"]["sha"] = now.into();
        song = dumps(&data, FILE).into_bytes();
        notes.push("the Live set was changed since. The song stays as it is in this version".into());
    }
    let (table, file) = (their_stand_ins(project, &head)?, project.dir.join(substitute::FILE));
    if table != fs::read_to_string(&file).ok() {
        match table {
            Some(table) => put_file(&file, table.as_bytes())?,
            None => drop(fs::remove_file(file)),
        }
        notes.push("the stand-ins for Live's devices are this version's own again".into());
    }
    put_file(&project.dir.join("project.json"), &song)?;
    Ok(json!({"opened": told(&head, text(&head, "mark")), "saved": kept, "notes": notes}))
}

/// The edits that only the first has, and those that only the other has.
pub fn differs(one: &Project, other: &Project) -> [Vec<String>; 2] {
    let edits = |project: &Project| -> Vec<String> {
        list(&project.data, "edits").iter().filter_map(Value::as_str).map(str::to_owned).collect()
    };
    let but = |some: &[String], others: &[String]| {
        let mut left = others.to_vec();
        let mut out = some.to_vec();
        out.retain(|line| left.iter().position(|other| other == line).map(|at| left.remove(at)).is_none());
        out
    };
    let (a, b) = (edits(one), edits(other));
    [but(&a, &b), but(&b, &a)]
}

/// Is this the folder, by whichever way it is named?
pub(crate) fn same_folder(one: &Path, other: &Path) -> bool {
    one == other || one.file_name() == other.file_name() && resolved(one) == resolved(other)
}
