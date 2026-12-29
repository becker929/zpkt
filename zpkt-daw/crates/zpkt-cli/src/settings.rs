//! The few settings that say where the process that keeps the plug-ins open listens.
//!
//! They are read as `zpkt.ableton_live.config` reads them. Where that can't be done here, the answer is None: Python
//! then reads them itself, and says what is wrong with them.

use std::path::PathBuf;

const DATA_DIR: &str = "~/Music/zpkt/data";
const CONFIG_FILE: &str = "~/.config/zpkt/rig.toml";

/// Reads a variable of the environment. One that is empty counts as not set.
pub type Env<'a> = &'a dyn Fn(&str) -> Option<String>;

pub fn env(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|value| !value.is_empty())
}

/// The rig's `data_dir`: from the environment, else from `rig.toml`, else the default.
pub fn data_dir(env: Env) -> Option<PathBuf> {
    if let Some(dir) = env("ZPKT_DATA_DIR") {
        return expanded(&dir, env);
    }
    let file = expanded(&env("ZPKT_RIG_CONFIG").unwrap_or_else(|| CONFIG_FILE.into()), env)?;
    if !file.exists() {
        return expanded(DATA_DIR, env);
    }
    let table: toml::Table = std::fs::read_to_string(file).ok()?.parse().ok()?;
    match table.get("data_dir") {
        Some(dir) => expanded(dir.as_str()?, env),
        None => expanded(DATA_DIR, env),
    }
}

/// The folder for temporary files, as Python's `tempfile` finds it.
pub fn temp_dir(env: Env) -> PathBuf {
    let named = ["TMPDIR", "TEMP", "TMP"].iter().filter_map(|name| env(name)).map(PathBuf::from);
    named.into_iter().find(|dir| dir.is_dir()).unwrap_or_else(|| "/tmp".into())
}

/// Is the process that keeps the plug-ins switched off?
pub fn off(env: Env) -> bool {
    env("ZPKT_DAW_KEEP").is_some_and(|said| ["off", "0", "no", "false"].contains(&said.to_lowercase().as_str()))
}

fn expanded(path: &str, env: Env) -> Option<PathBuf> {
    match path.strip_prefix('~') {
        None => Some(path.into()),
        Some("") => env("HOME").map(PathBuf::from),
        Some(rest) => Some(PathBuf::from(env("HOME")?).join(rest.strip_prefix('/')?)), // not "~somebody"
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn found(set: &[(&str, &str)]) -> Option<PathBuf> {
        let value = |name: &str| set.iter().find(|(key, _)| *key == name).map(|(_, value)| (*value).to_owned());
        data_dir(&value)
    }

    #[test]
    fn the_data_folder_is_the_one_python_finds() {
        let toml = std::env::temp_dir().join(format!("zpkt-settings-{}.toml", std::process::id()));
        let rig = toml.to_str().unwrap();
        let home = ("HOME", "/home/me");
        assert_eq!(found(&[home]), Some("/home/me/Music/zpkt/data".into()));
        std::fs::write(&toml, "live_port = 1\ndata_dir = \"~/songs\"\n").unwrap();
        assert_eq!(found(&[home, ("ZPKT_RIG_CONFIG", rig)]), Some("/home/me/songs".into()));
        assert_eq!(found(&[("ZPKT_RIG_CONFIG", rig), ("ZPKT_DATA_DIR", "/fast")]), Some("/fast".into()));
        for wrong in ["data_dir = 3", "data_dir = \"~somebody/songs\"", "no toml"] {
            std::fs::write(&toml, wrong).unwrap();
            assert_eq!(found(&[home, ("ZPKT_RIG_CONFIG", rig)]), None, "{wrong}");
        }
        std::fs::write(&toml, "live_port = 1\n").unwrap();
        assert_eq!(found(&[home, ("ZPKT_RIG_CONFIG", rig)]), Some("/home/me/Music/zpkt/data".into()));
        std::fs::remove_file(toml).unwrap();
    }
}
