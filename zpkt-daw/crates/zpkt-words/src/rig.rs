//! The settings of this machine that the words need, read as `zpkt.ableton_live.config` reads them: the environment
//! over `rig.toml` over the defaults.

use std::path::{Path, PathBuf};

use crate::no::No;

#[derive(Clone, Debug, PartialEq)]
pub struct Rig {
    pub data_dir: PathBuf,
    pub ask_dir: PathBuf,
    pub edit_model: String,
    pub edit_model_prompt: String,
    pub edit_model_runner: String,
    pub edit_model_url: String,
    pub edit_model_shadow: bool,
}

type Env<'a> = &'a dyn Fn(&str) -> Option<String>;

fn env(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|value| !value.is_empty())
}

pub fn expanded(path: &str) -> PathBuf {
    let home = || std::env::var("HOME").unwrap_or_default();
    match path.strip_prefix("~/") {
        Some(rest) => Path::new(&home()).join(rest),
        None if path == "~" => home().into(),
        None => path.into(),
    }
}

pub fn rig() -> Result<Rig, No> {
    load(&env)
}

fn load(env: Env) -> Result<Rig, No> {
    let file = expanded(&env("ZPKT_RIG_CONFIG").unwrap_or_else(|| "~/.config/zpkt/rig.toml".into()));
    let table: toml::Table = if file.exists() {
        std::fs::read_to_string(&file)?.parse().map_err(|why| No::Form(format!("{}: {why}", file.display())))?
    } else {
        toml::Table::new()
    };
    let text = |key: &str, otherwise: &str| {
        let own = || {
            table.get(key).map(|value| match value {
                toml::Value::String(text) => text.clone(),
                toml::Value::Boolean(yes) => yes.to_string(),
                other => format!("{other:?}"),
            })
        };
        env(&format!("ZPKT_{}", key.to_uppercase())).or_else(own).unwrap_or_else(|| otherwise.to_owned())
    };
    let mut ask_dir = text("ask_dir", "~/Music/zpkt/ask");
    let older = "~/_agent_scratch/zpkt-app/ask"; // where an older checkout kept it
    if ask_dir == "~/Music/zpkt/ask" && expanded(older).is_dir() && !expanded(&ask_dir).is_dir() {
        ask_dir = older.into();
    }
    let shadow = text("edit_model_shadow", "false");
    let edit_model_shadow = match shadow.trim().to_lowercase().as_str() {
        "1" | "true" | "on" => true,
        "0" | "false" | "off" => false,
        _ => {
            let why = format!("edit_model_shadow is true or false, not {}", crate::py::repr(&shadow));
            return Err(No::Form(why));
        }
    };
    Ok(Rig {
        data_dir: expanded(&text("data_dir", "~/Music/zpkt/data")),
        ask_dir: expanded(&ask_dir),
        edit_model: text("edit_model", ""),
        edit_model_prompt: text("edit_model_prompt", ""),
        edit_model_runner: text("edit_model_runner", "llama-completion"),
        edit_model_url: text("edit_model_url", ""),
        edit_model_shadow,
    })
}

/// The folder of zpkt daw's own files.
pub fn home() -> PathBuf {
    rig().map_or_else(|_| expanded("~/Music/zpkt/data"), |rig| rig.data_dir).join("daw")
}
