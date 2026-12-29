//! The rig's settings, read as `zpkt.ableton_live.config` reads them: a variable of the environment (`ZPKT_DATA_DIR`),
//! else `~/.config/zpkt/rig.toml`, else a neutral default. Only what the daw needs is here.

use std::path::{Path, PathBuf};

use crate::{Error, Result};

const CONFIG_FILE: &str = "~/.config/zpkt/rig.toml";
/// Every key that the file may hold, with its default. The ones that nothing here reads only say that they are known.
const DEFAULTS: [(&str, &str); 27] = [
    ("live_app", "Ableton Live 12 Suite"),
    ("live_port", "16619"),
    ("sets_dir", "~/Music/zpkt/sets"),
    ("projects_dir", ""),
    ("data_dir", "~/Music/zpkt/data"),
    ("renders_dir", "~/Music/zpkt/renders"),
    ("set_prefixes", "zpkt_"),
    ("live_prefs_dir", ""),
    ("library_dir", "~/Music/zpkt/library"),
    ("records_file", ""),
    ("mixdesk_dir", ""),
    ("arranger_dir", "~/Music/zpkt/arranger"),
    ("ask_dir", "~/Music/zpkt/ask"),
    ("abilities_dir", ""),
    ("scratch_dir", "~/_agent_scratch"),
    ("app_live", "true"),
    ("edit_model", ""),
    ("edit_model_prompt", ""),
    ("edit_model_runner", "llama-completion"),
    ("edit_model_url", ""),
    ("edit_model_shadow", "false"),
    ("daw_chat", "false"),
    ("daw_chat_key", "~/openrouter.txt"),
    ("daw_chat_dollars", "2.0"),
    ("daw_chat_program", ""),
    ("daw_chat_offline", ""),
    ("daw_chat_tells", ""),
];
const OLD_ASK_DIR: &str = "~/_agent_scratch/zpkt-app/ask";

/// Reads a variable of the environment.
pub type Env<'a> = &'a dyn Fn(&str) -> Option<String>;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Rig {
    pub live_app: String,
    pub sets_dir: PathBuf,
    pub projects_dir: Option<PathBuf>,
    pub data_dir: PathBuf,
    pub ask_dir: PathBuf,
    pub live_prefs_dir: Option<PathBuf>,
    pub edit_model: String,
    pub edit_model_prompt: String,
    pub edit_model_runner: String,
    pub edit_model_url: String,
    pub edit_model_shadow: bool,
}

/// A variable of this process's environment.
pub fn env(name: &str) -> Option<String> {
    std::env::var(name).ok()
}

impl Rig {
    /// The settings as they are now, for this process.
    pub fn now() -> Result<Rig> {
        Rig::load(&env)
    }

    pub fn load(env: Env) -> Result<Rig> {
        let said = |name: &str| env(name).filter(|value| !value.is_empty());
        let file = expanded(&said("ZPKT_RIG_CONFIG").unwrap_or_else(|| CONFIG_FILE.into()), env);
        let held: toml::Table = if file.exists() {
            let text = std::fs::read_to_string(&file)?;
            text.parse().map_err(|why| Error(format!("{}: {why}", file.display())))?
        } else {
            toml::Table::new()
        };
        for key in held.keys().filter(|key| *key != "plans_dir" && !DEFAULTS.iter().any(|(known, _)| key == known)) {
            eprintln!("{}: this zpkt does not know {key}, and goes on without", file.display());
        }
        let value = |key: &str| -> String {
            said(&format!("ZPKT_{}", key.to_uppercase())).unwrap_or_else(|| match held.get(key) {
                Some(toml::Value::String(text)) => text.clone(),
                Some(toml::Value::Boolean(yes)) => yes.to_string(),
                Some(toml::Value::Integer(number)) => number.to_string(),
                Some(other) => format!("{other:?}"),
                None => DEFAULTS.iter().find(|(known, _)| *known == key).map_or("", |(_, value)| value).to_owned(),
            })
        };
        let path = |key: &str| expanded(&value(key), env);
        let maybe = |key: &str| Some(value(key)).filter(|text| !text.is_empty()).map(|text| expanded(&text, env));
        let shadow = value("edit_model_shadow").trim().to_lowercase();
        let mut ask_dir = path("ask_dir");
        let old = expanded(OLD_ASK_DIR, env);
        if value("ask_dir") == "~/Music/zpkt/ask" && old.is_dir() && !ask_dir.is_dir() {
            ask_dir = old; // not set anywhere: an old folder that exists still wins
        }
        Ok(Rig {
            live_app: value("live_app"),
            sets_dir: path("sets_dir"),
            projects_dir: maybe("projects_dir"),
            data_dir: path("data_dir"),
            ask_dir,
            live_prefs_dir: maybe("live_prefs_dir"),
            edit_model: value("edit_model"),
            edit_model_prompt: value("edit_model_prompt"),
            edit_model_runner: value("edit_model_runner"),
            edit_model_url: value("edit_model_url"),
            edit_model_shadow: match shadow.as_str() {
                "true" | "1" | "on" => true,
                "false" | "0" | "off" => false,
                _ => return Err(Error(format!("edit_model_shadow is true or false, not {shadow:?}"))),
            },
        })
    }

    /// Where zpkt daw keeps what is not a project's (`runs.home()`).
    pub fn home(&self) -> PathBuf {
        self.data_dir.join("daw")
    }

    /// The folder of the projects: one Live project folder per record.
    pub fn projects(&self) -> PathBuf {
        self.projects_dir.clone().unwrap_or_else(|| self.sets_dir.parent().unwrap_or(Path::new("/")).join("projects"))
    }

    /// The .als of a set named `name`: in the project that holds it, else in `sets_dir`.
    pub fn set_path(&self, name: &str) -> PathBuf {
        let file = format!("{name}.als");
        let mut folders: Vec<PathBuf> = std::fs::read_dir(self.projects())
            .map(|found| found.flatten().map(|entry| entry.path()).filter(|path| path.is_dir()).collect())
            .unwrap_or_default();
        folders.sort();
        let home = folders.into_iter().find(|folder| folder.join(&file).is_file());
        home.unwrap_or_else(|| self.sets_dir.clone()).join(file)
    }
}

/// `Path(text).expanduser()`, for the user's own `~`.
pub fn expanded(text: &str, env: Env) -> PathBuf {
    match (text.strip_prefix('~'), env("HOME")) {
        (Some(""), Some(home)) => home.into(),
        (Some(rest), Some(home)) if rest.starts_with('/') => PathBuf::from(home).join(&rest[1..]),
        _ => text.into(),
    }
}
