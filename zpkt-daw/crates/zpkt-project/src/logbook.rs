//! What zpkt daw measures goes into the audio log (`zpkt.daw.logbook`, `zpkt.audio.audiolog`), as every measurement of
//! the sound does: a render's files get the short sheet and the loudness of each bar, under the set that the project
//! came from, the source "daw" and the render's own fingerprint as the state.

use std::path::{Path, PathBuf};
use std::time::Duration;

use rusqlite::{Connection, params};
use serde_json::{Value, json};
use zpkt_base::json::{PLAIN, dumps};
use zpkt_base::rig::Rig;
use zpkt_base::{Error, Project, Result, audio};
use zpkt_dsp::measure;

use crate::{places, py, runs};

pub const FILE: &str = "audio-log.sqlite";
pub const SOURCE: &str = "daw";
pub const BEATS_PER_BAR: f64 = 4.0;
/// A longer sound is measured in parts, which a render's files are not.
const MAX_SECONDS: f64 = 1200.0;

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    set_name TEXT NOT NULL,
    what TEXT NOT NULL,
    source TEXT NOT NULL,
    file TEXT,
    first_bar REAL,
    last_bar REAL,
    state TEXT,
    detail TEXT NOT NULL,
    numbers TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS readings_what ON readings (set_name, what, at);
CREATE TABLE IF NOT EXISTS blocks (
    set_name TEXT NOT NULL,
    what TEXT NOT NULL,
    bar INTEGER NOT NULL,
    state TEXT NOT NULL,
    at REAL NOT NULL,
    source TEXT NOT NULL,
    powers TEXT NOT NULL,
    peak REAL NOT NULL,
    PRIMARY KEY (set_name, what, bar, state)
);
";

/// The rig's audio log.
pub fn file(rig: &Rig) -> PathBuf {
    rig.data_dir.join(FILE)
}

/// The Live set that the project came from (what the log files its sound under), else the project's name.
pub fn set_name(project: &Project) -> &str {
    places::source(project).map_or_else(|| project.name(), py::stem)
}

pub fn bars(start: f64, end: f64) -> [f64; 2] {
    [start / BEATS_PER_BAR + 1.0, end / BEATS_PER_BAR]
}

fn open(file: &Path) -> rusqlite::Result<Connection> {
    let log = Connection::open(file)?;
    log.busy_timeout(Duration::from_secs(10))?;
    log.pragma_update(None, "journal_mode", "WAL")?;
    log.execute_batch(SCHEMA)?;
    Ok(log)
}

/// Measure one rendered file, write it to the audio log and answer its sheet (`{}` when it can't be measured).
/// `blocks`: with the numbers of each bar.
pub fn rendered(
    log: &Path,
    project: &Project,
    what: &str,
    path: &Path,
    state: Option<&str>,
    (start, end): (f64, f64),
    blocks: bool,
) -> Result<Value> {
    let Some((mut sides, rate)) = sound(path) else { return Ok(json!({})) };
    for sample in sides.iter_mut().flatten().filter(|sample| !sample.is_finite()) {
        *sample = if sample.is_nan() { 0.0 } else { f64::MAX.copysign(*sample) };
    }
    let span = bars(start, end);
    let sheet = serde_json::to_value(measure::sheet(&sides, rate))?;
    let state_of = state.filter(|_| blocks && span[0].fract() == 0.0);
    let bar_s = BEATS_PER_BAR * 60.0 / project.tempo();
    let heard = state_of.map(|state| (state, measure::bars(&sides, rate, span[0] as i64, bar_s)));
    let row = Row { set: set_name(project), what, path, state, span, sheet: &sheet };
    if let Some(folder) = log.parent() {
        std::fs::create_dir_all(folder)?;
    }
    write(log, &row, heard).map_err(|why| Error(format!("{}: {why}", log.display())))?;
    Ok(sheet)
}

/// What was measured for a question (`zpkt daw hear`) goes there too, with the numbers that it needed.
pub fn heard(log: &Path, project: &Project, what: &str, (start, end): (f64, f64), numbers: &Value) -> Result<()> {
    let span = bars(start, end);
    let write = || -> rusqlite::Result<()> {
        open(log)?.execute(
            "INSERT INTO readings (at, set_name, what, source, file, first_bar, last_bar, state, detail, numbers)
             VALUES (?, ?, ?, ?, NULL, ?, ?, NULL, 'question', ?)",
            params![runs::now(), set_name(project), what, SOURCE, span[0], span[1], dumps(numbers, PLAIN)],
        )?;
        Ok(())
    };
    if let Some(folder) = log.parent() {
        std::fs::create_dir_all(folder)?;
    }
    write().map_err(|why| Error(format!("{}: {why}", log.display())))
}

struct Row<'a> {
    set: &'a str,
    what: &'a str,
    path: &'a Path,
    state: Option<&'a str>,
    span: [f64; 2],
    sheet: &'a Value,
}

type Bars = Vec<(i64, Vec<f64>, f64)>;

fn write(log: &Path, row: &Row, heard: Option<(&str, Bars)>) -> rusqlite::Result<()> {
    let mut log = open(log)?;
    let work = log.transaction()?;
    work.execute(
        "INSERT INTO readings (at, set_name, what, source, file, first_bar, last_bar, state, detail, numbers)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'summary', ?)",
        params![
            runs::now(),
            row.set,
            row.what,
            SOURCE,
            row.path.to_string_lossy(),
            row.span[0],
            row.span[1],
            row.state,
            dumps(row.sheet, PLAIN),
        ],
    )?;
    if let Some((state, bars)) = heard {
        let at = runs::now();
        let mut put = work.prepare(
            "INSERT OR REPLACE INTO blocks (set_name, what, bar, state, at, source, powers, peak)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        )?;
        for (bar, powers, peak) in bars {
            let short: Vec<f64> = powers.iter().map(|power| py::float(&py::g(*power)).unwrap_or(*power)).collect();
            put.execute(params![row.set, row.what, bar, state, at, SOURCE, dumps(&json!(short), PLAIN), peak])?;
        }
    }
    work.commit()
}

/// The file's sides and its rate, where there is something in it.
fn sound(path: &Path) -> Option<(Vec<Vec<f64>>, f64)> {
    let info = audio::info(path).ok()?;
    let rate = f64::from(info.rate);
    if info.frames == 0 || info.frames as f64 / rate > MAX_SECONDS {
        return None;
    }
    Some((audio::read_f64(path, 0, info.frames).ok()?.0, rate))
}
