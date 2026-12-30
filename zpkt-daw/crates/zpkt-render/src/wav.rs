//! The finished song as a file, written in no time after an edit (`zpkt.daw.wav`).
//!
//! The process that keeps the plug-ins open remembers what it wrote last. The disk makes a clone of that file, and only
//! what the edit changed is written into it. A rig with a fast disk gets its file there first: the project's folder has
//! a link to it at once, and the file itself while nobody waits (`follow`).

use std::collections::BTreeSet;
use std::ffi::CString;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, LazyLock, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant, SystemTime};

use zpkt_base::{Result, audio};

use crate::Sound;

const FILES: usize = 2; // so many are remembered, with their sound
const MOST: f64 = 0.5; // a change that is longer than this share of the file is written with the rest
const LEFT: Duration = Duration::from_secs(10); // so long after the link has gone its file stays: somebody may open it
const CALM: Duration = Duration::from_secs(3); // nobody asked for a render for so long: the slow disk gets its files
const PIECE: usize = 4 << 20; // so much is copied before it looks whether a render has begun

type Work = Box<dyn FnOnce() + Send>;
type Stamp = (i64, i64, u64);

struct Held {
    what: String,
    file: PathBuf,
    stamp: Stamp,
    sound: Arc<Sound>,
    rate: u32,
}

#[derive(Default)]
struct State {
    /// In a process that stays: do this when nobody waits.
    later: Option<Arc<dyn Fn(Work) + Send + Sync>>,
    last: Vec<Held>,
    /// The fast folders that were written into, each with the project's own.
    near: BTreeSet<(PathBuf, PathBuf)>,
}

static STATE: LazyLock<Mutex<State>> = LazyLock::new(Mutex::default);
/// Somebody waits for a render; the process ends.
static WAITS: (Mutex<(bool, bool)>, Condvar) = (Mutex::new((false, false)), Condvar::new());

fn state() -> MutexGuard<'static, State> {
    STATE.lock().unwrap_or_else(PoisonError::into_inner)
}

/// This process stays: what can wait is handed to `later`.
pub fn stays(later: Option<Arc<dyn Fn(Work) + Send + Sync>>) {
    state().later = later;
}

/// Somebody waits for a render now, or no longer.
pub fn waited_for(yes: bool) {
    WAITS.0.lock().unwrap_or_else(PoisonError::into_inner).0 = yes;
    WAITS.1.notify_all();
}

/// Do this when nobody waits.
pub fn put_off(work: impl FnOnce() + Send + 'static) {
    let later = state().later.clone();
    if let Some(later) = later {
        later(Box::new(work));
    }
}

/// `sound` as a WAV file of 32-bit floats. `what` it is stays the same from one edit to the next: the file of before is
/// the one to clone. `near` is a folder on a fast disk to write it in first. Answers whether it was cloned.
pub fn write(file: &Path, sound: &Arc<Sound>, rate: u32, what: &str, near: Option<&Path>) -> Result<bool> {
    if let Some(near) = near.filter(|near| nearer(near, file.parent().unwrap_or(Path::new("/")))) {
        let first = near.join(file.file_name().unwrap_or_default());
        match write_one(&first, sound, rate, what, Some(file)) {
            Ok(cloned) => return Ok(cloned),
            Err(_) => drop(fs::remove_file(first)), // that disk is full, or this one has no links
        }
    }
    write_one(file, sound, rate, what, None)
}

/// Is a file written sooner there, and does this process stay to put it into its folder?
pub fn nearer(near: &Path, folder: &Path) -> bool {
    let apart = || -> std::io::Result<bool> {
        fs::create_dir_all(near)?;
        Ok(fs::metadata(near)?.dev() != fs::metadata(folder)?.dev())
    };
    state().later.is_some() && apart().unwrap_or(false)
}

/// Formats a process-scoped temporary WAV path beside `file`.
fn beside_path(file: &Path, pid: u32, word: &str) -> PathBuf {
    file.with_extension(format!("{pid}{word}.tmp.wav"))
}

/// A name beside `file` that only this process uses.
fn beside(file: &Path, word: &str) -> PathBuf {
    beside_path(file, std::process::id(), word)
}

/// Returns true if `path` is a finished `.wav` file (not an in-progress `.tmp.` file).
fn is_wav_candidate(path: &Path) -> bool {
    let name = path.to_string_lossy();
    name.ends_with(".wav") && !name.contains(".tmp.")
}

/// Computes the hidden temporary sibling path used when exporting a WAV file.
fn export_tmp_path(to: &Path) -> PathBuf {
    to.with_file_name(format!(".{}.tmp", to.file_name().unwrap_or_default().to_string_lossy()))
}

fn sides(sound: &Sound) -> [&[f32]; 2] {
    [&sound[0], &sound[1]]
}

fn write_one(file: &Path, sound: &Arc<Sound>, rate: u32, what: &str, link: Option<&Path>) -> Result<bool> {
    let tmp = beside(file, "");
    let made = (|| {
        let cloned = !what.is_empty() && changed_only(&tmp, sound, rate, what);
        if !cloned {
            audio::write_wav(&tmp, &sides(sound), rate)?;
        }
        let _both = state(); // `follow` sees both or none
        fs::rename(&tmp, file)?;
        if let Some(link) = link.filter(|link| !linked(link, file)) {
            let tmp = beside(link, "");
            let _ = fs::remove_file(&tmp);
            std::os::unix::fs::symlink(file, &tmp)?;
            fs::rename(&tmp, link)?;
        }
        Ok(cloned)
    })();
    if made.is_err() {
        let _ = fs::remove_file(&tmp);
        return made;
    }
    if !what.is_empty() {
        let held = Held { what: what.into(), file: file.into(), stamp: stamp(file)?, sound: sound.clone(), rate };
        let mut state = state();
        state.last.retain(|held| held.what != what);
        state.last.push(held);
        let over = state.last.len().saturating_sub(FILES);
        state.last.drain(..over);
    }
    if let Some((near, folder)) = link.and_then(Path::parent).and_then(|folder| Some((file.parent()?, folder))) {
        let (near, folder) = (near.to_owned(), folder.to_owned());
        state().near.insert((near.clone(), folder.clone()));
        put_off(move || follow(&near, &folder));
    }
    made
}

/// Put the files that are still links in `folder` there themselves. Those that have been there for a while are deleted
/// from `near`, but for the one that the next is cloned from. It waits until edits no longer come one after another.
pub fn follow(near: &Path, folder: &Path) {
    let found = fs::read_dir(near).into_iter().flatten().flatten().map(|entry| entry.path());
    let wavs = found.filter(|path| is_wav_candidate(path));
    for made in wavs.collect::<Vec<_>>() {
        let file = folder.join(made.file_name().unwrap_or_default());
        let _ = put_there(&made, &file);
        let state = state();
        if left(&file, &made) && !state.last.iter().any(|held| held.file == made) {
            let _ = fs::remove_file(&made);
        }
    }
}

fn put_there(made: &Path, file: &Path) -> std::io::Result<()> {
    if !linked(file, made) {
        return Ok(());
    }
    calm();
    let (was, tmp) = (stamp(made)?, beside(file, ".copy"));
    let done = copy(made, &tmp).and_then(|()| {
        let _both = state();
        if stamp(made)? != was || !linked(file, made) {
            return Ok(()); // it was written again meanwhile, and that asked for another `follow`
        }
        fs::rename(&tmp, file)
    });
    let _ = fs::remove_file(&tmp);
    done
}

/// Wait until nobody has waited for a while, or the process ends.
fn calm() {
    let mut since = Instant::now();
    let mut held = WAITS.0.lock().unwrap_or_else(PoisonError::into_inner);
    while !held.1 && since.elapsed() < CALM {
        let was = held.0;
        held = WAITS.1.wait_timeout(held, Duration::from_millis(50)).unwrap_or_else(PoisonError::into_inner).0;
        if was || held.0 {
            since = Instant::now();
        }
    }
}

/// The process ends: leave every file in its project's folder. What is still in the fast one goes next time.
pub fn finish() {
    let near = {
        let mut state = state();
        state.last.clear();
        std::mem::take(&mut state.near)
    };
    *WAITS.0.lock().unwrap_or_else(PoisonError::into_inner) = (false, true);
    WAITS.1.notify_all();
    for (near, folder) in near {
        follow(&near, &folder);
    }
    WAITS.0.lock().unwrap_or_else(PoisonError::into_inner).1 = false;
}

/// Has the link been gone for a while?
fn left(file: &Path, made: &Path) -> bool {
    let Ok(held) = fs::symlink_metadata(file) else { return true };
    let old = held.modified().ok().and_then(|at| SystemTime::now().duration_since(at).ok());
    !linked(file, made) && old.is_some_and(|old| old >= LEFT)
}

fn linked(file: &Path, made: &Path) -> bool {
    fs::read_link(file).is_ok_and(|to| to == made)
}

fn copy(from: &Path, to: &Path) -> std::io::Result<()> {
    let (mut given, mut out) = (File::open(from)?, File::create(to)?);
    let mut piece = vec![0; PIECE];
    loop {
        let count = given.read(&mut piece)?;
        if count == 0 {
            return Ok(());
        }
        let held = WAITS.0.lock().unwrap_or_else(PoisonError::into_inner);
        drop(WAITS.1.wait_while(held, |(waits, ends)| *waits && !*ends).unwrap_or_else(PoisonError::into_inner));
        out.write_all(&piece[..count])?;
        out.sync_all()?; // else the slow disk is behind by all of it when the next render begins
    }
}

fn stamp(file: &Path) -> std::io::Result<Stamp> {
    let found = fs::metadata(file)?;
    Ok((found.mtime(), found.mtime_nsec(), found.size()))
}

/// The first frame in which the two differ and the frame after the last; the same frame twice when none does.
pub fn differ(one: &Sound, other: &Sound) -> (usize, usize) {
    let mut first: Option<usize> = None;
    let mut last: Option<usize> = None;
    for (a, b) in one.iter().zip(other) {
        let common = a.len().min(b.len());
        let ch_first = a[..common]
            .iter()
            .zip(&b[..common])
            .position(|(x, y)| x != y)
            .or_else(|| (a.len() != b.len()).then_some(common));
        let ch_last = if a.len() != b.len() {
            Some(a.len().max(b.len()) - 1)
        } else {
            a.iter().zip(b).rposition(|(x, y)| x != y)
        };
        if let Some(f) = ch_first {
            first = Some(first.map_or(f, |cur| cur.min(f)));
        }
        if let Some(l) = ch_last {
            last = Some(last.map_or(l, |cur| cur.max(l)));
        }
    }
    first.zip(last).map_or((0, 0), |(first, last)| (first, last + 1))
}

/// Returns true if the changed frame range is small enough to patch in place rather than rewriting the full WAV.
fn should_patch(frames: usize, first: usize, last: usize) -> bool {
    (last.saturating_sub(first)) as f64 <= MOST * frames as f64
}

/// Validates a WAV header and file length against the expected stereo float32 frame count.
fn validate_patch_layout(head: &[u8], file_len: u64, frames: usize) -> Option<(Option<u64>, u64)> {
    let (peak, data) = chunks(head);
    let data = data?;
    let expected = (frames as u64).checked_mul(8)?;
    let payload = file_len.checked_sub(data)?;
    (payload == expected).then_some((peak, data))
}

fn changed_only(tmp: &Path, sound: &Sound, rate: u32, what: &str) -> bool {
    let (before, was_stamp, was) = {
        let state = state();
        let Some(held) = state.last.iter().find(|held| held.what == what && held.rate == rate) else { return false };
        (held.file.clone(), held.stamp, held.sound.clone())
    };
    let frames = sound[0].len();
    if was[0].len() != frames {
        return false;
    }
    let (first, last) = differ(&was, sound);
    if !should_patch(frames, first, last) {
        return false;
    }
    let done = || -> std::io::Result<bool> {
        if !clone(&before, tmp) {
            return Ok(false);
        }
        if stamp(&before)? != was_stamp {
            return Err(std::io::Error::other("it is another file by now"));
        }
        let mut out = OpenOptions::new().read(true).write(true).open(tmp)?;
        let mut head = Vec::new();
        (&mut out).take(4096).read_to_end(&mut head)?;
        let long = out.seek(SeekFrom::End(0))?;
        let Some((peak, data)) = validate_patch_layout(&head, long, frames) else {
            return Err(std::io::Error::other("it is not laid out as it was written"));
        };
        out.seek(SeekFrom::Start(data + first as u64 * 8))?;
        out.write_all(&audio::wav_frames(&[&sound[0][first..last], &sound[1][first..last]]))?;
        if let Some(peak) = peak {
            out.seek(SeekFrom::Start(peak + 8))?;
            out.write_all(&audio::wav_peaks(&sides(sound)))?;
        }
        Ok(true)
    };
    done().unwrap_or_else(|_| {
        let _ = fs::remove_file(tmp);
        false
    })
}

/// Where the contents of a WAV file's PEAK chunk and of its data begin.
fn chunks(head: &[u8]) -> (Option<u64>, Option<u64>) {
    if head.len() < 12 || &head[0..4] != b"RIFF" || &head[8..12] != b"WAVE" {
        return (None, None);
    }
    let (mut at, mut peak) = (12usize, None);
    while at.checked_add(8).is_some_and(|end| end <= head.len()) {
        let size = u32::from_le_bytes([head[at + 4], head[at + 5], head[at + 6], head[at + 7]]) as usize;
        match &head[at..at + 4] {
            b"data" => return (peak, Some(at as u64 + 8)),
            b"PEAK" => peak = Some(at as u64 + 8),
            _ => {}
        }
        let padded = match size.checked_add(size & 1).and_then(|n| n.checked_add(8)) {
            Some(step) => step,
            None => break,
        };
        match at.checked_add(padded) {
            Some(next) => at = next,
            None => break,
        }
    }
    (None, None)
}

/// A finished file at another place too, where it is meant to stay (`zpkt daw export`). On a disk that has clones it takes
/// no room of its own until one of the two goes.
pub fn put(made: &Path, to: &Path) -> Result<()> {
    if let Some(home) = to.parent() {
        fs::create_dir_all(home)?;
    }
    let tmp = export_tmp_path(to);
    let _ = fs::remove_file(&tmp);
    let from = fs::canonicalize(made)?;
    if !clone(&from, &tmp) {
        fs::copy(from, &tmp)?;
    }
    Ok(fs::rename(tmp, to)?)
}

/// A copy that shares the file's blocks until one of the two is changed. False where the disk has no such thing.
pub fn clone(file: &Path, to: &Path) -> bool {
    let named = |path: &Path| CString::new(path.as_os_str().as_bytes());
    let (Ok(from), Ok(new)) = (named(file), named(to)) else { return false };
    #[cfg(target_os = "macos")]
    // SAFETY: two paths that end with a zero, and no flags.
    return unsafe { libc::clonefile(from.as_ptr(), new.as_ptr(), 0) == 0 };
    #[cfg(not(target_os = "macos"))]
    {
        use std::os::fd::AsRawFd;
        let _ = (from, new);
        let done = File::open(file).and_then(|given| {
            let made = OpenOptions::new().write(true).create_new(true).open(to)?;
            // SAFETY: FICLONE takes the other file's descriptor, and both are open.
            Ok(unsafe { libc::ioctl(made.as_raw_fd(), 0x4004_9409, given.as_raw_fd()) } == 0)
        });
        let done = done.unwrap_or(false);
        if !done {
            let _ = fs::remove_file(to);
        }
        done
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_wav_head(extra_chunks: &[(&[u8; 4], &[u8])]) -> Vec<u8> {
        let mut out = Vec::new();
        out.extend_from_slice(b"RIFF");
        out.extend_from_slice(&0u32.to_le_bytes());
        out.extend_from_slice(b"WAVE");
        for (tag, payload) in extra_chunks {
            out.extend_from_slice(*tag);
            out.extend_from_slice(&(payload.len() as u32).to_le_bytes());
            out.extend_from_slice(payload);
            if payload.len() % 2 == 1 {
                out.push(0);
            }
        }
        out
    }

    #[test]
    fn differ_and_patch_threshold_edge_cases() {
        let a = [vec![0.0, 1.0, 2.0, 3.0], vec![0.0, 0.0, 0.0, 0.0]];
        assert_eq!(differ(&a, &a), (0, 0));
        let mut b = a.clone();
        b[1][2] = 0.5;
        assert_eq!(differ(&a, &b), (2, 3));
        let shorter = [vec![0.0, 1.0], vec![0.0, 0.0]];
        assert_eq!(differ(&a, &shorter), (2, 4));

        assert!(should_patch(100, 10, 60));
        assert!(!should_patch(100, 10, 61));
        assert!(should_patch(0, 5, 2));
    }

    #[test]
    fn chunks_and_layout_validation() {
        let head = make_wav_head(&[(b"fmt ", &[0; 16]), (b"PEAK", &[0; 24]), (b"data", &[])]);
        let (peak, data) = chunks(&head);
        assert_eq!(peak, Some(12 + 8 + 16 + 8));
        assert_eq!(data, Some(12 + 8 + 16 + 8 + 24 + 8));
        let data_off = data.unwrap();
        assert_eq!(validate_patch_layout(&head, data_off + 80, 10), Some((peak, data_off)));
        assert_eq!(validate_patch_layout(&head, data_off - 1, 10), None);
        assert_eq!(chunks(b"RIFF\x00\x00\x00\x00AVI data\x00\x00\x00\x00"), (None, None));
        let mut bad = b"RIFF\x00\x00\x00\x00WAVEJUNK".to_vec();
        bad.extend_from_slice(&u32::MAX.to_le_bytes());
        assert_eq!(chunks(&bad), (None, None));
    }

    #[test]
    fn path_helpers() {
        assert!(is_wav_candidate(Path::new("/tmp/song.wav")));
        assert!(!is_wav_candidate(Path::new("/tmp/song.123.tmp.wav")));
        assert!(!is_wav_candidate(Path::new("/tmp/song.mp3")));
        assert_eq!(beside_path(Path::new("/tmp/song.wav"), 42, ".copy"), PathBuf::from("/tmp/song.42.copy.tmp.wav"));
        assert_eq!(export_tmp_path(Path::new("/tmp/out.wav")), PathBuf::from("/tmp/.out.wav.tmp"));
    }

    struct Rng(u64);
    impl Rng {
        fn next_u64(&mut self) -> u64 {
            let mut x = self.0;
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            self.0 = x;
            x
        }
        fn range(&mut self, max: usize) -> usize {
            if max == 0 { 0 } else { (self.next_u64() as usize) % max }
        }
        fn sample(&mut self) -> f32 {
            match self.range(10) {
                0 => 0.0,
                1 => -0.0,
                2 => f32::NAN,
                3 => f32::INFINITY,
                _ => ((self.next_u64() & 0xff) as f32 - 128.0) / 128.0,
            }
        }
        fn bytes(&mut self, max_len: usize) -> Vec<u8> {
            let len = self.range(max_len + 1);
            (0..len).map(|_| self.next_u64() as u8).collect()
        }
    }

    #[test]
    fn fuzz_wav_pure_core() {
        let mut rng = Rng(0x7761_765f_6675_7a7a);
        for _ in 0..1000 {
            let len_a = rng.range(24);
            let len_b = rng.range(24);
            let s1: Sound = [(0..len_a).map(|_| rng.sample()).collect(), (0..len_a).map(|_| rng.sample()).collect()];
            let s2: Sound = [(0..len_b).map(|_| rng.sample()).collect(), (0..len_b).map(|_| rng.sample()).collect()];
            let (f, l) = differ(&s1, &s2);
            assert!(f <= l);
            assert!(l <= len_a.max(len_b));
            let _ = should_patch(len_a, f, l);

            let mut raw = rng.bytes(96);
            if rng.range(3) == 0 && raw.len() >= 12 {
                raw[0..4].copy_from_slice(b"RIFF");
                raw[8..12].copy_from_slice(b"WAVE");
            }
            let (peak, data) = chunks(&raw);
            if let Some(p) = peak {
                assert!(p <= raw.len() as u64);
            }
            if let Some(d) = data {
                assert!(d <= raw.len() as u64);
            }
            let file_len = rng.next_u64() % 2048;
            let frames = rng.range(256);
            let _ = validate_patch_layout(&raw, file_len, frames);

            let name = format!("/tmp/t{}.{}", rng.range(999), if rng.range(2) == 0 { "wav" } else { "tmp.wav" });
            let p = Path::new(&name);
            let _ = is_wav_candidate(p);
            let b = beside_path(p, rng.next_u64() as u32, ".c");
            assert!(!is_wav_candidate(&b));
            let e = export_tmp_path(p);
            assert!(e.file_name().unwrap().to_string_lossy().ends_with(".tmp"));
        }
    }
}
