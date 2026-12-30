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

/// Decides whether `words` should be routed to `zpkt daw hear`.
fn should_ask(words: &str, after_one: bool) -> bool {
    maybe(words) || (after_one && has_a_place(words))
}

/// Builds the `hear --json` argument vector for `ask`.
fn build_ask_argv(folder: &Path, words: &str, said: &[String]) -> Vec<String> {
    let mut argv = vec!["hear".to_owned(), "--json".to_owned()];
    argv.extend(said.iter().map(|one| format!("--said={one}")));
    argv.extend(["--".to_owned(), folder.to_string_lossy().into_owned(), words.to_owned()]);
    argv
}

/// Builds the `hear --json --ask=...` argument vector for `again`.
fn build_again_argv(folder: &Path, asked: &Row) -> Vec<String> {
    let asked = format!("--ask={}", py::dumps(&Value::Object(asked.clone())));
    ["hear", "--json", &asked, "--", &folder.to_string_lossy()].map(str::to_owned).into()
}

/// Parses the JSON output lines from `zpkt daw hear --json`.
fn parse_heard_output(exit_code: i32, lines: &[String]) -> Option<Row> {
    if exit_code != 0 {
        return None;
    }
    let line = lines.iter().rfind(|line| line.starts_with("{\""))?;
    let mut got: Row = serde_json::from_str(line).ok()?;
    let mine = got.shift_remove("mine");
    mine.is_some_and(|mine| py::truthy(&mine)).then_some(got)
}

/// Formats the follow-up measurement text returned by `again`.
fn format_again_response(got: Option<Row>) -> String {
    let text = got.map(|got| py::said(&got, "text")).unwrap_or_default();
    if text.is_empty() { text } else { format!("Now: {text}") }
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
    if !should_ask(words, after_one) {
        return None;
    }
    let argv = build_ask_argv(folder, words, said);
    heard(run, &argv)
}

/// The same question once more, after its edits.
pub fn again(run: Run, folder: &Path, asked: &Row) -> String {
    let argv = build_again_argv(folder, asked);
    format_again_response(heard(run, &argv))
}

fn heard(run: Run, argv: &[String]) -> Option<Row> {
    let mut lines = Vec::new();
    let code = run(argv, &mut |line| lines.push(line.to_owned()));
    parse_heard_output(code, &lines)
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn routing_argv_parsing_and_redaction() {
        assert!(should_ask("how loud is the drop?", false));
        assert!(!should_ask("33 to 64", false));
        assert!(should_ask("33 to 64", true));
        assert!(yes("yes please!"));
        assert!(!yes("yes, turn down the bass"));

        let argv = build_ask_argv(Path::new("/tmp/song"), "check lufs", &["bars 1-8".into()]);
        assert_eq!(argv, vec!["hear", "--json", "--said=bars 1-8", "--", "/tmp/song", "check lufs"]);

        let ok = vec!["log".into(), r#"{"mine":true,"text":"-12 LUFS"}"#.into()];
        let parsed = parse_heard_output(0, &ok).unwrap();
        assert_eq!(format_again_response(Some(parsed)), "Now: -12 LUFS");
        assert!(parse_heard_output(1, &ok).is_none());
        assert!(parse_heard_output(0, &[r#"{"mine":false,"text":"x"}"#.into()]).is_none());

        let edit = Edit::from_iter([
            ("do".to_owned(), json!("gain")),
            ("track".to_owned(), json!("Bass")),
            ("db".to_owned(), json!(-3.5)),
        ]);
        let masked = left_here(&[edit]);
        assert!(masked.contains("Bass"));
        assert!(!masked.contains("-3.5"));
        assert_eq!(left_here(&[]), "(answered by measuring)");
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
        fn coin(&mut self) -> bool {
            self.next_u64() & 1 == 1
        }
        fn text(&mut self, max_len: usize) -> String {
            const ALPHABET: &[u8] = b"abcehklmostuy0123456789 ?-{}\":,";
            let len = self.range(max_len + 1);
            (0..len).map(|_| ALPHABET[self.range(ALPHABET.len())] as char).collect()
        }
    }

    #[test]
    fn fuzz_hears_pure_core() {
        let mut rng = Rng(0x6865_6172_7366_757a);
        for _ in 0..1000 {
            let w = rng.text(32);
            let _ = should_ask(&w, rng.coin());
            let _ = yes(&w);
            let prompts: Vec<String> = (0..rng.range(8)).map(|_| rng.text(20)).collect();
            let said = said_before(&prompts);
            let _ = build_ask_argv(Path::new("/tmp/p"), &w, &said);
            let row = Row::from_iter([("text".to_owned(), json!(rng.text(12)))]);
            let _ = build_again_argv(Path::new("/tmp/p"), &row);
            let got = parse_heard_output(rng.range(2) as i32, &prompts);
            let _ = format_again_response(got);
            let edit = Edit::from_iter([
                ("track".to_owned(), json!(rng.text(8))),
                ("db".to_owned(), json!(rng.range(10))),
            ]);
            let _ = left_here(&[edit]);
        }
    }
}
