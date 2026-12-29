//! The files that zpkt daw keeps about a person: readable by their owner alone, and written as Python writes them.

use std::fs::{self, DirBuilder, OpenOptions, Permissions};
use std::io::{Read, Seek, SeekFrom, Write};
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

/// Where the last line was cut off, by a full disk or a power cut, the new ones begin on a line of their own. Else the first
/// would be lost with it.
pub fn add_text(file: &Path, text: &str) -> Result<(), No> {
    let mut log = OpenOptions::new().read(true).append(true).create(true).mode(0o600).open(file)?;
    let mut last = *b"\n";
    if log.seek(SeekFrom::End(0))? > 0 {
        log.seek(SeekFrom::End(-1))?;
        log.read_exact(&mut last)?;
    }
    let cut_off = if last == *b"\n" { "" } else { "\n" };
    Ok(log.write_all(format!("{cut_off}{text}").as_bytes())?)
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_row_behind_a_line_that_was_cut_off_is_kept() {
        let file = std::env::temp_dir().join(format!("zpkt-log-{}.jsonl", std::process::id()));
        let row = |n: i64| Row::from_iter([("n".to_owned(), n.into())]);
        fs::write(&file, "{\"n\": 1}\n{\"n\": 2, \"cu").unwrap();
        add(&file, &[row(3)]).unwrap();
        add(&file, &[row(4), row(5)]).unwrap();
        let kept = rows(&file);
        fs::remove_file(&file).unwrap();
        assert_eq!(kept, [row(1), row(3), row(4), row(5)]);
    }
}
