//! A song that starts from nothing: a tempo, a master, and no Live set behind it.

use std::path::PathBuf;

use serde_json::json;
use zpkt_base::json::sha;
use zpkt_base::project::{MAIN_ID, dict, quoted};
use zpkt_base::rig::Rig;
use zpkt_base::{Error, Project, Result, Value};

use crate::{py, runs};

/// Beats.
pub const BAR: f64 = 4.0;
/// What Live takes too.
const TEMPO: std::ops::RangeInclusive<f64> = 20.0..=999.0;
const BARS: std::ops::RangeInclusive<i64> = 1..=2000;
/// Letters of a name.
const LONGEST: usize = 80;

fn main() -> Value {
    dict([
        ("id", MAIN_ID.into()),
        ("name", "Main".into()),
        ("kind", "main".into()),
        ("group", (-1).into()),
        ("out", "none".into()),
        ("volume", 1.0.into()),
        ("pan", 0.0.into()),
        ("on", true.into()),
        ("sends", json!([])),
        ("clips", json!([])),
        ("devices", json!([])),
        ("xml", "".into()),
        ("print", sha(b"a new main track").into()),
        ("flags", json!([])),
        ("added", true.into()),
    ])
}

/// How long the song is at least, in beats, for so many bars.
pub fn beats(bars: i64) -> Result<f64> {
    if BARS.contains(&bars) {
        return Ok(bars as f64 * BAR);
    }
    Err(Error(format!("a song has {} to {} bars, not {bars}", BARS.start(), BARS.end())))
}

/// The name is a folder's too.
fn a_name(name: &str) -> Result<String> {
    let name = py::words(name).join(" ");
    let bad = |ch: char| ch.is_control() || matches!(ch, '/' | '\\' | ':');
    if name.is_empty() || name.starts_with(['.', '-', '~']) || name.contains(bad) {
        return Err(Error(format!("{} can't be a song's name: a folder is called like it", quoted(&name))));
    }
    if name.chars().count() > LONGEST {
        return Err(Error(format!("a song's name has at most {LONGEST} letters")));
    }
    Ok(name)
}

/// Make the song, in `to` or beside the projects that come from Live sets, and write it down.
pub fn new(rig: &Rig, name: &str, tempo: f64, bars: Option<i64>, to: Option<PathBuf>) -> Result<Project> {
    let name = a_name(name)?;
    if !TEMPO.contains(&tempo) {
        let (low, high) = (TEMPO.start(), TEMPO.end());
        return Err(Error(format!("a tempo is {low} to {high} BPM, not {}", py::g(tempo))));
    }
    let beats = bars.map(beats).transpose()?;
    let alike = |other: &String| other.to_lowercase() == name.to_lowercase();
    if let Some(there) = runs::projects(rig).into_keys().find(alike) {
        return Err(Error(format!("there is a song {} already", quoted(&there))));
    }
    let folder = to.unwrap_or_else(|| rig.sets_dir.join("daw").join(&name));
    if std::fs::read_dir(&folder).is_ok_and(|mut held| held.next().is_some()) {
        return Err(Error(format!("{} is there already, and not empty", folder.display())));
    }
    let mut song = Project::new(folder, &name, tempo)?;
    if let Some(beats) = beats {
        song.data["beats"] = beats.into();
    }
    song.tracks_mut().push(main());
    song.save()?;
    runs::register(rig, &song)?;
    Ok(song)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_name_is_a_folders_too() {
        assert_eq!(a_name("  Late   night 2 ").unwrap(), "Late night 2");
        for bad in ["", " ", "a/b", "..", ".x", "-x", "a\nb\u{7}", "~", &"x".repeat(81)] {
            assert!(a_name(bad).is_err(), "{bad:?}");
        }
        assert_eq!(beats(16).unwrap(), 64.0);
        assert!(beats(0).is_err() && beats(-4).is_err() && beats(2001).is_err());
    }
}
