//! The rig's settings, read as `zpkt.ableton_live.config` reads them: a variable of the environment (`ZPKT_DATA_DIR`),
//! else `~/.config/zpkt/rig.toml`, else a neutral default. Only what the daw needs is here.

use std::path::{Path, PathBuf};

use crate::{Error, Result};

const CONFIG_FILE: &str = "~/.config/zpkt/rig.toml";
/// Every key that the file may hold, with its default. The ones that nothing here reads only say that they are known.
const DEFAULTS: [(&str, &str); 30] = [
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
    ("daw_chat_rust", "false"),
    ("daw_chat_claude", ""),
    ("daw_chat_passes_on", "true"),
];
const OLD_ASK_DIR: &str = "~/_agent_scratch/zpkt-app/ask";

/// Reads a variable of the environment.
pub type Env<'a> = &'a dyn Fn(&str) -> Option<String>;

#[derive(Clone, Debug, PartialEq)]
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
    /// `zpkt daw chat` may go over the network.
    pub daw_chat: bool,
    /// The file that holds the OpenRouter key.
    pub daw_chat_key: PathBuf,
    /// What the chat may spend in a day.
    pub daw_chat_dollars: f64,
    /// Another `zpkt` that makes its edits and renders. "": this one.
    pub daw_chat_program: String,
    /// The small model that takes simple messages without internet.
    pub daw_chat_offline: Option<PathBuf>,
    /// The kinds of edits whose facts may leave this machine, too.
    pub daw_chat_tells: Vec<String>,
    /// `zpkt daw chat` is answered here, though a Python could be started.
    pub daw_chat_rust: bool,
    /// The model that Claude Code answers the chat with, such as "sonnet". "": it isn't asked.
    pub daw_chat_claude: String,
    /// On the chat's page, a model that isn't sure passes the message to the next one.
    pub daw_chat_passes_on: bool,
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
                Some(toml::Value::Float(number)) => number.to_string(),
                Some(toml::Value::Array(names)) => {
                    names.iter().map(|name| name.as_str().unwrap_or_default()).collect::<Vec<_>>().join(" ")
                }
                Some(other) => format!("{other:?}"),
                None => DEFAULTS.iter().find(|(known, _)| *known == key).map_or("", |(_, value)| value).to_owned(),
            })
        };
        let path = |key: &str| expanded(&value(key), env);
        let maybe = |key: &str| Some(value(key)).filter(|text| !text.is_empty()).map(|text| expanded(&text, env));
        let switch = |key: &str| match value(key).trim().to_lowercase().as_str() {
            "true" | "1" | "on" => Ok(true),
            "false" | "0" | "off" => Ok(false),
            other => Err(Error(format!("{key} is true or false, not {other:?}"))),
        };
        let dollars = value("daw_chat_dollars");
        let dollars =
            dollars.trim().parse().map_err(|_| Error(format!("daw_chat_dollars is a number, not {dollars:?}")))?;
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
            edit_model_shadow: switch("edit_model_shadow")?,
            daw_chat: switch("daw_chat")?,
            daw_chat_rust: switch("daw_chat_rust")?,
            daw_chat_claude: value("daw_chat_claude"),
            daw_chat_passes_on: switch("daw_chat_passes_on")?,
            daw_chat_key: path("daw_chat_key"),
            daw_chat_dollars: dollars,
            daw_chat_program: value("daw_chat_program"),
            daw_chat_offline: maybe("daw_chat_offline"),
            daw_chat_tells: value("daw_chat_tells")
                .replace(',', " ")
                .to_lowercase()
                .split_whitespace()
                .map(str::to_owned)
                .collect(),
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
