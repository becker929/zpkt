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

/// Restores `source.was` back into `source.sha`, returning true if modified.
fn normalize_source_was(data: &mut Value) -> bool {
    if let Some(source) = data["source"].as_object_mut()
        && let Some(was) = source.shift_remove("was")
    {
        source.insert("sha".into(), was);
        return true;
    }
    false
}

impl Now {
    fn of(project: &Project) -> Result<Now> {
        let mut held = fs::read(project.dir.join("project.json"))?;
        let mut data = parsed(&held)?;
        // An opened version's set is the one that it came from again.
        if normalize_source_was(&mut data) {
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

/// Returns true if `file` is a numbered `<digits>.gz` version archive.
fn is_version_archive(file: &Path) -> bool {
    let stem = file.file_stem().unwrap_or_default().as_encoded_bytes();
    file.extension().is_some_and(|kind| kind == "gz") && !stem.is_empty() && stem.iter().all(u8::is_ascii_digit)
}

/// What each version says of itself, the oldest first. A damaged one is left out: the others can still be opened.
pub fn heads(project: &Project) -> Vec<Value> {
    let files = fs::read_dir(folder(project)).into_iter().flatten().flatten().map(|entry| entry.path());
    let head = |file: PathBuf| -> Option<Value> {
        let mut line = Vec::new();
        BufReader::new(flate2::read::GzDecoder::new(fs::File::open(file).ok()?)).read_until(b'\n', &mut line).ok()?;
        serde_json::from_slice::<Value>(&line).ok().filter(|head| number(head) > 0)
    };
    let mut out: Vec<Value> = files.filter(|file| is_version_archive(file)).filter_map(head).collect();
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

/// Finds an existing version with the same mark and matching (or empty) name.
fn find_same_version<'a>(known: &'a [Value], now_mark: &str, name: &str) -> Option<&'a Value> {
    known.iter().rfind(|head| text(head, "mark") == now_mark && ["", text(head, "name")].contains(&name))
}

/// Computes the next sequential version number safely from known version headers.
fn next_version_number(known: &[Value]) -> i64 {
    known.iter().map(number).max().unwrap_or(0).max(0).saturating_add(1)
}

/// Finds the newest version matching either its numeric ID or its name.
fn find_matching_version<'a>(known: &'a [Value], asked: &str) -> Option<&'a Value> {
    known.iter().rfind(|head| [head["n"].to_string().as_str(), text(head, "name")].contains(&asked))
}

/// Splits a decompressed version archive into its first-line JSON header and `project.json` bytes.
fn split_archive_payload(all: &[u8]) -> Option<(&[u8], &[u8])> {
    let at = all.iter().position(|byte| *byte == b'\n')?;
    Some((&all[..at], &all[at + 1..]))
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
    if let Some(same) = find_same_version(&known, &now.mark, &name) {
        return Ok(row(same, false));
    }
    let data = parsed(&now.text)?;
    let mut states = serde_json::Map::new();
    for (state, held) in &now.states {
        states.insert(state.clone(), project.put(held)?.into());
    }
    let sounds: serde_json::Map<String, Value> =
        sounds(&data).into_iter().map(|file| (file.clone(), stamp(&file))).collect();
    let n = next_version_number(&known);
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
    let Some(head) = find_matching_version(&known, &asked) else {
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
    let (_, song) = split_archive_payload(&all).ok_or_else(damaged)?;
    let song = song.to_vec();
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

/// Rewrites stand-in state paths to point at saved blobs whenever the live state's SHA differs.
fn rewrite_stand_in_blobs(
    table: &str,
    mut head_blobs: BTreeMap<String, String>,
    live_shas: &BTreeMap<String, String>,
    blobs_dir: &Path,
) -> Result<String> {
    head_blobs.retain(|state, blob| live_shas.get(state).is_none_or(|live| live != blob));
    if head_blobs.is_empty() {
        return Ok(table.to_owned());
    }
    head_blobs.values_mut().for_each(|blob| *blob = blobs_dir.join(&*blob).to_string_lossy().into_owned());
    Ok(dumps(&with_states(&parsed(table.as_bytes())?, &head_blobs), FILE))
}

/// The table of stand-ins. A state whose file is another one by now is read from its blob.
fn their_stand_ins(project: &Project, head: &Value) -> Result<Option<String>> {
    let Some(table) = head["stand_ins"].as_str() else { return Ok(None) };
    let there = states(Some(table))?;
    let live_shas = there.iter().map(|(state, held)| (state.clone(), sha(held))).collect();
    let home = resolved(&project.dir).join("blobs");
    Ok(Some(rewrite_stand_in_blobs(table, blobs(head), &live_shas, &home)?))
}

/// Reports sound files whose current stamp differs from the recorded stamp.
fn describe_changed_sounds(recorded: &serde_json::Map<String, Value>, current: impl Fn(&str) -> Value) -> Vec<String> {
    let mut out = Vec::new();
    for (file, was) in recorded.iter().filter(|(_, was)| !was.is_null()) {
        let now = current(file);
        if now != *was {
            out.push(format!("{file} {}", if now.is_null() { "is not there any more" } else { "was changed since" }));
        }
    }
    out
}

/// What is said of the sound files that are not as they were.
fn changed(head: &Value) -> Vec<String> {
    head["sounds"].as_object().map_or_else(Vec::new, |recorded| describe_changed_sounds(recorded, stamp))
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

/// Computes the multiset difference `[only_in_a, only_in_b]` between two edit lists.
fn diff_edit_lists(a: &[String], b: &[String]) -> [Vec<String>; 2] {
    let but = |some: &[String], others: &[String]| {
        let mut left = others.to_vec();
        let mut out = some.to_vec();
        out.retain(|line| left.iter().position(|other| other == line).map(|at| left.remove(at)).is_none());
        out
    };
    [but(a, b), but(b, a)]
}

/// The edits that only the first has, and those that only the other has.
pub fn differs(one: &Project, other: &Project) -> [Vec<String>; 2] {
    let edits = |project: &Project| -> Vec<String> {
        list(&project.data, "edits").iter().filter_map(Value::as_str).map(str::to_owned).collect()
    };
    let (a, b) = (edits(one), edits(other));
    diff_edit_lists(&a, &b)
}

/// Is this the folder, by whichever way it is named?
pub(crate) fn same_folder(one: &Path, other: &Path) -> bool {
    one == other || one.file_name() == other.file_name() && resolved(one) == resolved(other)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn version_names_archives_and_matching() {
        assert!(is_version_archive(Path::new("/p/versions/0003.gz")));
        assert!(!is_version_archive(Path::new("/p/versions/.gz")));
        assert!(!is_version_archive(Path::new("/p/versions/abc.gz")));
        assert!(!is_version_archive(Path::new("/p/versions/0003.json")));

        assert_eq!(a_name("  chorus   v2  ").unwrap(), "chorus v2");
        assert_eq!(a_name("").unwrap(), "");
        assert!(a_name("42").is_err());
        assert!(a_name("NOW").is_err());
        assert!(a_name(&"a".repeat(LONGEST + 1)).is_err());

        let known = vec![
            json!({"n": 1, "name": "intro", "mark": "m1", "saved": 10, "edits": 2}),
            json!({"n": 2, "name": "intro", "mark": "m2", "saved": 20, "edits": 3}),
        ];
        assert_eq!(next_version_number(&known), 3);
        assert_eq!(next_version_number(&[]), 1);
        assert_eq!(next_version_number(&[json!({"n": i64::MAX})]), i64::MAX);
        // Newest matching name wins
        assert_eq!(find_matching_version(&known, "intro").map(number), Some(2));
        assert_eq!(find_matching_version(&known, "1").map(number), Some(1));
        assert_eq!(find_same_version(&known, "m2", "").map(number), Some(2));
        assert_eq!(find_same_version(&known, "m2", "other"), None);
    }

    #[test]
    fn source_normalization_blobs_sounds_and_diffs() {
        let mut data = json!({"source": {"sha": "new", "was": "old"}});
        assert!(normalize_source_was(&mut data));
        assert_eq!(data["source"]["sha"], "old");
        assert!(data["source"].get("was").is_none());
        assert!(!normalize_source_was(&mut data));

        assert_eq!(
            split_archive_payload(b"{\"n\":1}\n{\"tracks\":[]}"),
            Some((b"{\"n\":1}".as_slice(), b"{\"tracks\":[]}".as_slice()))
        );
        assert_eq!(split_archive_payload(b"no-newline"), None);

        let table = r#"[{"state":"/a/s1"},{"state":"/a/s2"}]"#;
        let head_blobs = BTreeMap::from([("/a/s1".into(), "h1".into()), ("/a/s2".into(), "h2".into())]);
        let live_shas = BTreeMap::from([("/a/s1".into(), "h1".into()), ("/a/s2".into(), "changed".into())]);
        let rewritten = rewrite_stand_in_blobs(table, head_blobs, &live_shas, Path::new("/proj/blobs")).unwrap();
        assert!(rewritten.contains("/a/s1"));
        assert!(rewritten.contains("/proj/blobs/h2"));

        let recorded = json!({"a.wav": [10, 1], "b.wav": [20, 2], "c.wav": null}).as_object().unwrap().clone();
        let notes = describe_changed_sounds(&recorded, |f| match f {
            "a.wav" => json!([10, 1]),
            "b.wav" => Value::Null,
            _ => Value::Null,
        });
        assert_eq!(notes, vec!["b.wav is not there any more"]);

        let [only_a, only_b] = diff_edit_lists(&["x".into(), "x".into(), "y".into()], &["x".into(), "z".into()]);
        assert_eq!(only_a, vec!["x", "y"]);
        assert_eq!(only_b, vec!["z"]);
    }

    struct Rng(u64);
    impl Rng {
        fn next_u64(&mut self) -> u64 {
            let mut x = self.0;
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            self.0 = x;
            x
        }
        fn range(&mut self, max: usize) -> usize {
            if max == 0 { 0 } else { (self.next_u64() as usize) % max }
        }
        fn text(&mut self, max_len: usize) -> String {
            const ALPHABET: &[u8] = b"abcNOW0123456789 ._-/\n";
            let len = self.range(max_len + 1);
            (0..len).map(|_| ALPHABET[self.range(ALPHABET.len())] as char).collect()
        }
    }

    #[test]
    fn fuzz_versions_pure_core() {
        let mut rng = Rng(0x7665_7273_696f_6e73);
        for _ in 0..1000 {
            let s1 = rng.text(90);
            let s2 = rng.text(40);

            if let Ok(clean) = a_name(&s1) {
                assert!(clean.chars().count() <= LONGEST);
                assert_ne!(clean.to_lowercase(), NOW);
            }

            let archive = PathBuf::from(format!("/v/{s2}.gz"));
            let _ = is_version_archive(&archive);

            let n = (rng.next_u64() as i64).clamp(-5, 10_000);
            let head = json!({"n": n, "name": s2, "mark": s1, "saved": 0, "edits": 0});
            let _ = label(&head);
            let _ = told(&head, &s1);
            assert!(next_version_number(std::slice::from_ref(&head)) >= 1);
            let _ = find_matching_version(std::slice::from_ref(&head), &s2);
            let _ = find_same_version(&[head], &s1, &s2);

            let payload = format!("{s1}\n{s2}");
            let (line1, rest) = split_archive_payload(payload.as_bytes()).unwrap();
            assert_eq!(line1.len() + 1 + rest.len(), payload.len());

            let mut data = json!({"source": {"sha": s1, "was": s2}});
            assert!(normalize_source_was(&mut data));
            assert!(!normalize_source_was(&mut data));

            let a: Vec<String> = (0..rng.range(6)).map(|_| rng.text(6)).collect();
            let b: Vec<String> = (0..rng.range(6)).map(|_| rng.text(6)).collect();
            let [only_a, only_b] = diff_edit_lists(&a, &b);
            assert_eq!(a.len() - only_a.len(), b.len() - only_b.len());

            let mut states = BTreeMap::new();
            states.insert(s2.clone(), "blob123".to_owned());
            let tree = json!([{"state": s2, "nested": {"file": s1}}]);
            let _ = with_states(&tree, &states);
            let _ = sounds(&json!({"tracks": tree}));
            let _ = mark(s1.as_bytes(), None, &states).unwrap();
        }
    }
}
