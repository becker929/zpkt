//! The project that zpkt daw owns: one folder, a project.json and the blobs it names (`zpkt.daw.model`).
//!
//! What is in it is plain JSON (`data`), in the order it was read. The functions here only save a few words: a track is
//! a `Value`, and `text(track, "name")` its name.

use std::path::{Path, PathBuf};

use serde_json::{Map, Value, json};

use crate::json::{FILE, dumps, sha};
use crate::{Error, Result};

pub const VERSION: i64 = 10;
/// The main track's id. Live gives it none, and a track of the set may well have the id 0.
pub const MAIN_ID: i64 = -2;
pub const PLUGIN_KINDS: [&str; 3] = ["vst2", "vst3", "au"];

static NOTHING: Value = Value::Null;

#[derive(Clone, Debug)]
pub struct Project {
    pub dir: PathBuf,
    pub data: Value,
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
            return Err(Error(format!("{} holds no project.json: make one with `zpkt daw import`", dir.display())));
        }
        Ok(Project { data: serde_json::from_slice(&std::fs::read(file)?)?, dir })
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
        if !file.exists() {
            std::fs::create_dir_all(self.dir.join("blobs"))?;
            std::fs::write(file, data)?;
        }
        Ok(name)
    }

    pub fn blob(&self, name: &str) -> Result<Vec<u8>> {
        let file = self.dir.join("blobs").join(name);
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
        self.tracks().iter().position(|track| text(track, "name") == key || id(track).to_string() == key).ok_or_else(
            || {
                let names: Vec<&str> = self.tracks().iter().map(|track| text(track, "name")).collect();
                Error(format!("no track {}: {}", quoted(key), names.join(", ")))
            },
        )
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
        let bus = format!("track:{}", id(into));
        self.tracks()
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

    pub fn end_beat(&self) -> f64 {
        let ends = self.tracks().iter().flat_map(|track| list(track, "clips")).map(|clip| number(clip, "end"));
        ends.reduce(f64::max).unwrap_or(0.0)
    }
}

/// Write a file under a name of this process first, so that nobody ever reads half of it.
pub fn put_file(file: &Path, data: &[u8]) -> Result<()> {
    let mut name = file.file_name().unwrap_or_default().to_owned();
    name.push(format!(".{}.tmp", std::process::id()));
    let tmp = file.with_file_name(name);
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
