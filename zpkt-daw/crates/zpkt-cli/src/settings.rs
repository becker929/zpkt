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

/// Parses optional `data_dir` string from `rig.toml` content. Returns `None` on invalid TOML or non-string `data_dir`.
fn parse_data_dir_from_toml(text: &str) -> Option<Option<String>> {
    let table: toml::Table = text.parse().ok()?;
    match table.get("data_dir") {
        Some(dir) => Some(Some(dir.as_str()?.to_owned())),
        None => Some(None),
    }
}

/// Returns true if a `ZPKT_DAW_KEEP` value disables the plugin keeper.
fn is_keep_off(said: &str) -> bool {
    ["off", "0", "no", "false"].contains(&said.to_lowercase().as_str())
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
    let text = std::fs::read_to_string(file).ok()?;
    match parse_data_dir_from_toml(&text)? {
        Some(dir) => expanded(&dir, env),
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
    env("ZPKT_DAW_KEEP").is_some_and(|said| is_keep_off(&said))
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
        fn text(&mut self, max_len: usize) -> String {
            const ALPHABET: &[u8] = b"~/abc0123= \"'\n_data_dirOFFfalse";
            let len = self.range(max_len + 1);
            (0..len).map(|_| ALPHABET[self.range(ALPHABET.len())] as char).collect()
        }
    }

    #[test]
    fn fuzz_settings_pure_core() {
        let mut rng = Rng(0x7365_7474_696e_6773);
        let env_with_home = |name: &str| (name == "HOME").then(|| "/home/me".to_owned());
        let env_no_home = |_: &str| None;
        for _ in 0..1000 {
            let s = rng.text(48);
            let _ = parse_data_dir_from_toml(&s);
            let _ = is_keep_off(&s);
            let _ = expanded(&s, &env_with_home);
            if s.starts_with('~') {
                assert!(expanded(&s, &env_no_home).is_none());
            }
        }
    }
}
