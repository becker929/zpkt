//! `zpkt daw chat`: a message in plain words becomes edits in the song, and the changed bars play.
//!
//! **It is off until `daw_chat = true` is in `rig.toml`**, because it sends words of yours away. A quick model answers
//! (`crate::openrouter`: which one, and who runs it). A slower and stronger one is asked in three cases: nobody else answers,
//! an edit of the quick one can't be made, or the message begins with "careful:".
//!
//! **What leaves this machine** is `openrouter::body_of`, and nothing else: rules that are always the same, the song in one
//! line a track, up to `BEFORE` earlier messages of this conversation with their edits, and the message. `--show` prints it. No
//! path, no sound and not the song's name is in it.
//!
//! **A message is one step.** The model's edits are tried on a copy of the song first. They are kept all at once by `zpkt daw
//! set`, or none is. An edit that can't be made is named, with why. An answer that breaks off changes nothing.
//!
//! **Each step can be heard against the one before.** `Turn::before` and `Turn::after` are two files with the same bars, old and
//! new. `undo` keeps the old one: the project's file is put back as it was, to the last letter.
//!
//! **A vague message gets several versions** (`checks::vague`: "make the drop bigger"). They are asked for side by side, and
//! rendered with `zpkt daw render --variant`, so the song stays as it is. `keep` makes one.
//!
//! **A message that can mean several things** ("unmute the kick", in a song with two) gets a version for each meaning, two to
//! four, in one answer. Each is named by what it does, the best guess first (`words::readings`, `Chat::meanings`). Those that
//! sound the same are one. Where one meaning is left, it is made as ever.
//!
//! **Some messages need no model**: who is heard, bars to play, and tracks alone (`crate::heard`, `crate::play`, `crate::solo`).
//!
//! **The edits and the sound are made by commands**: `zpkt daw set` and `zpkt daw render` of this program, or of the one that
//! `daw_chat_program` names. So an edit goes through shadow mode like any agent's, with your own words as its prompts.
//!
//! **More kinds of edits** (notes, and what else `crate::kinds` names) are told to the model only when a message needs them.
//!
//! **A question about the sound** ("does the bass mask the kick?") is answered by measuring, with no model (`crate::hears`).
//!
//! The conversation, what it cost and the songs of before are in `<data_dir>/daw/chat`, on this machine only, for its owner
//! alone. The chat in Python reads and writes the same files.

mod pool;
pub(crate) mod state;

use std::collections::{BTreeSet, HashMap, HashSet};
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError, channel};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use zpkt_base::project::{get, list, text};
use zpkt_base::rig::Rig;
use zpkt_project::places::resolved;
use zpkt_project::runs;
use zpkt_project::versions as on_the_shelf;
use zpkt_words::orders::Edit;
use zpkt_words::words::BAR;
use zpkt_words::{Project, Row, clock, files, py, rx};

use crate::ears::Gone;
use crate::kinds::{self, Kind, Needed};
use crate::offline::{self, Server};
use crate::openrouter::{self, CAREFUL, Door, Failed, Mind, QUICK};
use crate::sound::{Sound, cut};
use crate::words::{self, Meaning, Said, in_plain, rows, track_of, tried};
use crate::{Wrong, beats, called, checks, claude, ears, heard, hears, order, play, solo, standing, time, tracks};

pub use pool::{ChatOptions, EVERY, Place, Who, enabled_tiers, load_options, old_of, save_options};

/// Earlier messages that go along.
const BEFORE: usize = 8;
/// After so long a conversation is another one.
const REST_S: f64 = 6.0 * 3600.0;
/// Songs of before that are kept.
const UNDOS: i64 = 20;
/// Names the conversation for shadow mode's log (`zpkt_words::asked`).
pub const SESSION: &str = "ZPKT_CHAT_SESSION";
/// Bars that a kind's versions play, where the edited tracks are heard for so long.
const ROUND: i64 = 8;
/// Versions that one message may ask for. Where they have names, it may be more.
const MOST: usize = 8;
const MOST_NAMED: usize = 12;
/// Versions, where nothing says how many.
const USUAL: usize = 3;
/// The names of the song as it was, beside versions and beside a clear edit.
pub const OLD: [&str; 2] = ["now", "before"];
const PROJECT: &str = "project.json";
const STOPPED: &str = "zpkt was stopped before this could be played";
const UNDONE: &str = "no edit was made for this part, and the model didn't say why";
/// How often the model may ask something of the song before it answers.
const MOST_LOOKS: usize = 4;
/// No command of the chat takes this long, a whole song with stretched clips neither.
const HANGS: Duration = Duration::from_secs(600);
/// A sound that is as good as none (-60 dB).
const FAINT: f32 = 1e-3;

/// News while a message is worked on: "edits", "playing", "whole", "options", and for versions "versions" and "version".
pub type Tell<'a> = &'a dyn Fn(&str, &Turn);

/// What came of one message.
#[derive(Clone, Debug, Default)]
pub struct Turn {
    pub message: String,
    pub id: i64,
    /// Those that were made, complete.
    pub edits: Vec<Edit>,
    /// And as lines of `zpkt daw set`.
    pub lines: Vec<String>,
    /// In words, a line for each thing.
    pub changed: Vec<String>,
    /// One line for a field that is long: {field: line}.
    pub short: Row,
    /// {"edit", "why"}: what could not be made.
    pub left_out: Vec<Row>,
    /// {"edit", "why"}: made, but the message doesn't say so.
    pub doubts: Vec<Row>,
    /// Why nobody can hear this edit, where that is so. To be shown at the A/B.
    pub silent: String,
    /// A line for each track that the sound goes without: it can't be played yet.
    pub missing: Vec<String>,
    /// {"track", "what", "heard"}: the same (`crate::ears::Gone`).
    pub without: Vec<Row>,
    /// The model's own words: an answer, a question back, or which part is not done.
    pub said: String,
    /// Why nothing was changed, where that is a fault.
    pub failed: String,
    pub model: String,
    pub host: String,
    /// Hosts that did not do: {"model", "host", "why"}.
    pub asked_before: Vec<Value>,
    pub dollars: f64,
    /// That `before` and `after` play, first and last.
    pub bars: Option<(i64, i64)>,
    /// Two sound files with the same bars.
    pub before: String,
    pub after: String,
    /// dB that `after` is louder: the louder one always seems better.
    pub louder: Option<f64>,
    /// The whole song's file, and as it was.
    pub song: String,
    pub song_before: String,
    /// Several to choose from, and none is made: see `Chat::offer`.
    pub versions: Vec<Row>,
    /// Which is in the song: "after" or "before", and with versions "A", "now" ... See `Chat::keep`.
    pub kept: String,
    /// Why there is nothing to hear, though the edits are made.
    pub no_sound: String,
    /// Answered by measuring, on this machine: `said` and the edits' sizes go to no model later.
    pub here: bool,
    /// Edits that a "yes" to `said` makes.
    pub offer: Vec<Row>,
    /// What to measure once the edits are made (`crate::hears`).
    pub again: Row,
    /// {"name", "file", "bars"}: tracks alone (`crate::solo`).
    pub solos: Vec<Row>,
    /// The person wants to hear them one after another.
    pub in_order: bool,
    /// The tracks that this answer counts: "the third" (`crate::order`).
    pub listed: Vec<String>,
    /// The message as it was typed, where "the third" stands as a name in `message`.
    pub typed: String,
    /// {"from", "to"}: bars that the person asked to hear (`crate::play`).
    pub plays: Row,
    /// What the model looked up in the song.
    pub looked: Vec<String>,
    /// The small edit model's own edits (`zpkt_words::shadow`).
    pub options: String,
    /// Since the message: "answer", "edits", "playing", "whole".
    pub seconds: Row,
    /// The name of what was made, where it isn't one of several versions: those have their own ("called").
    pub called: String,
    /// The versions of this message get names (`crate::called`). It isn't told: who asked knows.
    named: bool,
    /// It made no edit, and gave no answer that settles the message: another model may know better. It isn't told.
    unsure: bool,
    /// What several models say to one message (`pool`). None where the message went to one, as on the command line.
    pub pool: Option<pool::Pool>,
    /// The person doesn't want this answer any more.
    halt: Option<Arc<AtomicBool>>,
    /// What a newer zpkt wrote, too.
    more: Row,
}

fn texts(row: &Row, name: &str) -> Vec<String> {
    row.get(name).and_then(Value::as_array).into_iter().flatten().map(py::text_of).collect()
}

fn bars_in(row: &Row) -> Option<(i64, i64)> {
    row.get("bars").and_then(ears::pair)
}

const FIELDS: [&str; 39] = [
    "called",
    "message",
    "id",
    "edits",
    "lines",
    "changed",
    "short",
    "left_out",
    "doubts",
    "silent",
    "missing",
    "without",
    "said",
    "failed",
    "model",
    "host",
    "asked_before",
    "dollars",
    "bars",
    "before",
    "after",
    "louder",
    "song",
    "song_before",
    "versions",
    "kept",
    "no_sound",
    "here",
    "offer",
    "again",
    "solos",
    "in_order",
    "listed",
    "typed",
    "plays",
    "looked",
    "options",
    "seconds",
    "t",
];

fn held(row: &Row, name: &str) -> Row {
    row.get(name).and_then(Value::as_object).cloned().unwrap_or_default()
}

impl Turn {
    /// One line for a field that is long, or none.
    fn shorten(&mut self, name: &str, line: String, whole: &str) {
        self.short.shift_remove(name);
        if !line.is_empty() && line != whole {
            self.short.insert(name.into(), line.into());
        }
    }

    /// The tracks that its edits change.
    fn edited(&self) -> HashSet<String> {
        self.edits.iter().map(|edit| track_of(edit).to_owned()).collect()
    }

    pub fn ok(&self) -> bool {
        self.failed.is_empty()
    }

    pub fn row(&self) -> Row {
        let bars = self.bars.map_or_else(|| json!([]), |(a, b)| json!([a, b]));
        let row = json!({
            "message": self.message, "id": self.id, "edits": self.edits, "lines": self.lines, "changed": self.changed,
            "short": self.short, "left_out": self.left_out, "doubts": self.doubts, "silent": self.silent,
            "missing": self.missing, "without": self.without, "said": self.said,
            "failed": self.failed, "model": self.model, "host": self.host, "asked_before": self.asked_before,
            "dollars": self.dollars, "bars": bars, "before": self.before, "after": self.after, "louder": self.louder,
            "song": self.song, "song_before": self.song_before, "versions": self.versions, "kept": self.kept,
            "no_sound": self.no_sound, "here": self.here, "offer": self.offer, "again": self.again, "solos": self.solos,
            "in_order": self.in_order, "listed": self.listed, "typed": self.typed, "plays": self.plays,
            "looked": self.looked, "options": self.options, "seconds": self.seconds,
        });
        let Value::Object(mut row) = row else { unreachable!("it was written as one") };
        if !self.called.is_empty() {
            row.insert("called".into(), self.called.clone().into());
        }
        if let Some(pool) = &self.pool {
            row.extend(pool.row());
        }
        row.extend(self.more.clone());
        row
    }

    pub fn of(row: &Row) -> Turn {
        let said = |name: &str| py::said(row, name);
        let known =
            |name: &String| FIELDS.contains(&name.as_str()) || name == "type" || pool::FIELDS.contains(&name.as_str());
        Turn {
            message: said("message"),
            id: id_of(row),
            edits: rows(row, "edits"),
            lines: texts(row, "lines"),
            changed: texts(row, "changed"),
            short: held(row, "short"),
            left_out: rows(row, "left_out"),
            doubts: rows(row, "doubts"),
            silent: said("silent"),
            missing: texts(row, "missing"),
            without: rows(row, "without"),
            said: said("said"),
            failed: said("failed"),
            model: said("model"),
            host: said("host"),
            asked_before: row.get("asked_before").and_then(Value::as_array).cloned().unwrap_or_default(),
            dollars: row.get("dollars").and_then(Value::as_f64).unwrap_or(0.0),
            bars: bars_in(row),
            before: said("before"),
            after: said("after"),
            louder: row.get("louder").and_then(Value::as_f64),
            song: said("song"),
            song_before: said("song_before"),
            versions: rows(row, "versions"),
            kept: said("kept"),
            no_sound: said("no_sound"),
            here: py::yes(row, "here"),
            offer: rows(row, "offer"),
            again: held(row, "again"),
            solos: rows(row, "solos"),
            in_order: py::yes(row, "in_order"),
            listed: texts(row, "listed"),
            typed: said("typed"),
            plays: held(row, "plays"),
            looked: texts(row, "looked"),
            options: said("options"),
            seconds: held(row, "seconds"),
            called: said("called"),
            pool: pool::Pool::of(row),
            halt: None,
            unsure: false,
            named: !said("called").is_empty() || rows(row, "versions").iter().any(|own| py::yes(own, "called")),
            more: row.iter().filter(|(name, _)| !known(name)).map(|(k, v)| (k.clone(), v.clone())).collect(),
        }
    }

    fn took(&mut self, what: &str, began: Instant) {
        self.seconds.insert(what.into(), py::round(began.elapsed().as_secs_f64(), 3).into());
    }

    fn took_first(&mut self, what: &str, began: Instant) {
        if !self.seconds.contains_key(what) {
            self.took(what, began);
        }
    }

    fn take_from(&mut self, version: &Row) {
        (self.edits, self.lines) = (rows(version, "edits"), texts(version, "lines"));
        (self.changed, self.called) = (texts(version, "changed"), py::said(version, "called"));
        (self.after, self.louder) = (py::said(version, "after"), version.get("louder").and_then(Value::as_f64));
        self.doubts = rows(version, "doubts");
    }
}

fn id_of(row: &Row) -> i64 {
    row.get("id").and_then(Value::as_i64).unwrap_or(0)
}

/// Is what this message did in the song now?
fn stands(turn: &Row) -> bool {
    py::yes(turn, "lines") && !OLD.contains(&py::said(turn, "kept").as_str())
}

// ---- what is kept -----------------------------------------------------------------------------------------------------

/// A song's conversation on this machine: `<data_dir>/daw/chat/<name>.jsonl`, a line for each thing that happened.
pub struct Book {
    pub id: String,
    file: PathBuf,
    sounds: PathBuf,
    songs: PathBuf,
    /// The parts that the person named, for a file of this size, a song of so many bars, and messages before this one.
    parts: Mutex<((u64, i64, i64), Row)>,
}

impl Book {
    fn of(project: &Project, home: &Path) -> Result<Book, Wrong> {
        let name = rx!(r"[^\w-]+").sub(project.name(), |_| "-".into());
        let place = Sha256::digest(resolved(&project.dir).to_string_lossy().as_bytes());
        let place: String = place.iter().take(4).map(|byte| format!("{byte:02x}")).collect();
        let id = format!("{}-{place}", py::first(&name, 40));
        let home = home.join("chat");
        files::folder(&home)?;
        let book = Book {
            file: home.join(format!("{id}.jsonl")),
            sounds: home.join(format!("{id}.sounds")),
            songs: home.join(format!("{id}.before")),
            parts: Mutex::default(),
            id,
        };
        std::fs::create_dir_all(&book.sounds)?;
        std::fs::create_dir_all(&book.songs)?;
        Ok(book)
    }

    fn rows(&self) -> Vec<Row> {
        files::rows(&self.file)
    }

    fn add(&self, what: &str, row: Row) -> Result<(), Wrong> {
        let first = [("t".to_owned(), json!(clock::now())), ("type".to_owned(), what.into())];
        Ok(files::add(&self.file, &[first.into_iter().chain(row).collect()])?)
    }

    /// `without`: what the sound goes without (`ears::Gone`).
    fn add_sound(&self, of: &str, file: &str, without: &[Gone]) -> Result<(), Wrong> {
        let without: Vec<Value> = without.iter().map(Gone::row).collect();
        let row =
            [("of".to_owned(), of.into()), ("file".to_owned(), file.into()), ("without".to_owned(), json!(without))];
        self.add("sound", row.into_iter().collect())
    }

    /// The messages, the oldest first.
    fn prompts(&self) -> Vec<String> {
        let rows = self.rows().into_iter();
        rows.filter(|row| row.get("type").is_some_and(|t| t == "prompt")).map(|row| py::said(&row, "text")).collect()
    }

    /// The bars of the song's parts, as the person said them last: "the drop is bars 33 to 64", moved with any `-time`.
    fn parts_named(&self, bars: i64, before: i64) -> Row {
        let size = std::fs::metadata(&self.file).map_or(0, |made| made.len());
        let mut parts = locked(&self.parts);
        if parts.0 != (size, bars, before) {
            let mut moved: Vec<(i64, i64, Vec<zpkt_project::time::Time>)> = self
                .turns()
                .iter()
                .filter(|turn| id_of(turn) < before && stands(turn))
                .filter_map(|turn| {
                    let times = time::times(&texts(turn, "lines"));
                    (!times.is_empty()).then(|| (pool::land_of(turn), id_of(turn), times))
                })
                .collect();
            moved.sort_by_key(|(land, id, _)| (*land, *id));
            let mut out = Row::new();
            for row in self.rows().into_iter().filter(|row| row.get("type").is_some_and(|t| t == "prompt")) {
                let seq = row.get("seq").and_then(Value::as_i64).unwrap_or(0);
                if seq > before {
                    continue;
                }
                let found = words::parts_named(&py::said(&row, "text"), i64::MAX);
                if found.is_empty() {
                    continue;
                }
                let times: Vec<_> = moved
                    .iter()
                    .filter(|(_, id, _)| *id >= seq)
                    .flat_map(|(_, _, times)| times.iter().copied())
                    .collect();
                for (name, value) in found {
                    let Some(span) = ears::pair(&value) else { continue };
                    let at = if times.is_empty() { Some(span) } else { time::now(&times, span) };
                    match at {
                        Some((a, b)) if 1 <= a && a <= b && b <= bars => {
                            out.insert(name, json!([a, b]));
                        }
                        _ => {
                            out.shift_remove(&name);
                        }
                    }
                }
            }
            *parts = ((size, bars, before), out);
        }
        parts.1.clone()
    }

    /// The steps that stand, the oldest first: those that were undone are gone.
    fn turns(&self) -> Vec<Row> {
        let mut out: Vec<Row> = Vec::new();
        for row in self.rows() {
            match row.get("type").and_then(Value::as_str) {
                Some("turn") if row.contains_key("replies") => {
                    // several models answer it, the last one maybe long after a newer message
                    out.retain(|turn| id_of(turn) != id_of(&row));
                    let at = out.iter().position(|turn| id_of(turn) > id_of(&row)).unwrap_or(out.len());
                    out.insert(at, row);
                }
                Some("turn") => {
                    out.retain(|turn| id_of(turn) != id_of(&row)); // once more when one of its versions is kept
                    out.push(row);
                }
                Some("undo") => out.retain(|turn| Some(id_of(turn)) != row.get("of").and_then(Value::as_i64)),
                _ => {}
            }
        }
        out
    }

    fn since_new(&self) -> Vec<Row> {
        let at = |row: &Row| row.get("t").and_then(Value::as_f64).unwrap_or(0.0);
        let news =
            self.rows().iter().filter(|row| row.get("type").is_some_and(|t| t == "new")).map(at).fold(0.0, f64::max);
        self.turns().into_iter().filter(|turn| at(turn) > news).collect()
    }

    /// What was said lately, for the next message to go on from.
    fn conversation(&self) -> Vec<Row> {
        self.conversation_before(i64::MAX)
    }

    /// The same for the message with this number.
    fn conversation_before(&self, id: i64) -> Vec<Row> {
        let (mut now, mut out) = (clock::now(), Vec::new());
        let goes_on = |turn: &Row| !py::yes(turn, "failed") && !py::yes(turn, "plays") && id_of(turn) < id;
        for turn in self.since_new().into_iter().rev().filter(goes_on) {
            let at = turn.get("t").and_then(Value::as_f64).unwrap_or(0.0);
            if now - at > REST_S || out.len() == BEFORE {
                break;
            }
            now = at;
            out.push(turn);
        }
        out.reverse();
        out
    }

    /// The bars that were heard last.
    fn last_bars(&self) -> Option<(i64, i64)> {
        self.turns().iter().rev().find_map(bars_in)
    }

    /// What the last sound that was heard went without.
    fn last_without(&self) -> Vec<Gone> {
        let last = self.turns().into_iter().rfind(|turn| bars_in(turn).is_some());
        last.map(|turn| rows(&turn, "without").iter().map(Gone::of).collect()).unwrap_or_default()
    }

    fn song(&self, id: i64, name: &str) -> PathBuf {
        self.songs.join(if name.is_empty() { format!("{id:06}.json") } else { format!("{id:06}-{name}.json") })
    }

    fn sound(&self, id: i64, name: &str) -> PathBuf {
        self.sounds.join(format!("{id}-{name}.wav"))
    }

    /// The tracks alone that were heard before this message.
    fn forget_solos(&self, before: i64) -> Result<(), Wrong> {
        for file in std::fs::read_dir(&self.sounds)?.flatten().map(|entry| entry.path()) {
            let name = file.file_name().unwrap_or_default().to_string_lossy().into_owned();
            let of = rx!(r"\A(\d+)-solo.*\.wav\z").find(&name).and_then(|m| m.at(1).parse::<i64>().ok());
            if of.is_some_and(|of| of < before) {
                let _ = std::fs::remove_file(file); // it may be gone already
            }
        }
        Ok(())
    }
}

/// What the chat has cost today, all songs together. It stops at `daw_chat_dollars`.
struct Spent {
    file: PathBuf,
}

/// Dollars that are set aside for questions whose cost isn't known yet, of all songs and models: several are asked at once.
static SPENDS: Mutex<f64> = Mutex::new(0.0);
/// A question costs less than this, as good as always.
const ONE: f64 = 0.01;

/// It is given back when the answer is there.
struct Aside(f64);

impl Drop for Aside {
    fn drop(&mut self) {
        *SPENDS.lock().unwrap_or_else(PoisonError::into_inner) -= self.0;
    }
}

impl Spent {
    fn day() -> String {
        py::first(&clock::stamp(), 10).to_owned()
    }

    fn today(&self) -> f64 {
        let held = std::fs::read(&self.file).ok().and_then(|held| serde_json::from_slice::<Value>(&held).ok());
        let held = held.filter(|held| held["day"] == Spent::day());
        held.and_then(|held| held["dollars"].as_f64()).unwrap_or(0.0)
    }

    /// Money for so many questions, if the day's limit has it.
    fn set_aside(&self, questions: usize, limit: f64) -> Result<Aside, Failed> {
        let mut aside = SPENDS.lock().unwrap_or_else(PoisonError::into_inner);
        let today = self.today();
        // the first question of a day may always be asked, however low the limit
        if today >= limit || today + *aside >= limit && *aside > 0.0 {
            let why = format!(
                "it has spent ${today:.2} today, and may spend ${} (daw_chat_dollars in rig.toml)",
                py::g(limit)
            );
            return Err(Failed { ends: true, ..Failed::new(why) });
        }
        let dollars = ONE * questions as f64;
        *aside += dollars;
        Ok(Aside(dollars))
    }

    fn add(&self, dollars: f64) -> Result<(), Wrong> {
        let _one = SPENDS.lock().unwrap_or_else(PoisonError::into_inner);
        let row = json!({"day": Spent::day(), "dollars": py::round(self.today() + dollars, 6)});
        Ok(files::put(&self.file, &py::dumps(&row))?)
    }
}

/// The edits of a project's file.
fn edits_in(data: &[u8]) -> Vec<String> {
    let held: Value = serde_json::from_slice(data).unwrap_or_default();
    list(&held, "edits").iter().filter_map(Value::as_str).map(str::to_owned).collect()
}

/// Are these edits in the song, behind those that it held? Another program may have made some before or after them.
fn among(lines: &[String], held: &[String], now: &[String]) -> bool {
    let new = now.strip_prefix(held).unwrap_or_default();
    !lines.is_empty() && new.windows(lines.len()).any(|some| some == lines)
}

fn mark(data: &[u8]) -> String {
    Sha256::digest(data).iter().take(8).map(|byte| format!("{byte:02x}")).collect()
}

// ---- the conversation -------------------------------------------------------------------------------------------------

type Alone = HashMap<(String, String, Vec<String>), Option<Sound>>;

type Load = Box<dyn Fn() -> Result<Project, Wrong> + Send + Sync>;

/// A conversation about one song.
pub struct Chat {
    rig: Rig,
    load: Load,
    pub(crate) dir: PathBuf,
    pub book: Book,
    spent: Spent,
    program: PathBuf,
    door: Door,
    /// The small model on this machine, for when there is no internet.
    here: Option<Arc<Server>>,
    /// A message at a time.
    one: Mutex<()>,
    /// The render of the song as it is, which begins before anybody waits for it.
    ready: Mutex<Option<JoinHandle<()>>>,
    /// The turn whose edits are made and whose sound is on its way. 0: none.
    at_work: AtomicI64,
    /// What `alone` gave: for a song, a track and edits.
    alone: Mutex<Alone>,
    listens: Mutex<Listens>,
    /// What several models are asked at once (`pool`).
    asks: pool::Asks,
}

/// What the person hears while they write, where that is known. It stays on this machine.
#[derive(Clone, Default)]
struct Listens {
    bars: Option<(i64, i64)>,
    /// The track that is heard alone.
    alone: String,
}

/// Why this move can't be made: the track plays nothing there. Made all the same, it would only clear the bars that it goes to.
fn moves_nothing(song: &Project, edit: &Edit) -> Option<String> {
    let (first, last) = edit.get("bars").and_then(ears::pair).filter(|_| py::said(edit, "do") == "move")?;
    let track = song.track(track_of(edit)).ok()?;
    let (begin, end) = ((first - 1) as f64 * BAR, last as f64 * BAR);
    let at = |clip: &Value, side: &str| clip.get(side).and_then(Value::as_f64).unwrap_or_default();
    let there = |clip: &Value| at(clip, "end") > begin && at(clip, "start") < end;
    let clips = track.get("clips")?.as_array()?;
    (!clips.iter().any(there))
        .then(|| format!("{} has nothing in {} to move", track_of(edit), named(Some((first, last)))))
}

/// Why a message came to nothing.
enum Stop {
    Failed(Failed),
    Wrong(Wrong),
}

impl From<Failed> for Stop {
    fn from(why: Failed) -> Stop {
        Stop::Failed(why)
    }
}

impl<W: Into<Wrong>> From<W> for Stop {
    fn from(why: W) -> Stop {
        Stop::Wrong(why.into())
    }
}

/// An edit that could not be made.
#[derive(Default)]
struct Bad {
    edit: String,
    why: String,
    never: bool,
    /// The model said nothing of it (`undone`).
    silent: bool,
}

impl Bad {
    fn row(&self) -> Row {
        doubt(self.edit.clone(), self.why.clone())
    }
}

fn doubt(edit: String, why: String) -> Row {
    Row::from_iter([("edit".to_owned(), edit.into()), ("why".to_owned(), why.into())])
}

/// What the answers say. `made`: what the model wrote, and the edit that it became.
#[derive(Default)]
struct Read {
    made: Vec<(Edit, Edit)>,
    said: String,
    wrong: Vec<Bad>,
    /// What the song said to questions that the model has to go on with.
    seen: String,
    /// The model's name for it.
    called: String,
    /// What the model leaves to zpkt itself, which only plays (`words::for_zpkt`).
    then: String,
}

/// What a message goes by while it is answered.
struct Asking<'a> {
    project: &'a Project,
    state: &'a Row,
    needs: &'a Needed,
    minds: &'a [&'static Mind],
    began: Instant,
    sees: &'a Sees,
}

/// What an answer goes by: the messages before this one, the state of the song, and who answers.
#[derive(Clone, Debug)]
struct Sees {
    /// Only messages with a lower number are earlier ones.
    before: i64,
    /// The song's file as it was, and its mark. None: the song as it is.
    state: Option<(PathBuf, String)>,
    who: &'static str,
}

impl Default for Sees {
    fn default() -> Sees {
        Sees { before: i64::MAX, state: None, who: "" }
    }
}

/// How a message is taken.
#[derive(Clone, Debug, Default)]
pub struct How {
    /// Versions to choose from. None: three for a vague message, and one for any other, which is made.
    pub versions: Option<usize>,
    /// What the person listens to (`words::listened`).
    pub here: Value,
    /// Each version gets a name.
    pub named: bool,
}

/// The versions of a message with several meanings, the answer that is left, and what is told of the others.
type Meant = (Vec<Row>, Vec<String>, Vec<Row>);

type Minds = Vec<&'static Mind>;

fn locked<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> {
    lock.lock().unwrap_or_else(PoisonError::into_inner)
}

fn is_quick(minds: &[&'static Mind]) -> bool {
    minds[0].name == QUICK.name
}

/// The message in one question.
fn in_one(each: &[Vec<Said>]) -> Vec<Said> {
    let mut one = each[0].clone();
    if let Some((_, now)) = one.last_mut() {
        *now = now.split("\n\nYOUR PART:").next().unwrap_or_default().to_owned();
    }
    one
}

fn ways_of(each: &[Vec<Said>], ways: &[String]) -> Vec<Vec<Said>> {
    let with = |way: &String| {
        let mut one = in_one(each);
        if let Some((_, now)) = one.last_mut() {
            *now += &format!("\n\nYOUR WAY: {way}");
        }
        one
    };
    ways.iter().map(with).collect()
}

/// The same in one question, for a model that is asked once.
fn all_ways(each: &[Vec<Said>], ways: &[String]) -> Vec<Said> {
    let mut one = in_one(each);
    if let Some((_, now)) = one.last_mut() {
        let list: Vec<String> = (1..).zip(ways).map(|(n, way)| format!("{n}. {way}")).collect();
        *now += &format!(
            "\n\nGIVE {} VERSIONS, to choose from. Begin each with its line {{\"do\":\"reading\"}} and its name, and then send its \
             edits. Each counts from the song as it is now, and goes about it in its own way:\n{}",
            ways.len(),
            list.join("\n")
        );
    }
    one
}

/// The message, and who gets it, the first one first.
fn minds_of(message: &str) -> (&str, Minds) {
    let found = rx!(r"(?i)\A\s*careful(?:ly)?\s*[:,]\s*").find(message).map(|found| &message[found.end()..]);
    match found.filter(|rest| !rest.is_empty()) {
        Some(rest) => (rest, vec![&CAREFUL]),
        None => (message, vec![&QUICK, &CAREFUL]),
    }
}

/// An answer without an edit: did the model give up, so that another one may know better? Not when it answers in words, says what
/// this song or zpkt doesn't have, or asks for what the message left out. `open`: an edit of it could not be made, for a reason
/// that isn't the song's. `whole`: none was refused.
fn gave_up(said: &str, open: bool, whole: bool) -> bool {
    open || if said.is_empty() { whole } else { words::unsure(said) }
}

/// How each version that this message gets should go about it. One is none: the message is just done.
fn ways_for(message: &str, state: &Row, needs: &Needed, versions: Option<usize>, named: bool) -> Vec<String> {
    let most = if named { MOST_NAMED } else { MOST };
    let mut ways = needs.ways(message, state);
    if ways.is_empty() && versions.unwrap_or(0) == 0 {
        let asked = checks::options(message, named).min(most);
        ways = (1..=asked).map(|n| words::option(n, asked)).collect();
    }
    let vague = || checks::vague(&checks::song_of(state), message);
    let many = match versions.filter(|n| *n > 0) {
        Some(many) => many,
        None if !ways.is_empty() => ways.len(),
        None if vague() => USUAL,
        None => 1,
    };
    if many < 2 {
        return vec![];
    }
    let ways = if ways.len() >= many { ways } else { words::WAYS.map(str::to_owned).to_vec() };
    ways.into_iter().take(many.min(most)).collect()
}

/// A command that runs in a thread of its own, and what it said so far.
struct Runs {
    says: Receiver<String>,
    heard: Vec<String>,
    end: Option<JoinHandle<i32>>,
    code: Option<i32>,
}

impl Runs {
    /// Waits for a line like that, or for the end.
    fn until(&mut self, like: impl Fn(&str) -> bool) -> Option<String> {
        while let Ok(line) = self.says.recv() {
            self.heard.push(line);
            if let Some(line) = self.heard.last().filter(|line| like(line)) {
                return Some(line.clone());
            }
        }
        self.code = self.end.take().map(|end| end.join().unwrap_or(1)).or(self.code);
        None
    }
}

impl Chat {
    /// `load` reads the project as it is now.
    pub fn new(rig: Rig, load: Load) -> Result<Arc<Chat>, Wrong> {
        let (project, home) = (load()?, rig.home());
        let program = match rig.daw_chat_program.as_str() {
            "" => std::env::current_exe()?,
            other => other.into(),
        };
        let small = rig.daw_chat_offline.clone();
        Ok(Arc::new(Chat {
            book: Book::of(&project, &home)?,
            spent: Spent { file: home.join("chat/spent.json") },
            door: Door::new(rig.daw_chat_key.clone()),
            here: small.map(|small| Arc::new(Server::new(small, rig.edit_model_runner.clone()))),
            dir: project.dir,
            one: Mutex::default(),
            ready: Mutex::default(),
            at_work: AtomicI64::new(0),
            alone: Mutex::default(),
            listens: Mutex::default(),
            asks: pool::Asks::default(),
            program,
            load,
            rig,
        }))
    }

    pub fn on(&self) -> bool {
        self.rig.daw_chat
    }

    pub fn load(&self) -> Result<Project, Wrong> {
        (self.load)()
    }

    /// The turns of this conversation that stand, the oldest first, without the one that is worked on.
    pub fn history(&self) -> Vec<Row> {
        let at_work = self.at_work.load(Ordering::Relaxed);
        self.book.since_new().into_iter().filter(|turn| id_of(turn) != at_work).collect()
    }

    /// The only way out, and only with the switch on.
    fn door(&self) -> Result<&Door, Wrong> {
        if self.on() {
            return Ok(&self.door);
        }
        Err(Wrong::new(
            "zpkt daw chat is off. It sends your words and the song's track list to OpenRouter, and from there to the \
             company that runs the model.\nTo see exactly what: zpkt daw chat SONG --show \"hats down 2 dB\"\n\
             To turn it on: put daw_chat = true in ~/.config/zpkt/rig.toml",
        ))
    }

    /// Runs `zpkt daw ...`, and gives each line that it prints to who listens, as it comes.
    fn run(&self, argv: &[String], hears: &mut dyn FnMut(&str)) -> i32 {
        ran(&self.program, &self.book.id, argv, hears)
    }

    fn runs(&self, argv: Vec<String>) -> Runs {
        let (says, heard) = channel();
        let (program, session) = (self.program.clone(), self.book.id.clone());
        let end = std::thread::spawn(move || {
            ran(&program, &session, &argv, &mut |line| {
                let _ = says.send(line.to_owned()); // nobody may listen any more
            })
        });
        Runs { says: heard, heard: vec![], end: Some(end), code: None }
    }

    /// The song as the model and the checks take it, with the bars of its parts as far as the person told them.
    fn state(&self, project: &Project, sees: &Sees) -> Row {
        let mut state = words::state(project);
        let bars = state.get("bars").and_then(Value::as_i64).unwrap_or(1);
        state.insert("sections".into(), self.book.parts_named(bars, sees.before).into());
        let before = self.before(&state, sees);
        let lately = before.iter().rev().map(|turn| rows(turn, "edits")).find(|edits| !edits.is_empty());
        let lately = once(lately.iter().flatten().map(|edit| track_of(edit).to_owned()));
        let before: Vec<Row> = before.into_iter().filter(stands).collect();
        state.insert("put".into(), beats::put_there(&before, &lately).into());
        let earlier = |turn: &Row| id_of(turn) < sees.before && stands(turn);
        let moved: Vec<Row> = self.book.turns().into_iter().filter(earlier).collect();
        let moved = beats::last_moved(&moved).map(|moved| tracks::with_names_of_now(&[moved], &state));
        state.insert("lately".into(), json!(lately)); // for "those clips" (`crate::beats`)
        state.insert("moved".into(), moved.map_or(Value::Null, |moved| json!(moved[0])));
        state
    }

    /// The conversation so far, with each track by the name that it has now.
    fn before(&self, state: &Row, sees: &Sees) -> Vec<Row> {
        tracks::with_names_of_now(&self.book.conversation_before(sees.before), state)
    }

    /// The rules that the person gave in this conversation, however long ago, and never took back.
    fn rules(&self, message: &str, state: &Row, sees: &Sees) -> Vec<standing::Rule> {
        let goes_on = |turn: &Row| id_of(turn) < sees.before && !py::yes(turn, "failed") && !py::yes(turn, "plays");
        let turns: Vec<Row> = self.book.since_new().into_iter().filter(goes_on).collect();
        standing::after(&tracks::with_names_of_now(&turns, state), message, state)
    }

    /// The kinds of edits beside the plain ones that this message needs, mostly none.
    fn needed(&self, message: &str, state: &Row, sees: &Sees) -> Needed {
        Needed::by(message, state, &self.book.conversation_before(sees.before), &self.rig.daw_chat_tells)
    }

    /// What is asked: the song, and the messages of each question that this message becomes.
    fn question(
        &self,
        message: &str,
        project: &Project,
        state: &Row,
        needs: &Needed,
        sees: &Sees,
    ) -> (String, Vec<Vec<Said>>) {
        let before = self.before(state, sees);
        let (earlier, mut now) = words::question(message, &before, state, &self.rig.daw_chat_tells, sees.who);
        now += &standing::told(&self.rules(message, state, sees), &before);
        let bars = state.get("bars").and_then(Value::as_i64).unwrap_or(1);
        now += &heard::also_asked(message, state, (1, bars));
        now += &needs.forms(message, project, state, &before);
        let parts = words::parts_of(message);
        let asked = match parts.as_slice() {
            [_] => vec![now],
            parts => parts.iter().map(|part| format!("{now}\n\nYOUR PART: {part}")).collect(),
        };
        let with = |now: String| earlier.iter().cloned().chain([("user", now)]).collect();
        (words::told(state), asked.into_iter().map(with).collect())
    }

    /// The bodies of the requests that this message would send. It sends nothing, and works with the switch off.
    pub fn shown(&self, message: &str, versions: Option<usize>, named: bool) -> Result<Vec<Value>, Wrong> {
        let (message, minds) = minds_of(message);
        let project = self.load()?;
        let sees = Sees::default();
        let state = self.state(&project, &sees);
        let needs = self.needed(message, &state, &sees);
        let minds = needs.minds(minds);
        let (song, mut each) = self.question(message, &project, &state, &needs, &sees);
        let ways = ways_for(message, &state, &needs, versions, named);
        if !ways.is_empty() {
            each = ways_of(&each, &ways);
        } else if !is_quick(&minds) {
            each = vec![in_one(&each)];
        }
        let body =
            |turns: &Vec<Said>| openrouter::body_of(minds[0], minds[0].hosts[0], words::rules(named), &song, turns);
        Ok(each.iter().map(body).collect())
    }

    // ---- one message ----------------------------------------------------------------------------------------------------

    /// Asks for the edits, makes them, and has the changed bars rendered. It comes back when the song is whole.
    ///
    /// An edit that is heard where the person listens is played there (`How::here`), so nobody is taken to another place of the song.
    /// That stays on this machine.
    pub fn say(self: &Arc<Chat>, message: &str, tell: Tell, how: &How) -> Result<Turn, Wrong> {
        let (versions, here) = (how.versions, &how.here);
        let began = Instant::now();
        let _one = locked(&self.one);
        let bars = if py::truthy(here) { words::listened(here, last_bar(&self.load()?)) } else { None };
        *locked(&self.listens) = Listens { bars, alone: self.solo_of(here) };
        self.door()?;
        let words = py::spaced(message);
        if words.is_empty() {
            return Err(Wrong::new("say what to change"));
        }
        let (words, minds) = minds_of(&words);
        let turns = self.book.rows();
        let last = turns.iter().filter(|row| row.get("type").is_some_and(|t| t == "turn")).map(id_of).max();
        let mut turn =
            Turn { message: words.to_owned(), id: 1 + last.unwrap_or(0), named: how.named, ..Turn::default() };
        let said = [("text".to_owned(), words.into()), ("seq".to_owned(), turn.id.into())];
        self.book.add("prompt", Row::from_iter(said))?;
        match self.done(&mut turn, minds, tell, versions, began) {
            Ok(()) => {}
            Err(Stop::Failed(why)) => {
                turn.failed = format!("{}. Nothing was changed", why.why);
                turn.asked_before.extend(why.tried);
                turn.dollars += why.dollars;
            }
            Err(Stop::Wrong(why)) => turn.failed = format!("{}. Nothing was changed", why.why),
        }
        let paid = if turn.dollars > 0.0 { self.spent.add(turn.dollars) } else { Ok(()) };
        let told = self.book.add("turn", turn.row());
        self.at_work.store(0, Ordering::Relaxed);
        paid.and(told).map(|()| turn)
    }

    fn done(
        self: &Arc<Chat>,
        turn: &mut Turn,
        minds: Minds,
        tell: Tell,
        versions: Option<usize>,
        began: Instant,
    ) -> Result<(), Stop> {
        let sees = Sees::default();
        let state = self.state(&self.load()?, &sees);
        if let Some(cmd) = crate::ontology::parse_command(&turn.message) {
            turn.said = crate::ontology::run_command(&self.rig, &self.dir, cmd)?;
            turn.took("answer", began);
            return Ok(());
        }
        let aliases = crate::ontology::load_effective(&self.rig, &self.dir);
        let expanded = crate::ontology::expand_aliases(&turn.message, &aliases);
        if expanded != turn.message {
            let prev = std::mem::replace(&mut turn.message, expanded);
            if turn.typed.is_empty() {
                turn.typed = prev;
            }
        }
        self.in_names(turn, &state)?;
        if let Some(what) = heard::wanted(&turn.message, &self.book.conversation()) {
            return Ok(self.who(turn, what, &state, began)?);
        }
        if let Some(place) = play::wanted(&turn.message, &state, &self.hears(turn.id)) {
            return Ok(self.play(turn, place, began)?);
        }
        if versions.is_none() && solo::wanted(&turn.message, &state) {
            return Ok(self.solo(turn, &state, tell, began)?);
        }
        if let Some(got) = time::said(&turn.message, &state) {
            turn.took("answer", began);
            let edits = got.map_err(Wrong::never)?;
            let project = self.load()?;
            let needs = Needed::default();
            let asking = Asking { project: &project, state: &state, needs: &needs, minds: &[], began, sees: &sees };
            let offered = if versions != Some(1) { self.choices(turn, &edits, &asking) } else { vec![] };
            let edits = if offered.is_empty() { edits } else { self.offer(turn, offered, &project, tell, began, 4)? };
            if !edits.is_empty() {
                self.make(turn, &edits, &project, tell, began, None)?;
            }
            return Ok(());
        }
        if versions.is_none()
            && let Some(measured) = self.measured(turn)?
        {
            turn.took("answer", began);
            if !measured.is_empty() {
                turn.doubts = self.against(&turn.message, &measured, &state, &sees);
                self.make(turn, &measured, &self.load()?, tell, began, None)?;
                self.measure_again(turn, tell);
            }
            return Ok(());
        }
        if self.spent.today() >= self.rig.daw_chat_dollars {
            return Err(Failed::new(format!(
                "it has spent ${:.2} today, and may spend ${} (daw_chat_dollars in rig.toml)",
                self.spent.today(),
                py::g(self.rig.daw_chat_dollars)
            ))
            .into());
        }
        {
            let mut ready = locked(&self.ready);
            if ready.is_none() {
                *ready = Some(self.renders_now()); // while the model thinks: mostly it is there
            }
        }
        let project = self.load()?;
        let state = self.state(&project, &sees);
        let needs = self.needed(&turn.message, &state, &sees);
        let minds = needs.minds(minds);
        let ways = ways_for(&turn.message, &state, &needs, versions, turn.named);
        let asking = Asking { project: &project, state: &state, needs: &needs, minds: &minds, began, sees: &sees };
        let (mut offered, mut edits) = (Vec::new(), Vec::new());
        let several = versions != Some(1);
        let answered = if ways.is_empty() {
            self.answer(turn, &asking, several).map(|(made, meanings)| {
                offered = if several && meanings.is_empty() { self.choices(turn, &made, &asking) } else { meanings };
                edits = made;
            })
        } else {
            self.ways(turn, &asking, &ways).map(|some| offered = some)
        };
        match answered {
            Err(Stop::Failed(why)) if self.here.is_some() && why.offline && is_quick(&minds) => {
                turn.asked_before.extend(why.tried);
                turn.dollars += why.dollars;
                edits = self.offline(turn, &asking, tell)?;
            }
            other => other?,
        }
        if !offered.is_empty() {
            let most = if needs.ways(&turn.message, &state).is_empty() { 4 } else { ROUND };
            edits = self.offer(turn, offered, &project, tell, began, most)?;
        }
        if !edits.is_empty() {
            self.make(turn, &edits, &project, tell, began, None)?;
        }
        Ok(())
    }

    /// What the person hears while they write message `id`, and the bars that the message before it asked for.
    fn hears(&self, id: i64) -> play::Now {
        let turns = self.book.turns();
        let last = turns.iter().rev().find(|row| id_of(row) < id && !py::yes(row, "taken_back"));
        let asked = last.and_then(|row| {
            let plays = row.get("plays")?;
            Some((plays.get("from")?.as_i64()?, plays.get("to").and_then(Value::as_i64)))
        });
        play::Now { bars: locked(&self.listens).bars, asked }
    }

    /// Bars of the song as it is. A page plays them itself, and `before` has them for who can't.
    fn play(self: &Arc<Chat>, turn: &mut Turn, place: (i64, Option<i64>), began: Instant) -> Result<(), Wrong> {
        let project = self.load()?;
        let ((first, last), end) = (place, last_bar(&project));
        if first < 1 || first > end || last.is_some_and(|last| last < first) {
            turn.failed = format!("The song has bars 1 to {end}, so I can't play that.");
            return Ok(());
        }
        let far = last;
        let last = last.map(|last| last.min(end).min(first - 1 + play::MOST));
        let bars = (first, last.unwrap_or(end.min(first - 1 + play::LONG)));
        turn.bars = Some(bars);
        turn.song_before = self.now_with_ready();
        let now = cut(&turn.song_before, (first - 1) as f64 * BAR, Some(bars.1 as f64 * BAR), project.tempo());
        let Some(now) = now else {
            turn.failed = "The song can't be rendered now, so there is nothing to play.".into();
            return Ok(());
        };
        turn.plays = Row::from_iter([("from".to_owned(), first.into()), ("to".to_owned(), json!(last))]);
        turn.said = match last {
            Some(_) => format!("{}, round and round.", py::capitalized(&named(turn.bars))),
            None => format!("From bar {first}."),
        };
        if far.is_some_and(|far| far > end) && last == Some(end) {
            turn.said.push_str(&format!(" The song ends at bar {end}."));
        } else if far.is_some_and(|far| Some(far) != last) {
            turn.said.push_str(&format!(" {} bars go round at most.", play::MOST));
        }
        turn.before = self.write(turn.id, "before", now)?;
        turn.took("playing", began);
        Ok(())
    }

    /// A sound of an answer. Its file.
    fn write(&self, id: i64, name: &str, sound: Sound) -> Result<String, Wrong> {
        let file = self.book.sound(id, name);
        sound.write(&file)?;
        Ok(file.to_string_lossy().into_owned())
    }

    /// The bars that a message is about when nothing is edited: its own, those that are heard, or the last ones.
    fn place(&self, message: &str, song: &Row) -> (i64, i64) {
        let own = solo::bars_of(message, song, words::MOST_LISTENED).or(locked(&self.listens).bars);
        own.or_else(|| self.book.last_bars()).unwrap_or_else(|| {
            let first = words::busiest(song).max(1);
            (first, song.get("bars").and_then(Value::as_i64).unwrap_or(1).min(first + 3))
        })
    }

    /// The track whose key plays on the page, "" when none does.
    fn solo_of(&self, here: &Value) -> String {
        let Some(key) = here.get("key").map(py::text_of) else { return String::new() };
        let Some(n) = rx!(r"\Asolo(\d+)\z").find(&key).and_then(|key| py::digits(key.at(1)).parse::<usize>().ok())
        else {
            return String::new();
        };
        let turn = self.book.turns().into_iter().find(|turn| turn.get("id") == here.get("id"));
        let solos = turn.map(|turn| rows(&turn, "solos")).unwrap_or_default();
        n.checked_sub(1).and_then(|n| solos.get(n)).map(|one| py::said(one, "name")).unwrap_or_default()
    }

    /// The message gets names where it counts in a list, such as "the third" (`crate::order`).
    fn in_names(&self, turn: &mut Turn, song: &Row) -> Result<(), Wrong> {
        let names: Vec<String> = words::tracks(song).iter().map(|t| text(t, "name").to_owned()).collect();
        let listed = order::given(&self.book.conversation(), &names);
        let alone = locked(&self.listens).alone.clone();
        let words = order::in_names(&tracks::now_called(&turn.message, song), &listed, &alone, &names)?;
        if words != turn.message {
            let prev = std::mem::replace(&mut turn.message, words);
            if turn.typed.is_empty() {
                turn.typed = prev;
            }
        }
        Ok(())
    }

    /// Which tracks are heard, or are not, without a model.
    fn who(&self, turn: &mut Turn, what: heard::Asks, song: &Row, began: Instant) -> Result<(), Wrong> {
        let somewhere = || locked(&self.listens).bars.is_some() || !self.book.turns().is_empty();
        let whole = rx!(r"(?i)\bsong\b").has(&turn.message)
            || !somewhere()
            || (what == heard::Asks::Muted && !heard::is_here(&turn.message)); // "list muted tracks"
        let all = (1, song.get("bars").and_then(Value::as_i64).unwrap_or(1));
        let bars = if whole && !words::span().has(&turn.message) { all } else { self.place(&turn.message, song) };
        let shut = if what == heard::Asks::Heard && bars != all { self.shut(song, bars)? } else { vec![] };
        turn.here = true;
        (turn.listed, turn.said) = heard::answer(what, song, bars, &shut);
        turn.took("answer", began);
        Ok(())
    }

    /// The tracks with a gate that lets nothing through in these bars. Only the sound tells that, so these are rendered alone.
    fn shut(&self, song: &Row, bars: (i64, i64)) -> Result<Vec<String>, Wrong> {
        let (project, heard) = (self.load()?, ears::at(song, bars.0, bars.1));
        let gate = rx!(r"(?i)\bgate\b|\bexpander\b"); // a device that may let nothing through
        let gated = |d: &Value| {
            d.get("on").is_none_or(py::truthy) && gate.has(&format!("{} {}", text(d, "tag"), text(d, "name")))
        };
        let fits =
            |t: &&Value| heard.iter().any(|name| name == text(t, "name")) && list(t, "devices").iter().any(gated);
        let names: Vec<String> = project.tracks().iter().filter(fits).map(|t| text(t, "name").to_owned()).collect();
        if names.is_empty() {
            return Ok(vec![]);
        }
        let (_, sounds) = self.each_alone(&names, bars, &project, &[], &mut |_| ())?;
        Ok(sounds.into_iter().filter(|(_, sound)| sound.peak() < FAINT).map(|(name, _)| name).collect())
    }

    /// The code of the render, and the sound of each of these tracks alone in these bars, where there is one.
    fn each_alone(
        &self,
        names: &[String],
        bars: (i64, i64),
        project: &Project,
        muted: &[String],
        hears: &mut dyn FnMut(&str),
    ) -> Result<(i32, Vec<(String, Sound)>), Wrong> {
        let folder = std::env::temp_dir().join(format!("zpkt-solo-{}-{}", std::process::id(), clock::now()));
        files::folder(&folder)?;
        let (begin, end, _) = span(bars, project, 4, true);
        let mut argv: Vec<String> = ["render", &self.dir.to_string_lossy(), "--rest"].map(str::to_owned).into();
        argv.extend(names.iter().map(|name| format!("--track={name}")));
        argv.extend(["--start".into(), py::g(begin), "--end".into(), py::g(end), "--into".into()]);
        argv.push(folder.to_string_lossy().into_owned());
        // the song stays muted: only this render has them on
        let on: Vec<String> = muted.iter().map(|name| format!("{name}.on=true")).collect();
        argv.extend((!on.is_empty()).then(|| format!("--variant={}", on.join("; "))));
        let mut found = HashMap::<&String, String>::new();
        let code = self.run(&argv, &mut |line| {
            hears(line);
            let own = |name: &String| {
                ["", " ["].iter().any(|more| {
                    line.starts_with(&if more.is_empty() { format!("{name}: ") } else { format!("{name}{more}") })
                })
            };
            let its = names.iter().filter(|name| own(name));
            if let Some((name, file)) = its.max_by_key(|name| name.chars().count()).zip(solo::file_line().find(line)) {
                found.insert(name, file.name("file").unwrap_or_default().to_owned());
            }
        });
        let sound = |name: &String| cut(found.get(name).map_or("", String::as_str), 0.0, None, project.tempo());
        let sounds = names.iter().filter_map(|name| Some((name.clone(), sound(name)?))).collect();
        let _ = std::fs::remove_dir_all(&folder); // a file more in a folder that is emptied anyway
        Ok((code, sounds))
    }

    /// Tracks alone, each for itself, in the bars that the person hears. The song stays as it is.
    fn solo(self: &Arc<Chat>, turn: &mut Turn, song: &Row, tell: Tell, began: Instant) -> Result<(), Wrong> {
        let (project, before) = (self.load()?, self.book.conversation());
        let edits = before.last().map(|row| rows(row, "edits")).unwrap_or_default();
        let mut meant = once(edits.iter().map(|edit| track_of(edit).to_owned()));
        if meant.is_empty() {
            let names: Vec<String> = words::tracks(song).iter().map(|t| text(t, "name").to_owned()).collect();
            meant = order::given(&before, &names);
        }
        let here = self.place(&turn.message, song);
        let (song, muted) = solo::with_muted(&turn.message, song, &meant);
        let (each, said) = solo::tracks_of(&turn.message, &song, here, &meant);
        turn.said = said;
        if !muted.is_empty() {
            let are = if muted.len() == 1 {
                "is muted in the song, and stays so"
            } else {
                "are muted in the song, and stay so"
            };
            turn.said = format!("{} {} {are}.", turn.said, ears::listed(&muted)).trim().to_owned();
        }
        let Some((_, first)) = each.first() else {
            if turn.said.is_empty() {
                turn.said = format!("Nothing plays in {}.", named(Some(here)));
            }
            return Ok(());
        };
        let here = if each.iter().any(|(_, place)| *place == here) { here } else { *first };
        let (begin, end, _) = span(here, &project, 4, true);
        turn.song_before = self.now_with_ready();
        let mut places: Vec<(i64, i64)> = Vec::new();
        for (_, place) in &each {
            if !places.contains(place) {
                places.push(*place);
            }
        }
        let (mut heard, mut without, mut failed) = (HashMap::<String, Sound>::new(), Vec::new(), false);
        for place in places {
            let names: Vec<String> =
                each.iter().filter(|(_, own)| *own == place).map(|(name, _)| name.clone()).collect();
            let (code, some) =
                self.each_alone(&names, place, &project, &muted, &mut |line| without.extend(ears::gone(line)))?;
            heard.extend(some);
            failed = failed || code != 0;
        }
        let tempo = project.tempo();
        let mut sounds: Vec<(&String, (i64, i64), Sound)> =
            each.iter().filter_map(|(name, place)| Some((name, *place, heard.remove(name)?))).collect();
        sounds.retain(|(_, _, sound)| sound.peak() >= FAINT);
        self.goes_without(turn, &without, &each.iter().map(|(name, _)| name.clone()).collect());
        if failed || sounds.is_empty() {
            let why = if failed { "These tracks can" } else { "Nothing of it sounds, so it can" };
            turn.said = format!("{} {why}'t be heard alone.", turn.said).trim().to_owned();
            return Ok(());
        }
        turn.bars = Some(bars_between(begin, end));
        self.book.forget_solos(turn.id - 1)?; // they are many, and quickly made again
        let loudest = sounds.iter().map(|(_, _, sound)| sound.peak()).fold(1.0, f32::max);
        turn.listed = sounds.iter().map(|(name, ..)| (*name).clone()).collect();
        let one_place = each.iter().all(|(_, place)| *place == each[0].1);
        for (n, (name, place, sound)) in (1..).zip(sounds) {
            let file = self.write(turn.id, &format!("solo{n}"), sound.quieter(loudest))?;
            let row = json!({"name": name, "file": file, "bars": [place.0, place.1]});
            turn.solos.extend(row.as_object().cloned());
        }
        turn.in_order = turn.listed.len() > 1 && solo::in_order(&turn.message);
        if turn.in_order {
            turn.said = format!("{}. {}", order::numbered(&turn.listed), turn.said).trim().to_owned();
        }
        if let Some(now) = cut(&turn.song_before, begin, Some(end), tempo) {
            turn.before = self.write(turn.id, "before", now)?;
        }
        let many = match &turn.listed[..] {
            [one] => format!("{one} alone"),
            all => format!("{} tracks, each alone", all.len()),
        };
        let place = if one_place { format!(", in {}", named(turn.bars)) } else { String::new() };
        turn.changed = vec![format!("{many}{place}. The song stays as it is")];
        turn.took("playing", began);
        turn.took("whole", began);
        tell("whole", turn);
        Ok(())
    }

    /// The edits of a message that only the sound can answer, mostly none, with the answer in `turn`. None: it is a message for
    /// the model.
    fn measured(&self, turn: &mut Turn) -> Result<Option<Vec<Edit>>, Wrong> {
        let last = self.book.conversation().pop().unwrap_or_default();
        if py::yes(&last, "offer") && hears::yes(&turn.message) {
            (turn.here, turn.again) = (true, held(&last, "again"));
            return Ok(Some(rows(&last, "offer")));
        }
        let mut said = self.book.prompts();
        said.pop(); // this one
        let said = hears::said_before(&said);
        let Some(got) =
            hears::ask(&|argv, hears| self.run(argv, hears), &self.dir, &turn.message, &said, py::yes(&last, "here"))
        else {
            return Ok(None);
        };
        (turn.here, turn.said) = (true, py::said(&got, "text"));
        if py::yes(&got, "failed") {
            return Err(Wrong::new(format!("This could not be measured: {}", py::said(&got, "failed"))));
        }
        (turn.offer, turn.again) = (rows(&got, "offer"), held(&got, "again"));
        Ok(Some(rows(&got, "edits")))
    }

    /// What came out of an edit whose size was measured.
    fn measure_again(&self, turn: &mut Turn, tell: Tell) {
        if turn.edits.is_empty() || turn.again.is_empty() {
            return;
        }
        let now = hears::again(&|argv, hears| self.run(argv, hears), &self.dir, &turn.again);
        if !now.is_empty() {
            turn.said = format!("{} {now}", turn.said).trim().to_owned();
            tell("measured", turn);
        }
    }

    /// The edits that can be made, all of them, and in `turn` why the others can't. Or, when it is `several` and the message has
    /// more than one meaning, no edits and a version for each.
    fn answer(
        self: &Arc<Chat>,
        turn: &mut Turn,
        asking: &Asking,
        several: bool,
    ) -> Result<(Vec<Edit>, Vec<Row>), Stop> {
        let Asking { project, state, needs, minds, began, sees } = *asking;
        let (song, mut each) = self.question(&turn.message, project, state, needs, sees);
        if !is_quick(minds) {
            each = vec![in_one(&each)];
        }
        let mut texts = self.ask(turn, minds, &song, &each)?;
        turn.took("answer", began);
        let mut read = self.read(&texts, project, needs, vec![], sees);
        let mut asked = in_one(&each);
        for round in 1..=MOST_LOOKS {
            if read.seen.is_empty() {
                break;
            }
            // the model asked something of the song, and gets the answer to go on with
            let last = if round == MOST_LOOKS { " Look up nothing more." } else { "" };
            asked.push(("assistant", py::first(&texts.join("\n"), 8000).to_owned()));
            asked.push(("user", format!("THE SONG SAYS:\n{}\nNow answer the message.{last}", read.seen)));
            let head = rx!(r"\A(?:track|sounds|find|knobs|notes|measure|history)\b.*:\z");
            let heads =
                read.seen.lines().filter(|line| head.has(line)).map(|line| line.trim_end_matches(':').to_owned());
            turn.looked.extend(heads);
            texts = self.ask(turn, minds, &song, std::slice::from_ref(&asked))?;
            read = self.read(&texts, project, needs, vec![], sees);
        }
        let own = words::readings(&texts);
        texts.clone_from(&own[0].1);
        let (meant, mut far) = (needs.readings(&turn.message, own, project, state), Vec::new());
        if texts != meant[0].1 {
            texts.clone_from(&meant[0].1); // a kind has put the answer right
            read = self.read(&texts, project, needs, vec![], sees);
        }
        let one = checks::of_all(&turn.message) || !checks::kinds_muted(&turn.message, state).is_empty();
        if several && meant.len() > 1 && !one {
            let (offered, best, away) = self.meanings(turn, &meant, asking)?;
            if !offered.is_empty() {
                return Ok((vec![], offered));
            }
            far = away;
            if best != texts {
                texts = best;
                read = self.read(&texts, project, needs, vec![], sees);
            }
        }
        if !read.made.is_empty() && read.said.is_empty() && read.wrong.is_empty() {
            // half a message, dropped in silence. Unless there is a reason, which the person gets
            let edits: Vec<Edit> = read.made.iter().map(|(_, edit)| edit.clone()).collect();
            if left_out(&turn.message, &edits, "", &[], state).iter().all(|row| row["why"] == UNDONE) {
                read.wrong = undone(&turn.message, &edits, state);
            }
        }
        if read.wrong.iter().any(|bad| !bad.never) && is_quick(minds) {
            self.again(turn, &mut read, &texts, asking, &song, asked)?; // the stronger one puts it right, once
        }
        read.wrong.retain(|bad| !bad.silent); // `left_out` looks once more, at all that is made
        let mut made = as_said(&turn.message, std::mem::take(&mut read.made), project, state);
        let lately = self::texts(state, "lately");
        let lately: Vec<&str> = lately.iter().map(String::as_str).collect();
        made.retain(|(_, edit)| !checks::is_no_other(&turn.message, edit, &lately));
        let edits = |made: &[(Edit, Edit)]| made.iter().map(|(_, edit)| edit.clone()).collect::<Vec<_>>();
        let on = checks::all_on(&turn.message, project, &edits(&made));
        for (does, more) in [("unmute", on), ("mute", vec![])] {
            // the mutes that are missing are known once the others are there
            let more = if does == "mute" { all_off(&turn.message, project, state, &edits(&made)) } else { more };
            if !more.is_empty() {
                let raw = Edit::from_iter([("do".to_owned(), does.into()), ("tracks".to_owned(), "all".into())]);
                made.extend(more.into_iter().map(|edit| (raw.clone(), edit)));
                read.said.clear();
            }
        }
        let (made, alone) = left_alone(turn, made, project, state);
        let edits: Vec<Edit> = made.iter().map(|(_, edit)| edit.clone()).collect();
        turn.said = read.said.clone();
        turn.called.clone_from(&read.called); // `make` keeps it where something is made
        turn.doubts = self.doubts((&turn.message, false), &made, project, state, sees);
        far.extend(left_out(&turn.message, &edits, &turn.said, &read.wrong, state));
        turn.left_out = far;
        if !needs.shut.is_empty() {
            turn.said = format!("{} {}", turn.said, needs.notice()).trim().to_owned();
        }
        if !read.then.is_empty() {
            turn.more.entry("then").or_insert_with(|| read.then.clone().into());
            turn.left_out.retain(|_| !edits.is_empty());
        }
        let open = read.wrong.iter().any(|bad| !bad.never);
        turn.unsure = read.then.is_empty()
            && edits.is_empty()
            && alone.is_empty()
            && gave_up(&read.said, open, read.wrong.is_empty());
        if !(edits.is_empty() && read.said.is_empty() && !read.wrong.is_empty()) && !alone.is_empty() {
            turn.said = format!("{} {alone}", turn.said).trim().to_owned();
        } else if edits.is_empty() && !read.said.is_empty() {
            turn.said = heard::put_right(&turn.said, state);
        } else if edits.is_empty() {
            let whys: Vec<&str> = read.wrong.iter().map(|bad| bad.why.as_str()).collect();
            let why = match whys.as_slice() {
                [] => "the model gave no edit and no answer. Say it in other words".to_owned(),
                whys => whys.join("; "),
            };
            turn.failed = format!("Nothing was changed: {why}");
        }
        Ok((edits, vec![]))
    }

    /// A version for each meaning of a message, named by what it does. Two that make the same are one, and one that nobody would
    /// hear is none. Fewer than two are no choice: then it is none, the answer that is left, and what is told of the others.
    fn meanings(self: &Arc<Chat>, turn: &mut Turn, meant: &[Meaning], asking: &Asking) -> Result<Meant, Wrong> {
        let Asking { project, state, needs, sees, .. } = *asking;
        let listens = locked(&self.listens).bars;
        let mut known = vec![project.clone()];
        let (mut out, mut songs, mut said) = (Vec::<Row>::new(), vec![state.clone()], Vec::new());
        let mut best = &meant[0].1;
        for (says, texts) in meant {
            let read = self.read(texts, project, needs, vec![], sees);
            let made = as_said(&turn.message, read.made, project, state);
            let edits = that_change(made.iter().map(|(_, edit)| edit));
            let after = tried(project, &edits)?.0;
            if !read.wrong.is_empty() || edits.is_empty() || known.iter().any(|own| time::same_song(own, &after)) {
                continue;
            }
            let its = words::state(&after);
            let edited: HashSet<&str> = edits.iter().map(track_of).collect();
            if ears::unheard(&edits, state, &its).len() == edited.len() {
                continue;
            }
            known.push(after);
            if out.is_empty() {
                best = texts;
            }
            let doubts = self.doubts((&turn.message, true), &made, project, state, sees);
            let mut row = version(out.len(), &edits, asking, &doubts)?;
            if turn.named {
                called::give(&mut row, &read.called, &out);
            }
            let says = if says.is_empty() { self::texts(&row, "changed").join("; ") } else { says.clone() };
            row.insert("says".into(), says.into());
            out.push(row);
            songs.push(its);
            said.push(read.said);
        }
        let (all, mut far, mut bars) = (songs.iter().collect::<Vec<_>>(), Vec::new(), None);
        while out.len() > 1 {
            let each: Vec<Vec<Edit>> = out.iter().map(|row| rows(row, "edits")).collect();
            bars = words::for_all(&each, &all, listens);
            if bars.is_some() {
                break;
            }
            if let Some(row) = out.pop() {
                // it is never heard near the better guesses
                let place = words::place_of(&rows(&row, "edits"), &songs[out.len() + 1], None);
                let why = format!("this is heard in {}, far from the first meaning", named(Some(place)));
                far.push(doubt(py::said(&row, "says"), why));
            }
        }
        let best = best.clone();
        let Some(bars) = bars.filter(|_| out.len() > 1) else { return Ok((vec![], best, far)) };
        let mut words = once(said.into_iter().filter(|said| !said.is_empty()));
        if Some(bars) != listens {
            turn.bars = Some(bars);
            if listens.is_some() {
                words.push(format!("This plays {}, where you hear the difference between them.", named(turn.bars)));
            }
        }
        let every: Vec<Edit> = out.iter().flat_map(|row| rows(row, "edits")).collect();
        far.extend(left_out(&turn.message, &every, &words.join(" "), &[], state));
        turn.left_out.clone_from(&far);
        words.extend((!needs.shut.is_empty()).then(|| needs.notice()));
        turn.said = words.join(" ");
        Ok((out, best, far))
    }

    fn again(
        self: &Arc<Chat>,
        turn: &mut Turn,
        read: &mut Read,
        texts: &[String],
        asking: &Asking,
        song: &str,
        mut asked: Vec<Said>,
    ) -> Result<(), Stop> {
        let its_own = texts.join("\n");
        let its_own = if its_own.is_empty() { "(no words)" } else { py::first(&its_own, 8000) };
        let open = read.wrong.iter().filter(|bad| !bad.never).map(|bad| format!("{}: {}", bad.edit, bad.why));
        let open = open.collect::<Vec<_>>().join("\n");
        asked.push(("assistant", its_own.to_owned()));
        asked.push((
            "user",
            format!("These edits could not be made:\n{open}\nThe others are made. Send only what is still missing."),
        ));
        let more = match self.ask(turn, &[&CAREFUL], song, &[asked]) {
            Ok(more) => more,
            Err(Stop::Failed(_)) => return Ok(()),
            Err(why) => return Err(why),
        };
        let edits: Vec<Edit> = read.made.iter().map(|(_, edit)| edit.clone()).collect();
        let (now, ahead) = tried(asking.project, &edits)?;
        let mut new = self.read(&more, &now, asking.needs, ahead, asking.sees);
        if read.wrong[0].silent {
            new.made.retain(|(_, edit)| !edits.iter().any(|made| same(edit, made))); // it may send those again
        }
        if !new.said.is_empty() {
            read.said = new.said;
        }
        let (never, open): (Vec<Bad>, Vec<Bad>) =
            std::mem::take(&mut read.wrong).into_iter().partition(|bad| bad.never);
        let still = if !new.wrong.is_empty() || !new.made.is_empty() { new.wrong } else { open };
        read.wrong = never.into_iter().chain(still).collect();
        read.made.extend(new.made);
        read.then = if new.then.is_empty() { std::mem::take(&mut read.then) } else { new.then };
        Ok(())
    }

    /// The edits of the small model on this machine, for a simple message.
    fn offline(&self, turn: &mut Turn, asking: &Asking, tell: Tell) -> Result<Vec<Edit>, Wrong> {
        let Some(here) = &self.here else { return Ok(vec![]) };
        let (song, needs) = (checks::song_of(asking.state), asking.needs);
        if !needs.told.is_empty() || !needs.shut.is_empty() {
            return Err(Wrong::new("No internet, and the small model on this Mac can't do this"));
        }
        let why = offline::why_not(&song, &turn.message);
        if !why.is_empty() {
            return Err(Wrong::new(format!(
                "No internet, and {why}. The small model on this Mac takes only messages that name each track and its amount"
            )));
        }
        if !here.open() {
            tell("starting", turn);
        }
        let no = |why: Wrong| Wrong::new(format!("No internet, and {}", why.why));
        let (edits, left) = offline::edits(asking.project, &song, &turn.message, here).map_err(no)?;
        let edits: Vec<Edit> = edits.iter().map(|edit| words::whole(edit, asking.project)).collect();
        if let Some(says) = standing::first_broken(&self.rules(&turn.message, asking.state, asking.sees), &edits) {
            return Err(no(Wrong::new(format!("you said \"{says}\""))));
        }
        tried(asking.project, &edits).map_err(no)?;
        turn.model = here.model.file_stem().unwrap_or_default().to_string_lossy().into_owned();
        turn.host = "this Mac".into();
        turn.said = "No internet, so the small model on this Mac did this.".into();
        turn.left_out = left.into_iter().map(|part| doubt(part, "the small model left this open".into())).collect();
        turn.took("answer", asking.began);
        Ok(edits)
    }

    /// An answer to each question. When one has none, all are thrown away: the message is one step.
    fn ask(
        &self,
        turn: &mut Turn,
        minds: &[&'static Mind],
        song: &str,
        each: &[Vec<Said>],
    ) -> Result<Vec<String>, Stop> {
        let (mut texts, mut failed) = (Vec::new(), Vec::new());
        let never = AtomicBool::new(false);
        let halt = turn.halt.as_deref().unwrap_or(&never);
        let rules = words::rules(turn.named);
        let answers = if minds[0].name == claude::CLAUDE.name {
            each.iter().map(|turns| claude::ask(&self.rig.daw_chat_claude, rules, song, turns, halt)).collect()
        } else if minds[0].name == claude::SMART_SLOW.name {
            let model = if self.rig.daw_chat_smart.is_empty() { "opus" } else { &self.rig.daw_chat_smart };
            each.iter()
                .map(|turns| claude::ask_with_effort(model, "high", claude::SMART_MOST, rules, song, turns, halt))
                .collect()
        } else {
            let _aside = self.spent.set_aside(each.len(), self.rig.daw_chat_dollars)?;
            self.door()?.ask_all(minds, rules, song, each)
        };
        if halt.load(Ordering::Relaxed) {
            let dollars =
                answers.iter().map(|got| got.as_ref().map_or_else(|why| why.dollars, |got| got.dollars)).sum();
            return Err(Failed::cost(crate::STOPPED, dollars).into());
        }
        for got in answers {
            let got = match got {
                Ok(got) => got,
                Err(why) => {
                    turn.dollars += why.dollars;
                    failed.push(why);
                    continue;
                }
            };
            turn.dollars += got.dollars;
            turn.asked_before.extend(got.tried);
            if !turn.model.contains(got.mind) {
                let more = if turn.model.is_empty() { "" } else { ", " };
                turn.model += &format!("{more}{}", got.mind);
                let more = if turn.host.is_empty() { "" } else { ", " };
                turn.host += &format!("{more}{}", got.host);
            }
            texts.push(got.text);
        }
        if !failed.is_empty() {
            let worst = failed.iter().position(|why| why.offline).unwrap_or(0);
            let mut worst = failed.swap_remove(worst);
            worst.dollars = 0.0; // its cost is counted above
            return Err(worst.into());
        }
        if let Some(here) = self.here.clone().filter(|here| here.open()) {
            std::thread::spawn(move || here.close()); // the internet is back
        }
        Ok(texts)
    }

    /// The edits that break a rule of before. They are made all the same, since the person sees it here and may take them back.
    fn against(&self, message: &str, edits: &[Edit], state: &Row, sees: &Sees) -> Vec<Row> {
        let rules = self.rules(message, state, sees);
        let breaks = |edit| Some(doubt(in_plain(edit), format!("you said \"{}\"", standing::broken(&rules, edit)?)));
        edits.iter().filter_map(breaks).collect()
    }

    /// `asked`: the message, and whether the edits are one of several versions.
    fn doubts(
        &self,
        asked: (&str, bool),
        made: &[(Edit, Edit)],
        project: &Project,
        state: &Row,
        sees: &Sees,
    ) -> Vec<Row> {
        let (message, one_of) = asked;
        let into: HashMap<String, String> =
            words::tracks(state).iter().map(|t| (text(t, "name").to_owned(), text(t, "into").to_owned())).collect();
        // a new track has a name of its own
        let known: Vec<usize> = (0..made.len()).filter(|n| into.contains_key(track_of(&made[*n].1))).collect();
        let plain = |(raw, edit): &(Edit, Edit)| {
            (raw.clone(), kinds::of(edit).map_or_else(|| edit.clone(), |kind| kind.checked(raw, edit)))
        };
        let some: Vec<(Edit, Edit)> = known.iter().map(|n| plain(&made[*n])).collect();
        let mut song = checks::song_of(state);
        let edits: Vec<Edit> = made.iter().map(|(_, edit)| edit.clone()).collect();
        if let Ok((after, _)) = tried(project, &edits) {
            song.bars = words::state(&after)["bars"].as_i64().unwrap_or(song.bars); // it may be longer
        }
        let found = checks::doubts(&song, message, &some, &self.book.conversation_before(sees.before), &into, one_of);
        let mut found: Vec<(usize, String)> = found.into_iter().map(|(n, why)| (known[n], why)).collect();
        for (n, (raw, edit)) in made.iter().enumerate() {
            let own = |(at, _): &(usize, String)| track_of(&made[*at].1) == track_of(edit);
            if let Some(kind) = kinds::of(edit).filter(|_| !found.iter().any(own)) {
                let why = kind.doubt(message, raw, edit, project);
                found.extend((!why.is_empty()).then_some((n, why)));
            }
        }
        let mut out = self.against(message, &edits, state, sees);
        out.splice(0..0, found.into_iter().map(|(n, why)| doubt(in_plain(&made[n].1), why)));
        out
    }

    /// The answers as edits that can be made one after the other, their other words, and what can't be made. Each edit has what
    /// the model wrote before it: a rule is one, and becomes an edit for each track. Of an answer with several meanings it is the
    /// first one.
    ///
    /// `lines`: those of edits that `project` has already, and the song doesn't.
    fn read(
        self: &Arc<Chat>,
        texts: &[String],
        project: &Project,
        needs: &Needed,
        mut lines: Vec<String>,
        sees: &Sees,
    ) -> Read {
        let (mut out, mut said, mut seen) = (Read::default(), Vec::new(), Vec::new());
        let (mut song, mut now) = (self.state(project, sees), project.clone());
        let first = &words::readings(texts)[0].1;
        out.called = words::name_in(first);
        for text in first {
            let (found, own, broken) = words::read(text);
            said.extend(Some(own).filter(|own| !own.is_empty()));
            let unread = |edit| Bad { edit, why: "this could not be read".into(), ..Bad::default() };
            out.wrong.extend(broken.into_iter().map(unread));
            for raw in found.into_iter().filter(|raw| !words::is_name(raw)) {
                if let Some(say) = words::for_zpkt(&raw) {
                    // Only what zpkt surely takes as listening. Else it would come back to a model, or change the song
                    if play::wanted(&say, &song, &play::Now::default()).is_some() || solo::wanted(&say, &song) {
                        out.then = say;
                    } else {
                        out.wrong.push(Bad { edit: say, why: "zpkt can't play that".into(), ..Bad::default() });
                    }
                    continue;
                }
                let kind = needs.takes(&raw);
                let looks = |kind: &&dyn Kind| raw["do"].as_str().is_some_and(|does| kind.looks().contains(&does));
                let some = match kind {
                    Some(kind) if looks(&kind) => kind.look(&raw, &now, &|| self.whole_of(sees)).map(|look| {
                        if look.again { &mut seen } else { &mut said }.push(look.text);
                        vec![]
                    }),
                    Some(kind) => kind.edits(&raw, &now, &song),
                    None => words::edits_of(&raw, &song),
                };
                let some = some.unwrap_or_else(|why| {
                    let edit = py::first(&py::dumps(&Value::Object(raw.clone())), 300).to_owned();
                    out.wrong.push(Bad { edit, why: why.why, never: why.never, silent: false });
                    vec![]
                });
                let long = now.end_beat();
                for mut edit in some {
                    if let Some(kind) = kind {
                        edit = kind.fits(edit, &mut |track| self.alone(track, &lines, &song, sees));
                    }
                    if out.made.iter().any(|(_, own)| *own == edit) {
                        continue; // an answer said it twice. A second move would find nothing, and clear what the first one brought
                    }
                    if let Some(why) = moves_nothing(&now, &edit) {
                        let edit = py::first(&py::dumps(&Value::Object(words::plainly(&edit))), 300).to_owned();
                        out.wrong.push(Bad { edit, why, ..Bad::default() });
                        continue;
                    }
                    match tried(&now, std::slice::from_ref(&edit)) {
                        Ok((next, its)) => {
                            now = next;
                            lines.extend(its);
                            out.made.push((raw.clone(), edit));
                        }
                        Err(why) => {
                            let plain = py::dumps(&Value::Object(words::plainly(&edit)));
                            let edit = py::first(&plain, 300).to_owned();
                            out.wrong.push(Bad { edit, why: why.why, never: why.never, silent: false });
                        }
                    }
                }
                if kind.is_some() || now.end_beat() != long {
                    song = self.state(&now, sees); // there may be a new track now, or more bars
                }
            }
        }
        if said.is_empty() && !out.then.is_empty() {
            said.push(format!("zpkt does that itself: {}.", out.then));
        }
        (out.said, out.seen) = (said.join(" "), seen.join("\n"));
        out
    }

    /// A track by itself before its fader, where it is heard the longest, with edits that aren't made yet.
    fn alone(&self, track: &str, lines: &[String], song: &Row, sees: &Sees) -> Option<Sound> {
        self.get_old();
        let mark = sees.state.as_ref().map_or_else(|| self.mark(), |(_, mark)| mark.clone());
        let what = (mark, track.to_owned(), lines.to_vec());
        if let Some(known) = locked(&self.alone).get(&what) {
            return known.clone();
        }
        if lines.iter().any(|line| line.contains(';')) {
            return None;
        }
        let own = words::tracks(song).iter().filter(|t| text(t, "name") == track);
        let mut spans: Vec<(i64, i64)> = own.flat_map(|t| ears::pairs(get(t, "heard"))).collect();
        if spans.is_empty() {
            spans.push((1, song.get("bars").and_then(Value::as_i64).unwrap_or(1)));
        }
        let longest = spans.iter().map(|(a, b)| b - a).max().unwrap_or(0);
        let (first, last) = spans.into_iter().find(|(a, b)| b - a == longest)?;
        let (begin, end) = ((first - 1) as f64 * BAR, last.min(first - 1 + ROUND) as f64 * BAR);
        // nobody's render: it is measured and gone
        let folder = std::env::temp_dir().join(format!("zpkt-alone-{}-{}", std::process::id(), clock::now()));
        files::folder(&folder).ok()?;
        let mut argv: Vec<String> = ["render", &self.dir.to_string_lossy(), "--rest"].map(str::to_owned).into();
        argv.extend([format!("--track={track}"), "--pre".into(), "--start".into(), py::g(begin)]);
        argv.extend(["--end".into(), py::g(end), "--into".into(), folder.to_string_lossy().into_owned()]);
        argv.extend((!lines.is_empty()).then(|| format!("--variant={}", lines.join("; "))));
        argv.extend(as_it_was(sees));
        let mut file = String::new();
        self.run(&argv, &mut |line| {
            let its = line.starts_with(&format!("{track}: ")) || line.starts_with(&format!("{track} ["));
            if let Some(found) = rx!(r": (?P<file>[^:]+\.wav)$").find(line).filter(|_| its) {
                file = found.name("file").unwrap_or_default().to_owned();
            }
        });
        let sound = cut(&file, 0.0, None, 120.0);
        let _ = std::fs::remove_dir_all(&folder); // a file more in a folder that is emptied anyway
        locked(&self.alone).insert(what, sound.clone());
        sound
    }

    fn now_with_ready(self: &Arc<Chat>) -> String {
        self.get_old();
        self.old_sound()
    }

    /// The versions that zpkt itself finds for an edit, such as three samples that fit the words. None when there is one.
    fn choices(&self, turn: &mut Turn, edits: &[Edit], asking: &Asking) -> Vec<Row> {
        let own = |edit: &Edit| match kinds::of(edit) {
            Some(kind) => kind.choices(edit, asking.project, &turn.message),
            None => vec![edit.clone()],
        };
        let some: Vec<Vec<Edit>> = edits.iter().map(own).collect();
        let many = some.iter().map(Vec::len).max().unwrap_or(1).min(USUAL);
        let mut out = Vec::new();
        for n in 0..if many < 2 { 0 } else { many } {
            let its: Vec<Edit> = some.iter().filter_map(|ways| ways.get(n).or(ways.last()).cloned()).collect();
            let Ok(mut row) = version(out.len(), &its, asking, &turn.doubts) else { continue };
            if turn.named {
                called::give(&mut row, "", &out); // zpkt found them, so it names them
            }
            out.push(row);
        }
        if !out.is_empty() {
            turn.doubts.clear();
        }
        out
    }

    // ---- several versions -------------------------------------------------------------------------------------------------

    /// The versions, thought out side by side. One that can't be made whole is none. The song stays as it is.
    fn ways(self: &Arc<Chat>, turn: &mut Turn, asking: &Asking, ways: &[String]) -> Result<Vec<Row>, Stop> {
        let Asking { project, state, needs, minds, began, sees } = *asking;
        let (song, each) = self.question(&turn.message, project, state, needs, sees);
        let texts = if minds[0].name == claude::CLAUDE.name || minds[0].name == claude::SMART_SLOW.name {
            // one run of it thinks of all of them
            let texts = self.ask(turn, minds, &song, &[all_ways(&each, ways)])?;
            texts.iter().flat_map(|text| words::versions_in(text)).take(MOST_NAMED).collect()
        } else {
            self.ask(turn, minds, &song, &ways_of(&each, ways))?
        };
        turn.took("answer", began);
        let (mut out, mut deaf, mut open) = (Vec::<Row>::new(), Vec::new(), false);
        let mut then = String::new();
        for text in texts {
            let read = self.read(&[text], project, needs, vec![], sees);
            open |= read.wrong.iter().any(|bad| !bad.never);
            then = if then.is_empty() { read.then } else { then };
            let edits: Vec<Edit> = read.made.iter().map(|(_, edit)| edit.clone()).collect();
            if turn.said.is_empty() && edits.is_empty() {
                turn.said = read.said;
            }
            let known = |row: &Row| {
                let own = rows(row, "edits");
                own.len() == edits.len() && own.iter().zip(&edits).all(|(one, other)| same(one, other))
            };
            if edits.is_empty() || !read.wrong.is_empty() || out.iter().any(known) {
                turn.left_out.extend(read.wrong.iter().map(Bad::row));
                continue;
            }
            let after = tried(project, &edits)?.0;
            let hush = ears::unheard(&edits, state, &words::state(&after));
            if hush.len() == edits.iter().map(track_of).collect::<HashSet<_>>().len() {
                deaf.extend(hush.into_iter().map(|(name, why)| format!("{name}: {why}")));
                continue;
            }
            if !time::same_song(&after, project) {
                let doubts = self.doubts((&turn.message, true), &read.made, project, state, sees);
                let mut row = version(out.len(), &edits, asking, &doubts)?;
                if turn.named {
                    called::give(&mut row, &read.called, &out);
                }
                out.push(row);
            }
        }
        turn.unsure = out.is_empty() && (!deaf.is_empty() || gave_up(&turn.said, open, turn.left_out.is_empty()));
        if !out.is_empty() {
            turn.said.clear(); // of a version that isn't offered nobody has to hear
            turn.left_out.clear();
        } else if !then.is_empty() {
            // nothing to choose from: it only wants to listen
            turn.more.entry("then").or_insert_with(|| then.into());
            turn.unsure = false;
            turn.left_out.clear();
        } else if !deaf.is_empty() {
            let deaf = once(deaf).join("; ");
            turn.said = format!("Nobody could hear what I came up with, so I offer nothing ({deaf}).");
        } else if turn.said.is_empty() {
            let whys = once(turn.left_out.iter().map(|row| py::said(row, "why")));
            let why = if whys.is_empty() { "the model gave no edit and no answer".to_owned() } else { whys.join("; ") };
            turn.failed = format!("Nothing was changed: {why}");
        }
        if !needs.shut.is_empty() {
            turn.said = format!("{} {}", turn.said, needs.notice()).trim().to_owned();
        }
        Ok(out)
    }

    /// Each version's sound at the same bars, `most` of them, and the song's own beside them. Of several meanings of a message those
    /// go that sound like an earlier one or change nothing. Where one is left, it is no choice: these are its edits, to be made.
    fn offer(
        self: &Arc<Chat>,
        turn: &mut Turn,
        versions: Vec<Row>,
        project: &Project,
        tell: Tell,
        began: Instant,
        most: i64,
    ) -> Result<Vec<Edit>, Wrong> {
        turn.versions = versions;
        tell("versions", turn);
        turn.song_before = self.now_with_ready();
        let every: Vec<Edit> = turn.versions.iter().flat_map(|row| rows(row, "edits")).collect();
        let sees = Sees::default();
        let then = self.state(project, &sees);
        let mut songs = vec![then.clone()];
        for row in &turn.versions {
            songs.push(words::state(&tried(project, &rows(row, "edits"))?.0));
        }
        let (mut place, stays) = self.place_of(turn, &every, &songs.iter().collect::<Vec<_>>(), &then);
        if most > 4 && !stays {
            place = words::for_a_round(&every, &then, place, most);
        }
        let (begin, end, beat) = span(place, project, most, stays);
        turn.bars = Some(bars_between(begin, end));
        let mut old = cut(&turn.song_before, begin, Some(end), project.tempo());
        if let Some(sound) = old.take() {
            turn.before = self.write(turn.id, "before", sound)?;
            old = cut(&turn.before, 0.0, None, project.tempo()); // written and read again, as each version is
        }
        let edited: HashSet<String> = every.iter().map(|edit| track_of(edit).to_owned()).collect();
        let mut gone: Vec<Gone> = Vec::new();
        let best = turn.versions.first().map(|row| rows(row, "edits")).unwrap_or_default();
        let mut sounds: Vec<Sound> = old.clone().into_iter().collect();
        let (mut n, mut meanings) = (0, false);
        while n < turn.versions.len() {
            turn.versions[n].insert("name".into(), called::key(n).into()); // one before it may be gone
            meanings = turn.versions[n].contains_key("says");
            let lines = texts(&turn.versions[n], "lines");
            let (made, without) = self.variant(&lines, beat, &turn.message, (begin, end, project.tempo()), &sees);
            for one in &without {
                if !gone.contains(one) {
                    gone.push(one.clone());
                }
            }
            self.goes_without(turn, &gone, &edited);
            let (mut after, mut louder, mut no_sound) = (String::new(), None, String::new());
            match made {
                Err(why) => no_sound = why,
                Ok(new) => {
                    let file = self.write(turn.id, &called::key(n), new)?;
                    let new = cut(&file, 0.0, None, project.tempo())
                        .ok_or_else(|| Wrong::new("a sound that was just written can't be read"))?;
                    let like = |one: &Sound| !ears::compared(Some(&one.sides), Some(&new.sides)).is_empty();
                    if py::yes(&turn.versions[n], "says") && sounds.iter().any(like) {
                        turn.versions.remove(n);
                        continue;
                    }
                    louder = old.as_ref().and_then(|old| old.louder(&new));
                    let same = ears::compared(old.as_ref().map(|old| &old.sides), Some(&new.sides));
                    sounds.push(new);
                    if same.is_empty() || !time::times(&lines).is_empty() {
                        after = file;
                    } else {
                        no_sound = pool::no_difference(&rows(&turn.versions[n], "edits"), &without, turn.bars);
                    }
                    turn.took_first("playing", began);
                }
            }
            let row = &mut turn.versions[n];
            row.insert("after".into(), after.into());
            row.insert("louder".into(), json!(louder));
            row.insert("no_sound".into(), no_sound.into());
            tell("version", turn);
            n += 1;
        }
        if turn.versions.len() < 2 && meanings {
            let left = turn.versions.drain(..).next();
            return Ok(left.map_or(best, |row| rows(&row, "edits")));
        }
        turn.took("whole", began);
        tell("whole", turn);
        Ok(vec![])
    }

    /// The bars to hear edits in, and whether they are those that the person listens to. It is there, as long as one of these edits is
    /// heard there. If none is, it says where it went.
    fn place_of(&self, turn: &mut Turn, edits: &[Edit], songs: &[&Row], after: &Row) -> ((i64, i64), bool) {
        let here = turn.bars.or(locked(&self.listens).bars); // it was heard already, and another version is picked
        if let Some(here) = here.filter(|here| words::heard_in(edits, songs, *here)) {
            return (here, true);
        }
        let place = words::place_of(edits, after, self.book.last_bars());
        if turn.bars.is_none() && here.is_some() && !edits.iter().any(|edit| py::yes(edit, "bars")) {
            let names = once(edits.iter().map(|edit| track_of(edit).to_owned()));
            let there = words::heard_in(edits, songs, place);
            let more = if there { format!(", so this plays from bar {}", place.0) } else { String::new() };
            let does = if names.len() == 1 { "doesn't" } else { "don't" };
            let said = format!("{} {} {does} sound in {}{more}.", turn.said, ears::some(&names), named(here));
            turn.said = said.trim().to_owned();
        }
        (place, false)
    }

    /// The bars of `span` of the song with these edits, which are not made. Or why there is no sound of it. And what the sound
    /// goes without.
    fn variant(
        &self,
        lines: &[String],
        beat: f64,
        message: &str,
        span: (f64, f64, f64),
        sees: &Sees,
    ) -> (Result<Sound, String>, Vec<Gone>) {
        if lines.iter().any(|line| line.contains(';')) {
            let why = "a track with ';' in its name can't be rendered with an edit that isn't made";
            return (Err(why.into()), vec![]);
        }
        let mut argv = vec!["render".to_owned(), self.dir.to_string_lossy().into_owned(), "--rest".to_owned()];
        argv.extend([format!("--variant={}", lines.join("; ")), "--hear".into(), py::g(beat)]);
        argv.extend(as_it_was(sees));
        argv.extend(self.prompts(message));
        let file = rx!(r"\AMain \[.*\]: (?P<file>.+\.wav)\z"); // what `zpkt daw render --variant` says
        // in shadow mode it waits for the small model after the sound is there
        let mut runs = self.runs(argv);
        let line = runs.until(|line| file.has(line));
        let found = line.as_ref().and_then(|line| file.find(line)?.name("file").map(str::to_owned));
        let (begin, end, tempo) = span;
        let sound = cut(&found.unwrap_or_default(), begin, Some(end), tempo);
        let without = runs.heard.iter().filter_map(|line| ears::gone(line)).collect();
        (sound.ok_or_else(|| ears::short(&runs.heard.join("\n"))), without)
    }

    /// Puts another version of a message into the song, as often as the person likes: "before" or "after" its edit, or "now",
    /// "A", "B" or "C" where versions were offered. Only while no later message has changed the song.
    pub fn keep(self: &Arc<Chat>, id: i64, name: &str, tell: Tell) -> Result<Turn, Wrong> {
        let began = Instant::now();
        let _one = locked(&self.one);
        let turns = self.book.turns();
        let at = turns.iter().position(|row| id_of(row) == id);
        let row = at.map(|at| &turns[at]).filter(|row| py::yes(row, "versions") || py::yes(row, "lines"));
        let (Some(at), Some(row)) = (at, row) else { return Err(Wrong::new("this message changed nothing")) };
        let name = if name.chars().count() == 1 { name.to_uppercase() } else { name.to_lowercase() };
        let offered = rows(row, "versions");
        let mut names = vec![OLD[usize::from(offered.is_empty())].to_owned()];
        names.extend(offered.iter().map(|version| py::said(version, "name")));
        if offered.is_empty() {
            names.push("after".into());
        }
        if !names.contains(&name) {
            return Err(Wrong::new(format!("there is no version {name}, only {}", names.join(", "))));
        }
        let mut turn = Turn::of(row);
        if name == *Some(&turn.kept).filter(|kept| !kept.is_empty()).unwrap_or(&OLD[0].to_owned()) {
            return Ok(turn);
        }
        if turns[at + 1..].iter().any(stands) {
            return Err(Wrong::new("a later message changed the song. undo takes that one back first"));
        }
        let was = std::fs::read(self.dir.join(PROJECT))?;
        if stands(row) {
            self.take_out(row)?;
            self.at_work.store(id, Ordering::Relaxed);
            let mut out = turn.row();
            out.insert("kept".into(), names[0].as_str().into()); // as it is until the new one is in
            self.book.add("turn", out)?;
        }
        let out = std::fs::read(self.dir.join(PROJECT))?;
        let version = offered.iter().find(|version| py::said(version, "name") == name);
        let mut made = false;
        if OLD.contains(&name.as_str()) {
            let known = self.known();
            turn.song = if known.is_empty() { turn.song_before.clone() } else { known };
            if !offered.is_empty() {
                (turn.edits, turn.lines, turn.changed) = (vec![], vec![], vec![]);
                turn.after.clear();
                turn.doubts.clear();
            }
        } else if !self.made_before(&mut turn, &name, version)? {
            let edits = version.map_or_else(|| turn.edits.clone(), |version| rows(version, "edits"));
            if let Err(why) = self.make(&mut turn, &edits, &self.load()?, tell, began, version) {
                self.at_work.store(0, Ordering::Relaxed);
                // then the one that was in the song stays there
                let _alone = runs::alone(&self.rig, &self.dir)?;
                if std::fs::read(self.dir.join(PROJECT))? == out {
                    self.put_back(&was)?;
                    self.book.add("turn", Turn::of(row).row())?;
                }
                return Err(why);
            }
            made = true;
        }
        turn.kept = name;
        if !made {
            turn.took("edits", began);
            turn.took("whole", began);
            tell("whole", &turn);
        }
        let told = self.book.add("turn", turn.row());
        self.at_work.store(0, Ordering::Relaxed);
        told.map(|()| turn)
    }

    /// What was made once is put back as it was, without a word to anybody, if the song before it is the same.
    fn made_before(&self, turn: &mut Turn, name: &str, version: Option<&Row>) -> Result<bool, Wrong> {
        let read = |file: PathBuf| std::fs::read(file).ok();
        let (base, made) = (read(self.book.song(turn.id, "")), read(self.book.song(turn.id, name)));
        let now = std::fs::read(self.dir.join(PROJECT))?;
        let (Some(base), Some(made)) = (base.filter(|base| *base == now), made) else { return Ok(false) };
        // looked up before the file is put in, so that nothing has to be put back
        let song = self.known_of(&mark(&made));
        if song.is_empty() || !self.swap(&base, &made)? {
            return Ok(false);
        }
        turn.song = song;
        if let Some(version) = version {
            turn.take_from(version);
        }
        Ok(true)
    }

    // ---- the edits, and their sound -----------------------------------------------------------------------------------------

    /// `version`: one that can be heard already, at the bars that all the versions have.
    fn make(
        self: &Arc<Chat>,
        turn: &mut Turn,
        edits: &[Edit],
        project: &Project,
        tell: Tell,
        began: Instant,
        version: Option<&Row>,
    ) -> Result<(), Wrong> {
        let edits = &that_change(edits);
        let (after, lines) = tried(project, edits)?;
        if time::same_song(&after, project) {
            if turn.said.is_empty() {
                let nothing = edits.is_empty();
                turn.said = if nothing {
                    "That changes nothing, so I wrote nothing."
                } else {
                    "It is like that already, so nothing was changed."
                }
                .into();
            }
            return Ok(());
        }
        if version.is_none() && !turn.here && turn.kept.is_empty() {
            let first = kinds::asks(project, edits);
            if !first.is_empty() {
                turn.said = format!("{} {first}", turn.said).trim().to_owned();
                turn.offer.clone_from(edits); // a "yes" makes them (`measured`)
                return Ok(());
            }
        }
        let (now, then) = (self.state(project, &Sees::default()), words::state(&after));
        (turn.edits, turn.lines) = (edits.to_vec(), lines.clone());
        turn.changed = words::in_words(edits, &now, &then, false);
        turn.short.clear();
        let whole = turn.changed.join("; ");
        turn.shorten("changed", words::in_words(edits, &now, &then, true).join("; "), &whole);
        turn.kept = version.map_or_else(|| "after".into(), |version| py::said(version, "name"));
        if version.is_none() && turn.named {
            turn.called = called::of(&turn.called, &turn.changed);
        }
        turn.no_sound.clear();
        let hush = ears::unheard(edits, &now, &then);
        let (silent, line) = hushed(turn, &hush);
        turn.silent = silent;
        turn.shorten("silent", line, "");
        turn.song_before = self.now_with_ready();
        let old = std::fs::read(self.dir.join(PROJECT))?;
        self.remember(turn.id, &old)?;
        if turn.pool.is_some() {
            self.about_to(turn, &old)?;
        }
        // In shadow mode the command waits for the small model after the song is saved. Nobody else has to.
        let mut setting = self.runs(self.set(&lines, &turn.message));
        setting.until(|line| rx!(r"\A.*: \d+ edit\(s\)").has(line));
        let new = std::fs::read(self.dir.join(PROJECT))?;
        let held = edits_in(&old);
        if setting.code.is_some_and(|code| code != 0) || !among(&lines, &held, &edits_in(&new)) {
            setting.until(|_| false);
            (turn.edits, turn.lines, turn.changed) = (vec![], vec![], vec![]);
            turn.kept.clear();
            {
                // never half of a message. What another program did meanwhile stays
                let _alone = runs::alone(&self.rig, &self.dir)?;
                if edits_in(&std::fs::read(self.dir.join(PROJECT))?) == [held, lines].concat() {
                    self.put_back(&old)?;
                }
            }
            let last = setting.heard[setting.heard.len().saturating_sub(3)..].join(" ");
            let last = if last.is_empty() { "it said nothing" } else { &last };
            return Err(Wrong::new(format!("zpkt daw set did not make the edits: {last}")));
        }
        std::fs::write(self.book.song(turn.id, &turn.kept), &new)?;
        let tells = kinds::tells(edits, project, &after, &turn.message);
        if !tells.is_empty() && !turn.said.contains(&tells) {
            turn.said = format!("{} {tells}", turn.said).trim().to_owned();
        }
        if turn.pool.is_some() {
            self.stands_now(turn)?; // before anything is rendered: the song and its book agree from here on
        }
        turn.took("edits", began);
        if let Some(version) = version {
            let (edits, lines, changed) = (turn.edits.clone(), turn.lines.clone(), turn.changed.clone());
            turn.take_from(version);
            (turn.edits, turn.lines, turn.changed) = (edits, lines, changed);
        }
        // The edit is in the song, so the book says so now. The sound takes seconds, and the app may be stopped meanwhile.
        if turn.pool.is_none() {
            self.at_work.store(turn.id, Ordering::Relaxed);
            let mut row = turn.row();
            row.insert("no_sound".into(), STOPPED.into());
            self.book.add("turn", row)?;
        } // else `stands_now` did
        tell("edits", turn);
        let (place, stays) = self.place_of(turn, edits, &[&now, &then], &then);
        if version.is_some_and(|version| py::yes(version, "after")) {
            self.whole_song(turn, place, tell, began)?;
        } else {
            self.sound(turn, span(place, &after, 4, stays), &after, &hush, tell, began)?;
        }
        setting.until(|_| false);
        let from = setting.heard.iter().position(|line| line.starts_with("the edit model"));
        let options =
            setting.heard[from.unwrap_or(setting.heard.len())..].iter().filter(|line| !line.trim().is_empty());
        turn.options = options.cloned().collect::<Vec<_>>().join("\n");
        if !turn.options.is_empty() {
            tell("options", turn);
        }
        Ok(())
    }

    /// An edit of an agent needs the words behind it in shadow mode (`zpkt_words::shadow`).
    fn prompts(&self, message: &str) -> Vec<String> {
        let each = words::sentences(message).into_iter().map(|part| format!("--prompt={part}"));
        if self.rig.edit_model_shadow { each.collect() } else { vec![] }
    }

    fn set(&self, lines: &[String], message: &str) -> Vec<String> {
        let (dir, prompts) = (self.dir.to_string_lossy().into_owned(), self.prompts(message));
        if lines.iter().any(|line| line.starts_with('-')) {
            // a track's name that looks like an option
            return [&["set".to_owned()], &prompts[..], &["--".to_owned(), dir], lines].concat();
        }
        [&["set".to_owned(), dir], lines, &prompts].concat()
    }

    /// The whole song's file, or why there is none. `beat`: the bars around it are heard first, until a beat where one is given.
    /// The book notes the song's sound. Where the song was changed meanwhile, nobody knows which one was heard, so it doesn't.
    fn render(
        &self,
        beat: Option<(f64, Option<f64>)>,
        sees: &Sees,
        hears: &mut dyn FnMut(&str),
    ) -> Result<String, String> {
        let mark = || sees.state.as_ref().map_or_else(|| self.mark(), |(_, mark)| mark.clone());
        let of = mark();
        let (mut said, mut file, mut without) = (Vec::new(), String::new(), Vec::new());
        let mut argv = vec!["render".to_owned(), self.dir.to_string_lossy().into_owned(), "--rest".to_owned()];
        if let Some((beat, until)) = beat {
            argv.extend(["--hear".to_owned(), py::g(beat)]);
            argv.extend(until.into_iter().flat_map(|until| ["--until".to_owned(), py::g(until)]));
        }
        argv.extend(as_it_was(sees));
        let code = self.run(&argv, &mut |line| {
            said.push(line.to_owned());
            without.extend(ears::gone(line));
            if let Some(found) = rx!(r"\AMain: (.+\.wav)\z").find(line) {
                file = found.at(1).to_owned();
            }
            hears(line);
        });
        if code != 0 || file.is_empty() {
            return Err(ears::short(&said.join("\n")));
        }
        if mark() == of {
            let _ = self.book.add_sound(&of, &file, &without); // else it is rendered once more
        }
        Ok(file)
    }

    /// Waits for the render of the old song, which began with the message.
    fn get_old(&self) {
        let ready = locked(&self.ready).take();
        if let Some(ready) = ready {
            let _ = ready.join();
        }
    }

    fn mark(&self) -> String {
        std::fs::read(self.dir.join(PROJECT)).map(|held| mark(&held)).unwrap_or_default()
    }

    /// The file of the whole song as it is now, if it was rendered here already. "": it wasn't.
    pub(crate) fn known(&self) -> String {
        self.known_of(&self.mark())
    }

    fn known_of(&self, of: &str) -> String {
        let rows = self.book.rows();
        let found = rows.iter().rev().filter(|row| row.get("type").is_some_and(|t| t == "sound") && row["of"] == of);
        found.map(|row| py::said(row, "file")).find(|file| Path::new(file).is_file()).unwrap_or_default()
    }

    /// The whole song as it is now, to be heard against the next one: the last render's, if the song is still that one.
    fn old_sound(&self) -> String {
        let known = self.known();
        if !known.is_empty() {
            return known;
        }
        self.render(None, &Sees::default(), &mut |_| {}).unwrap_or_default()
    }

    /// The whole song that this answer goes by.
    fn whole_of(self: &Arc<Chat>, sees: &Sees) -> String {
        let Some((_, mark)) = &sees.state else { return self.now_with_ready() };
        self.get_old(); // mostly it is this one
        let known = self.known_of(mark);
        if known.is_empty() { self.render(None, sees, &mut |_| {}).unwrap_or_default() } else { known }
    }

    fn renders_now(self: &Arc<Chat>) -> JoinHandle<()> {
        let own = self.clone();
        std::thread::spawn(move || drop(own.old_sound()))
    }

    /// Before the first message: the connection is opened and the song rendered, so its plug-ins are open too.
    pub fn get_ready(self: &Arc<Chat>) -> Result<(), Wrong> {
        self.door()?;
        let own = self.clone();
        std::thread::spawn(move || own.door.warm());
        *locked(&self.ready) = Some(self.renders_now());
        Ok(())
    }

    /// The file of the whole song as it is now. It is rendered first, if it wasn't yet.
    pub fn now(self: &Arc<Chat>) -> String {
        let _one = locked(&self.one);
        self.now_with_ready()
    }

    /// The whole song, where the changed bars are heard already.
    fn whole_song(&self, turn: &mut Turn, bars: (i64, i64), tell: Tell, began: Instant) -> Result<(), Wrong> {
        turn.took("playing", began);
        tell("playing", turn);
        match self.render(Some(((bars.0 - 1) as f64 * BAR, None)), &Sees::default(), &mut |_| {}) {
            Ok(song) => {
                turn.took("whole", began);
                turn.song = song;
            }
            Err(why) => (turn.song, turn.no_sound) = (String::new(), why),
        }
        tell("whole", turn);
        Ok(())
    }

    fn sound(
        &self,
        turn: &mut Turn,
        (begin, end, beat): (f64, f64, f64),
        project: &Project,
        hush: &[(String, String)],
        tell: Tell,
        began: Instant,
    ) -> Result<(), Wrong> {
        let tempo = project.tempo();
        turn.bars = Some(bars_between(begin, end));
        let (was_begin, was_end) = time::before(&turn.lines, begin, end).unwrap_or((begin, end));
        let old = cut(&turn.song_before, was_begin, Some(was_end), tempo);
        let mut without: Vec<Gone> = Vec::new();
        let first =
            rx!(r"\Afirst, beats (?P<begin>[\d.]+) to (?P<end>[\d.]+) of (?P<name>.+?): (?P<file>.+) \(in [\d.]+ s");
        let mut trouble = None;
        let song = self.render(Some((beat, Some(end))), &Sees::default(), &mut |line| {
            without.extend(ears::gone(line));
            let Some(first) = first.find(line).filter(|m| turn.after.is_empty() && m.name("name") == Some("Main"))
            else {
                return;
            };
            let at = |name: &str| first.name(name).and_then(py::float).unwrap_or(f64::NAN);
            let (a, b) = (at("begin"), at("end"));
            if !(a <= begin && end <= b) {
                return;
            }
            if let Some(part) = cut(first.name("file").unwrap_or_default(), begin - a, Some(end - a), tempo) {
                trouble = self.there(turn, part.fitted(old.as_ref()), old.as_ref(), (hush, &without), began).err();
                tell("playing", turn);
            }
        });
        trouble.map_or(Ok(()), Err)?;
        let song = match song {
            Ok(song) => song,
            Err(why) => {
                turn.no_sound = why;
                return Ok(());
            }
        };
        turn.took("whole", began);
        let whole = cut(&song, begin, Some(end), tempo);
        turn.song = song;
        if let Some(whole) = whole {
            // the whole song's is the one that counts: the first bars were joined in a hurry
            let told = !turn.after.is_empty();
            self.there(turn, whole, old.as_ref(), (hush, &without), began)?;
            if !told {
                tell("playing", turn);
            }
        }
        tell("whole", turn);
        Ok(())
    }

    /// The changed bars can be heard. `hush`: the edited tracks that nobody hears, as far as the project tells, and what the
    /// sound goes without.
    fn there(
        &self,
        turn: &mut Turn,
        part: Sound,
        old: Option<&Sound>,
        (hush, without): (&[(String, String)], &[Gone]),
        began: Instant,
    ) -> Result<(), Wrong> {
        let (before, after) = (self.book.sound(turn.id, "before"), self.book.sound(turn.id, "after"));
        part.clone().write(&after)?;
        turn.after = after.to_string_lossy().into_owned();
        turn.took_first("playing", began);
        let alike = old.filter(|old| old.as_long_as(&part));
        if let Some(old) = alike {
            old.clone().write(&before)?;
            turn.before = before.to_string_lossy().into_owned();
            turn.louder = old.louder(&part);
        }
        let edited = turn.edited();
        self.goes_without(turn, without, &edited);
        let (reason, mut line) = hushed(turn, hush);
        let what = match ears::compared(old.map(|old| &old.sides), Some(&part.sides)) {
            "" => {
                if alike.is_some() {
                    // the sound knows better than the project
                    let partly = hush.len() < edited.len();
                    (turn.silent, line) = if partly { (reason, line) } else { Default::default() };
                }
                turn.shorten("silent", line, "");
                return Ok(());
            }
            "silent" => "are silent, before and after",
            _ if !time::times(&turn.lines).is_empty() => {
                turn.silent.clear();
                turn.shorten("silent", String::new(), "");
                return Ok(());
            }
            _ => "sound the same as before",
        };
        let heard = format!("{} {what}.", py::capitalized(&named(turn.bars)));
        turn.silent = format!("{heard} {reason}").trim().to_owned();
        turn.shorten("silent", if line.is_empty() { line } else { format!("{heard} {line}") }, "");
        Ok(())
    }

    /// Tells which tracks the sound goes without.
    fn goes_without(&self, turn: &mut Turn, gone: &[Gone], edited: &HashSet<String>) {
        turn.without = gone.iter().filter_map(|gone| gone.row().as_object().cloned()).collect();
        let (every, line) = ears::missing(gone, &self.book.last_without(), edited);
        turn.missing = every;
        turn.shorten("missing", line, "");
    }

    // ---- back ---------------------------------------------------------------------------------------------------------------

    fn remember(&self, id: i64, data: &[u8]) -> Result<(), Wrong> {
        let file = self.book.song(id, "");
        let mut to = std::fs::OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(file)?;
        to.write_all(data)?;
        for (folder, kind) in [(&self.book.songs, "json"), (&self.book.sounds, "wav")] {
            for old in std::fs::read_dir(folder)?.flatten().map(|entry| entry.path()) {
                let name = old.file_name().unwrap_or_default().to_string_lossy().into_owned();
                let own = name.split(['-', '.']).next().and_then(|n| n.parse::<i64>().ok());
                if old.extension().is_some_and(|own| own == kind) && own.is_some_and(|own| own <= id - UNDOS) {
                    let _ = std::fs::remove_file(old); // it may be gone already
                }
            }
        }
        Ok(())
    }

    fn put_back(&self, data: &[u8]) -> Result<(), Wrong> {
        Ok(zpkt_base::project::put_file(&self.dir.join(PROJECT), data)?)
    }

    /// Puts this file in the place of that one. False: another program has changed the song since, and what it did stays.
    fn swap(&self, was: &[u8], data: &[u8]) -> Result<bool, Wrong> {
        let _alone = runs::alone(&self.rig, &self.dir)?;
        let same = std::fs::read(self.dir.join(PROJECT))? == was;
        if same {
            self.put_back(data)?;
        }
        Ok(same)
    }

    /// The song as it was before the last step that changed it. What was edited since by anything else stays.
    pub fn undo(&self) -> Result<Turn, Wrong> {
        let _one = locked(&self.one);
        let turns = self.book.turns();
        let last = turns.iter().rfind(|turn| stands(turn));
        let last = last.ok_or_else(|| Wrong::new("there is nothing to take back in this conversation"))?;
        self.take_out(last)?;
        self.book.add("undo", Row::from_iter([("of".to_owned(), id_of(last).into())]))?;
        let mut turn = Turn::of(last);
        std::mem::swap(&mut turn.before, &mut turn.after);
        std::mem::swap(&mut turn.song, &mut turn.song_before);
        Ok(turn)
    }

    /// The song as it was before this step, and with what was changed since by anything else.
    fn take_out(&self, last: &Row) -> Result<(), Wrong> {
        let alone = runs::alone(&self.rig, &self.dir)?;
        let data = std::fs::read(self.book.song(id_of(last), ""));
        let data = data.map_err(|_| Wrong::new(format!("only the last {UNDOS} steps can be taken back")))?;
        let now = self.load()?.data;
        let old: Value = serde_json::from_slice(&data).map_err(|why| Wrong::new(why.to_string()))?;
        let edits = |of: &Value| list(of, "edits").iter().map(py::text_of).collect::<Vec<_>>();
        let mut known = edits(&old);
        let lines = texts(last, "lines");
        known.extend(lines.iter().cloned());
        let all = edits(&now);
        let same_set = ["source", "version"].iter().all(|name| py::equal(get(&old, name), get(&now, name)));
        let Some(since) = all.strip_prefix(known.as_slice()).filter(|_| same_set) else {
            return Err(Wrong::new(
                "the song was changed in another way since, so this step can't be taken out alone. Say in words what should \
                 be as before",
            ));
        };
        let since = if since.is_empty() {
            vec![]
        } else {
            time::as_before(&lines, since)
                .map_err(|why| Wrong::new(format!("a later edit needs this step, so it stays: {}", why.why)))?
        };
        let before = std::fs::read(self.dir.join(PROJECT))?;
        self.put_back(&data)?;
        drop(alone);
        if !since.is_empty() {
            // what came after it, by another way, is made again
            let mut heard = Vec::new();
            let argv = self.set(&since, "make again what was changed since");
            if self.run(&argv, &mut |line| heard.push(line.to_owned())) != 0 {
                self.put_back(&before)?;
                let last = heard[heard.len().saturating_sub(2)..].join(" ");
                return Err(Wrong::new(format!("a later edit needs this step, so it stays: {last}")));
            }
        }
        Ok(())
    }

    // ---- saved versions ------------------------------------------------------------------------------------------------------

    /// The saved versions of the song, the oldest first (`zpkt_project::versions`).
    pub fn saved(&self) -> Result<Vec<Value>, Wrong> {
        Ok(on_the_shelf::listed(&self.load()?)?)
    }

    /// The song as it is, as a version.
    pub fn save(&self, name: &str) -> Result<Value, Wrong> {
        let _one = locked(&self.one);
        Ok(on_the_shelf::save(&self.load()?, name)?)
    }

    /// A saved version into the song. It waits for a message that is worked on. An earlier message can still be taken back
    /// where the version has it.
    pub fn open(&self, key: &str) -> Result<Value, Wrong> {
        let _one = locked(&self.one);
        self.get_old();
        let _alone = runs::alone(&self.rig, &self.dir)?;
        Ok(on_the_shelf::put_back(&self.load()?, key)?)
    }

    /// The next message begins a conversation of its own. What was changed can still be undone.
    pub fn begin_anew(&self) -> Result<(), Wrong> {
        self.asks.anew();
        self.book.add("new", Row::new())
    }
}

/// What a render needs to play an earlier state of the song.
fn as_it_was(sees: &Sees) -> Option<String> {
    sees.state.as_ref().map(|(file, _)| format!("--state={}", file.display()))
}

/// Runs `PROGRAM daw ...`, and gives each line that it prints to who listens, as it comes. `session` names the conversation, so
/// that shadow mode finds the message behind an edit.
fn ran(program: &Path, session: &str, argv: &[String], hears: &mut dyn FnMut(&str)) -> i32 {
    let started = || {
        let (reads, writes) = std::io::pipe()?;
        let mut command = Command::new(program);
        command.arg("daw").args(argv).env("PYTHONUNBUFFERED", "1").env(SESSION, session);
        let made = command.stdin(Stdio::null()).stdout(writes.try_clone()?).stderr(writes).spawn()?;
        std::io::Result::Ok((reads, made))
    };
    let (reads, mut made) = match started() {
        Ok(both) => both,
        Err(why) => {
            hears(&format!("{} does not start: {why}", program.display()));
            return 1;
        }
    };
    let (ended, waits) = channel::<()>();
    let id = made.id();
    // one that hangs would hold up the song for good
    let ends = std::thread::spawn(move || {
        if matches!(waits.recv_timeout(HANGS), Err(RecvTimeoutError::Timeout)) {
            // SAFETY: a signal to a child of this process that was not waited for yet: `ended` goes first.
            unsafe { libc::kill(id as i32, libc::SIGKILL) };
        }
    });
    let mut reads = BufReader::new(reads);
    let mut line = Vec::new();
    while reads.read_until(b'\n', &mut line).is_ok_and(|n| n > 0) {
        hears(String::from_utf8_lossy(&line).trim_end_matches('\n'));
        line.clear();
    }
    drop(ended);
    let _ = ends.join();
    made.wait().ok().and_then(|status| status.code()).unwrap_or(1)
}

fn once(all: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut out = Vec::new();
    for one in all {
        if !out.contains(&one) {
            out.push(one);
        }
    }
    out
}

fn same(one: &Edit, other: &Edit) -> bool {
    one.len() == other.len() && one.iter().all(|(name, value)| other.get(name).is_some_and(|own| py::equal(own, value)))
}

fn as_said(message: &str, made: Vec<(Edit, Edit)>, project: &Project, state: &Row) -> Vec<(Edit, Edit)> {
    let was: Vec<Edit> = made.iter().map(|(_, edit)| edit.clone()).collect();
    let edits = checks::as_said(&checks::song_of(state), message, &was);
    if tried(project, &edits).is_err() {
        return made; // such as a fader above its top
    }
    let one = |((raw, was), edit): ((Edit, Edit), Edit)| {
        let same = same(&edit, &was);
        (if same { raw } else { edit.clone() }, edit)
    };
    made.into_iter().zip(edits).map(one).collect()
}

/// What "all tracks" doesn't mean goes out again, and is told (`checks::left_alone`).
fn left_alone(turn: &Turn, made: Vec<(Edit, Edit)>, project: &Project, state: &Row) -> (Vec<(Edit, Edit)>, String) {
    let is_on = |name: &str| {
        let on = |t: &&Value| py::truthy(get(t, "on")) && !py::truthy(get(get(t, "moves"), "on"));
        project.tracks().iter().filter(on).any(|t| text(t, "name") == name)
    };
    let news = |(_, edit): &&(Edit, Edit)| !(edit["do"] == "unmute" && is_on(track_of(edit)));
    let new: Vec<(Edit, Edit)> = made.iter().filter(news).cloned().collect();
    let made = if new.is_empty() { made } else { new }; // "all tracks on" is about those that are off
    let edits: Vec<Edit> = made.iter().map(|(_, edit)| edit.clone()).collect();
    let (helpers, empty) = checks::left_alone(state, &turn.message, &edits);
    if helpers.is_empty() && empty.is_empty() {
        return (made, String::new());
    }
    let count = format!("{} empty track{}", empty.len(), if empty.len() == 1 { "" } else { "s" });
    let many = if helpers.is_empty() { empty.len() } else { helpers.len() };
    let as_ = if many == 1 { "as it was" } else { "as they were" };
    let said = match (helpers.is_empty(), empty.is_empty()) {
        (true, _) => format!("I left {count} {as_}."),
        (_, true) => format!("I left {} {as_}.", ears::some(&helpers)),
        _ => format!("I left {} {as_}, and {count}.", ears::some(&helpers)),
    };
    let stays = |name: &str| helpers.iter().chain(&empty).any(|own| own == name);
    (made.into_iter().filter(|(_, edit)| !stays(track_of(edit))).collect(), said)
}

/// The parts that are not done, each with why: those that could not be made, and those that nobody spoke of.
fn left_out(message: &str, edits: &[Edit], said: &str, wrong: &[Bad], state: &Row) -> Vec<Row> {
    let mut out: Vec<Row> = Vec::new();
    for row in wrong.iter().map(Bad::row) {
        if !out.contains(&row) {
            out.push(row);
        }
    }
    let kinds: Vec<String> = edits.iter().filter_map(kinds::plain).collect();
    let spoken = format!("{said} {} {}", py::dumps(&json!(out)), kinds.join(" ")).to_lowercase();
    let roles: BTreeSet<&str> = words::tracks(state).iter().filter_map(|t| t.get("role")?.as_str()).collect();
    for name in checks::left_out(&checks::song_of(state), message, &roles) {
        if !spoken.contains(name.trim_end_matches('s')) {
            out.push(doubt(name, "this song has no such track".into()));
        }
    }
    if !edits.is_empty() && said.is_empty() && out.is_empty() {
        out.extend(undone(message, edits, state).into_iter().map(|bad| doubt(bad.edit, UNDONE.into())));
    }
    out
}

/// The parts of a message that no edit does, though the model said nothing of them.
fn undone(message: &str, edits: &[Edit], state: &Row) -> Vec<Bad> {
    let why = "you sent no edit for this part of the message, and no word about it. Send its edits, or say in one sentence why not";
    let parts = checks::undone(&checks::song_of(state), message, edits);
    parts.into_iter().map(|edit| Bad { edit, why: why.into(), never: false, silent: true }).collect()
}

/// The version with this number.
fn version(n: usize, edits: &[Edit], asking: &Asking, doubts: &[Row]) -> Result<Row, Wrong> {
    let (after, lines) = tried(asking.project, edits)?;
    let changed = words::in_words(edits, asking.state, &words::state(&after), true);
    let row = json!({
        "name": called::key(n), "edits": edits, "lines": lines, "changed": changed, "doubts": doubts, "after": "", "louder": null,
        "no_sound": "",
    });
    Ok(row.as_object().cloned().unwrap_or_default())
}

/// The edits that aren't "up 0 dB", which would only leave a line in the song.
fn that_change<'a>(edits: impl IntoIterator<Item = &'a Edit>) -> Vec<Edit> {
    let nothing = |edit: &&Edit| edit.get("by").and_then(Value::as_f64) == Some(0.0);
    edits.into_iter().filter(|edit| !nothing(edit)).cloned().collect()
}

/// The mutes that "mute all tracks" still misses, or "mute vocals and kick".
fn all_off(message: &str, project: &Project, state: &Row, edits: &[Edit]) -> Vec<Edit> {
    let all = checks::mutes_all(message);
    if !all && checks::kinds_muted(message, state).is_empty() {
        return vec![];
    }
    let Ok((now, _)) = tried(project, edits) else { return vec![] };
    let now = words::state(&now);
    let missing = if all { checks::all_off(message, state, &now, edits) } else { vec![] };
    if missing.is_empty() { checks::all_of_a_kind(message, state, &now, edits) } else { missing }
}

/// The last bar of a song.
fn last_bar(project: &Project) -> i64 {
    ((project.end_beat() / BAR).ceil() as i64).max(1)
}

/// The beats to hear, from the place's first bar to a bar after it, and what `--hear` takes for that: a first listen begins a
/// bar before the beat that it is told (`zpkt_render::first`). `stays`: just these bars.
fn span(bars: (i64, i64), project: &Project, most: i64, stays: bool) -> (f64, f64, f64) {
    let begin = (bars.0 - 1) as f64 * BAR;
    if stays {
        return (begin, (bars.1 as f64 * BAR).min(project.end_beat()).max(begin + BAR), begin + BAR);
    }
    let long = (bars.1 - bars.0 + 1).clamp(2, most);
    let long = long + i64::from(long <= 4); // a longer stretch goes round without the bar after it
    let end = (begin + long as f64 * BAR).min(project.end_beat());
    (begin, end.max(begin + BAR), begin + BAR)
}

fn bars_between(begin: f64, end: f64) -> (i64, i64) {
    let first = (begin / BAR).floor() as i64 + 1;
    (first, first.max((end / BAR).ceil() as i64))
}

/// "bar 5", or "bars 5 to 8".
pub fn named(bars: Option<(i64, i64)>) -> String {
    match bars {
        Some((first, last)) if first == last => format!("bar {first}"),
        Some((first, last)) => format!("bars {first} to {last}"),
        None => "no bars".into(),
    }
}

/// Which of the edited tracks nobody hears there, and why, and in one line. Of those that the sound goes without `missing` tells.
fn hushed(turn: &Turn, hush: &[(String, String)]) -> (String, String) {
    let gone = |name: &str| turn.without.iter().any(|row| !py::yes(row, "heard") && py::said(row, "track") == name);
    let hush: Vec<(String, String)> = hush.iter().filter(|(name, _)| !gone(name)).cloned().collect();
    ears::hushed(&hush, turn.edited().len())
}
