//! The page of plans, `/daw/plans`: a message, the steps that were made of it, and a person who says what is right.
//!
//! People do not ask for edits one by one. "The drop doesn't hit" is an order for several, and none of them is in the
//! words. So two models have two jobs, and one answer on the page teaches each of them apart (`teaches`):
//!
//! ```text
//! message -> steps    the planner's: what should happen, one plain sentence for each thing, in order
//! step -> edit        the small edit model's: "Lower the Hats by 2 dB in bars 33 to 64"
//! ```
//!
//! The person sees the steps, changes a number with a tap, or says a step in their own words. They hear the song without
//! the plan and with it, equally loud. Then they keep it, or neither. What they changed says which steps were wrong.
//!
//! Each step says who can make it: the small model, only the agent (a new part, other notes, a device's knob), or nobody
//! yet. One that lacks a number or a place says so.
//!
//! **This is a page to try, with invented messages** (`tryout.json`). The answers have the form of the log of plans
//! ([`crate::planlog`]), in a book of their own, `tryout.jsonl`. Nothing learns from them.

use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

use serde_json::{Value, json};
use zpkt_base::rig::Rig;

use crate::no::{self, No};
use crate::orders::{self, Edit, Piece, edit as row};
use crate::planlog::{self, Answer, Book, at};
use crate::project::Project;
use crate::py::{self, Row, first};
use crate::{by_agent, model, rx, say};

const MOST_STEPS: usize = 20;
const LONGEST: usize = 300; // letters of a step
const GUESS_DB: f64 = 2.0; // what a tap on "by how much?" begins with

/// Invented messages with a plan for each, and their song. Nobody ever sent these.
struct Tryout {
    song: Row,
    plans: Vec<Row>,
}

fn tryout() -> &'static Tryout {
    static READY: LazyLock<Tryout> = LazyLock::new(|| {
        let all: Value = serde_json::from_str(include_str!("tryout.json")).expect("a test reads this file");
        let plans = rows_of(&all["plans"]).into_iter().enumerate().map(|(n, plan)| {
            let mut own = row(json!({"id": format!("t{n}")}));
            own.extend(plan);
            own
        });
        Tryout { plans: plans.collect(), song: row(all["song"].clone()) }
    });
    &READY
}

fn song() -> Project {
    orders::song_of(&tryout().song)
}

fn rows_of(value: &Value) -> Vec<Row> {
    value.as_array().into_iter().flatten().filter_map(Value::as_object).cloned().collect()
}

/// What Python goes through when it is told to go through this. Err: nothing that it could.
pub(crate) fn each(value: &Value) -> Result<Vec<Value>, No> {
    match value {
        Value::Array(all) => Ok(all.clone()),
        Value::Object(all) => Ok(all.keys().map(|key| json!(key)).collect()),
        Value::String(text) => Ok(text.chars().map(|c| json!(c.to_string())).collect()),
        _ => Err(No::Form("this is no list".into())),
    }
}

// ---- a step and its edits -------------------------------------------------------------------------------------------

/// A step as the page has it: {"text", "edits", "who", "open"}. With `edits`, the words are made from them.
///
/// ```text
/// who     "model": the small edit model can make it. "agent": only the agent can. "nobody": zpkt daw has no edit for it yet.
///         "open": something is missing
/// open    what is missing, or what the agent has to make
/// guess   an edit to begin with, where only the amount is missing
/// ```
pub fn step(text: &str, edits: &Value, off: bool) -> Result<Row, No> {
    let project = song();
    let mut made: Vec<Edit> = Vec::new();
    let mut text = text.to_owned();
    if py::truthy(edits) {
        for edit in each(edits)? {
            made.push(orders::checked(&edit, &tryout().song)?);
        }
        if let [edit] = made.as_slice() {
            text = orders::sentence(edit);
        }
    }
    let text = first(&py::spaced(&text), LONGEST).to_owned();
    if text.is_empty() {
        return no::project("a step needs a few words");
    }
    let step = |edits: &[Edit], more: Value| {
        let mut step = row(json!({"text": text, "edits": edits, "who": "model", "open": null}));
        if off {
            step.insert("off".into(), true.into());
        }
        step.extend(row(more));
        Ok(step)
    };
    if !made.is_empty() {
        return step(&made, able(&made));
    }
    let pieces = orders::taken(&project, &text, &[], true);
    if !pieces.is_empty() && pieces.iter().all(|piece| !piece.edits.is_empty()) {
        let all: Vec<Edit> = pieces.into_iter().flat_map(|piece| piece.edits).collect();
        return step(&all, json!({}));
    }
    let asked = by_the_model(&project, &text);
    if !asked.is_empty() {
        return step(&asked, json!({}));
    }
    let mut left: Vec<Piece> = pieces.into_iter().filter(|piece| piece.edits.is_empty()).collect();
    if left.is_empty() {
        let why = "which track, and what about it?".into();
        left.push(Piece { text: text.clone(), said: None, rows: vec![], edits: vec![], why, was: text.clone() });
    }
    if let Some(wants) = left.iter().map(orders::wants).find(|wants| orders::FOR_AN_AGENT.contains(wants)) {
        return step(&[], json!({"who": "agent", "open": wants}));
    }
    let why = left[0].why.as_str();
    let names: HashSet<String> = left.iter().flat_map(|piece| orders::names_of(piece.said.as_ref())).collect();
    let mut more = json!({"who": "open", "open": why});
    if let Some(name) = names.iter().next().filter(|_| names.len() == 1 && why == orders::HOW_MUCH) {
        let quieter = rx!(r"(?i)\b(?:down|lower|less|quiet\w*|soft\w*|reduce|duck|tame|back)\b").has(&text);
        let by = if quieter { -GUESS_DB } else { GUESS_DB };
        more["guess"] = json!({"do": "level", "track": name, "by": by});
    }
    step(&[], more)
}

/// Who can make these edits, by the hardest of them.
fn able(edits: &[Edit]) -> Value {
    let last = |who: &str| edits.iter().rfind(|edit| by_agent::who(edit) == who);
    let Some(hard) = last("nobody").or_else(|| last("agent")) else { return json!({"who": "model", "open": null}) };
    let wants = Some(py::said(hard, "wants")).filter(|wants| !wants.is_empty());
    let open = by_agent::is(by_agent::does(hard)).map(str::to_owned).or(wants);
    json!({"who": by_agent::who(hard), "open": open.unwrap_or_else(|| orders::plain(hard))})
}

/// What the rig's edit model makes of a step that the code alone cannot read. [] when it is not there, or asks.
fn by_the_model(project: &Project, text: &str) -> Vec<Edit> {
    let asked = || -> Result<Vec<String>, No> {
        let rig = Rig::now()?;
        if rig.edit_model_url.is_empty() {
            return Ok(vec![]);
        }
        let asks = model::the_rigs(&rig, "", "", 3.0)?;
        let asks = |ask: &say::Ask, form: &Value| asks(ask, form);
        say::understood(project, text, &asks, &model::form(&rig, &asks, "")?)
    };
    let edits = orders::of_lines(project, &asked().unwrap_or_default(), &tryout().song);
    if edits.iter().any(|edit| by_agent::does(edit) == "line") { vec![] } else { edits }
}

// ---- the plans that wait --------------------------------------------------------------------------------------------

/// The verdicts that count, by plan. "again" starts the try-out over, and what was said before stays in the file.
fn answers() -> Result<HashMap<String, Row>, No> {
    let mut out = HashMap::new();
    for e in planlog::events(Book::Tryout)? {
        if planlog::is(&e, "again") {
            out.clear();
        } else if planlog::is(&e, "verdict") {
            out.insert(py::text_of(at(&e, "message")), e);
        }
    }
    Ok(out)
}

fn id_of(plan: &Row) -> &str {
    at(plan, "id").as_str().unwrap_or("")
}

pub fn queue() -> Result<Vec<&'static Row>, No> {
    let done = answers()?;
    Ok(tryout().plans.iter().filter(|plan| !done.contains_key(id_of(plan))).collect())
}

fn with_ids(steps: Vec<Row>, letter: char) -> Vec<Row> {
    let mut steps = steps;
    for (n, step) in steps.iter_mut().enumerate() {
        step.insert("id".into(), format!("{letter}{}", n + 1).into());
    }
    steps
}

/// The steps that a plan began with.
fn first_of(plan: &Row) -> Result<Vec<Row>, No> {
    let steps = at(plan, "steps").as_array().into_iter().flatten();
    let steps: Result<_, _> = steps.map(|text| step(text.as_str().unwrap_or(""), &Value::Null, false)).collect();
    Ok(with_ids(steps?, 'p'))
}

/// What an agent did for the message, as steps.
fn agents(plan: &Row) -> Result<Vec<Row>, No> {
    let steps: Result<_, _> =
        rows_of(at(plan, "agent")).into_iter().map(|edit| step("", &json!([edit]), false)).collect();
    Ok(with_ids(steps?, 'a'))
}

/// A plan as the page shows it. `back`: {"steps", "words"} of an answer that was taken back: they are there again.
pub fn shown(plan: &Row, back: Option<&Row>) -> Result<Row, No> {
    let first = first_of(plan)?;
    let steps = match back {
        None => first.clone(),
        Some(back) => rows_of(at(back, "steps")).iter().map(again_there).collect::<Result<_, _>>()?,
    };
    Ok(row(json!({
        "id": at(plan, "id"), "message": at(plan, "message"), "steps": steps, "first": first, "agent": agents(plan)?,
        "words": back.map(|back| py::said(back, "words")).unwrap_or_default(), "song": tryout().song,
        "sound": null, // {"before", "plan", "agent"}: files, once a plan comes from a render. None: the page makes its own
    })))
}

/// A step from the log, as the page has it.
fn again_there(kept: &Row) -> Result<Row, No> {
    let mut step = step(&py::said(kept, "text"), &Value::Null, py::yes(kept, "off"))?;
    let edits = rows_of(at(kept, "edits"));
    if !edits.is_empty() {
        step.extend(row(able(&edits)));
        step.insert("edits".into(), json!(edits));
    }
    step.insert("id".into(), at(kept, "id").clone());
    Ok(step)
}

/// What the page needs next: a plan, and how far this is.
pub fn state(skip: &[String], back: Option<&Row>) -> Result<Row, No> {
    let (waiting, done) = (queue()?, answers()?);
    let of_back = back.and_then(|back| waiting.iter().find(|plan| at(plan, "id") == at(back, "id")));
    let other = || waiting.iter().find(|plan| !skip.iter().any(|id| id == id_of(plan)));
    let plan = of_back.or_else(other).or(waiting.first());
    let back = back.filter(|_| of_back.is_some());
    let plan = plan.map(|plan| shown(plan, back)).transpose()?;
    Ok(row(
        json!({"plan": plan, "left": waiting.len(), "done": done.len(), "of": tryout().plans.len(), "taught": taught()?}),
    ))
}

// ---- the answers ----------------------------------------------------------------------------------------------------

/// What the answer to a plan teaches, in its two parts.
///
/// ```text
/// message_to_steps    {"message", "steps"}, for a planner. No steps: the message asks for no edit. None: it was the wrong
///                     idea, so nobody knows the right steps, only that these are not
/// step_to_edit        pairs for the small model, a step at a time, in its own form (zpkt.daw.say_daw)
/// not_these           steps that were turned down, or were there before the person changed them
/// ```
pub fn teaches(record: &Row) -> Row {
    let plans = rows_of(at(record, "plans"));
    let steps =
        plans.iter().find(|plan| py::yes(plan, "shown")).map(|plan| rows_of(at(plan, "steps"))).unwrap_or_default();
    let texts = |steps: &[Row]| steps.iter().map(|step| py::said(step, "text")).collect::<Vec<_>>();
    let said = rows_of(at(record, "verdicts")).last().map(|verdict| py::said(verdict, "what")).unwrap_or_default();
    if said == "wrong idea" {
        return row(json!({"message_to_steps": null, "step_to_edit": [], "not_these": texts(&steps)}));
    }
    let changes = rows_of(at(record, "changes"));
    let mut now = changes.last().map_or_else(|| steps.clone(), |change| rows_of(at(change, "steps")));
    now.retain(|step| !py::yes(step, "off") && said != "nothing to do");
    let (project, keep) = (song(), texts(&now));
    let pairs: Vec<Row> = now
        .iter()
        .flat_map(|step| orders::examples_of(&project, &py::said(step, "text"), &rows_of(at(step, "edits")), &[]))
        .collect();
    let not_these: Vec<String> = texts(&steps).into_iter().filter(|text| !keep.contains(text)).collect();
    row(
        json!({"message_to_steps": {"message": at(record, "words"), "steps": keep}, "step_to_edit": pairs, "not_these": not_these}),
    )
}

/// How many of each the answers so far would teach, if the messages were real.
pub fn taught() -> Result<Row, No> {
    let done = answers()?;
    let mut records = planlog::records(Book::Tryout)?;
    records.retain(|r| done.contains_key(id_of(r)) && py::yes(r, "verdicts") && py::yes(r, "plans"));
    let each: Vec<Row> = records.iter().map(teaches).collect();
    Ok(row(json!({
        "plans": each.iter().filter(|t| !at(t, "message_to_steps").is_null()).count(),
        "steps": each.iter().map(|t| at(t, "step_to_edit").as_array().map_or(0, Vec::len)).sum::<usize>(),
        "not_these": each.iter().filter(|t| py::yes(t, "not_these")).count(),
    })))
}

/// One answer of the person's, as the page sends it: {"id", "answer": "keep", "neither" or "no edit", "steps", "words",
/// "heard"}. `heard`: the versions they listened to, {"plan": -1.2, "before": 0}, each with the dB that made it as loud
/// as the others.
pub fn decide(asked: &Row) -> Result<(), No> {
    let id = py::text_of(asked.get("id").ok_or_else(no_answer)?);
    let answer = py::text_of(asked.get("answer").ok_or_else(no_answer)?);
    let Some(plan) = queue()?.into_iter().find(|plan| id_of(plan) == id) else {
        return no::project("this plan has an answer already: reload the page");
    };
    let (what, how) = match answer.as_str() {
        "keep" => ("kept", "a tap on Keep"),
        "neither" => ("wrong idea", "a tap on Neither"),
        "no edit" => ("nothing to do", "a tap on Nothing to do"),
        _ => return no::project("an answer is one of: keep, neither, no edit"),
    };
    let first_steps = first_of(plan)?;
    let mut given = first_steps.clone();
    if answer == "keep" {
        let Some(steps) = at(asked, "steps").as_array().filter(|steps| steps.len() <= MOST_STEPS) else {
            return no::project(format!("a plan is a list of up to {MOST_STEPS} steps"));
        };
        let own = |sent: &Value| {
            let sent = sent.as_object().ok_or_else(no_answer)?;
            let mut step = step(&py::said(sent, "text"), at(sent, "edits"), py::yes(sent, "off"))?;
            step.insert("id".into(), at(sent, "id").clone());
            Ok(step)
        };
        given = steps.iter().map(own).collect::<Result<_, No>>()?;
        if given.iter().all(|step| py::yes(step, "off")) {
            return no::project("the plan has no steps. If the message asks for none, say that there is nothing to do");
        }
    }
    let own = format!("{id}/plan");
    let named = |name: &str| match name {
        "before" => Some("as it was".to_owned()),
        "plan" => Some(own.clone()),
        "agent" => Some(format!("{id}/agent")),
        _ => None,
    };
    let heard = at(asked, "heard");
    if py::truthy(heard) && !heard.is_object() {
        return Err(no_answer());
    }
    let mut among = Vec::new();
    for (name, gain) in heard.as_object().into_iter().flatten() {
        if let Some(version) = named(name) {
            let gain = gain.as_f64().or_else(|| gain.as_str()?.trim().parse().ok()).ok_or_else(no_answer)?;
            among.push(row(json!({"id": version, "gain_db": py::round(gain, 1)})));
        }
    }
    write_down(plan, &first_steps)?;
    let picked = (answer == "keep" && heard.get("plan").is_some()).then_some(own.as_str());
    let words = py::said(asked, "words");
    let given = Answer { plan: &own, steps: &given, what, how, words: first(&words, 5000), heard: &among, picked };
    planlog::answer(&given, Book::Tryout).map(|_| ())
}

fn no_answer() -> No {
    No::Form("This is no answer to a plan".into())
}

/// The message and its plans, in the book once.
fn write_down(plan: &Row, first: &[Row]) -> Result<(), No> {
    let id = id_of(plan);
    if planlog::events(Book::Tryout)?.iter().any(|e| planlog::is(e, "message") && at(e, "id") == id) {
        return Ok(());
    }
    let message =
        json!({"e": "message", "id": id, "by": "invented", "words": at(plan, "message"), "source": "invented"});
    planlog::add(vec![row(message)], Book::Tryout)?;
    planlog::add(vec![planlog::plan(&format!("{id}/plan"), id, "planner", "invented", first)?], Book::Tryout)?;
    if py::yes(plan, "agent") {
        let agents = planlog::plan(&format!("{id}/agent"), id, "agent", "invented", &agents(plan)?)?;
        planlog::add(vec![agents], Book::Tryout)?;
    }
    Ok(())
}

/// Take the last answer back. Answers what it was, for the page to show again.
pub fn undo() -> Result<Option<Row>, No> {
    if answers()?.is_empty() {
        return Ok(None);
    }
    let Some(last) = planlog::take_back(Book::Tryout)? else { return Ok(None) };
    let id = py::text_of(at(&last, "message"));
    let mut kept = planlog::all_events(Book::Tryout)?;
    kept.retain(|e| planlog::is(e, "change") && at(e, "answer") == at(&last, "answer"));
    let steps = match (kept.first(), tryout().plans.iter().find(|plan| id_of(plan) == id)) {
        (Some(change), _) => rows_of(at(change, "steps")),
        (None, Some(plan)) => first_of(plan)?,
        (None, None) => return Ok(None),
    };
    Ok(Some(row(json!({"id": id, "steps": steps, "words": py::said(&last, "words")}))))
}

/// Start the try-out over.
pub fn again() -> Result<(), No> {
    planlog::add(vec![row(json!({"e": "again"}))], Book::Tryout)
}
