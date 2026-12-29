//! `zpkt daw hear`: a question about the sound, answered by measuring it, on this machine and with no model.
//!
//! - "how loud is the drop?", "is the kick louder than in the intro?", "what's the loudest track in bars 33 to 48?"
//! - "does the bass mask the kick?", "how strong is the kick's low end?"
//! - "what's harsh in bars 40 to 48?", "is the bass muddy?", "how wide is the drop?"
//! - "bring the drop to -8 LUFS" is an edit whose size has to be measured first.
//!
//! [`question`] says by the words alone whether a message is one of these. When it isn't sure, it is none, and the message
//! goes where every message goes. [`answer`] has the tracks rendered, measures them (`zpkt_dsp::hear`) and says what came of
//! it in a sentence or two. Where an edit follows from the numbers, it is offered: a "yes" makes it, and then the same is
//! measured again. It never says more than was measured: whether something is too much is for a person's ears.
//!
//! Only what can be heard counts: a track whose way to the master is shut somewhere is left out (`crate::audible`). When the
//! track that is asked about is one, the answer says what is muted, and which tracks play that part instead.
//!
//! Sections have no names in a song. They are what the person called them: "the drop is bars 33 to 64".

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{LazyLock, Mutex, PoisonError};

use serde_json::{Value, json};
use zpkt_base::{audio, rig::Rig};
use zpkt_dsp::hear::{self, Moments, Spectrum, db};
use zpkt_project::{args::Args, commands::current_as, logbook};

use crate::audible::{self, Ways};
use crate::message::Message;
use crate::no::{self, No};
use crate::orders::Edit;
use crate::planlog;
use crate::project::{Project, kind, list, named};
use crate::py::{self, whole};
use crate::rx;
use crate::rx::Rx;
use crate::say_several::{self, MAIN};
use crate::words::{self, BAR, Bars};

/// Under this difference two sounds are as loud as each other for the ear.
const SAME_DB: f64 = 0.5;
/// What of a sound's energy a stretch of frequencies has to hold to be one of its own.
const OWN: f64 = 0.05;
/// Where a kick and a bass meet.
const LOW: (f64, f64) = (30.0, 120.0);
const EDGES: [f64; 18] = [
    30.0, 60.0, 90.0, 120.0, 170.0, 240.0, 340.0, 480.0, 680.0, 960.0, 1360.0, 1920.0, 2720.0, 3840.0, 5430.0, 7680.0,
    10860.0, 15360.0,
];
/// Files that are read and measured at once.
const AT_ONCE: usize = 6;

// ---- the question ---------------------------------------------------------------------------------------------------

/// Some tracks, heard together (none: the whole mix), in some bars (none: the whole song).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Who {
    pub tracks: Vec<String>,
    pub bars: Option<Bars>,
}

#[derive(Clone, Debug, PartialEq)]
pub enum What {
    /// How loud. `beside`: and against the other tracks.
    Loud {
        beside: bool,
    },
    /// Louder than another, or than elsewhere. `louder`: it was asked whether it is louder, and not quieter.
    Than {
        other: Who,
        louder: bool,
    },
    /// Does this cover `Who`? No tracks: all the others are looked at.
    Under {
        others: Vec<String>,
    },
    /// Where it is harsh, muddy ...
    Tone(&'static Tone),
    Ranking {
        loudest: bool,
    },
    Wide,
    /// Bring it to so many LUFS.
    Reach {
        lufs: f64,
    },
}

#[derive(Clone, Debug, PartialEq)]
pub struct Question {
    pub what: What,
    pub who: Who,
}

/// A word for how something sounds, and the frequencies that it is about.
#[derive(Debug, PartialEq)]
pub struct Tone {
    pub word: &'static str,
    pub from: f64,
    pub to: f64,
    /// Is it too much of that, or too little?
    pub much: bool,
}

const fn tone(word: &'static str, from: f64, to: f64, much: bool) -> Tone {
    Tone { word, from, to, much }
}

static TONES: [Tone; 12] = [
    tone("harsh", 2000.0, 6000.0, true),
    tone("mud", 200.0, 500.0, true),
    tone("boom", 60.0, 160.0, true),
    tone("box", 300.0, 800.0, true),
    tone("nasal", 800.0, 1600.0, true),
    tone("honk", 800.0, 1600.0, true),
    tone("sibilan", 5000.0, 10000.0, true),
    tone("bright", 6000.0, 16000.0, true),
    tone("dull", 5000.0, 14000.0, false),
    tone("dark", 5000.0, 14000.0, false),
    tone("thin", 100.0, 300.0, false),
    tone("shrill", 3000.0, 8000.0, true),
];

/// What the words of a message come to.
#[derive(Clone, Debug, PartialEq)]
pub enum Heard {
    Asked(Question),
    /// It is one, and something is missing. This asks for it.
    Open(String),
}

const PART: &str = r"(?:pre-?chorus|chorus(?:es)?|verses?|bridge|break(?:down)?s?|drops?|build(?:-?ups?)?s?|hook|intro|outro|interlude|solo|groove|middle|ending)";
const NTH: &str = r"(?:first|second|third|fourth|last|final|1st|2nd|3rd|4th)";
const SPAN: &str = r"(?:bars?\s*)?(\d+)\s*(?:-|\u{2013}|to|through|until)\s*(\d+)";

fn section() -> &'static Rx {
    static READY: LazyLock<Rx> = LazyLock::new(|| {
        Rx::new(format!(
            r"(?i)\b(?:(?:the|my|this|that|in|of|during|over|through|for|than|and|is)\s+)+(?:({NTH})\s+)?({PART})(?:\s+(\d))?\b(?!\s+(?:the|it|this|that|my|them)\b)|\b()({PART})\s+(\d)\b"
        ))
    });
    &READY
}

/// "the second drop", "drop 2" and "Drop 2" are one name.
fn section_name(hit: &rx::Hit) -> String {
    let (nth, part, number) =
        if hit.get(2).is_some() { (hit.at(1), hit.at(2), hit.at(3)) } else { ("", hit.at(5), hit.at(6)) };
    let part = part.to_lowercase().replace('-', "");
    let part = part.strip_suffix('s').filter(|_| part != "chorus").unwrap_or(&part);
    let n = match nth.to_lowercase().as_str() {
        "first" | "1st" => "1",
        "second" | "2nd" => "2",
        "third" | "3rd" => "3",
        "fourth" | "4th" => "4",
        "last" | "final" => "last",
        _ => number,
    };
    if n.is_empty() { part.to_owned() } else { format!("{part} {n}") }
}

fn bars_at(hit: &rx::Hit, first: usize) -> Option<Bars> {
    let number = |n: usize| hit.at(n).parse::<i64>().ok();
    let (a, b) = (number(first)?, number(first + 1)?);
    (1 <= a && a <= b).then_some((a, b))
}

/// What the person called which bars, the latest word last: "the drop is bars 33 to 64", "bars 1 to 16 are the intro".
pub fn sections(said: &[String]) -> Vec<(String, Bars)> {
    static BEHIND: LazyLock<Rx> =
        LazyLock::new(|| Rx::new(format!(r"(?i)\A[\s,:=(]*(?:(?:is|are|goes|runs|it's|at|in|from|=)\s+)*{SPAN}")));
    static BEFORE: LazyLock<Rx> = LazyLock::new(|| Rx::new(format!(r"(?i){SPAN}\s*(?:,|is|are|=|\()\s*\z")));
    static NAME: LazyLock<Rx> =
        LazyLock::new(|| Rx::new(format!(r"(?i)\b(?:({NTH})\s+)?({PART})(?:\s+(\d)(?!\s*(?:-|\u{{2013}}|to|\d)))?\b")));
    let mut out = Vec::new();
    for text in said {
        for hit in NAME.all(text) {
            let around = BEHIND.find(&text[hit.end()..]).or_else(|| BEFORE.find(&text[..hit.start()]));
            if let Some(bars) = around.and_then(|around| bars_at(&around, 1)) {
                out.push((section_name(&hit), bars));
            }
        }
    }
    out
}

fn bars_of_section(name: &str, known: &[(String, Bars)]) -> Option<Bars> {
    let find = |name: &str| known.iter().rev().find(|(own, _)| own == name).map(|(_, bars)| *bars);
    find(name).or_else(|| {
        let part = name.split(' ').next().unwrap_or(name);
        let same = || known.iter().filter(|(own, _)| own.split(' ').next() == Some(part));
        match name.strip_prefix(part).unwrap_or("").trim() {
            // "the drop" where only "drop 1" has bars, and "drop 1" where only "the drop" has
            "" | "1" => find(&format!("{part} 1")).or_else(|| find(part)),
            "last" => same().map(|(_, bars)| *bars).max(),
            _ => None,
        }
    })
}

/// Bars that a text names itself, or by a section. `Err`: a section whose bars nobody said.
fn place(text: &str, known: &[(String, Bars)]) -> Result<Option<Bars>, String> {
    static SPANS: LazyLock<Rx> = LazyLock::new(|| {
        Rx::new(format!(r"(?i)\b(?:bars?\s+(\d+)\b(?!\s*(?:-|\u{{2013}}|to|through|until)\s*\d)|{SPAN})"))
    });
    if let Some(hit) = SPANS.find(text) {
        if let Some(one) = hit.get(1).and_then(|one| one.parse().ok()) {
            return Ok(Some((one, one)));
        }
        return Ok(bars_at(&hit, 2));
    }
    let Some(hit) = section().find(text) else { return Ok(None) };
    let name = section_name(&hit);
    bars_of_section(&name, known).map(Some).ok_or(name)
}

fn asks() -> &'static Rx {
    rx!(
        r"(?i)\A\W*(?:(?:and|so|ok(?:ay)?|hey|now|but|also|then|wait|hm+)\W+)*(?:how|what|what's|whats|which|where|where's|why|is|are|does|do|did|has|have|measure|check|tell me|can you (?:hear|tell|measure|check))\b"
    )
}

/// Words that ask for a change, even in a question.
fn changes() -> &'static Rx {
    rx!(
        r"(?i)\b(?:can|could|would|will) (?:you|we|u) (?!hear|tell|measure|check)|\b(?:make|turn|bring|push|pull|cut(?!s? through)|boost|add|remove|take|put|set|lower|raise|mute|give me|would you)\b|\A\W*(?:could|can|should|shall|would) (?!you\b)"
    )
}

/// The tracks that a text names, where a name is no part of a section's and none of the question's own words.
fn tracks_in(song: &say_several::Song, project: &Project, text: &str) -> Vec<(usize, Vec<String>)> {
    let message = Message::new(song, text);
    let own = rx!(
        r"(?i)\A(?:low|lows|low-?end|end|mids?|high|highs|top|loud\w*|level|levels|mix|master|sound|space|room|power|body|punch|weight|energy|peaks?|stereo|side|sides|mono|wide|dark|bright|sharp|hard|dirty)\z"
    );
    let within: Vec<_> = section().all(&message.text).iter().map(rx::Hit::range).collect();
    let mut out = Vec::new();
    for spot in &message.hits {
        let said = message.text.get(spot.begin..spot.end).unwrap_or("");
        let in_full = spot.names.iter().any(|name| name.to_lowercase() == said.to_lowercase());
        let in_section = within.iter().any(|place| spot.begin < place.end && place.start < spot.end);
        if !in_full && (own.has(said) || in_section) {
            continue;
        }
        let names = together(project, &spot.names);
        if !names.is_empty() {
            out.push((spot.begin, names));
        }
    }
    out
}

/// The tracks that a name fits, as they are heard: a group stands for its members, and the mix for everything.
fn together(project: &Project, names: &[String]) -> Vec<String> {
    let tracks = project.tracks();
    let into = |name: &str| {
        let own = tracks.iter().find(|track| named(track) == name)?;
        let group = tracks.iter().find(|group| group["id"] == own["group"] && kind(group) == "group")?;
        Some(named(group).to_owned())
    };
    let held = |name: &String| {
        let mut above = into(name);
        while let Some(group) = above {
            if names.contains(&group) {
                return true;
            }
            above = into(&group);
        }
        false
    };
    let returns = |name: &String| tracks.iter().any(|track| named(track) == name && kind(track) == "return");
    let alone = names.iter().all(returns);
    names.iter().filter(|name| *name != MAIN && !held(name) && (alone || !returns(name))).cloned().collect()
}

/// By the words alone: what is asked about the sound, or None. `said`: the person's earlier messages, the latest last.
pub fn question(project: &Project, words: &str, said: &[String]) -> Option<Heard> {
    let song = say_several::song_of(project);
    let known = sections(&[said, &[words.to_owned()]].concat());
    let read = |words: &str| read(project, &song, words, said, &known);
    if let Some(found) = read(words) {
        return Some(found);
    }
    // "33 to 64", after "Which bars are the drop?"
    let before = said.last()?;
    static ONLY: LazyLock<Rx> = LazyLock::new(|| {
        Rx::whole(format!(r"(?i)\W*(?:(?:it's|it is|that's|they're|the {PART}(?: \d)?|is|are|from|in)\s+)*{SPAN}\W*"))
    });
    if let Some(hit) = ONLY.find(words) {
        let open = self::read(project, &song, before, said, &sections(said));
        let hit = section().find(before).filter(|_| matches!(open, Some(Heard::Open(_)))).zip(bars_at(&hit, 1));
        let (name, bars) = hit?;
        let known = [known.clone(), vec![(section_name(&name), bars)]].concat();
        return self::read(project, &song, before, said, &known);
    }
    // "and in the intro?", "what about the bass?"
    let next = rx!(r"(?i)\A\W*(?:and|what about|how about|same for|now)\b(.{1,60})\z").find(words)?;
    let Some(Heard::Asked(mut asked)) = read(before) else { return None };
    let tracks = tracks_in(&song, project, next.at(1));
    let bars = match place(next.at(1), &known) {
        Ok(bars) => bars,
        Err(name) => return Some(Heard::Open(which_bars(&name))),
    };
    if matches!(asked.what, What::Than { .. } | What::Reach { .. }) || (tracks.is_empty() && bars.is_none()) {
        return None;
    }
    if let Some((_, names)) = tracks.into_iter().next() {
        match &mut asked.what {
            What::Under { others } if !others.is_empty() => *others = names,
            _ => asked.who.tracks = names,
        }
    }
    asked.who.bars = bars.or(asked.who.bars);
    Some(Heard::Asked(asked))
}

fn which_bars(name: &str) -> String {
    let name = if name.contains(' ') { name.to_owned() } else { format!("the {name}") };
    format!("Which bars is {name}? For example: {name} is bars 33 to 64")
}

fn read(
    project: &Project,
    song: &say_several::Song,
    words: &str,
    said: &[String],
    known: &[(String, Bars)],
) -> Option<Heard> {
    let text = words.replace(['\u{2019}', '\u{2018}'], "'").replace('\u{2212}', "-");
    let has = |pattern: &Rx| pattern.has(&text);
    let goal = rx!(r"(?i)(-?\s*\d+(?:\.\d+)?)\s*(?:db\s*)?lufs\b").find(&text);
    let asked = has(asks()) || text.trim_end().ends_with('?');
    let change = has(changes());
    // The last bars that were spoken of, where this message is about "it".
    let lately = || {
        let mut about = said.iter().rev().filter(|text| sections(std::slice::from_ref(*text)).is_empty()).take(3);
        about.find_map(|text| place(text, known).ok().flatten())
    };
    let all = has(rx!(
        r"(?i)\b(?:whole|entire|full|all of the) (?:song|track|mix|thing|tune)\b|\b(?:the|my) (?:song|track|tune|mix|master)\b|\boverall\b"
    ));

    if let Some(goal) = goal.filter(|_| !asked || change) {
        let lufs = -goal.at(1).replace([' ', '-'], "").parse::<f64>().ok()?;
        if !change && !has(rx!(r"(?i)\b(?:to|at|get|hit|reach|louder|quieter)\b")) {
            return None;
        }
        let tracks = tracks_in(song, project, &text);
        if tracks.len() > 1 || !(-40.0..=0.0).contains(&lufs) {
            return None; // two things at once: the model takes that apart
        }
        let bars = match place(&text, known) {
            Ok(bars) => bars,
            Err(name) => return Some(Heard::Open(which_bars(&name))),
        };
        let about_it = has(rx!(r"(?i)\b(?:it|that|this)\b"));
        let bars = bars.or_else(|| if about_it && !all { lately() } else { None });
        let who = Who { tracks: tracks.into_iter().next().map(|(_, names)| names).unwrap_or_default(), bars };
        return Some(Heard::Asked(Question { what: What::Reach { lufs }, who }));
    }
    if !asked || change {
        return None;
    }

    let covers = rx!(
        r"(?i)\b(?:mask\w*|cover(?:s|ing|ed)?(?: up)?|bur(?:y|ies|ied|ying)|drown\w*|swallow\w*|fight\w*|clash\w*|step\w* on|in the way|get(?:s|ting)? lost|lost|compet\w+|collid\w*|cut(?:s|ting)? through)\b"
    );
    let power = rx!(
        r"(?i)\b(?:low[- ]?end|sub|power(?:ful)?|strong(?:er)?|weak(?:er)?|punch\w*|weight|heavy|body|thump\w*|hit(?:s|ting)? hard)\b"
    );
    let louder = rx!(r"(?i)\b(louder|quieter|softer)\s+than\b|\b(as loud) as\b");
    let ranking = rx!(r"(?i)\b(loudest|quietest)\b");
    let loud = rx!(r"(?i)\b(?:loud|loudness|lufs|level|peaks?|peaking|clip(?:s|ping|ped)?|headroom|quiet)\b");
    let wide = rx!(r"(?i)\b(?:wide|width|mono|stereo|narrow)\b");
    let toned = TONES.iter().find(|tone| {
        Rx::new(format!(r"(?i)\b{}(?:y|dy|dier|iness|diness|ness|er|est|ce|t|ing)?\b", tone.word)).has(&text)
    });
    let names = tracks_in(song, project, &text);
    let place_of = |text: &str| place(text, known).map_err(|name| Heard::Open(which_bars(&name)));
    let here = match place_of(&text) {
        Ok(bars) => bars.or_else(|| if all { None } else { lately() }),
        Err(open) => {
            let mine = has(covers) || has(louder) || has(ranking) || has(loud) || has(wide) || toned.is_some();
            return mine.then_some(open);
        }
    };
    let first = || names.first().map(|(_, names)| names.clone()).unwrap_or_default();
    let ask = |what: What, tracks: Vec<String>| Some(Heard::Asked(Question { what, who: Who { tracks, bars: here } }));

    if let Some(hit) = louder.find(&text) {
        let (left, right) = (&text[..hit.start()], &text[hit.end()..]);
        let of = |text: &str| tracks_in(song, project, text).into_iter().next().map(|(_, names)| names);
        let (one, other) = (of(left).unwrap_or_default(), of(right));
        let (here, there) = match (place_of(left), place_of(right)) {
            (Ok(here), Ok(there)) => (here, there),
            (Err(open), _) | (_, Err(open)) => return Some(open),
        };
        if other.is_none() && there.is_none() {
            return None;
        }
        // "Is the kick louder than the bass in the drop?": both of them there. "than in the intro": only the other is.
        let elsewhere = other.is_none();
        let who = Who { tracks: one.clone(), bars: here.or(if elsewhere { lately() } else { there }) };
        let other = Who { tracks: other.unwrap_or(one), bars: there.or(who.bars) };
        if who == other {
            return None;
        }
        let louder = !matches!(hit.at(1).to_lowercase().as_str(), "quieter" | "softer");
        return Some(Heard::Asked(Question { what: What::Than { other, louder }, who }));
    }
    if let Some(hit) = covers.find(&text) {
        let kick = |names: &Vec<String>| names.iter().any(|name| name.to_lowercase().contains("kick"));
        return match names.as_slice() {
            [] => None,
            [(_, one)] => {
                // "what masks the kick?" and "is the kick masked?", but "what does the bass mask?" asks about all others
                ask(What::Under { others: Vec::new() }, one.clone())
            }
            [(at, one), (_, other), ..] => {
                // "is the kick buried by the bass?", but "is the bass burying it?" and "is the bass fighting the kick?"
                let passive = rx!(r"(?i)(?:ed(?: up)?|lost|through)\z").has(hit.all());
                let active = !rx!(r"(?i)\A(?:fight|clash|compet|collid)").has(hit.all());
                let turned = !passive && if active { *at < hit.start() } else { kick(other) && !kick(one) };
                let (under, over) = if turned { (other, one) } else { (one, other) };
                ask(What::Under { others: over.clone() }, under.clone())
            }
        };
    }
    if let Some(tone) = toned {
        return ask(What::Tone(tone), first());
    }
    if let Some(hit) = ranking.find(&text) {
        return ask(What::Ranking { loudest: hit.at(1).eq_ignore_ascii_case("loudest") }, Vec::new());
    }
    if has(power) && !names.is_empty() {
        // "how much low end has the kick against the bass?"
        let others = names.get(1).map(|(_, names)| names.clone()).unwrap_or_default();
        return ask(What::Under { others }, first());
    }
    if has(wide) {
        return ask(What::Wide, first());
    }
    if has(loud) {
        let beside = has(rx!(r"(?i)\b(?:too|enough)\b")) && !names.is_empty();
        return ask(What::Loud { beside }, first());
    }
    None
}

// ---- the same as JSON -----------------------------------------------------------------------------------------------

fn bars_json(bars: Option<Bars>) -> Value {
    bars.map_or(Value::Null, |(a, b)| json!([a, b]))
}

impl Question {
    pub fn json(&self) -> Value {
        let mut out = json!({"tracks": self.who.tracks, "bars": bars_json(self.who.bars)});
        let more = match &self.what {
            What::Loud { beside } => json!({"what": "loud", "beside": beside}),
            What::Than { other, louder } => json!({
                "what": "than", "other": other.tracks, "there": bars_json(other.bars), "louder": louder}),
            What::Under { others } => json!({"what": "under", "other": others}),
            What::Tone(tone) => json!({"what": "tone", "tone": tone.word}),
            What::Ranking { loudest } => json!({"what": "ranking", "louder": loudest}),
            What::Wide => json!({"what": "wide"}),
            What::Reach { lufs } => json!({"what": "reach", "lufs": lufs}),
        };
        out.as_object_mut().into_iter().for_each(|out| out.extend(more.as_object().cloned().unwrap_or_default()));
        out
    }

    pub fn of(given: &Value) -> Result<Question, No> {
        let texts =
            |name: &str| list(given, name).iter().filter_map(Value::as_str).map(str::to_owned).collect::<Vec<_>>();
        let bars = |name: &str| crate::orders::pair_of(&given[name]);
        let louder = given["louder"].as_bool() != Some(false);
        let what = match given["what"].as_str().unwrap_or("") {
            "loud" => What::Loud { beside: given["beside"].as_bool() == Some(true) },
            "than" => What::Than { other: Who { tracks: texts("other"), bars: bars("there") }, louder },
            "under" => What::Under { others: texts("other") },
            "tone" => {
                let word = given["tone"].as_str().unwrap_or("");
                let found = TONES.iter().find(|tone| word.starts_with(tone.word));
                What::Tone(found.ok_or_else(|| No::Form(format!("{word:?} is no word for a sound here")))?)
            }
            "ranking" => What::Ranking { loudest: louder },
            "wide" => What::Wide,
            "reach" => What::Reach { lufs: given["lufs"].as_f64().ok_or_else(|| No::Form("no LUFS".into()))? },
            other => return Err(No::Form(format!("{other:?} can't be measured"))),
        };
        Ok(Question { what, who: Who { tracks: texts("tracks"), bars: bars("bars") } })
    }
}

// ---- the answer -----------------------------------------------------------------------------------------------------

#[derive(Clone, Debug, Default)]
pub struct Answer {
    /// For the person.
    pub text: String,
    /// What a "yes" makes.
    pub offer: Vec<Edit>,
    /// What was asked for, now that its size is known.
    pub edits: Vec<Edit>,
    /// To ask once those edits are made.
    pub again: Option<Question>,
}

impl Answer {
    fn said(text: String) -> Answer {
        Answer { text, ..Answer::default() }
    }

    pub fn json(&self) -> Value {
        json!({"text": self.text, "offer": self.offer, "edits": self.edits,
               "again": self.again.as_ref().map_or(Value::Null, Question::json)})
    }
}

/// What was rendered for a question.
pub struct Rendered {
    /// Each track's file.
    pub files: Vec<PathBuf>,
    /// The tracks of the song that can't be played yet, so they are left out.
    pub left_out: Vec<String>,
}

/// Renders these tracks from a beat to a beat into a folder, each as it is heard after its own fader.
pub type Renders<'a> = &'a mut dyn FnMut(&[String], (f64, f64), &Path) -> Result<Rendered, String>;

pub(crate) type Sound = (Vec<Vec<f64>>, f64);
/// None: it was not measured. Of a silent sound there is nothing to say.
type Measured<T> = Option<Result<Option<T>, No>>;

struct Ears<'a> {
    rig: &'a Rig,
    project: &'a Project,
    render: Renders<'a>,
    folder: PathBuf,
    asked: usize,
    /// Tracks that belong in what was measured, and can't be played yet.
    left_out: Vec<String>,
    ways: Ways<'a>,
    /// For each track of the project, in its order.
    heard: Vec<audible::Heard>,
}

impl Drop for Ears<'_> {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.folder); // its own, and made for this question alone
    }
}

fn one(x: f64) -> String {
    let text = format!("{x:.1}");
    if text == "-0.0" { "0.0".into() } else { text }
}

fn hz(x: f64) -> String {
    if x >= 1000.0 { format!("{} kHz", py::g(py::round(x / 1000.0, 1))) } else { format!("{x:.0} Hz") }
}

fn span(from: f64, to: f64) -> String {
    let (from, to) = (hz(from), hz(to));
    match (from.split_once(' '), to.split_once(' ')) {
        (Some((low, one)), Some((_, other))) if one == other => format!("{low} to {to}"),
        _ => format!("{from} to {to}"),
    }
}

/// dBTP, with a plus where it is over 0.
fn top(peak: f64) -> String {
    format!("{}{} dBTP", if peak >= 0.05 { "+" } else { "" }, one(peak))
}

/// A frequency that a person would type.
fn neat(x: f64) -> f64 {
    let step = if x < 100.0 {
        5.0
    } else if x < 1000.0 {
        10.0
    } else {
        100.0
    };
    (x / step).round() * step
}

pub(crate) fn and(names: &[String]) -> String {
    match names {
        [] => "the mix".into(),
        [one] => one.clone(),
        [some @ .., last] => format!("{} and {last}", some.join(", ")),
    }
}

fn there(bars: Option<Bars>) -> String {
    match bars {
        None => "the whole song".into(),
        Some((a, b)) if a == b => format!("bar {a}"),
        Some((a, b)) => format!("bars {a} to {b}"),
    }
}

fn started(text: &str) -> String {
    let mut letters = text.chars();
    letters.next().map_or(String::new(), |first| first.to_uppercase().chain(letters).collect())
}

fn are(names: &[String]) -> &'static str {
    if names.len() > 1 { "are" } else { "is" }
}

fn has(names: &[String]) -> &'static str {
    if names.len() > 1 { "have" } else { "has" }
}

impl Ears<'_> {
    fn beats(&self, bars: Option<Bars>) -> Result<(f64, f64), No> {
        let end = self.project.end_beat();
        let Some((first, last)) = bars else { return Ok((0.0, end)) };
        let (from, to) = ((first - 1) as f64 * BAR, (last as f64 * BAR).min(end));
        if from >= to {
            return no::project(format!("the song has only {} bars", words::bars_of(self.project)));
        }
        Ok((from, to))
    }

    /// The files of these tracks. No name: the mix.
    fn files(&mut self, tracks: &[String], bars: Option<Bars>) -> Result<Vec<PathBuf>, No> {
        let beats = self.beats(bars)?;
        self.asked += 1;
        let folder = self.folder.join(self.asked.to_string());
        std::fs::create_dir_all(&folder)?;
        let names = if tracks.is_empty() { vec![MAIN.to_owned()] } else { tracks.to_vec() };
        let made = (self.render)(&names, beats, &folder).map_err(No::Project)?;
        let gone: Vec<String> = made.left_out.into_iter().filter(|name| self.inside(name, &names)).collect();
        if names.iter().all(|name| gone.contains(name)) {
            return no::project(format!("zpkt daw can't play {} yet", and(&names)));
        }
        let new = gone.into_iter().filter(|name| !self.left_out.contains(name)).collect::<Vec<_>>();
        self.left_out.extend(new);
        Ok(made.files)
    }

    /// Is this track one of these, or in a group that is? The mix has them all.
    fn inside(&self, name: &str, these: &[String]) -> bool {
        let is = |name: &str| these.iter().any(|one| one == name);
        let tracks = self.project.tracks();
        let mut at = tracks.iter().find(|track| named(track) == name);
        while let Some(track) = at {
            if is(named(track)) {
                return true;
            }
            at = tracks.iter().find(|group| kind(group) == "group" && group["id"] == track["group"]);
        }
        is(MAIN)
    }

    /// The first bar and the last.
    fn span(&self, bars: Option<Bars>) -> Bars {
        bars.unwrap_or((1, words::bars_of(self.project)))
    }

    /// Where in a track's file nobody hears it, in beats: something that it plays into is muted there.
    fn unheard(&self, name: &str, bars: Option<Bars>) -> Vec<(f64, f64)> {
        let known = self.project.tracks().iter().zip(&self.heard).find(|(track, _)| named(track) == name);
        let (Some((_, heard)), (first, last)) = (known.filter(|_| name != MAIN), self.span(bars)) else {
            return Vec::new();
        };
        let shut = (first..=last).filter(|bar| !heard.way.contains(bar));
        shut.map(|bar| ((bar - first) as f64 * BAR, (bar - first + 1) as f64 * BAR)).collect()
    }

    /// These tracks heard together.
    fn sound(&mut self, tracks: &[String], bars: Option<Bars>) -> Result<Sound, No> {
        let mut out: Option<Sound> = None;
        for (n, file) in self.files(tracks, bars)?.into_iter().enumerate() {
            let shut = tracks.get(n).map(|name| self.unheard(name, bars)).unwrap_or_default();
            let next = Reads { tempo: self.project.tempo() }.read(&file, &shut)?;
            match &mut out {
                None => out = Some(next),
                Some((sides, _)) => sides.iter_mut().zip(next.0).for_each(|(side, more)| {
                    side.iter_mut().zip(more).for_each(|(sample, more)| *sample += more);
                }),
            }
        }
        out.ok_or_else(|| No::Project("there is no sound".into()))
    }

    /// Into the audio log, as every measurement of the sound (`zpkt.audio.audiolog`).
    fn log(&self, tracks: &[String], bars: Option<Bars>, numbers: Value) {
        let what = if tracks.is_empty() { MAIN.to_owned() } else { tracks.join(" + ") };
        let Ok(beats) = self.beats(bars) else { return };
        // A log that can't be written to is no reason to give no answer.
        let _ = logbook::heard(&logbook::file(self.rig), self.project, &what, beats, &numbers);
    }

    /// Loudness and true peak. None: silent there.
    fn level(&mut self, who: &Who) -> Result<Option<(f64, f64)>, No> {
        let (sides, rate) = self.sound(&who.tracks, who.bars)?;
        let found = hear::loudness(&sides, rate).zip(hear::peak(&sides, rate));
        self.log(&who.tracks, who.bars, json!({"lufs": found.map(|(l, _)| l), "true_peak_db": found.map(|(_, p)| p)}));
        Ok(found)
    }

    /// The tracks that get to the mix in these bars: what plays by itself, and the returns. Not these, nor what plays into
    /// them, nor what they play into.
    fn others(&self, but: &[String], bars: Option<Bars>, returns: bool) -> Vec<String> {
        let (first, last) = self.span(bars);
        let is = |track: &Value| but.iter().any(|name| name == named(track));
        let tracks = self.project.tracks();
        let theirs: Vec<&Value> = tracks.iter().filter(|track| is(track)).flat_map(|t| self.ways.after(t)).collect();
        let plays = |(track, heard): &(&Value, &audible::Heard)| {
            let own = match kind(track) {
                "audio" | "midi" => audible::clips(track).range(first..=last).next().is_some(),
                "return" => returns,
                _ => false,
            };
            own && heard.itself(first, last)
                && !is(track)
                && !theirs.iter().any(|one| one["id"] == track["id"])
                && !self.ways.after(track).into_iter().any(is)
        };
        tracks.iter().zip(&self.heard).filter(plays).map(|(track, _)| named(track).to_owned()).collect()
    }

    /// Those of these tracks that can be heard in these bars.
    fn audible(&self, who: &Who) -> Who {
        let (first, last) = self.span(who.bars);
        let known = || self.project.tracks().iter().zip(&self.heard);
        let heard = |name: &&String| {
            let own = known().find(|(track, _)| named(track) == name.as_str());
            own.is_none_or(|(_, heard)| heard.itself(first, last))
        };
        Who { tracks: who.tracks.iter().filter(heard).cloned().collect(), bars: who.bars }
    }

    /// Why nobody hears these tracks there: "Drum bus and Kick are muted".
    fn why(&self, who: &Who) -> String {
        let (first, last) = self.span(who.bars);
        let (mut muted, mut down) = (Vec::new(), Vec::new());
        for track in self.project.tracks().iter().filter(|track| who.tracks.iter().any(|name| name == named(track))) {
            let (off, shut) = self.ways.stops(track, first, last);
            for (out, some) in [(&mut muted, off), (&mut down, shut)] {
                out.extend(some.into_iter().map(|one| named(one).to_owned()));
            }
        }
        let told = |names: &mut Vec<String>, how: &str| {
            let mut seen = Vec::new();
            names.retain(|name| {
                !seen.contains(name) && {
                    seen.push(name.clone());
                    true
                }
            });
            match names.as_slice() {
                [] => None,
                [one] if who.tracks.as_slice() == [one.clone()] => Some(format!("it is {how}")),
                [a, b, c, _, _, ..] => Some(format!("{a}, {b}, {c} and {} more are {how}", names.len() - 3)),
                names => Some(format!("{} {} {how}", and(names), are(names))),
            }
        };
        let some = [told(&mut muted, "muted"), told(&mut down, "all the way down")];
        let some: Vec<String> = some.into_iter().flatten().collect();
        if some.is_empty() { "nothing plays on it there".into() } else { some.join(", and ") }
    }

    /// What part these tracks play, by their names, and who plays that part there and can be heard.
    fn part(&self, who: &Who) -> Option<(&'static str, Vec<String>)> {
        let tracks = self.project.tracks();
        // By its own name, and where that says nothing, by a bus that it plays into.
        let of = |name: &String| {
            let track = tracks.iter().find(|track| named(track) == name)?;
            let mut names = vec![named(track)];
            names.extend(self.ways.after(track).into_iter().map(named));
            names.into_iter().find_map(planlog::role)
        };
        let part = who.tracks.iter().find_map(of)?;
        Some((part, self.others(&[], who.bars, false).into_iter().filter(|name| of(name) == Some(part)).collect()))
    }

    /// Something measured of each of these tracks alone, several at a time.
    fn each<T: Send>(
        &mut self,
        tracks: &[String],
        bars: Option<Bars>,
        measure: impl Fn(&[Vec<f64>], f64) -> Option<T> + Sync,
    ) -> Result<Vec<(String, T)>, No> {
        if tracks.is_empty() {
            return Ok(Vec::new());
        }
        let files = self.files(tracks, bars)?;
        let shut: Vec<Vec<(f64, f64)>> = tracks.iter().map(|name| self.unheard(name, bars)).collect();
        let files: Vec<(PathBuf, Vec<(f64, f64)>)> = files.into_iter().zip(shut).collect();
        let (next, ears) = (AtomicUsize::new(0), Reads { tempo: self.project.tempo() });
        let found: Vec<Mutex<Measured<T>>> = files.iter().map(|_| Mutex::default()).collect();
        std::thread::scope(|work| {
            for _ in 0..AT_ONCE.min(files.len()) {
                work.spawn(|| {
                    while let Some(((file, shut), found)) = {
                        let n = next.fetch_add(1, Ordering::Relaxed);
                        files.get(n).zip(found.get(n))
                    } {
                        let own = ears.read(file, shut).map(|(sides, rate)| measure(&sides, rate));
                        *found.lock().unwrap_or_else(PoisonError::into_inner) = Some(own);
                    }
                });
            }
        });
        let mut out = Vec::new();
        for (name, found) in tracks.iter().zip(found) {
            match found.into_inner().unwrap_or_else(PoisonError::into_inner) {
                Some(own) => out.extend(own?.map(|own| (name.clone(), own))),
                None => return no::project("a measurement failed"),
            }
        }
        Ok(out)
    }
}

/// Reads the tracks' files, several at a time.
struct Reads {
    tempo: f64,
}

impl Reads {
    /// A track's file, silent where nobody hears it (`Ears::unheard`).
    fn read(&self, file: &Path, unheard: &[(f64, f64)]) -> Result<Sound, No> {
        let (mut sides, rate) = read_file(file)?;
        let sample = |beats: f64| (beats * 60.0 / self.tempo * rate).round() as usize;
        for side in &mut sides {
            for (from, to) in unheard {
                let end = side.len();
                side[sample(*from).min(end)..sample(*to).min(end)].fill(0.0);
            }
        }
        Ok((sides, rate))
    }
}

pub(crate) fn read_file(file: &Path) -> Result<Sound, No> {
    let (mut sides, info) = audio::read_f64(file, 0, usize::MAX)?;
    if sides.len() == 1 {
        sides.push(sides[0].clone()); // as it plays on two speakers
    }
    Ok((sides, f64::from(info.rate)))
}

fn eq(track: &str, band: &str, hz: f64, db: f64, bars: Option<Bars>) -> Edit {
    let mut out =
        crate::orders::edit(json!({"do": "eq", "track": track, "band": band, "hz": whole(hz), "db": whole(db)}));
    if let Some((a, b)) = bars {
        out.insert("bars".into(), json!([a, b]));
    }
    out
}

fn offered(edit: &Edit) -> String {
    let (size, at) = (edit["db"].as_f64().unwrap_or(0.0), edit["hz"].as_f64().unwrap_or(0.0));
    let track = edit["track"].as_str().unwrap_or("");
    let place = edit.get("bars").and_then(crate::orders::pair_of).map(|bars| format!(" in {}", there(Some(bars))));
    let what = if size < 0.0 { format!("take {} dB off", py::g(-size)) } else { format!("add {} dB to", py::g(size)) };
    format!("Say yes and I {what} {track} around {}{}.", hz(at), place.unwrap_or_default())
}

/// Measure what is asked, and say what came of it.
pub fn answer(rig: &Rig, project: &Project, asked: &Question, render: Renders) -> Result<Answer, No> {
    static COUNT: AtomicUsize = AtomicUsize::new(0);
    let n = COUNT.fetch_add(1, Ordering::Relaxed);
    let folder = std::env::temp_dir().join(format!("zpkt-hear-{}-{n}", std::process::id()));
    let mut ways = Ways::of(project);
    let heard = ways.heard();
    let mut ears = Ears { rig, project, render, folder, asked: 0, left_out: Vec::new(), ways, heard };
    // A question about every bar is one about the song.
    let song = words::bars_of(project);
    let trim = |who: &Who| Who { bars: who.bars.filter(|bars| *bars != (1, song)), ..who.clone() };
    let asked = Question { who: trim(&asked.who), what: asked.what.clone() };
    let mut said = match &asked.what {
        What::Than { other, louder } => {
            let what = What::Than { other: trim(other), louder: *louder };
            told_of(&mut ears, &Question { what, who: asked.who.clone() })
        }
        _ => told_of(&mut ears, &asked),
    }?;
    if !ears.left_out.is_empty() {
        let (few, more) = ears.left_out.split_at(ears.left_out.len().min(3));
        let names = if more.is_empty() { and(few) } else { format!("{} and {} more", few.join(", "), more.len()) };
        said.text.push_str(&format!(" That is without {names}, which zpkt daw can't play yet."));
    }
    Ok(said)
}

/// The answer, of the tracks that can be heard. Where none of those asked about can, it says why, and goes on with those that
/// play the same part there.
fn told_of(ears: &mut Ears, asked: &Question) -> Result<Answer, No> {
    ears.beats(asked.who.bars)?;
    let who = ears.audible(&asked.who);
    if who.tracks.is_empty() && !asked.who.tracks.is_empty() {
        return instead(ears, asked);
    }
    let gone = |ears: &Ears, other: &Who| Answer::said(unheard(ears, other));
    match &asked.what {
        What::Loud { beside } => loud(ears, &who, *beside),
        What::Than { other, louder } => {
            ears.beats(other.bars)?;
            let some = ears.audible(other);
            if some.tracks.is_empty() && !other.tracks.is_empty() {
                return Ok(gone(ears, other));
            }
            than(ears, &who, &some, *louder)
        }
        What::Under { others } => {
            let some = ears.audible(&Who { tracks: others.clone(), bars: who.bars });
            if some.tracks.is_empty() && !others.is_empty() {
                return Ok(gone(ears, &Who { tracks: others.clone(), bars: who.bars }));
            }
            under(ears, asked, &who, &some.tracks)
        }
        What::Tone(tone) => toned(ears, &who, tone),
        What::Ranking { loudest } => ranking(ears, &who, *loudest),
        What::Wide => wide(ears, &who),
        What::Reach { lufs } => reach(ears, &who, *lufs),
    }
}

fn unheard(ears: &Ears, who: &Who) -> String {
    let (first, last) = ears.span(who.bars);
    let known = ears.project.tracks().iter().zip(&ears.heard);
    let mut own = known.filter(|(track, _)| who.tracks.iter().any(|name| name == named(track)));
    let sent = own.any(|(_, heard)| heard.bars.range(first..=last).next().is_some());
    let sent = if sent { " Only what is sent to a return comes through." } else { "" };
    format!("{} can't be heard in {}: {}.{sent}", and(&who.tracks), there(who.bars), ears.why(who))
}

/// Nobody hears what was asked about. Who plays that part there?
fn instead(ears: &mut Ears, asked: &Question) -> Result<Answer, No> {
    let who = &asked.who;
    let mut text = unheard(ears, who);
    let Some((part, some)) = ears.part(who) else { return Ok(Answer::said(text)) };
    let changes = matches!(asked.what, What::Reach { .. });
    if !some.is_empty() {
        text += &format!(" The {part} there comes from {}.", and(&some));
        if changes {
            return Ok(Answer::said(text)); // it was asked for another track
        }
        let who = Who { tracks: some, bars: who.bars };
        let next = told_of(ears, &Question { what: asked.what.clone(), who })?;
        return Ok(Answer { text: format!("{text} {}", next.text), ..next });
    }
    text += &format!(" No other track that is heard there is called a {part}.");
    if changes || !matches!(part, "kick" | "sub" | "bass") {
        return Ok(Answer::said(text));
    }
    let others = ears.others(&[], who.bars, false);
    let mut found =
        ears.each(&others, who.bars, |sides, rate| Some(Spectrum::of(sides, rate).between(LOW.0, LOW.1)))?;
    found.sort_by(|a, b| b.1.total_cmp(&a.1));
    let all = found.iter().map(|(_, own)| own).sum::<f64>().max(1e-20);
    let low: Vec<(String, f64)> = found.into_iter().map(|(name, own)| (name, 100.0 * own / all)).collect();
    let told: Vec<String> =
        low.iter().take(3).filter(|(_, own)| *own >= 10.0).map(|(name, own)| format!("{name} ({own:.0}%)")).collect();
    if !told.is_empty() {
        ears.log(&who.tracks, who.bars, json!({"what": "low end there", "shares": low}));
        text += &format!(" The low end there, {}, is mostly {}.", span(LOW.0, LOW.1), and(&told));
    }
    Ok(Answer::said(text))
}

fn silent(who: &Who) -> Answer {
    Answer::said(format!("{} {} silent in {}.", and(&who.tracks), are(&who.tracks), there(who.bars)))
}

fn over(peak: f64) -> &'static str {
    if peak > 0.05 { " That is over 0, so it clips." } else { "" }
}

fn loud(ears: &mut Ears, who: &Who, beside: bool) -> Result<Answer, No> {
    let Some((lufs, peak)) = ears.level(who)? else { return Ok(silent(who)) };
    if who.tracks.is_empty() {
        let (what, are) =
            (started(&there(who.bars)), if matches!(who.bars, Some((a, b)) if a != b) { "are" } else { "is" });
        return Ok(Answer::said(format!(
            "{what} {are} at {} LUFS, with peaks at {}.{}",
            one(lufs),
            top(peak),
            over(peak)
        )));
    }
    let name = and(&who.tracks);
    let mut text = format!(
        "{name} alone {} at {} LUFS in {}, with peaks at {}.",
        are(&who.tracks),
        one(lufs),
        there(who.bars),
        top(peak)
    );
    if beside {
        let others = ears.others(&who.tracks, who.bars, false);
        let mut all = ears.each(&others, who.bars, hear::loudness)?;
        all.sort_by(|a, b| b.1.total_cmp(&a.1));
        let place = 1 + all.iter().filter(|(_, other)| *other > lufs).count();
        if let Some((next, level)) = all.first() {
            let order = if place == 1 { "the loudest".into() } else { format!("number {place}") };
            text += &format!(
                " Of the {} tracks there it is {order}. The loudest other one is {next}, at {}.",
                all.len() + 1,
                one(*level)
            );
            text += " Whether that is right is for your ears.";
        }
    }
    Ok(Answer::said(text))
}

fn than(ears: &mut Ears, who: &Who, other: &Who, louder: bool) -> Result<Answer, No> {
    let (Some((here, _)), found) = (ears.level(who)?, ears.level(other)?) else { return Ok(silent(who)) };
    let Some((there_, _)) = found else { return Ok(silent(other)) };
    let apart = here - there_;
    let same_bars = who.bars == other.bars;
    let told = |one_: &Who, level: f64| {
        let place = if same_bars { String::new() } else { format!(" in {}", there(one_.bars)) };
        format!("{}{place} at {} LUFS", and(&one_.tracks), one(level))
    };
    let verdict = if apart.abs() < SAME_DB {
        "About as loud".to_owned()
    } else if (apart > 0.0) == louder {
        format!("Yes, by {} dB", one(apart.abs()))
    } else {
        format!("No, it is {} dB {}", one(apart.abs()), if apart > 0.0 { "louder" } else { "quieter" })
    };
    let place = if same_bars { format!(" in {}", there(who.bars)) } else { String::new() };
    Ok(Answer::said(format!("{verdict}: {}, {}{place}.", told(who, here), told(other, there_))))
}

/// How the energy of the asked track stands against others, in the moments in which it plays.
fn under(ears: &mut Ears, asked: &Question, who: &Who, others: &[String]) -> Result<Answer, No> {
    if who.tracks.is_empty() {
        return no::unclear("say which track should be heard");
    }
    let (own, rate) = ears.sound(&who.tracks, who.bars)?;
    let Some(moments) = Moments::of(&own, rate) else { return Ok(silent(who)) };
    let mine = moments.heard(&own, rate);
    drop(own);
    let named_ones = !others.is_empty();
    let some = if named_ones { others.to_vec() } else { ears.others(&who.tracks, who.bars, true) };
    let found = ears.each(&some, who.bars, |sides, rate| Some(moments.heard(sides, rate)))?;
    if found.is_empty() {
        return Ok(Answer::said(format!("Nothing else plays with {} in {}.", and(&who.tracks), there(who.bars))));
    }
    let bands: Vec<(f64, f64)> = EDGES.windows(2).map(|two| (two[0], two[1])).collect();
    let whole = mine.between(EDGES[0], EDGES[17]).max(1e-20);
    // The stretch that makes the sound what it is: the low end of a kick or a bass, else all that holds some of it.
    let low = mine.between(LOW.0, LOW.1) / whole;
    let kept: Vec<(f64, f64)> = bands
        .into_iter()
        .filter(|(from, to)| mine.between(*from, *to) / whole >= OWN)
        .filter(|(_, to)| low < 0.4 || *to <= 240.0)
        .collect();
    if kept.is_empty() {
        return Ok(Answer::said(format!(
            "{} {} nothing between 30 Hz and 15 kHz to compare.",
            and(&who.tracks),
            has(&who.tracks)
        )));
    }
    let (from, to) = if low >= 0.4 {
        LOW
    } else {
        (kept.first().map_or(EDGES[0], |band| band.0), kept.last().map_or(EDGES[17], |band| band.1))
    };
    // Sounds that differ add up by their power.
    let sum = |from: f64, to: f64| found.iter().map(|(_, other)| other.between(from, to)).sum::<f64>();
    let apart = db(mine.between(from, to)) - db(sum(from, to));
    let most = |from: f64, to: f64| {
        found.iter().max_by(|a, b| a.1.between(from, to).total_cmp(&b.1.between(from, to))).expect("there is one")
    };
    // Where another one is the louder one, by how much, and which.
    let mut lost: Vec<(f64, (f64, f64), &str)> = kept
        .iter()
        .map(|&(from, to)| {
            let (name, other) = most(from, to);
            (db(other.between(from, to)) - db(mine.between(from, to)), (from, to), name.as_str())
        })
        .collect();
    lost.sort_by(|a, b| b.0.total_cmp(&a.0));
    let numbers = json!({"what": "under", "others": some, "from_hz": from, "to_hz": to, "over_the_others_db": apart,
                         "worst": lost.first().map(|(db, band, name)| json!({"db": db, "from_hz": band.0, "to_hz": band.1, "track": name}))});
    ears.log(&who.tracks, who.bars, numbers);

    let (me, have) = (and(&who.tracks), has(&who.tracks));
    let hits = if me.to_lowercase().contains("kick") { "hits" } else { "plays" };
    let hits = if who.tracks.len() > 1 { hits.trim_end_matches('s') } else { hits };
    let them = if named_ones { and(&some) } else { "everything else together".into() };
    let span = format!("from {}", span(from, to));
    let when = format!("When {me} {hits} in {}", there(who.bars));
    let main = if apart.abs() < SAME_DB {
        format!("{when}, {them} {} as much {span} as {me}.", has(&some))
    } else if apart > 0.0 {
        format!("{when}, it {have} {} dB more {span} than {them}.", one(apart))
    } else {
        format!(
            "{when}, {them} {} {} dB more {span} than {me}.",
            if named_ones { has(&some) } else { "has" },
            one(-apart)
        )
    };
    let mut text = main;
    let (worst, band, name) = lost[0];
    let taking = matches!(ears.project.tracks().iter().find(|t| named(t) == name), Some(track) if kind(track) != "group" || named_ones);
    if worst > SAME_DB && taking {
        let other = &found.iter().find(|(own, _)| own == name).expect("it is one of them").1;
        let at = neat(other.top(band.0, band.1));
        text += &format!(" {name} covers it most around {}, by {} dB.", hz(at), one(worst));
        let size = -(worst.clamp(2.0, 4.0) * 2.0).round() / 2.0;
        let offer = eq(name, "bell", at, size, who.bars);
        text += &format!(" {}", offered(&offer));
        return Ok(Answer { text, offer: vec![offer], edits: vec![], again: Some(asked.clone()) });
    }
    if !named_ones {
        let (next, other) = most(from, to);
        text += &format!(
            " {next} comes closest, {} dB under it.",
            one(db(mine.between(from, to)) - db(other.between(from, to)))
        );
    } else if worst > -3.0 {
        text += &format!(" They are closest from {}.", self::span(band.0, band.1));
    }
    Ok(Answer::said(text))
}

fn toned(ears: &mut Ears, who: &Who, tone: &Tone) -> Result<Answer, No> {
    let (from, to) = (tone.from, tone.to);
    let some = if who.tracks.is_empty() { ears.others(&[], who.bars, true) } else { who.tracks.clone() };
    let mut found = ears.each(&some, who.bars, |sides, rate| Some(Spectrum::of(sides, rate)))?;
    found.retain(|(_, own)| own.between(20.0, 20000.0) > 1e-9);
    if found.is_empty() {
        return Ok(silent(who));
    }
    found.sort_by(|a, b| b.1.between(from, to).total_cmp(&a.1.between(from, to)));
    let all: f64 = found.iter().map(|(_, own)| own.between(from, to)).sum();
    let share = |own: &Spectrum| 100.0 * own.between(from, to) / all.max(1e-20);
    let (name, own) = &found[0];
    let Some((at, by)) = own.stands_out(from, to) else { return Ok(silent(who)) };
    let shares: Vec<Value> = found.iter().take(5).map(|(name, own)| json!([name, share(own)])).collect();
    let numbers =
        json!({"what": tone.word, "from_hz": from, "to_hz": to, "shares": shares, "stands_out_hz": at, "by_db": by});
    ears.log(&who.tracks, who.bars, numbers);
    let span = format!("From {}", span(from, to));
    let mut text = if who.tracks.len() == 1 {
        let part = 100.0 * own.between(from, to) / own.between(20.0, 20000.0).max(1e-20);
        format!("{span} is {part:.0}% of {name}'s energy in {}.", there(who.bars))
    } else {
        let next = found
            .get(1)
            .filter(|(_, own)| share(own) >= 5.0)
            .map(|(name, own)| format!(", then {name} ({:.0}%)", share(own)));
        format!("{span}, {} are mostly {name} ({:.0}%){}.", there(who.bars), share(own), next.unwrap_or_default())
            .replace("the whole song are", "the whole song is")
    };
    let at = neat(at);
    let edit = if tone.much {
        if by >= 1.0 {
            text += &format!(
                " {} stands out most at {}, {} dB over what is around it.",
                if who.tracks.len() == 1 { "It" } else { name.as_str() },
                hz(at),
                one(by)
            );
        }
        let at = if by >= 1.0 { at } else { neat((from * to).sqrt()) };
        eq(name, "bell", at, -3.0, who.bars)
    } else {
        let (band, at) = if from >= 1000.0 { ("hs", 8000.0) } else { ("bell", neat((from * to).sqrt())) };
        eq(name, band, at, 2.0, who.bars)
    };
    text += &format!(
        " Whether it's too {} is for your ears. {}",
        if tone.much { "much" } else { "little" },
        offered(&edit)
    );
    Ok(Answer { text, offer: vec![edit], edits: vec![], again: None })
}

fn ranking(ears: &mut Ears, who: &Who, loudest: bool) -> Result<Answer, No> {
    let others = ears.others(&[], who.bars, false);
    let mut all = ears.each(&others, who.bars, hear::loudness)?;
    all.sort_by(|a, b| if loudest { b.1.total_cmp(&a.1) } else { a.1.total_cmp(&b.1) });
    if all.is_empty() {
        return Ok(silent(who));
    }
    ears.log(&[], who.bars, json!({"what": "ranking", "lufs": all}));
    let told: Vec<String> = all.iter().take(4).map(|(name, lufs)| format!("{name} {}", one(*lufs))).collect();
    let word = if loudest { "Loudest" } else { "Quietest" };
    Ok(Answer::said(format!("{word} in {}, each alone, in LUFS: {}.", there(who.bars), told.join(", "))))
}

fn wide(ears: &mut Ears, who: &Who) -> Result<Answer, No> {
    let (sides, rate) = ears.sound(&who.tracks, who.bars)?;
    if hear::loudness(&sides, rate).is_none() {
        return Ok(silent(who));
    }
    let Some((all, parts)) = hear::width(&sides, rate, &[(20.0, 120.0), (2000.0, 20000.0)]) else {
        return Ok(silent(who));
    };
    ears.log(
        &who.tracks,
        who.bars,
        json!({"what": "width", "side_minus_mid_db": all, "under_120_hz": parts[0], "over_2_khz": parts[1]}),
    );
    let (name, place) = if who.tracks.is_empty() {
        (started(&there(who.bars)), String::new())
    } else {
        (and(&who.tracks), format!(" in {}", there(who.bars)))
    };
    let many = who.tracks.len() > 1 || who.tracks.is_empty() && matches!(who.bars, Some((a, b)) if a != b);
    if all < -50.0 {
        return Ok(Answer::said(format!("{name} {} mono{place}.", if many { "are" } else { "is" })));
    }
    let side = |x: f64| {
        if x < 0.0 {
            format!("{} dB quieter than the middle", one(-x))
        } else {
            format!("{} dB louder than the middle", one(x))
        }
    };
    let low = if parts[0] < -20.0 {
        "Under 120 Hz it is as good as mono".into()
    } else {
        format!("Under 120 Hz they are {}", side(parts[0]))
    };
    Ok(Answer::said(format!("{name}{place}: the sides are {}, and {} above 2 kHz. {low}.", side(all), side(parts[1]))))
}

fn reach(ears: &mut Ears, who: &Who, goal: f64) -> Result<Answer, No> {
    let [track] = (if who.tracks.is_empty() { vec![MAIN.to_owned()] } else { who.tracks.clone() })
        .try_into()
        .map_err(|_| No::Unclear("say it for one track, or for the whole mix".into()))?;
    let Some((lufs, peak)) = ears.level(who)? else { return Ok(silent(who)) };
    let by = py::round(goal - lufs, 1);
    let what =
        if who.tracks.is_empty() { started(&there(who.bars)) } else { format!("{track} in {}", there(who.bars)) };
    if by.abs() < 0.1 {
        return Ok(Answer::said(format!("{what}: that is at {} LUFS already.", one(lufs))));
    }
    let mut edit = crate::orders::edit(json!({"do": "level", "track": track, "by": whole(by)}));
    if let Some((a, b)) = who.bars {
        edit.insert("bars".into(), json!([a, b]));
    }
    let mut text = format!("{what}: from {} to {} LUFS.", one(lufs), one(goal));
    if who.tracks.is_empty() && peak + by > 0.05 {
        text += &format!(
            " With the fader alone the peaks reach {}, so it clips. {} LUFS is the most without clipping. More needs a limiter.",
            top(peak + by),
            one(lufs - peak)
        );
    }
    let again = Question { what: What::Loud { beside: false }, who: who.clone() };
    Ok(Answer { text, offer: vec![], edits: vec![edit], again: Some(again) })
}

// ---- the command ----------------------------------------------------------------------------------------------------

/// `zpkt daw hear SONG WORDS`. With `--json` a line for a program: `{"mine": false}` when the words ask nothing of the sound.
pub fn command(rig: &Rig, args: &Args, render: Renders) -> i32 {
    let as_json = args.yes("as_json");
    match told(rig, args, render) {
        Ok(Some(answer)) if as_json => {
            let mut row = answer.json();
            row["mine"] = true.into();
            println!("{row}");
        }
        Ok(None) if as_json => println!("{}", json!({"mine": false})),
        Ok(Some(answer)) => {
            println!("{}", answer.text);
            for edit in &answer.edits {
                println!("  not made here: {}", crate::orders::plain(edit));
            }
        }
        Ok(None) => {
            eprintln!("this asks nothing of the sound that can be measured");
            return 1;
        }
        Err(why) if as_json => println!("{}", json!({"mine": true, "failed": why.to_string()})),
        Err(why) => {
            eprintln!("{why}");
            return 1;
        }
    }
    0
}

fn told(rig: &Rig, args: &Args, render: Renders) -> Result<Option<Answer>, No> {
    let project = current_as(rig, args.text("project").unwrap_or_default(), &|line| eprintln!("{line}"))
        .map_err(|why| No::Project(why.0))?;
    let asked = match args.text("ask") {
        Some(given) => {
            Question::of(&serde_json::from_str(given).map_err(|why| No::Form(format!("--ask is no JSON: {why}")))?)?
        }
        None => match question(&project, &args.texts("words").join(" "), args.texts("said")) {
            None => return Ok(None),
            Some(Heard::Open(text)) => return Ok(Some(Answer::said(text))),
            Some(Heard::Asked(asked)) => asked,
        },
    };
    if args.yes("lines") {
        return Ok(Some(Answer { text: asked.json().to_string(), ..Answer::default() }));
    }
    answer(rig, &project, &asked, render).map(Some)
}
