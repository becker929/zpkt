//! Listening rounds: a person hears versions of a few bars side by side and picks one, with a word on why.
//!
//! A round asks one question. Its versions (A, B, C ...) differ in one thing. `zpkt daw round` makes one from files that
//! `zpkt daw` rendered: `new`, `take` for each version, `ready`, and `read`. The page `/rounds/` plays them at the same
//! point in time. What each one is stays hidden until the pick, so the pick is by ear. "=": no difference was heard.
//!
//! ```text
//! <step>/rounds/<NNN>/round.json          {n, set, question, bars, focus, versions: {A: {reveal, changed}}, state}
//! <step>/rounds/<NNN>/verdict.json        {pick, why, at, stats}
//! <step>/rounds/<NNN>/<key>/take.json     what was rendered and kept, and when
//! <step>/rounds/<NNN>/<key>/mix.wav       16-bit, for the phone, and packed as mix.flac
//! ```
//!
//! `<step>` is the folder that zpkt's app has for a set. The app reads and writes the same files (`zpkt.app.rounds`), and
//! makes rounds from Live. While it runs, its own page answers; `mounts` are for when it doesn't. The page says which set
//! it means with each sound and each pick, so a round of another set that gets ready meanwhile changes neither.

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{Value, json};
use zpkt_base::audio;
use zpkt_base::json::{FILE, dumps};
use zpkt_base::rig::{Rig, env, expanded};
use zpkt_project::args::Args;

use crate::no::{self, No};
use crate::orders::edit as row;
use crate::planlog::at;
use crate::py::{self, Row};
use crate::web::{Mount, Reply, Request};
use crate::{clock, flac, rx};

const KEYS: [&str; 9] = ["A", "B", "C", "D", "E", "F", "G", "H", "I"];
const SAME: &str = "=";
const MOST_BARS: i64 = 512;
/// The steps of a song's project, in their order (`zpkt.ableton_live.library.workflow`).
const STEPS: [&str; 7] = ["collage", "drums", "arrange", "kick", "mix", "master", "release"];

fn wrong<T>(why: impl Into<String>) -> Result<T, No> {
    no::project(why)
}

// ---- the files ------------------------------------------------------------------------------------------------------

/// Every set that a project names, with the folder of its step.
fn steps(rig: &Rig) -> Vec<(String, PathBuf)> {
    let folders = std::fs::read_dir(rig.projects()).into_iter().flatten().filter_map(|entry| Some(entry.ok()?.path()));
    let mut folders: Vec<PathBuf> = folders.filter(|folder| folder.is_dir()).collect();
    folders.sort();
    let mut out = Vec::new();
    for folder in folders {
        let name = folder.file_name().unwrap_or_default().to_string_lossy().into_owned();
        let told = std::fs::read_to_string(folder.join("project.toml")).ok();
        let told = told.filter(|_| rx!(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,47}\z").has(&name));
        let Some(told) = told.and_then(|told| told.parse::<toml::Table>().ok()) else { continue };
        let named = told.get("steps").and_then(toml::Value::as_table);
        for (step, one) in named.into_iter().flatten().filter(|(step, _)| STEPS.contains(&step.as_str())) {
            if let Some(set) = one.get("set").and_then(toml::Value::as_str).filter(|set| !set.is_empty()) {
                out.push((set.to_owned(), folder.join("steps").join(step)));
            }
        }
    }
    out
}

fn root(rig: &Rig, set: &str) -> PathBuf {
    let step = steps(rig).into_iter().find(|(known, _)| known == set).map(|(_, folder)| folder);
    step.unwrap_or_else(|| rig.sets_dir.join("collage").join(set)).join("rounds")
}

fn folder(root: &Path, n: i64) -> PathBuf {
    root.join(format!("{n:03}"))
}

fn read(file: &Path) -> Option<Row> {
    serde_json::from_slice(&std::fs::read(file).ok()?).ok()
}

fn write(file: &Path, value: &Row) -> Result<(), No> {
    std::fs::create_dir_all(file.parent().unwrap_or(file))?;
    Ok(zpkt_base::project::put_file(file, dumps(&Value::Object(value.clone()), FILE).as_bytes())?)
}

fn numbers(root: &Path) -> Vec<i64> {
    let names = std::fs::read_dir(root).into_iter().flatten().filter_map(Result::ok).filter(|e| e.path().is_dir());
    let mut all: Vec<i64> = names
        .filter_map(|entry| entry.file_name().to_str().filter(|n| n.bytes().all(|b| b.is_ascii_digit()))?.parse().ok())
        .collect();
    all.sort_unstable();
    all
}

fn load(root: &Path, n: i64) -> Result<Row, No> {
    let folder = folder(root, n);
    let Some(mut round) = read(&folder.join("round.json")) else { return wrong(format!("there is no round {n}")) };
    if let Some(verdict) = read(&folder.join("verdict.json")) {
        round.insert("verdict".into(), verdict.into());
    }
    Ok(round)
}

fn now() -> String {
    clock::stamp()[..19].to_owned()
}

fn versions(round: &Row) -> Vec<&String> {
    at(round, "versions").as_object().into_iter().flatten().map(|(key, _)| key).collect()
}

fn listed(round: &Row) -> String {
    versions(round).into_iter().cloned().collect::<Vec<_>>().join(", ")
}

/// A round as the page may show it: what each version is stays hidden until the pick.
fn public(mut round: Row) -> Row {
    if !round.contains_key("verdict") {
        for version in round.get_mut("versions").and_then(Value::as_object_mut).into_iter().flatten() {
            if let Some(version) = version.1.as_object_mut() {
                version.shift_remove("reveal");
                version.shift_remove("changed");
            }
        }
    }
    round
}

fn short(round: &Row) -> Value {
    let verdict = at(round, "verdict");
    let won = &at(round, "versions")[verdict["pick"].as_str().unwrap_or("")]["reveal"];
    json!({"n": at(round, "n"), "question": at(round, "question"), "state": at(round, "state"), "pick": verdict["pick"],
        "why": verdict["why"], "reveal": won})
}

// ---- making one -----------------------------------------------------------------------------------------------------

/// A new round of a set, building: {n, folder}.
fn create(rig: &Rig, set: &str, spec: &Row) -> Result<Row, No> {
    let question = at(spec, "question").as_str().unwrap_or("").trim();
    if question.is_empty() {
        return wrong("'question' is what the round asks, in a short sentence");
    }
    let bars = crate::orders::pair_of(at(spec, "bars"));
    let Some((first, last)) = bars.filter(|(first, last)| 1 <= *first && first <= last && *last <= MOST_BARS) else {
        return wrong("'bars' is [first, last], whole bars from 1");
    };
    let Some(given) = at(spec, "versions").as_object().filter(|all| (1..=KEYS.len()).contains(&all.len())) else {
        return wrong(format!("'versions' is 1 (a one-shot) to {} versions by key, A first", KEYS.len()));
    };
    let keys = &KEYS[..given.len()];
    if !given.keys().eq(keys) {
        return wrong(format!("the versions' keys are {}, in order", keys.join(", ")));
    }
    let mut kept = Row::new();
    for (key, version) in given {
        let reveal = version["reveal"].as_str().unwrap_or("").trim();
        if reveal.is_empty() {
            return wrong(format!("version {key} needs 'reveal': what it is, shown after the pick"));
        }
        let changed = version.as_object().map(|version| py::said(version, "changed")).unwrap_or_default();
        kept.insert(key.clone(), json!({"reveal": reveal, "changed": changed.trim()}));
    }
    let focus = Some(at(spec, "focus")).filter(|focus| py::truthy(focus)).cloned().unwrap_or(json!([]));
    let named = |track: &Value| track.as_str().is_some_and(|track| rx!(r"\A[A-Za-z0-9 ._-]{1,60}\n?\z").has(track));
    if !focus.as_array().is_some_and(|all| all.iter().all(named)) {
        return wrong("'focus' is a list of track names, each rendered alone as well");
    }
    let root = root(rig, set);
    let n = numbers(&root).last().map_or(0, |n| n + 1);
    let round = json!({"n": n, "set": set, "stage": py::said(spec, "stage"), "question": question, "bars": [first, last],
        "focus": focus, "versions": kept, "state": "building", "made": now()});
    write(&folder(&root, n).join("round.json"), &row(round))?;
    Ok(row(json!({"n": n, "folder": folder(&root, n)})))
}

fn plain(name: &str) -> String {
    rx!(r"[^A-Za-z0-9._-]+").sub(name, |_| "-".into())
}

/// Keep a version that was rendered: `files` are the mix and each track of the round's focus, over the round's bars.
/// `note` says how it was made, so it can be made again.
fn take(rig: &Rig, set: &str, n: i64, key: &str, files: &[(&str, PathBuf)], note: Row) -> Result<Row, No> {
    let root = root(rig, set);
    let round = load(&root, n)?;
    if !versions(&round).iter().any(|known| *known == key) {
        return wrong(format!("'key' is one of the round's versions: {}", listed(&round)));
    }
    if round.contains_key("verdict") {
        return wrong(format!("round {n} is picked already; start a new round"));
    }
    let focus = at(&round, "focus").as_array().into_iter().flatten().map(py::text_of);
    let wanted: Vec<String> = std::iter::once("mix".to_owned()).chain(focus).collect();
    if files.len() != wanted.len() || !wanted.iter().all(|what| files.iter().any(|(own, _)| own == what)) {
        return wrong(format!("a version is these files: {}", wanted.join(", ")));
    }
    let out = folder(&root, n).join(key);
    if out.exists() {
        std::fs::remove_dir_all(&out)?; // this version, as it was taken before
    }
    let mut kept = Row::new();
    for (what, from) in files {
        let name = if *what == "mix" { "mix.wav".into() } else { format!("{}.wav", plain(what)) };
        let seconds = phone_copy(from, &out.join(&name))?;
        kept.insert((*what).into(), json!({"file": name, "seconds": seconds, "source": from}));
    }
    let mut take = row(json!({"key": key, "files": kept, "set": set, "state": [], "by": "file", "at": now()}));
    let told = take.clone();
    take.extend(note);
    write(&out.join("take.json"), &take)?;
    Ok(told)
}

/// A 16-bit copy that the phone plays and loops without a gap, and the same samples packed, which the page asks for first.
/// Answers its length in seconds.
fn phone_copy(from: &Path, to: &Path) -> Result<f64, No> {
    let (sides, info) = audio::read_f64(from, 0, usize::MAX)?;
    // both as libsndfile makes them: it cuts for a WAV and rounds for a FLAC
    let cut = |x: &f64| ((x * 2f64.powi(31)).round_ties_even() as i32 >> 16) as i16;
    let rounded = |x: &f64| (x * 32768.0).round_ties_even() as i16;
    let packed: Vec<Vec<i16>> = sides.iter().map(|side| side.iter().map(rounded).collect()).collect();
    let sides: Vec<Vec<i16>> = sides.iter().map(|side| side.iter().map(cut).collect()).collect();
    let (channels, frames) = (sides.len() as u32, sides.first().map_or(0, Vec::len));
    let (rate, data) = (info.rate, channels * frames as u32 * 2);
    std::fs::create_dir_all(to.parent().unwrap_or(to))?;
    let mut wav = Vec::with_capacity(44 + data as usize);
    wav.extend(b"RIFF");
    wav.extend((36 + data).to_le_bytes());
    wav.extend(b"WAVEfmt ");
    for word in [16, 1 | (channels << 16), rate, rate * channels * 2, (channels * 2) | (16 << 16)] {
        wav.extend(word.to_le_bytes());
    }
    wav.extend(b"data");
    wav.extend(data.to_le_bytes());
    for frame in 0..frames {
        sides.iter().for_each(|side| wav.extend(side[frame].to_le_bytes()));
    }
    std::fs::write(to, wav)?;
    std::fs::write(to.with_extension("flac"), flac::packed(&packed, rate))?;
    Ok(py::round(frames as f64 / f64::from(rate), 3))
}

/// The round is ready to hear, and the phone is told.
fn ready(rig: &Rig, set: &str, n: i64, url: &str) -> Result<(), No> {
    let root = root(rig, set);
    let mut round = load(&root, n)?;
    let taken = |key: &&String| folder(&root, n).join(key).join("take.json").is_file();
    let missing: Vec<String> = versions(&round).into_iter().filter(|key| !taken(key)).cloned().collect();
    if !missing.is_empty() {
        return wrong(format!("version {} is not taken yet (round.take)", missing.join(", ")));
    }
    round.shift_remove("verdict");
    round.insert("state".into(), "ready".into());
    round.insert("ready".into(), now().into());
    write(&folder(&root, n).join("round.json"), &round)?;
    let how = if url.is_empty() {
        "Open the Rounds page in zpkt to listen and pick one."
    } else {
        "Tap to listen and pick one."
    };
    notify(&format!("zpkt: round {n} is ready to hear"), &format!("{}\n{how}", py::said(&round, "question")), url);
    Ok(())
}

/// A notification on the person's phone, through ntfy. The topic is read from this machine's Keychain each time, and never
/// written, said or put on a command line. Nothing happens without one, and nobody waits longer than ten seconds.
fn notify(title: &str, body: &str, url: &str) {
    use std::process::{Command, Stdio};
    let found = Command::new("security").args(["find-generic-password", "-s", "zpkt-ntfy-topic", "-w"]).output();
    let topic = found.ok().filter(|out| out.status.success());
    let topic = topic.and_then(|out| String::from_utf8(out.stdout).ok()).map(|topic| topic.trim().to_owned());
    let Some(topic) = topic.filter(|topic| !topic.is_empty()) else { return };
    let title: String = title.chars().map(|c| if c.is_ascii() { c } else { '?' }).collect();
    let quoted = |text: &str| text.replace('\\', "\\\\").replace('"', "\\\"").replace('\n', "\\n").replace('\r', "");
    let mut asks = format!("url = \"https://ntfy.sh/{}\"\ndata-binary = \"{}\"\n", quoted(&topic), quoted(body));
    let click = (!url.is_empty()).then(|| format!("Click: {url}"));
    for head in
        [format!("Title: {title}"), "Priority: default".into(), "Tags: headphones".into()].into_iter().chain(click)
    {
        asks += &format!("header = \"{}\"\n", quoted(&head));
    }
    let curl = Command::new("curl")
        .args(["--silent", "--max-time", "10", "--config", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
    if let Ok(mut curl) = curl {
        if let Some(mut to) = curl.stdin.take() {
            let _ = std::io::Write::write_all(&mut to, asks.as_bytes());
        }
        let _ = curl.wait();
    }
}

/// `zpkt daw round new | take | ready | read`.
pub fn round(rig: &Rig, args: &Args) -> i32 {
    match asked(rig, args) {
        Ok(made) => {
            println!("{}", dumps(&Value::Object(made), FILE));
            0
        }
        Err(why) => {
            eprintln!("zpkt daw round: {why}");
            1
        }
    }
}

fn asked(rig: &Rig, args: &Args) -> Result<Row, No> {
    let (set, rest) = (args.text("set").unwrap_or_default(), args.texts("rest"));
    let word = |k: usize| rest.get(k).ok_or_else(|| No::Form("something is missing: see zpkt daw round --help".into()));
    let number =
        || word(0)?.trim().parse::<i64>().map_err(|_| No::Form(format!("{} is no round's number", py::repr(&rest[0]))));
    let file = |text: &str| -> Result<Row, No> {
        let file = expanded(text, &env);
        let text = std::fs::read(&file).map_err(|why| No::Form(format!("{}: {why}", file.display())))?;
        serde_json::from_slice(&text).map_err(|why| No::Form(format!("{}: {why}", file.display())))
    };
    match args.text("verb").unwrap_or_default() {
        "new" => create(rig, set, &file(word(0)?)?),
        "take" => {
            let note = args.text("note").filter(|note| !note.is_empty()).map(file).transpose()?.unwrap_or_default();
            take(rig, set, number()?, word(1)?, &[("mix", expanded(word(2)?, &env))], note)
        }
        "ready" => {
            let n = number()?;
            ready(rig, set, n, args.text("url").unwrap_or_default())?;
            Ok(row(json!({"n": n, "state": "ready"})))
        }
        _ => {
            let (n, root) = (number()?, root(rig, set));
            while args.yes("wait") && !folder(&root, n).join("verdict.json").is_file() {
                std::thread::sleep(Duration::from_secs(2));
            }
            load(&root, n)
        }
    }
}

// ---- the page ---------------------------------------------------------------------------------------------------------

/// The page of rounds and what it asks. It shows the set whose round changed last. What else a page asks at the same
/// address is for zpkt's app.
pub fn mounts() -> Vec<(&'static str, Mount)> {
    vec![("/rounds", Box::new(page)), ("/api/command", Box::new(command))]
}

/// The set that a page means, with its rounds: the one it names, else the one whose round changed last.
fn meant(set: Option<&str>) -> Result<(String, PathBuf), No> {
    let rig = Rig::now()?;
    let all = sets(&rig);
    let one = match set.filter(|set| !set.is_empty()) {
        Some(set) => all.into_iter().find(|(known, _)| known == set),
        None => {
            all.into_iter().filter_map(|(set, root)| Some((changed(&root)?, set, root))).max().map(|one| (one.1, one.2))
        }
    };
    Ok(one.unwrap_or_default())
}

fn sets(rig: &Rig) -> Vec<(String, PathBuf)> {
    let loose = std::fs::read_dir(rig.sets_dir.join("collage")).into_iter().flatten().filter_map(Result::ok);
    let loose = loose.map(|entry| (entry.file_name().to_string_lossy().into_owned(), entry.path()));
    steps(rig).into_iter().chain(loose).map(|(set, folder)| (set, folder.join("rounds"))).collect()
}

fn changed(root: &Path) -> Option<std::time::SystemTime> {
    let n = *numbers(root).last()?;
    let files = ["round.json", "verdict.json"].map(|name| folder(root, n).join(name));
    files.iter().filter_map(|file| file.metadata().ok()?.modified().ok()).max()
}

fn page(asked: &Request) -> Result<Reply, No> {
    if !asked.looks() {
        return Ok(Reply::not_found());
    }
    if asked.rest.is_empty() {
        return Ok(Reply::page(include_str!("../../../../src/zpkt/app/static/rounds/index.html")));
    }
    // nothing but a version's own sounds
    let hit = rx!(r"\A/audio/(\d{3}/[A-I]/[A-Za-z0-9._-]+\.(wav|flac))\z").find(&asked.rest);
    let root = meant(asked.query.get("set").map(String::as_str))?.1;
    let sound = hit.map(|hit| (root.join(hit.at(1)), hit.at(2) == "flac"));
    let plain = |file: &Path| file.symlink_metadata().is_ok_and(|file| file.is_file());
    Ok(match sound.filter(|(file, _)| plain(file)) {
        Some((file, packed)) => Reply::new(200, std::fs::read(file)?, if packed { "audio/flac" } else { "audio/wav" }),
        None => Reply::not_found(),
    })
}

fn command(asked: &Request) -> Result<Reply, No> {
    if asked.method != "POST" || !asked.rest.is_empty() {
        return Ok(Reply::not_found());
    }
    let form = || No::Form("the body must be a JSON object".into());
    let body = asked.json(100_000).and_then(|body| body.as_object().cloned().ok_or_else(form));
    let kind = body.as_ref().ok().and_then(|body| at(body, "kind").as_str());
    let own = kind.is_some_and(|kind| ["round.read", "round.verdict"].contains(&kind));
    // Another command is the app's to do, and to say who may. So is one that a program sends.
    let of_the_app = |mut reply: Reply| {
        reply.for_the_app = !own || asked.header("Authorization").is_some();
        reply
    };
    if !asked.person() {
        let why = "a write as you needs a page this server served: reload the page";
        return Ok(of_the_app(Reply::error(401, why)));
    }
    let done = || -> Result<Row, No> {
        let body = body.clone()?;
        let args = at(&body, "args").as_object().cloned().unwrap_or_default();
        match at(&body, "kind").as_str() {
            Some("round.read") => all_rounds(&args),
            Some("round.verdict") => verdict(&args),
            _ => no::project("zpkt's app is not running, and only the app can do this"),
        }
    };
    Ok(match done() {
        Ok(row) => Reply::json(200, &Value::Object(row)),
        Err(why) => of_the_app(Reply::error(400, &why.to_string())),
    })
}

fn all_rounds(args: &Row) -> Result<Row, No> {
    let (set, root) = meant(at(args, "set").as_str())?;
    let known = numbers(&root);
    let rounds: Vec<Value> = known.iter().map(|n| Ok(short(&load(&root, *n)?))).collect::<Result<_, No>>()?;
    let n = args.get("n").map_or(known.last().copied(), py::int).filter(|n| known.contains(n));
    let one = n.map(|n| load(&root, n)).transpose()?.map(public);
    Ok(row(json!({"ok": true, "set": set, "rounds": rounds, "round": one})))
}

fn verdict(args: &Row) -> Result<Row, No> {
    let root = meant(at(args, "set").as_str())?.1;
    let Some(n) = py::int(at(args, "n")).filter(|n| *n >= 0) else { return wrong("'n' is a round's number") };
    let mut round = load(&root, n)?;
    let state = py::said(&round, "state");
    if state != "ready" {
        return wrong(format!("round {n} is {state}, not ready to pick"));
    }
    let pick = at(args, "pick").as_str().unwrap_or("");
    if pick != SAME && !versions(&round).iter().any(|key| *key == pick) {
        return wrong(format!("'pick' is one of {}, or {SAME} for no difference", listed(&round)));
    }
    let or = |name: &str, other: Value| Some(at(args, name)).filter(|v| py::truthy(v)).cloned().unwrap_or(other);
    let (why, stats) = (or("why", json!("")), or("stats", json!({})));
    let Some(why) = why.as_str().filter(|why| why.chars().count() <= 2000 && stats.is_object()) else {
        return wrong("'why' is a few words; 'stats' is what the page counted");
    };
    let verdict = json!({"pick": pick, "why": why.trim(), "at": now(), "who": "you", "stats": stats});
    write(&folder(&root, n).join("verdict.json"), &row(verdict.clone()))?;
    round.insert("state".into(), "picked".into());
    round.shift_remove("verdict");
    write(&folder(&root, n).join("round.json"), &round)?;
    round.insert("verdict".into(), verdict);
    Ok(row(json!({"ok": true, "round": public(round)})))
}
