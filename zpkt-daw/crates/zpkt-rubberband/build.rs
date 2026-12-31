//! Fetches Rubber Band's source and builds it in. None of its source is in this repository: it is under the GPL, and
//! zpkt is not. The commit's id is a checksum of everything in it, so what comes is that source or nothing.

use std::path::{Path, PathBuf};
use std::process::Command;

const FROM: &str = "https://github.com/breakfastquay/rubberband"; // its makers' own
const COMMIT: &str = "2be46b0dffb13273a67396c77bc9278736bb03d2"; // v3.3.0
const HELP: &str = "Name a folder that has it with ZPKT_RUBBER_BAND, or build zpkt without it: --no-default-features.";

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-env-changed=ZPKT_RUBBER_BAND");
    let source = std::env::var_os("ZPKT_RUBBER_BAND").map_or_else(fetched, PathBuf::from);
    let whole = source.join("single/RubberBandSingle.cpp");
    assert!(whole.is_file(), "no Rubber Band in {}. {HELP}", source.display());
    let mut build = cc::Build::new();
    build.cpp(true).std("c++11").warnings(false).opt_level(3).include(&source);
    build.file(whole).compile("zpkt_rubberband");
    if std::env::var("CARGO_CFG_TARGET_OS").is_ok_and(|os| os == "macos") {
        println!("cargo:rustc-link-lib=framework=Accelerate");
    }
}

/// The folder with its source: reuses an already-verified local checkout before fetching from the network.
fn fetched() -> PathBuf {
    if let Some(found) = local_checkout() {
        return found;
    }
    let folder = PathBuf::from(std::env::var_os("OUT_DIR").expect("cargo names it")).join("rubberband");
    let done = std::fs::create_dir_all(&folder).is_ok()
        && (git(&folder, &["cat-file", "-e", &format!("{COMMIT}^{{commit}}")])
            || git(&folder, &["init", "-q"]) && git(&folder, &["fetch", "-q", "--depth", "1", FROM, COMMIT]))
        && git(&folder, &["-c", "advice.detachedHead=false", "checkout", "-q", "--force", COMMIT]);
    assert!(done, "Rubber Band could not be fetched from {FROM}. {HELP}");
    folder
}

/// Checks local caches and the main git worktree's build directory for a clean checkout at COMMIT.
fn local_checkout() -> Option<PathBuf> {
    let mut candidates = Vec::new();
    if let Some(cache) = std::env::var_os("XDG_CACHE_HOME")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".cache")))
    {
        candidates.push(cache.join("zpkt/rubberband"));
    }
    if let Some(common) = git_common_root() {
        let target = common.join("zpkt-daw/target");
        if let Ok(profiles) = std::fs::read_dir(target) {
            for profile in profiles.flatten() {
                let build_dir = profile.path().join("build");
                if let Ok(entries) = std::fs::read_dir(build_dir) {
                    for entry in entries.flatten() {
                        if entry.file_name().to_string_lossy().starts_with("zpkt-rubberband-") {
                            candidates.push(entry.path().join("out/rubberband"));
                        }
                    }
                }
            }
        }
    }
    candidates.into_iter().find(|path| is_clean_commit(path))
}

fn git_common_root() -> Option<PathBuf> {
    let manifest = PathBuf::from(std::env::var_os("CARGO_MANIFEST_DIR")?);
    let out = Command::new("git")
        .args(["rev-parse", "--path-format=absolute", "--git-common-dir"])
        .current_dir(manifest)
        .env("GIT_TERMINAL_PROMPT", "0")
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let git_dir = PathBuf::from(String::from_utf8_lossy(&out.stdout).trim());
    git_dir.parent().map(Path::to_path_buf)
}

fn is_clean_commit(folder: &Path) -> bool {
    if !folder.join("single/RubberBandSingle.cpp").is_file() {
        return false;
    }
    let head = Command::new("git")
        .args(["rev-parse", "--verify", "HEAD"])
        .current_dir(folder)
        .env("GIT_DIR", folder.join(".git"))
        .env("GIT_WORK_TREE", folder)
        .env("GIT_TERMINAL_PROMPT", "0")
        .env_remove("GIT_INDEX_FILE")
        .output();
    if !head.is_ok_and(|o| o.status.success() && String::from_utf8_lossy(&o.stdout).trim() == COMMIT) {
        return false;
    }
    let status = Command::new("git")
        .args(["status", "--porcelain"])
        .current_dir(folder)
        .env("GIT_DIR", folder.join(".git"))
        .env("GIT_WORK_TREE", folder)
        .env("GIT_TERMINAL_PROMPT", "0")
        .env_remove("GIT_INDEX_FILE")
        .output();
    status.is_ok_and(|o| o.status.success() && o.stdout.is_empty())
}

/// Whether git did this in the folder's own repository, and in no other one around it.
fn git(folder: &Path, words: &[&str]) -> bool {
    let mut git = Command::new("git");
    git.args(words).current_dir(folder).env("GIT_DIR", folder.join(".git")).env("GIT_WORK_TREE", folder);
    git.env("GIT_TERMINAL_PROMPT", "0").env_remove("GIT_INDEX_FILE");
    git.status().is_ok_and(|how| how.success())
}
