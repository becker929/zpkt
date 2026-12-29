//! What a sentence about a song says for certain: its tracks, its numbers and its bars. Plain code, no model.
//!
//! The model may guess. So everything that can be read off the words is read here, before it and without it:
//!
//! ```text
//! read(project, "Drop the hats three dB in the last 8 bars")
//!   .text     "Drop the Hats 2 3 dB in bars 89 to 96"     the project's own names, digits, bars counted out
//!   .tracks   ["Hats 2"]
//!   .numbers  [3 dB, a step, down]
//!   .places   [(89, 96)]
//! ```
//!
//! What cannot be read for certain is asked, never guessed: a name that fits two tracks, "in the break". Bars are
//! counted from 1 with both ends included, as on the app's pages.

use std::collections::{BTreeSet, HashSet};
use std::sync::LazyLock;

use crate::no::{self, No, unclear};
use crate::project::{Project, kind, named};
use crate::py;
use crate::rx;
use crate::rx::{Hit, Rx};

/// Beats.
pub const BAR: f64 = 4.0;

pub type Bars = (i64, i64);

/// A number of the sentence.
#[derive(Clone, Debug, PartialEq)]
pub struct Number {
    /// Without its sign.
    pub value: f64,
    /// "db", "hz", "%", "bpm", "bars", "x" or "".
    pub unit: String,
    /// -1 for "lower", "left" or a minus sign, 1 for the other way, 0 when nothing says it.
    pub way: i32,
    /// "3 dB louder" (true) or "to -3 dB" (false). None: the words do not say.
    pub step: Option<bool>,
    pub signed: bool,
    /// The words around it, up to the next number.
    pub near: HashSet<String>,
    /// And the tracks.
    pub about: BTreeSet<String>,
}

#[derive(Clone, Debug, Default)]
pub struct Said {
    /// As it was typed.
    pub asked: String,
    /// With the project's names, digits and counted bars; of "hats and clap" only the first.
    pub text: String,
    /// The tracks it names, in its order; "Main" for the whole song.
    pub tracks: Vec<String>,
    /// "hats and clap": what is said of the first goes for the others.
    pub alike: Vec<(String, Vec<String>)>,
    pub returns: Vec<String>,
    pub numbers: Vec<Number>,
    /// Bars, both included.
    pub places: Vec<Bars>,
    /// "... to bar 33"
    pub goal: Option<i64>,
    /// The song's length.
    pub bars: i64,
    /// Its other words, in small letters.
    pub words: HashSet<String>,
}

impl Said {
    /// Is one of these among its words?
    pub fn any(&self, words: &[&str]) -> bool {
        any(&self.words, words)
    }

    /// The others of "hats and clap", by the first.
    pub fn others(&self, track: &str) -> &[String] {
        self.alike.iter().rev().find(|(first, _)| first == track).map_or(&[], |(_, others)| others.as_slice())
    }
}

pub fn any(held: &HashSet<String>, words: &[&str]) -> bool {
    words.iter().any(|word| held.contains(*word))
}

/// Each once, in their order.
pub fn once<T: Clone + Eq + std::hash::Hash>(all: impl IntoIterator<Item = T>) -> Vec<T> {
    let mut seen = HashSet::new();
    all.into_iter().filter(|one| seen.insert(one.clone())).collect()
}

// ---- names ----------------------------------------------------------------------------------------------------------

pub fn token() -> &'static Rx {
    rx!(r"(?i)[a-z]+|\d+")
}

/// Words an order is made of. A track is not named by one of these alone ("Left pad" is, "left" is not).
const PLAIN: &str = "chop a an and at the to in on of by is it its up down left right low high lower cut drop raise turn put set \
    move copy pan send mute unmute solo add remove bar bars beat beats db hz with from for main mix master level volume track \
    tracks bus group song out off more less bit fade boost pull push make back all new one two three four over into for this that \
    them then audio midi return pass shelf bell filter eq gain";

pub fn is_plain(word: &str) -> bool {
    static THOSE: LazyLock<HashSet<&str>> = LazyLock::new(|| PLAIN.split_whitespace().collect());
    THOSE.contains(word)
}

/// Orders, not names.
fn doing() -> &'static Rx {
    static READY: LazyLock<Rx> = LazyLock::new(|| {
        Rx::right_at(r"(?i)\b(?:ride|chop|pluck|sweep|stab|lead|loop)\s+(?:it|the|a|an|that|this|my)\b")
    });
    &READY
}

pub fn whole_song() -> &'static Rx {
    rx!(
        r"(?i)\b(?:the\s+)?(?:master|main|whole (?:song|mix|track))(?:\s+(?:bus|out|track))?\b|(?<!in )\bthe (?:song|mix)\b"
    )
}

fn not_sound() -> &'static Rx {
    rx!(r"(?i)\b(?:tempo|bpm|beats per minute|key|long|longer|shorter|length|minutes|minor|major|title|export)\b")
}

pub fn root(word: &str) -> String {
    let word = word.to_lowercase();
    if word.chars().count() > 3 && word.ends_with('s') && !word.ends_with("ss") {
        return word[..word.len() - 1].to_owned();
    }
    word
}

/// A name in small pieces: "HiHats_2" as hi, hat, 2.
pub fn parts(name: &str) -> Vec<String> {
    let mut split = String::with_capacity(name.len() + 4);
    let mut before = ' ';
    for c in name.chars() {
        if before.is_ascii_lowercase() && c.is_ascii_uppercase() {
            split.push(' ');
        }
        split.push(c);
        before = c;
    }
    token().words(&split).into_iter().map(root).collect()
}

/// Where a text names something: from, until, and the names that fit.
#[derive(Clone, Debug, PartialEq)]
pub struct Spot {
    pub begin: usize,
    pub end: usize,
    pub names: Vec<String>,
}

/// Where the text names one of these. A name said in full comes before one that is said in part, and a longer one
/// before a shorter.
pub fn find(text: &str, names: &[String]) -> Vec<Spot> {
    let spots: Vec<(usize, usize, String)> =
        token().all(text).iter().map(|m| (m.start(), m.end(), root(m.all()))).collect();
    let pieces: Vec<(&String, Vec<String>)> = names.iter().map(|name| (name, parts(name))).collect();
    let (mut out, mut i) = (Vec::new(), 0);
    while i < spots.len() {
        let (long, mut found) = longest(text, &spots[i..], &pieces);
        let begin = spots[i].0;
        if !found.is_empty() && long == 1 && doing().find_from(text, begin).is_some() {
            let named = rx!(r"(?i)\b(?:the|my|that|this)\s+$").has(&text[..begin]);
            if !named {
                found.clear();
            }
        }
        if !found.is_empty() {
            out.push(Spot { begin, end: spots[i + long - 1].1, names: found });
        }
        i += long.max(1);
    }
    out
}

/// The longest run of words from here that names something, and what it names.
fn longest(text: &str, spots: &[(usize, usize, String)], pieces: &[(&String, Vec<String>)]) -> (usize, Vec<String>) {
    for long in (1..=spots.len()).rev() {
        let run: Vec<&str> = spots[..long].iter().map(|spot| spot.2.as_str()).collect();
        let joined = run.concat();
        let mut full: Vec<&String> = pieces
            .iter()
            .filter(|(_, held)| !held.is_empty() && held.concat() == joined)
            .map(|(name, _)| *name)
            .collect();
        if long == 1 && is_plain(run[0]) {
            full.clear();
        }
        if !full.is_empty() {
            let typed = text[spots[0].0..spots[long - 1].1].to_lowercase();
            let same: Vec<&String> = full.iter().filter(|name| name.to_lowercase() == typed).copied().collect();
            return (long, if same.is_empty() { full } else { same }.into_iter().cloned().collect());
        }
        let digits = |piece: &str| piece.chars().all(char::is_numeric);
        let tells = |piece: &str| !is_plain(piece) && !digits(piece) && piece.chars().count() > 1;
        if tells(run[0]) && (tells(run[long - 1]) || digits(run[long - 1])) {
            let holds = |held: &Vec<String>| held.windows(long).any(|some| some.iter().eq(run.iter()));
            let part: Vec<String> =
                pieces.iter().filter(|(_, held)| holds(held)).map(|(name, _)| (*name).clone()).collect();
            if !part.is_empty() {
                return (long, part);
            }
        }
    }
    (0, Vec::new())
}

fn one(text: &str, found: &Spot, tracks: &[&str]) -> Result<String, No> {
    if found.names.len() > 1 {
        return unclear(format!(
            "{} fits {} tracks: {}. Say which one",
            py::repr(&text[found.begin..found.end]),
            found.names.len(),
            found.names.join(", ")
        ));
    }
    let name = &found.names[0];
    if tracks.iter().filter(|track| *track == name).count() > 1 {
        return unclear(format!(
            "two tracks are called {}, and an edit names its track: give one another name in the set",
            py::repr(name)
        ));
    }
    Ok(name.clone())
}

/// A letter of nobody's: the first name found is written as this one, the second as the next.
const MARK: u32 = 0xE000;
const A: &str = r"[\u{e000}-\u{f8ff}]";

fn mark(n: usize) -> char {
    char::from_u32(MARK + n as u32).unwrap_or('\u{f8ff}')
}

fn marked(c: char) -> Option<usize> {
    (0xE000..=0xF8FF).contains(&(c as u32)).then(|| (c as u32 - MARK) as usize)
}

pub fn words_of(text: &str) -> HashSet<String> {
    rx!(r"(?i)[a-z']+").words(text).into_iter().map(str::to_lowercase).collect()
}

// ---- numbers --------------------------------------------------------------------------------------------------------

/// "one" to "twelve" and the other words that count.
fn counted(word: &str) -> f64 {
    let small = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"];
    match word {
        "sixteen" => 16.0,
        "a couple of" | "a couple" => 2.0,
        "half a" => 0.5,
        "a" | "another" => 1.0,
        word => small.iter().position(|one| *one == word).map_or(0.0, |n| n as f64 + 1.0),
    }
}

pub const UNIT: &str = r"dbs?|decibels?|k?hz|hertz|k|%|percent|bpm|bars?|beats?|semitones?|st|ms|x";

fn spelled() -> &'static Rx {
    rx!(format!(
        r"(?i)\b(a couple of|a couple|another|sixteen|eleven|twelve|half a|three|seven|eight|four|five|nine|one|two|six|ten|a)(\s+and a half)?(?=\s+(?:more\s+|extra\s+)?(?:{UNIT})\b)"
    ))
}

pub fn number() -> &'static Rx {
    rx!(format!(
        r"(?i)(?<![\w.])(?P<sign>[+\-\u{{2212}}])?\s?(?P<value>\d+(?:\.\d+)?|\.\d+)\s*(?P<unit>{UNIT})?(?![\w%])"
    ))
}

pub const DOWN: &str =
    "lower|down|drop|quieter|softer|less|reduce|decrease|pull|cut|dip|attenuate|tuck|slower|slow|under|below|off";
pub const UP: &str = "raise|up|boost|louder|bump|push|lift|increase|hotter|higher|faster|speed|above|forward";

fn ways() -> &'static Rx {
    rx!(format!(r"(?i)\b(?:(?P<down>(?:{DOWN})(?:s|ed|ing)?|left)|(?P<up>(?:{UP})(?:s|ed|ing)?|right))\b"))
}

pub fn away() -> &'static Rx {
    rx!(r"(?i)\b(?:take|taking|knock|shave|chop|trim|lose)\b.*\b(?:off|away|out|from)\b")
}

/// "2 dB louder than I wanted", "2 dB too quiet"
pub fn wished() -> &'static Rx {
    rx!(r"(?i)\b(?:than|too)\b")
}

pub fn goal_in_front() -> &'static Rx {
    rx!(r"(?i)(?:\b(?:to|at|from|to about|to around|at about|at around|is|be)|=)\s*$")
}

/// Right behind it.
pub fn more_behind() -> &'static Rx {
    rx!(r"(?i)\A\s*(?:louder|quieter|softer|hotter|higher|lower|more|less|up|down|off)\b")
}

pub fn far_in_front() -> &'static Rx {
    rx!(r"(?i)\b(?:by|another|extra)\s*(?:about\s+|around\s+)?$")
}

pub fn split() -> &'static Rx {
    rx!(r"(?i)[,;]|\.(?!\d)|\band\b|\bthen\b|\bbut\b|\bwhile\b")
}

pub fn unit(text: Option<&str>) -> (String, f64) {
    let unit = text.unwrap_or("").to_lowercase();
    let plain = match unit.as_str() {
        "k" | "khz" => return ("hz".into(), 1000.0),
        "decibel" | "decibels" | "dbs" => "db",
        "hertz" => "hz",
        "percent" => "%",
        "bar" => "bars",
        "beat" => "beats",
        other => other,
    };
    (plain.to_owned(), 1.0)
}

/// Which way the words around a number point: those right behind it first ("3 dB quieter"), else the nearest one in
/// front of it, which may stand a clause earlier ("drop the hats and the clap 3 dB").
fn way(text: &str, begin: usize, end: usize) -> i32 {
    let behind = split().before(&text[end..]);
    if wished().has(behind) {
        return 0;
    }
    if let Some(hit) = ways().find(behind).or_else(|| ways().last(&text[..begin])) {
        return if hit.name("down").is_some_and(|word| !word.is_empty()) { -1 } else { 1 };
    }
    let around = format!("{}{}{behind}", split().after(&text[..begin]), &text[begin..end]);
    if away().has(&around) {
        return -1;
    }
    // Up, when nothing else says a way.
    let weak = rx!(r"(?i)\b(?:give|another|extra|add|more)\b").has(&around);
    i32::from(weak && !around.to_lowercase().contains("less"))
}

fn numbers(text: &str, held: &[String]) -> Vec<Number> {
    let (mut out, mut since) = (Vec::new(), 0);
    for m in number().all(text) {
        let (unit, times) = unit(m.name("unit"));
        let (front, rest, mut way) = (&text[..m.start()], &text[m.end()..], way(text, m.start(), m.end()));
        let clause = split().after(front);
        let behind = split().before(rest);
        let sign = m.name("sign").filter(|sign| !sign.is_empty());
        let step = if wished().has(behind) {
            None
        } else if more_behind().has(rest) && !rx!(r"(?i)\b(?:from|to)\s*$").has(front) {
            Some(true) // "it should be 2 dB louder"
        } else if goal_in_front().has(front) || rx!(r"(?i)\A\s*send\b").has(rest) {
            Some(false) // "a -18 dB send"
        } else if far_in_front().has(front) {
            Some(true)
        } else if sign == Some("-") {
            // "set the hats volume -6 dB" is a level. "hats -6 dB" can be both
            let put = rx!(r"(?i)\b(?:set|put|make|volume|level|fader|gain)\b").has(clause);
            (put && !ways().has(clause)).then_some(false)
        } else {
            (way != 0 || sign.is_some()).then_some(true)
        };
        if let Some(sign) = sign {
            let sign = if sign == "+" { 1 } else { -1 };
            // "3 dB louder" said with a minus: nobody knows which way
            way = if step == Some(true) && way == -sign { 0 } else { sign };
        }
        let around = format!("{} {behind}", text.get(since..m.start()).unwrap_or(""));
        let about = around.chars().filter_map(marked).filter_map(|n| held.get(n).cloned()).collect();
        let value = m.name("value").and_then(|value| value.parse::<f64>().ok()).unwrap_or(0.0);
        out.push(Number {
            value: value * times,
            unit,
            way,
            step,
            signed: sign.is_some(),
            near: words_of(&around),
            about,
        });
        since = m.end() + if behind.chars().any(|c| c as u32 >= MARK) { behind.len() } else { 0 };
    }
    out
}

// ---- places ---------------------------------------------------------------------------------------------------------

const TO: &str = r"\s*(?:to|-|\u{2013}|until|till|through|thru|and)\s*";

fn part() -> &'static Rx {
    rx!(
        r"(?i)\b(?:in|at|during|before|after|over|through|for|into|until|from)\s+the\s+(?:\w+\s+)?(?:break|breakdown|drop|build|buildup|build-up|intro|outro|verse|chorus|hook|bridge|end|beginning|start)\b"
    )
}

/// The places while they are read.
struct Places {
    bars: i64,
    found: Vec<Bars>,
    /// Places that only one bar was named for.
    lone: Vec<(Bars, i64)>,
    goal: Vec<i64>,
}

/// A place that was written already is not read again.
const DONE: char = '\0';

impl Places {
    fn put(&mut self, first: i64, last: i64, one: bool) -> Result<String, No> {
        if first > self.bars {
            return unclear(format!("bar {} is after the song's end: it has {} bars", py::g(first as f64), self.bars));
        }
        if !(1 <= first && first <= last) {
            return unclear(format!(
                "bars {} to {} are no stretch of the song",
                py::g(first as f64),
                py::g(last as f64)
            ));
        }
        let place = (first, last.min(self.bars));
        self.found.push(place);
        if one {
            self.lone.retain(|(known, _)| *known != place);
            self.lone.push((place, first));
        }
        Ok(format!("bars {} to {}", place.0, place.1))
    }
}

/// A group of digits as a number. One that is too long for that is after any song's end.
fn whole(m: &Hit, n: usize) -> i64 {
    m.get(n).map_or(1, |digits| digits.parse().unwrap_or(i64::MAX / 4))
}

fn is_first(m: &Hit) -> bool {
    m.at(1).to_lowercase() == "first"
}

/// The text with each place written as "bars 17 to 24", the places, and the bar something is moved to.
fn places(text: &str, bars: i64) -> Result<(String, Vec<Bars>, Option<i64>), No> {
    let mut at = Places { bars, found: Vec::new(), lone: Vec::new(), goal: Vec::new() };
    type Write = fn(&mut Places, &Hit) -> Result<String, No>;
    let rules: [(&Rx, Write); 8] = [
        (rx!(r"(?i)\b(?:the\s+)?last\s+(?:(\d+)\s+)?bars?\s+before\s+bar\s+(\d+)\b"), |at, m| {
            at.put(whole(m, 2) - whole(m, 1), whole(m, 2) - 1, false)
        }),
        (rx!(r"(?i)\b(?:the\s+)?first\s+(\d+)\s+bars\b"), |at, m| at.put(1, whole(m, 1), false)),
        (rx!(r"(?i)\b(?:the\s+)?last\s+(\d+)\s+bars\b"), |at, m| {
            at.put((at.bars - whole(m, 1) + 1).max(1), at.bars, false)
        }),
        (rx!(r"(?i)\b(?:the\s+)?(first|last)\s+bar\b"), |at, m| {
            if is_first(m) { at.put(1, 1, false) } else { at.put(at.bars, at.bars, false) }
        }),
        (rx!(format!(r"(?i)\bbars?\s+(\d+){TO}(?:bar\s+)?(\d+)\b")), |at, m| at.put(whole(m, 1), whole(m, 2), false)),
        (rx!(r"(?i)\bfrom bar\s+(\d+)\s+(?:and\s+)?(?:on|onwards?|(?:to|until|till) the (?:very )?end)\b"), |at, m| {
            Ok(format!("in {}", at.put(whole(m, 1), at.bars, true)?))
        }),
        // "Remove the hats from bar 12": that bar, or all of the rest? Taken for the rest it could cut half a song.
        (rx!(r"(?i)\bfrom bar\s+(\d+)\b"), |_, m| {
            unclear(format!(
                "from bar {} until where? Say 'from bar {} on', or the bars, as in: bars 33 to 48",
                m.at(1),
                m.at(1)
            ))
        }),
        (rx!(r"(?i)\bafter bar\s+(\d+)\b"), |at, m| Ok(format!("in {}", at.put(whole(m, 1) + 1, at.bars, false)?))),
    ];
    let hidden = |told: String| told.replace("bar", &DONE.to_string());
    let mut text = text.to_owned();
    for (pattern, write) in rules {
        text = pattern.try_sub(&text, |m| Ok::<_, No>(format!("{DONE}{}", hidden(write(&mut at, m)?))))?;
    }
    text = rx!(r"(?i)\b(?:until|till|up to|before) bar\s+(\d+)\b")
        .try_sub(&text, |m| Ok::<_, No>(format!("{DONE}in {}", hidden(at.put(1, whole(m, 1) - 1, false)?))))?;
    let aimed = if rx!(r"(?i)\b(?:move|copy|repeat|duplicate|paste|shift)\b").has(&text) {
        rx!(r"(?i)\b(?:to|at) bar\s+(\d+)\b")
    } else {
        rx!(r"(?i)\bto bar\s+(\d+)\b")
    };
    text = aimed.sub(&text, |m| {
        at.goal.push(whole(m, 1));
        hidden(format!("to bar {}", m.at(1)))
    });
    text = rx!(r"(?i)\bbar\s+(\d+)\b")
        .try_sub(&text, |m| Ok::<_, No>(hidden(at.put(whole(m, 1), whole(m, 1), true)?)))?;
    text = text.replace(&format!("{DONE}in "), "in ").replace(&format!("{DONE}{DONE}"), "bar").replace(DONE, "bar");
    let alone: Vec<(Bars, i64)> =
        at.found.iter().filter_map(|place| at.lone.iter().find(|(one, _)| one == place).copied()).collect();
    if at.found.len() == 2 && at.goal.is_empty() && alone.len() == 1 {
        // "the same hats again at bar 33 as in bars 17 to 24"
        let (place, bar) = alone[0];
        let said = Rx::new(format!(r"\b(?:in )?bars {} to {}\b", place.0, place.1));
        text = said.sub(&text, |_| format!("at bar {bar}")).replace("at at ", "at ");
        let gone = at.found.iter().position(|one| *one == place).unwrap_or(0);
        at.found.remove(gone);
        at.goal.push(bar);
    }
    Ok((text, at.found, at.goal.first().copied()))
}

// ---- the sentence ---------------------------------------------------------------------------------------------------

/// The bars of a project.
pub fn bars_of(project: &Project) -> i64 {
    ((project.end_beat() / BAR).ceil() as i64).max(1)
}

/// What the sentence says, or what it leaves open.
pub fn read(project: &Project, asked: &str) -> Result<Said, No> {
    let text = py::spaced(&asked.replace('\u{2212}', "-"));
    if text.is_empty() {
        return unclear("say what to change, for example: lower the hats by 3 dB");
    }
    let bars = bars_of(project);
    let text =
        spelled().sub(&text, |m| py::g(counted(&m.at(1).to_lowercase()) + if m.get(2).is_some() { 0.5 } else { 0.0 }));
    let text = rx!(r"(?i)\bminus\s+(?=\d)").sub(&text, |_| "-".into());
    let text =
        rx!(format!(r"(?i)(\d+)(\s+(?:{UNIT}))\s+and a half\b")).sub(&text, |m| format!("{}.5{}", m.at(1), m.at(2)));
    let text = rx!(r"(?i)\bbeats (?:per|a) minute\b").sub(&text, |_| "BPM".into());
    let (text, places, goal) = places(&text, bars)?;

    let tracks: Vec<&str> = project.tracks().iter().filter(|t| kind(t) != "main").map(named).collect();
    let sends: HashSet<&str> = project.returns().into_iter().map(named).collect();
    let (mut held, mut rest, mut at) = (Vec::<String>::new(), String::new(), 0);
    let names: Vec<String> = once(tracks.iter().map(|name| (*name).to_owned()));
    for found in find(&text, &names) {
        rest.push_str(&text[at..found.begin]);
        rest.push(mark(held.len())); // a name may hold a number, or a word like "low"
        held.push(one(&text, &found, &tracks)?);
        at = found.end;
    }
    rest.push_str(&text[at..]);
    let main = project.tracks().iter().find(|t| kind(t) == "main").map(named).filter(|name| !name.is_empty());
    if let Some(main) = main
        && !not_sound().has(&rest)
        && let Some(song) = whole_song().find(&rest)
        && (rx!("(?i)master|main").has(song.all()) || held.iter().all(|name| sends.contains(name.as_str())))
    {
        rest = format!("{}{}{}", &rest[..song.start()], mark(held.len()), &rest[song.end()..]);
        held.push(main.to_owned());
    }
    if places.is_empty()
        && let Some(part) = part().find(&rest)
    {
        return unclear(format!(
            "a project does not know where {} is. Say the bars, as in: bars 33 to 48",
            py::repr(part.all())
        ));
    }

    let mut alike: Vec<(String, Vec<String>)> = Vec::new();
    let list = rx!(format!(r"(?i)({A})((?:\s*,\s*(?:the\s+)?{A})*\s*,?\s*(?:and|&|\+)\s+(?:the\s+)?{A})"));
    let rest = list.sub(&rest, |m| {
        let names: Vec<String> = m.all().chars().filter_map(marked).filter_map(|n| held.get(n).cloned()).collect();
        if names.iter().any(|name| sends.contains(name.as_str())) {
            return m.all().to_owned();
        }
        let others = once(names.clone()).into_iter().filter(|name| *name != names[0]).collect();
        alike.retain(|(first, _)| *first != names[0]);
        alike.push((names[0].clone(), others));
        m.at(1).to_owned()
    });
    let bare = rx!(r"\bbars \d+ to \d+|\b(?:to|at) bar \d+").sub(&rest, |_| " ".into());
    let all = once(held.iter().cloned());
    let (returns, named) = all.into_iter().partition(|name| sends.contains(name.as_str()));
    let text = rest.chars().fold(String::new(), |mut out, c| {
        match marked(c).and_then(|n| held.get(n)) {
            Some(name) => out.push_str(name),
            None => out.push(c),
        }
        out
    });
    Ok(Said {
        asked: asked.to_owned(),
        text,
        tracks: named,
        alike,
        returns,
        numbers: numbers(&bare, &held),
        places,
        goal,
        bars,
        words: words_of(&bare),
    })
}

/// Two places, where only one can be read at a time.
pub fn one_place(said: &Said) -> Result<Option<Bars>, No> {
    if said.places.len() > 1 {
        no::unclear("it names two places. Say one edit at a time")
    } else {
        Ok(said.places.first().copied())
    }
}
