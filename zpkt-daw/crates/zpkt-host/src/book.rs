//! What was learned of each plug-in as it is set (`plugins.json`): how fast it is, how soon it forgets, whether a copy
//! of it sounds like it. Today's Python reads and writes the same file.

use std::collections::BTreeMap;
use std::path::Path;

use zpkt_base::json::{self, FILE, Map, Style, Value};
use zpkt_base::{Result, project};

/// Of `zpkt.daw.kept`: what was learned under others is not used.
pub const RULES: i64 = 2;
/// A plug-in that answers a change of the last bit with this or more makes much of it.
pub const SAME_DB: f64 = -90.0;

pub type Book = BTreeMap<String, Map<String, Value>>;

/// What is known of each plug-in as it is set (`model::known_as`).
pub fn noted(book: Option<&Path>) -> Book {
    let read = book.and_then(|file| std::fs::read(file).ok());
    let Some(Value::Object(held)) = read.and_then(|text| serde_json::from_slice(&text).ok()) else {
        return Book::new();
    };
    held.into_iter()
        .filter_map(|(name, what)| match what {
            Value::Object(what) if what.get("rules").and_then(Value::as_i64) == Some(RULES) => Some((name, what)),
            _ => None,
        })
        .collect()
}

/// A plug-in's name and kind, without its settings.
fn kind(name: &str) -> &str {
    name.rsplit_once(' ').map_or(name, |(kind, _settings)| kind)
}

fn number(of: &Map<String, Value>, what: &str) -> f64 {
    of.get(what).and_then(Value::as_f64).unwrap_or_default()
}

/// What a plug-in may be expected to do because it did so with other settings. Only what cannot make a sound wrong is
/// taken over: how fast it is and how soon it forgets.
pub fn alike(known: &Book, name: &str) -> Map<String, Value> {
    let others: Vec<_> = known.iter().filter(|row| kind(row.0) == kind(name) && row.1.contains_key("pace")).collect();
    if others.is_empty() {
        return Map::new();
    }
    let mut paces: Vec<f64> = others.iter().map(|row| number(row.1, "pace")).collect();
    paces.sort_by(f64::total_cmp);
    let meets = others.iter().map(|row| number(row.1, "meets")).fold(0.0, f64::max);
    Map::from_iter([("meets".to_owned(), meets.into()), ("pace".to_owned(), paces[paces.len() / 2].into())])
}

/// Does this plug-in turn a change in the last bit of its input into one that counts? With settings that nobody has
/// asked about yet: does it with any others?
pub fn touchy(known: &Book, name: &str) -> bool {
    let asked = |what: &Map<String, Value>| what.contains_key("rounding").then(|| number(what, "rounding"));
    if let Some(found) = known.get(name).and_then(asked) {
        return found >= SAME_DB;
    }
    known.iter().any(|row| kind(row.0) == kind(name) && asked(row.1).is_some_and(|found| found >= SAME_DB))
}

/// Write down what was learned of one.
pub fn note(book: &Path, name: &str, values: Map<String, Value>) -> Result<()> {
    let mut held = noted(Some(book));
    let row = held.entry(name.to_owned()).or_default();
    row.extend(values);
    row.insert("rules".into(), RULES.into());
    let all = held.into_iter().map(|(name, what)| (name, Value::Object(what))).collect();
    let text = json::dumps(&Value::Object(all), Style { sort_keys: true, ..FILE });
    std::fs::create_dir_all(book.parent().unwrap_or(Path::new(".")))?;
    project::put_file(book, text.as_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;
    use zpkt_base::json::json;

    fn row(what: Value) -> Map<String, Value> {
        what.as_object().unwrap().clone()
    }

    #[test]
    fn what_was_learned_outlives_a_torn_file() {
        let folder = std::env::temp_dir().join(format!("zpkt-book-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let book = folder.join("plugins.json");
        std::fs::write(&book, "{").unwrap();
        assert!(noted(Some(&book)).is_empty());
        note(&book, "one", row(json!({"jumps": false}))).unwrap();
        note(&book, "one", row(json!({"meets": 1.5}))).unwrap();
        let text = "{\n \"one\": {\n  \"jumps\": false,\n  \"meets\": 1.5,\n  \"rules\": 2\n }\n}";
        assert_eq!(std::fs::read_to_string(&book).unwrap(), text);
        std::fs::write(&book, r#"{"one": {"jumps": false, "rules": 1}}"#).unwrap();
        assert!(noted(Some(&book)).is_empty()); // learned by other rules
        std::fs::remove_dir_all(&folder).unwrap();
    }

    #[test]
    fn other_settings_say_how_fast_it_is_and_nothing_of_its_sound() {
        let known = Book::from([
            ("one (vst2) aa".into(), row(json!({"copies": true, "jumps": false, "meets": 1.5, "pace": 40.0}))),
            ("one (vst3) bb".into(), row(json!({"copies": true, "jumps": true, "meets": 9.0, "pace": 90.0}))),
            ("one (vst2) cc".into(), row(json!({"copies": true, "rounding": -50.0}))),
        ]);
        assert_eq!(alike(&known, "one (vst2) dd"), row(json!({"meets": 1.5, "pace": 40.0})));
        assert!(alike(&known, "two (vst2) dd").is_empty());
        assert!(touchy(&known, "one (vst2) dd") && !touchy(&known, "one (vst3) bb"));
    }
}
