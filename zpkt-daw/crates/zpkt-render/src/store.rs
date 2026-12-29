//! The sound that a render has: made and in memory, on its way to the cache, in it, or a division away from sound that
//! is there (`zpkt.daw.render`, from `path` to `piece`).

use std::collections::{HashMap, HashSet, VecDeque};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, OnceLock, PoisonError};
use std::time::SystemTime;

use zpkt_base::json::json;
use zpkt_base::project::{number, text};
use zpkt_base::{Error, Result, Value, audio};

use crate::Sound;

/// Sound made but not yet written to the cache: more than this is written at once.
const HELD_BYTES: usize = 1 << 30;
const WRITERS: usize = 2;

pub struct Store {
    pub cache: PathBuf,
    pub frames: usize,
    /// It may take what is only close to what a render of whole chains gives (`near`).
    pub quick: bool,
    /// The other projects' caches, looked through once.
    others: OnceLock<HashMap<String, PathBuf>>,
    look: Box<dyn Fn() -> HashMap<String, PathBuf> + Send + Sync>,
    held: Mutex<Held>,
    written: Condvar,
}

#[derive(Default)]
struct Held {
    memory: HashMap<String, Arc<Sound>>,
    /// Made, and not on its way to the cache yet.
    waiting: Vec<String>,
    queue: VecDeque<String>,
    /// On its way to the cache.
    under_way: HashSet<String>,
    writers: usize,
    failed: Option<String>,
    /// Made in this run and not exact.
    near: HashSet<String>,
}

impl Store {
    pub fn new(
        cache: PathBuf,
        frames: usize,
        quick: bool,
        look: Box<dyn Fn() -> HashMap<String, PathBuf> + Send + Sync>,
    ) -> Store {
        Store { cache, frames, quick, others: OnceLock::new(), look, held: Mutex::default(), written: Condvar::new() }
    }

    fn held(&self) -> MutexGuard<'_, Held> {
        self.held.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn file(&self, fp: &str, kind: &str) -> PathBuf {
        self.cache.join(format!("{fp}.{kind}"))
    }

    /// Where the audio of `fp` is when it is only close to what a render of whole chains gives.
    pub fn near_path(&self, fp: &str) -> PathBuf {
        self.file(fp, "near.npy")
    }

    /// Where the audio of `fp` is, or will be: an array of ours, or a file that Live exported.
    pub fn path(&self, fp: &str) -> PathBuf {
        let (ours, theirs) = (self.file(fp, "npy"), self.file(fp, "wav"));
        if ours.exists() {
            return ours;
        }
        if theirs.exists() {
            return theirs;
        }
        if !self.file(fp, "link").exists() {
            self.borrow(fp);
            let near = self.near_path(fp);
            if self.quick && near.exists() && !ours.exists() && !theirs.exists() {
                return near;
            }
        }
        if theirs.exists() && !ours.exists() { theirs } else { ours }
    }

    /// Take the audio of `fp` from another project's cache when one has it: a hard link, so it costs no room and each
    /// cache is trimmed by itself.
    fn borrow(&self, fp: &str) {
        let others = self.others.get_or_init(|| (self.look)());
        for kind in ["npy", "wav", "link"] {
            let name = format!("{fp}.{kind}");
            if others.get(&name).is_some_and(|there| fs::hard_link(there, self.cache.join(&name)).is_ok()) {
                return;
            }
        }
    }

    /// Is the audio of `fp` that this render has or makes only close?
    pub fn is_near(&self, fp: &str) -> bool {
        if self.held().near.contains(fp) {
            return true;
        }
        self.path(fp) == self.near_path(fp) || self.link(fp).is_some_and(|note| self.is_near(text(&note, "after")))
    }

    pub fn mark_near(&self, fp: &str, near: bool) {
        let mut held = self.held();
        if near {
            held.near.insert(fp.to_owned());
        } else {
            held.near.remove(fp);
        }
    }

    /// Where this render writes the audio of `fp`.
    pub fn to(&self, fp: &str) -> PathBuf {
        if self.held().near.contains(fp) { self.near_path(fp) } else { self.file(fp, "npy") }
    }

    /// Is the audio of `fp` made: in the cache, on its way there, or a known sum away from audio that is?
    pub fn have(&self, fp: &str) -> bool {
        if self.held().memory.contains_key(fp) {
            return true;
        }
        used(&self.path(fp)) || self.link(fp).is_some()
    }

    /// The audio of `fp` is that of `after` with each side divided by a gain: only this note is written.
    pub fn put_link(&self, fp: &str, after: &str, left: f64, right: f64) -> Result<()> {
        let note = json!({"after": after, "left": left, "right": right});
        Ok(fs::write(self.file(fp, "link"), zpkt_base::json::dumps(&note, zpkt_base::json::PLAIN))?)
    }

    fn link(&self, fp: &str) -> Option<Value> {
        let note: Value = serde_json::from_slice(&fs::read(self.file(fp, "link")).ok()?).ok()?;
        self.have(text(&note, "after")).then_some(note)
    }

    /// Start writing what was made so far to the cache, in the background.
    pub fn release(self: &Arc<Self>) {
        let mut held = self.held();
        for fp in std::mem::take(&mut held.waiting) {
            if held.memory.contains_key(&fp) && held.under_way.insert(fp.clone()) {
                held.queue.push_back(fp);
            }
        }
        while held.writers < WRITERS.min(held.queue.len()) {
            held.writers += 1;
            let store = self.clone();
            std::thread::spawn(move || store.write());
        }
    }

    fn write(&self) {
        loop {
            let (fp, sound) = {
                let mut held = self.held();
                let Some(fp) = held.queue.pop_front() else {
                    held.writers -= 1;
                    return;
                };
                let sound = held.memory.get(&fp).cloned();
                (fp, sound)
            };
            let done = sound.map_or(Ok(()), |sound| self.save(&fp, &sound));
            let mut held = self.held();
            match done {
                Ok(()) => drop(held.memory.remove(&fp)), // from here on it is read from the file
                Err(why) => held.failed = Some(why.0),
            }
            held.under_way.remove(&fp);
            drop(held);
            self.written.notify_all();
        }
    }

    fn save(&self, fp: &str, sound: &Sound) -> Result<()> {
        // A name of this writer's own: two renders of one project can be writing the same sound at once.
        static WRITTEN: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
        let turn = WRITTEN.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let tmp = self.file(fp, &format!("{}-{turn}.tmp.npy", std::process::id()));
        audio::write_npy(&tmp, &[&sound[0], &sound[1]])?;
        let to = self.to(fp);
        fs::rename(tmp, &to)?;
        if to != self.near_path(fp) {
            let _ = fs::remove_file(self.near_path(fp));
        }
        Ok(())
    }

    /// Wait until the cache holds the files of `fps`.
    pub fn settle<'a>(self: &Arc<Self>, fps: impl IntoIterator<Item = &'a str>) -> Result<()> {
        let asked: Vec<&str> = fps.into_iter().collect();
        for fp in &asked {
            // Known only as a division away from other audio: now it has to be a file.
            if !self.held().memory.contains_key(*fp) && !self.path(fp).exists() && self.link(fp).is_some() {
                self.keep(fp, self.load(fp)?, false);
            }
        }
        self.release();
        self.wait(|held| asked.iter().any(|fp| held.under_way.contains(*fp)))
    }

    /// Wait until the cache holds everything made so far.
    pub fn settle_all(self: &Arc<Self>) -> Result<()> {
        self.release();
        self.wait(|held| !held.under_way.is_empty())
    }

    fn wait(&self, more: impl Fn(&Held) -> bool) -> Result<()> {
        let held = self.held();
        let mut held = self
            .written
            .wait_while(held, |held| held.failed.is_none() && more(held))
            .unwrap_or_else(PoisonError::into_inner);
        held.failed.take().map_or(Ok(()), |why| Err(Error(why)))
    }

    /// The audio of `fp` is made. `near`: only close, as something that it is made of is.
    pub fn keep(self: &Arc<Self>, fp: &str, sound: Arc<Sound>, near: bool) {
        let full = {
            let mut held = self.held();
            if near {
                held.near.insert(fp.to_owned());
            }
            held.memory.insert(fp.to_owned(), sound);
            held.waiting.push(fp.to_owned());
            let bytes = |fp: &String| held.memory.get(fp).map_or(0, |sound| sound[0].len() * 8);
            held.waiting.iter().map(bytes).sum::<usize>() > HELD_BYTES
        };
        if full {
            self.release();
        }
    }

    pub fn in_memory(&self, fp: &str) -> Option<Arc<Sound>> {
        self.held().memory.get(fp).cloned()
    }

    /// The audio of `fp`.
    pub fn load(&self, fp: &str) -> Result<Arc<Sound>> {
        if let Some(held) = self.in_memory(fp) {
            return Ok(held);
        }
        self.piece(fp, 0, self.frames).map(Arc::new)
    }

    /// Frames `begin` to `end` of the audio of `fp`, which is made.
    pub fn piece(&self, fp: &str, begin: usize, end: usize) -> Result<Sound> {
        let held = self.in_memory(fp);
        if let Some(held) = held {
            return Ok(cut(&held, begin, end));
        }
        let file = self.path(fp);
        if !used(&file)
            && let Some(note) = self.link(fp)
        {
            let mut sound = self.piece(text(&note, "after"), begin, end)?;
            for (side, gain) in sound.iter_mut().zip(["left", "right"]) {
                let gain = number(&note, gain) as f32;
                side.iter_mut().for_each(|sample| *sample /= gain);
            }
            return Ok(sound);
        }
        match read(&file, begin, end) {
            Ok(sound) => Ok(sound),
            // It went to the cache's plain name, or was let go of, between the two looks.
            Err(why) => self.in_memory(fp).map(|held| cut(&held, begin, end)).ok_or(why),
        }
    }

    /// Take these out of the cache again.
    pub fn discard(self: &Arc<Self>, fps: &HashSet<String>) -> Result<()> {
        self.settle_all()?;
        for entry in fs::read_dir(&self.cache)?.flatten() {
            if entry.file_name().to_string_lossy().split_once('.').is_some_and(|(fp, _)| fps.contains(fp)) {
                let _ = fs::remove_file(entry.path());
            }
        }
        Ok(())
    }
}

/// The file is there, and is used now: the cache gives up what was not used for the longest time.
fn used(file: &Path) -> bool {
    let Ok(held) = fs::File::open(file) else { return false };
    let now = SystemTime::now();
    let _ = held.set_times(fs::FileTimes::new().set_accessed(now).set_modified(now));
    true
}

/// These frames of a sound, with silence after its end.
pub fn cut(sound: &Sound, begin: usize, end: usize) -> Sound {
    sound.each_ref().map(|side| {
        let mut out = side.get(begin..end.min(side.len())).unwrap_or_default().to_vec();
        out.resize(end - begin, 0.0);
        out
    })
}

/// Frames `begin` to `end` of a file of the cache: an array of ours, or a file that Live exported.
pub fn read(file: &Path, begin: usize, end: usize) -> Result<Sound> {
    let wav = file.extension().is_some_and(|kind| kind == "wav");
    let mut sides = if wav { audio::read(file, begin, end)?.0 } else { audio::read_npy(file, begin, end)? };
    sides.truncate(2);
    let mut right = if sides.len() > 1 { sides.pop() } else { None };
    let mut left = sides.pop().unwrap_or_default();
    left.resize(end - begin, 0.0);
    if let Some(right) = &mut right {
        right.resize(end - begin, 0.0);
    }
    let right = right.unwrap_or_else(|| left.clone());
    Ok([left, right])
}
