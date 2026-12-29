//! An edit in plain words: `zpkt daw say SONG "drop the hats 3 dB in bars 17 to 24"`.
//!
//! A small model on this machine says what kind of edit a sentence means. Three things stay with plain code, because a
//! small model is not sure of them: what the words say for certain ([`crate::words`]), every sum, and a no. An answer is
//! taken only if the sentence says each of its numbers, and if nothing the sentence names is left over. Everything else
//! is refused, with what is missing. What comes out are edit lines of `zpkt daw`, tried on a copy of the project.
//!
//! There are three forms of a model. This is the first: it was trained on the song spec of `zpkt.engine`. The second is
//! [`crate::say_daw`], and the third [`crate::say_several`]. [`form`] finds out which one a model reads.

use std::collections::HashSet;

use serde_json::{Value, json};
use zpkt_base::json::{PLAIN, Style};
use zpkt_dsp::envelope::Scale;

use crate::no::{No, cannot_yet, unclear};
use crate::project::{self, Project, kind, named};
use crate::py::{self, Row};
use crate::rx;
use crate::rx::Rx;
use crate::words::{self, BAR, Bars, Number, Said, one_place};

const SHOWN_TEMPO: i64 = 120;
/// What the spec calls the first two returns.
const RETURNS: [&str; 2] = ["space", "echo"];
/// A fader's top, as a gain: +6 dB.
const TOP: f64 = 2.0;

// ---- the model's commands -------------------------------------------------------------------------------------------

/// Each command's fields in the order of the training data, which the model needs: "?" may be left out, "#" is a whole
/// number. A name in `kinds` is what is said there, any other field is a number.
const COMMANDS: [(&str, &str); 19] = [
    ("set_tempo", "tempo"),
    ("set_bars", "bars#"),
    ("set_mix", "track volume_db? pan? send_space? send_echo?"),
    ("add_effect", "owner kind=eq eq_type hz gain_db? q?"),
    ("add_effect", "owner kind=compress threshold_db ratio attack_ms? release_ms? makeup_db? key?"),
    ("add_effect", "owner kind=saturate drive_db mix"),
    ("add_effect", "owner kind=delay time_ms feedback mix"),
    ("add_effect", "owner kind=reverb size damping mix"),
    ("add_effect", "owner kind=limit ceiling_db release_ms"),
    (
        "edit_effect",
        "owner effect_index# eq_type? hz? gain_db? q? threshold_db? ratio? attack_ms? release_ms? makeup_db? key? \
         drive_db? mix? time_ms? feedback? size? damping? ceiling_db?",
    ),
    ("remove_effect", "owner effect_index#"),
    ("set_pad", "track pitch# tune? volume_db? pan?"),
    ("set_steps", "track bar# pitch# steps velocity#?"),
    ("set_pattern_repeat", "track bar# repeat"),
    ("set_line_transpose", "track bar# transpose"),
    ("add_automation", "owner effect_index# param span points shape?"),
    ("add_mixer_automation", "track mixer span points shape?"),
    ("add_track", "name role kit? instrument? group?"),
    ("set_bounce", "span? stems?"),
];

fn why_not(command: &str) -> Option<&'static str> {
    Some(match command {
        "set_bars" => "change a song's length",
        "edit_effect" => "turn a device's knob from words",
        "remove_effect" => "take a device out",
        "set_pad" => "change a drum pad",
        "set_steps" => "write drum steps from words",
        "set_pattern_repeat" => "repeat a pattern from words",
        "set_line_transpose" => "transpose a line",
        "add_automation" => "move a device's knob from words",
        "add_track" => "add a track with an instrument from words",
        "set_bounce" => "set up a bounce from words",
        _ => return None,
    })
}

/// The JSON schema of the model's answer: only its commands, and only the tracks the sentence names.
pub fn schema(said: &Said) -> Value {
    let or_main = |names: Vec<String>| if names.is_empty() { vec!["Main".to_owned()] } else { names };
    let shown = shown(said);
    let owners = words::once(shown.iter().cloned().chain(["Main".to_owned()]));
    let (text, whole) = (json!({"type": "string"}), json!({"type": "integer"}));
    let names = json!({"type": "string", "enum": or_main(shown)});
    let list = |of: &Value| json!({"type": "array", "items": of});
    let one_of = |all: &[&str]| json!({"type": "string", "enum": all});
    let kinds = |name: &str| -> Option<Value> {
        Some(match name {
            "track" | "key" => names.clone(),
            "owner" => json!({"type": "string", "enum": owners}),
            "eq_type" => one_of(&["peak", "low_shelf", "high_shelf", "low_pass", "high_pass"]),
            "span" => json!({"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}),
            "points" => json!({
                "type": "array", "minItems": 1,
                "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
            }),
            "param" | "name" | "kit" | "instrument" => text.clone(),
            "shape" => one_of(&["ramp", "steps"]),
            "mixer" => one_of(&["Volume", "Pan", RETURNS[0], RETURNS[1]]),
            "steps" | "repeat" | "transpose" => list(&whole),
            "role" => one_of(&["kit", "instrument", "group"]),
            "group" | "stems" => list(&names),
            _ => return None,
        })
    };
    let mut variants = Vec::new();
    for (command, fields) in COMMANDS {
        let mut held = Row::from_iter([("op".to_owned(), json!({"const": command}))]);
        let mut needed = vec!["op"];
        for one in fields.split_whitespace() {
            let name = one.trim_end_matches(['#', '?']);
            if let Some(what) = name.strip_prefix("kind=") {
                held.insert("kind".into(), json!({"const": what}));
                needed.push("kind");
                continue;
            }
            // What the answer calls it.
            let key = match name {
                "owner" => "track",
                "mixer" => "param",
                "span" => "bars",
                "role" => "kind",
                name => name,
            };
            let number = || if one.contains('#') { whole.clone() } else { json!({"type": "number"}) };
            held.insert(key.into(), kinds(name).unwrap_or_else(number));
            if !one.ends_with('?') {
                needed.push(key);
            }
        }
        variants.push(json!({"type": "object", "properties": held, "required": needed, "additionalProperties": false}));
    }
    json!({
        "type": "object",
        "properties": {"ops": {"type": "array", "minItems": 1, "maxItems": 4, "items": {"anyOf": variants}}},
        "required": ["ops"],
        "additionalProperties": false,
    })
}

/// The tracks the model hears of: of "hats and clap" only the first.
pub fn shown(said: &Said) -> Vec<String> {
    let others = |name: &String| said.alike.iter().any(|(_, others)| others.contains(name));
    said.tracks.iter().filter(|name| !others(name)).cloned().collect()
}

/// The song as the model is shown it: the tracks the sentence names, each fader at 0 dB and each pan in the middle. It
/// is not told what they really are, so it cannot do sums with them.
pub fn spec(said: &Said) -> String {
    let tracks: Vec<Value> = shown(said)
        .iter()
        .map(|name| json!({"name": name, "instrument": "Operator", "volume_db": 0.0, "pan": 0.0}))
        .collect();
    let song = json!({"tempo": SHOWN_TEMPO, "bars": said.bars, "tracks": tracks});
    zpkt_base::json::dumps(&song, Style { separators: (",", ":"), ..PLAIN })
}

fn bars_said() -> &'static Rx {
    rx!(r"(?i)\s*\b(?:(?:in|on|at|for|over|during|from|between|across|through)\s+)?bars \d+ to \d+")
}

fn gradual(said: &Said) -> bool {
    let fade = rx!(r"(?i)\b(?:automate|fade|ramp|sweep|glide|slowly|gradually|from\s+(?:\S+\s+){1,4}to)\b");
    fade.has(&bars_said().sub(&said.text, |_| String::new()))
}

/// What the model reads. Bars are left out of the sentence, because only its fades have some, and those begin at bar 1
/// in all it was trained on. `steps` puts the real ones back.
pub fn prompt(project: &Project, said: &Said, first: &str) -> Result<String, No> {
    let mut text = said.text.clone();
    if let Some(place) = one_place(said)? {
        let over = if gradual(said) { format!(" over bars 1 to {}", place.1 - place.0 + 1) } else { String::new() };
        text = bars_said().sub(&text, |_| over.clone()).trim_matches([' ', ',', ':']).to_owned();
    }
    for name in &said.returns {
        let at = project.returns().iter().position(|t| named(t) == name).unwrap_or(0);
        let Some(known) = RETURNS.get(at) else {
            return cannot_yet(format!("the model knows a song's first two returns, and {name} is number {}", at + 1));
        };
        text = text.replace(name.as_str(), known);
    }
    let text = text.replace("<|", "< |"); // the sentence cannot end its own turn
    Ok(format!(
        "<|im_start|>system\n{first}\nSPEC:{}<|im_end|>\n<|im_start|>user\n{text}<|im_end|>\n<|im_start|>assistant\n",
        spec(said)
    ))
}

// ---- what was meant -------------------------------------------------------------------------------------------------

/// One edit that was understood. `to` is a new value and `by` a change of the old one: dB for "volume" (and for a send
/// with `db`), -1 to 1 for "pan".
#[derive(Clone, Debug, PartialEq)]
pub struct Step {
    /// volume, pan, send, fade, eq, mute, unmute, cut, move or copy
    pub does: String,
    pub track: String,
    pub to: Option<f64>,
    pub by: Option<f64>,
    /// Both included; None: the whole song.
    pub bars: Option<Bars>,
    /// The number of the return, from 1.
    pub send: usize,
    pub db: bool,
    /// Of a fade: where it comes from, when the sentence says so.
    pub begin: Option<f64>,
    /// What a fade moves.
    pub what: &'static str,
    /// Of an EQ: the words that an edit line has for it.
    pub band: String,
    /// A send's return, by its name instead of its number.
    pub back: String,
    /// The bar that something is moved or copied to.
    pub goal: Option<i64>,
}

impl Step {
    pub fn new(does: &str, track: &str) -> Step {
        Step {
            does: does.into(),
            track: track.into(),
            to: None,
            by: None,
            bars: None,
            send: 0,
            db: true,
            begin: None,
            what: "volume",
            band: String::new(),
            back: String::new(),
            goal: None,
        }
    }
}

pub const PANS: [&str; 8] = ["pan", "panned", "panning", "left", "right", "center", "centre", "middle"];
const SENDS: [&str; 4] = ["send", "sends", RETURNS[0], RETURNS[1]];
/// A number of dB beside one of these is no fader's.
const OTHERS: [&str; 30] = [
    "threshold",
    "ratio",
    "drive",
    "ceiling",
    "limiter",
    "limit",
    "compress",
    "compressor",
    "saturate",
    "saturation",
    "saturator",
    "distortion",
    "delay",
    "reverb",
    "width",
    "wide",
    "wider",
    "shelf",
    "bell",
    "pass",
    "peak",
    "eq",
    "hz",
    "khz",
    "k",
    "attack",
    "release",
    "feedback",
    "tune",
    "pad",
];

fn units(what: &str) -> &'static [&'static str] {
    match what {
        "volume" => &["db", ""],
        "pan" => &["%", ""],
        "send" => &["db", "%", ""],
        "hz" => &["hz", ""],
        _ => &["db"],
    }
}

fn called(what: &str) -> (&'static str, &'static str) {
    match what {
        "volume" => ("level", "lower the hats by 3 dB"),
        "pan" => ("pan", "pan the hats left to -0.3"),
        "send" => ("send", "send the hats to the reverb at -12 dB"),
        "hz" => ("EQ", "high-pass the hats at 200 Hz"),
        _ => ("EQ", "cut 3 dB at 300 Hz on the hats"),
    }
}

/// The numbers of a sentence, taken one by one by the edits that need them.
pub struct Asked<'a> {
    pub said: &'a Said,
    /// Their places in the sentence's numbers.
    pub left: Vec<usize>,
}

impl<'a> Asked<'a> {
    pub fn new(said: &'a Said) -> Asked<'a> {
        Asked { said, left: (0..said.numbers.len()).collect() }
    }

    /// The number of the sentence that the model's one stands for. The model may only repeat what was said, of the track
    /// it was said of, and as what it was said.
    pub fn take(&mut self, what: &str, value: f64, track: &str, anywhere: bool) -> Result<&'a Number, No> {
        Ok(&self.said.numbers[self.place_of(what, value, track, anywhere)?])
    }

    fn place_of(&mut self, what: &str, value: f64, track: &str, anywhere: bool) -> Result<usize, No> {
        let said = self.said;
        let of_it = |n: &Number| n.about.contains(track) || n.about.iter().all(|name| said.returns.contains(name));
        let fits: Vec<usize> = (0..said.numbers.len())
            .filter(|&i| {
                let n = &said.numbers[i];
                units(what).contains(&n.unit.as_str())
                    && same(what, n, value)
                    && (anywhere || self.meant(what, n))
                    && of_it(n)
            })
            .collect();
        let Some(&first) = fits.first() else {
            let (name, example) = called(what);
            return unclear(format!("I read no number for the {name} of {track} in this. Say it as in: {example}"));
        };
        let found = fits.into_iter().find(|i| self.left.contains(i)).unwrap_or(first);
        self.left.retain(|i| *i != found);
        Ok(found)
    }

    fn meant(&self, what: &str, n: &Number) -> bool {
        let near = |those: &[&str]| words::any(&n.near, those);
        let sends = near(&SENDS) || n.about.iter().any(|name| self.said.returns.contains(name));
        match what {
            "volume" => {
                let other = near(&PANS) || near(&OTHERS);
                !sends && !other && (n.unit == "db" || n.value > 1.0 || near(&["volume"]))
            }
            "pan" => near(&PANS),
            "send" => sends,
            _ => true,
        }
    }
}

/// The value that a number stands for.
pub fn scaled(what: &str, n: &Number) -> f64 {
    if matches!(what, "pan" | "send") && n.unit == "%" { n.value / 100.0 } else { n.value }
}

fn same(what: &str, n: &Number, value: f64) -> bool {
    [scaled(what, n), n.value].into_iter().any(|one| py::close(value.abs(), one, 1e-3, 1e-6))
}

/// A level in dB: the new one, or the change.
enum Level {
    To(f64),
    By(f64),
}

impl Level {
    fn into(self, step: Step) -> Step {
        match self {
            Level::To(to) => Step { to: Some(to), ..step },
            Level::By(by) => Step { by: Some(by), ..step },
        }
    }
}

fn level(asked: &mut Asked, value: f64, track: &str, what: &str) -> Result<Level, No> {
    let n = asked.take(what, value, track, false)?;
    let told = py::g(n.value);
    match n.step {
        None => unclear(format!("is {told} dB the new level, or a change? Say 'to {told} dB' or 'by {told} dB'")),
        Some(false) => Ok(Level::To(if n.signed && n.way < 0 { -n.value } else { n.value })),
        Some(true) if n.way == 0 => unclear(format!("{told} dB more or less? Say 'up' or 'down'")),
        Some(true) => Ok(Level::By(f64::from(n.way) * n.value)),
    }
}

fn pan(asked: &mut Asked, value: f64, track: &str) -> Result<f64, No> {
    let said = asked.said;
    if value == 0.0 && said.any(&["center", "centre", "middle", "centered", "centred"]) {
        return Ok(0.0);
    }
    let (left, right) = (said.any(&["left"]), said.any(&["right"]));
    if value.abs() == 1.0 && said.any(&["hard"]) && left != right {
        return Ok(if left { -1.0 } else { 1.0 });
    }
    let n = asked.take("pan", value, track, false)?;
    let far = scaled("pan", n);
    if far > 1.0 {
        return unclear(format!("a pan goes from -1 (left) to 1 (right), or in per cent. {} is neither", py::g(far)));
    }
    if far != 0.0 && n.way == 0 {
        return unclear("to the left or to the right?");
    }
    if n.step == Some(true) && said.any(&["more", "further"]) {
        return cannot_yet("zpkt daw say sets a pan, and does not move one by a bit yet. Say where it should be");
    }
    Ok(f64::from(n.way) * far)
}

fn send(asked: &mut Asked, value: f64, track: &str, step: Step) -> Result<Step, No> {
    let place = asked.place_of("send", value, track, false)?;
    let n = &asked.said.numbers[place];
    if n.unit == "db" {
        asked.left.push(place); // `level` takes it
        return Ok(level(asked, value, track, "send")?.into(step));
    }
    if n.step == Some(true) && n.signed {
        return unclear("say the send's new level, as in: send the hats to the reverb at -12 dB");
    }
    Ok(Step { to: Some(scaled("send", n)), db: false, ..step })
}

fn float_of(op: &Value, name: &str) -> Result<f64, No> {
    op.get(name).and_then(Value::as_f64).ok_or_else(|| No::Form(py::repr(name)))
}

fn text_in<'a>(op: &'a Value, name: &str) -> Result<&'a str, No> {
    op.get(name).and_then(Value::as_str).ok_or_else(|| No::Form(py::repr(name)))
}

fn eq(asked: &mut Asked, op: &Value, track: &str) -> Result<String, No> {
    let kind = match text_in(op, "eq_type")? {
        "high_pass" => "hp",
        "low_pass" => "lp",
        "peak" => "bell",
        "low_shelf" => "ls",
        "high_shelf" => "hs",
        other => return Err(No::Form(py::repr(other))),
    };
    let hz = py::g(asked.take("hz", float_of(op, "hz")?, track, false)?.value);
    if matches!(kind, "hp" | "lp") {
        return Ok(format!("{kind}={hz}"));
    }
    let gain = op.get("gain_db").map_or(Ok(0.0), |_| float_of(op, "gain_db"))?;
    let n = asked.take("gain", gain, track, false)?;
    if n.way == 0 {
        return unclear(format!("{} dB more or less at {hz} Hz?", py::g(n.value)));
    }
    Ok(format!("{kind}={hz},{}", py::g(f64::from(n.way) * n.value)))
}

const STEREO: [&str; 10] = ["side", "sides", "stereo", "wide", "wider", "width", "narrow", "narrower", "mono", "hard"];

/// Whether the model only repeats a pan that it was shown: the sentence asks for none, the answer changes something else,
/// and the track is panned there as it is. A pan that would move the track is still asked about.
fn pan_is_nobodys(project: &Project, said: &Said, op: &Value) -> Result<bool, No> {
    let more = op.as_object().is_some_and(|op| op.keys().any(|key| !matches!(key.as_str(), "op" | "track" | "pan")));
    if said.any(&PANS) || said.any(&STEREO) || !more {
        return Ok(false);
    }
    let track = project.track(text_in(op, "track")?)?;
    let now = track["pan"].as_f64().unwrap_or(0.0);
    Ok(project::moves(track, "pan").is_empty() && py::close(float_of(op, "pan")?, now, 1e-9, 5e-4))
}

/// The model's answer, held against the sentence. It is turned down where it says more than the sentence does, or less,
/// and where zpkt daw has no edit for a command.
pub fn steps(project: &Project, said: &Said, answer: &str) -> Result<Vec<Step>, No> {
    let given: Option<Value> = serde_json::from_str(answer).ok();
    let ops = given.as_ref().and_then(|given| given.get("ops")).and_then(Value::as_array);
    let names: Option<Vec<&str>> =
        ops.and_then(|ops| ops.iter().map(|op| op.get("op").and_then(Value::as_str)).collect());
    let (Some(ops), Some(names)) = (ops, names) else {
        return unclear("the model gave no edit for this. Say it in other words");
    };
    let (mut asked, place, mut out) = (Asked::new(said), one_place(said)?, Vec::<Step>::new());
    for (op, name) in ops.iter().zip(names) {
        if name == "set_tempo" {
            let to = new_tempo(said, project.tempo());
            return cannot_yet(format!("zpkt daw cannot change a song's tempo yet{to}"));
        }
        if name == "add_effect" && text_in(op, "kind")? != "eq" {
            let kind = text_in(op, "kind")?;
            return cannot_yet(format!("zpkt daw cannot add a {kind} device from words yet, only an EQ"));
        }
        if let Some(what) = why_not(name) {
            return cannot_yet(format!("zpkt daw cannot {what} yet"));
        }
        let track = text_in(op, "track")?;
        match name {
            "set_mix" => {
                if place.is_some() && gradual(said) {
                    return unclear(
                        "the model took this for a jump. Say it as in: fade the pad to -20 dB over bars 9 to 16",
                    );
                }
                if op.get("volume_db").is_some() {
                    let new = level(&mut asked, float_of(op, "volume_db")?, track, "volume")?;
                    out.push(new.into(Step { bars: place, ..Step::new("volume", track) }));
                }
                if op.get("pan").is_some() && !pan_is_nobodys(project, said, op)? {
                    let to = pan(&mut asked, float_of(op, "pan")?, track)?;
                    out.push(Step { to: Some(to), bars: place, ..Step::new("pan", track) });
                }
                for (number, field) in ["send_space", "send_echo"].into_iter().enumerate() {
                    if op.get(field).is_some() {
                        let step = Step { bars: place, send: number + 1, ..Step::new("send", track) };
                        out.push(send(&mut asked, float_of(op, field)?, track, step)?);
                    }
                }
            }
            "add_effect" => {
                if place.is_some() {
                    return cannot_yet(
                        "a new EQ is there for the whole song. zpkt daw cannot add one for some bars yet",
                    );
                }
                out.push(Step { band: eq(&mut asked, op, track)?, ..Step::new("eq", track) });
            }
            "add_mixer_automation" => out.push(fade(&mut asked, op, place)?),
            other => return unclear(format!("the model answered with a command that is not one of its own: {other}")),
        }
    }
    let out = for_all_alike(said, out);
    whole(said, &asked, &out, true)?;
    Ok(out)
}

/// The steps, and the same for the others of "hats and clap".
pub fn for_all_alike(said: &Said, mut made: Vec<Step>) -> Vec<Step> {
    let mut at = 0;
    let own = made.len();
    while at < own {
        for name in said.others(&made[at].track) {
            made.push(Step { track: name.clone(), ..made[at].clone() });
        }
        at += 1;
    }
    made
}

/// What the tempo would be, worked out here like any other sum.
pub fn new_tempo(said: &Said, now: f64) -> String {
    let Some(n) = said.numbers.iter().find(|n| matches!(n.unit.as_str(), "bpm" | "")) else { return String::new() };
    let step = n.step == Some(true);
    if step && n.way == 0 {
        return String::new();
    }
    let new = if step { now + f64::from(n.way) * n.value } else { n.value };
    format!(" (from {} to {} BPM)", py::g(now), py::g(new))
}

fn fade(asked: &mut Asked, op: &Value, place: Option<Bars>) -> Result<Step, No> {
    if place.is_none() {
        return unclear("over which bars? As in: over bars 9 to 16");
    }
    let what = match text_in(op, "param")? {
        "Volume" => "volume",
        "Pan" => "pan",
        _ => "send",
    };
    let points = op.get("points").and_then(Value::as_array).ok_or_else(|| No::Form("'points'".into()))?;
    let value_of = |point: Option<&Value>| point.and_then(|p| p.get(1)).and_then(Value::as_f64);
    let (Some(first), Some(last)) = (value_of(points.first()), value_of(points.last())) else {
        return Err(No::Form("'points'".into()));
    };
    if points.len() != 2 {
        return unclear("say where the fade begins and where it ends, as in: from -12 dB to 0 dB over bars 9 to 16");
    }
    let track = text_in(op, "track")?;
    let silent_end = rx!(r"(?i)\bfade\b.*\bout\b|\bto (?:silence|nothing)\b");
    let silent_start = rx!(r"(?i)\bfade\b.*\bin\b|\bfrom (?:silence|nothing)\b");
    let mut values = Vec::new();
    for (k, value) in [first, last].into_iter().enumerate() {
        let text = &asked.said.text;
        let n = match asked.take(what, value, track, true) {
            Ok(n) => n,
            Err(No::Unclear(why)) => {
                let quiet = if k == 1 { silent_end } else { silent_start };
                if quiet.has(text) {
                    values.push(Some(f64::NEG_INFINITY));
                } else if k == 1 && !(what == "volume" && silent_start.has(text)) {
                    return unclear(why);
                } else {
                    values.push(None); // it does not say: where it stands now
                }
                continue;
            }
            Err(other) => return Err(other),
        };
        let minus = n.way < 0 && (what == "pan" || n.signed);
        values.push(Some(if minus { -scaled(what, n) } else { scaled(what, n) }));
    }
    let db = what == "volume" || (what == "send" && asked.said.numbers.iter().any(|n| n.unit == "db"));
    let number = match (what, text_in(op, "param")?) {
        ("send", name) => 1 + RETURNS.iter().position(|one| *one == name).ok_or_else(|| No::Form(py::repr(name)))?,
        _ => 0,
    };
    Ok(Step {
        to: values[1],
        by: values[1].is_none().then_some(0.0),
        begin: values[0],
        bars: place,
        send: number,
        db,
        what,
        ..Step::new("fade", track)
    })
}

/// Is all that the sentence says in what was understood? `negated`: the model does not know "don't".
pub fn whole(said: &Said, asked: &Asked, made: &[Step], negated: bool) -> Result<(), No> {
    if negated && said.any(&["don't", "dont", "not", "except", "without", "unless", "undo"]) {
        return unclear("say only what should change, one edit at a time");
    }
    let done: HashSet<&str> = made.iter().map(|step| step.track.as_str()).collect();
    let missing: Vec<&str> = said.tracks.iter().map(String::as_str).filter(|name| !done.contains(name)).collect();
    if !missing.is_empty() {
        return unclear(format!("what should happen to {}? Say one edit at a time", missing.join(", ")));
    }
    if let Some(&left) = asked.left.first() {
        let n = &said.numbers[left];
        let unit = if n.unit.is_empty() { String::new() } else { format!(" {}", n.unit) };
        return unclear(format!("what is the {}{unit} for? Say one edit at a time", py::g(n.value)));
    }
    if said.goal.is_some() && made.iter().all(|step| step.goal.is_none_or(|goal| goal == 0)) {
        return cannot_yet(
            "the model did not take this for a move or a copy. Say it as in: copy the clap in bars 9 to 16 to bar 25",
        );
    }
    let mut seen = HashSet::new();
    if !made.iter().all(|s| seen.insert((&s.does, &s.track, s.send, &s.back))) {
        return unclear("two of the edits change the same thing. Say one edit at a time");
    }
    Ok(())
}

// ---- the edit lines -------------------------------------------------------------------------------------------------

fn db(gain: f64) -> f64 {
    if gain > 0.0 { 20.0 * gain.log10() } else { f64::NEG_INFINITY }
}

fn said_gain(gain: f64) -> String {
    if gain <= 0.0 { "-inf".into() } else { format!("{}dB", py::g(py::round(db(gain), 2) + 0.0)) }
}

fn said_pan(value: f64) -> String {
    py::g(py::round(value, 3) + 0.0)
}

/// A track's fader, pan or send: where it stands, and what is drawn on it.
struct Control {
    field: String,
    now: f64,
    drawn: Vec<(f64, f64)>,
    /// On which it glides.
    scale: Scale,
    text: fn(f64) -> String,
}

fn point(event: &Value) -> (f64, f64) {
    let number = |k: usize| match event.get(k) {
        Some(Value::Bool(yes)) => f64::from(u8::from(*yes)),
        other => other.and_then(Value::as_f64).unwrap_or(0.0),
    };
    (number(0), number(1))
}

impl Control {
    fn of(track: &Value, step: &Step) -> Result<Control, No> {
        let points = |events: &[Value]| events.iter().map(point).collect();
        let number = |name: &str| track[name].as_f64().unwrap_or(0.0);
        let what = if step.does == "fade" { step.what } else { step.does.as_str() };
        match what {
            "volume" => Ok(Control {
                field: "volume".into(),
                now: number("volume"),
                drawn: points(project::moves(track, "volume")),
                scale: Scale::Fader,
                text: said_gain,
            }),
            "pan" => Ok(Control {
                field: "pan".into(),
                now: number("pan"),
                drawn: points(project::moves(track, "pan")),
                scale: Scale::Same,
                text: said_pan,
            }),
            _ => {
                let sends = project::list(track, "sends");
                let Some(now) = step.send.checked_sub(1).and_then(|n| sends.get(n)) else {
                    return unclear(format!("{} has no send {}: it has {}", named(track), step.send, sends.len()));
                };
                Ok(Control {
                    field: format!("send{}", step.send),
                    now: now.as_f64().unwrap_or(0.0),
                    drawn: points(project::send_moves(track, step.send - 1)),
                    scale: Scale::Send,
                    text: said_gain,
                })
            }
        }
    }

    fn at(&self, beat: f64, after: bool) -> f64 {
        let past = self.drawn.iter().filter(|e| e.0 < beat || (after && e.0 == beat)).count();
        let (past, rest) = self.drawn.split_at(past);
        match (past.last(), rest.first()) {
            (None, None) => self.now,
            (Some(only), None) | (None, Some(only)) => only.1,
            (Some((t0, v0)), Some((t1, v1))) => {
                let (one, other) = (self.scale.to(*v0), self.scale.to(*v1));
                self.scale.back(one + (other - one) * (beat - t0) / (t1 - t0))
            }
        }
    }

    /// What a step makes of a value.
    fn new_value(&self, step: &Step, to: Option<f64>, by: Option<f64>, value: f64) -> Result<f64, No> {
        let decibels = self.field != "pan" && step.db;
        let new = if let Some(by) = by {
            if value <= 0.0 {
                return unclear(format!(
                    "{} is silent there, so there is no level to change. Say 'to -12 dB'",
                    step.track
                ));
            }
            value * zpkt_dsp::pow(10.0, by / 20.0)
        } else {
            let to = to.ok_or_else(|| No::Form("a step needs a number".into()))?;
            if decibels { zpkt_dsp::pow(10.0, to / 20.0) } else { to }
        };
        let top = if self.field == "volume" { TOP } else { 1.0 };
        if new > top * 1.0005 {
            return unclear(format!(
                "that would be {}, and the {} of {} ends at {}",
                said_gain(new),
                self.field,
                step.track,
                said_gain(top)
            ));
        }
        Ok(new.min(top))
    }

    fn drawn_as(&self, track: &str, points: &[(f64, f64)]) -> String {
        let mut told = Vec::new();
        for (k, point) in points.iter().enumerate() {
            if k == 0 || points[k - 1] != *point {
                told.push(format!("{}:{}", py::g(point.0), (self.text)(point.1)));
            }
        }
        format!("{track}.{}@ {}", self.field, told.join(" "))
    }
}

fn beats(bars: Bars) -> (f64, f64) {
    ((bars.0 - 1) as f64 * BAR, bars.1 as f64 * BAR)
}

fn moved(step: &Step) -> Result<String, No> {
    let (begin, end) = beats(step.bars.ok_or_else(|| No::Form("which bars?".into()))?);
    let to = step.goal.filter(|goal| *goal != 0).map(|goal| format!(" to {}", py::g((goal - 1) as f64 * BAR)));
    Ok(format!("{}: {} {} {}{}", step.track, step.does, py::g(begin), py::g(end), to.unwrap_or_default()))
}

fn truth(value: &Value) -> bool {
    value.as_bool().unwrap_or_else(|| value.as_f64().is_some_and(|value| value != 0.0))
}

/// A mute, or its end. What is drawn on the switch elsewhere in the song stays. A mute of the whole song has no place
/// for it, so the track then plays everywhere once it is back.
fn switched(project: &Project, track: &Value, step: &Step) -> Vec<String> {
    let (name, new) = (&step.track, step.does == "unmute");
    let on_at = |point: &Value| (point[0].as_f64().unwrap_or(0.0), truth(&point[1]));
    let drawn: Vec<(f64, bool)> = project::moves(track, "on").iter().map(on_at).collect();
    let whole = |on: bool| {
        let take_away = (!drawn.is_empty()).then(|| format!("{name}.on@"));
        take_away.into_iter().chain([format!("{name}.on={on}")]).collect()
    };
    let Some(bars) = step.bars else { return whole(new) };
    let ((begin, end), last) = (beats(bars), project.end_beat());
    let was = |beat: f64| match drawn.iter().rfind(|point| point.0 <= beat).or(drawn.first()) {
        Some(point) => point.1,
        None => truth(&track["on"]),
    };
    let mut at = vec![0.0, begin];
    at.extend((end < last).then_some(end));
    at.extend(drawn.iter().map(|point| point.0).filter(|beat| *beat > 0.0));
    at.sort_by(f64::total_cmp);
    let mut points: Vec<(f64, bool)> = Vec::new();
    for beat in at {
        let on = if begin <= beat && beat < end { new } else { was(beat) };
        if points.last().is_none_or(|point| point.1 != on) {
            points.push((beat, on));
        }
    }
    if let [(_, on)] = points[..] {
        return whole(on); // there is nothing to draw
    }
    let told = points.iter().map(|(beat, on)| format!("{}:{}", py::g(*beat), if *on { "on" } else { "off" }));
    vec![format!("{name}.on@ {}", told.collect::<Vec<_>>().join(" "))]
}

/// The steps as edit lines of `zpkt daw`, with each sum done from the project's own values.
pub fn lines(project: &Project, made: &[Step]) -> Result<Vec<String>, No> {
    let mut out = Vec::new();
    for step in made {
        if ["mute", "unmute"].contains(&step.does.as_str()) {
            out.extend(switched(project, project.track(&step.track)?, step));
        } else {
            out.push(line(project, step)?);
        }
    }
    Ok(out)
}

fn line(project: &Project, step: &Step) -> Result<String, No> {
    let track = project.track(&step.track)?;
    match step.does.as_str() {
        "eq" => {
            let beats = step.bars.map(|(first, last)| (py::g((first - 1) as f64 * BAR), py::g(last as f64 * BAR)));
            let beats = beats.map(|(begin, end)| format!(" beats={begin}-{end}")).unwrap_or_default();
            return Ok(format!("{}/+device eq {}{beats}", step.track, step.band));
        }
        "cut" | "move" | "copy" => return moved(step),
        _ => {}
    }
    let mut step = step.clone();
    if !step.back.is_empty() {
        let at = project.returns().iter().position(|t| named(t) == step.back);
        step.send = 1 + at.ok_or_else(|| No::Form(format!("{} is not in list", py::repr(&step.back))))?;
    }
    let c = Control::of(track, &step)?;
    let new = |value: f64| c.new_value(&step, step.to, step.by, value);
    let drawn: Vec<(f64, f64)> = c.drawn.iter().map(|e| (e.0.max(0.0), e.1)).collect();
    let Some(bars) = step.bars else {
        if drawn.is_empty() {
            return Ok(format!("{}.{}={}", step.track, c.field, (c.text)(new(c.now)?)));
        }
        if step.by.is_none() {
            return unclear(format!(
                "the {} of {} moves in this song. Say the bars, or a change like 'by -3 dB'",
                c.field, step.track
            ));
        }
        let points: Vec<(f64, f64)> = drawn.iter().map(|(b, v)| Ok((*b, new(*v)?))).collect::<Result<_, No>>()?;
        return Ok(c.drawn_as(&step.track, &points));
    };
    let (begin, end) = beats(bars);
    let (into, onward) = (c.at(begin, false), c.at(end, true));
    let mut points: Vec<(f64, f64)> = drawn.iter().filter(|p| p.0 < begin).copied().collect();
    if points.is_empty() && begin > 0.0 {
        points.push((0.0, into));
    }
    if begin > 0.0 {
        points.push((begin, into));
    }
    if step.does == "fade" {
        let first = match step.begin {
            Some(from) => c.new_value(&step, Some(from), None, 1.0)?,
            None => c.at(begin, true),
        };
        points.extend([(begin, first), (end, new(c.at(end, false))?)]); // and there it stays, unless more is drawn
    } else {
        points.push((begin, new(c.at(begin, true))?));
        for (b, v) in drawn.iter().filter(|p| begin < p.0 && p.0 < end) {
            points.push((*b, new(*v)?));
        }
        points.push((end, new(c.at(end, false))?));
    }
    if (!drawn.is_empty() || step.does != "fade") && end < project.end_beat() {
        points.push((end, onward));
        points.extend(drawn.iter().filter(|p| p.0 > end));
    }
    Ok(c.drawn_as(&step.track, &points))
}

// ---- is it the same edit? -------------------------------------------------------------------------------------------

/// An envelope without the points that change nothing: one that stands as high as both its neighbours.
fn plainly(points: &[Value]) -> Vec<Value> {
    let mut out = Vec::new();
    for (k, point) in points.iter().enumerate() {
        let value = &point[1];
        let sides = [k.checked_sub(1), Some(k + 1)].into_iter().flatten().filter_map(|i| points.get(i));
        if k == 0 || !sides.into_iter().all(|side| alike(value, &side[1])) {
            out.push(json!([if k == 0 { json!(0.0) } else { point[0].clone() }, value]));
        }
    }
    out
}

/// The song's real mix, to be written down beside what the model read, which has stand-ins for it (`spec`).
pub fn mix_of(project: &Project) -> Row {
    // None: silent.
    let level = |gain: &Value| {
        let gain = gain.as_f64().unwrap_or(0.0);
        if gain > 0.0 { json!(py::round(db(gain), 2) + 0.0) } else { Value::Null }
    };
    let tracks: Vec<Value> = project
        .tracks()
        .iter()
        .map(|t| {
            let keys = |name: &str| {
                let held = t.get(name).and_then(Value::as_object);
                held.into_iter().flat_map(|row| row.keys().cloned()).collect::<Vec<_>>()
            };
            let mut moves = keys("moves");
            let number = |k: String| format!("send{}", k.parse::<usize>().map_or(0, |n| n + 1));
            moves.extend(keys("send_moves").into_iter().map(number));
            moves.sort();
            json!({
                "name": t["name"], "kind": t["kind"], "db": level(&t["volume"]),
                "pan": py::round(t["pan"].as_f64().unwrap_or(0.0), 3) + 0.0,
                "sends": project::list(t, "sends").iter().map(level).collect::<Vec<_>>(), "moves": moves,
            })
        })
        .collect();
    let bars = (project.end_beat() / BAR).ceil() as i64;
    Row::from_iter([
        ("tempo".to_owned(), json!(project.tempo())),
        ("bars".to_owned(), json!(bars)),
        ("tracks".to_owned(), Value::Array(tracks)),
    ])
}

/// The project's tracks with these edits, each envelope in its shortest form.
pub fn heard_as(project: &Project, lines: &[String]) -> Result<Vec<Value>, No> {
    let mut tracks = project::apply(project, lines)?.tracks().to_vec();
    for track in &mut tracks {
        for name in ["moves", "send_moves"] {
            for points in
                track.get_mut(name).and_then(Value::as_object_mut).into_iter().flat_map(|row| row.values_mut())
            {
                if let Value::Array(all) = points {
                    *all = plainly(all);
                }
            }
        }
    }
    Ok(tracks)
}

/// The same project, up to the last bit of a sum.
pub fn alike(one: &Value, other: &Value) -> bool {
    let number = |value: &Value| match value {
        Value::Bool(yes) => Some(f64::from(u8::from(*yes))),
        value => value.as_f64(),
    };
    match (one, other) {
        (Value::Object(a), Value::Object(b)) => {
            let skip = |key: &str| matches!(key, "drawn" | "name" | "xml" | "print");
            let held = |row: &Row, key: &str| row.get(key).cloned().unwrap_or(Value::Null);
            a.keys().chain(b.keys()).all(|key| skip(key) || alike(&held(a, key), &held(b, key)))
        }
        (Value::Array(a), Value::Array(b)) => a.len() == b.len() && a.iter().zip(b).all(|(x, y)| alike(x, y)),
        _ => match (number(one), number(other)) {
            (Some(a), Some(b)) => py::close(a, b, 2e-3, 1e-3),
            _ => one == other,
        },
    }
}

pub fn all_alike(one: &[Value], other: &[Value]) -> bool {
    one.len() == other.len() && one.iter().zip(other).all(|(a, b)| alike(a, b))
}

// ---- all of it ------------------------------------------------------------------------------------------------------

/// What the model is asked: one text, or for the third form a list of messages, which the server puts into the words of
/// the model it holds.
#[derive(Clone, Debug)]
pub enum Ask {
    Text(String),
    Messages(Vec<(&'static str, String)>),
}

/// The model: what it is asked, and the JSON schema of its answer, to its answer.
pub type Model<'a> = &'a dyn Fn(&Ask, &Value) -> Result<String, No>;

/// The first two forms read a sentence that names a track, or the tempo.
fn read_for_a_model(project: &Project, asked: &str) -> Result<Said, No> {
    let said = words::read(project, asked)?;
    if said.tracks.is_empty() && !said.any(&["tempo", "bpm", "faster", "slower", "speed"]) {
        let names: Vec<&str> =
            project.tracks().iter().filter(|t| !matches!(kind(t), "return" | "main")).map(named).collect();
        let more = if names.len() > 12 { format!(" and {} more", names.len() - 12) } else { String::new() };
        let some = names[..names.len().min(12)].join(", ");
        return unclear(format!("which track? This song has {some}{more}"));
    }
    one_place(&said)?; // two places are asked about before the model is
    Ok(said)
}

/// The edit lines a sentence stands for. They are tried on a copy of the project, which stays as it is. `first` is the
/// first form's opening sentence; without one the model is taken for the second form, and with the third form's own for
/// that one.
pub fn understood(project: &Project, asked: &str, model: Model, first: &str) -> Result<Vec<String>, No> {
    if first == crate::say_several::FIRST {
        let got = crate::say_several::understood(project, asked, model)?;
        return new_ones(project, crate::say_several::or_nothing(&got)?);
    }
    let said = read_for_a_model(project, asked)?;
    let meant = if first.is_empty() {
        let answer = model(&Ask::Text(crate::say_daw::prompt(&said)), &crate::say_daw::schema(&said))?;
        crate::say_daw::steps(&said, &answer, project.tempo())?
    } else {
        let answer = model(&Ask::Text(prompt(project, &said, first)?), &schema(&said))?;
        steps(project, &said, &answer)?
    };
    new_ones(project, lines(project, &meant)?)
}

/// The lines, if they change the song.
fn new_ones(project: &Project, made: Vec<String>) -> Result<Vec<String>, No> {
    if made.iter().any(|line| line.contains(';')) {
        return cannot_yet("a track with ';' in its name cannot be edited this way");
    }
    if !project::changes(project, &made)? {
        return unclear("it is like that already");
    }
    Ok(made)
}
