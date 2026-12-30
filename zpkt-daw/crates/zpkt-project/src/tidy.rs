//! Keeping a project's folder from growing without end (`zpkt.daw.tidy`): what trips to Live left behind, old
//! references and labs, and the files of the cache that were not used for the longest. `renders/` is not touched
//! here: `trim` lets old renders go where the rig says how many stay (`renders`). `exports/` and `versions/` are never touched.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use zpkt_base::rig::Rig;
use zpkt_base::{Project, Result};

use crate::places::Places;
use crate::renders;

pub const CACHE_GB: f64 = 12.0;

fn inside(folder: &Path) -> Vec<PathBuf> {
    fs::read_dir(folder).into_iter().flatten().flatten().map(|entry| entry.path()).collect()
}

/// The bytes of every file in a folder and the folders in it.
pub fn size(folder: &Path) -> u64 {
    let of = |path: &PathBuf| match fs::symlink_metadata(path) {
        Ok(what) if what.is_dir() => size(path),
        Ok(what) if what.is_symlink() => fs::metadata(path).map_or(0, |to| if to.is_file() { to.len() } else { 0 }),
        Ok(what) if what.is_file() => what.len(),
        _ => 0,
    };
    inside(folder).iter().map(of).sum()
}

/// Bring the project's cache and the fast folder under their budgets, and let old renders go.
pub fn trim(rig: &Rig, project: &Project) -> Result<()> {
    trim_caches(rig, project)?;
    renders::trim(rig, &Places::read(&rig.home()), project)
}

/// Only the caches. While plug-ins are kept open this is done after every render: some make gigabytes, and the whole `trim`
/// waits until nobody asks for anything, which can take hours.
pub fn trim_caches(rig: &Rig, project: &Project) -> Result<()> {
    let places = Places::read(&rig.home());
    trim_cache(&places, project, CACHE_GB)?;
    trim_fast(&places).map(drop)
}

/// Delete the cache's least recently used files until it is under `budget_gb`. Answers the bytes freed.
pub fn trim_cache(places: &Places, project: &Project, budget_gb: f64) -> Result<u64> {
    trim_all(&[places.cache(project)], budget_gb)
}

/// The same for the rig's fast folder as a whole: every project's cache there shares one budget.
pub fn trim_fast(places: &Places) -> Result<u64> {
    let Some(home) = places.fast() else { return Ok(0) };
    let caches: Vec<PathBuf> = inside(&home).into_iter().map(|folder| folder.join("cache")).collect();
    trim_all(&caches, places.fast_gb())
}

fn trim_all(caches: &[PathBuf], budget_gb: f64) -> Result<u64> {
    let mut files = Vec::new();
    for path in caches.iter().flat_map(|cache| inside(cache)) {
        let Ok(what) = fs::metadata(&path) else { continue };
        if what.is_file() {
            // In the precision that Python has it in: the size decides between two that are closer.
            let age = what.modified()?.duration_since(UNIX_EPOCH).unwrap_or_default();
            files.push((age.as_secs() as f64 + 1e-9 * f64::from(age.subsec_nanos()), what.len(), path));
        }
    }
    files.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)).then_with(|| a.2.cmp(&b.2)));
    let total: u64 = files.iter().map(|file| file.1).sum();
    let mut freed = 0;
    for (_, bytes, path) in files {
        if (total - freed) as f64 <= budget_gb * 1e9 {
            break;
        }
        gone(fs::remove_file(path))?;
        freed += bytes;
    }
    Ok(freed)
}

/// Somebody else may have deleted it first.
fn gone(done: std::io::Result<()>) -> Result<()> {
    match done {
        Err(why) if why.kind() != std::io::ErrorKind::NotFound => Err(why.into()),
        _ => Ok(()),
    }
}

/// Bytes, by what they are of.
pub type Bytes = Vec<(&'static str, u64)>;

/// Delete what runs left behind. Answers what was freed and what is left.
pub fn tidy(places: &Places, project: &Project, cache_gb: f64) -> Result<(Bytes, Bytes)> {
    let mut patches = 0;
    let mut homes = vec![project.dir.join("patch"), places.trips(project)]; // also where trips used to be kept
    homes.dedup();
    for folder in homes.iter().flat_map(|home| inside(home)) {
        if !folder.is_dir() {
            continue; // a set kept at the top (one that made Live quit) stays
        }
        let before = size(&folder);
        let is_set = |path: &Path| path.extension().is_some_and(|kind| kind == "als");
        let held = inside(&folder);
        if held.iter().any(|path| path.to_string_lossy().ends_with(".als")) {
            for path in held.iter().filter(|path| !is_set(path)) {
                gone(if path.is_dir() { fs::remove_dir_all(path) } else { fs::remove_file(path) })?;
            }
        } else {
            gone(fs::remove_dir_all(&folder))?;
        }
        patches += before.saturating_sub(size(&folder));
    }
    let old = |kept: &str| -> Result<u64> {
        let stamps: Vec<PathBuf> =
            inside(&project.dir.join(kept)).into_iter().filter(|folder| folder.is_dir()).collect();
        let dated =
            |folder: &&PathBuf| folder.file_name().is_some_and(|name| name.as_encoded_bytes()[0].is_ascii_digit());
        let newest = stamps.iter().filter(dated).max().cloned();
        let mut freed = 0;
        for folder in stamps.iter().filter(|folder| Some(*folder) != newest.as_ref()) {
            freed += size(folder);
            gone(fs::remove_dir_all(folder))?;
        }
        Ok(freed)
    };
    let (refs, lab) = (old("refs")?, old("lab")?);
    let cache = trim_cache(places, project, cache_gb)? + trim_fast(places)?;
    let left = vec![
        ("cache", size(&places.cache(project))),
        ("patch", size(&places.trips(project))),
        ("refs", size(&project.dir.join("refs"))),
        ("renders", size(&project.dir.join("renders"))),
    ];
    Ok((vec![("patch", patches), ("refs", refs), ("lab", lab), ("cache", cache)], left))
}
