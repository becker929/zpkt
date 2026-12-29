//! The second form of a model for `zpkt daw say`: trained on zpkt daw's own edits.
//!
//! It reads the sentence as `words::read` wrote it, and answers with what is meant, the numbers copied as they stand there:
//!
//! ```text
//! SONG:{"tracks":["Hats"],"returns":[]}    take the Hats down 3 dB in bars 17 to 24
//! {"edits":[{"do":"level","track":"Hats","by":-3}]}
//! ```
//!
//! It never says bars and never does a sum. `steps` holds each answer against the sentence. Where the words are certain
//! and the model says something else, the edit is refused. Where the words are not ("knock 3 dB off"), the model decides.

use serde_json::{Value, json};

use crate::adapters;
use crate::no::{No, cannot_yet, unclear};
use crate::py::{self, Row};
use crate::rx;
use crate::say::{self, Asked, Step, scaled, shown};
use crate::words::{self, Bars, Number, Said};

pub const FIRST: &str = "Say as JSON which edits of the song this order means. Copy its numbers. \
    If it leaves something open, ask. If it is no edit of this kind, say cannot.";

/// What the model can answer: each edit's fields in their order. "?" may be left out; "a|b" is one of the two.
const EDITS: [(&str, &str); 17] = [
    ("level", "track by|to"),
    ("pan", "track side far?"),
    ("send", "track return by|to"),
    ("send_off", "track return"),
    ("eq", "track band hz db?"),
    ("fade", "track from? to"),
    ("fade_in", "track to?"),
    ("fade_out", "track"),
    ("fade_pan", "track from to"),
    ("mute", "track"),
    ("unmute", "track"),
    ("cut", "track"),
    ("move", "track"),
    ("copy", "track"),
    ("tempo", "by|to"),
    ("ask", "for"),
    ("cannot", ""),
];

/// "by|to" is two forms of an edit.
pub(crate) fn forms(fields: &str) -> Vec<String> {
    if fields.contains('|') {
        ["by", "to"].iter().map(|one| fields.replace("by|to", one)).collect()
    } else {
        vec![fields.to_owned()]
    }
}

pub(crate) fn variant(does: &str, form: &str, kind: impl Fn(&str) -> Value) -> Value {
    let mut held = Row::from_iter([("do".to_owned(), json!({"const": does}))]);
    let mut needed = vec!["do"];
    for field in form.split_whitespace() {
        let name = field.trim_end_matches('?');
        held.insert(name.into(), kind(name));
        if !field.ends_with('?') {
            needed.push(name);
        }
    }
    json!({"type": "object", "properties": held, "required": needed, "additionalProperties": false})
}

pub fn schema(said: &Said) -> Value {
    let mut tracks = shown(said);
    if tracks.is_empty() {
        tracks.push("Main".into());
    }
    let kind = |name: &str| match name {
        "track" => json!({"type": "string", "enum": tracks}),
        "return" => json!({"type": "string", "enum": said.returns}),
        "side" => json!({"type": "string", "enum": ["left", "right", "center"]}),
        "band" => json!({"type": "string", "enum": ["hp", "lp", "bell", "ls", "hs"]}),
        "for" => json!({"type": "string", "enum": ["amount", "meaning"]}),
        _ => json!({"type": "number"}),
    };
    let mut variants = Vec::new();
    for (does, fields) in EDITS {
        if said.returns.is_empty() && fields.split_whitespace().any(|field| field == "return") {
            continue;
        }
        variants.extend(forms(fields).iter().map(|form| variant(does, form, kind)));
    }
    json!({
        "type": "object",
        "properties": {"edits": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"anyOf": variants}}},
        "required": ["edits"],
        "additionalProperties": false,
    })
}

/// What the model reads, as the training data has it: who says it, and the words.
pub fn messages(said: &Said) -> [(&'static str, String); 2] {
    let song = py::compact(&json!({"tracks": shown(said), "returns": said.returns}));
    let text = rx!(r"(?i)(\d+(?:\.\d+)?)\s*k(?:hz)?\b").sub(&said.text.replace("<|", "< |"), |m| {
        format!("{} Hz", py::g(m.at(1).parse::<f64>().unwrap_or(0.0) * 1000.0))
    });
    [("system", format!("{FIRST}\nSONG:{song}")), ("user", text)]
}

pub fn prompt(said: &Said) -> String {
    let turns: String =
        messages(said).iter().map(|(role, content)| format!("<|im_start|>{role}\n{content}<|im_end|>\n")).collect();
    format!("{turns}<|im_start|>assistant\n")
}

// ---- what was meant -------------------------------------------------------------------------------------------------

fn number_of(op: &Row, name: &str) -> Result<f64, No> {
    op.get(name).and_then(Value::as_f64).ok_or_else(|| No::Form(py::repr(name)))
}

fn text_in<'a>(op: &'a Row, name: &str) -> Result<&'a str, No> {
    op.get(name).and_then(Value::as_str).ok_or_else(|| No::Form(py::repr(name)))
}

/// The change or the new value, else 0.
fn by_or_to(op: &Row) -> Result<f64, No> {
    if op.contains_key("by") {
        number_of(op, "by")
    } else if op.contains_key("to") {
        number_of(op, "to")
    } else {
        Ok(0.0)
    }
}

/// A level as the model took it, unless the words are certain of something else.
fn agreed(n: &Number, op: &Row, step: Step) -> Result<Step, No> {
    let by = op.contains_key("by");
    let value = number_of(op, if by { "by" } else { "to" })?;
    let way = if value < 0.0 { -1 } else { 1 };
    let told = py::g(n.value);
    if n.step.is_some_and(|step| step != by) {
        return unclear(format!("is {told} dB the new level, or a change? Say 'to -{told} dB' or 'by {told} dB'"));
    }
    if by && n.way != 0 && n.way != way {
        return unclear(format!("{told} dB more or less? Say 'up' or 'down'"));
    }
    if !by && value != 0.0 && way != (if n.signed && n.way < 0 { -1 } else { 1 }) {
        return unclear(format!("is the new level {told} dB or -{told} dB?"));
    }
    Ok(if by { Step { by: Some(value), ..step } } else { Step { to: Some(value), ..step } })
}

fn pan(asked: &mut Asked, op: &Row, track: &str) -> Result<f64, No> {
    let (side, name, other) = match text_in(op, "side")? {
        "left" => (-1.0, "left", "right"),
        "right" => (1.0, "right", "left"),
        "center" => return Ok(0.0),
        unknown => return Err(No::Form(py::repr(unknown))),
    };
    if asked.said.any(&[other]) && !asked.said.any(&[name]) {
        return unclear("to the left or to the right?");
    }
    if !op.contains_key("far") {
        if asked.said.any(&["hard", "fully", "all", "completely", "extreme"]) {
            return Ok(side);
        }
        return unclear("how far? Say it as in: pan the hats left to -0.3, or 30% left");
    }
    let far = scaled("pan", asked.take("pan", number_of(op, "far")?, track, false)?);
    if far > 1.0 {
        return unclear(format!("a pan goes from -1 (left) to 1 (right), or in per cent. {} is neither", py::g(far)));
    }
    Ok(side * far)
}

fn place(said: &Said, many: bool) -> Result<Option<Bars>, No> {
    let place = words::one_place(said)?;
    if place.is_some() && many {
        let first = said.tracks.iter().map(|name| said.text.find(name.as_str())).min().unwrap_or(Some(0));
        // A name that the text does not have stands before all others, as Python's -1 does.
        if let Some(first) = first
            && said.text.find("bars ").is_some_and(|at| at > first)
        {
            return unclear("which of these is only for the bars? Say one edit at a time, or the bars first");
        }
    }
    Ok(place)
}

/// What these edits of the sentence are as steps, each held against its words, and the numbers that are left.
pub fn meant<'a>(said: &'a Said, ops: &[Row]) -> Result<(Vec<Step>, Asked<'a>), No> {
    let mut kinds: Vec<&str> = ops.iter().map(|op| text_in(op, "do")).collect::<Result<_, _>>()?;
    let (mut asked, place, mut out) = (Asked::new(said), place(said, kinds.len() > 1)?, Vec::new());
    // Beside another kind of edit a word may be about that one.
    if place.is_some() && kinds.iter().all(|does| matches!(*does, "mute" | "cut")) {
        kinds = kinds.into_iter().map(|does| adapters::muted_or_cut(said, does)).collect();
    }
    for (op, does) in ops.iter().zip(kinds) {
        let track = text_in(op, "track")?;
        let step = |does: &str| Step { bars: place, ..Step::new(does, track) };
        out.push(match does {
            "level" => {
                let n = asked.take("volume", by_or_to(op)?, track, false)?;
                agreed(n, op, step("volume"))?
            }
            "pan" => Step { to: Some(pan(&mut asked, op, track)?), ..step("pan") },
            "send_off" => Step { to: Some(0.0), db: false, back: text_in(op, "return")?.into(), ..step("send") },
            "send" => {
                let n = asked.take("send", by_or_to(op)?, track, false)?;
                let step = Step { back: text_in(op, "return")?.into(), ..step("send") };
                if n.unit == "db" {
                    agreed(n, op, step)?
                } else {
                    Step { to: Some(scaled("send", n)), db: false, ..step }
                }
            }
            "eq" if place.is_some() => {
                return cannot_yet("a new EQ is there for the whole song. zpkt daw cannot add one for some bars yet");
            }
            "eq" => Step { band: eq(&mut asked, op, track)?, ..Step::new("eq", track) },
            fade if fade.starts_with("fade") => fade_of(&mut asked, op, fade, track, place)?,
            "mute" | "unmute" => step(does),
            _ => {
                if place.is_none() || (does != "cut" && said.goal.is_none()) {
                    return unclear("which bars, and where to? As in: copy the clap in bars 9 to 16 to bar 25");
                }
                Step { goal: if does == "cut" { None } else { said.goal }, ..step(does) }
            }
        });
    }
    Ok((say::for_all_alike(said, out), asked))
}

/// The model's answer, held against the sentence.
pub fn steps(said: &Said, answer: &str, tempo: f64) -> Result<Vec<Step>, No> {
    let given: Option<Value> = serde_json::from_str(answer).ok();
    let ops: Option<Vec<Row>> = given
        .as_ref()
        .and_then(|given| given.get("edits"))
        .and_then(Value::as_array)
        .and_then(|ops| ops.iter().map(|op| op.as_object().cloned().filter(|op| op.contains_key("do"))).collect());
    let Some(ops) = ops else { return unclear("the model gave no edit for this. Say it in other words") };
    steps_of(said, &ops, tempo)
}

pub fn steps_of(said: &Said, ops: &[Row], tempo: f64) -> Result<Vec<Step>, No> {
    let first = |does: &str| ops.iter().find(|op| op["do"] == does);
    if let Some(ask) = first("ask") {
        let amount = ask.get("for").is_some_and(|what| what == "amount");
        return unclear(if amount {
            "by how much? Say a number, as in: by 3 dB"
        } else {
            "say one change and its amount"
        });
    }
    if first("cannot").is_some() {
        return cannot_yet("zpkt daw has no edit for this yet");
    }
    if first("tempo").is_some() {
        return cannot_yet(format!("zpkt daw cannot change a song's tempo yet{}", say::new_tempo(said, tempo)));
    }
    let (out, asked) = meant(said, ops)?;
    say::whole(said, &asked, &out, false)?;
    Ok(out)
}

fn eq(asked: &mut Asked, op: &Row, track: &str) -> Result<String, No> {
    let band = text_in(op, "band")?;
    let hz = py::g(asked.take("hz", number_of(op, "hz")?, track, false)?.value);
    if matches!(band, "hp" | "lp") {
        return Ok(format!("{band}={hz}"));
    }
    if !op.contains_key("db") {
        return unclear(format!("by how much at {hz} Hz? As in: cut 3 dB at {hz} Hz"));
    }
    let value = number_of(op, "db")?;
    let n = asked.take("gain", value, track, false)?;
    if n.way != 0 && n.way != (if value < 0.0 { -1 } else { 1 }) {
        return unclear(format!("{} dB more or less at {hz} Hz?", py::g(n.value)));
    }
    Ok(format!("{band}={hz},{}", py::g(value)))
}

fn fade_of(asked: &mut Asked, op: &Row, does: &str, track: &str, place: Option<Bars>) -> Result<Step, No> {
    if place.is_none() {
        return unclear("over which bars? As in: over bars 9 to 16");
    }
    let pans = does == "fade_pan";
    let mut said = |name: &str| -> Result<Option<f64>, No> {
        if !op.contains_key(name) {
            return Ok(None);
        }
        let value = number_of(op, name)?;
        if !pans {
            // There -0.5 and 0.5 may be both ends, and the words name only one.
            adapters::right_end(&asked.said.text, name, value)?;
        }
        let n = asked.take(if pans { "pan" } else { "volume" }, value, track, true)?;
        if value != 0.0 && n.signed && (value < 0.0) != (n.way <= 0) {
            return unclear(format!("is that {0} or -{0}?", py::g(n.value)));
        }
        Ok(Some(if pans { scaled("pan", n).copysign(value) } else { value }))
    };
    let begin = said("from")?; // in the order of the sentence: both may be the same number, once with a minus
    let step = Step { bars: place, ..Step::new("fade", track) };
    Ok(match does {
        "fade_pan" => Step { to: said("to")?, begin, db: false, what: "pan", ..step },
        "fade_out" => Step { to: Some(f64::NEG_INFINITY), ..step },
        "fade_in" => {
            let to = said("to")?;
            Step { to, by: to.is_none().then_some(0.0), begin: Some(f64::NEG_INFINITY), ..step }
        }
        _ => Step { to: said("to")?, begin, ..step },
    })
}
