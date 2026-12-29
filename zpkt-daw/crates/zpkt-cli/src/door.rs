//! The way to the process that keeps the plug-ins open: one line of JSON there, and a line back for each thing it says.
//! `zpkt.daw.keep` has the other side (`serve`).

use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};

use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use crate::settings::{self, Env};

/// `keep.DOOR`: a process that knows another door sends this one to Python.
const DOOR: u32 = 1;

/// Besides ZPKT_*: a setting, and what names the chat of the agent that runs this command (`zpkt.daw.asked`).
const SENT: [&str; 3] = ["ARRANGER_DATA", "CLAUDE_CODE_SESSION_ID", "GEMINI_CLI"];

/// Have a `zpkt daw` command run where the plug-ins are kept. Its exit code, or None: Python has to do it, because
/// nobody is there, or it is no command for that process. Nothing was printed then.
pub fn ask(bin: &Path, argv: &[String]) -> Option<i32> {
    if settings::off(&settings::env) || settings::env("PYTHONPATH").is_some() {
        return None; // PYTHONPATH: another zpkt than the one in this environment
    }
    let mut line = UnixStream::connect(address(&settings::env)?).ok()?;
    let sent = |name: &str| name.starts_with("ZPKT_") || SENT.contains(&name);
    let env: BTreeMap<String, String> = std::env::vars_os()
        .filter_map(|(name, value)| Some((name.into_string().ok()?, value.into_string().ok()?)))
        .filter(|(name, _)| sent(name))
        .collect();
    let cwd = std::env::current_dir().ok()?;
    let asked = json!({"door": DOOR, "bin": bin.to_str()?, "cwd": cwd.to_str()?, "argv": argv, "env": env});
    writeln!(line, "{asked}").ok()?;
    listen(BufReader::new(line), &mut std::io::stdout(), &mut std::io::stderr())
}

/// Print what is printed there, until the last word.
fn listen(said: impl BufRead, out: &mut impl Write, err: &mut impl Write) -> Option<i32> {
    for row in said.lines() {
        let Some(word) = row.ok().and_then(|row| serde_json::from_str::<Value>(&row).ok()) else { break };
        let printed = if let Some(text) = word["out"].as_str() {
            out.write_all(text.as_bytes()).and_then(|()| out.flush())
        } else if let Some(text) = word["err"].as_str() {
            err.write_all(text.as_bytes())
        } else {
            // "other": other code runs there; "yours": this one needs a process of its own.
            return word["exit"].as_i64().map(|code| code as i32);
        };
        if printed.is_err() {
            return Some(1); // who read this has gone; the render goes on, its files are kept
        }
    }
    let _ = writeln!(err, "zpkt daw keep ended in the middle of the render");
    Some(1)
}

/// `keep._address`: one for each user and data folder.
fn address(env: Env) -> Option<PathBuf> {
    let home = settings::data_dir(env)?.join("daw").canonicalize().ok()?;
    let name: String = Sha256::digest(home.to_str()?).iter().take(6).map(|byte| format!("{byte:02x}")).collect();
    // SAFETY: getuid only answers a number, and cannot fail.
    let user = unsafe { libc::getuid() };
    Some(settings::temp_dir(env).join(format!("zpkt-{user}-{name}.sock")))
}

#[cfg(test)]
mod tests {
    use super::listen;

    fn heard(said: &str) -> (Option<i32>, String, String) {
        let (mut out, mut err) = (Vec::new(), Vec::new());
        let code = listen(said.as_bytes(), &mut out, &mut err);
        (code, String::from_utf8(out).unwrap(), String::from_utf8(err).unwrap())
    }

    #[test]
    fn what_is_said_there_is_printed_here() {
        let said = "{\"out\": \"a\\u00e9\\n\"}\n{\"err\": \"b\"}\n{\"exit\": 3}\n{\"out\": \"late\"}\n";
        assert_eq!(heard(said), (Some(3), "aé\n".into(), "b".into()));
    }

    #[test]
    fn what_that_process_does_not_do_is_left_to_python() {
        for said in ["{\"other\": \"0123\"}\n", "{\"yours\": \"zpkt daw status\"}\n"] {
            assert_eq!(heard(said), (None, String::new(), String::new()));
        }
    }

    #[test]
    fn a_render_that_was_cut_off_fails() {
        let (code, out, err) = heard("{\"out\": \"a\"}\n");
        assert_eq!((code, out.as_str()), (Some(1), "a"));
        assert!(err.contains("ended in the middle"));
    }
}
