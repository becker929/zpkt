//! What a render measures of its files goes into the audio log, as every measurement of the sound does
//! (`zpkt.audio.audiolog`, `zpkt.daw.logbook`).

use std::path::Path;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use rusqlite::{Connection, params};
use zpkt_base::json::{PLAIN, dumps, json, repr};
use zpkt_base::project::{get, text};
use zpkt_base::rig::Rig;
use zpkt_base::{Error, Project, Result, Value, audio};
use zpkt_dsp::measure;

const FILE: &str = "audio-log.sqlite";
const SOURCE: &str = "daw";
const BEATS_PER_BAR: f64 = 4.0;
const MOST_S: f64 = 1200.0; // `brief.MAX_SECONDS`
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

impl From<rusqlite::Error> for Failed {
    fn from(why: rusqlite::Error) -> Self {
        Failed(why.to_string())
    }
}

struct Failed(String);

/// The Live set that the project came from (what the log files its sound under), else the project's name.
pub fn set_name(project: &Project) -> String {
    match text(get(&project.data, "source"), "als") {
        "" => project.name().to_owned(),
        als => Path::new(als).file_stem().unwrap_or_default().to_string_lossy().into_owned(),
    }
}

/// `float(f"{value:.6g}")`.
fn six(value: f64) -> f64 {
    format!("{value:.5e}").parse().unwrap_or(value)
}

/// Measure one rendered file, write it to the audio log and answer its sheet (an empty one when it cannot be measured).
pub fn rendered(
    rig: &Rig,
    project: &Project,
    what: &str,
    file: &Path,
    state: Option<&str>,
    (start, end): (f64, f64),
) -> Result<Value> {
    let nothing = json!({});
    let Ok((mut sides, info)) = audio::read_f64(file, 0, usize::MAX) else { return Ok(nothing) };
    let rate = f64::from(info.rate);
    if info.frames == 0 || info.frames as f64 / rate > MOST_S {
        return Ok(nothing);
    }
    sides.iter_mut().flatten().filter(|sample| !sample.is_finite()).for_each(|sample| *sample = 0.0);
    let span = (start / BEATS_PER_BAR + 1.0, end / BEATS_PER_BAR);
    let bar_s = BEATS_PER_BAR * 60.0 / project.tempo();
    let blocks = state.filter(|_| span.0.fract() == 0.0);
    let (sheet, bars) = std::thread::scope(|threads| {
        let bars = blocks.map(|_| threads.spawn(|| measure::bars(&sides, rate, span.0 as i64, bar_s)));
        (measure::sheet(&sides, rate), bars.and_then(|bars| bars.join().ok()))
    });
    let sheet = serde_json::to_value(sheet)?;
    let kept = keep(rig, |log| {
        let at = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or(Duration::ZERO).as_secs_f64();
        let set = set_name(project);
        log.execute(
            "INSERT INTO readings (at, set_name, what, source, file, first_bar, last_bar, state, detail, numbers)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            params![
                at,
                set,
                what,
                SOURCE,
                file.to_string_lossy(),
                span.0,
                span.1,
                state,
                "summary",
                dumps(&sheet, PLAIN)
            ],
        )?;
        let (Some(state), Some(bars)) = (blocks, &bars) else { return Ok(()) };
        let mut each = log.prepare(
            "INSERT OR REPLACE INTO blocks (set_name, what, bar, state, at, source, powers, peak)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        )?;
        for (bar, powers, peak) in bars {
            let powers: Vec<String> = powers.iter().map(|power| repr(six(*power))).collect();
            each.execute(params![set, what, bar, state, at, SOURCE, format!("[{}]", powers.join(", ")), peak])?;
        }
        Ok(())
    });
    kept.map_err(|why| Error(format!("the audio log: {}", why.0)))?;
    Ok(sheet)
}

fn keep(
    rig: &Rig,
    write: impl FnOnce(&Connection) -> std::result::Result<(), Failed>,
) -> std::result::Result<(), Failed> {
    std::fs::create_dir_all(&rig.data_dir).map_err(|why| Failed(why.to_string()))?;
    let mut log = Connection::open(rig.data_dir.join(FILE))?;
    log.busy_timeout(Duration::from_secs(10))?;
    log.pragma_update(None, "journal_mode", "WAL")?;
    log.execute_batch(SCHEMA)?;
    let together = log.transaction()?;
    write(&together)?;
    together.commit()?;
    Ok(())
}
