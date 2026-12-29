//! The renders of a song: which stay, and which go (`zpkt.daw.renders`). They are made while somebody works, and can be
//! made again only where their song was saved as a version. A file that is meant to stay is an export: those have a folder
//! of their own, and nothing here touches it.
//!
//! What stays: the latest renders (a render is all that one command made), a file that a song or a version plays as a
//! clip, the whole songs of the chat's last messages, and a file with a name that zpkt doesn't give. Nothing goes by
//! itself until `zpkt daw renders --keep 5`, and then only what was made since.

use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;
use std::time::UNIX_EPOCH;

use regex::Regex;
use serde_json::Value;
use zpkt_base::project::{get, text};
use zpkt_base::rig::{self, Rig};
use zpkt_base::{Error, Project, Result};

use crate::places::Places;
use crate::versions::same_folder;
use crate::{py, runs, versions};

pub const KEEP: usize = 5;
/// Messages of a chat whose whole songs stay.
const CHATS: usize = 2;
/// As `Render::write` names a file.
static SONG: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^.*_[\d.e+-]+_(?:[0-9a-f]{8}|silent)\.wav$").expect("it is one"));
/// The edited place of one edit. Without a mark, the next takes its place.
static FIRST: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^.*_first_[0-9a-f]{8}\.wav$").expect("it is one"));

type Names = BTreeSet<String>;

/// A render on the disk.
#[derive(Clone, Debug)]
pub struct Found {
    pub file: PathBuf,
    pub bytes: u64,
    /// Seconds since 1970.
    pub made: f64,
    /// Why it stays, or nothing.
    pub stays: &'static str,
}

fn name_of(file: &Path) -> String {
    file.file_name().unwrap_or_default().to_string_lossy().into_owned()
}

/// When the oldest of the latest renders began, and the files of all of them. 0: there are no more than that.
fn latest(project: &Project, keep: usize) -> (f64, Names) {
    let found = fs::read_dir(project.dir.join("runs")).into_iter().flatten().flatten().map(|entry| entry.path());
    let is_one = |file: &PathBuf| {
        let name = name_of(file);
        name.ends_with(".json") && name.contains("-render")
    };
    let mut records: Vec<PathBuf> = found.filter(is_one).collect();
    records.sort_by_cached_key(|file| runs::order(&file.file_stem().unwrap_or_default().to_string_lossy()));
    let (mut seen, mut names) = (Vec::<Names>::new(), Names::new());
    for file in records.iter().rev() {
        // One that made no file, or not yet, counts for nothing.
        let Some(record) = fs::read(file).ok().and_then(|held| serde_json::from_slice::<Value>(&held).ok()) else {
            continue;
        };
        let Some(began) = get(&record, "began").as_f64() else { continue };
        let files = record["result"]["files"].as_object().into_iter().flatten();
        let made: Names = files.filter_map(|(_, row)| Some(name_of(Path::new(row["file"].as_str()?)))).collect();
        if !made.is_empty() && !seen.contains(&made) {
            names.extend(made.iter().cloned());
            seen.push(made);
            if seen.len() == keep {
                return (began, names);
            }
        }
    }
    (0.0, names)
}

/// The renders in this folder that a song or a version of one plays.
fn played(rig: &Rig, folder: &Path) -> Names {
    let mut out = Names::new();
    let mut look = |file: &str| {
        let file = Path::new(file);
        if file.parent().is_some_and(|home| same_folder(home, folder)) {
            out.insert(name_of(file));
        }
    };
    for project in runs::projects(rig).into_values().filter_map(|dir| Project::load(dir).ok()) {
        versions::sounds(&project.data).iter().for_each(|file| look(file));
        for head in versions::heads(&project) {
            head["sounds"].as_object().into_iter().flatten().for_each(|(file, _)| look(file));
        }
    }
    out
}

/// The whole songs that the chat can still switch between.
fn offered(rig: &Rig, folder: &Path) -> Names {
    let mut out = Names::new();
    let books = fs::read_dir(rig.home().join("chat")).into_iter().flatten().flatten().map(|entry| entry.path());
    for book in books.filter(|file| file.extension().is_some_and(|kind| kind == "jsonl")) {
        let Ok(held) = fs::read_to_string(book) else { continue };
        let mut left = CHATS;
        for row in held.lines().rev().filter_map(|line| serde_json::from_str::<Value>(line).ok()) {
            if text(&row, "type") != "turn" {
                continue;
            }
            let songs: Vec<&str> =
                ["song", "song_before"].iter().map(|key| text(&row, key)).filter(|song| !song.is_empty()).collect();
            if songs.is_empty() {
                continue;
            }
            for song in songs.into_iter().map(Path::new) {
                if song.parent().is_some_and(|home| same_folder(home, folder)) {
                    out.insert(name_of(song));
                }
            }
            left -= 1;
            if left == 0 {
                break;
            }
        }
    }
    out
}

/// Every render in the project's folder, and why it stays. The oldest first.
pub fn found(rig: &Rig, project: &Project, keep: usize) -> Vec<Found> {
    let folder = project.dir.join("renders");
    let (since, latest) = latest(project, keep);
    let mut out = Vec::new();
    for file in fs::read_dir(&folder).into_iter().flatten().flatten().map(|entry| entry.path()) {
        let name = name_of(&file);
        if !name.ends_with(".wav") || name.contains(".tmp.") {
            continue;
        }
        let (Ok(own), Ok(to)) = (fs::symlink_metadata(&file), fs::metadata(&file)) else { continue };
        let age = own.modified().unwrap_or(UNIX_EPOCH).duration_since(UNIX_EPOCH).unwrap_or_default();
        let made = age.as_secs() as f64 + 1e-9 * f64::from(age.subsec_nanos());
        let stays = if !SONG.is_match(&name) && !FIRST.is_match(&name) {
            "zpkt did not name it"
        } else if latest.contains(&name) || since == 0.0 || made >= since {
            "latest"
        } else {
            ""
        };
        out.push(Found { file, bytes: to.len(), made, stays });
    }
    if out.iter().any(|row| row.stays.is_empty()) {
        let (played, offered) = (played(rig, &folder), offered(rig, &folder));
        for row in out.iter_mut().filter(|row| row.stays.is_empty()) {
            let name = name_of(&row.file);
            if played.contains(&name) {
                row.stays = "a song plays it";
            } else if offered.contains(&name) {
                row.stays = "the chat offers it";
            }
        }
    }
    out.sort_by(|a, b| a.made.total_cmp(&b.made).then_with(|| a.file.cmp(&b.file)));
    out
}

/// Delete the renders that nothing keeps, and that were made after `since`. Answers which.
pub fn clear(rig: &Rig, project: &Project, keep: usize, since: f64) -> Result<Vec<Found>> {
    let mut gone = Vec::new();
    for row in found(rig, project, keep) {
        if row.stays.is_empty() && row.made >= since {
            match fs::remove_file(&row.file) {
                Err(why) if why.kind() != std::io::ErrorKind::NotFound => return Err(why.into()),
                _ => gone.push(row),
            }
        }
    }
    Ok(gone)
}

/// After a render: what the rig wants gone.
pub fn trim(rig: &Rig, places: &Places, project: &Project) -> Result<()> {
    let (keep, since) = places.renders();
    if keep > 0 {
        clear(rig, project, keep, since)?;
    }
    Ok(())
}

// ---- a file that is meant to stay ------------------------------------------------------------------------------------

fn typed(file: &str) -> PathBuf {
    let file = py::path(&rig::expanded(file, &rig::env).to_string_lossy());
    std::path::absolute(&file).unwrap_or(file)
}

/// Where somebody wants a file. One that is there already is never written over.
pub fn place(project: &Project, file: &str) -> Result<PathBuf> {
    let to = typed(file);
    if to.is_dir() {
        return export_to(project, Some(file), "");
    }
    if to.exists() {
        return Err(Error(format!("{} is there already", to.display())));
    }
    Ok(to)
}

/// Where an export goes: this file, or one in this folder, or one in the project's own exports/.
pub fn export_to(project: &Project, file: Option<&str>, version: &str) -> Result<PathBuf> {
    static UNFIT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[/:\\\x00-\x1f]+").expect("it is one"));
    let home = match file.filter(|file| !file.is_empty()) {
        Some(file) if !typed(file).is_dir() => return place(project, file),
        Some(file) => typed(file),
        None => std::path::absolute(&project.dir)?.join("exports"),
    };
    let title: Vec<&str> = [project.name(), version].into_iter().filter(|part| !part.is_empty()).collect();
    let title = title.join(" - ");
    let name = format!("{} {}", UNFIT.replace_all(&title, "-"), runs::when(runs::now()).replace(':', "."));
    let mut n = 1;
    loop {
        let to = home.join(if n > 1 { format!("{name} ({n}).wav") } else { format!("{name}.wav") });
        if !to.exists() {
            return Ok(to);
        }
        n += 1;
    }
}
