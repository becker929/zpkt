//! Where a project keeps what is read and written most: its cache, and its renders until they are where they belong
//! (`zpkt.daw.places`). A rig whose projects are on a slow disk names a folder on a fast one.

use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{LazyLock, Mutex, PoisonError};
use std::time::{Duration, SystemTime};

use zpkt_base::json::{FILE, Map, Style, dumps};
use zpkt_base::project::{list, number, text};
use zpkt_base::rig::{Rig, env, expanded};
use zpkt_base::{Project, Result, Value, sha};

pub const FAST_GB: f64 = 10.0;
/// In a cache's note: it holds no sound of plug-ins that were kept open under a plain name.
const KEPT: &str = "sound of plug-ins kept open is apart";
/// 28 December 2026, 19:00 UTC: before then no render used plug-ins that were kept open.
const KEPT_SINCE: Duration = Duration::from_secs(1_798_484_400);

pub type Log<'a> = &'a dyn Fn(&str);

fn settings_file(rig: &Rig) -> PathBuf {
    rig.home().join("settings.json")
}

pub fn settings(rig: &Rig) -> Map<String, Value> {
    let held = fs::read(settings_file(rig)).ok().and_then(|text| serde_json::from_slice(&text).ok());
    held.unwrap_or_default()
}

/// The folder on a fast disk, if the rig names one.
pub fn fast(rig: &Rig) -> Option<PathBuf> {
    let settings = settings(rig);
    let named = settings.get("fast_dir")?.as_str().filter(|name| !name.is_empty())?;
    Some(expanded(named, &env))
}

pub fn fast_gb(rig: &Rig) -> f64 {
    settings(rig).get("fast_gb").and_then(Value::as_f64).filter(|gb| *gb != 0.0).unwrap_or(FAST_GB)
}

/// Name the fast folder (none: the caches go back to being each project's own).
pub fn set_fast(rig: &Rig, folder: Option<&Path>, gb: Option<f64>) -> Result<()> {
    let mut held = settings(rig);
    match folder {
        None => drop(held.shift_remove("fast_dir")),
        Some(folder) => {
            fs::create_dir_all(folder)?;
            held.insert("fast_dir".into(), folder.to_string_lossy().into());
        }
    }
    if let Some(gb) = gb {
        held.insert("fast_gb".into(), gb.into());
    }
    let file = settings_file(rig);
    fs::create_dir_all(rig.home())?;
    Ok(fs::write(file, dumps(&Value::Object(held), Style { sort_keys: true, ..FILE }))?)
}

fn home(rig: &Rig, project: &Project) -> PathBuf {
    let Some(base) = fast(rig) else { return project.dir.clone() };
    let real = fs::canonicalize(&project.dir).unwrap_or_else(|_| project.dir.clone());
    base.join(format!("{}-{}", project.name(), &sha(real.to_string_lossy().as_bytes())[..8]))
}

/// The folder of the project's rendered audio, each file named by its fingerprint.
pub fn cache(rig: &Rig, project: &Project) -> PathBuf {
    home(rig, project).join("cache")
}

/// The folder on the fast disk where the project's renders are written first (`wav`), if there is one.
pub fn near(rig: &Rig, project: &Project) -> Option<PathBuf> {
    fast(rig).map(|_| home(rig, project).join("renders"))
}

/// The folder that holds a folder for each trip to Live while it lasts.
pub fn trips(rig: &Rig, project: &Project) -> PathBuf {
    home(rig, project).join("patch")
}

fn files(folder: &Path) -> Vec<PathBuf> {
    let found = fs::read_dir(folder).into_iter().flatten().flatten().map(|entry| entry.path());
    found.filter(|path| path.is_file()).collect()
}

/// A copy with the times of the first: the cache gives up what was not used for the longest.
fn copy(from: &Path, to: &Path) -> std::io::Result<()> {
    fs::copy(from, to)?;
    let held = fs::metadata(from)?;
    let times = fs::FileTimes::new().set_accessed(held.accessed()?).set_modified(held.modified()?);
    fs::OpenOptions::new().write(true).open(to)?.set_times(times)
}

/// Bring the cache that the project kept in its own folder to where it belongs now, once, and only into a cache that is
/// not there yet. Answers the bytes moved.
pub fn move_in(rig: &Rig, project: &Project, log: Log) -> Result<u64> {
    let (here, old) = (cache(rig, project), project.dir.join("cache"));
    if here == old || here.exists() || !old.is_dir() {
        return Ok(0);
    }
    let files = files(&old);
    let moved = files.iter().filter_map(|file| fs::metadata(file).ok()).map(|held| held.len()).sum();
    if files.is_empty() {
        return Ok(0);
    }
    log(&format!("moving the cache ({:.1} GB) to {}", moved as f64 / 1e9, here.display()));
    // A move that is cut short leaves no half cache to be taken for a whole one. Two renders that start at once do not
    // write into each other's: each fills a folder of its own, and the first to finish names it the cache.
    let half = here.with_file_name(format!("cache.moving-{}", std::process::id()));
    let _ = fs::remove_dir_all(&half);
    fs::create_dir_all(&half)?;
    let done = files
        .iter()
        .try_for_each(|file| copy(file, &half.join(file.file_name().unwrap_or_default())))
        .and_then(|()| fs::rename(&half, &here));
    if done.is_err() {
        let _ = fs::remove_dir_all(&half); // the other render was first (or took the files away)
        return Ok(0);
    }
    let _ = copy(&old.with_file_name("versions.json"), &here.with_file_name("versions.json"));
    for file in files {
        let _ = fs::remove_file(file);
    }
    Ok(moved)
}

type Versions = BTreeMap<String, String>;

/// The versions that filled the cache in `home`, as `current` wrote them down.
fn noted(home: &Path) -> Option<Map<String, Value>> {
    serde_json::from_slice(&fs::read(home.join("versions.json")).ok()?).ok()
}

/// Every file in the caches of the rig's other projects, by name: a copy of a set finds what the original had made. A
/// cache is left out when its note names another version of something that this project uses, or when it has none.
pub fn elsewhere(rig: &Rig, project: &Project) -> HashMap<String, PathBuf> {
    let mut found = HashMap::new();
    let Some(base) = fast(rig).filter(|base| base.is_dir()) else { return found };
    let (here, now) = (cache(rig, project), versions(rig, project));
    for other in fs::read_dir(base).into_iter().flatten().flatten().map(|entry| entry.path()) {
        let folder = other.join("cache");
        if folder == here || !folder.is_dir() {
            continue;
        }
        let Some(made_by) = noted(&other) else { continue };
        if now.iter().any(|(name, version)| made_by.get(name).is_some_and(|its| its.as_str() != Some(version))) {
            continue;
        }
        for file in files(&folder) {
            let name = file.file_name().unwrap_or_default().to_string_lossy().into_owned();
            let ours = name.ends_with(".npy") && made_by.contains_key(KEPT); // else some may be from before `sweep`
            let plain = !name.split('.').skip(1).any(|part| part == "tmp" || part == "near");
            if (ours || name.ends_with(".wav") || name.ends_with(".link")) && plain {
                found.entry(name).or_insert(file);
            }
        }
    }
    found
}

/// The version that a program or a plug-in says it is.
fn version(bundle: &Path) -> String {
    static READ: LazyLock<Mutex<HashMap<PathBuf, (SystemTime, String)>>> = LazyLock::new(Mutex::default);
    let file = bundle.join("Contents").join("Info.plist");
    let Ok(stamp) = fs::metadata(&file).and_then(|held| held.modified()) else { return String::new() };
    let mut read = READ.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((_, said)) = read.get(&file).filter(|held| held.0 == stamp) {
        return said.clone();
    }
    let Ok(plist::Value::Dictionary(info)) = plist::Value::from_file(&file) else { return String::new() };
    let value = |key: &str| info.get(key).and_then(plist::Value::as_string).unwrap_or_default();
    let said = format!("{} ({})", value("CFBundleShortVersionString"), value("CFBundleVersion"));
    read.insert(file, (stamp, said.clone()));
    said
}

/// What made the cache's audio and could change under it: Live, and each plug-in that the project's tracks carry.
pub fn versions(rig: &Rig, project: &Project) -> Versions {
    let live = Path::new("/Applications").join(format!("{}.app", rig.live_app));
    let mut found = Versions::from([("Live".to_owned(), version(&live))]);
    for device in project.tracks().iter().flat_map(|track| list(track, "devices")) {
        let path = text(device, "path");
        if !path.is_empty() {
            found.insert(path.to_owned(), version(Path::new(path)));
        }
    }
    found
}

/// Take out what may have been made by plug-ins kept open while such sound was still kept like any other.
fn sweep(folder: &Path) -> usize {
    let made = |file: &Path| -> std::io::Result<SystemTime> {
        let held = fs::metadata(file)?;
        if cfg!(target_os = "macos") { held.created() } else { held.modified() }
    };
    files(folder)
        .into_iter()
        .filter(|file| file.extension().is_some_and(|kind| kind == "npy"))
        .filter(|file| made(file).is_ok_and(|made| made >= SystemTime::UNIX_EPOCH + KEPT_SINCE))
        .filter(|file| fs::remove_file(file).is_ok())
        .count()
}

/// Empty the project's cache when Live or one of its plug-ins is another version than the one that filled it. Answers
/// whether the cache was kept.
pub fn current(rig: &Rig, project: &Project, log: Log) -> Result<bool> {
    let (home, cache) = (home(rig, project), cache(rig, project));
    let was = noted(&home);
    let mut now = versions(rig, project);
    let held = |name: &str| was.as_ref().and_then(|was| was.get(name));
    let changed: Vec<String> = now
        .iter()
        .filter(|(name, version)| held(name).is_some_and(|was| was.as_str() != Some(version)))
        .map(|(name, _)| Path::new(name).file_stem().unwrap_or_default().to_string_lossy().into_owned())
        .collect();
    if !changed.is_empty() {
        for file in files(&cache) {
            let _ = fs::remove_file(file);
        }
        log(&format!("cache emptied: {} changed version since it was filled", changed.join(", ")));
    }
    if held(KEPT).is_none() {
        let found = sweep(&cache);
        if found > 0 {
            log(&format!(
                "{found} sounds taken out of the cache: plug-ins kept open may have made them (they are made anew)"
            ));
        }
        now.insert(KEPT.to_owned(), "1".to_owned());
    }
    let mut note = was.clone().unwrap_or_default();
    note.extend(now.into_iter().map(|(name, version)| (name, version.into())));
    if was.as_ref() != Some(&note) {
        fs::create_dir_all(&home)?;
        fs::write(home.join("versions.json"), dumps(&Value::Object(note), Style { sort_keys: true, ..FILE }))?;
    }
    Ok(changed.is_empty())
}

/// How long a project's song is, in seconds.
pub fn song_s(project: &Project) -> f64 {
    project.end_beat() * 60.0 / number(&project.data, "tempo")
}
