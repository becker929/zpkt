//! A project as the words need it.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde_json::Value;
pub use zpkt_base::project::{MAIN_ID, Project, list, number};
use zpkt_base::project::{get, text};
use zpkt_project::{edits, substitute};

use crate::no::{self, No};

/// The project with these edit lines made (`edits.apply`). The one that it was given stays as it is.
pub fn apply(project: &Project, lines: &[String]) -> Result<Project, No> {
    Ok(edits::apply(project, lines)?)
}

/// Do these edit lines change what the song sounds like, with the stand-ins for Live's devices in place?
pub fn changes(project: &Project, lines: &[String]) -> Result<bool, No> {
    let edited = substitute::edited(project, lines, &mut |_| {})?;
    let before = substitute::applied(project, &mut |_| {})?;
    let before = before.as_ref().unwrap_or(project);
    Ok(!crate::py::equal(&edited.data["tracks"], &before.data["tracks"]))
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
    let some = if names.is_empty() { "(none: zpkt daw new NAME --tempo 128)".into() } else { names.join(", ") };
    no::project(format!("no project {}; the projects are {some}", crate::py::repr(key)))
}
