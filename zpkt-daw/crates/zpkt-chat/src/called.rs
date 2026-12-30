//! What a version is called. The model names what it makes ("Tighter low end"), and zpkt does where the model gave no name.
//!
//! **A name is for people only.** A version's key ("A", "B", ... `key`) stays what edits, files and picks go by. So two models may give
//! the same name, and a name may hold any letter.

use zpkt_words::{Row, py, rx};

/// Letters of a name: what one line of the page's list holds on a phone.
pub const LONGEST: usize = 28;

/// The key of the version with this number: A to Z, then AA, AB and so on.
pub fn key(n: usize) -> String {
    let last = char::from(b'A' + (n % 26) as u8);
    if n < 26 { last.into() } else { format!("{}{last}", key(n / 26 - 1)) }
}

/// One line without quotes around it or a full stop, and not too long. It is cut between two words where that leaves enough.
pub fn tidy(name: &str) -> String {
    let name: String = name.chars().filter(|c| !unseen(*c)).collect();
    let name = py::spaced(&name);
    let name = name.trim_matches(['"', '\'', '`', '*', '_', '“', '”', ' ']).trim_end_matches(['.', ',', ':', ';', ' ']);
    if name.chars().count() <= LONGEST {
        return begun(name);
    }
    let cut = py::first(name, LONGEST - 1);
    let words = cut.rfind(' ').filter(|at| *at >= LONGEST / 2).map_or(cut, |at| &cut[..at]);
    format!("{}…", begun(words.trim_end_matches([',', ';', ':', ' '])))
}

/// With a capital letter first. The others stay: "dB", "EQ".
fn begun(name: &str) -> String {
    let mut letters = name.chars();
    letters.next().map_or_else(String::new, |c| c.to_uppercase().chain(letters.as_str().chars()).collect())
}

/// Letters that take no room or turn the line around.
fn unseen(c: char) -> bool {
    c.is_control() && !c.is_whitespace()
        || matches!(c, '\u{200b}'..='\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2060}'..='\u{2069}' | '\u{feff}')
}

/// The model's name, or else one that zpkt makes from the first thing that is changed: "Hats 2 dB down".
pub fn of(own: &str, changed: &[String]) -> String {
    let own = tidy(own);
    if !own.is_empty() {
        return own;
    }
    let first = changed.first().map(String::as_str).unwrap_or_default();
    // where and from what to what is told beside it
    let short = rx!(r"(?i),? (?:in )?bars? \d.*\z|,? \(.*\z").sub(first, |_| String::new());
    let short = tidy(if short.trim().is_empty() { first } else { &short });
    let more = format!(" and {} more", changed.len().saturating_sub(1));
    match changed.len() {
        0 | 1 => short,
        _ if short.chars().count() + more.chars().count() <= LONGEST => short + &more,
        _ => tidy(&short),
    }
}

/// `row`, a version, gets its name ("called"), and a number where another of these has the same.
pub fn give(row: &mut Row, own: &str, others: &[Row]) {
    let changed: Vec<String> =
        row.get("changed").and_then(|all| all.as_array()).into_iter().flatten().map(py::text_of).collect();
    let name = of(own, &changed);
    let taken: Vec<String> = others.iter().map(|row| py::said(row, "called").to_lowercase()).collect();
    let free = |name: &String| !taken.contains(&name.to_lowercase());
    let numbered = (2..).map(|n| format!("{} {n}", py::first(&name, LONGEST - 3).trim_end()));
    let name = std::iter::once(name.clone()).chain(numbered).find(free).unwrap_or(name);
    row.insert("called".into(), name.into());
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn keys_go_on_after_z() {
        let some: Vec<String> = [0, 25, 26, 27, 51, 52, 701, 702].map(key).into();
        assert_eq!(some, ["A", "Z", "AA", "AB", "AZ", "BA", "ZZ", "AAA"]);
        let all: std::collections::HashSet<String> = (0..2000).map(key).collect();
        assert_eq!(all.len(), 2000);
    }

    #[test]
    fn a_name_is_one_short_line() {
        assert_eq!(tidy(" \"tighter   low\nend.\" "), "Tighter low end");
        assert_eq!(tidy("a much warmer and wider sound for the chorus"), "A much warmer and wider…");
        assert_eq!(tidy("\u{202e}upside\u{200b} down"), "Upside down");
        assert!(tidy(&"x".repeat(200)).chars().count() <= LONGEST);
    }

    #[test]
    fn zpkt_names_what_the_model_did_not() {
        let of = |changed: &[&str]| super::of("", &changed.iter().map(|one| (*one).to_owned()).collect::<Vec<_>>());
        assert_eq!(of(&["Hats 2 dB down, bars 17 to 24"]), "Hats 2 dB down");
        assert_eq!(of(&["Hats 2 dB down (-12 to -14 dB)", "Pad off"]), "Hats 2 dB down and 1 more");
        assert_eq!(of(&[]), "");
    }

    #[test]
    fn two_alike_get_a_number() {
        let mut made: Vec<Row> = Vec::new();
        for own in ["Softer", "softer", "", "Softer"] {
            let mut row = json!({"changed": ["Hats 2 dB down"]}).as_object().cloned().unwrap_or_default();
            give(&mut row, own, &made);
            made.push(row);
        }
        let names: Vec<String> = made.iter().map(|row| py::said(row, "called")).collect();
        assert_eq!(names, ["Softer", "Softer 2", "Hats 2 dB down", "Softer 3"]);
    }
}
