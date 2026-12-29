//! Shadow mode: beside each edit an agent makes, the small edit model says what it would have done.
//!
//! ```text
//! zpkt daw set SONG "Hats.volume=-9dB" --prompt "drop the hats 3 dB"
//! ```
//!
//! The agent's edit is made as always. The model reads each prompt at the same time, on the project as it was before the
//! edit. Its edits are printed after the daw's own output, as options. **They are never applied by themselves.**
//!
//! - **What needs a prompt:** `zpkt daw set` with an edit, and `zpkt daw render` with a variant. A command that only looks,
//!   or renders the song as it is, needs none.
//! - **Nothing waits for the model** but the options themselves: they get `WAIT` seconds once the daw is done. A model that
//!   is not there, or is late, gives no options. The edit is made all the same, and the prompt is written down.
//! - **What is written down:** `<data_dir>/daw/shadow.jsonl`, a line for each call, on this machine only: the prompts, the
//!   project as it was, which model answered, in which form and what it said, the options, and what the agent really did.
//! - **What it was for:** the person's message that led to the call is found in the agent's own transcript
//!   ([`crate::asked`]). All that came from one message goes into the log of plans together ([`crate::planlog`]).
//!
//! It is off unless `edit_model_shadow = true` is in `rig.toml`, because no model comes with zpkt.

use std::cell::RefCell;
use std::collections::HashMap;
use std::io::{Read, Seek, Write};
use std::os::fd::AsRawFd;
use std::sync::mpsc::{Receiver, channel};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use zpkt_base::json::{FILE, dumps};
use zpkt_base::rig::Rig;

use crate::no::{self, No};
use crate::project::{self, Project};
use crate::py::{self, Row};
use crate::say::Ask;
use crate::{asked, clock, files, model, orders, planlog, rx, say};

const WAIT: f64 = 4.0; // how long the options may still take once the daw is done
const FIND: f64 = 1.0; // and finding the message in the agent's transcript
const GIVE_UP: f64 = 20.0; // a model that is slower than this is not waited for by anybody
pub const HOW: &str =
    "what the edit should do, in plain words, one for each thing (\"lower the hats by 3 dB in bars 17 to 24\")";

/// What of the environment says which agent sent a command.
pub const AGENTS: [&str; 3] = ["ZPKT_APP_SESSION", "CLAUDE_CODE_SESSION_ID", "GEMINI_CLI"];

pub fn on() -> Result<bool, No> {
    Ok(Rig::now()?.edit_model_shadow)
}

/// A call of an agent's.
#[derive(Clone, Debug, Default)]
pub struct Call {
    /// The way it came: "cli" or "app".
    pub by: String,
    pub command: String,
    pub prompts: Vec<String>,
    /// The edits that it makes or tries, a list for each variant.
    pub did: Vec<Vec<String>>,
    /// The app's own session, where an agent of the app made the call.
    pub session: String,
    /// The environment of who sent the command: `AGENTS` of it.
    pub env: HashMap<String, String>,
}

/// `AGENTS` of this process's own environment.
pub fn sender() -> HashMap<String, String> {
    AGENTS.iter().filter_map(|name| Some(((*name).to_owned(), std::env::var(name).ok()?))).collect()
}

#[derive(Default)]
struct Seen {
    row: Row,
    options: Vec<Row>,
    before: Option<Project>,
    said: Option<Row>,
}

/// The model at work on the prompts of one call, in a thread of its own, while the daw does what it was told.
pub struct Beside {
    seen: Arc<Mutex<Seen>>,
    finds: Receiver<()>,
    works: Receiver<()>,
}

fn held(seen: &Mutex<Seen>) -> MutexGuard<'_, Seen> {
    seen.lock().unwrap_or_else(PoisonError::into_inner)
}

fn failed(prompt: &Value, why: &str) -> Row {
    orders::edit(json!({"prompt": prompt, "failed": why}))
}

impl Beside {
    pub fn start(call: &Call, find: impl FnOnce() -> Result<Project, No> + Send + 'static) -> Beside {
        let row = json!({"t": clock::stamp(), "by": call.by, "command": call.command, "prompts": call.prompts, "did": call.did});
        let late = call.prompts.iter().map(|p| failed(&json!(p), "the model was not done in time")).collect();
        let seen = Arc::new(Mutex::new(Seen { row: orders::edit(row), options: late, ..Seen::default() }));
        let ((told, finds), (done, works)) = (channel(), channel());
        let (all, own) = (seen.clone(), call.clone());
        thread::spawn(move || {
            let place = asked::place(&own.prompts, &own.session, &|name| own.env.get(name).cloned());
            let said = place.and_then(|place| asked::now(&place, None));
            if let Some(said) = &said {
                let _ = planlog::look_up(&py::said(said, "session"), &asked::person()); // then the log knows less
            }
            held(&all).said = said;
            let _ = told.send(());
        });
        let (all, did) = (seen.clone(), call.did.clone());
        thread::spawn(move || {
            if let Err(why) = work(&all, &did, find) {
                for option in &mut held(&all).options {
                    *option = failed(planlog::at(option, "prompt"), &why.to_string());
                }
            }
            let _ = done.send(());
        });
        Beside { seen, finds, works }
    }

    /// The daw is done. Answers the options, a row for each prompt, and writes the call down.
    pub fn done(self, worked: bool, kept: bool) -> Vec<Row> {
        let _ = self.works.recv_timeout(Duration::from_secs_f64(WAIT));
        let options = held(&self.seen).options.clone();
        let _ = self.finds.recv_timeout(Duration::from_secs_f64(FIND));
        let mut seen = held(&self.seen);
        seen.row.insert("worked".into(), worked.into());
        seen.row.insert("kept".into(), (kept && worked).into());
        seen.row.insert("options".into(), json!(options));
        if let Some(id) = seen.said.as_ref().map(|said| planlog::at(said, "id").clone()) {
            seen.row.insert("message".into(), id);
        }
        let _ = write(&seen.row); // an edit is not lost because its note is
        log(&seen.row, seen.said.as_ref(), seen.before.as_ref());
        let mut shown = options;
        for option in &mut shown {
            option.shift_remove("read");
            option.shift_remove("answer");
        }
        shown
    }
}

/// Ask the model about each prompt. Err: nobody could be asked at all.
fn work(seen: &Mutex<Seen>, did: &[Vec<String>], find: impl FnOnce() -> Result<Project, No>) -> Result<(), No> {
    let project = find()?;
    {
        let mut seen = held(seen);
        let edits = project.data.get("edits").cloned().unwrap_or(json!([]));
        let told = json!({"project": project.data["name"], "folder": project.dir, "set": project.data["source"]["sha"],
            "edits_before": edits, "mix": say::mix_of(&project)});
        seen.row.extend(orders::edit(told));
        seen.before = Some(project.clone());
    }
    // a line that is wrong, or names a stand-in, is nothing to hold the options against
    let theirs: Vec<Vec<Value>> = did.iter().filter_map(|lines| say::heard_as(&project, lines).ok()).collect();
    let rig = Rig::now()?;
    let name = model::whose(&rig);
    held(seen).row.insert("model".into(), name.clone().into());
    let first = {
        let asks = model::the_rigs(&rig, "", "", GIVE_UP)?;
        model::form(&rig, &|ask, form| asks(ask, form), &name)?
    };
    held(seen).row.insert("form".into(), if first.is_empty() { "zpkt daw" } else { "song spec" }.into());
    let prompts: Vec<Value> = held(seen).options.iter().map(|o| planlog::at(o, "prompt").clone()).collect();
    for (k, prompt) in prompts.iter().enumerate() {
        let made = option(&project, prompt.as_str().unwrap_or(""), &theirs, &first, &rig);
        held(seen).options[k] = made;
    }
    Ok(())
}

/// What the model makes of one prompt: `lines` (an edit), `said` (why there is none) or `failed` (no model).
fn option(project: &Project, prompt: &str, theirs: &[Vec<Value>], first: &str, rig: &Rig) -> Row {
    let (began, heard) = (Instant::now(), RefCell::new(Row::new()));
    let asks = |ask: &Ask, form: &Value| {
        let read = match ask {
            Ask::Text(text) => json!(text),
            Ask::Messages(all) => all.iter().map(|(role, text)| json!({"role": role, "content": text})).collect(),
        };
        heard.borrow_mut().insert("read".into(), read);
        let answer = model::the_rigs(rig, "", "", GIVE_UP)?(ask, form)?;
        heard.borrow_mut().insert("answer".into(), answer.clone().into());
        Ok(answer)
    };
    let made = say::understood(project, prompt, &asks, first).and_then(|lines| {
        let mine = say::heard_as(project, &lines)?;
        let same = theirs.iter().any(|other| say::all_alike(&mine, other));
        Ok(json!({"prompt": prompt, "lines": lines, "same_as_yours": same}))
    });
    let mut out = orders::edit(made.unwrap_or_else(|no| {
        let what = if no.is_an_answer() { "said" } else { "failed" };
        json!({"prompt": prompt, what: no.to_string()})
    }));
    out.insert("seconds".into(), py::round(began.elapsed().as_secs_f64(), 2).into());
    out.extend(heard.into_inner());
    out
}

/// The call in the log of plans. An edit is not lost because this one fails either, but it says so.
fn log(row: &Row, said: Option<&Row>, before: Option<&Project>) {
    let written = || -> Result<(), No> {
        let after = match before.filter(|_| py::yes(row, "kept")) {
            Some(before) => Project::load(&before.dir)?.data["edits"].clone(),
            None => Value::Null,
        };
        let after: Vec<String> = after.as_array().into_iter().flatten().map(py::text_of).collect();
        planlog::called(row, said, before, &after).map(|_| ())
    };
    if let Err(why) = written() {
        eprintln!("the log of plans could not take this call: {why}");
    }
}

fn write(row: &Row) -> Result<(), No> {
    let home = crate::home()?;
    std::fs::create_dir_all(&home)?;
    files::add(&home.join("shadow.jsonl"), std::slice::from_ref(row))
}

// ---- the command line -----------------------------------------------------------------------------------------------

/// `shlex.quote`.
pub fn quoted(word: &str) -> String {
    let plain = |c: char| c.is_ascii_alphanumeric() || "_@%+=:,./-".contains(c);
    if !word.is_empty() && word.chars().all(plain) {
        word.into()
    } else {
        format!("'{}'", word.replace('\'', "'\"'\"'"))
    }
}

/// `shlex.join`.
pub fn joined<'a>(words: impl IntoIterator<Item = &'a str>) -> String {
    words.into_iter().map(quoted).collect::<Vec<_>>().join(" ")
}

/// The options as an agent reads them under the daw's own output.
pub fn said(options: &[Row], project: &str) -> String {
    let why: Vec<Option<String>> = options.iter().map(|o| o.get("failed").map(py::text_of)).collect();
    if let Some(why) = why.into_iter().collect::<Option<std::collections::BTreeSet<String>>>() {
        let why = why.into_iter().collect::<Vec<_>>().join("; ");
        return format!("the edit model gave no options: {why}. The prompt is written down.");
    }
    let mut out = vec!["the edit model's options (not applied):".to_owned()];
    for (n, option) in options.iter().enumerate() {
        let prompt = py::said(option, "prompt");
        out.push(format!("  {}. \"{prompt}\"", n + 1));
        let Some(lines) = option.get("lines").and_then(Value::as_array) else {
            let why = Some(py::said(option, "said")).filter(|why| !why.is_empty());
            out.push(format!("     none: {}", why.unwrap_or_else(|| py::said(option, "failed"))));
            continue;
        };
        let lines: Vec<String> = lines.iter().map(py::text_of).collect();
        out.extend(lines.iter().map(|line| format!("     {line}")));
        if py::yes(option, "same_as_yours") {
            out.push("     the same as yours".into());
        } else {
            let all = lines.join("; ");
            let hear = ["zpkt", "daw", "render", project, "--variant", &all, "--prompt", &prompt];
            out.push(format!("     to hear it: {}", joined(hear)));
        }
    }
    out.join("\n")
}

/// What a `zpkt daw` command line says, as far as shadow mode needs it.
#[derive(Clone, Debug, Default)]
pub struct Line {
    /// "set", "render", or another one.
    pub command: String,
    pub project: String,
    pub edit: Vec<String>,
    pub vary: Vec<String>,
    pub variant: Vec<String>,
    pub prompt: Vec<String>,
    pub clear: bool,
    pub as_json: bool,
    /// All of it, behind `zpkt daw`.
    pub argv: Vec<String>,
}

impl Line {
    /// The edits that it makes or tries, a list for each variant. None: there is nothing to ask the model.
    fn did(&self) -> Vec<Vec<String>> {
        let arrange = rx!(r"^(.+?):\s+(cut|move|copy|audio|notes|clips)\b");
        let trimmed = |text: &str, by: char| -> Vec<String> {
            text.split(by).map(str::trim).filter(|part| !part.is_empty()).map(str::to_owned).collect()
        };
        let mut did = match self.command.as_str() {
            "set" => {
                // "Hats: clips" only lists them
                let lists = |line: &&String| arrange.find(line).is_some_and(|hit| hit.at(2) == "clips");
                vec![self.edit.iter().filter(|line| !lists(line)).cloned().collect()]
            }
            "render" => {
                let whole = self.variant.iter().filter(|text| text.trim().to_lowercase() != "as is");
                let mut all: Vec<Vec<String>> = whole.map(|text| trimmed(text, ';')).collect();
                for text in &self.vary {
                    let (left, values) = text.split_once('=').unwrap_or((text, ""));
                    all.extend(values.split(',').map(|value| vec![format!("{}={}", left.trim(), value.trim())]));
                }
                all
            }
            _ => vec![],
        };
        did.retain(|lines: &Vec<String>| !lines.is_empty());
        did
    }
}

enum Watched {
    Nothing,
    Edit(Beside),
    /// `set --clear` needs no prompt, but it says what became of the edits before it.
    Dropped(Project, HashMap<String, String>),
}

/// Shadow mode around one command: `before` it, and `after` it.
pub struct Around {
    line: Line,
    watched: Watched,
}

impl Around {
    /// Err: this edit has no prompt, and is refused in these words.
    pub fn before(line: &Line, env: HashMap<String, String>) -> Result<Around, No> {
        let prompts: Vec<String> = line.prompt.iter().map(|p| py::spaced(p)).filter(|p| !p.is_empty()).collect();
        let (did, key) = (line.did(), line.project.clone());
        let around = |watched| Ok(Around { line: line.clone(), watched });
        if !on()? {
            return around(Watched::Nothing);
        }
        if prompts.is_empty() && did.is_empty() {
            let before = if line.clear { project::find(&key).ok() } else { None };
            let edited = |project: &Project| py::truthy(&project.data["edits"]);
            return around(before.filter(edited).map_or(Watched::Nothing, |before| Watched::Dropped(before, env)));
        }
        if prompts.is_empty() {
            let words = ["zpkt", "daw"].into_iter().chain(line.argv.iter().map(String::as_str));
            let example = joined(words.chain(["--prompt", "lower the hats by 3 dB"]));
            return no::project(format!("shadow mode: this edit needs --prompt, {HOW}. As in: {example}"));
        }
        let call = Call { by: "cli".into(), command: line.command.clone(), prompts, did, session: String::new(), env };
        let before = if line.command == "set" { project::find(&key).ok() } else { None }; // read before it is edited
        around(Watched::Edit(Beside::start(&call, move || before.map_or_else(|| project::find(&key), Ok))))
    }

    /// The command is done, with this code. `held`: what it wrote, where that was JSON and was held back. Answers what is
    /// still to be printed.
    pub fn after(self, code: i32, held: &str) -> String {
        match self.watched {
            Watched::Nothing => held.to_owned(),
            Watched::Dropped(before, env) => {
                if code == 0 {
                    log_dropped(&before, &env);
                }
                held.to_owned()
            }
            Watched::Edit(beside) => {
                let options = beside.done(code == 0, self.line.command == "set");
                if self.line.as_json
                    && let Ok(Value::Object(mut answer)) = serde_json::from_str(held)
                {
                    answer.insert("edit_model".into(), json!(options));
                    return dumps(&Value::Object(answer), FILE) + "\n";
                }
                format!("{held}{}\n", said(&options, &self.line.project))
            }
        }
    }

    /// Does the command's own output have to be held back, so that the options go into it?
    pub fn holds(&self) -> bool {
        self.line.as_json && matches!(self.watched, Watched::Edit(_))
    }
}

fn log_dropped(before: &Project, env: &HashMap<String, String>) {
    let row = json!({"by": "cli", "command": "set --clear", "prompts": [], "did": [], "worked": true, "kept": true,
        "project": before.data["name"], "folder": before.dir, "edits_before": before.data["edits"]});
    let place = asked::place(&[], "", &|name| env.get(name).cloned());
    let said = place.and_then(|place| asked::now(&place, None));
    log(&orders::edit(row), said.as_ref(), Some(before));
}

/// Around a `zpkt daw` command that runs in this process: refuse an edit that has no prompt, and print the model's options
/// after it. Answers the command's code.
pub fn beside(line: &Line, run: impl FnOnce() -> i32) -> i32 {
    let around = match Around::before(line, sender()) {
        Ok(around) => around,
        Err(why) => {
            eprintln!("{why}");
            return 1;
        }
    };
    let (code, held) = if around.holds() { quietly(run) } else { (run(), String::new()) };
    print!("{}", around.after(code, &held));
    let _ = std::io::stdout().flush();
    code
}

/// Run something, and keep what it prints.
fn quietly(run: impl FnOnce() -> i32) -> (i32, String) {
    let name = std::env::temp_dir().join(format!("zpkt-{}-{}", std::process::id(), model::fresh()));
    let file = std::fs::File::options().read(true).write(true).create_new(true).open(&name);
    let _ = std::fs::remove_file(&name); // it is gone when nobody holds it any more
    let Ok(mut file) = file else { return (run(), String::new()) };
    let _ = std::io::stdout().flush();
    // SAFETY: `dup`, `dup2` and `close` take numbers of open files, and these two are open.
    let was = unsafe {
        let was = libc::dup(1);
        libc::dup2(file.as_raw_fd(), 1);
        was
    };
    let code = run();
    let _ = std::io::stdout().flush();
    // SAFETY: as above, and `was` is not used again.
    unsafe {
        libc::dup2(was, 1);
        libc::close(was);
    }
    let mut told = Vec::new();
    let _ = file.rewind().and_then(|()| file.read_to_end(&mut told));
    (code, String::from_utf8_lossy(&told).into_owned())
}
