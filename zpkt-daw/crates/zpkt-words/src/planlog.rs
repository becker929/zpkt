//! The log of plans: for each message of a person's, what was planned, what was done, and whether it was kept.
//!
//! A small model that plans has to learn from what happened here: a message, the steps that were made of it, what the
//! person changed about them, and what stayed in the song. Today an agent makes the plans, and its steps are the
//! `--prompt`s that shadow mode asks for ([`crate::shadow`]).
//!
//! ```text
//! <data_dir>/daw/plans/log.jsonl      a line for each thing that happened. Lines are only ever added
//! <data_dir>/daw/plans/tryout.jsonl   the same for invented messages: never one with the other
//! ```
//!
//! It stays on this machine, readable by its owner alone. Each line has `v` (the format's version), `e` (what happened)
//! and `t`. A message's id is on all that came from it, so ten commands for one message stay together. The kinds of line
//! are told in `zpkt.daw.planlog`, which reads the same files, as do the trainings.
//!
//! `records` puts them together, one record for each message. **What nobody knows is in `unknown`, and is not guessed.**

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

use serde_json::{Value, json};

use crate::asked::{self, Message};
use crate::model::fresh;
use crate::no::{self, No};
use crate::orders;
use crate::project::{Project, kind, list, named, number};
use crate::py::{self, Row};
use crate::words::BAR;
use crate::{clock, files, locked, rx, say};

const VERSION: i64 = 1;
const LAST: usize = 3; // edits before a message that go with it: "less" is about the one before
const SPANS: usize = 12; // stretches of bars that a track's playing is told in
pub const FATES: [&str; 7] =
    ["kept", "undone", "replaced", "wrong idea", "neither", "nothing to do", "not possible yet"];
/// What a tap on - or + changes about an edit.
const TAPPED: [&str; 8] = ["by", "to", "from", "far", "hz", "db", "goal", "bars"];

/// The log itself, and what was answered to invented messages.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Book {
    Log,
    Tryout,
}

fn file(book: Book) -> Result<PathBuf, No> {
    Ok(crate::home()?.join("plans").join(if book == Book::Log { "log.jsonl" } else { "tryout.jsonl" }))
}

fn row(of: Value) -> Row {
    orders::edit(of)
}

/// What happened, as it goes into the log.
pub fn is(event: &Row, what: &str) -> bool {
    event.get("e").is_some_and(|e| e == what)
}

pub fn at<'a>(event: &'a Row, name: &str) -> &'a Value {
    event.get(name).unwrap_or(&Value::Null)
}

pub fn add(events: Vec<Row>, book: Book) -> Result<(), No> {
    locked::home()?;
    let t = clock::stamp();
    let dated = events.into_iter().map(|event| {
        let mut all = row(json!({"v": VERSION, "t": t}));
        all.extend(event);
        all
    });
    files::add(&file(book)?, &dated.collect::<Vec<_>>())
}

/// What happened, with the answers that were taken back too.
pub fn all_events(book: Book) -> Result<Vec<Row>, No> {
    let mut rows = files::rows(&file(book)?);
    // a newer zpkt's lines are not for this one
    rows.retain(|row| row.get("v").is_none_or(|v| v.as_f64().is_some_and(|v| v <= VERSION as f64)));
    Ok(rows)
}

/// What happened, without the answers that were taken back.
pub fn events(book: Book) -> Result<Vec<Row>, No> {
    let mut rows = all_events(book)?;
    let back: Vec<Value> = rows.iter().filter(|e| is(e, "back")).map(|e| at(e, "answer").clone()).collect();
    rows.retain(|e| !is(e, "back") && !back.contains(at(e, "answer")));
    Ok(rows)
}

// ---- the song, small enough for a small model -----------------------------------------------------------------------

/// What a track is in the song, where its name says so. None: it doesn't.
pub fn role(name: &str) -> Option<&'static str> {
    let rules: [(&str, &rx::Rx); 15] = [
        ("kick", rx!(r"\b(?:kick|bd|bassdrum)\b")),
        ("sub", rx!(r"\b(?:sub|808)\b")),
        ("bass", rx!(r"\b(?:bass|reese|acid)\b")),
        ("hats", rx!(r"\b(?:hats?|hihats?|hh|oh|ch)\b")),
        ("clap", rx!(r"\b(?:claps?|snaps?)\b")),
        ("snare", rx!(r"\b(?:snares?|sd|rim\w*)\b")),
        ("cymbal", rx!(r"\b(?:rides?|crash(?:es)?|cymbals?)\b")),
        ("percussion", rx!(r"\b(?:perc\w*|toms?|shakers?|congas?|bongos?)\b")),
        ("vocal", rx!(r"\b(?:vocals?|vox|voice|chops?)\b")),
        ("pad", rx!(r"\b(?:pads?|strings?|atmos\w*|drone)\b")),
        ("lead", rx!(r"\b(?:leads?|melody|arps?|plucks?|stabs?|synths?|chords?|keys|piano)\b")),
        ("effect", rx!(r"\b(?:fx|risers?|sweeps?|noise|impacts?|downlifters?)\b")),
        ("reverb", rx!(r"\b(?:reverb|verb|hall|room|plate)\b")),
        ("delay", rx!(r"\b(?:delay|echo)\b")),
        ("drums", rx!(r"\b(?:drums?|beat|break\w*|loop)\b")),
    ];
    let words = rx!(r"[\W_\d]+").sub(&name.to_lowercase(), |_| " ".into());
    rules.into_iter().find(|(_, rule)| rule.has(&words)).map(|(what, _)| what)
}

/// The bars in which a track has clips, from 1, stretches that touch as one. It is the nearest thing to the song's
/// sections that a project has.
fn plays(track: &Value) -> Vec<[i64; 2]> {
    let mut clips: Vec<&Value> = list(track, "clips").iter().filter(|clip| !py::truthy(&clip["off"])).collect();
    clips.sort_by(|a, b| number(a, "start").total_cmp(&number(b, "start")));
    let mut spans: Vec<[i64; 2]> = Vec::new();
    for clip in clips {
        let begin = (number(clip, "start") / BAR).floor() as i64 + 1;
        let last = begin.max((number(clip, "end") / BAR).ceil() as i64);
        match spans.last_mut() {
            Some(span) if begin <= span[1] + 1 => span[1] = span[1].max(last),
            _ => spans.push([begin, last]),
        }
    }
    spans.truncate(SPANS);
    spans
}

/// The song in a few hundred words: its tempo and bars, and each track's part in it, level, pan, sends and bars.
pub fn state(project: &Project) -> Row {
    let mut mix = say::mix_of(project);
    let name_of = |id: &Value| project.tracks().iter().find(|t| py::equal(&t["id"], id)).map(|t| named(t).to_owned());
    let mut rows = mix.remove("tracks").and_then(|rows| rows.as_array().cloned()).unwrap_or_default();
    for (told, track) in rows.iter_mut().filter_map(Value::as_object_mut).zip(project.tracks()) {
        if kind(track) != "main" {
            let mut into = if py::truthy(&track["out"]) { py::text_of(&track["out"]) } else { String::new() };
            if into == "group" {
                into = name_of(&track["group"]).unwrap_or(into);
            } else if let Some(id) = into.strip_prefix("track:") {
                let id = id.split(':').next().and_then(|id| id.trim().parse::<i64>().ok());
                into = id.and_then(|id| name_of(&id.into())).unwrap_or(into);
            }
            told.insert("role".into(), json!(role(named(track))));
            told.insert("into".into(), json!(Some(into).filter(|into| !into.is_empty())));
            told.insert("on".into(), track.get("on").is_none_or(py::truthy).into());
        }
        if !matches!(kind(track), "return" | "main" | "group") {
            told.insert("plays".into(), json!(plays(track)));
        }
        if !py::yes(told, "moves") {
            told.shift_remove("moves");
        }
    }
    mix.insert("tracks".into(), rows.into());
    mix.insert("roles_from".into(), "the tracks' names".into());
    mix.insert("unknown".into(), json!(["sections", "audio stats"]));
    mix
}

// ---- a command of an agent's ----------------------------------------------------------------------------------------

/// What an edit line sets: "Hats.volume". A later one of the same takes its place. None: it adds to the others.
fn target(line: &str) -> Option<String> {
    let hit = rx!(r"\A\s*([^=@]+?)\s*[=@]").find(line)?;
    (!line.contains("+device")).then(|| hit.at(1).to_owned())
}

fn texts(value: &Value) -> Vec<String> {
    value.as_array().into_iter().flatten().map(py::text_of).collect()
}

fn made_by(call: &Row) -> Vec<String> {
    at(call, "did").as_array().into_iter().flatten().flat_map(texts).collect()
}

/// What this call shows about the kept edits before it: they are gone, or it sets the same thing again.
fn fates(before: &[Row], call: &Row) -> Vec<Row> {
    let told: HashSet<(String, String)> = before
        .iter()
        .filter(|e| is(e, "verdict"))
        .flat_map(|e| texts(at(e, "lines")).into_iter().map(|line| (py::text_of(at(e, "about")), line)))
        .collect();
    let mine: HashSet<String> = if py::yes(call, "kept") {
        made_by(call).iter().filter_map(|line| target(line)).collect()
    } else {
        HashSet::new()
    };
    let (then, after) = (texts(at(call, "edits_before")), texts(at(call, "edits_after")));
    let mut out = Vec::new();
    for e in before.iter().filter(|e| is(e, "call") && py::yes(e, "kept") && at(e, "folder") == at(call, "folder")) {
        let id = py::text_of(at(e, "id"));
        let (mut gone, mut cleared, mut again) = (vec![], vec![], vec![]);
        for line in made_by(e).into_iter().filter(|line| !told.contains(&(id.clone(), line.clone()))) {
            if !then.contains(&line) {
                gone.push(line);
            } else if !after.contains(&line) {
                cleared.push(line);
            } else if target(&line).is_some_and(|what| mine.contains(&what)) {
                again.push(line);
            }
        }
        for (what, some, who, how) in [
            ("undone", gone, "nobody knows", "the song no longer had it at the next command"),
            ("undone", cleared, "agent", "this command dropped it"),
            ("replaced", again, "agent", "a later command set the same thing again"),
        ] {
            if !some.is_empty() {
                out.push(row(json!({"e": "verdict", "about": at(e, "id"), "message": at(e, "message"), "what": what,
                    "by": who, "lines": some, "after": at(call, "id"), "how": how})));
            }
        }
    }
    out
}

/// Write down a command that shadow mode has just seen (its `seen`), and the message that it came from.
pub fn called(seen: &Row, said: Option<&Row>, before: Option<&Project>, edits_after: &[String]) -> Result<String, No> {
    let kept = events(Book::Log)?;
    let or_nothing = |name: &str| Some(at(seen, name)).filter(|v| py::truthy(v)).cloned().unwrap_or(json!([]));
    let message = said.map_or(Value::Null, |said| at(said, "id").clone());
    let folder = Some(py::said(seen, "folder")).filter(|f| !f.is_empty()).unwrap_or_else(|| py::said(seen, "project"));
    let prior = or_nothing("edits_before");
    let was_kept = py::yes(seen, "kept");
    let told = ["prompt", "lines", "said", "failed", "same_as_yours"];
    let options: Vec<Row> = or_nothing("options")
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_object)
        .map(|o| told.iter().filter_map(|name| Some(((*name).to_owned(), o.get(*name)?.clone()))).collect())
        .collect();
    let id = fresh();
    let call = row(json!({
        "e": "call", "id": id, "message": message, "by": "agent", "way": at(seen, "by"), "command": at(seen, "command"),
        "prompts": at(seen, "prompts"), "did": at(seen, "did"), "worked": py::yes(seen, "worked"), "kept": was_kept,
        "project": at(seen, "project"), "folder": folder, "edits_before": prior,
        "edits_after": if was_kept { json!(edits_after) } else { prior.clone() },
        "model": at(seen, "model"), "options": options,
    }));
    let mut new = Vec::new();
    if let Some(said) = said
        && !kept.iter().any(|e| is(e, "message") && *at(e, "id") == message)
    {
        new.push(message_event(said));
    }
    let known = kept.iter().any(|e| is(e, "song") && *at(e, "message") == message && *at(e, "folder") == folder);
    if let Some(before) = before
        && !(py::truthy(&message) && known)
    {
        let prior = prior.as_array().cloned().unwrap_or_default();
        new.push(row(
            json!({"e": "song", "message": message, "call": id, "project": at(&call, "project"), "folder": folder,
            "set": at(seen, "set"), "state": state(before), "last_edits": prior[prior.len().saturating_sub(LAST)..]}),
        ));
    }
    let fates = fates(&kept, &call);
    new.push(call);
    new.extend(fates);
    add(new, Book::Log)?;
    Ok(id)
}

fn message_event(said: &Row) -> Row {
    let mut event = row(json!({"e": "message"}));
    event.extend(said.clone());
    event
}

// ---- plans, and what a person says to them --------------------------------------------------------------------------

fn wrong<T>(why: impl Into<String>) -> Result<T, No> {
    no::project(why)
}

fn has_no_form() -> No {
    No::Form("this is no step".into())
}

pub fn edits_of(step: &Row) -> Vec<Row> {
    at(step, "edits").as_array().into_iter().flatten().filter_map(Value::as_object).cloned().collect()
}

/// Steps as the log keeps them: {"id", "text", "edits", "open"}. `edits` is empty and `open` says why, where a step has no
/// edit yet. `off`: it is in the plan and was switched off.
pub fn steps(given: &[Row]) -> Result<Vec<Row>, No> {
    let (mut out, mut ids) = (Vec::new(), HashSet::new());
    for (n, step) in given.iter().enumerate() {
        let id = Some(py::said(step, "id")).filter(|id| !id.is_empty()).unwrap_or_else(|| format!("s{}", n + 1));
        let text = py::spaced(&py::said(step, "text"));
        let edits = Some(at(step, "edits")).filter(|e| py::truthy(e)).cloned().unwrap_or(json!([]));
        let good = edits.as_array().ok_or_else(has_no_form)?.iter().all(|e| e.is_object() && py::truthy(&e["do"]));
        if text.is_empty() || !good || !ids.insert(id.clone()) {
            let n = n + 1;
            return wrong(format!(
                "step {n} is no step: it needs words, an id of its own, and edits that say what to do"
            ));
        }
        let open = if py::truthy(&edits) { Value::Null } else { at(step, "open").clone() };
        let mut kept = row(json!({"id": id, "text": text, "edits": edits, "open": open}));
        if py::yes(step, "off") {
            kept.insert("off".into(), true.into());
        }
        out.push(kept);
    }
    Ok(out)
}

/// A plan that was made for a message, as an event. `by`: "planner", "agent" or "person"; `name`: which model.
pub fn plan(id: &str, message: &str, by: &str, name: &str, made: &[Row]) -> Result<Row, No> {
    let steps = steps(made)?;
    Ok(row(json!({"e": "plan", "id": id, "message": message, "by": by, "name": name, "shown": true, "steps": steps})))
}

/// Is it a number, or for bars two whole ones in their order?
fn number_like(was: &Value, to: &Value) -> bool {
    match (was, to) {
        (Value::Array(_), Value::Array(to)) => {
            let pair: Vec<i64> = to.iter().filter_map(py::int).collect();
            to.len() == 2 && pair.len() == 2 && 1 <= pair[0] && pair[0] <= pair[1]
        }
        (was, to) => was.is_number() && to.is_number(),
    }
}

/// The steps after what a person did to them, and what they did, with what was there before (`was`).
///
/// ```text
/// {"do": "word", "step", "to"}                       other words; its edits were read anew by whoever calls this (`edits`)
/// {"do": "number", "step", "edit", "field", "to"}    a tap on - or +: the third edit's "by" is now -2. Its words follow
/// {"do": "off" or "on", "step"}                      switched off without taking it out
/// {"do": "remove", "step"}, {"do": "add", "step": {...}, "at"}, {"do": "move", "step", "at"}      places from 0
/// ```
pub fn changed(first: &[Row], ops: &[Row]) -> Result<(Vec<Row>, Vec<Row>), No> {
    let (mut now, mut done) = (steps(first)?, Vec::new());
    for op in ops {
        let what = at(op, "do").as_str().unwrap_or("");
        let place = |most: usize| at(op, "at").as_i64().map_or(most, |at| at.clamp(0, most as i64) as usize);
        if what == "add" {
            let place = place(now.len());
            let mut new = at(op, "step").as_object().ok_or_else(has_no_form)?.clone();
            if !py::yes(&new, "id") {
                new.insert("id".into(), new_id().into());
            }
            now.insert(place, new);
            now = steps(&now)?;
            done.push(row(json!({"do": "add", "step": now[place], "at": place})));
            continue;
        }
        let Some(k) = now.iter().position(|step| at(step, "id") == at(op, "step")) else {
            return wrong(format!("there is no step {} in this plan", py::repr_of(at(op, "step"))));
        };
        let id = at(&now[k], "id").clone();
        match what {
            "remove" => {
                let was = now.remove(k);
                done.push(row(json!({"do": what, "step": id, "was": was, "at": k})));
            }
            "move" => {
                let place = place(now.len() - 1);
                let one = now.remove(k);
                now.insert(place, one);
                done.push(row(json!({"do": what, "step": id, "was": k, "at": place})));
            }
            "off" | "on" => {
                now[k].shift_remove("off");
                if what == "off" {
                    now[k].insert("off".into(), true.into());
                }
                done.push(row(json!({"do": what, "step": id})));
            }
            "word" => {
                let was = json!({"text": at(&now[k], "text"), "edits": at(&now[k], "edits")});
                let mut new = now[k].clone();
                new.insert("text".into(), at(op, "to").clone());
                new.insert("edits".into(), at(op, "edits").clone());
                new.insert("open".into(), at(op, "open").clone());
                now[k] = steps(&[new])?.remove(0);
                let (to, edits) = (at(&now[k], "text"), at(&now[k], "edits"));
                done.push(row(json!({"do": what, "step": id, "was": was, "to": to, "edits": edits})));
            }
            "number" => {
                let (n, field, to) = (at(op, "edit").as_u64(), py::text_of(at(op, "field")), at(op, "to"));
                let mut edits = edits_of(&now[k]);
                let edit = n.and_then(|n| edits.get_mut(n as usize)).ok_or_else(has_no_form)?;
                let was = edit.get(&field).filter(|was| TAPPED.contains(&field.as_str()) && number_like(was, to));
                let Some(was) = was.cloned() else {
                    let (field, to) = (py::repr(&field), py::repr_of(to));
                    return wrong(format!("{field} is no number of this step, or {to} is none"));
                };
                done.push(row(json!({"do": what, "step": id, "edit": n, "field": field, "was": was, "to": to})));
                edit.insert(field, to.clone());
                if let [edit] = edits.as_slice() {
                    now[k].insert("text".into(), orders::sentence(edit).into()); // so its words say the same again
                }
                now[k].insert("edits".into(), json!(edits));
            }
            other => return wrong(format!("nobody can do {} to a step", py::repr(other))),
        }
    }
    Ok((now, done))
}

fn new_id() -> String {
    format!("n{}", &fresh()[..6])
}

/// An edit without what a tap can change.
fn untapped(edit: &Row) -> Value {
    Value::Object(
        edit.iter().filter(|(name, _)| !TAPPED.contains(&name.as_str())).map(|(k, v)| (k.clone(), v.clone())).collect(),
    )
}

/// What a person did to get from the one list of steps to the other, as `changed` takes it. A step without an id of the
/// first list is a new one.
pub fn done_to(first: &[Row], now: &[Row]) -> Result<Vec<Row>, No> {
    let ids: Vec<&Value> = first.iter().map(|step| at(step, "id")).collect();
    let mut goal: Vec<Row> = now.to_vec();
    for step in &mut goal {
        if !ids.contains(&at(step, "id")) {
            step.insert("id".into(), new_id().into());
        }
    }
    if goal.iter().map(|step| py::text_of(at(step, "id"))).collect::<HashSet<_>>().len() != goal.len() {
        return wrong("a step is in this plan twice");
    }
    let goal = steps(&goal)?;
    let there = |id: &Value| goal.iter().any(|step| at(step, "id") == id);
    let mut ops: Vec<Row> =
        ids.into_iter().filter(|id| !there(id)).map(|id| row(json!({"do": "remove", "step": id}))).collect();
    for (place, want) in goal.iter().enumerate() {
        let id = at(want, "id");
        let have = changed(first, &ops)?.0;
        let Some(old) = have.iter().find(|step| at(step, "id") == id) else {
            ops.push(row(json!({"do": "add", "step": want, "at": place})));
            continue;
        };
        if at(&have[place], "id") != id {
            ops.push(row(json!({"do": "move", "step": id, "at": place})));
        }
        let (was, new) = (edits_of(old), edits_of(want));
        let fields = |edit: &Row| edit.keys().cloned().collect::<HashSet<String>>();
        let alike = |(a, b): (&Row, &Row)| fields(a) == fields(b) && py::equal(&untapped(a), &untapped(b));
        if was.len() == new.len() && was.iter().zip(&new).all(alike) {
            for (k, (a, b)) in was.iter().zip(&new).enumerate() {
                for (field, to) in b.iter().filter(|(field, to)| !py::equal(at(a, field), to)) {
                    ops.push(row(json!({"do": "number", "step": id, "edit": k, "field": field, "to": to})));
                }
            }
        }
        let have = changed(first, &ops)?.0;
        let old = have.iter().find(|step| at(step, "id") == id).ok_or_else(has_no_form)?;
        if at(old, "text") != at(want, "text") || !py::equal(at(old, "edits"), at(want, "edits")) {
            ops.push(row(json!({"do": "word", "step": id, "to": at(want, "text"), "edits": at(want, "edits"),
                "open": at(want, "open")})));
        }
        if py::yes(old, "off") != py::yes(want, "off") {
            ops.push(row(json!({"do": if py::yes(want, "off") { "off" } else { "on" }, "step": id})));
        }
    }
    Ok(ops)
}

/// All that a person said to a plan at once.
pub struct Answer<'a> {
    pub plan: &'a str,
    pub steps: &'a [Row],
    pub what: &'a str,
    /// How it is known, as in "a tap on Keep".
    pub how: &'a str,
    pub words: &'a str,
    /// Versions that were heard side by side: {"id": a plan's or "as it was", "gain_db": what matched their loudness}.
    pub heard: &'a [Row],
    /// The one that they picked by ear; None: neither of them.
    pub picked: Option<&'a str>,
}

/// Write an answer down, as one that can be taken back: what they changed, which version they picked by ear, and the
/// verdict. Answers its id, the steps now, and what they changed.
pub fn answer(given: &Answer, book: Book) -> Result<Row, No> {
    let (kept, id) = (events(book)?, fresh());
    let own = kept.iter().find(|e| is(e, "plan") && at(e, "id") == given.plan);
    let Some(own) = own else { return wrong(format!("there is no plan {}", py::repr(given.plan))) };
    let first: Vec<Row> =
        at(own, "steps").as_array().into_iter().flatten().filter_map(Value::as_object).cloned().collect();
    let (message, words) = (at(own, "message"), asked::clean(given.words));
    let ops = done_to(&first, given.steps)?;
    let (now, done) = changed(&first, &ops)?;
    let mut new = Vec::new();
    if !ops.is_empty() || !given.words.is_empty() {
        new.push(
            json!({"e": "change", "plan": given.plan, "message": message, "by": "person", "ops": done, "steps": now,
            "words": words}),
        );
    }
    if given.heard.len() > 1 {
        let ids: Vec<String> = given.heard.iter().map(|h| py::text_of(at(h, "id"))).collect();
        let once: HashSet<&String> = ids.iter().collect();
        if once.len() != ids.len() || given.picked.is_some_and(|picked| !ids.iter().any(|id| id == picked)) {
            return wrong("a pick is between two versions or more, and names one of them or none");
        }
        let among: Vec<Value> = given
            .heard
            .iter()
            .zip(&ids)
            .map(|(h, id)| json!({"id": id, "gain_db": at(h, "gain_db"), "file": at(h, "file")}))
            .collect();
        new.push(json!({"e": "pick", "message": message, "among": among, "picked": given.picked, "by": "person", "how": "by ear"}));
    }
    if !FATES.contains(&given.what) || given.how.is_empty() {
        return wrong(format!("a verdict is one of {}, and says how it is known", FATES.join(", ")));
    }
    new.push(json!({"e": "verdict", "about": given.plan, "message": message, "what": given.what, "by": "person",
        "how": given.how, "words": words}));
    let with_id = |event: Value| {
        let mut event = row(event);
        event.insert("answer".into(), id.clone().into());
        event
    };
    add(new.into_iter().map(with_id).collect(), book)?;
    Ok(row(json!({"answer": id, "steps": now, "ops": done})))
}

/// The last answer no longer counts. Its lines stay in the file. Answers its verdict.
pub fn take_back(book: Book) -> Result<Option<Row>, No> {
    let last = events(book)?.into_iter().rfind(|e| py::yes(e, "answer"));
    if let Some(last) = &last {
        add(vec![row(json!({"e": "back", "answer": at(last, "answer")}))], book)?;
    }
    Ok(last)
}

// ---- what can be looked up later ------------------------------------------------------------------------------------

/// Find what was not known when it happened: the person's next words, the messages that led to no edit, and the message of
/// a call that had none. With a `session`, only what was said there. Answers how much it found.
pub fn look_up(session: &str, home: &Path) -> Result<usize, No> {
    let (kept, mut new) = (events(Book::Log)?, Vec::new());
    let of = |what: &'static str, name: &'static str| {
        kept.iter().filter(move |e| is(e, what)).map(move |e| py::text_of(at(e, name)))
    };
    let told: HashSet<String> = of("next", "message").collect();
    let mut known: HashSet<String> = of("message", "id").collect();
    let calls = || kept.iter().filter(|e| is(e, "call"));
    let songs: HashMap<String, &Value> =
        calls().filter(|e| py::yes(e, "message")).map(|e| (py::text_of(at(e, "message")), at(e, "project"))).collect();
    let next =
        |message: &Value, then: &Message| row(json!({"e": "next", "message": message, "words": asked::short(then)}));
    for e in kept.iter().filter(|e| is(e, "message")) {
        let (id, own) = (py::text_of(at(e, "id")), py::said(e, "session"));
        if told.contains(&id) || !(session.is_empty() || session == own) {
            continue;
        }
        let Some(place) = asked::again(&py::said(e, "source"), &own, home) else { continue };
        let later = asked::since(&place, &id);
        let Some(first) = later.first() else { continue };
        new.push(next(at(e, "id"), first));
        // the last one may still lead to an edit. What is about no music at all is not written down
        for (n, message) in later[..later.len() - 1].iter().enumerate() {
            let said = asked::kept(&place, message, &later[n.saturating_sub(3)..n]);
            if !asked::about_music(&message.text) || !known.insert(py::text_of(at(&said, "id"))) {
                continue;
            }
            let song = songs.get(&id).copied().filter(|song| py::truthy(song)).unwrap_or(at(e, "project"));
            let mut event = message_event(&said);
            event.insert("asks_for_sound".into(), asked::asks_for_sound(&message.text).into());
            event.insert("project".into(), song.clone());
            new.push(event);
            new.push(next(at(&said, "id"), &later[n + 1]));
        }
    }
    let linked: HashSet<String> = of("link", "call").collect();
    for e in calls().filter(|_| session.is_empty()) {
        if py::yes(e, "message") || linked.contains(&py::text_of(at(e, "id"))) || at(e, "way") != "cli" {
            continue;
        }
        let t = clock::of(at(e, "t"));
        if t <= clock::now() - asked::RECENT_S {
            continue;
        }
        let place = asked::gemini(&texts(at(e, "prompts")), home, t);
        if let Some(said) = place.and_then(|place| asked::now(&place, Some(t))) {
            let id = at(&said, "id").clone();
            if known.insert(py::text_of(&id)) {
                new.push(message_event(&said));
            }
            new.push(row(json!({"e": "link", "call": at(e, "id"), "message": id})));
        }
    }
    let found = new.len();
    if found > 0 {
        add(new, Book::Log)?;
    }
    Ok(found)
}

// ---- a record for each message --------------------------------------------------------------------------------------

/// The agent's prompts as the steps of a plan, in their order, each once. Nobody was shown it.
fn agents_plan(calls: &[Row]) -> Option<Row> {
    let mut steps: Vec<(String, Row)> = Vec::new();
    for call in calls {
        let (prompts, did) = (texts(at(call, "prompts")), at(call, "did"));
        for prompt in &prompts {
            let key = prompt.to_lowercase();
            let k = steps.iter().position(|(known, _)| *known == key).unwrap_or_else(|| {
                let id = format!("s{}", steps.len() + 1);
                steps.push((key, row(json!({"id": id, "text": prompt, "lines": [], "calls": []}))));
                steps.len() - 1
            });
            if let Some(calls) = steps[k].1["calls"].as_array_mut() {
                calls.push(at(call, "id").clone());
            }
            if let (1, Some([only])) = (prompts.len(), did.as_array().map(Vec::as_slice)) {
                steps[k].1["lines"] = only.clone(); // else nobody knows which line is whose
            }
        }
    }
    let steps: Vec<Row> = steps.into_iter().map(|(_, step)| step).collect();
    (!steps.is_empty()).then(|| row(json!({"by": "agent", "from": "its prompts", "shown": false, "steps": steps})))
}

/// What became of a call. A person's word counts for more than what the song shows, and the newest of each.
fn fate(call: &Row, verdicts: &[Row]) -> Row {
    let own: Vec<&Row> = verdicts.iter().filter(|v| at(v, "about") == at(call, "id")).collect();
    let told = |v: &Row| ["what", "by", "how", "t"].iter().map(|k| ((*k).to_owned(), at(v, k).clone())).collect();
    if let Some(said) = own.iter().rfind(|v| at(v, "by") == "person") {
        return told(said);
    }
    let lines: HashSet<String> = made_by(call).into_iter().collect();
    let over: HashMap<String, String> = own
        .iter()
        .flat_map(|v| texts(at(v, "lines")).into_iter().map(|line| (line, py::text_of(at(v, "what")))))
        .collect();
    let kept = py::yes(call, "kept");
    if let Some(last) = own.last()
        && kept
        && !lines.is_empty()
        && lines.iter().all(|line| over.contains_key(line))
    {
        return told(last);
    }
    if kept {
        let mut fate =
            row(json!({"what": "in the song", "by": "nobody knows", "how": "nothing has taken it out since"}));
        if !over.is_empty() {
            let but: std::collections::BTreeSet<&String> = over.values().collect();
            fate.insert("but".into(), json!(but));
        }
        return fate;
    }
    let what = if py::yes(call, "worked") { "only rendered" } else { "failed" };
    row(json!({"what": what, "by": "agent", "how": "it was never kept"}))
}

/// One record for each message, the oldest first, and one for each call whose message nobody knows.
pub fn records(book: Book) -> Result<Vec<Row>, No> {
    let events = events(book)?;
    let mut out = Row::new();
    let moved: HashMap<String, String> = events
        .iter()
        .filter(|e| is(e, "link"))
        .map(|e| (py::text_of(at(e, "call")), py::text_of(at(e, "message"))))
        .collect();
    let ident = |message: &Value, call: &str| match message {
        message if py::truthy(message) => py::text_of(message),
        _ => moved.get(call).cloned().unwrap_or_else(|| format!("unknown/{call}")),
    };
    let mut place = |id: String, put: &mut dyn FnMut(&mut Row)| {
        let empty = json!({"v": VERSION, "id": id, "words": null, "songs": [], "plans": [], "changes": [], "picks": [],
            "calls": [], "verdicts": [], "next_words": null});
        if let Some(record) = out.entry(id).or_insert(empty).as_object_mut() {
            put(record);
        }
    };
    fn push(record: &mut Row, name: &str, what: Row) {
        if let Some(all) = record.get_mut(name).and_then(Value::as_array_mut) {
            all.push(what.into());
        }
    }
    for e in &events {
        let mut body = e.clone();
        for name in ["v", "e", "message"] {
            body.shift_remove(name);
        }
        let (message, what) = (at(e, "message"), at(e, "e").as_str().unwrap_or(""));
        match what {
            "message" => place(py::text_of(at(e, "id")), &mut |record| {
                for name in
                    ["words", "earlier", "source", "session", "by", "said_at", "how", "project", "asks_for_sound"]
                {
                    record.insert(name.into(), at(e, name).clone());
                }
            }),
            "song" => place(ident(message, &py::text_of(at(e, "call"))), &mut |record| {
                if at(record, "songs").as_array().is_some_and(|all| all.iter().all(|s| s["folder"] != *at(e, "folder")))
                {
                    push(record, "songs", body.clone());
                }
            }),
            "call" => {
                place(ident(message, &py::text_of(at(e, "id"))), &mut |record| push(record, "calls", body.clone()))
            }
            "plan" | "change" | "pick" => {
                let own =
                    ["id", "plan"].iter().map(|name| py::said(e, name)).find(|id| !id.is_empty()).unwrap_or_default();
                place(ident(message, &own), &mut |record| push(record, &format!("{what}s"), body.clone()));
            }
            "verdict" => {
                place(ident(message, &py::text_of(at(e, "about"))), &mut |record| {
                    push(record, "verdicts", body.clone())
                });
            }
            "next" => place(ident(message, ""), &mut |record| {
                record.insert("next_words".into(), at(e, "words").clone());
            }),
            _ => {}
        }
    }
    let rows = |record: &Row, name: &str| -> Vec<Row> {
        at(record, name).as_array().into_iter().flatten().filter_map(Value::as_object).cloned().collect()
    };
    let mut done = Vec::new();
    for mut record in out.into_iter().filter_map(|(_, record)| record.as_object().cloned()) {
        let (mut calls, verdicts) = (rows(&record, "calls"), rows(&record, "verdicts"));
        let plans: Vec<Row> = agents_plan(&calls).into_iter().chain(rows(&record, "plans")).collect();
        record.insert("plans".into(), json!(plans));
        for call in &mut calls {
            let fate = fate(call, &verdicts);
            call.insert("fate".into(), fate.into());
        }
        let said = verdicts.iter().any(|v| at(v, "by") == "person");
        record.insert("led_to".into(), if calls.is_empty() { "no edit" } else { "edits" }.into());
        let lacks = [
            ("why there was no edit", calls.is_empty() && !said),
            ("the message", at(&record, "words").is_null()),
            ("the next words", at(&record, "next_words").is_null()),
            ("the song", rows(&record, "songs").is_empty()),
            ("whether the person kept it", !said),
        ];
        record.insert("calls".into(), json!(calls));
        let unknown: Vec<&str> = lacks.iter().filter(|(_, so)| *so).map(|(what, _)| *what).collect();
        record.insert("unknown".into(), json!(unknown));
        done.push(record);
    }
    Ok(done)
}
