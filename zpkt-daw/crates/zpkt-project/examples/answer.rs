//! For tests/daw/test_rust_project.py: one question of JSON a line, one answer of JSON a line. Each question names a
//! function and what it is given; the answer is `{"ok": ...}` or `{"no": "why not"}`.

use std::io::{BufRead, Write};
use std::path::Path;

use serde_json::{Value, json};
use zpkt_base::project::{list, number, text};
use zpkt_base::{Project, Result, plan};
use zpkt_project::args::{self, Given, Stop};
use zpkt_project::py::Num;
use zpkt_project::{edits, importer, lenient, logbook, notes, runs, substitute};

fn project(asked: &Value) -> Result<Project> {
    if asked["data"].is_object() {
        return Ok(Project { dir: text(asked, "dir").into(), data: asked["data"].clone() });
    }
    Project::load(text(asked, "dir"))
}

fn stages(track: &Value) -> Vec<Value> {
    let as_said = |stage: plan::Stage| {
        let by = if stage.ours { "ours" } else { "live" };
        json!({"by": by, "devices": stage.devices, "source": stage.source, "keys": stage.keys})
    };
    plan::stages(track).into_iter().map(as_said).collect()
}

fn told(given: &Given) -> Value {
    match given {
        Given::Nothing => Value::Null,
        Given::Yes(yes) => json!(yes),
        Given::Whole(number) => json!(number),
        Given::Number(number) => json!(number.to_string()), // JSON has no infinity
        Given::Text(text) => json!(text),
        Given::Texts(texts) => json!(texts),
    }
}

fn answer(asked: &Value) -> Result<Value> {
    let texts = |key: &str| -> Vec<String> {
        list(asked, key).iter().map(|line| line.as_str().unwrap_or("").to_owned()).collect()
    };
    let mut said = Vec::new();
    let mut log = |line: &str| said.push(line.to_owned());
    Ok(match text(asked, "do") {
        "import" => {
            let name = asked["name"].as_str();
            importer::from_als(Path::new(text(asked, "als")), text(asked, "to"), name)?.data
        }
        "save" => project(asked)?.save()?.to_string_lossy().into(),
        "stable" => importer::stable(text(asked, "xml").as_bytes()).into(),
        "apply" => edits::apply(&project(asked)?, &texts("lines"))?.data,
        "keep" => {
            let mut project = project(asked)?;
            edits::keep(&mut project, &texts("lines"))?;
            project.data
        }
        "args" => match args::parse(&texts("argv")) {
            Ok(args) => {
                let given = args.given.iter().map(|(name, given)| (name.clone(), told(given)));
                json!({"command": args.command, "given": given.collect::<serde_json::Map<_, _>>()})
            }
            Err(Stop::Help(text)) => json!({"out": text}),
            Err(Stop::Wrong(text)) => json!({"err": text}),
        },
        "rendered" => {
            let state = asked["state"].as_str();
            let span = (number(asked, "start"), number(asked, "end"));
            let (log, file) = (Path::new(text(asked, "log")), Path::new(text(asked, "file")));
            logbook::rendered(log, &project(asked)?, "Kick", file, state, span, asked["blocks"] == true)?
        }
        "run" => {
            // A run that says two lines, has a result, and ends well or not.
            runs::write_behind(asked["behind"] == true);
            let run = runs::Run::begin(&project(asked)?, "render", asked["asked"].clone())?;
            run.echo.store(false, std::sync::atomic::Ordering::Relaxed);
            texts("lines").iter().for_each(|line| run.log(line));
            run.result([("files", asked["asked"].clone()), ("none", lenient::number(f64::NEG_INFINITY))]);
            asked["failed"].as_str().map_or_else(|| run.done(), |why| run.failed(why));
            run.result([("measured", json!(0.25))]);
            runs::write_behind(false);
            run.id.clone().into()
        }
        "variants" => json!(edits::variants(&texts("vary"), &texts("variant"))?),
        "applied" => {
            let made = substitute::applied(&project(asked)?, &mut log)?;
            json!({"data": made.map(|made| made.data), "said": said})
        }
        "edited" => {
            let made = substitute::edited(&project(asked)?, &texts("lines"), &mut log)?;
            json!({"data": made.data, "said": said})
        }
        "plan" => {
            let project = project(asked)?;
            let mut heard: Vec<i64> = plan::heard(&project).into_iter().collect();
            heard.sort_unstable();
            let stages: Vec<_> = project.tracks().iter().map(stages).collect();
            json!({"coverage": plan::coverage(&project), "heard": heard, "stages": stages})
        }
        "track" => {
            // Everything that only looks at one track.
            let project = project(asked)?;
            let rows = project.tracks().iter().map(|track| {
                let clips = list(track, "clips");
                let notes = notes::expand(clips, Num::Float(1.0), Num::Float(9.5))?;
                let saved = importer::mixer_as_saved(&project, track).ok();
                Ok(json!({"listed": edits::listed(track), "notes": notes, "saved": saved}))
            });
            rows.collect::<Result<Vec<_>>>()?.into()
        }
        other => return Err(format!("nothing is called {other}").into()),
    })
}

fn main() {
    let mut out = std::io::stdout();
    for line in std::io::stdin().lock().lines().map_while(std::result::Result::ok) {
        let asked: Value = serde_json::from_str(&line).expect("a question is JSON");
        let said = match answer(&asked) {
            Ok(made) => json!({ "ok": made }),
            Err(why) => json!({ "no": why.to_string() }),
        };
        let _ = writeln!(out, "{said}").and_then(|()| out.flush());
    }
}
