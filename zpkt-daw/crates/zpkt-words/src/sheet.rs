//! A blind sheet: plans for the same message side by side, and a person taps the good ones. The page is `/daw/sheet`.
//!
//! Nobody is told whose plan is whose, not even the page: it gets only the steps, in a shuffled order. A few messages come
//! at a time, because a person's patience is what a test costs. After those there can be more.
//!
//! ```text
//! <data_dir>/daw/plans/sheet.json            {"name", "made", "ask", "at_a_time", "rows": [{"id", "ask", "options": [{"steps", "whose"}]}]}
//! <data_dir>/daw/plans/sheet-answers.jsonl   a line for each answer, and lines are only ever added
//! ```
//!
//! `scripts/try_planners.py` makes a sheet, and counts the answers.

use serde_json::{Value, json};
use zpkt_base::json::{PLAIN, dumps};

use crate::no::{self, No};
use crate::orders::edit as row;
use crate::planlog::at;
use crate::plans::each;
use crate::py::{self, Row, first};
use crate::{clock, locked};

fn sheet() -> Result<Row, No> {
    let text = std::fs::read(locked::home()?.join("sheet.json")).unwrap_or_default();
    let empty = || row(json!({"name": "", "made": "", "ask": "", "at_a_time": 1, "rows": []}));
    Ok(serde_json::from_slice(&text).unwrap_or_else(|_| empty()))
}

/// The messages of this sheet that have an answer that counts, the oldest first.
fn given(sheet: &Row) -> Result<Vec<Value>, No> {
    let mut kept: Vec<Value> = Vec::new();
    for answer in crate::files::rows(&locked::home()?.join("sheet-answers.jsonl")) {
        if at(&answer, "made") != at(sheet, "made") {
            continue;
        }
        kept.retain(|id| id != at(&answer, "id"));
        if !at(&answer, "good").is_null() {
            kept.push(at(&answer, "id").clone()); // else it was taken back
        }
    }
    Ok(kept)
}

fn rows(sheet: &Row) -> &[Value] {
    at(sheet, "rows").as_array().map_or(&[], Vec::as_slice)
}

/// What the page needs: the next message with its plans, and how far this is. Never whose plan it is.
pub fn state() -> Result<Row, No> {
    let sheet = sheet()?;
    let (done, some) = (given(&sheet)?, at(&sheet, "at_a_time").as_u64().unwrap_or(1).max(1) as usize);
    let left: Vec<&Value> = rows(&sheet).iter().filter(|one| !done.contains(&one["id"])).collect();
    let steps = |one: &Value| -> Vec<Value> {
        one["options"].as_array().into_iter().flatten().map(|option| option["steps"].clone()).collect()
    };
    let shown = left.first().map(|one| json!({"id": one["id"], "ask": one["ask"], "options": steps(one)}));
    let rest = !done.is_empty() && done.len().is_multiple_of(some);
    Ok(row(
        json!({"question": at(&sheet, "ask"), "row": shown, "done": done.len(), "left": left.len(), "at_a_time": some,
        "rest": rest}),
    ))
}

/// Which plans are good, by their places, and what the person wrote: {"id", "good", "words"}. None is an answer too.
pub fn answer(asked: &Row) -> Result<(), No> {
    let form = || No::Form("This is no answer to a sheet".into());
    let id = json!(py::text_of(asked.get("id").ok_or_else(form)?));
    let good = each(asked.get("good").ok_or_else(form)?)?;
    let sheet = sheet()?;
    let Some(one) =
        rows(&sheet).iter().find(|one| one["id"] == id).filter(|_| given(&sheet).is_ok_and(|g| !g.contains(&id)))
    else {
        return no::project("this one has an answer already: reload the page");
    };
    let most = one["options"].as_array().map_or(0, Vec::len) as i64;
    let mut places: Vec<i64> = good.iter().filter_map(py::int).filter(|n| (0..most).contains(n)).collect();
    places.sort_unstable();
    places.dedup();
    if places.len() != good.len() {
        return no::project("there is no such plan on this page");
    }
    let words = py::said(asked, "words");
    add(json!({"made": at(&sheet, "made"), "id": id, "good": good, "words": first(&words, 5000)}))
}

pub fn undo() -> Result<(), No> {
    let sheet = sheet()?;
    match given(&sheet)?.last() {
        Some(id) => add(json!({"made": at(&sheet, "made"), "id": id, "good": null})),
        None => Ok(()),
    }
}

fn add(answer: Value) -> Result<(), No> {
    let mut dated = row(json!({"t": clock::stamp()}));
    dated.extend(row(answer));
    crate::files::add_text(&locked::home()?.join("sheet-answers.jsonl"), &(dumps(&Value::Object(dated), PLAIN) + "\n"))
}
