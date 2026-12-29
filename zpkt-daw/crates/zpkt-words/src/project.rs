//! A project as the words need it, and a door to whoever makes edits in it.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use serde_json::Value;
pub use zpkt_base::project::{MAIN_ID, Project, list, number};
use zpkt_base::project::{get, text};

use crate::no::{self, No};

/// What makes edits in a project (`zpkt.daw.edits`, `zpkt.daw.substitute`). Each call answers a new project; the one that
/// it was given stays as it is.
pub trait Edits: Send + Sync {
    /// The project with these edit lines made (`edits.apply`).
    fn apply(&self, project: &Project, lines: &[String]) -> Result<Project, No>;

    /// The project with the stand-ins for Live's devices in place (`substitute.applied`).
    fn applied(&self, project: &Project) -> Result<Project, No>;

    /// The edits made, and then the stand-ins put in (`substitute.edited`).
    fn edited(&self, project: &Project, lines: &[String]) -> Result<Project, No>;
}

static EDITS: OnceLock<Box<dyn Edits>> = OnceLock::new();

/// Say who makes edits. The program does this once, when it starts.
pub fn edits_are_made_by(door: Box<dyn Edits>) {
    let _ = EDITS.set(door);
}

pub fn edits() -> Result<&'static dyn Edits, No> {
    EDITS.get().map_or_else(|| no::project("nobody makes edits in this program"), |door| Ok(&**door))
}

pub fn named(track: &Value) -> &str {
    text(track, "name")
}

pub fn kind(track: &Value) -> &str {
    text(track, "kind")
}

/// An envelope of the track's own: "volume", "pan" or "on".
pub fn moves<'a>(track: &'a Value, what: &str) -> &'a [Value] {
    list(get(track, "moves"), what)
}

pub fn send_moves(track: &Value, index: usize) -> &[Value] {
    list(get(track, "send_moves"), &index.to_string())
}

/// The projects that can be opened now, by their names (`runs.projects`).
pub fn projects() -> Result<BTreeMap<String, PathBuf>, No> {
    let book = std::fs::read_to_string(crate::home()?.join("projects.json")).unwrap_or_default();
    let book: BTreeMap<String, Value> = serde_json::from_str(&book).unwrap_or_default();
    let named = book.into_iter().filter_map(|(name, folder)| Some((name, PathBuf::from(folder.as_str()?))));
    Ok(named.filter(|(_, folder)| folder.join("project.json").is_file()).collect())
}

/// The project of this name, or the one in this folder (`runs.find`).
pub fn find(key: &str) -> Result<Project, No> {
    let known = projects()?;
    if let Some(folder) = known.get(key) {
        return Ok(Project::load(folder)?);
    }
    let folder = zpkt_base::rig::expanded(key, &zpkt_base::rig::env);
    if Path::new(&folder).join("project.json").is_file() {
        return Ok(Project::load(folder)?);
    }
    let names: Vec<String> = known.into_keys().collect();
    let some = if names.is_empty() { "(none: zpkt daw import SET)".into() } else { names.join(", ") };
    no::project(format!("no project {}; the projects are {some}", crate::py::repr(key)))
}
