//! The pages where a person says what is right: `/daw/examples`, `/daw/plans` and `/daw/sheet`.
//!
//! ```text
//! /daw/examples             approve examples for the edit model (crate::examples)
//! /daw/examples/next.json   the one that teaches the most, and how far this is; ?skip=ID,ID: not one of these. ?aside=1: of those set aside
//! /daw/examples/read        POST {id, written}: the edits in what was typed. {id, edit}: one edit, checked and in words
//! /daw/examples/answer      POST {id, answer: "approved" or "no edit", edits, written}
//! /daw/examples/undo        POST: the last answer is taken back
//!
//! /daw/plans                judge a plan of steps (crate::plans), with invented messages so far
//! /daw/plans/next.json      the next plan, with the edits of each step; ?skip=ID,ID: not one of these
//! /daw/plans/step           POST {text, edits}: a step in new words, or with a changed number
//! /daw/plans/answer         POST {id, answer: "keep", "neither" or "no edit", steps, words, heard}
//! /daw/plans/undo, /again   POST: the last answer is taken back; the try-out starts over
//! /daw/plans/judge.css, /hear.js    the look of two pages, and the sound of versions side by side
//!
//! /daw/sheet                a blind test: plans side by side, and a person taps the good ones (crate::sheet)
//! /daw/sheet/next.json      the next message with its plans. Whose they are is not in it
//! /daw/sheet/answer         POST {id, good: [0, 2], words}: the plans that are good, by their places
//! /daw/sheet/undo           POST: the last answer is taken back
//! ```
//!
//! An example has a person's own words in it, so nobody else's request gets one. An answer has to come from the page
//! itself: no token will do, so no agent can approve what a model learns.

use std::sync::{Mutex, PoisonError};

use serde_json::{Value, json};

use crate::no::No;
use crate::py::{self, Row, first};
use crate::web::{Mount, Reply, Request};
use crate::{examples, plans, sheet};

macro_rules! of_the_app {
    ($name:literal) => {
        include_str!(concat!("../../../../src/zpkt/daw/static/", $name))
    };
}

/// The pages of this crate, by their paths.
pub fn mounts() -> Vec<(&'static str, Mount)> {
    vec![
        ("/daw/examples", Box::new(of_examples)),
        ("/daw/plans", Box::new(of_plans)),
        ("/daw/sheet", Box::new(of_sheet)),
    ]
}

fn told(row: Row) -> Result<Reply, No> {
    Ok(Reply::json(200, &Value::Object(row)))
}

fn error(code: u16, why: &str) -> Reply {
    Reply::json(code, &json!({"error": why}))
}

/// What a write is answered: why the person has to try again, or that it had no form.
fn answered(made: Result<Reply, No>, no_form: &str) -> Reply {
    match made {
        Ok(reply) => reply,
        Err(No::Form(_)) => error(400, no_form),
        Err(why) => error(409, &why.to_string()),
    }
}

/// A write that only a tap on the page may make, one at a time. Err: this is none, or not one that the page knows.
fn tapped<'a>(asked: &'a Request, known: &[&str]) -> Result<std::sync::MutexGuard<'a, ()>, Reply> {
    static ONE: Mutex<()> = Mutex::new(());
    if asked.method != "POST" || !known.contains(&asked.rest.as_str()) {
        return Err(Reply::not_found());
    }
    if !asked.person() {
        return Err(error(401, "Only a tap on this page counts here. Reload it and try again"));
    }
    Ok(ONE.lock().unwrap_or_else(PoisonError::into_inner))
}

fn row_of(asked: &Request, limit: usize) -> Result<Row, No> {
    match asked.json(limit)? {
        Value::Object(row) => Ok(row),
        _ => Err(No::Form("a row".into())),
    }
}

fn ids(value: Option<&Value>) -> Result<Vec<String>, No> {
    match value.filter(|value| py::truthy(value)) {
        Some(value) => Ok(plans::each(value)?.iter().map(py::text_of).collect()),
        None => Ok(vec![]),
    }
}

fn skipped(asked: &Request) -> Vec<String> {
    asked.query.get("skip").map(|all| all.split(',').map(str::to_owned).collect()).unwrap_or_default()
}

fn needed<'a>(row: &'a Row, name: &str) -> Result<&'a Value, No> {
    row.get(name).ok_or_else(|| No::Form(name.into()))
}

fn of_examples(asked: &Request) -> Result<Reply, No> {
    if asked.looks() {
        return match asked.rest.as_str() {
            "" => Ok(Reply::page(of_the_app!("examples.html"))),
            "/next.json" if !asked.yours() => Ok(error(401, "Open the page of examples in the app, or reload it")),
            "/next.json" => {
                std::thread::spawn(examples::ask_the_model);
                told(examples::next(&skipped(asked), asked.query.get("aside").is_some_and(|aside| aside == "1"))?)
            }
            _ => Ok(Reply::not_found()),
        };
    }
    let _one = match tapped(asked, &["/read", "/answer", "/undo"]) {
        Ok(one) => one,
        Err(reply) => return Ok(reply),
    };
    let made = || -> Result<Reply, No> {
        let row = row_of(asked, 20_000)?;
        if asked.rest == "/undo" {
            let back = examples::undo()?;
            let mut next = examples::next(&[], false)?;
            if let Some(example) = back.as_ref().map(examples::again).transpose()?.flatten() {
                next.insert("example".into(), example.into());
            }
            next.insert("undone".into(), back.is_some().into());
            return told(next);
        }
        let (id, text) = (py::text_of(needed(&row, "id")?), py::said(&row, "written"));
        let text = first(&text, 5000);
        if asked.rest == "/read" {
            let edits = match row.get("edit") {
                Some(edit) => examples::worded(&id, edit)?,
                None => examples::written(&id, text)?,
            };
            return Ok(Reply::json(200, &json!({"edits": edits})));
        }
        examples::decide(&id, &py::text_of(needed(&row, "answer")?), row.get("edits").unwrap_or(&Value::Null), text)?;
        told(examples::next(&ids(row.get("skip"))?, py::yes(&row, "aside"))?)
    };
    Ok(answered(made(), "This is no answer to an example"))
}

fn of_plans(asked: &Request) -> Result<Reply, No> {
    if asked.looks() {
        return match asked.rest.as_str() {
            "" => Ok(Reply::page(of_the_app!("plans.html"))),
            "/judge.css" => Ok(Reply::new(200, of_the_app!("judge.css"), "text/css; charset=utf-8")),
            "/hear.js" => Ok(Reply::new(200, of_the_app!("hear.js"), "text/javascript; charset=utf-8")),
            "/next.json" if !asked.yours() => Ok(error(401, "Open the page of plans in the app, or reload it")),
            "/next.json" => told(plans::state(&skipped(asked), None)?),
            _ => Ok(Reply::not_found()),
        };
    }
    let _one = match tapped(asked, &["/step", "/answer", "/undo", "/again"]) {
        Ok(one) => one,
        Err(reply) => return Ok(reply),
    };
    let made = || -> Result<Reply, No> {
        let row = row_of(asked, 50_000)?;
        match asked.rest.as_str() {
            "/step" => {
                let step = plans::step(&py::said(&row, "text"), row.get("edits").unwrap_or(&Value::Null), false)?;
                Ok(Reply::json(200, &json!({"step": step})))
            }
            "/undo" => told(plans::state(&[], plans::undo()?.as_ref())?),
            "/again" => {
                plans::again()?;
                told(plans::state(&[], None)?)
            }
            _ => {
                plans::decide(&row)?;
                told(plans::state(&ids(row.get("skip"))?, None)?)
            }
        }
    };
    Ok(answered(made(), "This is no answer to a plan"))
}

fn of_sheet(asked: &Request) -> Result<Reply, No> {
    if asked.looks() {
        return match asked.rest.as_str() {
            "" => Ok(Reply::page(of_the_app!("sheet.html"))),
            "/next.json" if !asked.yours() => Ok(error(401, "Open this page in the app, or reload it")),
            "/next.json" => told(sheet::state()?),
            _ => Ok(Reply::not_found()),
        };
    }
    let _one = match tapped(asked, &["/answer", "/undo"]) {
        Ok(one) => one,
        Err(reply) => return Ok(reply),
    };
    let made = || -> Result<Reply, No> {
        let row = row_of(asked, 5_000)?;
        if asked.rest == "/undo" {
            sheet::undo()?
        } else {
            sheet::answer(&row)?
        }
        told(sheet::state()?)
    };
    Ok(answered(made(), "This is no answer to a sheet"))
}
