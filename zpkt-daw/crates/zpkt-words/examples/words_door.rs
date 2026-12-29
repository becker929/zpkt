//! For `tests/daw/test_words_in_rust.py`: what Python asks here, a line of JSON for each call, and a line back.
//!
//! A line with "model" or "run" goes back to whoever asks, and their answer is the next line.

use std::collections::HashMap;
use std::io::{BufRead, Write};
use std::path::Path;

use serde_json::{Value, json};
use zpkt_words::planlog::{self, Book};
use zpkt_words::shadow::{self, Around, Line};
use zpkt_words::{
    No, Project, Row, adapters, asked, audible, by_agent, clock, commands, hear, locked, message, orders, say, say_daw,
    say_several, web, words,
};

fn put(row: &Value) {
    let mut out = std::io::stdout().lock();
    writeln!(out, "{row}").and_then(|()| out.flush()).expect("who asks is there");
}

fn get() -> Option<Value> {
    let mut line = String::new();
    let read = std::io::stdin().lock().read_line(&mut line).expect("who asks is there");
    (read > 0).then(|| serde_json::from_str(&line).expect("a line of JSON"))
}

fn texts(value: &Value) -> Vec<String> {
    value.as_array().into_iter().flatten().filter_map(Value::as_str).map(str::to_owned).collect()
}

fn rows(value: &Value) -> Vec<Row> {
    value.as_array().into_iter().flatten().filter_map(Value::as_object).cloned().collect()
}

fn sorted(all: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut all: Vec<String> = all.into_iter().collect();
    all.sort();
    all
}

fn said(said: &words::Said) -> Value {
    let numbers: Vec<Value> = said
        .numbers
        .iter()
        .map(|n| json!([n.value, n.unit, n.way, n.step, n.signed, sorted(n.near.clone()), sorted(n.about.clone())]))
        .collect();
    json!({
        "asked": said.asked, "text": said.text, "tracks": said.tracks,
        "alike": said.alike.iter().cloned().collect::<std::collections::BTreeMap<_, _>>(),
        "returns": said.returns, "numbers": numbers, "places": said.places, "goal": said.goal, "bars": said.bars,
        "words": sorted(said.words.clone()),
    })
}

fn step(step: &say::Step) -> Value {
    let size = |x: Option<f64>| x.map(|x| if x.is_finite() { json!(x) } else { json!("-inf") });
    json!([
        step.does,
        step.track,
        size(step.to),
        size(step.by),
        step.bars,
        step.send,
        step.db,
        size(step.begin),
        step.what,
        step.band,
        step.back,
        step.goal
    ])
}

fn why(no: &No) -> Value {
    let kind = match no {
        No::Unclear(_) => "unclear",
        No::CannotYet(_) => "cannot",
        No::Project(_) => "project",
        No::Form(_) => return json!({"no": "form"}),
    };
    json!({"no": kind, "why": no.to_string()})
}

fn several_of(row: &Value) -> say_several::Song {
    let held = |name: &str| row[name].as_object().cloned().unwrap_or_default().into_iter();
    let knobs = |devices: Value| {
        let devices = devices.as_object().cloned().unwrap_or_default();
        devices.into_iter().map(|(device, knobs)| (device, texts(&knobs))).collect()
    };
    say_several::Song {
        tracks: texts(&row["tracks"]),
        returns: texts(&row["returns"]),
        bars: row["bars"].as_i64().unwrap_or(1),
        sections: held("sections").filter_map(|(name, bars)| Some((name, orders::pair_of(&bars)?))).collect(),
        devices: held("devices").map(|(track, devices)| (track, knobs(devices))).collect(),
    }
}

fn knobs(row: &Value) -> say_several::Knobs {
    serde_json::from_value(row.clone()).unwrap_or_default()
}

fn answer(asked: &Value) -> Result<Value, No> {
    let project = || match asked.get("project") {
        Some(p) => Project { dir: p["dir"].as_str().unwrap_or("").into(), data: p["data"].clone() },
        None => orders::song_of(&asked["mix"].as_object().cloned().unwrap_or_default()),
    };
    let mix = || asked["mix"].as_object().cloned().unwrap_or_default();
    let text = asked["text"].as_str().unwrap_or("");
    let edit = || orders::edit(asked["edit"].clone());
    let yes = |name: &str| asked[name].as_bool() == Some(true);
    let model = |ask: &say::Ask, form: &Value| -> Result<String, No> {
        put(&json!({"model": match ask {
            say::Ask::Text(text) => json!(text),
            say::Ask::Messages(all) => json!(all.iter().map(|(role, text)| json!({"role": role, "content": text})).collect::<Vec<_>>()),
        }, "form": form}));
        Ok(get().and_then(|answer| answer["answer"].as_str().map(str::to_owned)).unwrap_or_default())
    };
    Ok(match asked["call"].as_str().unwrap_or("") {
        "song" => project().data,
        "stand_in" => Value::Object(orders::stand_in(text, texts(&asked["more"]))),
        "mix_of" => Value::Object(say::mix_of(&project())),
        "read" => said(&words::read(&project(), text)?),
        "find" => json!(words::find(text, &texts(&asked["names"])).iter().map(|s| &s.names).collect::<Vec<_>>()),
        "readings" => {
            let project = project();
            let rows = orders::readings(&project, &words::read(&project, text)?);
            json!(rows.iter().map(|r| json!([r.edits, r.lines, r.speaks, r.sure])).collect::<Vec<_>>())
        }
        "taken" => {
            let pieces = orders::taken(&project(), text, &texts(&asked["about"]), yes("all_of_it"));
            let told = |p: &orders::Piece| {
                json!({"text": p.text, "was": p.was, "why": p.why, "edits": p.edits, "wants": orders::wants(p),
                       "names": orders::names_of(p.said.as_ref()), "rows": p.rows.iter().map(|r| &r.whole).collect::<Vec<_>>()})
            };
            json!(pieces.iter().map(told).collect::<Vec<_>>())
        }
        "hear" => match hear::question(&project(), text, &texts(&asked["said"])) {
            None => Value::Null,
            Some(hear::Heard::Open(open)) => json!({"open": open}),
            Some(hear::Heard::Asked(found)) => found.json(),
        },
        "heard" => {
            let told = |one: &audible::Heard| json!([audible::spans(&one.bars), one.why, one.empty]);
            json!(audible::heard(&project()).iter().map(told).collect::<Vec<_>>())
        }
        "clauses" => json!(orders::clauses(text, &project())),
        "known_words" => json!(orders::known_words(text)),
        "examples_of" => {
            json!(orders::examples_of(&project(), text, &rows(&asked["edits"]), &texts(&asked["about"])))
        }
        "of_lines" => json!(orders::of_lines(&project(), &texts(&asked["lines"]), &mix())),
        "of_line" => Value::Object(orders::of_line(text, &mix())),
        "lines" => json!(orders::lines(&project(), &rows(&asked["edits"]))),
        "same" => json!(orders::same(&project(), &texts(&asked["one"]), &texts(&asked["other"]))),
        "checked" => Value::Object(orders::checked(&asked["edit"], &mix())?),
        "plain" => json!([orders::plain(&edit()), orders::sentence(&edit()), by_agent::who(&edit())]),
        "steps" => {
            let project = project();
            let read = words::read(&project, text)?;
            let answer = asked["answer"].as_str().unwrap_or("");
            let steps = if yes("first") {
                say::steps(&project, &read, answer)?
            } else {
                say_daw::steps(&read, answer, project.tempo())?
            };
            json!(steps.iter().map(step).collect::<Vec<_>>())
        }
        "asked" => {
            let project = project();
            let read = words::read(&project, text)?;
            json!([
                say_daw::prompt(&read),
                say_daw::schema(&read),
                say::schema(&read),
                say::prompt(&project, &read, "FIRST")?
            ])
        }
        "understood" => json!(say::understood(&project(), text, &model, asked["first"].as_str().unwrap_or(""))?),
        "message" => {
            let song = several_of(&asked["song"]);
            let message = message::Message::new(&song, text);
            let chars = |at: usize| message.text[..at].chars().count();
            let hits = message.hits.iter().map(|hit| json!([chars(hit.begin), chars(hit.end), hit.names]));
            let spots = message.spots.iter().map(|at| chars(at.start));
            json!([message.text, message.sections, spots.collect::<Vec<_>>(), hits.collect::<Vec<_>>()])
        }
        "plainly" => json!(message::plainly(text)),
        "near" => json!(message::near(text, asked["other"].as_str().unwrap_or(""))),
        "several" => {
            let song = several_of(&asked["song"]);
            let answer = asked["answer"].as_str().unwrap_or("");
            let read = match asked.get("project") {
                Some(_) => say_several::reading(&project(), &song, text, answer, &knobs(&asked["knobs"]))?,
                None => say_several::checked(&song, text, answer)?,
            };
            let made: Vec<Value> = read
                .made
                .iter()
                .map(|one| json!([one.edit, one.lines, one.why, say_several::as_said(&one.edit)]))
                .collect();
            json!([made, read.open])
        }
        "several_asked" => {
            let seen = say_several::shown(&several_of(&asked["song"]), text);
            json!([say_several::messages(&seen, text), say_several::schema(&seen)])
        }
        "clean" => json!([
            asked::clean(text),
            asked::typed(&asked["content"]),
            asked::asks_for_sound(text),
            asked::about_music(text),
            clock::of(&asked["content"]),
            planlog::role(text),
            locked::key(text),
            format!("{:?}", locked::Locked::now()?.side(text)).to_lowercase(),
        ]),
        "place" => {
            let env: HashMap<String, String> = serde_json::from_value(asked["env"].clone()).unwrap_or_default();
            let place = asked::place(&texts(&asked["prompts"]), "", &|name| env.get(name).cloned());
            json!(place.and_then(|place| asked::now(&place, asked["before"].as_f64())))
        }
        "steps_done" => {
            let ops = planlog::done_to(&rows(&asked["one"]), &rows(&asked["other"]))?;
            json!([ops, planlog::changed(&rows(&asked["one"]), &ops)?])
        }
        "state" => Value::Object(planlog::state(&project())),
        "look_up" => json!(planlog::look_up("", Path::new(text))?),
        "records" => json!(planlog::records(Book::Log)?),
        "shadow" => {
            let flag = |name: &str| asked[name].as_str().unwrap_or("").to_owned();
            let line = Line {
                command: flag("command"),
                project: flag("project_name"),
                edit: texts(&asked["edit"]),
                vary: texts(&asked["vary"]),
                variant: texts(&asked["variant"]),
                prompt: texts(&asked["prompt"]),
                clear: yes("clear"),
                as_json: yes("json"),
                argv: texts(&asked["argv"]),
            };
            let env: HashMap<String, String> = serde_json::from_value(asked["env"].clone()).unwrap_or_default();
            let around = Around::before(&line, env)?;
            let ran = {
                put(&json!({"run": true}));
                get().expect("an answer")
            };
            json!(around.after(ran["code"].as_i64().unwrap_or(1) as i32, ran["held"].as_str().unwrap_or("")))
        }
        "serve" => {
            let door = web::open(asked["port"].as_u64().unwrap_or(0) as u16)?;
            let port = door.local_addr()?.port();
            let app = asked["app"].as_str().and_then(|app| app.parse::<std::net::SocketAddr>().ok());
            let app = app.map(|app| Box::new(app) as Box<dyn web::App>);
            std::thread::spawn(move || web::Server::new(commands::mounts(vec![]), None, app).serve(&door));
            json!(port)
        }
        "said" => json!(shadow::said(&rows(&asked["options"]), text)),
        "adapters" => json!([
            adapters::mute_or_cut_beside(text, "mute"),
            adapters::mute_or_cut_beside(text, "cut"),
            adapters::masters_name(text, &texts(&asked["names"])),
        ]),
        other => return Err(No::Form(other.to_owned())),
    })
}

/// `words_door say SONG WORDS`, or `words_door round ...`: the command itself. The render only says how it was called.
fn say(argv: &[String]) -> i32 {
    let args = match zpkt_project::args::parse(argv) {
        Ok(args) => args,
        Err(stop) => return stop.told(),
    };
    let rig = zpkt_base::rig::Rig::now().expect("a rig that can be read");
    if args.command == "round" {
        return zpkt_words::rounds::round(&rig, &args);
    }
    zpkt_words::commands::say(&rig, &args, |argv| {
        println!("{argv:?}");
        0
    })
}

fn main() {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    if !argv.is_empty() {
        std::process::exit(say(&argv));
    }
    while let Some(asked) = get() {
        put(&json!({"done": answer(&asked).unwrap_or_else(|no| why(&no))}));
    }
}
