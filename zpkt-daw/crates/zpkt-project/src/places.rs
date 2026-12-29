//! Where a project keeps what is read and written most: its cache and the files of its trips to Live
//! (`zpkt.daw.places`): in its own folder, or in one on a fast disk that the rig names.

use std::path::{Path, PathBuf};

use serde_json::{Map, Value};
use zpkt_base::json::{FILE, Style, dumps, sha};
use zpkt_base::project::{get, yes};
use zpkt_base::{Project, Result, rig};

use crate::py;

pub const FAST_GB: f64 = 10.0;

/// What the rig says of its caches, in `home`/settings.json.
#[derive(Clone, Debug)]
pub struct Places {
    file: PathBuf,
    pub held: Map<String, Value>,
}

impl Places {
    /// `home`: the rig's folder for zpkt daw (`Rig::home`).
    pub fn read(home: &Path) -> Places {
        let file = home.join("settings.json");
        let held = std::fs::read(&file).ok().and_then(|text| serde_json::from_slice(&text).ok());
        Places { file, held: held.unwrap_or_default() }
    }

    /// The folder on a fast disk, if the rig names one.
    pub fn fast(&self) -> Option<PathBuf> {
        let named = self.held.get("fast_dir").filter(|named| zpkt_base::project::truthy(named))?;
        Some(rig::expanded(&named.as_str().map_or_else(|| named.to_string(), str::to_owned), &rig::env))
    }

    pub fn fast_gb(&self) -> f64 {
        let named = self.held.get("fast_gb").filter(|named| zpkt_base::project::truthy(named));
        named.and_then(|named| named.as_f64().or_else(|| py::float(named.as_str()?))).unwrap_or(FAST_GB)
    }

    /// Name the fast folder (None: the caches go back to being each project's own).
    pub fn set_fast(&mut self, folder: Option<&Path>, gb: Option<f64>) -> Result<()> {
        match folder {
            None => {
                self.held.shift_remove("fast_dir");
            }
            Some(folder) => {
                std::fs::create_dir_all(folder)?;
                self.held.insert("fast_dir".into(), folder.to_string_lossy().into());
            }
        }
        if let Some(gb) = gb {
            self.held.insert("fast_gb".into(), gb.into());
        }
        self.save()
    }

    /// How many renders of a song stay by themselves (0: all of them), and since when that holds.
    pub fn renders(&self) -> (usize, f64) {
        let named = |key: &str| self.held.get(key).and_then(Value::as_f64).unwrap_or_default();
        (named("renders_kept").max(0.0) as usize, named("renders_since"))
    }

    /// From now on so many renders of a song stay. 0: all of them. What is there already is not touched by itself.
    pub fn set_renders(&mut self, keep: usize) -> Result<()> {
        if keep == 0 {
            self.held.shift_remove("renders_kept");
            self.held.shift_remove("renders_since");
        } else {
            if self.renders().1 == 0.0 {
                self.held.insert("renders_since".into(), crate::runs::now().into());
            }
            self.held.insert("renders_kept".into(), keep.into());
        }
        self.save()
    }

    fn save(&self) -> Result<()> {
        if let Some(home) = self.file.parent() {
            std::fs::create_dir_all(home)?;
        }
        let text = dumps(&Value::Object(self.held.clone()), Style { sort_keys: true, ..FILE });
        zpkt_base::project::put_file(&self.file, text.as_bytes())
    }

    /// Where the project's cache, trips and note of versions are: its own folder, or its folder on the fast disk.
    pub fn home(&self, project: &Project) -> PathBuf {
        let Some(base) = self.fast() else { return project.dir.clone() };
        let whole = resolved(&project.dir);
        base.join(format!("{}-{}", project.name(), &sha(whole.to_string_lossy().as_bytes())[..8]))
    }

    /// The folder of the project's rendered audio, each file named by its fingerprint.
    pub fn cache(&self, project: &Project) -> PathBuf {
        self.home(project).join("cache")
    }

    /// The folder on the fast disk where the project's renders are written first, if there is one.
    pub fn near(&self, project: &Project) -> Option<PathBuf> {
        self.fast().map(|_| self.home(project).join("renders"))
    }

    /// The folder that holds a folder for each trip to Live while it lasts.
    pub fn trips(&self, project: &Project) -> PathBuf {
        self.home(project).join("patch")
    }
}

/// `path.resolve()`: whole and without links, also where the last part of it is not there.
pub fn resolved(path: &Path) -> PathBuf {
    if let Ok(whole) = std::fs::canonicalize(path) {
        return whole;
    }
    let whole = std::path::absolute(path).unwrap_or_else(|_| path.to_owned());
    match (whole.parent(), whole.file_name()) {
        (Some(parent), Some(name)) => resolved(parent).join(name),
        _ => whole,
    }
}

/// The set that the project came from, if it names one.
pub fn source(project: &Project) -> Option<&str> {
    let source = get(&project.data, "source");
    yes(source, "als").then(|| source["als"].as_str()).flatten()
}
