//! Which plug-ins, and which of Live's own devices, the renderer may do itself (`zpkt.daw.trust`): the rig's
//! trust.json, in its folder for zpkt daw.

use std::collections::HashSet;
use std::path::Path;

use serde_json::{Map, Value, json};
use zpkt_base::json::{FILE, Style, dumps};
use zpkt_base::project::{get, number, text};
use zpkt_base::{Error, Result};

use crate::py;

const PASSING: [&str; 3] = ["exact", "inaudible", "same sound"];
const ORDER: [&str; 5] = ["exact", "inaudible", "same sound", "close", "differs"];

/// The name a device earns trust under: a plug-in by its name and kind, a device of Live's that the renderer has its
/// own version of by what it is, whatever its track calls it.
pub use zpkt_base::plan::key;

pub fn load(home: &Path) -> Map<String, Value> {
    match std::fs::read(home.join("trust.json")).ok().and_then(|text| crate::lenient::loads(&text)) {
        Some(Value::Object(book)) => book,
        _ => Map::new(),
    }
}

/// The same, to write it again: a file that something damaged is refused, rather than what is left of it kept.
fn whole(home: &Path) -> Result<Map<String, Value>> {
    let bad = |at: &str| Err(Error(format!("{} is damaged{at}", home.join("trust.json").display())));
    let held = std::fs::read(home.join("trust.json")).ok().and_then(|text| crate::lenient::loads(&text));
    if held.is_some_and(|held| !held.is_object()) {
        return bad("");
    }
    let book = load(home);
    let good = |row: &Value| {
        get(row, "checks")
            .as_object()
            .is_some_and(|checks| checks.values().all(|check| get(check, "verdict").is_string()))
    };
    match book.iter().find(|(_, row)| !good(row)) {
        Some((name, _)) => bad(&format!(" at {name}")),
        None => Ok(book),
    }
}

fn rank(verdict: &str) -> usize {
    ORDER.iter().position(|name| verdict.starts_with(name)).unwrap_or(ORDER.len())
}

/// Fold the results of plug-in checks into the trust file, and answer it.
pub fn update(home: &Path, results: &[Value]) -> Result<Map<String, Value>> {
    let mut book = whole(home)?;
    for r in results {
        let name = match text(r, "key") {
            "" => format!("{} ({})", text(r, "device"), text(r, "kind")),
            name => name.to_owned(),
        };
        let at =
            format!("{}|{}|{}-{}", text(r, "track"), r["index"], py::g(number(r, "start")), py::g(number(r, "end")));
        let found = json!({
            "verdict": get(r, "verdict"),
            "residual_db": get(r, "residual_db"),
            "band_max_db": get(r, "band_max_db"),
            "at": get(r, "at"),
        });
        let row = book.entry(name).or_insert_with(|| json!({"checks": {}, "override": null}));
        row["checks"][at] = found;
    }
    for row in book.values_mut() {
        let checks = get(row, "checks").as_object().cloned().unwrap_or_default();
        let verdicts: Vec<&str> =
            checks.values().map(|check| text(check, "verdict")).filter(|v| *v != "silent").collect();
        // The first of the worst, as Python's `max`.
        let worst = verdicts.iter().rev().max_by_key(|verdict| rank(verdict)).copied().unwrap_or("unchecked");
        let passed = !verdicts.is_empty() && verdicts.iter().all(|v| PASSING.iter().any(|name| v.starts_with(name)));
        row["worst"] = worst.into();
        row["ours"] = get(row, "override").as_bool().unwrap_or(passed).into();
    }
    save(home, &book)?;
    Ok(book)
}

/// A person's decision for one plug-in ("Serum 2 (vst3)"): true hosts it, false sends it to Live, None goes back to
/// what the checks say.
pub fn set_override(home: &Path, name: &str, ours: Option<bool>) -> Result<Map<String, Value>> {
    let mut book = whole(home)?;
    book.entry(name).or_insert_with(|| json!({"checks": {}}))["override"] = ours.map_or(Value::Null, Value::Bool);
    save(home, &book)?;
    update(home, &[])
}

fn save(home: &Path, book: &Map<String, Value>) -> Result<()> {
    std::fs::create_dir_all(home)?;
    let text = dumps(&Value::Object(book.clone()), Style { sort_keys: true, ..FILE });
    zpkt_base::project::put_file(&home.join("trust.json"), crate::lenient::written(&text).as_bytes())
}

pub fn trusted(book: &Map<String, Value>) -> HashSet<String> {
    let ours = book.iter().filter(|(_, row)| zpkt_base::project::yes(row, "ours"));
    ours.map(|(name, _)| name.clone()).collect()
}

/// The plug-ins that a person said the renderer is not to host.
pub fn set_aside(book: &Map<String, Value>) -> HashSet<String> {
    book.iter().filter(|(_, row)| row["override"] == false).map(|(name, _)| name.clone()).collect()
}
