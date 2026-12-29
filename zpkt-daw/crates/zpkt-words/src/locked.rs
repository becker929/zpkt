//! The locked songs: what was asked about them is for testing, and nothing may ever learn from it.
//!
//! A planner that has seen a song once knows it. So a fair test needs whole songs that were never in a prompt as an
//! example, never made into invented data, and never trained on. One rule decides, in one place: `side`.
//!
//! What was chosen once is in `<data_dir>/daw/plans/locked.json`. A song that comes up later is locked when its hash
//! says so: one in `ONE_IN`. The first pick itself, and what guards a training, stay in Python with the trainings
//! (`zpkt.daw.locked`), and both read the same file.
//!
//! A song has many names: "HW003 drums", "song_HW003_drums", "hw003 v2.als". `key` makes them one. `also` in the file
//! adds what it cannot see: `{"also": {"night drive": "hw003"}}`.

use std::collections::HashMap;
use std::path::PathBuf;

use serde_json::Value;
use zpkt_base::json::sha;

use crate::no::{self, No};
use crate::{files, py, rx};

const ONE_IN: u64 = 5; // of the songs that come later

/// The folder of the plans, which nobody else may look into.
pub fn home() -> Result<PathBuf, No> {
    let folder = crate::home()?.join("plans");
    files::folder(&folder)?;
    Ok(folder)
}

/// Where something that was said about a song belongs. Neither: nobody knows the song, so it may be a locked one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Side {
    Test,
    Learn,
    Neither,
}

/// What was chosen.
#[derive(Default)]
pub struct Locked {
    songs: HashMap<String, bool>,
    also: HashMap<String, String>,
}

impl Locked {
    /// A file that cannot be read stops everything: better no lesson than one from the test.
    pub fn now() -> Result<Locked, No> {
        let file = crate::home()?.join("plans/locked.json");
        let read = match std::fs::read(&file) {
            Err(why) if why.kind() == std::io::ErrorKind::NotFound => return Ok(Locked::default()),
            Err(why) => Err(why.to_string()),
            Ok(text) => serde_json::from_slice::<Value>(&text).map_err(|why| why.to_string()),
        };
        let kept = read.and_then(|kept| {
            let songs = kept["songs"].as_object().ok_or("it has no songs")?;
            let also = kept["also"].as_object().cloned().unwrap_or_default();
            Ok(Locked {
                songs: songs.iter().map(|(song, shut)| (song.clone(), py::truthy(shut))).collect(),
                also: also.iter().map(|(name, song)| (name.clone(), py::text_of(song))).collect(),
            })
        });
        kept.or_else(|why: String| {
            no::project(format!("{} can't be read, so nothing may be learned from: {why}", file.display()))
        })
    }

    /// Is this song (any name of it) for testing alone? A song without a name is not; see `side`.
    pub fn holds(&self, song: &str) -> bool {
        let one = key(song);
        let one = self.also.get(&one).unwrap_or(&one);
        self.songs.get(one).copied().unwrap_or_else(|| !one.is_empty() && turn(one).is_multiple_of(ONE_IN))
    }

    pub fn side(&self, song: &str) -> Side {
        if key(song).is_empty() {
            Side::Neither
        } else if self.holds(song) {
            Side::Test
        } else {
            Side::Learn
        }
    }
}

/// One name for a song, whatever its set, copy or project is called. "": there is no name to tell it by.
pub fn key(name: &str) -> String {
    let last = name.split('/').rfind(|part| !matches!(*part, "" | ".")).unwrap_or("").to_lowercase();
    let plain = rx!(r"\.(?:als|adg|zpkt)\z").sub(&last, |_| String::new());
    // HW003: what a person numbers their songs with
    if let Some(hit) = rx!(r"(?<![a-z0-9])([a-z]{2,4})[ _-]?(\d{3})(?!\d)").find(&plain) {
        return format!("{}{}", hit.at(1), hit.at(2));
    }
    let words = rx!(r"[\W_]+").sub(&plain, |_| " ".into());
    let words = words.trim();
    let not_a_name = rx!(
        r"\b(?:song|lab|copy|orig(?:inal)?|short|long|edit|final|new|old|test|mix|master|drums?|stems?|version|take|project|set|v ?\d+|\d+)\b"
    );
    let rest = py::spaced(&not_a_name.sub(words, |_| " ".into()));
    if rest.is_empty() { words.to_owned() } else { rest }
}

fn turn(song: &str) -> u64 {
    hash(&["locked", song])
}

/// The first twelve digits of a hash of these lines, as a number that nobody chose.
pub fn hash(lines: &[&str]) -> u64 {
    u64::from_str_radix(&sha(lines.join("\n").as_bytes())[..12], 16).unwrap_or_default()
}
