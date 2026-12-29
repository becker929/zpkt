//! JSON with Infinity and NaN in it, as Python writes and reads it: a sound against itself is -Infinity dB apart.
//!
//! A `Value` can't hold such a number, so it is a text here that nobody else would write, and is written back as it
//! was (`written`).

use serde_json::Value;

const MARK: char = '\u{e000}';
const NAMES: [&str; 3] = ["-Infinity", "Infinity", "NaN"];

/// `json.loads(text)`; None where it is no JSON.
pub fn loads(text: &[u8]) -> Option<Value> {
    if let Ok(plain) = serde_json::from_slice(text) {
        return Some(plain);
    }
    let text = std::str::from_utf8(text).ok()?;
    let mut out = String::with_capacity(text.len() + 64);
    let (mut inside, mut rest) = (false, text);
    while let Some(ch) = rest.chars().next() {
        let name = NAMES.iter().find(|name| !inside && rest.starts_with(**name));
        if let Some(name) = name {
            out.push('"');
            out.push(MARK);
            out.push_str(name);
            out.push('"');
            rest = &rest[name.len()..];
            continue;
        }
        let mut taken = ch.len_utf8();
        if inside && ch == '\\' {
            taken += rest[1..].chars().next().map_or(0, char::len_utf8);
        } else if ch == '"' {
            inside = !inside;
        }
        out.push_str(&rest[..taken]);
        rest = &rest[taken..];
    }
    serde_json::from_str(&out).ok()
}

/// A number for a `Value`, whichever it is.
pub fn number(value: f64) -> Value {
    let name = if value.is_nan() {
        "NaN"
    } else if value > 0.0 {
        "Infinity"
    } else {
        "-Infinity"
    };
    if value.is_finite() { value.into() } else { format!("{MARK}{name}").into() }
}

/// What such a value says, None for any other.
pub fn said(value: &Value) -> Option<&str> {
    value.as_str()?.strip_prefix(MARK)
}

/// `dumps`' text with these numbers as Python writes them.
pub fn written(text: &str) -> String {
    let mut out = text.to_owned();
    for name in NAMES {
        out = out.replace(&format!("\"\\ue000{name}\""), name).replace(&format!("\"{MARK}{name}\""), name);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use zpkt_base::json::{PLAIN, dumps};

    #[test]
    fn a_number_without_end_stays_one() {
        let text = r#"{"a": -Infinity, "b": ["NaN", NaN, "x\"Infinity"], "c": Infinity}"#;
        let read = loads(text.as_bytes()).unwrap();
        assert_eq!(written(&dumps(&read, PLAIN)), text);
        assert_eq!((said(&read["a"]), said(&read["b"][0])), (Some("-Infinity"), None));
        assert_eq!(number(f64::NEG_INFINITY), read["a"]);
        assert_eq!(loads(b"{\"a\": Infinite}"), None);
    }
}
