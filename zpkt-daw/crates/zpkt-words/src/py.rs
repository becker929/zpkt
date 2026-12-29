//! Numbers and texts written as Python writes them, because people, logs and the model read them.

use serde_json::{Map, Number, Value};

/// What Python holds as a dict: a row of a log, an edit, what a page is sent.
pub type Row = Map<String, Value>;

/// `f"{x:g}"`: six digits that count, and no spare zeros.
pub fn g(x: f64) -> String {
    if x == 0.0 {
        return if x.is_sign_negative() { "-0".into() } else { "0".into() };
    }
    if !x.is_finite() {
        return if x.is_nan() {
            "nan"
        } else if x > 0.0 {
            "inf"
        } else {
            "-inf"
        }
        .into();
    }
    let told = format!("{x:.5e}");
    let (digits, power) = told.split_once('e').expect("a number in this form has an e");
    let power: i32 = power.parse().expect("and a whole number behind it");
    if (-4..6).contains(&power) {
        return bare(&format!("{x:.*}", (5 - power) as usize)).to_owned();
    }
    let sign = if power < 0 { '-' } else { '+' };
    format!("{}e{sign}{:02}", bare(digits), power.abs())
}

fn bare(digits: &str) -> &str {
    if digits.contains('.') { digits.trim_end_matches('0').trim_end_matches('.') } else { digits }
}

/// `f"{x:+g}"`.
pub fn signed_g(x: f64) -> String {
    let told = g(x);
    if told.starts_with('-') { told } else { format!("+{told}") }
}

/// `round(x, places)`.
pub fn round(x: f64, places: usize) -> f64 {
    if x.is_finite() { format!("{x:.places$}").parse().unwrap_or(x) } else { x }
}

/// `repr` of a float: the fewest digits that give the number back.
pub fn float(x: f64) -> String {
    if !x.is_finite() {
        return if x.is_nan() {
            "nan"
        } else if x > 0.0 {
            "inf"
        } else {
            "-inf"
        }
        .into();
    }
    let told = format!("{x:e}");
    let (digits, power) = told.split_once('e').expect("a number in this form has an e");
    let power: i32 = power.parse().expect("and a whole number behind it");
    if x != 0.0 && !(-4..16).contains(&power) {
        let sign = if power < 0 { '-' } else { '+' };
        return format!("{digits}e{sign}{:02}", power.abs());
    }
    let plain = format!("{x}");
    if plain.contains('.') { plain } else { format!("{plain}.0") }
}

/// `repr` of a text.
pub fn repr(text: &str) -> String {
    let quote = if text.contains('\'') && !text.contains('"') { '"' } else { '\'' };
    let mut out = String::from(quote);
    for c in text.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => out.extend(['\\', c]),
            c if (c as u32) < 0x20 || (0x7f..0xa1).contains(&(c as u32)) || c == '\u{ad}' => {
                out.push_str(&format!("\\x{:02x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

/// `repr` of a value from JSON.
pub fn repr_of(value: &Value) -> String {
    match value {
        Value::Null => "None".into(),
        Value::Bool(yes) => if *yes { "True" } else { "False" }.into(),
        Value::Number(n) => number(n),
        Value::String(text) => repr(text),
        Value::Array(all) => format!("[{}]", all.iter().map(repr_of).collect::<Vec<_>>().join(", ")),
        Value::Object(row) => {
            let told: Vec<String> = row.iter().map(|(k, v)| format!("{}: {}", repr(k), repr_of(v))).collect();
            format!("{{{}}}", told.join(", "))
        }
    }
}

/// `str` of a value from JSON.
pub fn text_of(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        other => repr_of(other),
    }
}

/// `str` of what a row holds under a name, "" where that is nothing at all (`str(row.get(name) or "")`).
pub fn said(row: &Row, name: &str) -> String {
    row.get(name).filter(|value| truthy(value)).map(text_of).unwrap_or_default()
}

/// Does Python take it for true?
pub fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(yes) => *yes,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(text) => !text.is_empty(),
        Value::Array(all) => !all.is_empty(),
        Value::Object(row) => !row.is_empty(),
    }
}

pub fn yes(row: &Row, name: &str) -> bool {
    row.get(name).is_some_and(truthy)
}

fn number(n: &Number) -> String {
    if n.is_f64() { float(n.as_f64().unwrap_or(f64::NAN)) } else { n.to_string() }
}

/// A whole number as a whole one: 3 and not 3.0, as the sentence has it.
pub fn whole(value: f64) -> Value {
    if value.fract() == 0.0 && value.abs() < 9e15 { Value::from(value as i64) } else { Value::from(value) }
}

/// The number a value is. A yes or no is none.
pub fn num(value: &Value) -> Option<f64> {
    value.as_f64()
}

/// The whole number a value is; 3.0 is none, as in Python.
pub fn int(value: &Value) -> Option<i64> {
    if value.is_f64() { None } else { value.as_i64() }
}

/// `" ".join(text.split())`.
pub fn spaced(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// `text[:n]`, in letters.
pub fn first(text: &str, n: usize) -> &str {
    text.char_indices().nth(n).map_or(text, |(at, _)| &text[..at])
}

pub fn capitalized(text: &str) -> String {
    let mut letters = text.chars();
    letters
        .next()
        .map_or_else(String::new, |c| c.to_uppercase().chain(letters.as_str().to_lowercase().chars()).collect())
}

struct Plainly<'a>(&'a str, &'a str);

impl serde_json::ser::Formatter for Plainly<'_> {
    fn write_f64<W: ?Sized + std::io::Write>(&mut self, to: &mut W, value: f64) -> std::io::Result<()> {
        to.write_all(float(value).as_bytes())
    }

    fn begin_array_value<W: ?Sized + std::io::Write>(&mut self, to: &mut W, first: bool) -> std::io::Result<()> {
        if first { Ok(()) } else { to.write_all(self.0.as_bytes()) }
    }

    fn begin_object_key<W: ?Sized + std::io::Write>(&mut self, to: &mut W, first: bool) -> std::io::Result<()> {
        if first { Ok(()) } else { to.write_all(self.0.as_bytes()) }
    }

    fn begin_object_value<W: ?Sized + std::io::Write>(&mut self, to: &mut W) -> std::io::Result<()> {
        to.write_all(self.1.as_bytes())
    }
}

fn told(value: &Value, between: &str, colon: &str) -> String {
    let mut out = Vec::new();
    let mut into = serde_json::Serializer::with_formatter(&mut out, Plainly(between, colon));
    serde::Serialize::serialize(value, &mut into).expect("a value of JSON can be written");
    String::from_utf8(out).expect("JSON is text")
}

/// `json.dumps(value, ensure_ascii=False)`.
pub fn dumps(value: &Value) -> String {
    told(value, ", ", ": ")
}

/// `json.dumps(value, separators=(",", ":"), ensure_ascii=False)`.
pub fn compact(value: &Value) -> String {
    told(value, ",", ":")
}

/// The same JSON with every letter that is not plain ASCII written as `\u....`, as Python does unless it is told not to.
pub fn ascii(json: &str) -> String {
    let mut out = String::with_capacity(json.len());
    for c in json.chars() {
        if c.is_ascii() {
            out.push(c);
        } else {
            c.encode_utf16(&mut [0; 2]).iter().for_each(|unit| out.push_str(&format!("\\u{unit:04x}")));
        }
    }
    out
}

/// `==`: 1 and 1.0 are the same, wherever they stand.
pub fn equal(one: &Value, other: &Value) -> bool {
    let number = |value: &Value| match value {
        Value::Bool(yes) => Some(f64::from(u8::from(*yes))),
        value => value.as_f64(),
    };
    match (one, other) {
        (Value::Object(a), Value::Object(b)) => {
            a.len() == b.len() && a.iter().all(|(key, value)| b.get(key).is_some_and(|of_b| equal(value, of_b)))
        }
        (Value::Array(a), Value::Array(b)) => a.len() == b.len() && a.iter().zip(b).all(|(x, y)| equal(x, y)),
        _ => one == other || matches!((number(one), number(other)), (Some(a), Some(b)) if a == b),
    }
}

/// Two numbers that are the same but for `share` of the larger one, or for `least` (`math.isclose`).
pub fn close(one: f64, other: f64, share: f64, least: f64) -> bool {
    one == other || (one - other).abs() <= (share * one.abs().max(other.abs())).max(least)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn numbers_are_written_as_python_writes_them() {
        for (x, want) in [
            (3.0, "3"),
            (-2.5, "-2.5"),
            (0.1 + 0.2, "0.3"),
            (1234567.0, "1.23457e+06"),
            (0.00001, "1e-05"),
            (-0.0, "-0"),
            (99999.95, "100000"),
            (999999.5, "1e+06"),
            (0.0001, "0.0001"),
            (12000.0, "12000"),
        ] {
            assert_eq!(g(x), want);
        }
        assert_eq!((signed_g(2.0), signed_g(-3.0)), ("+2".into(), "-3".into()));
        for (x, want) in [
            (3.0, "3.0"),
            (0.1, "0.1"),
            (1e16, "1e+16"),
            (1.5e-7, "1.5e-07"),
            (123456789012345.0, "123456789012345.0"),
            (-0.0, "-0.0"),
            (0.0001, "0.0001"),
            (0.00001, "1e-05"),
        ] {
            assert_eq!(float(x), want);
        }
        assert_eq!((round(2.675, 2), round(-0.125, 2), round(1.005, 2)), (2.67, -0.12, 1.0));
    }

    #[test]
    fn texts_are_quoted_as_python_quotes_them() {
        assert_eq!(repr("it's"), "\"it's\"");
        assert_eq!(repr("a\"b'c\n"), "'a\"b\\'c\\n'");
        assert_eq!(dumps(&json!({"a": [1, 2.0], "é": null})), "{\"a\": [1, 2.0], \"é\": null}");
        assert_eq!(ascii(&compact(&json!({"é𝄞": 1}))), "{\"\\u00e9\\ud834\\udd1e\":1}");
    }
}
