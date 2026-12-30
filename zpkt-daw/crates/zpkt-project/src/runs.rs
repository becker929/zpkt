//! The record of what zpkt daw is doing and has done (`zpkt.daw.runs`): the projects it knows, and each run's state and
//! log lines.
//!
//! ```text
//! <data_dir>/daw/projects.json     {name: folder} of every project imported on this rig
//! <project>/runs/<id>.json         one run: what, state (running, done, failed), began, ended, error, result
//! <project>/runs/<id>.log          its lines, as they were said
//! ```
//!
//! The progress page and `zpkt daw status` only read these files. So they show a run from any process, and a run whose
//! process is gone without a word reads as "stopped".

use std::cell::RefCell;
use std::collections::{BTreeMap, HashSet};
use std::fs::{File, OpenOptions};
use std::io::{ErrorKind, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Sender, channel};
use std::sync::{LazyLock, Mutex, MutexGuard, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::{Map, Value, json};
use zpkt_base::json::{FILE, Style, dumps, sha};
use zpkt_base::project::{get, put_file, quoted};
use zpkt_base::rig::{self, Rig};
use zpkt_base::{Error, Project, Result};

use crate::places::resolved;
use crate::{lenient, py};

type Work = Box<dyn FnOnce() + Send>;

/// Who writes the records down, where nobody shall wait for it (`write_behind`).
static BEHIND: Mutex<Option<(Sender<Work>, JoinHandle<()>)>> = Mutex::new(None);
/// Of this process's runs.
static IDS: LazyLock<Mutex<HashSet<PathBuf>>> = LazyLock::new(Mutex::default);

fn held<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> {
    lock.lock().unwrap_or_else(PoisonError::into_inner)
}

/// In a process that stays: runs are written down by a thread of their own, in order. The disk they are on may be a
/// slow one that is busy, and an edit is not heard any later for that. Off: once all of them are there.
pub fn write_behind(on: bool) {
    let was = held(&BEHIND).take();
    if let Some((to, thread)) = was {
        drop(to);
        let _ = thread.join();
    }
    if on {
        let (to, asked) = channel::<Work>();
        let thread = std::thread::spawn(move || asked.into_iter().for_each(|work| work()));
        *held(&BEHIND) = Some((to, thread));
    }
}

/// A record that can't be written (a full disk) does not end the run it is about.
fn put(work: impl FnOnce() -> std::io::Result<()> + Send + 'static) {
    let work = move || {
        if let Err(why) = work() {
            eprintln!("a run's record could not be written: {why}");
        }
    };
    if let Some((to, _)) = held(&BEHIND).as_ref() {
        let _ = to.send(Box::new(work));
        return;
    }
    work();
}

fn book_file(rig: &Rig) -> PathBuf {
    rig.home().join("projects.json")
}

/// Every project written down, those whose folder is not there now included (its disk may be unplugged).
fn book(file: &Path) -> BTreeMap<String, Value> {
    let read: Option<Map<String, Value>> = std::fs::read(file).ok().and_then(|text| serde_json::from_slice(&text).ok());
    read.unwrap_or_default().into_iter().collect()
}

/// The projects that can be opened now, by name.
pub fn projects(rig: &Rig) -> BTreeMap<String, PathBuf> {
    let known = book(&book_file(rig)).into_iter();
    let folders = known.filter_map(|(name, folder)| Some((name, py::path(folder.as_str()?))));
    folders.filter(|(_, folder)| folder.join("project.json").is_file()).collect()
}

/// Write the project down. The others stay, whether or not their folders are there now.
pub fn register(rig: &Rig, project: &Project) -> Result<()> {
    let file = book_file(rig);
    let mut book = book(&file);
    book.insert(project.name().to_owned(), project.dir.to_string_lossy().into());
    std::fs::create_dir_all(rig.home())?;
    put_file(&file, dumps(&Value::Object(book.into_iter().collect()), Style { sort_keys: true, ..FILE }).as_bytes())
}

/// The project named `key`, or the one in the folder `key`.
pub fn find(rig: &Rig, key: &str) -> Result<Project> {
    let known = projects(rig);
    if let Some(folder) = known.get(key) {
        return whole(Project::load(folder)?);
    }
    let folder = py::path(&rig::expanded(key, &rig::env).to_string_lossy());
    if folder.join("project.json").is_file() {
        return whole(Project::load(folder)?);
    }
    let names: Vec<&str> = known.keys().map(String::as_str).collect();
    let names = if names.is_empty() { "(none: zpkt daw new NAME --tempo 128)".to_owned() } else { names.join(", ") };
    Err(Error(format!("no project {}; the projects are {names}", quoted(key))))
}

/// For another program that changes the song.
const WAITS: Duration = Duration::from_secs(20);

thread_local! {
    /// The songs that this thread is changing.
    static MINE: RefCell<HashSet<PathBuf>> = RefCell::default();
}

/// This program alone changes the song, for as long as it is held (`alone`).
pub struct Alone {
    /// None: the thread had it already.
    mine: Option<(PathBuf, File)>,
}

impl Drop for Alone {
    fn drop(&mut self) {
        if let Some((file, _)) = &self.mine {
            MINE.with_borrow_mut(|mine| mine.remove(file)); // the lock ends when its file is closed
        }
    }
}

/// One program at a time reads a song, changes it and saves it: the chat, an agent's `zpkt daw set`, the one in Python. Of two at
/// once, the later one would write over what the other did. **Read the song while this is held**, else it may be an old one.
///
/// The lock is a file on this machine, `<data_dir>/daw/locks/<song>.lock`. It ends with the program, however that ends.
pub fn alone(rig: &Rig, folder: &Path) -> Result<Alone> {
    let name = &sha(resolved(folder).to_string_lossy().as_bytes())[..16];
    let locks = rig.home().join("locks");
    let file = locks.join(format!("{name}.lock"));
    if MINE.with_borrow(|mine| mine.contains(&file)) {
        return Ok(Alone { mine: None });
    }
    std::fs::create_dir_all(&locks)?;
    let held = OpenOptions::new().read(true).write(true).create(true).truncate(false).mode(0o600).open(&file)?;
    let began = Instant::now();
    // SAFETY: the file is open for as long as `held` lives.
    while unsafe { libc::flock(held.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
        let why = std::io::Error::last_os_error();
        match why.kind() {
            ErrorKind::WouldBlock if began.elapsed() > WAITS => {
                return Err(Error(format!(
                    "another program has been changing this song for {} s, so it stays as it is. Try again",
                    WAITS.as_secs()
                )));
            }
            ErrorKind::WouldBlock | ErrorKind::Interrupted => std::thread::sleep(Duration::from_millis(5)),
            _ => return Err(why.into()),
        }
    }
    MINE.with_borrow_mut(|mine| mine.insert(file.clone()));
    Ok(Alone { mine: Some((file, held)) })
}

/// Refuse a file that something damaged, rather than edit what is left of it.
fn whole(project: Project) -> Result<Project> {
    let has = |key: &str, is: fn(&Value) -> bool| if is(get(&project.data, key)) { None } else { Some(key.to_owned()) };
    let tracks = get(&project.data, "tracks").as_array().map(Vec::as_slice).unwrap_or_default();
    let bad = tracks.iter().position(|track| !(get(track, "name").is_string() && get(track, "id").is_i64()));
    let missing = has("name", Value::is_string)
        .or_else(|| has("tempo", Value::is_number))
        .or_else(|| has("tracks", Value::is_array))
        .or_else(|| bad.map(|at| format!("name or id for its track {}", at + 1)));
    let file = project.dir.join("project.json");
    match missing {
        Some(what) => Err(Error(format!("{} is damaged: it has no good {what}", file.display()))),
        None => Ok(project),
    }
}

fn alive(pid: i64) -> bool {
    let Ok(pid) = libc::pid_t::try_from(pid) else { return false };
    // SAFETY: signal 0 is sent to nobody. It only asks whether there is such a process.
    pid > 0
        && (unsafe { libc::kill(pid, 0) } == 0 || std::io::Error::last_os_error().raw_os_error() != Some(libc::ESRCH))
}

/// Seconds since 1970, as `time.time()`.
pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()
}

/// A time as the clock here shows it.
fn local(at: f64) -> libc::tm {
    let at = at as libc::time_t;
    // SAFETY: both have room of their own.
    unsafe {
        let mut here: libc::tm = std::mem::zeroed();
        libc::localtime_r(&raw const at, &raw mut here);
        here
    }
}

/// "2026-12-28 22:45", here.
pub fn when(at: f64) -> String {
    let at = local(at);
    let (year, month) = (at.tm_year + 1900, at.tm_mon + 1);
    format!("{year:04}-{month:02}-{:02} {:02}:{:02}", at.tm_mday, at.tm_hour, at.tm_min)
}

/// Sorts the ids of runs of one kind by time: the tenth of a second comes after the second.
pub fn order(ident: &str) -> (String, u64) {
    let digits = |text: &str| !text.is_empty() && text.bytes().all(|byte| byte.is_ascii_digit());
    match ident.rsplit_once('-') {
        Some((first, last)) if digits(last) && !digits(first) => (first.to_owned(), last.parse().unwrap_or(1)),
        _ => (ident.to_owned(), 1),
    }
}

/// The date and the time here now: ("20261228", "224501").
fn clock() -> (String, [String; 3]) {
    let at = local(now());
    let two = |n: i32| format!("{n:02}");
    let day = format!("{:04}{:02}{:02}", at.tm_year + 1900, at.tm_mon + 1, at.tm_mday);
    (day, [two(at.tm_hour), two(at.tm_min), two(at.tm_sec)])
}

/// One run, written down as it goes. It may still be told a result once it has ended.
pub struct Run {
    pub dir: PathBuf,
    pub id: String,
    record: Mutex<Map<String, Value>>,
    /// Does it print its lines too?
    pub echo: AtomicBool,
}

impl Run {
    /// Begin a run: `what` is the command, `asked` what it was asked for.
    pub fn begin(project: &Project, what: &str, asked: Value) -> Result<Run> {
        let dir = project.dir.join("runs");
        std::fs::create_dir_all(&dir)?;
        let (day, time) = clock();
        let first = format!("{day}-{}-{what}", time.concat());
        let mut id = first.clone();
        let mut ids = held(&IDS);
        let mut same = 1;
        while ids.contains(&dir.join(&id)) || dir.join(format!("{id}.json")).exists() {
            same += 1; // another in the same second
            id = format!("{first}-{same}");
        }
        ids.insert(dir.join(&id));
        drop(ids);
        let record = json!({
            "id": id, "what": what, "asked": asked, "state": "running", "began": now(), "pid": std::process::id(),
        });
        let Value::Object(record) = record else { unreachable!("it was made one") };
        let run = Run { dir, id, record: Mutex::new(record), echo: AtomicBool::new(true) };
        run.write(&held(&run.record));
        Ok(run)
    }

    /// `work` as one run: it ends as done, or as failed with what is wrong.
    pub fn of<T>(project: &Project, what: &str, asked: Value, work: impl FnOnce(&Run) -> Result<T>) -> Result<T> {
        let run = Run::begin(project, what, asked)?;
        let made = work(&run);
        match &made {
            Ok(_) => run.done(),
            Err(why) => run.failed(&format!("ProjectError: {why}")),
        }
        made
    }

    fn write(&self, record: &Map<String, Value>) {
        let text = lenient::written(&dumps(&Value::Object(record.clone()), FILE));
        let (file, tmp) = (self.dir.join(format!("{}.json", self.id)), self.dir.join(format!("{}.json.tmp", self.id)));
        put(move || {
            std::fs::write(&tmp, text)?;
            std::fs::rename(tmp, file)
        });
    }

    pub fn log(&self, line: &str) {
        if self.echo.load(Ordering::Relaxed) {
            let mut out = std::io::stdout().lock();
            let _ = writeln!(out, "{line}").and_then(|()| out.flush());
        }
        let (file, text) = (self.dir.join(format!("{}.log", self.id)), format!("{} {line}\n", clock().1.join(":")));
        put(move || std::fs::OpenOptions::new().append(true).create(true).open(file)?.write_all(text.as_bytes()));
    }

    /// Add to what came of it.
    pub fn result<'a>(&self, values: impl IntoIterator<Item = (&'a str, Value)>) {
        let mut record = held(&self.record);
        let result = record.entry("result").or_insert_with(|| json!({}));
        for (key, value) in values {
            result[key] = value;
        }
        self.write(&record);
    }

    pub fn done(&self) {
        let mut record = held(&self.record);
        record.insert("ended".into(), now().into());
        record.insert("state".into(), "done".into());
        self.write(&record);
    }

    /// `why` as Python writes it: "NeedsLive: ...".
    pub fn failed(&self, why: &str) {
        let mut record = held(&self.record);
        record.insert("ended".into(), now().into());
        record.insert("state".into(), "failed".into());
        record.insert("error".into(), why.into());
        self.log(&format!("failed: {why}"));
        self.write(&record);
    }
}

/// The project's latest runs, newest first, each with its last log lines.
pub fn recent(project: &Project, most: usize) -> Vec<Value> {
    let found = std::fs::read_dir(project.dir.join("runs")).into_iter().flatten().flatten();
    let mut names: Vec<String> = found.filter_map(|entry| entry.file_name().into_string().ok()).collect();
    names.retain(|name| name.ends_with(".json"));
    names.sort_unstable_by(|a, b| b.cmp(a));
    let folder = project.dir.join("runs");
    let read = |name: &String| {
        let file = folder.join(name);
        let mut record = lenient::loads(&std::fs::read(&file).ok()?).filter(Value::is_object)?;
        if record["state"] == "running" && !alive(get(&record, "pid").as_i64().unwrap_or_default()) {
            record["state"] = "stopped".into();
            record["error"] = "its process is gone and it never said it finished".into();
        }
        let said = std::fs::read(file.with_extension("log")).unwrap_or_default();
        let said = String::from_utf8_lossy(&said);
        let lines = py::lines(&said);
        record["lines"] = lines[lines.len().saturating_sub(40)..].into();
        Some(record)
    };
    names.iter().take(most).filter_map(read).collect()
}
