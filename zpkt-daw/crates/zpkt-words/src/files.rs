//! The files that zpkt daw keeps about a person: readable by their owner alone, and written as Python writes them.

use std::fs::{self, DirBuilder, OpenOptions, Permissions};
use std::io::Write;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::Path;

use serde_json::Value;

use crate::no::No;
use crate::py::{self, Row};

/// A folder that nobody else may look into.
pub fn folder(folder: &Path) -> Result<(), No> {
    DirBuilder::new().recursive(true).mode(0o700).create(folder)?;
    Ok(fs::set_permissions(folder, Permissions::from_mode(0o700))?)
}

/// Add rows to a log, a line for each. They go in one piece, so two commands at once don't mix their lines.
pub fn add(file: &Path, rows: &[Row]) -> Result<(), No> {
    add_text(file, &rows.iter().map(line).collect::<String>())
}

pub fn add_text(file: &Path, text: &str) -> Result<(), No> {
    let mut log = OpenOptions::new().append(true).create(true).mode(0o600).open(file)?;
    Ok(log.write_all(text.as_bytes())?)
}

/// Write a file anew. Who reads it meanwhile sees the old one or the new one, never a half.
pub fn put(file: &Path, text: &str) -> Result<(), No> {
    let name = file.file_name().unwrap_or_default().to_string_lossy();
    let beside = file.with_file_name(format!(".{name}.tmp"));
    OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(&beside)?.write_all(text.as_bytes())?;
    Ok(fs::rename(beside, file)?)
}

/// `json.dumps(row, ensure_ascii=False)` and a line's end.
pub fn line(row: &Row) -> String {
    py::dumps(&Value::Object(row.clone())) + "\n"
}

/// The rows of a log. A line that is no row is passed over: the last one may just be written.
pub fn rows(file: &Path) -> Vec<Row> {
    let text = fs::read(file).unwrap_or_default();
    let text = String::from_utf8_lossy(&text);
    text.lines().filter_map(|line| serde_json::from_str(line).ok()).collect()
}
