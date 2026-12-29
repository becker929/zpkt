//! Numbers and texts as Python reads and writes them, where a file or a message depends on it.

use serde_json::Value;
use zpkt_base::{Error, Result, json, project::quoted};

/// `float(text)`; None where Python raises.
pub fn float(text: &str) -> Option<f64> {
    let text = strip(text);
    if !text.contains('_') {
        return text.parse().ok();
    }
    let bytes = text.as_bytes();
    let digit = |at: Option<usize>| at.and_then(|at| bytes.get(at)).is_some_and(u8::is_ascii_digit);
    let between = |at: usize| digit(at.checked_sub(1)) && digit(Some(at + 1));
    let good = bytes.iter().enumerate().all(|(at, byte)| *byte != b'_' || between(at));
    good.then(|| text.replace('_', "").parse().ok()).flatten()
}

/// `float(text)` of what a person or a set wrote, for a file that can hold it. Infinity and "nan" are none.
pub fn finite(text: &str) -> Result<f64> {
    float(text)
        .filter(|value| value.is_finite())
        .ok_or_else(|| Error(format!("could not convert string to float: {}", quoted(text))))
}

/// `int(text)`.
pub fn int(text: &str) -> Result<i64> {
    let plain = strip(text);
    let digits = plain.strip_prefix(['+', '-']).unwrap_or(plain);
    let bytes = digits.as_bytes();
    let good = !bytes.is_empty()
        && bytes.iter().all(|byte| byte.is_ascii_digit() || *byte == b'_')
        && !digits.starts_with('_')
        && !digits.ends_with('_')
        && !digits.contains("__");
    good.then(|| plain.replace('_', "").parse().ok())
        .flatten()
        .ok_or_else(|| Error(format!("invalid literal for int() with base 10: {}", quoted(text))))
}

/// White space as `str.strip` and `str.split` see it: Rust's, and the four separators of ASCII.
pub fn is_space(ch: char) -> bool {
    ch.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&ch)
}

pub fn strip(text: &str) -> &str {
    text.trim_matches(is_space)
}

/// `text.split()`.
pub fn words(text: &str) -> Vec<&str> {
    text.split(is_space).filter(|word| !word.is_empty()).collect()
}

/// `f"{value:g}"`.
pub fn g(value: f64) -> String {
    if value.is_nan() {
        return "nan".into();
    }
    if value.is_infinite() {
        return if value > 0.0 { "inf".into() } else { "-inf".into() };
    }
    if value == 0.0 {
        return if value.is_sign_negative() { "-0".into() } else { "0".into() };
    }
    let short = format!("{value:.5e}");
    let (digits, power) = short.split_once('e').unwrap_or((&short, "0"));
    let power: i32 = power.parse().unwrap_or(0);
    let bare = |text: &str| match text.contains('.') {
        true => text.trim_end_matches('0').trim_end_matches('.').to_owned(),
        false => text.to_owned(),
    };
    if (-4..6).contains(&power) {
        return bare(&format!("{value:.*}", (5 - power) as usize));
    }
    format!("{}e{}{:02}", bare(digits), if power < 0 { '-' } else { '+' }, power.abs())
}

/// `round(value, digits)`, by the text that Python rounds by.
pub fn round(value: f64, digits: usize) -> f64 {
    format!("{value:.digits$}").parse().unwrap_or(value)
}

/// `f"{text:<width$}"`, by characters.
pub fn pad(text: &str, width: usize) -> String {
    format!("{text}{}", " ".repeat(width.saturating_sub(text.chars().count())))
}

/// A number of a project. A whole one stays whole where Python keeps it so: files are held against each other by letter.
#[derive(Clone, Copy, Debug)]
pub enum Num {
    Int(i64),
    Float(f64),
}

impl Num {
    /// A number the dict has to hold.
    pub fn of(dict: &Value, key: &str) -> Result<Num> {
        Num::read(&dict[key]).ok_or_else(|| Error(format!("a clip without a number for its {key}")))
    }

    pub fn read(value: &Value) -> Option<Num> {
        match value {
            Value::Number(number) => Some(number.as_i64().map_or_else(|| Num::Float(f64_of(value)), Num::Int)),
            Value::Bool(yes) => Some(Num::Int((*yes).into())),
            _ => None,
        }
    }

    pub fn get(self) -> f64 {
        match self {
            Num::Int(whole) => whole as f64,
            Num::Float(value) => value,
        }
    }

    fn both(self, other: Num, whole: impl Fn(i64, i64) -> Option<i64>, broken: impl Fn(f64, f64) -> f64) -> Num {
        if let (Num::Int(a), Num::Int(b)) = (self, other)
            && let Some(made) = whole(a, b)
        {
            return Num::Int(made);
        }
        Num::Float(broken(self.get(), other.get()))
    }

    /// `max(self, other)`: of two that are the same, the first.
    pub fn max(self, other: Num) -> Num {
        if other.get() > self.get() { other } else { self }
    }

    pub fn min(self, other: Num) -> Num {
        if other.get() < self.get() { other } else { self }
    }
}

impl std::ops::Add for Num {
    type Output = Num;
    fn add(self, other: Num) -> Num {
        self.both(other, i64::checked_add, |a, b| a + b)
    }
}

impl std::ops::Sub for Num {
    type Output = Num;
    fn sub(self, other: Num) -> Num {
        self.both(other, i64::checked_sub, |a, b| a - b)
    }
}

impl std::ops::Mul for Num {
    type Output = Num;
    fn mul(self, other: Num) -> Num {
        self.both(other, i64::checked_mul, |a, b| a * b)
    }
}

impl From<f64> for Num {
    fn from(value: f64) -> Num {
        Num::Float(value)
    }
}

impl From<Num> for Value {
    fn from(value: Num) -> Value {
        match value {
            Num::Int(whole) => whole.into(),
            Num::Float(value) => value.into(),
        }
    }
}

fn f64_of(value: &Value) -> f64 {
    value.as_f64().unwrap_or_default()
}

/// `a % b` of two floats.
pub fn modulo(a: f64, b: f64) -> f64 {
    let left = a % b;
    if left == 0.0 {
        return 0f64.copysign(b);
    }
    if (left < 0.0) == (b < 0.0) { left } else { left + b }
}

/// `a == b` as Python says it: 1, 1.0 and True are the same.
pub fn same(a: &Value, b: &Value) -> bool {
    if let (Some(a), Some(b)) = (Num::read(a), Num::read(b)) {
        return a.get() == b.get();
    }
    match (a, b) {
        (Value::Array(a), Value::Array(b)) => a.len() == b.len() && a.iter().zip(b).all(|(a, b)| same(a, b)),
        (Value::Object(a), Value::Object(b)) => {
            a.len() == b.len() && a.iter().all(|(key, a)| b.get(key).is_some_and(|b| same(a, b)))
        }
        _ => a == b,
    }
}

/// A value of a set's setting as the set holds it: `repr` of a number, a switch in small letters.
pub fn as_set(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        Value::Number(number) if number.is_f64() => json::repr(f64_of(value)),
        other => other.to_string(),
    }
}

/// `Path(text).name`.
pub fn file_name(path: &str) -> &str {
    path.split('/').rfind(|part| !part.is_empty() && *part != ".").unwrap_or("")
}

fn dot(name: &str) -> Option<usize> {
    name.rfind('.').filter(|at| *at > 0 && *at + 1 < name.len())
}

/// `Path(text).stem`.
pub fn stem(path: &str) -> &str {
    let name = file_name(path);
    dot(name).map_or(name, |at| &name[..at])
}

/// `bool(Path(text).suffix)`.
pub fn has_suffix(path: &str) -> bool {
    dot(file_name(path)).is_some()
}

/// `str(Path(text))`: no "." in it, and no slash that says nothing.
pub fn path(text: &str) -> std::path::PathBuf {
    let parts = std::path::Path::new(text).components();
    let whole: std::path::PathBuf = parts.filter(|part| *part != std::path::Component::CurDir).collect();
    if whole.as_os_str().is_empty() { ".".into() } else { whole }
}

/// `text.splitlines()`.
pub fn lines(text: &str) -> Vec<&str> {
    let ends = |ch: char| {
        matches!(ch, '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}')
    };
    let mut out = Vec::new();
    let mut rest = text;
    while let Some(at) = rest.find(ends) {
        out.push(&rest[..at]);
        let end = &rest[at..];
        let long = if end.starts_with("\r\n") { 2 } else { end.chars().next().map_or(1, char::len_utf8) };
        rest = &end[long..];
    }
    if !rest.is_empty() {
        out.push(rest);
    }
    out
}
