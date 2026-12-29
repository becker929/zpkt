//! JSON as Python writes it, to the letter. Names of files in the cache are made from such text (`fingerprint`), and
//! project.json stays the same file whoever saved it.

use std::fmt::Write;

pub use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};

/// How `json.dumps` was asked to write.
#[derive(Clone, Copy, Debug)]
pub struct Style {
    pub sort_keys: bool,
    pub ensure_ascii: bool,
    /// Between two items, and after a key: `(", ", ": ")` unless something else was asked for.
    pub separators: (&'static str, &'static str),
    /// `indent=N`: each item on a line of its own. The first separator is then written without its space.
    pub indent: Option<usize>,
}

/// `json.dumps(value)`.
pub const PLAIN: Style = Style { sort_keys: false, ensure_ascii: true, separators: (", ", ": "), indent: None };
/// `json.dumps(value, indent=1)`: a project, and most files beside it.
pub const FILE: Style = Style { indent: Some(1), ..PLAIN };
/// `json.dumps(value, sort_keys=True, separators=(",", ":"))`: what a fingerprint is made of.
pub const NAME: Style = Style { sort_keys: true, separators: (",", ":"), ..PLAIN };

pub fn dumps(value: &Value, style: Style) -> String {
    let mut out = String::new();
    put(&mut out, value, style, 0);
    out
}

fn put(out: &mut String, value: &Value, style: Style, deep: usize) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(yes) => out.push_str(if *yes { "true" } else { "false" }),
        Value::Number(number) => match number.as_f64().filter(|_| number.is_f64()) {
            Some(float) => out.push_str(&repr(float)),
            None => out.push_str(&number.to_string()),
        },
        Value::String(text) => put_text(out, text, style.ensure_ascii),
        Value::Array(items) => {
            put_all(out, ('[', ']'), items.iter(), style, deep, |out, item| put(out, item, style, deep + 1));
        }
        Value::Object(map) => {
            let mut rows: Vec<_> = map.iter().collect();
            if style.sort_keys {
                rows.sort_by_key(|(key, _)| *key); // by code point, as Python: UTF-8 has the same order
            }
            put_all(out, ('{', '}'), rows.into_iter(), style, deep, |out, (key, value)| {
                put_text(out, key, style.ensure_ascii);
                out.push_str(style.separators.1);
                put(out, value, style, deep + 1);
            });
        }
    }
}

fn put_all<T>(
    out: &mut String,
    (open, close): (char, char),
    items: impl ExactSizeIterator<Item = T>,
    style: Style,
    deep: usize,
    mut each: impl FnMut(&mut String, T),
) {
    let line = |out: &mut String, deep: usize| {
        if let Some(indent) = style.indent {
            out.push('\n');
            out.extend(std::iter::repeat_n(' ', indent * deep));
        }
    };
    out.push(open);
    let some = items.len() > 0;
    for (n, item) in items.enumerate() {
        if n > 0 {
            out.push_str(if style.indent.is_some() { style.separators.0.trim_end() } else { style.separators.0 });
        }
        line(out, deep + 1);
        each(out, item);
    }
    if some {
        line(out, deep);
    }
    out.push(close);
}

fn put_text(out: &mut String, text: &str, ensure_ascii: bool) {
    out.push('"');
    for ch in text.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            ' '..='~' => out.push(ch),
            _ if ensure_ascii || ch < ' ' => {
                for unit in ch.encode_utf16(&mut [0; 2]) {
                    let _ = write!(out, "\\u{unit:04x}");
                }
            }
            _ => out.push(ch),
        }
    }
    out.push('"');
}

/// A float as Python's `repr` writes it: the shortest text that reads back as the same number, with an exponent below
/// 1e-4 and from 1e16 on.
pub fn repr(value: f64) -> String {
    if value.is_nan() {
        return "NaN".into();
    }
    if value.is_infinite() {
        return if value > 0.0 { "Infinity".into() } else { "-Infinity".into() };
    }
    if value == 0.0 {
        return if value.is_sign_negative() { "-0.0".into() } else { "0.0".into() };
    }
    let short = format!("{value:e}");
    let (digits, power) = short.split_once('e').unwrap_or((&short, "0"));
    let power: i32 = power.parse().unwrap_or(0);
    if (-4..16).contains(&power) {
        return format!("{value:?}");
    }
    format!("{digits}e{}{:02}", if power < 0 { '-' } else { '+' }, power.abs())
}

pub fn sha(data: &[u8]) -> String {
    Sha256::digest(data).iter().fold(String::with_capacity(64), |mut out, byte| {
        let _ = write!(out, "{byte:02x}");
        out
    })
}

/// `model.fingerprint(*parts)`: one name for a list of things.
pub fn fingerprint(parts: &[Value]) -> String {
    let mut name = sha(dumps(&Value::Array(parts.to_vec()), NAME).as_bytes());
    name.truncate(32);
    name
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_number_is_written_as_python_writes_it() {
        for (value, text) in [
            (1.0, "1.0"),
            (0.1, "0.1"),
            (1e-5, "1e-05"),
            (0.0001, "0.0001"),
            (123456789.125, "123456789.125"),
            (1e16, "1e+16"),
            (9007199254740993.0, "9007199254740992.0"),
            (1.5e300, "1.5e+300"),
            (-2.5e-7, "-2.5e-07"),
            (-0.0, "-0.0"),
            (5e-324, "5e-324"),
        ] {
            assert_eq!(repr(value), text);
        }
    }

    #[test]
    fn text_is_the_text_of_python() {
        let value = json!({"b": [1, 2.0, "é\u{1f3b9}\n\u{7f}"], "a": {}, "c": [], "d": {"x": null}});
        assert_eq!(
            dumps(&value, PLAIN),
            r#"{"b": [1, 2.0, "\u00e9\ud83c\udfb9\n\u007f"], "a": {}, "c": [], "d": {"x": null}}"#
        );
        assert_eq!(dumps(&value, NAME), r#"{"a":{},"b":[1,2.0,"\u00e9\ud83c\udfb9\n\u007f"],"c":[],"d":{"x":null}}"#);
        assert_eq!(
            dumps(&json!({"b": [1, 2], "a": {}, "d": {"x": true}}), FILE),
            "{\n \"b\": [\n  1,\n  2\n ],\n \"a\": {},\n \"d\": {\n  \"x\": true\n }\n}"
        );
        // python3 -c 'from zpkt.daw.model import fingerprint; print(fingerprint("mix", [10, 0.0], {"b": 1e-05, "a": "é"}))'
        assert_eq!(
            fingerprint(&[json!("mix"), json!([10, 0.0]), json!({"b": 1e-5, "a": "é"})]),
            "f3c0c717299a8a56f7e886df9bb73102"
        );
    }
}
