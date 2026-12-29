//! A project as the words need it: its data as project.json holds it, and a door to whoever makes edits in it.

use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};

use serde_json::Value;

use crate::no::{self, No};
use crate::py;

/// The main track's id.
pub const MAIN_ID: i64 = -2;

#[derive(Clone, Debug)]
pub struct Project {
    pub dir: PathBuf,
    pub data: Arc<Value>,
}

/// What makes edits in a project (`zpkt.daw.edits`, `zpkt.daw.substitute`). Each call answers new data; the project
/// that it was given stays as it is.
pub trait Edits: Send + Sync {
    /// The data with these edit lines made (`edits.apply`).
    fn apply(&self, dir: &Path, data: &Value, lines: &[String]) -> Result<Value, No>;

    /// The data with the stand-ins for Live's devices in place (`substitute.applied`).
    fn applied(&self, dir: &Path, data: &Value) -> Result<Value, No>;

    /// The edits made, and then the stand-ins put in (`substitute.edited`).
    fn edited(&self, dir: &Path, data: &Value, lines: &[String]) -> Result<Value, No>;
}

static EDITS: OnceLock<Box<dyn Edits>> = OnceLock::new();

/// Say who makes edits. The program does this once, when it starts.
pub fn edits_are_made_by(door: Box<dyn Edits>) {
    let _ = EDITS.set(door);
}

fn door() -> Result<&'static dyn Edits, No> {
    EDITS.get().map(|door| &**door).ok_or_else(|| No::Project("nobody makes edits in this program".into()))
}

fn list<'a>(value: &'a Value, name: &str) -> &'a [Value] {
    value.get(name).and_then(Value::as_array).map_or(&[], Vec::as_slice)
}

impl Project {
    pub fn new(dir: impl Into<PathBuf>, data: Value) -> Project {
        Project { dir: dir.into(), data: Arc::new(data) }
    }

    pub fn load(dir: &Path) -> Result<Project, No> {
        let file = dir.join("project.json");
        if !file.is_file() {
            return no::project(format!("{} holds no project.json: make one with `zpkt daw import`", dir.display()));
        }
        let data = serde_json::from_slice(&std::fs::read(&file)?).map_err(|why| No::Form(why.to_string()))?;
        Ok(Project::new(dir, data))
    }

    pub fn name(&self) -> &str {
        self.data["name"].as_str().unwrap_or("")
    }

    pub fn tempo(&self) -> f64 {
        self.data["tempo"].as_f64().unwrap_or(120.0)
    }

    pub fn tracks(&self) -> &[Value] {
        list(&self.data, "tracks")
    }

    /// The edits that were made in it so far.
    pub fn edits(&self) -> Vec<String> {
        list(&self.data, "edits").iter().map(py::text_of).collect()
    }

    pub fn track(&self, name: &str) -> Result<&Value, No> {
        let found = self.tracks().iter().find(|t| t["name"] == name || py::text_of(&t["id"]) == name);
        found.ok_or_else(|| {
            let names: Vec<&str> = self.tracks().iter().map(named).collect();
            No::Project(format!("no track {}: {}", py::repr(name), names.join(", ")))
        })
    }

    pub fn returns(&self) -> impl Iterator<Item = &Value> {
        self.tracks().iter().filter(|t| kind(t) == "return")
    }

    pub fn end_beat(&self) -> f64 {
        let ends = self.tracks().iter().flat_map(clips).filter_map(|c| c["end"].as_f64());
        ends.reduce(f64::max).unwrap_or(0.0)
    }

    pub fn apply(&self, lines: &[String]) -> Result<Project, No> {
        Ok(Project::new(self.dir.clone(), door()?.apply(&self.dir, &self.data, lines)?))
    }

    pub fn applied(&self) -> Result<Project, No> {
        Ok(Project::new(self.dir.clone(), door()?.applied(&self.dir, &self.data)?))
    }

    pub fn edited(&self, lines: &[String]) -> Result<Project, No> {
        Ok(Project::new(self.dir.clone(), door()?.edited(&self.dir, &self.data, lines)?))
    }
}

pub fn named(track: &Value) -> &str {
    track["name"].as_str().unwrap_or("")
}

pub fn kind(track: &Value) -> &str {
    track["kind"].as_str().unwrap_or("")
}

pub fn clips(track: &Value) -> &[Value] {
    list(track, "clips")
}

pub fn sends(track: &Value) -> &[Value] {
    list(track, "sends")
}

/// An envelope of the track's own: "volume", "pan" or "on".
pub fn moves<'a>(track: &'a Value, what: &str) -> &'a [Value] {
    track.get("moves").map_or(&[], |all| list(all, what))
}

pub fn send_moves(track: &Value, index: usize) -> &[Value] {
    track.get("send_moves").map_or(&[], |all| list(all, &index.to_string()))
}
