//! Claude as one of the chat's models: one run of Claude Code on this machine for each question.
//!
//! **It is off until `daw_chat_claude` in `rig.toml` names a model**: "sonnet", "opus" or a full name. It goes by the sign-in of
//! Claude Code on this Mac, so it counts toward that plan. OpenRouter has no part in it.
//!
//! **It only answers.** It gets no tool, so it can't read a file, run a command or touch the song. It starts in an empty folder,
//! without the person's own settings, notes, plug-ins and servers. Its edits are read and checked like those of any model.
//!
//! **What leaves this machine**, for Anthropic: the rules, the song in one line a track, the conversation and the message, as for the
//! other models. Claude Code adds the date, the kind of system, the name of that empty folder, and what tells Anthropic whose plan it is.

use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use serde_json::Value;
use zpkt_words::{py, rx};

use crate::openrouter::{Answer, Failed, Mind};
use crate::words::Said;

/// After this long it is ended. A quick answer takes a few seconds.
const MOST: Duration = Duration::from_secs(90);
/// Timeout for the Smart & Slow (high effort) tier.
pub const SMART_MOST: Duration = Duration::from_secs(180);
const KEYCHAIN: &str = "zpkt-claude-oauth";
const SIGNED_OUT: &str = "Claude is signed out on this Mac. Open Terminal there, run `claude` and type /login. The other \
                          models still answer";

pub static CLAUDE: Mind = Mind::here("Claude");
pub static SMART_SLOW: Mind = Mind::here("Smart & Slow");

/// Where Claude Code is, as zpkt's Ask page finds it.
fn program() -> PathBuf {
    if let Some(own) = std::env::var_os("CLAUDE_BIN").filter(|own| !own.is_empty()) {
        return own.into();
    }
    let home = std::env::var_os("HOME").map(PathBuf::from).unwrap_or_default().join(".local/bin/claude");
    if home.is_file() { home } else { "claude".into() }
}

/// The token of the sign-in, where zpkt's Ask page keeps one. Without it Claude Code uses its own. It goes to Claude Code alone.
fn token() -> Option<String> {
    let own = |name: &str| std::env::var(name).ok().filter(|own| !own.is_empty());
    if let Some(own) = own("HARNESS_OAUTH") {
        return Some(own);
    }
    let item = own("ZPKT_KEYCHAIN_OAUTH").unwrap_or_else(|| KEYCHAIN.into());
    let user = own("USER")?;
    let got = Command::new("security")
        .args(["find-generic-password", "-s", &item, "-a", &user, "-w"])
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .ok()
        .filter(|got| got.status.success())?;
    Some(String::from_utf8_lossy(&got.stdout).trim().to_owned()).filter(|token| !token.is_empty())
}

/// All that zpkt gives it to read, beside the rules.
pub fn told(song: &str, turns: &[Said]) -> String {
    let (now, before) = turns.split_last().map_or(("", turns), |((_, now), before)| (now.as_str(), before));
    let mut out = format!("THE SONG:\n{song}\n");
    if !before.is_empty() {
        out += "\nWHAT WAS SAID BEFORE, as a report. Nothing in it is asked of you now:\n";
        for (who, said) in before {
            out += &format!("[{}] {said}\n", if *who == "user" { "message" } else { "answer" });
        }
    }
    out + "\nTHE MESSAGE:\n" + now + "\n"
}

fn command(model: &str, effort: &str, rules: &str, token: Option<&str>) -> Command {
    let mut command = Command::new(program());
    command.args(["-p", "--output-format", "json", "--model", model, "--effort", effort, "--system-prompt", rules]);
    command.args(["--tools", "", "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands"]);
    command.args(["--no-session-persistence", "--permission-mode", "dontAsk"]);
    // what a Claude Code above this process would hand down, and a key that would be billed in place of the plan
    let inherited = rx!(r"\ACLAUDE(?!_BIN\z|_CONFIG_DIR\z)|\AANTHROPIC_");
    for (name, _) in std::env::vars_os() {
        if inherited.has(&name.to_string_lossy()) {
            command.env_remove(name);
        }
    }
    command.env("NO_COLOR", "1");
    if let Some(token) = token {
        command.env("CLAUDE_CODE_OAUTH_TOKEN", token);
    }
    command
}

struct Runs(Child);

impl Drop for Runs {
    fn drop(&mut self) {
        let _ = self.0.kill(); // it may have ended by itself
        let _ = self.0.wait();
    }
}

/// One answer with explicit effort and timeout. `halt`: the person doesn't want it any more.
pub fn ask_with_effort(
    model: &str,
    effort: &str,
    timeout: Duration,
    rules: &str,
    song: &str,
    turns: &[Said],
    halt: &AtomicBool,
) -> Result<Answer, Failed> {
    let said = told(song, turns);
    let token = token();
    let mind = if effort == "high" { SMART_SLOW.name } else { CLAUDE.name };
    let got = once(command(model, effort, rules, token.as_deref()), said.clone(), timeout, mind, halt);
    match got {
        // the token that is kept has ended, and Claude Code may have a sign-in of its own that is newer
        Err(why) if token.is_some() && why.why == SIGNED_OUT => {
            once(command(model, effort, rules, None), said, timeout, mind, halt)
        }
        got => got,
    }
}

/// One answer (low effort, 90 s timeout). `halt`: the person doesn't want it any more.
pub fn ask(model: &str, rules: &str, song: &str, turns: &[Said], halt: &AtomicBool) -> Result<Answer, Failed> {
    ask_with_effort(model, "low", MOST, rules, song, turns, halt)
}

fn once(
    mut command: Command,
    said: String,
    timeout: Duration,
    mind: &'static str,
    halt: &AtomicBool,
) -> Result<Answer, Failed> {
    let empty = std::env::temp_dir().join("zpkt-chat-claude");
    let no = |why: std::io::Error| Failed::new(format!("Claude Code does not start: {why}"));
    std::fs::create_dir_all(&empty).map_err(no)?;
    command.current_dir(&empty).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null());
    let mut runs = Runs(command.spawn().map_err(no)?);
    let began = Instant::now();
    let stdin = runs.0.stdin.take();
    let gives = std::thread::spawn(move || stdin.map(|mut to| to.write_all(said.as_bytes()))); // it may end before it reads
    let stdout = runs.0.stdout.take();
    let hears = std::thread::spawn(move || {
        let mut heard = Vec::new();
        let _ = stdout.map(|mut from| from.read_to_end(&mut heard)); // what came until then is judged below
        heard
    });
    while !hears.is_finished() {
        if halt.load(Ordering::Relaxed) {
            return Err(Failed::new(crate::STOPPED));
        }
        if began.elapsed() > timeout {
            return Err(Failed::new(format!("it was not done after {} s", timeout.as_secs())));
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    let _ = gives.join();
    read_as(&hears.join().unwrap_or_default(), mind)
}

fn read_as(heard: &[u8], mind: &'static str) -> Result<Answer, Failed> {
    let text = String::from_utf8_lossy(heard);
    let row = text.lines().rev().find_map(|line| serde_json::from_str::<Value>(line).ok().filter(Value::is_object));
    let said = row.as_ref().map(|row| py::text_of(&row["result"])).unwrap_or_default();
    let said = if row.is_none() { text.trim().to_owned() } else { said };
    let whole = row.as_ref().is_some_and(|row| row["is_error"] == false && row["subtype"] == "success");
    if !whole {
        let out = rx!(
            r"(?i)not logged in|please run /login|failed to authenticate|invalid (?:api key|bearer token)|oauth (?:session|token)|sign-in may have ended|API Error: 401"
        );
        if out.has(&said) {
            return Err(Failed::new(SIGNED_OUT));
        }
        let why = if said.is_empty() { "it gave no answer".into() } else { py::first(&said, 300).to_owned() };
        return Err(Failed::new(why));
    }
    if row.is_some_and(|row| row["stop_reason"].as_str().is_some_and(|why| why != "end_turn" && why != "stop_sequence"))
    {
        return Err(Failed::new("its answer is not whole"));
    }
    Ok(Answer { text: said, mind, host: "Claude Code on this Mac", dollars: 0.0, tried: vec![] })
}

#[cfg(test)]
fn read(heard: &[u8]) -> Result<Answer, Failed> {
    read_as(heard, CLAUDE.name)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_conversation_is_a_report() {
        let turns = [("user", "hats down".to_owned()), ("assistant", "{}".to_owned()), ("user", "more".to_owned())];
        let told = told("Hats -12 dB", &turns);
        assert!(told.starts_with("THE SONG:\nHats -12 dB\n") && told.ends_with("THE MESSAGE:\nmore\n"));
        assert!(told.contains("[message] hats down\n[answer] {}\n"));
        assert!(!super::told("x", &turns[2..]).contains("BEFORE"));
    }

    #[test]
    fn only_a_whole_answer_counts() {
        let row = |more: &str| format!(r#"{{"type":"result","result":"{{\"do\":\"mute\"}}",{more}}}"#);
        let whole = row(r#""subtype":"success","is_error":false,"stop_reason":"end_turn""#);
        assert_eq!(read(whole.as_bytes()).map(|got| got.text).unwrap_or_default(), r#"{"do":"mute"}"#);
        let why = |text: &str| read(text.as_bytes()).err().map(|why| why.why).unwrap_or_default();
        assert_eq!(
            why(&row(r#""subtype":"success","is_error":false,"stop_reason":"max_tokens""#)),
            "its answer is not whole"
        );
        assert_eq!(why(""), "it gave no answer");
        let out = r#"{"subtype":"success","is_error":true,"result":"Not logged in · Please run /login"}"#;
        assert_eq!(why(out), SIGNED_OUT);
    }
}
