//! Shared ZPKT ontology and global/per-song alias registry for `/daw/chat`.
//!
//! Aliases let a person use their own shorthand (`"tsss"` → `"Hat Offbeat"`, `"checkpoint"` → `"snapshot"`)
//! transparently across deterministic commands and every LLM tier (LFM3, DeepSeek, Claude, Smart & Slow).
//!
//! - Global aliases live in `<data_dir>/daw/aliases.json`.
//! - Per-song aliases live in `<song_dir>/aliases.json` and override global aliases on conflict.
//! - Alias management commands (`alias`, `global alias`, `call`, `unalias`, `show aliases`, `ontology`)
//!   execute deterministically in `zpkt` with zero LLM calls and `$0.00` cost.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde_json::{Value, json};
use zpkt_base::rig::Rig;
use zpkt_words::{files, rx};

use crate::Wrong;

const ALIASES_FILE: &str = "aliases.json";
const MAX_ALIAS_LEN: usize = 80;
const MAX_TARGET_LEN: usize = 160;

/// Canonical ZPKT ontology terms shared across the UI, chat commands, and models.
const ONTOLOGY: [(&str, &str); 9] = [
    ("Piece", "Top-level project file"),
    ("Timeline", "Tracks-and-clips arrangement view"),
    ("Bus", "Summing/group channel, e.g. Drums Bus, Hats Bus"),
    ("Track", "Single audio/MIDI lane, <Role> <Modifier>"),
    ("Clip", "Region on a track"),
    ("Section", "Named time span, e.g. Intro, Drop"),
    ("Take", "One A/B candidate inside a turn"),
    ("Snapshot", "Saved restore point of the whole piece"),
    ("Reference", "External audio track for comparison"),
];

/// Returns the canonical ZPKT ontology table as JSON entries.
pub fn ontology_entries() -> Vec<Value> {
    ONTOLOGY.iter().map(|(term, meaning)| json!({"term": term, "meaning": meaning})).collect()
}

/// Scope for an alias entry.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Scope {
    Song,
    Global,
}

impl Scope {
    pub fn parse(raw: &str) -> Option<Scope> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "song" => Some(Scope::Song),
            "global" => Some(Scope::Global),
            _ => None,
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            Scope::Song => "song",
            Scope::Global => "global",
        }
    }
}

/// Deterministic chat command parsed from user text.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum AliasCommand {
    Set { scope: Scope, alias: String, target: String },
    Remove { scope: Option<Scope>, alias: String },
    List,
}

/// Path to the global alias registry (`<data_dir>/daw/aliases.json`).
pub fn global_path(rig: &Rig) -> PathBuf {
    rig.home().join(ALIASES_FILE)
}

/// Path to a song's alias registry (`<song_dir>/aliases.json`).
pub fn song_path(song_dir: &Path) -> PathBuf {
    song_dir.join(ALIASES_FILE)
}

/// Loads an alias map from JSON, returning an empty map if the file does not exist or is invalid.
pub fn load_map(file: &Path) -> BTreeMap<String, String> {
    let Ok(raw) = std::fs::read_to_string(file) else {
        return BTreeMap::new();
    };
    let Ok(parsed) = serde_json::from_str::<BTreeMap<String, String>>(&raw) else {
        return BTreeMap::new();
    };
    let mut out = BTreeMap::new();
    for (k, v) in parsed {
        let (k, v) = (k.trim().to_owned(), v.trim().to_owned());
        if !k.is_empty() && !v.is_empty() {
            out.insert(k, v);
        }
    }
    out
}

/// Persists an alias map atomically via temp file + rename.
pub fn save_map(file: &Path, map: &BTreeMap<String, String>) -> Result<(), Wrong> {
    if let Some(parent) = file.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let text = serde_json::to_string_pretty(map).map_err(|why| Wrong::new(why.to_string()))? + "\n";
    files::put(file, &text)?;
    Ok(())
}

/// Loads global aliases for `rig`.
pub fn load_global(rig: &Rig) -> BTreeMap<String, String> {
    load_map(&global_path(rig))
}

/// Loads per-song aliases for `song_dir`.
pub fn load_song(song_dir: &Path) -> BTreeMap<String, String> {
    load_map(&song_path(song_dir))
}

/// Merges global and song aliases; song aliases override global aliases (case-insensitively).
pub fn effective_aliases(
    global: &BTreeMap<String, String>,
    song: &BTreeMap<String, String>,
) -> BTreeMap<String, String> {
    let mut out = global.clone();
    for (k, v) in song {
        let lower = k.to_lowercase();
        out.retain(|existing, _| existing.to_lowercase() != lower);
        out.insert(k.clone(), v.clone());
    }
    out
}

/// Loads the merged effective aliases for `(rig, song_dir)`.
pub fn load_effective(rig: &Rig, song_dir: &Path) -> BTreeMap<String, String> {
    effective_aliases(&load_global(rig), &load_song(song_dir))
}

/// Inserts or updates an alias in `map` (deduplicating case-insensitively).
pub fn insert_alias(map: &mut BTreeMap<String, String>, alias: &str, target: &str) -> Result<(String, String), Wrong> {
    let alias = alias.trim();
    let target = target.trim();
    if alias.is_empty() {
        return Err(Wrong::new("alias cannot be empty"));
    }
    if target.is_empty() {
        return Err(Wrong::new("alias target cannot be empty"));
    }
    if alias.chars().count() > MAX_ALIAS_LEN {
        return Err(Wrong::new(format!("alias is too long (max {MAX_ALIAS_LEN} characters)")));
    }
    if target.chars().count() > MAX_TARGET_LEN {
        return Err(Wrong::new(format!("alias target is too long (max {MAX_TARGET_LEN} characters)")));
    }
    let lower = alias.to_lowercase();
    map.retain(|existing, _| existing.to_lowercase() != lower);
    map.insert(alias.to_owned(), target.to_owned());
    Ok((alias.to_owned(), target.to_owned()))
}

/// Removes an alias from `map` (case-insensitively). Returns the removed canonical key if present.
pub fn delete_alias(map: &mut BTreeMap<String, String>, alias: &str) -> Option<String> {
    let lower = alias.trim().to_lowercase();
    if lower.is_empty() {
        return None;
    }
    let key = map.keys().find(|existing| existing.to_lowercase() == lower)?.clone();
    map.remove(&key);
    Some(key)
}

/// Saves an alias in the given scope and returns the updated `(global, song, effective)` maps.
pub fn set_scoped(
    rig: &Rig,
    song_dir: Option<&Path>,
    scope: Scope,
    alias: &str,
    target: &str,
) -> Result<(String, String), Wrong> {
    let path = match scope {
        Scope::Global => {
            files::folder(&rig.home())?;
            global_path(rig)
        }
        Scope::Song => song_path(song_dir.ok_or_else(|| Wrong::new("no song is open for a song alias"))?),
    };
    let mut map = load_map(&path);
    let saved = insert_alias(&mut map, alias, target)?;
    save_map(&path, &map)?;
    Ok(saved)
}

/// Removes an alias from the given scope. Returns the removed key if it existed.
pub fn remove_scoped(rig: &Rig, song_dir: Option<&Path>, scope: Scope, alias: &str) -> Result<Option<String>, Wrong> {
    let path = match scope {
        Scope::Global => global_path(rig),
        Scope::Song => song_path(song_dir.ok_or_else(|| Wrong::new("no song is open for a song alias"))?),
    };
    let mut map = load_map(&path);
    let removed = delete_alias(&mut map, alias);
    if removed.is_some() {
        save_map(&path, &map)?;
    }
    Ok(removed)
}

/// Builds the full `/daw/chat/aliases` JSON payload.
pub fn payload(rig: &Rig, song_dir: Option<&Path>) -> Value {
    let global = load_global(rig);
    let song = song_dir.map(load_song).unwrap_or_default();
    let effective = effective_aliases(&global, &song);
    json!({
        "ontology": ontology_entries(),
        "global": global,
        "song": song,
        "effective": effective,
    })
}

// ---- pure expansion & command parsing --------------------------------------------------------------------------------

fn is_word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// Matches `needle` case-insensitively at the start of `haystack`, returning the matched byte length in `haystack`.
fn prefix_match_ci(haystack: &str, needle: &str) -> Option<usize> {
    let mut h_chars = haystack.char_indices();
    for nc in needle.chars() {
        let (_, hc) = h_chars.next()?;
        if hc.to_lowercase().ne(nc.to_lowercase()) {
            return None;
        }
    }
    let end = h_chars.next().map_or(haystack.len(), |(idx, _)| idx);
    Some(end)
}

/// Expands registered aliases in `text` (case-insensitive whole-word/phrase, longest alias first).
///
/// Leaves alias management commands untouched so quoted alias definitions are never corrupted.
pub fn expand_aliases(text: &str, aliases: &BTreeMap<String, String>) -> String {
    if aliases.is_empty() || text.is_empty() || parse_command(text).is_some() {
        return text.to_owned();
    }
    let mut ordered: Vec<(&str, &str)> =
        aliases.iter().map(|(k, v)| (k.trim(), v.trim())).filter(|(k, v)| !k.is_empty() && !v.is_empty()).collect();
    ordered.sort_by(|(a, _), (b, _)| b.chars().count().cmp(&a.chars().count()).then_with(|| a.cmp(b)));

    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    let mut prev_char: Option<char> = None;
    while i < text.len() {
        let rest = &text[i..];
        let mut matched: Option<(usize, &str)> = None;
        for &(alias, target) in &ordered {
            let starts_word = alias.chars().next().is_some_and(is_word_char);
            if starts_word && prev_char.is_some_and(is_word_char) {
                continue;
            }
            let Some(len) = prefix_match_ci(rest, alias) else {
                continue;
            };
            let ends_word = alias.chars().last().is_some_and(is_word_char);
            let next_char = rest[len..].chars().next();
            if ends_word && next_char.is_some_and(is_word_char) {
                continue;
            }
            matched = Some((len, target));
            break;
        }
        if let Some((len, target)) = matched {
            out.push_str(target);
            prev_char = rest[..len].chars().last();
            i += len;
        } else if let Some(ch) = rest.chars().next() {
            out.push(ch);
            prev_char = Some(ch);
            i += ch.len_utf8();
        } else {
            break;
        }
    }
    out
}

fn unquote(raw: &str) -> String {
    let trimmed = raw.trim().trim_end_matches(['.', '!']).trim();
    if trimmed.len() >= 2
        && ((trimmed.starts_with('\'') && trimmed.ends_with('\''))
            || (trimmed.starts_with('"') && trimmed.ends_with('"')))
    {
        trimmed[1..trimmed.len() - 1].trim().to_owned()
    } else {
        trimmed.to_owned()
    }
}

/// Parses two quoted arguments in `"call '<target>' '<alias>'"` (also accepting `"..."` and optional `"as"`).
fn parse_call_args(raw: &str) -> Option<(String, String)> {
    let s = raw.trim().trim_end_matches(['.', '!']).trim();
    let (first, after) = take_quoted(s)?;
    let after = after.trim_start();
    let after = after
        .strip_prefix("as ")
        .or_else(|| after.strip_prefix("AS "))
        .or_else(|| after.strip_prefix("As "))
        .map_or(after, str::trim_start);
    let (second, rest) = take_quoted(after)?;
    if !rest.trim().is_empty() || first.is_empty() || second.is_empty() {
        return None;
    }
    Some((first, second))
}

fn take_quoted(s: &str) -> Option<(String, &str)> {
    let mut chars = s.chars();
    let quote = chars.next()?;
    if quote != '\'' && quote != '"' {
        return None;
    }
    let rest = chars.as_str();
    let close = rest.find(quote)?;
    let inside = rest[..close].trim().to_owned();
    Some((inside, &rest[close + quote.len_utf8()..]))
}

/// Parses a deterministic alias/ontology chat command, or returns `None` for normal chat messages.
pub fn parse_command(text: &str) -> Option<AliasCommand> {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return None;
    }
    let bare = trimmed.trim_end_matches(['.', '!', '?']).trim();

    // 1. Show / list aliases or ontology
    if rx!(r"(?i)\A(?:(?:show|list)\s+(?:all\s+)?aliases|aliases|(?:show|list|zpkt)\s+ontology|ontology)\z").has(bare) {
        return Some(AliasCommand::List);
    }

    // 2. Remove / unalias
    if let Some(m) = rx!(r"(?i)\Aglobal\s+(?:unalias|(?:remove|delete)\s+alias)\s+(.+)\z").find(trimmed) {
        let alias = unquote(m.at(1));
        return (!alias.is_empty()).then_some(AliasCommand::Remove { scope: Some(Scope::Global), alias });
    }
    if let Some(m) = rx!(r"(?i)\A(?:remove|delete)\s+global\s+alias\s+(.+)\z").find(trimmed) {
        let alias = unquote(m.at(1));
        return (!alias.is_empty()).then_some(AliasCommand::Remove { scope: Some(Scope::Global), alias });
    }
    if let Some(m) = rx!(r"(?i)\A(?:unalias|(?:remove|delete)\s+alias)\s+(.+)\z").find(trimmed) {
        let alias = unquote(m.at(1));
        return (!alias.is_empty()).then_some(AliasCommand::Remove { scope: None, alias });
    }

    // 3. Global alias: `global alias 'checkpoint' = 'snapshot'` (or `alias global ...`)
    if let Some(m) = rx!(r"(?i)\A(?:global\s+alias|alias\s+global)\s+(.+?)\s*=\s*(.+)\z").find(trimmed) {
        let alias = unquote(m.at(1));
        let target = unquote(m.at(2));
        return (!alias.is_empty() && !target.is_empty()).then_some(AliasCommand::Set {
            scope: Scope::Global,
            alias,
            target,
        });
    }

    // 4. Song alias: `alias 'tsss' = 'Offbeat hat'` / `alias tsss = Offbeat hat`
    if let Some(m) = rx!(r"(?i)\Aalias\s+(.+?)\s*=\s*(.+)\z").find(trimmed) {
        let alias = unquote(m.at(1));
        let target = unquote(m.at(2));
        return (!alias.is_empty() && !target.is_empty()).then_some(AliasCommand::Set {
            scope: Scope::Song,
            alias,
            target,
        });
    }

    // 5. `call '<target>' '<alias>'` / `global call '<target>' '<alias>'`
    if let Some(m) = rx!(r"(?i)\Aglobal\s+call\s+(.+)\z").find(trimmed)
        && let Some((target, alias)) = parse_call_args(m.at(1))
    {
        return Some(AliasCommand::Set { scope: Scope::Global, alias, target });
    }
    if let Some(m) = rx!(r"(?i)\Acall\s+(.+)\z").find(trimmed)
        && let Some((target, alias)) = parse_call_args(m.at(1))
    {
        return Some(AliasCommand::Set { scope: Scope::Song, alias, target });
    }

    None
}

/// Executes a parsed alias/ontology command and returns a plain-English confirmation.
pub fn run_command(rig: &Rig, song_dir: &Path, cmd: AliasCommand) -> Result<String, Wrong> {
    match cmd {
        AliasCommand::Set { scope, alias, target } => {
            let (alias, target) = set_scoped(rig, Some(song_dir), scope, &alias, &target)?;
            Ok(format!("Saved {} alias \"{alias}\" → \"{target}\".", scope.label()))
        }
        AliasCommand::Remove { scope: Some(scope), alias } => {
            if let Some(removed) = remove_scoped(rig, Some(song_dir), scope, &alias)? {
                Ok(format!("Removed {} alias \"{removed}\".", scope.label()))
            } else {
                Ok(format!("No {} alias \"{alias}\" is registered.", scope.label()))
            }
        }
        AliasCommand::Remove { scope: None, alias } => {
            if let Some(removed) = remove_scoped(rig, Some(song_dir), Scope::Song, &alias)? {
                Ok(format!("Removed song alias \"{removed}\"."))
            } else if let Some(removed) = remove_scoped(rig, Some(song_dir), Scope::Global, &alias)? {
                Ok(format!("Removed global alias \"{removed}\"."))
            } else {
                Ok(format!("No alias \"{alias}\" is registered."))
            }
        }
        AliasCommand::List => {
            let song = load_song(song_dir);
            let global = load_global(rig);
            Ok(format_summary(&song, &global))
        }
    }
}

fn format_summary(song: &BTreeMap<String, String>, global: &BTreeMap<String, String>) -> String {
    let mut lines = Vec::new();
    if song.is_empty() {
        lines.push("Song aliases: none.".to_owned());
    } else {
        let items: Vec<String> = song.iter().map(|(k, v)| format!("{k} → {v}")).collect();
        lines.push(format!("Song aliases: {}.", items.join(", ")));
    }
    if global.is_empty() {
        lines.push("Global aliases: none.".to_owned());
    } else {
        let items: Vec<String> = global.iter().map(|(k, v)| format!("{k} → {v}")).collect();
        lines.push(format!("Global aliases: {}.", items.join(", ")));
    }
    let terms: Vec<String> = ONTOLOGY.iter().map(|(term, meaning)| format!("{term} ({meaning})")).collect();
    lines.push(format!("ZPKT ontology: {}.", terms.join("; ")));
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ontology_contains_all_canonical_terms() {
        let entries = ontology_entries();
        let terms: Vec<&str> = entries.iter().filter_map(|v| v["term"].as_str()).collect();
        assert_eq!(
            terms,
            vec!["Piece", "Timeline", "Bus", "Track", "Clip", "Section", "Take", "Snapshot", "Reference"]
        );
        for entry in &entries {
            assert!(entry["meaning"].as_str().is_some_and(|m| !m.is_empty()));
        }
    }

    #[test]
    fn parse_command_handles_all_supported_forms() {
        assert_eq!(
            parse_command("alias 'tsss' = 'Offbeat hat'"),
            Some(AliasCommand::Set { scope: Scope::Song, alias: "tsss".into(), target: "Offbeat hat".into() })
        );
        assert_eq!(
            parse_command("alias tsss = Offbeat hat"),
            Some(AliasCommand::Set { scope: Scope::Song, alias: "tsss".into(), target: "Offbeat hat".into() })
        );
        assert_eq!(
            parse_command("call 'Offbeat hat' 'tsss'"),
            Some(AliasCommand::Set { scope: Scope::Song, alias: "tsss".into(), target: "Offbeat hat".into() })
        );
        assert_eq!(
            parse_command("global alias 'checkpoint' = 'snapshot'"),
            Some(AliasCommand::Set { scope: Scope::Global, alias: "checkpoint".into(), target: "snapshot".into() })
        );
        assert_eq!(parse_command("unalias 'tsss'"), Some(AliasCommand::Remove { scope: None, alias: "tsss".into() }));
        assert_eq!(
            parse_command("remove alias 'tsss'"),
            Some(AliasCommand::Remove { scope: None, alias: "tsss".into() })
        );
        assert_eq!(
            parse_command("remove global alias 'checkpoint'"),
            Some(AliasCommand::Remove { scope: Some(Scope::Global), alias: "checkpoint".into() })
        );
        for cmd in ["show aliases", "list aliases", "ontology", "show ontology"] {
            assert_eq!(parse_command(cmd), Some(AliasCommand::List), "failed for {cmd:?}");
        }
        for normal in ["lower tsss 3 dB", "call me maybe", "cut bars 9 to 12", "mute hats"] {
            assert_eq!(parse_command(normal), None, "unexpected match for {normal:?}");
        }
    }

    #[test]
    fn expand_aliases_is_case_insensitive_whole_word_and_longest_first() {
        let mut aliases = BTreeMap::new();
        aliases.insert("tsss".into(), "Hat Offbeat".into());
        aliases.insert("big tsss".into(), "Open Hat".into());
        aliases.insert("hat".into(), "Hat Bus".into());

        // Longest phrase wins ("big tsss" before "tsss"), single pass avoids re-expanding "Hat" inside "Hat Offbeat"
        assert_eq!(
            expand_aliases("lower BIG TSSS by 2 dB and mute Tsss", &aliases),
            "lower Open Hat by 2 dB and mute Hat Offbeat"
        );
        // Word boundaries prevent partial matches
        assert_eq!(expand_aliases("tsssss and hatbox stay untouched", &aliases), "tsssss and hatbox stay untouched");
        // Alias management commands are never corrupted
        assert_eq!(expand_aliases("alias 'tsss' = 'Hat Offbeat'", &aliases), "alias 'tsss' = 'Hat Offbeat'");
        assert_eq!(expand_aliases("unalias 'tsss'", &aliases), "unalias 'tsss'");
    }

    #[test]
    fn effective_aliases_song_overrides_global_case_insensitively() {
        let global = BTreeMap::from([("tsss".into(), "Global Hat".into()), ("checkpoint".into(), "snapshot".into())]);
        let song = BTreeMap::from([("TSSS".into(), "Song Hat Offbeat".into())]);
        let eff = effective_aliases(&global, &song);
        assert_eq!(eff.len(), 2);
        assert_eq!(eff.get("checkpoint").map(String::as_str), Some("snapshot"));
        assert_eq!(eff.get("TSSS").map(String::as_str), Some("Song Hat Offbeat"));
        assert!(!eff.contains_key("tsss"));
    }

    #[test]
    fn persistence_round_trip_is_atomic_and_clean() {
        let dir = std::env::temp_dir().join(format!("zpkt-ontology-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let file = dir.join("aliases.json");
        let mut map = BTreeMap::new();
        insert_alias(&mut map, "tsss", "Hat Offbeat").unwrap();
        insert_alias(&mut map, "TSSS", "Hat 2").unwrap(); // case-insensitive update
        assert_eq!(map.len(), 1);
        save_map(&file, &map).unwrap();
        let loaded = load_map(&file);
        assert_eq!(loaded, map);
        assert_eq!(delete_alias(&mut map, "tsss"), Some("TSSS".into()));
        save_map(&file, &map).unwrap();
        assert!(load_map(&file).is_empty());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
