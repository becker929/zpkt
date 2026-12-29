//! The small edit model of this machine: one that a `llama-server` holds open, or a file that is read for each sentence.
//! And which form of question the model there was trained on.

use std::io::Read;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use serde_json::{Map, Value, json};
use zpkt_base::json::{FILE, dumps};
use zpkt_base::rig::{Rig, env, expanded};

use crate::no::{self, No};
use crate::project::{MAIN_ID, Project};
use crate::say::{self, Ask};
use crate::{home, net, py, rx, say_several};

/// A model that can be asked again and again.
pub type Asked = Box<dyn Fn(&Ask, &Value) -> Result<String, No> + Send + Sync>;

/// The rig's model: the one a server holds in memory (`edit_model_url`), else a file that is read each time. A `model`
/// that is named is always read from its file.
pub fn the_rigs(rig: &Rig, model: &str, device: &str, timeout: f64) -> Result<Asked, No> {
    if !rig.edit_model_url.is_empty() && model.is_empty() {
        return Ok(served(&rig.edit_model_url, timeout));
    }
    let file = if model.is_empty() { &rig.edit_model } else { model };
    local(file, &rig.edit_model_runner, device, timeout)
}

/// Which model answers: the file that the server at `edit_model_url` holds, else `edit_model`.
pub fn whose(rig: &Rig) -> String {
    let url = &rig.edit_model_url;
    if url.is_empty() {
        return rig.edit_model.clone();
    }
    let got = net::ask(&format!("{}/props", url.trim_end_matches('/')), None, Duration::from_secs(2)).ok();
    let told = got.and_then(|body| serde_json::from_slice::<Value>(&body).ok());
    told.and_then(|told| told.get("model_path").map(py::text_of)).unwrap_or_else(|| url.clone())
}

/// The model that a `llama-server` on this machine holds open: no file is read, so it answers sooner.
pub fn served(url: &str, timeout: f64) -> Asked {
    let (url, base) = (url.to_owned(), url.trim_end_matches('/').to_owned());
    Box::new(move |ask, form| {
        let (path, body) = match ask {
            // The server knows how its model is told several messages, and how it is told not to think first.
            Ask::Messages(all) => {
                let said: Vec<Value> = all.iter().map(|(role, text)| json!({"role": role, "content": text})).collect();
                let body = json!({"messages": said, "temperature": 0, "top_k": 1, "max_tokens": 1500, "cache_prompt": true,
                    "chat_template_kwargs": {"enable_thinking": false},
                    "response_format": {"type": "json_schema", "json_schema": {"name": "edits", "schema": form}}});
                ("/v1/chat/completions", body)
            }
            Ask::Text(text) => {
                let body = json!({"prompt": text, "json_schema": form, "temperature": 0, "top_k": 1, "n_predict": 256,
                    "cache_prompt": true, "stop": ["<|im_end|>"]});
                ("/completion", body)
            }
        };
        let trouble = |why: String| No::Project(format!("no answer from the edit model at {url}: {why}"));
        let sent = body.to_string();
        let got = net::ask(&format!("{base}{path}"), Some(&sent), Duration::from_secs_f64(timeout)).map_err(trouble)?;
        let got: Value = serde_json::from_slice(&got).map_err(|why| trouble(why.to_string()))?;
        let text = match ask {
            Ask::Messages(_) => got.pointer("/choices/0/message/content"),
            Ask::Text(_) => got.get("content"),
        };
        text.map(|text| py::text_of(text).trim().to_owned()).ok_or_else(|| trouble("it said nothing".into()))
    })
}

/// The program of this name, on the way that this machine looks for programs (`shutil.which`).
fn program(name: &Path) -> Option<PathBuf> {
    let runs = |file: &PathBuf| file.metadata().is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0);
    if name.components().count() > 1 {
        return Some(name.to_owned()).filter(runs);
    }
    std::env::split_paths(&std::env::var_os("PATH")?).map(|folder| folder.join(name)).find(runs)
}

/// The model on this machine: `runner` starts for each sentence, reads the file and answers.
fn local(model: &str, runner: &str, device: &str, timeout: f64) -> Result<Asked, No> {
    if model.is_empty() {
        return no::project("no model: set edit_model or edit_model_url in rig.toml (see zpkt.daw.say)");
    }
    let file = expanded(model, &env);
    if !file.is_file() {
        return no::project(format!("no model at {}: edit_model in rig.toml names it", file.display()));
    }
    let Some(program) = program(&expanded(runner, &env)) else {
        return no::project(format!("{runner} is not there: it comes with llama.cpp (brew install llama.cpp)"));
    };
    let (device, runner) = (device.to_owned(), runner.to_owned());
    Ok(Box::new(move |ask, form| {
        let Ask::Text(text) = ask else {
            return no::project("a model for several edits is asked through a llama-server: set edit_model_url");
        };
        let held = std::env::temp_dir().join(format!("zpkt-{}-{}.json", std::process::id(), fresh()));
        std::fs::write(&held, form.to_string())?;
        let mut asks = Command::new(&program);
        asks.arg("-m").arg(&file).arg("-jf").arg(&held);
        asks.args(["-no-cnv", "--no-display-prompt", "--temp", "0", "-n", "256"]);
        if !device.is_empty() {
            asks.args(["-dev", &device]);
        }
        let ran = within(asks.args(["-p", text]), timeout);
        let _ = std::fs::remove_file(&held);
        let Some((good, out, err)) = ran? else {
            return no::project(format!("the model did not answer within {} s", py::g(timeout)));
        };
        if !good {
            let err: Vec<char> = err.trim().chars().collect();
            let last: String = err[err.len().saturating_sub(300)..].iter().collect();
            return no::project(format!("{runner} failed: {last}"));
        }
        Ok(rx!(r"(?:\[end of text\]|<\|im_end\|>)\s*$").sub_first(out.trim(), |_| String::new()).trim().to_owned())
    }))
}

/// Run a program for so many seconds at most: did it end well, and what it wrote. None: it was still at it.
fn within(asks: &mut Command, seconds: f64) -> Result<Option<(bool, String, String)>, No> {
    let mut runs = asks.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
    let read = |from: Option<Box<dyn Read + Send>>| {
        std::thread::spawn(move || {
            let mut all = Vec::new();
            from.map(|mut from| from.read_to_end(&mut all));
            String::from_utf8_lossy(&all).into_owned()
        })
    };
    let out = read(runs.stdout.take().map(|from| Box::new(from) as _));
    let err = read(runs.stderr.take().map(|from| Box::new(from) as _));
    let ends = Instant::now() + Duration::from_secs_f64(seconds);
    let good = loop {
        if let Some(status) = runs.try_wait()? {
            break status.success();
        }
        if Instant::now() > ends {
            runs.kill()?;
            runs.wait()?;
            return Ok(None);
        }
        std::thread::sleep(Duration::from_millis(5));
    };
    Ok(Some((good, out.join().unwrap_or_default(), err.join().unwrap_or_default())))
}

/// Twelve letters that nobody has used yet (`uuid4().hex[:12]`).
pub fn fresh() -> String {
    let mut some = [0u8; 6];
    let read = std::fs::File::open("/dev/urandom").and_then(|mut from| from.read_exact(&mut some));
    if read.is_err() {
        some.copy_from_slice(&Instant::now().elapsed().as_nanos().to_le_bytes()[..6]);
    }
    some.iter().map(|b| format!("{b:02x}")).collect()
}

/// Orders that a model of any form was trained on. The first form has no muting, and only the third two places.
const TRIED: [(&str, &str); 5] = [
    ("lower the Hats by 3 dB", "Hats.volume=-9dB"),
    ("set the Clap to -7 dB", "Clap.volume=-7dB"),
    ("pan the Hats 30% left", "Hats.pan=-0.3"),
    ("mute the Clap", "Clap.on=false"),
    (
        "mute the Hats in bars 9 to 16 and the Clap in bars 33 to 40",
        "Hats.on@ 0:on 32:off 64:on; Clap.on@ 0:on 128:off 160:on",
    ),
];

pub fn two_tracks() -> Project {
    let track = |ident: i64, name: &str, kind: &str| {
        let clip = json!({"kind": "midi", "name": name, "start": 0.0, "end": 256.0, "loop_start": 0.0, "loop_end": 256.0,
            "start_rel": 0.0, "loop_on": false, "notes": []});
        json!({"id": ident, "name": name, "kind": kind, "group": -1, "out": "main", "volume": zpkt_dsp::pow(10.0, -6.0 / 20.0),
            "pan": 0.0, "on": true, "xml": "", "flags": [], "sends": [], "devices": [],
            "clips": if kind == "midi" { vec![clip] } else { vec![] }})
    };
    let tracks = [track(1, "Hats", "midi"), track(2, "Clap", "midi"), track(MAIN_ID, "Main", "main")];
    let data = json!({"version": 1, "name": "tried", "tempo": 120.0, "tracks": tracks, "source": {}});
    Project { dir: "/nowhere".into(), data }
}

/// The opening sentence that the model at `edit_model_url` reads: `edit_model_prompt` for the first form, "" for the
/// second, `say_several::FIRST` for the third. Somebody else may load another model there at any time, and in the wrong
/// form its answers mean nothing. So each model is tried once on the orders above, in every form, and what it reads is
/// written down. A model that reads none is no model for `zpkt daw`, and that is said.
pub fn form(rig: &Rig, model: say::Model, name: &str) -> Result<String, No> {
    if rig.edit_model_url.is_empty() {
        return Ok(rig.edit_model_prompt.clone()); // a file of the rig's own, set beside its sentence
    }
    let mut name = if name.is_empty() { whose(rig) } else { name.to_owned() };
    let plain = name.split(' ').next().unwrap_or("").to_owned();
    if let Ok(stamp) = std::fs::metadata(&name) {
        let nanos = i128::from(stamp.mtime()) * 1_000_000_000 + i128::from(stamp.mtime_nsec());
        name = format!("{name} {} {nanos}", stamp.size()); // trained again under the same name
    }
    let file = home()?.join("edit-model-forms.json");
    let held = std::fs::read_to_string(&file).unwrap_or_default();
    let mut held: Map<String, Value> = serde_json::from_str(&held).unwrap_or_default();
    let forms = crate::words::once([rig.edit_model_prompt.as_str(), "", say_several::FIRST]);
    if let Some(known) = held.get(&name).and_then(Value::as_str).filter(|known| forms.contains(known)) {
        return Ok(known.to_owned());
    }
    let song = two_tracks();
    let (mut best, mut most) = ("", 0);
    for first in forms {
        let mut right = 0;
        for (asked, line) in TRIED {
            match say::understood(&song, asked, model, first) {
                Ok(made) => right += i32::from(made.join("; ") == line),
                Err(why) if why.is_an_answer() => {}
                Err(why) => return Err(why),
            }
        }
        if right > most {
            (best, most) = (first, right); // of two that are as good, the one that is set
        }
    }
    if most < 2 {
        return no::project(format!("the model there does not read what zpkt daw writes: {plain}"));
    }
    held.insert(name, best.into());
    std::fs::create_dir_all(home()?)?;
    zpkt_base::project::put_file(&file, dumps(&Value::Object(held), FILE).as_bytes())?;
    Ok(best.to_owned())
}
