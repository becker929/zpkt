//! The rig's settings, read as `zpkt.ableton_live.config` reads them: a variable of the environment (`ZPKT_DATA_DIR`),
//! else `~/.config/zpkt/rig.toml`, else a neutral default. Only what the daw needs is here.

use std::path::{Path, PathBuf};

use crate::{Error, Result};

const CONFIG_FILE: &str = "~/.config/zpkt/rig.toml";
const DEFAULT_ASK_DIR: &str = "~/Music/zpkt/ask";
const OLD_ASK_DIR: &str = "~/_agent_scratch/zpkt-app/ask";

/// Every key that the file may hold, with its default. The ones that nothing here reads only say that they are known.
const DEFAULTS: [(&str, &str); 31] = [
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
    ("ask_dir", DEFAULT_ASK_DIR),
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
    ("daw_chat_smart", ""),
    ("daw_chat_passes_on", "true"),
];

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
    /// The model for Smart & Slow (high effort) Claude Code tier, defaulting to "opus" when `daw_chat_claude` is set.
    pub daw_chat_smart: String,
    /// On the chat's page, a model that isn't sure passes the message to the next one.
    pub daw_chat_passes_on: bool,
}

// ---- pure core -------------------------------------------------------------------------------------------------------

fn non_empty_env(env: Env, name: &str) -> Option<String> {
    env(name).filter(|value| !value.is_empty())
}

/// Which config file path `load` should read.
pub fn config_path(env: Env) -> PathBuf {
    expanded(&non_empty_env(env, "ZPKT_RIG_CONFIG").unwrap_or_else(|| CONFIG_FILE.into()), env)
}

/// Parse TOML text into a table, tagging parse errors with `label`.
pub fn parse_toml(text: &str, label: &str) -> Result<toml::Table> {
    text.parse().map_err(|why| Error(format!("{label}: {why}")))
}

/// Keys in `held` that this version of zpkt does not recognize (excluding legacy `plans_dir`).
pub fn unknown_keys(held: &toml::Table) -> Vec<String> {
    held.keys().filter(|key| *key != "plans_dir" && !DEFAULTS.iter().any(|(known, _)| key == known)).cloned().collect()
}

/// Format a single TOML value into the string representation used by rig settings.
pub fn toml_value_to_string(value: &toml::Value) -> String {
    match value {
        toml::Value::String(text) => text.clone(),
        toml::Value::Boolean(yes) => yes.to_string(),
        toml::Value::Integer(number) => number.to_string(),
        toml::Value::Float(number) => number.to_string(),
        toml::Value::Array(names) => {
            names.iter().map(|name| name.as_str().unwrap_or_default()).collect::<Vec<_>>().join(" ")
        }
        other => format!("{other:?}"),
    }
}

/// Resolve a setting with precedence: non-empty `ZPKT_<KEY>` env var > TOML table > `DEFAULTS`.
pub fn resolve_value(held: &toml::Table, key: &str, env: Env) -> String {
    non_empty_env(env, &format!("ZPKT_{}", key.to_uppercase())).unwrap_or_else(|| match held.get(key) {
        Some(value) => toml_value_to_string(value),
        None => DEFAULTS.iter().find(|(known, _)| *known == key).map_or("", |(_, value)| value).to_owned(),
    })
}

/// Parse a boolean setting (`true`/`1`/`on` or `false`/`0`/`off`, case-insensitive).
pub fn parse_switch(key: &str, raw: &str) -> Result<bool> {
    match raw.trim().to_lowercase().as_str() {
        "true" | "1" | "on" => Ok(true),
        "false" | "0" | "off" => Ok(false),
        other => Err(Error(format!("{key} is true or false, not {other:?}"))),
    }
}

/// Parse a daily dollar budget: must be a finite, non-negative number.
pub fn parse_dollars(raw: &str) -> Result<f64> {
    let value: f64 = raw.trim().parse().map_err(|_| Error(format!("daw_chat_dollars is a number, not {raw:?}")))?;
    if !value.is_finite() || value < 0.0 {
        return Err(Error(format!("daw_chat_dollars is a finite non-negative number, not {raw:?}")));
    }
    Ok(if value == 0.0 { 0.0 } else { value })
}

/// Parse comma- or whitespace-separated edit kinds allowed to leave this machine.
pub fn parse_tells(raw: &str) -> Vec<String> {
    raw.replace(',', " ").to_lowercase().split_whitespace().map(str::to_owned).collect()
}

/// Choose between the configured `ask_dir` and the legacy fallback when `ask_dir` is still at its default.
pub fn resolve_ask_dir(
    raw: &str,
    default_path: PathBuf,
    old_path: PathBuf,
    old_exists: bool,
    default_exists: bool,
) -> PathBuf {
    if raw == DEFAULT_ASK_DIR && old_exists && !default_exists { old_path } else { default_path }
}

/// Pick the `.als` path from a pre-scanned list of project folders that contain `<name>.als`, else `sets_dir`.
pub fn choose_set_path(folders_with_file: &[PathBuf], sets_dir: &Path, name: &str) -> PathBuf {
    let file = format!("{name}.als");
    let mut sorted = folders_with_file.to_vec();
    sorted.sort();
    sorted.into_iter().next().unwrap_or_else(|| sets_dir.to_path_buf()).join(file)
}

/// `Path(text).expanduser()`, for the user's own `~`.
pub fn expanded(text: &str, env: Env) -> PathBuf {
    match (text.strip_prefix('~'), env("HOME")) {
        (Some(""), Some(home)) => home.into(),
        (Some(rest), Some(home)) if rest.starts_with('/') => PathBuf::from(home).join(&rest[1..]),
        _ => text.into(),
    }
}

// ---- effectful shell -------------------------------------------------------------------------------------------------

/// A variable of this process's environment.
pub fn env(name: &str) -> Option<String> {
    std::env::var(name).ok()
}

impl Rig {
    /// The settings as they are now, for this process.
    pub fn now() -> Result<Rig> {
        Rig::load(&env)
    }

    /// Build a `Rig` purely from an already-parsed TOML table, an environment lookup, and directory-existence flags.
    /// Returns the resolved `Rig` alongside any unrecognized keys in `held`.
    pub fn from_table(
        held: &toml::Table,
        env: Env,
        old_ask_exists: bool,
        ask_exists: bool,
    ) -> Result<(Rig, Vec<String>)> {
        let unknown = unknown_keys(held);
        let value = |key: &str| resolve_value(held, key, env);
        let path = |key: &str| expanded(&value(key), env);
        let maybe = |key: &str| Some(value(key)).filter(|text| !text.is_empty()).map(|text| expanded(&text, env));
        let ask_raw = value("ask_dir");
        let ask_dir =
            resolve_ask_dir(&ask_raw, expanded(&ask_raw, env), expanded(OLD_ASK_DIR, env), old_ask_exists, ask_exists);
        let daw_chat_claude = value("daw_chat_claude");
        let daw_chat_smart = {
            let explicit = value("daw_chat_smart");
            if !explicit.is_empty() {
                explicit
            } else if !daw_chat_claude.is_empty() {
                "opus".to_owned()
            } else {
                String::new()
            }
        };
        let rig = Rig {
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
            edit_model_shadow: parse_switch("edit_model_shadow", &value("edit_model_shadow"))?,
            daw_chat: parse_switch("daw_chat", &value("daw_chat"))?,
            daw_chat_rust: parse_switch("daw_chat_rust", &value("daw_chat_rust"))?,
            daw_chat_claude,
            daw_chat_smart,
            daw_chat_passes_on: parse_switch("daw_chat_passes_on", &value("daw_chat_passes_on"))?,
            daw_chat_key: path("daw_chat_key"),
            daw_chat_dollars: parse_dollars(&value("daw_chat_dollars"))?,
            daw_chat_program: value("daw_chat_program"),
            daw_chat_offline: maybe("daw_chat_offline"),
            daw_chat_tells: parse_tells(&value("daw_chat_tells")),
        };
        Ok((rig, unknown))
    }

    pub fn load(env: Env) -> Result<Rig> {
        let file = config_path(env);
        let held: toml::Table = if file.exists() {
            let text = std::fs::read_to_string(&file)?;
            parse_toml(&text, &file.display().to_string())?
        } else {
            toml::Table::new()
        };
        let ask_raw = resolve_value(&held, "ask_dir", env);
        let ask_exists = expanded(&ask_raw, env).is_dir();
        let old_ask_exists = expanded(OLD_ASK_DIR, env).is_dir();
        let (rig, unknown) = Rig::from_table(&held, env, old_ask_exists, ask_exists)?;
        for key in unknown {
            eprintln!("{}: this zpkt does not know {key}, and goes on without", file.display());
        }
        Ok(rig)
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
        let matching: Vec<PathBuf> = std::fs::read_dir(self.projects())
            .map(|found| {
                found
                    .flatten()
                    .map(|entry| entry.path())
                    .filter(|path| path.is_dir() && path.join(&file).is_file())
                    .collect()
            })
            .unwrap_or_default();
        choose_set_path(&matching, &self.sets_dir, name)
    }
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;

    use super::*;
    use crate::fuzz::Rng;

    fn map_env(pairs: &[(&str, &str)]) -> impl Fn(&str) -> Option<String> {
        let map: HashMap<String, String> = pairs.iter().map(|(k, v)| ((*k).to_owned(), (*v).to_owned())).collect();
        move |key: &str| map.get(key).cloned()
    }

    #[test]
    fn pure_from_table_resolves_precedence_and_unknown_keys() {
        let table = parse_toml(
            r#"
            live_app = "Custom Live"
            daw_chat = true
            daw_chat_dollars = 5.5
            daw_chat_tells = ["level", "pan"]
            plans_dir = "/ignored/legacy"
            bogus_key = 123
            "#,
            "test.toml",
        )
        .unwrap();
        let env = map_env(&[("HOME", "/Users/tester"), ("ZPKT_LIVE_APP", "Env Live")]);
        let (rig, unknown) = Rig::from_table(&table, &env, true, false).unwrap();
        assert_eq!(rig.live_app, "Env Live");
        assert!(rig.daw_chat);
        assert_eq!(rig.daw_chat_dollars, 5.5);
        assert_eq!(rig.daw_chat_tells, vec!["level", "pan"]);
        assert_eq!(rig.ask_dir, PathBuf::from("/Users/tester/_agent_scratch/zpkt-app/ask"));
        assert_eq!(unknown, vec!["bogus_key"]);
        assert_eq!(rig.daw_chat_smart, "");

        // daw_chat_claude set -> daw_chat_smart defaults to "opus"
        let t_claude = parse_toml("daw_chat_claude = \"sonnet\"\n", "claude.toml").unwrap();
        let (rig_c, _) = Rig::from_table(&t_claude, &env, false, false).unwrap();
        assert_eq!(rig_c.daw_chat_claude, "sonnet");
        assert_eq!(rig_c.daw_chat_smart, "opus");

        // Explicit daw_chat_smart overrides default
        let t_smart =
            parse_toml("daw_chat_claude = \"sonnet\"\ndaw_chat_smart = \"claude-opus-4-6\"\n", "smart.toml").unwrap();
        let (rig_s, _) = Rig::from_table(&t_smart, &env, false, false).unwrap();
        assert_eq!(rig_s.daw_chat_smart, "claude-opus-4-6");
    }

    #[test]
    fn parse_dollars_rejects_non_finite_and_negative() {
        for bad in ["NaN", "inf", "-inf", "Infinity", "-0.01", "-5", "abc", ""] {
            assert!(parse_dollars(bad).is_err(), "should reject {bad:?}");
        }
        assert_eq!(parse_dollars("-0.0").unwrap().to_bits(), 0.0f64.to_bits());
        assert_eq!(parse_dollars(" 2.5 ").unwrap(), 2.5);
    }

    #[test]
    fn fuzz_rig_pure_functions() {
        let mut rng = Rng::new(0x52_49_47_01);
        let empty_env = map_env(&[]);
        let home_env = map_env(&[("HOME", "/home/fuzz")]);

        for _ in 0..4_000 {
            let s = rng.string(10);

            // parse_toml: never panics on arbitrary text
            let _ = parse_toml(&s, "fuzz.toml");

            // parse_switch: never panics; only accepts canonical booleans
            if let Ok(b) = parse_switch("flag", &s) {
                let norm = s.trim().to_lowercase();
                if b {
                    assert!(matches!(norm.as_str(), "true" | "1" | "on"));
                } else {
                    assert!(matches!(norm.as_str(), "false" | "0" | "off"));
                }
            }

            // parse_dollars: any Ok value must be finite, non-negative, and not -0.0
            if let Ok(val) = parse_dollars(&s) {
                assert!(val.is_finite() && val >= 0.0);
                if val == 0.0 {
                    assert!(!val.is_sign_negative());
                }
            }

            // parse_tells: never panics; tokens are lowercase and contain no whitespace or commas
            let tells = parse_tells(&s);
            for token in &tells {
                assert!(!token.is_empty());
                assert!(!token.contains(','));
                assert!(!token.chars().any(char::is_whitespace));
            }

            // expanded: never panics with or without HOME
            let _ = expanded(&s, &empty_env);
            let exp = expanded(&s, &home_env);
            if s == "~" {
                assert_eq!(exp, PathBuf::from("/home/fuzz"));
            }

            // resolve_ask_dir: only falls back when raw == DEFAULT_ASK_DIR && old_exists && !default_exists
            let old_exists = rng.bool();
            let default_exists = rng.bool();
            let chosen = resolve_ask_dir(&s, PathBuf::from("/def"), PathBuf::from("/old"), old_exists, default_exists);
            if s == DEFAULT_ASK_DIR && old_exists && !default_exists {
                assert_eq!(chosen, PathBuf::from("/old"));
            } else {
                assert_eq!(chosen, PathBuf::from("/def"));
            }
        }

        // Fuzz choose_set_path & from_table with randomized tables
        for _ in 0..1_000 {
            let count = rng.usize(6);
            let folders: Vec<PathBuf> = (0..count).map(|_| PathBuf::from(rng.string(4))).collect();
            let name = rng.string(4);
            let picked = choose_set_path(&folders, Path::new("/sets"), &name);
            assert!(picked.to_string_lossy().ends_with(".als"));

            let mut table = toml::Table::new();
            let keys = ["live_app", "daw_chat", "daw_chat_dollars", "daw_chat_tells", "ask_dir", "plans_dir", "extra"];
            for _ in 0..rng.usize(6) {
                let key = (*rng.choose(&keys)).to_owned();
                let val = match rng.usize(5) {
                    0 => toml::Value::String(rng.string(5)),
                    1 => toml::Value::Boolean(rng.bool()),
                    2 => toml::Value::Integer(rng.next_u64() as i64),
                    3 => toml::Value::Float(rng.f64()),
                    _ => toml::Value::Array(vec![toml::Value::String(rng.string(3))]),
                };
                let _ = toml_value_to_string(&val);
                table.insert(key, val);
            }
            let _ = unknown_keys(&table);
            let _ = resolve_value(&table, rng.choose(&keys), &home_env);
            let _ = Rig::from_table(&table, &home_env, rng.bool(), rng.bool());
        }
    }
}
