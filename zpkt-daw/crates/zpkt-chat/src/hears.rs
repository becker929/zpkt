//! Questions about the sound, and loudness to reach, answered by measuring and with no model.
//!
//! "Does the bass mask the kick in the drop?" goes to `zpkt daw hear` (`zpkt_words::hear` says what it can). It says by the words
//! alone whether the message is one of its own. Any other goes on to the model, as ever.
//!
//! **What was measured stays on this machine.** Such a turn is marked `here`. When a later message goes to the model, what this
//! one said is left out, and so are the sizes of its edits (`left_here`).

use std::path::Path;

use serde_json::Value;
use zpkt_words::orders::Edit;
use zpkt_words::{Row, py, rx};

/// Earlier messages that tell where a part of the song is.
const MOST_SAID: usize = 40;

/// Runs `zpkt daw ...`, and gives each line that it prints to who listens.
pub type Run<'a> = &'a dyn Fn(&[String], &mut dyn FnMut(&str)) -> i32;

/// A message that isn't like this is no question of this kind, so nobody has to be asked.
fn maybe(words: &str) -> bool {
    rx!(
        r"(?i)\?|\blufs\b|^\W*(?:(?:and|so|ok(?:ay)?|hey|now|but|also|then|wait)\W+)*(?:how|what|which|where|why|is|are|does|do|did|has|have|measure|check|tell)\b"
    )
    .has(words)
}

fn has_a_place(words: &str) -> bool {
    rx!(r"\b(\d+)\s*(?:-|\x{2013}|to|through|until)\s*(\d+)\b").has(words)
}

/// "Yes", and nothing beside it.
pub fn yes(words: &str) -> bool {
    rx!(
        r"(?i)\A\W*(?:(?:yes|yeah|yep|yup|sure|ok(?:ay)?|please|go(?: ahead| for it)?|do (?:it|that)|sounds good|great)\b\W*)+(?:please)?\W*\z"
    )
    .has(words)
}

/// The answer: {"text", "offer", "edits", "again"}, or {"failed"}. None: this asks nothing of the sound. `after_one`: the
/// message before was such a question, so "33 to 64" may tell where the drop is.
pub fn ask(run: Run, folder: &Path, words: &str, said: &[String], after_one: bool) -> Option<Row> {
    if !(maybe(words) || (after_one && has_a_place(words))) {
        return None;
    }
    let mut argv = vec!["hear".to_owned(), "--json".to_owned()];
    argv.extend(said.iter().map(|one| format!("--said={one}")));
    argv.extend(["--".to_owned(), folder.to_string_lossy().into_owned(), words.to_owned()]);
    heard(run, &argv)
}

/// The same question once more, after its edits.
pub fn again(run: Run, folder: &Path, asked: &Row) -> String {
    let asked = format!("--ask={}", py::dumps(&Value::Object(asked.clone())));
    let argv = ["hear", "--json", &asked, "--", &folder.to_string_lossy()].map(str::to_owned);
    let text = heard(run, &argv).map(|got| py::said(&got, "text")).unwrap_or_default();
    if text.is_empty() { text } else { format!("Now: {text}") }
}

fn heard(run: Run, argv: &[String]) -> Option<Row> {
    let mut lines = Vec::new();
    if run(argv, &mut |line| lines.push(line.to_owned())) != 0 {
        return None;
    }
    let line = lines.iter().rfind(|line| line.starts_with("{\""))?;
    let mut got: Row = serde_json::from_str(line).ok()?;
    let mine = got.shift_remove("mine");
    mine.is_some_and(|mine| py::truthy(&mine)).then_some(got)
}

/// The earlier messages that a question may need, the latest last: those with bars in them, and the last ones.
pub fn said_before(prompts: &[String]) -> Vec<String> {
    let (old, last) = prompts.split_at(prompts.len().saturating_sub(4));
    let placed: Vec<&String> = old.iter().filter(|text| has_a_place(text)).collect();
    placed[placed.len().saturating_sub(MOST_SAID)..].iter().copied().chain(last).cloned().collect()
}

/// What the model hears of a turn like this: which tracks were changed, and no number that was measured.
pub fn left_here(edits: &[Edit]) -> String {
    let measured = |name: &str| matches!(name, "by" | "to" | "hz" | "db" | "unit");
    let kept = |edit: &Edit| -> Edit {
        edit.iter().filter(|(name, _)| !measured(name)).map(|(name, value)| (name.clone(), value.clone())).collect()
    };
    let made: Vec<String> = edits.iter().map(|edit| py::dumps(&Value::Object(kept(edit)))).collect();
    if made.is_empty() {
        return "(answered by measuring)".into();
    }
    format!("{}\n(by a size that was measured)", made.join("\n"))
}
