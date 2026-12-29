//! More power for a sound: "compress the kick", "drive the kick a bit", "make the kick hit harder, seven ways".
//!
//! A kind of edit of `zpkt daw chat` (`crate::kinds`). It adds a device to a track, as an EQ is added. So the model needs no name
//! of a plug-in or of a knob, and hears nothing that a plain edit doesn't tell it.
//!
//! ```text
//! {"do": "compress", "track": "Kick", "amount": 6, "attack": 20, "release": 80, "up": 3}
//! {"do": "compress", "track": "Kick", "threshold": -18, "ratio": 4}      where the message gives them
//! {"do": "drive", "track": "Kick", "amount": 6}      a soft bend: fuller and warmer
//! {"do": "clip", "track": "Kick", "amount": 4}       the tips are cut off, so all the rest can be louder
//! ```
//!
//! **The model says how much, and zpkt finds the settings.** A threshold means nothing to someone who can't hear how loud the
//! track is. So "amount" is what the loudest moments lose, in dB, or how far they are pushed over the edge. zpkt renders the
//! track by itself and finds the threshold, or the drive, where that comes out (`fits`). Drive and clipping leave the peaks as
//! high as they were. What was measured stays on this machine: `told` leaves it out.
//!
//! **Power has more than one way** (`ways`). A message that wants a harder kick, and doesn't say how, gets a version for each. As
//! many as it asks for: "give me seven".

use serde_json::Value;
use zpkt_base::audio::Sides;
use zpkt_base::project::{get, list, text};
use zpkt_dsp::compressor::Compressor;
use zpkt_dsp::{Memory, Num, Stereo};
use zpkt_words::orders::Edit;
use zpkt_words::rx::Rx;
use zpkt_words::{Project, Row, py, rx};

use crate::ears::{pair, pairs};
use crate::kinds::{Hear, Kind};
use crate::sound::Sound;
use crate::words::{spread_out, track, track_of};
use crate::{Wrong, checks};

/// What a number may be. A drive has the first two.
const LIMITS: [(&str, f64, f64); 7] = [
    ("amount", 0.5, 20.0),
    ("mix", 5.0, 100.0),
    ("ratio", 1.5, 20.0),
    ("attack", 0.1, 200.0),
    ("release", 5.0, 1000.0),
    ("up", 0.0, 18.0),
    ("threshold", LOWEST, 0.0),
];
const LOWEST: f64 = -60.0;
const USUAL: [(&str, f64); 4] = [("ratio", 4.0), ("attack", 10.0), ("release", 80.0), ("mix", 100.0)];
const KNEE: f64 = 6.0;
/// dB: how loud the loudest moments of a track are taken to be when it can't be played by itself.
const UNHEARD: f64 = -6.0;
/// Of the loudest: below that nobody hears what a compressor does.
const QUIET: f32 = 0.01;
/// Versions, where the message names no number.
const MANY: usize = 5;

pub fn compress() -> &'static Rx {
    rx!(r"(?i)\bcompress(?:ed|es|ing|ion|or|ors)?\b|\bsquash(?:ed)?\b|\bsquish(?:ed)?\b|\bglue (?:the|my|it|them)\b")
}

/// "I'm clipping" and "the clips" are something else.
pub fn drive() -> &'static Rx {
    rx!(concat!(
        r"(?i)\b(?:over)?drive(?:n)?\b|\bdistort (?:the|it|my|them)\b|\b(?:add|some|more|with|bit of|little) distortion\b|\bsaturat(?:e|ed|ion|or)\b|\bgrit(?:ty|tier)?\b|\bcrunch(?:y|ier)?\b",
        r"|\b(?:soft|hard)[- ]?clip(?:ped|per|ping)?\b|\bclipper\b|\bclip (?:the|it|my)\b|\bclipping (?:on|to|for)\b"
    ))
}

/// What it is for.
fn power() -> &'static Rx {
    rx!(concat!(
        r"(?i)\bpunch(?:y|ier)?\b|\bpower(?:ful)?\b|\bhits? harder\b|\bhitting harder\b|\bharder(?:[- ]hitting)?\b|\bheav(?:y|ier)\b|\bfat(?:ter)?\b",
        r"|\bbig(?:ger)?\b|\bhuge\b|\bweight(?:ier)?\b|\bimpact\b|\bslams?\b|\bsmacks?\b|\bthump(?:s|ier|y)?\b|\bknocks?\b|\bbeef(?:y|ier)?\b|\bstronger\b|\bbody\b"
    ))
}

const NUMBERS: [(&str, usize); 7] =
    [("two", 2), ("three", 3), ("four", 4), ("five", 5), ("six", 6), ("seven", 7), ("eight", 8)];

/// "The kick" is the bus of its parts, where it has one.
const WAYS: [&str; 8] = [
    r#"with "drive" on the kick: warmer and fuller, with the same peaks"#,
    r#"with "clip" on the kick: its tips come off, and it goes up by 1 or 2 dB with "level""#,
    r#"with "compress" on the kick: a slow attack (20 to 35 ms) lets the first hit through, and "up" brings the body behind it up"#,
    "with EQ on the kick alone: more of its lowest weight (45 to 70 Hz), and less of the box sound (200 to 400 Hz)",
    "by making room: the bass and other low tracks that are heard at the same time get quieter, or lose their lows with hp or ls. Leave the kick as it is",
    r#"with a hard "compress" on the kick (amount 10 to 14, attack 1 to 3 ms) beside the plain sound (mix 30 to 50), for density"#,
    "by its click: EQ on the kick between 2 and 5 kHz, so that each hit is heard at once, and a little less around 300 Hz",
    r#"with two steps on the kick: first EQ for its low weight, and then "drive""#,
];
/// Where the message names the tool.
const BY_COMPRESSING: [&str; 4] = [
    r#"with "compress", a slow attack (20 to 35 ms) and a medium amount (5 to 7): the first hit stays, and the body comes up"#,
    r#"with a hard "compress" (amount 10 to 14, attack 1 to 3 ms) beside the plain sound (mix 30 to 50): dense, and still open"#,
    r#"with a gentle "compress" (amount 2 to 4), a quick attack (1 to 5 ms) and a quick release: tight and even"#,
    r#"with a strong "compress" (amount 8 to 10), an attack of about 10 ms and a long release (200 ms or more): it pumps"#,
];
const BY_DRIVING: [&str; 4] = [
    r#"with a medium "drive" (amount 5 to 7): warm and full"#,
    r#"with "clip" (amount 3 to 5): the tips come off, and the rest gets loud"#,
    r#"with a strong "drive" (amount 12 to 15) beside the plain sound (mix 25 to 40): grit under a clean hit"#,
    r#"with a gentle "drive" (amount 2 to 4), so that it is felt more than it is heard"#,
];
/// A round after a round.
const NEAR: [&str; 5] = [
    "go one small step further in the direction that the person liked",
    "the same idea as the person liked, at about half of its strength",
    "the same idea as the person liked, with other times or other frequencies",
    "what the person liked, with a little EQ on the kick on top of it",
    "what the person liked, with a little more room for it from the bass",
];

pub struct Punch;

impl Kind for Punch {
    fn name(&self) -> &'static str {
        "punch"
    }

    fn does(&self) -> &'static [&'static str] {
        &["compress", "drive", "clip"]
    }

    fn wanted(&self, message: &str, song: &Row, before: &[Row]) -> bool {
        !tools(message, song).is_empty()
            || is_for_power(message, song)
            || (asks_for_several(message) && before.iter().any(|row| is_for_power(&py::said(row, "message"), song)))
    }

    fn forms(&self, _message: &str, _project: &Project, _song: &Row, _before: &[Row]) -> String {
        r#"{"do":"compress","track":T,"amount":6,"attack":20,"release":80,"up":3}  a compressor at the end of T's effects. amount: how many dB its loudest moments lose. 2 to 4 is gentle, 6 to 8 is plain to hear, 10 and more is hard. attack and release in ms: a slow attack (20 or more) keeps the punch, a quick one (1 to 5) tames it. up: how many dB louder everything gets afterwards, about half of the amount. Optional: "ratio":4, and "mix":40 for 40% of it beside the plain sound.
Write "threshold":-18 (dB) in place of "amount" only when the message gives a threshold. It holds for the whole song, so it has no "bars". A compressor that is there already stays, and a new one comes behind it.
{"do":"drive","track":T,"amount":6}  bends the sound softly, so it gets warmer and fuller. {"do":"clip","track":T,"amount":4}  cuts the tips off hard. amount: how many dB the loudest moments are pushed over the edge. 2 to 4 is gentle, 6 to 9 is plain to hear, 12 and more is distorted. The peaks stay as high as they were. "mix" as above, no "bars".
When several tracks play into one bus or group ("in Kick bus"), they are parts of one sound: work on the bus."#.into()
    }

    fn edits(&self, raw: &Edit, project: &Project, song: &Row) -> Result<Vec<Edit>, Wrong> {
        let does = raw.get("do").and_then(Value::as_str).unwrap_or_default();
        let compresses = does == "compress";
        let mut own = Vec::new();
        for (name, low, high) in LIMITS.into_iter().take(if compresses { LIMITS.len() } else { 2 }) {
            if let Some(value) = raw.get(name).filter(|value| !value.is_null()) {
                own.push((name, within(name, value, low, high)?));
            }
        }
        let said = |name: &str| own.iter().find(|(own, _)| *own == name).map(|(_, value)| *value);
        let given = said("threshold").is_some();
        let amount = said("amount").filter(|_| !given);
        if !given && amount.is_none() {
            return Err(Wrong::new("\"amount\" is missing: how many dB"));
        }
        let mut numbers: Vec<(&str, f64)> = vec![];
        if compresses {
            numbers.extend(USUAL);
            numbers.push(("up", amount.map_or(0.0, |amount| py::round(amount / 2.0, 1))));
        } else {
            numbers.push(("mix", 100.0));
        }
        for (name, value) in own.into_iter().filter(|(name, _)| !(given && *name == "amount")) {
            match numbers.iter_mut().find(|(own, _)| *own == name) {
                Some(own) => own.1 = value,
                None => numbers.push((name, value)),
            }
        }
        let (tag, name) = if compresses { ("Compressor2", "compressor") } else { ("Saturator", "Saturator") };
        let there = |t: &Value| list(t, "devices").iter().any(|device| text(device, "tag") == tag);
        if !project.tracks().iter().any(there) {
            return Err(Wrong::never(format!("zpkt can add a {name} only to a song that has one of Live's already")));
        }
        let who = raw.iter().filter(|(name, _)| matches!(name.as_str(), "do" | "track" | "tracks"));
        let mut out = Vec::new();
        for one in spread_out(&who.map(|(name, value)| (name.clone(), value.clone())).collect(), song)? {
            let heard = track(song, track_of(&one)).map(|t| pairs(get(t, "heard"))).unwrap_or_default();
            if let Some((first, last)) = raw.get("bars").and_then(pair)
                && heard.iter().any(|(a, b)| *a < first || last < *b)
            {
                return Err(Wrong::never(format!(
                    "zpkt can {does} a track only for the whole song so far, not for some bars"
                )));
            }
            let mut edit = Edit::new();
            edit.insert("do".into(), does.into());
            edit.insert("track".into(), track_of(&one).into());
            edit.extend(numbers.iter().map(|(name, value)| ((*name).to_owned(), Value::from(*value))));
            out.push(edit);
        }
        Ok(out)
    }

    /// The threshold at which the loudest moments lose `amount`, or the drive that pushes them so far over the edge.
    fn fits(&self, mut edit: Edit, hear: Hear) -> Edit {
        if edit.contains_key("threshold") {
            return edit;
        }
        let peak = |sound: &Sound| sound.sides.iter().flatten().fold(0f32, |most, x| x.abs().max(most));
        let sound = hear(track_of(&edit)).filter(|sound| peak(sound) > 0.0);
        let amount = of(&edit, "amount");
        if edit.get("do").is_some_and(|does| does != "compress") {
            let peak = sound.as_ref().map_or(UNHEARD, |sound| 20.0 * f64::from(peak(sound).log10()));
            edit.insert("push".into(), py::round((amount - peak).min(36.0), 1).into());
            edit.insert("out".into(), py::round(peak.clamp(-36.0, 0.0), 1).into());
        } else {
            let threshold = match &sound {
                Some(sound) => threshold(&edit, &sound.sides, f64::from(sound.rate)),
                None => py::round((UNHEARD - amount / (1.0 - 1.0 / of(&edit, "ratio"))).max(LOWEST), 1),
            };
            edit.insert("threshold".into(), threshold.into());
        }
        if sound.is_none() {
            edit.insert("guess".into(), true.into());
        }
        edit
    }

    fn lines(&self, edit: &Edit, _project: &Project) -> Result<Vec<String>, Wrong> {
        let g = |name: &str| py::g(of(edit, name));
        let (track, wet) = (track_of(edit), py::g(of(edit, "mix") / 100.0));
        let line = match edit.get("do").and_then(Value::as_str) {
            Some("compress") => format!(
                "{track}/+device comp threshold={}dB ratio={} attack={} release={} knee={} gain={}dB wet={wet} peak=on",
                g("threshold"),
                g("ratio"),
                g("attack"),
                g("release"),
                py::g(KNEE),
                g("up")
            ),
            does => {
                let kind = if does == Some("drive") { "soft" } else { "hard" };
                format!("{track}/+device drive drive={}dB type={kind} out={}dB wet={wet}", g("push"), g("out"))
            }
        };
        Ok(vec![line])
    }

    fn plain(&self, edit: &Edit) -> String {
        let (track, g) = (track_of(edit), |name: &str| py::g(of(edit, name)));
        let mix = if of(edit, "mix") < 100.0 { format!(", {}% of it", g("mix")) } else { String::new() };
        let how = match edit.get("do").and_then(Value::as_str) {
            Some("compress") => {
                if edit.contains_key("amount") {
                    format!("up to {} dB", g("amount"))
                } else {
                    format!("from {} dB, {} to 1", g("threshold"), g("ratio"))
                }
            }
            does => {
                let how = if does == Some("drive") { "driven softly" } else { "clipped" };
                return format!("{track} {how} by {} dB{mix}", g("amount"));
            }
        };
        let up = if of(edit, "up") == 0.0 { String::new() } else { format!(", then {} dB up", g("up")) };
        format!("{track} compressed {how}, attack {} ms, release {} ms{mix}{up}", g("attack"), g("release"))
    }

    /// An amount that is a guess, and a ratio of the message that the edit doesn't have.
    fn doubt(&self, message: &str, _raw: &Edit, edit: &Edit, _project: &Project) -> String {
        if py::yes(edit, "guess") {
            return format!(
                "zpkt couldn't play {} by itself, so the {} dB are a guess",
                track_of(edit),
                py::g(of(edit, "amount"))
            );
        }
        let ratio = rx!(r"\bratio (?:of |to )?(\d+(?:\.\d+)?)|\b(\d+(?:\.\d+)?)\s*(?::|to)\s*1\b");
        let said = ratio.find(message).filter(|_| edit.contains_key("ratio"));
        let said = said.and_then(|m| m.get(1).or(m.get(2)));
        match said.filter(|said| py::float(said) != Some(of(edit, "ratio"))) {
            Some(said) => format!("you said a ratio of {said}"),
            None => String::new(),
        }
    }

    /// Without what zpkt measured.
    fn told(&self, edit: &Edit) -> Edit {
        let hidden = |name: &str| {
            matches!(name, "guess" | "push" | "out") || (name == "threshold" && edit.contains_key("amount"))
        };
        let usual =
            |name: &str, value: &Value| USUAL.iter().any(|(own, is)| *own == name && value.as_f64() == Some(*is));
        let kept = edit.iter().filter(|(name, value)| !hidden(name) && !usual(name, value));
        kept.map(|(name, value)| (name.clone(), value.clone())).collect()
    }

    fn ways(&self, message: &str, song: &Row) -> Vec<String> {
        let (several, count, tools) = (asks_for_several(message), count(message), tools(message, song));
        let (ways, most): (Vec<&str>, usize) = if !tools.is_empty() {
            // it is chosen, so only the use of it differs
            (if several { tools.concat() } else { vec![] }, 3)
        } else if is_for_power(message, song) {
            // "make the kick punchier" leaves open how, and "kick up 2 dB for more punch" doesn't
            let loose = || !checks::sized(&checks::song_of(song), message);
            (if several || loose() { WAYS.to_vec() } else { vec![] }, MANY)
        } else {
            (if several { NEAR.to_vec() } else { vec![] }, MANY)
        };
        ways.into_iter().take(count.unwrap_or(most)).map(str::to_owned).collect()
    }
}

/// What the message names itself: the ways of each tool.
fn tools(message: &str, song: &Row) -> Vec<&'static [&'static str]> {
    let bare = bare(message, song);
    let compress = compress().has(&bare).then_some(&BY_COMPRESSING[..]);
    compress.into_iter().chain(drive().has(&bare).then_some(&BY_DRIVING[..])).collect()
}

fn bare(message: &str, song: &Row) -> String {
    checks::without_names(&checks::song_of(song), message, false)
}

/// Is a kick to get more power? "Too heavy" and "less punch" are the other way.
fn is_for_power(message: &str, song: &Row) -> bool {
    let drum = rx!(r"(?i)\b(?:kicks?|kick ?drums?|bass ?drums?)\b");
    let away = rx!(r"(?i)\b(?:too|less|not (?:so|as)|softer|weaker|lighter|without|no|undo|mute|remove)\b");
    drum.has(message) && power().has(&bare(message, song)) && !away.has(message)
}

fn asks_for_several(message: &str) -> bool {
    rx!(r"(?i)\b(?:versions?|options?|ways|ideas|takes|alternatives|variations?|variants?|round)\b").has(message)
}

fn count(message: &str) -> Option<usize> {
    let found = rx!(
        r"(?i)\b(?P<n>[2-8]|two|three|four|five|six|seven|eight)\s+(?:\w+\s+){0,2}?(?:versions|options|ways|ideas|takes|alternatives|variations|variants)\b"
    );
    let said = found.find(message)?.name("n")?.to_lowercase();
    NUMBERS.iter().find(|(word, _)| *word == said).map(|(_, n)| *n).or_else(|| said.parse().ok())
}

fn within(name: &str, value: &Value, low: f64, high: f64) -> Result<f64, Wrong> {
    let found = value.as_f64().filter(|value| (low..=high).contains(value));
    found.ok_or_else(|| Wrong::new(format!("\"{name}\" is a number from {} to {}", py::g(low), py::g(high))))
}

fn of(edit: &Edit, name: &str) -> f64 {
    edit.get(name).and_then(Value::as_f64).unwrap_or(0.0)
}

/// The loudest side of each moment.
fn loud<X: Copy>(sides: &[Vec<X>], to: impl Fn(X) -> f32) -> Vec<f32> {
    let long = sides.iter().map(Vec::len).min().unwrap_or(0);
    (0..long).map(|n| sides.iter().map(|side| to(side[n]).abs()).fold(0.0, f32::max)).collect()
}

/// In dB, by trying. The lower the threshold, the more is taken off, so each try halves what is left.
fn threshold(edit: &Edit, sides: &Sides, rate: f64) -> f64 {
    let before = loud(sides, |x| x);
    let quiet = QUIET * before.iter().copied().fold(0.0, f32::max);
    let sound: Stereo = [0, 1].map(|side| sides[side.min(sides.len() - 1)].iter().map(|x| f64::from(*x)).collect());
    let mut set = Compressor {
        threshold: Num::One(1.0),
        ratio: Num::One(of(edit, "ratio")),
        attack: of(edit, "attack"),
        release: of(edit, "release"),
        knee: KNEE,
        peak: true,
        look: 0,
        gain: Num::One(0.0),
        makeup: false,
        wet: 1.0,
        key_cut: None,
        keyed: false,
    };
    let amount = of(edit, "amount") as f32;
    let (mut low, mut high) = (LOWEST, 0.0);
    while high - low > 0.1 {
        let tried = f64::midpoint(low, high);
        set.threshold = Num::One(10f64.powf(tried / 20.0));
        let after = loud(&set.run(sound.clone(), None, rate, &mut Memory::default(), true), |x| x as f32);
        let left = before.iter().zip(after).filter(|(was, _)| **was > quiet).map(|(was, now)| now / was);
        if -20.0 * left.fold(f32::INFINITY, f32::min).log10() > amount { low = tried } else { high = tried }
    }
    py::round(low, 1)
}
