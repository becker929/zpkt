//! The files that zpkt daw keeps about a person: readable by their owner alone, and written as Python writes them.

use std::fs::{self, DirBuilder, OpenOptions, Permissions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

use serde_json::Value;

use crate::no::No;
use crate::py::{self, Row};

/// Formats a slice of JSON rows as newline-delimited JSON.
fn format_rows(rows: &[Row]) -> String {
    rows.iter().map(line).collect()
}

/// Computes the hidden temporary sibling path used for atomic rewrites.
fn temp_sibling(file: &Path) -> PathBuf {
    let name = file.file_name().unwrap_or_default().to_string_lossy();
    file.with_file_name(format!(".{name}.tmp"))
}

/// Parses JSONL bytes into valid object rows, skipping truncated or malformed lines.
fn parse_jsonl_rows(bytes: &[u8]) -> Vec<Row> {
    let text = String::from_utf8_lossy(bytes);
    text.lines().filter_map(|line| serde_json::from_str(line).ok()).collect()
}

/// A folder that nobody else may look into.
pub fn folder(folder: &Path) -> Result<(), No> {
    DirBuilder::new().recursive(true).mode(0o700).create(folder)?;
    Ok(fs::set_permissions(folder, Permissions::from_mode(0o700))?)
}

/// Add rows to a log, a line for each. They go in one piece, so two commands at once don't mix their lines.
pub fn add(file: &Path, rows: &[Row]) -> Result<(), No> {
    add_text(file, &format_rows(rows))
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
    let beside = temp_sibling(file);
    OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(&beside)?.write_all(text.as_bytes())?;
    Ok(fs::rename(beside, file)?)
}

/// `json.dumps(row, ensure_ascii=False)` and a line's end.
pub fn line(row: &Row) -> String {
    py::dumps(&Value::Object(row.clone())) + "\n"
}

/// The rows of a log. A line that is no row is passed over: the last one may just be written.
pub fn rows(file: &Path) -> Vec<Row> {
    parse_jsonl_rows(&fs::read(file).unwrap_or_default())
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

    #[test]
    fn pure_jsonl_and_temp_sibling_helpers() {
        assert_eq!(temp_sibling(Path::new("/tmp/log.jsonl")), PathBuf::from("/tmp/.log.jsonl.tmp"));
        let r1 = Row::from_iter([("k".to_owned(), "v".into())]);
        let r2 = Row::from_iter([("n".to_owned(), 7.into())]);
        let text = format_rows(&[r1.clone(), r2.clone()]);
        assert_eq!(parse_jsonl_rows(text.as_bytes()), vec![r1, r2]);
        assert!(parse_jsonl_rows(b"[1, 2]\n\"str\"\n{\"bad").is_empty());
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
            const ALPHABET: &[u8] = b"abc0123{}\":,[] \n\t\\";
            let len = self.range(max_len + 1);
            (0..len).map(|_| ALPHABET[self.range(ALPHABET.len())] as char).collect()
        }
    }

    #[test]
    fn fuzz_files_pure_core() {
        let mut rng = Rng(0x6669_6c65_735f_6675);
        for _ in 0..1000 {
            let raw = rng.text(64);
            let _ = parse_jsonl_rows(raw.as_bytes());
            let mut row = Row::new();
            row.insert("k".to_owned(), Value::String(raw.clone()));
            let formatted = format_rows(std::slice::from_ref(&row));
            assert_eq!(parse_jsonl_rows(formatted.as_bytes()), vec![row]);

            let name = format!("f{}.jsonl", rng.range(10_000));
            let sib = temp_sibling(Path::new(&name));
            assert!(sib.file_name().unwrap().to_string_lossy().ends_with(".tmp"));
        }
    }
}
