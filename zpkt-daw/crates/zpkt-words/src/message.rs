//! What the words of a whole message back up, in one song: its names, its numbers and its places.
//! For the third form of the edit model ([`crate::say_several`]).

use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::LazyLock;

use crate::adapters;
use crate::no::{No, unclear};
use crate::orders::Edit;
use crate::py;
use crate::rx;
use crate::rx::{Hit, Rx, escaped};
use crate::say_several::{MAIN, Song};
use crate::words::{self, Bars, DOWN, Spot, UNIT, UP, parts, root};

// ---- numbers in words -----------------------------------------------------------------------------------------------

const SMALL: [&str; 20] = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
];
const TENS: [&str; 8] = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"];

fn small(word: &str) -> Option<i64> {
    SMALL.iter().position(|one| *one == word).map(|n| n as i64)
}

fn tens(word: &str) -> Option<i64> {
    TENS.iter().position(|one| *one == word).map(|n| 10 * (n as i64 + 2))
}

/// "and" only counts on after a hundred: "30 left in drop one and thirty right in drop two"
fn spelled() -> &'static Rx {
    static READY: LazyLock<Rx> = LazyLock::new(|| {
        let word = [&SMALL[..], &TENS[..], &["hundred", "thousand"]].concat().join("|");
        Rx::new(format!(
            r"(?i)\b(?:a\s+(?=hundred|thousand))?(?:{word})(?:(?:(?<=hundred)\s+and\s+|(?<=thousand)\s+and\s+|[\s-]+)(?:{word}))*\b(?:\s+point\s+((?:{word})(?:\s+(?:{word}))*)\b)?"
        ))
    });
    &READY
}

fn small_words(text: &str) -> Vec<String> {
    rx!("[a-z]+").words(&text.to_lowercase()).into_iter().map(str::to_owned).collect()
}

/// "twenty five" as 25, "two hundred and fifty" as 250, "two point five" as 2.5.
fn counted(m: &Hit) -> String {
    let whole = match m.span(1) {
        Some(tail) => &m.all()[..tail.start - m.start()],
        None => m.all(),
    };
    let tail = m.get(1).map_or(String::new(), |tail| {
        let digits: String = small_words(tail).iter().map(|w| small(w).unwrap_or(0).to_string()).collect();
        format!(".{digits}")
    });
    let whole = rx!(r"(?i)point.*").sub(whole, |_| String::new());
    let mut said = small_words(&whole);
    let ten_or_more = |w: &str| tens(w).is_some() || small(w).is_some_and(|n| n > 9);
    if said.len() > 1 && small(&said[0]).is_some_and(|n| 0 < n && n < 10) && ten_or_more(&said[1]) {
        said.insert(1, "hundred".into()); // "one-eighty", "two fifty"
    }
    let or_one = |now: i64| if now == 0 { 1 } else { now };
    let (mut done, mut now) = (0, 0);
    for word in &said {
        match word.as_str() {
            "hundred" => now = or_one(now) * 100,
            "thousand" => (done, now) = (done + or_one(now) * 1000, 0),
            word => now += small(word).or_else(|| tens(word)).unwrap_or(0),
        }
    }
    // "one two three" is no number, but nobody types it: each number of a list has something between.
    format!("{}{tail}", done + now)
}

/// The message with its numbers in digits.
pub fn plainly(text: &str) -> String {
    let text = py::spaced(&text.replace('\u{2212}', "-").replace('\u{2019}', "'"));
    let text = spelled().sub(&text, counted);
    let text = rx!(format!(r"(?i)\b(?:a\s+)?couple(?:\s+of)?(?=\s+(?:more\s+|extra\s+)?(?:{UNIT})\b)"))
        .sub(&text, |_| "2".into());
    let text = rx!(format!(r"(?i)(?<!and a )\bhalf(?:\s+a|\s+an)?(?=\s+(?:more\s+|extra\s+)?(?:{UNIT})\b)"))
        .sub(&text, |_| "0.5".into());
    let text = rx!(format!(r"(?i)\b(?:a|another)(?=\s+(?:more\s+|extra\s+)?(?:{UNIT})\b)")).sub(&text, |_| "1".into());
    let text = rx!(r"(?i)\b(?:minus|negative)\s+(?=[\d.])").sub(&text, |_| "-".into());
    let text = rx!(format!(r"(?i)(\d+)(\s*(?:{UNIT}))?\s+and\s+a\s+half\b")) // before and after the unit
        .sub(&text, |m| format!("{}.5{}", m.at(1), m.at(2)));
    rx!(r"(?i)\bbeats (?:per|a) minute\b").sub(&text, |_| "BPM".into())
}

// ---- names ----------------------------------------------------------------------------------------------------------

/// What people call a track, whatever its name in the song is.
const FAMILIES: [&[&str]; 18] = [
    &["kick", "kik", "kck", "bd"],
    &["hat", "hh", "hihat"],
    &["clap", "cp"],
    &["snare", "sd", "snr"],
    &["ride", "rd"],
    &["vocal", "vox", "voice", "vocals", "voc", "singer", "singing"],
    &["bv", "bvs", "backing"],
    &["perc", "percussion", "percs"],
    &["guitar", "gtr"],
    &["bas", "bass", "bassline"],
    &["string", "strings", "str"],
    &["synth", "syn"],
    &["key", "keys", "piano", "rhode", "rhds"],
    &["reverb", "verb", "rev", "rvb"],
    &["delay", "echo", "dly"],
    &["cymbal", "cym", "crash"],
    &["tom", "toms"],
    &["pad", "pads"],
];

/// A short name can stand for one of these: "Rhds", "Vox LD".
const SOUNDS: &str = "kick snare clap hat ride crash cymbal shaker percussion tom rim rimshot tambourine conga bongo drum rumble \
    bas sub reese lead pad synth arp pluck stab chord string rhode piano organ guitar bras horn choir vocal double harmony \
    backing lib sample loop noise sweep riser impact texture atmo atmosphere drone bell marimba melody bridge";

const DRUMS: [&str; 17] = [
    "kick",
    "hat",
    "hh",
    "clap",
    "snare",
    "ride",
    "perc",
    "percussion",
    "tom",
    "cymbal",
    "crash",
    "shaker",
    "rim",
    "rimshot",
    "bd",
    "sd",
    "cp",
];

/// The other words for the same thing.
fn family(word: &str) -> HashSet<String> {
    let word = root(word);
    let own = |family: &&&[&str]| family.iter().any(|w| *w == word || root(w) == word);
    match FAMILIES.iter().find(own) {
        Some(family) => family.iter().map(|w| root(w)).collect(),
        None => HashSet::from([word]),
    }
}

/// "rhds" for "rhodes": the same first letter, and the others in their order.
fn short_for(piece: &str, word: &str) -> bool {
    let (short, long) = (piece.chars().count(), word.chars().count());
    let mut letters = word.chars();
    2 <= short
        && short < long
        && piece.chars().next() == word.chars().next()
        && piece.chars().all(|c| letters.any(|letter| letter == c))
}

/// How much alike two words are, 0 to 1: `difflib.SequenceMatcher(None, one, other).ratio()`.
pub fn near(one: &str, other: &str) -> f64 {
    let (a, b): (Vec<char>, Vec<char>) = (one.chars().collect(), other.chars().collect());
    if a.is_empty() && b.is_empty() {
        return 1.0;
    }
    2.0 * matching(&a, &b) as f64 / (a.len() + b.len()) as f64
}

/// The letters of the longest run that both have, and of those before it and behind it.
fn matching(a: &[char], b: &[char]) -> usize {
    let (mut from_a, mut from_b, mut long) = (0, 0, 0);
    let mut runs = vec![0; b.len() + 1];
    for (i, letter) in a.iter().enumerate() {
        let mut next = vec![0; b.len() + 1];
        for (j, other) in b.iter().enumerate() {
            if letter == other {
                next[j + 1] = runs[j] + 1;
                if next[j + 1] > long {
                    (long, from_a, from_b) = (next[j + 1], i + 1 - next[j + 1], j + 1 - next[j + 1]);
                }
            }
        }
        runs = next;
    }
    if long == 0 {
        return 0;
    }
    long + matching(&a[..from_a], &b[..from_b]) + matching(&a[from_a + long..], &b[from_b + long..])
}

/// The words of a text by their roots.
pub fn root_words(text: &str) -> HashSet<String> {
    rx!("(?i)[a-z]+").words(text).into_iter().map(root).collect()
}

// ---- rules ----------------------------------------------------------------------------------------------------------

fn every() -> &'static Rx {
    rx!(
        r"(?i)\b(?:every(?:thing|one|body)|every (?:track|channel)|all (?:of )?(?:the )?(?:tracks?|channels?|rest|others?|elements)|all of (?:it|them|that)|only|nothing but|solo|just (?:the|leave|keep)|(?:on its|on their) own|by itself|the rest|(?:the )?(?:others|other tracks)|(?:whole|entire) (?:thing|mix|song|track|lot))\b"
    )
}

/// It says that something goes.
pub fn silences() -> &'static Rx {
    rx!(
        r"(?i)\b(?:mut\w+|off|out|no|not|without|kill\w*|los\w+|drop\w*|silen\w+|gone|rid|cut\w*|remov\w+|tak\w+|pull\w*|stop\w*|strip\w*|only|solo\w*|just|disappear\w*|nothing|empt\w+|axe|ditch\w*|dump\w*|delet\w+|nah|nope|bye|away|go|goes|drops|nix|yank\w*|leave|clear\w*)\b"
    )
}

pub static HARD: LazyLock<Rx> =
    LazyLock::new(|| Rx::new(r"(?i)\b(?:hard|full\w*|all the way|completely|extreme\w*|max\w*|as far as)\b"));

fn down() -> &'static Rx {
    rx!(format!(r"(?i)\b(?:(?:{DOWN}|quiet|duck|shave|trim|knock|tame|dial back|back off)(?:s|ed|ing|ped|ping)?)\b"))
}

fn up() -> &'static Rx {
    rx!(format!(r"(?i)\b(?:(?:{UP}|loud|crank|gain|add|more|extra|another|give)(?:s|ed|ing)?)\b"))
}

fn whole_song() -> &'static Rx {
    rx!(
        r"(?i)\b(?:everywhere|overall|throughout|(?:whole|entire) (?:song|track|thing|way|tune)|all the way through|not just|in general)\b"
    )
}

fn units(what: &str) -> &'static [&'static str] {
    match what {
        "send" => &["db", "%", ""],
        "pan" | "knob" => &["%", ""],
        "hz" => &["hz", ""],
        "tempo" => &["bpm", ""],
        _ => &["db", ""],
    }
}

fn called(what: &str) -> &str {
    if matches!(what, "hz" | "gain") { "EQ" } else { what }
}

const VERBS: [&str; 9] = ["drop", "build", "break", "end", "bridge", "hook", "fade", "peak", "main"];
const BEFORE_A_SECTION: [&str; 19] = [
    "the", "this", "that", "each", "every", "both", "in", "into", "of", "before", "after", "to", "my", "until",
    "through", "from", "during", "whole", "main",
];

fn ordinal(word: &str) -> Option<i64> {
    Some(match word {
        "first" | "1st" => 1,
        "second" | "2nd" => 2,
        "third" | "3rd" => 3,
        "fourth" => 4,
        "last" | "final" => -1,
        _ => return None,
    })
}

/// "Second drop", "Drop 2" and "Drop" are all a drop; "Breakdown" is a break.
fn base(section: &str) -> String {
    let low = section.to_lowercase();
    let kept: Vec<&str> =
        rx!("[a-z]+").words(&low).into_iter().filter(|w| ordinal(w).is_none() && w.chars().count() > 1).collect();
    let word = if kept.is_empty() { low.clone() } else { kept.join(" ") };
    rx!(r"(?<=\w{4})(?:[ -]?down|[ -]?up)$").sub(&word, |_| String::new())
}

/// The last `n` letters of a text.
fn tail(text: &str, n: usize) -> &str {
    text.char_indices().rev().take(n).last().map_or("", |(at, _)| &text[at..])
}

// ---- the message ----------------------------------------------------------------------------------------------------

#[derive(Clone, Debug)]
pub struct Number {
    /// Without its sign.
    pub value: f64,
    pub unit: String,
    /// -1, 1 or 0 when none was typed.
    pub sign: i32,
    /// What the words right around it say: more is 1, less is -1.
    way: i32,
    /// A change (true), a new value (false), or the words do not say.
    step: Option<bool>,
    /// The tracks around it.
    about: HashSet<String>,
    begin: usize,
    end: usize,
    /// It was corrected: "3 dB, no, make that 2".
    gone: bool,
}

pub struct Message<'a> {
    pub song: &'a Song,
    pub asked: String,
    pub text: String,
    words: HashSet<String>,
    pub hits: Vec<Spot>,
    unwanted: HashSet<String>,
    numbers: Vec<Number>,
    /// Where the message names a place.
    pub spots: Vec<usize>,
    sections: Vec<Bars>,
}

impl<'a> Message<'a> {
    pub fn new(song: &'a Song, asked: &str) -> Message<'a> {
        let text = plainly(asked);
        let mut it = Message {
            song,
            asked: asked.to_owned(),
            words: words::words_of(&text),
            text,
            hits: Vec::new(),
            unwanted: HashSet::new(),
            numbers: Vec::new(),
            spots: Vec::new(),
            sections: Vec::new(),
        };
        it.hits = it.named();
        it.unwanted = song.tracks.iter().filter(|name| it.is_unwanted(name)).cloned().collect();
        it.numbers = it.numbers();
        it.find_sections();
        let bars = rx!(r"(?i)\bbars?\s+\d+|\b\d+\s+bars?\b|\b(?:first|last) bar\b").all(&it.text);
        it.spots.extend(bars.iter().map(Hit::start));
        it
    }

    // -- names

    /// Where a track or a return is named: in full, in part, by what people call it, or with a typing mistake.
    fn named(&self) -> Vec<Spot> {
        let names: Vec<String> =
            self.song.tracks.iter().chain(&self.song.returns).filter(|name| *name != MAIN).cloned().collect();
        let mut out = words::find(&self.text, &names);
        let within = |out: &[Spot], at: usize| out.iter().any(|spot| spot.begin <= at && at < spot.end);
        let pieces: Vec<(&String, HashSet<String>)> =
            names.iter().map(|name| (name, parts(name).into_iter().collect())).collect();
        let with = |fits: &dyn Fn(&HashSet<String>) -> bool| -> Vec<String> {
            pieces.iter().filter(|(_, held)| fits(held)).map(|(name, _)| (*name).clone()).collect()
        };
        for m in words::token().all(&self.text) {
            if within(&out, m.start()) {
                continue;
            }
            let word = m.all().to_lowercase();
            let long = word.chars().count();
            let fits = if word.chars().all(char::is_numeric) {
                if long > 2 { with(&|held| held.contains(&word)) } else { Vec::new() }
            } else if words::is_plain(&word) || long < 2 {
                continue;
            } else {
                let family = family(&word);
                let mut fits = with(&|held| !held.is_disjoint(&family));
                let own = root(&word);
                if fits.is_empty() && SOUNDS.split_whitespace().any(|sound| sound == own) {
                    fits = with(&|held| held.iter().any(|piece| short_for(piece, &own)));
                }
                if fits.is_empty() && long > 4 {
                    let first = word.chars().next();
                    let how = |held: &HashSet<String>| {
                        let alike = held.iter().filter(|p| p.chars().next() == first).map(|p| near(&word, p));
                        alike.fold(0.0, f64::max)
                    };
                    let best = pieces.iter().map(|(_, held)| how(held)).fold(0.0, f64::max);
                    fits = with(&|held| how(held) >= 0.8 && how(held) == best);
                }
                fits
            };
            if !fits.is_empty() {
                out.push(Spot { begin: m.start(), end: m.end(), names: fits });
            }
        }
        if self.song.tracks.iter().any(|name| name == MAIN) {
            for m in words::whole_song().all(&self.text).iter().chain(&adapters::master().all(&self.text)) {
                if !within(&out, m.start()) {
                    out.push(Spot { begin: m.start(), end: m.end(), names: vec![MAIN.into()] });
                }
            }
        }
        out.sort_by(|a, b| (a.begin, a.end, &a.names).cmp(&(b.begin, b.end, &b.names)));
        let mut joined = Vec::<Spot>::new();
        for hit in out {
            // "lead vocal" is the one that is both
            if let Some(last) = joined.last_mut() {
                let both: Vec<String> = last.names.iter().filter(|name| hit.names.contains(name)).cloned().collect();
                let between = self.text.get(last.end..hit.begin).unwrap_or("");
                if !both.is_empty() && between.trim_matches([' ', '-', '_']).is_empty() {
                    (last.end, last.names) = (hit.end, both);
                    continue;
                }
            }
            joined.push(hit);
        }
        joined
    }

    fn is_unwanted(&self, name: &String) -> bool {
        let mut mine = self.hits.iter().filter(|hit| hit.names.contains(name)).peekable();
        mine.peek().is_some() && mine.all(|hit| self.left_out(hit))
    }

    /// "everything except the kick and the clap", "but leave the pad alone"
    fn left_out(&self, hit: &Spot) -> bool {
        let (front, behind) = (&self.text[..hit.begin], &self.text[hit.end..]);
        let not_these = rx!(
            r"(?i)(?:\b(?:except|apart from|other than|besides|excluding|bar)(?: for)?|\b(?:everything|all|rest)\b[^.;]{0,30}\bbut(?: not)?|\bnot|n't touch|\bdont touch)\s+(?:the\s+|my\s+)?$"
        );
        if not_these.has(front) {
            return true;
        }
        if rx!(r"(?i)\bleave\s+(?:the\s+|my\s+)?$").has(front)
            && rx!(r"(?i)\A[^,.;]*\b(?:alone|be|as|where|how|untouched)\b").has(behind)
        {
            return true;
        }
        let also_not = rx!(r"(?i)\A\s*(?:,|and|or|&|,\s*and)\s+(?:the\s+)?$");
        let past = self.hits.iter().rfind(|one| one.end <= hit.begin);
        past.is_some_and(|past| also_not.has(&self.text[past.end..hit.begin]) && self.left_out(past))
    }

    /// Does the message mean this track? `together`: the tracks that get the same edit.
    pub fn names(&self, track: &str, together: &HashSet<String>) -> Result<(), No> {
        if self.unwanted.contains(track) {
            return unclear(format!("the message leaves {track} out"));
        }
        let mine: Vec<&Vec<String>> =
            self.hits.iter().map(|hit| &hit.names).filter(|names| names.iter().any(|name| name == track)).collect();
        if mine.iter().any(|found| found.len() == 1 || found.iter().all(|name| together.contains(name))) {
            return Ok(());
        }
        let a_return = self.song.returns.iter().any(|name| name == track);
        if !a_return && track != MAIN && every().has(&self.text) {
            return Ok(());
        }
        let group = rx!(r"(?i)\b(?:drums?|drum kit|the kit|the beat|percussion)\b").has(&self.text);
        if group && parts(track).iter().any(|piece| DRUMS.contains(&piece.as_str())) {
            return Ok(());
        }
        match mine.first() {
            Some(found) => unclear(format!("which track: {}?", found.join(", "))),
            None => unclear(format!("the message doesn't name {track}")),
        }
    }

    // -- numbers

    fn numbers(&self) -> Vec<Number> {
        let (mut out, mut since, clauses) = (Vec::<Number>::new(), 0, words::split());
        let found = words::number().all(&self.text);
        for (k, m) in found.iter().enumerate() {
            let (unit, times) = words::unit(m.name("unit"));
            let front = &self.text[..m.start()];
            let rest = &self.text[m.end()..found.get(k + 1).map_or(self.text.len(), Hit::start)];
            let (clause, behind) = (clauses.after(front), clauses.before(rest));
            let clause = &clause[words::number().last(clause).map_or(0, |hit| hit.end())..];
            let sign = match m.name("sign") {
                Some("+") => 1,
                Some("") | None => 0,
                Some(_) => -1,
            };
            let (way, told) = way(clause, behind);
            let to = rx!(r"(?i)\b(?:to|at|around|sit\w*|is|be|land\w*|=)\b|=");
            let step = if words::more_behind().has(behind) && !rx!(r"(?i)\b(?:from|to|at)\s*$").has(clause) {
                Some(true)
            } else if words::goal_in_front().has(front) {
                Some(false)
            } else {
                let away = told.is_some_and(|told| sign == 0 && !to.has(&clause[told..]));
                (words::far_in_front().has(front) || sign > 0 || away).then_some(true)
            };
            let until = m.end() + behind.len();
            let about = self.hits.iter().filter(|hit| since <= hit.begin && hit.begin < until);
            out.push(Number {
                value: m.name("value").and_then(|value| value.parse::<f64>().ok()).unwrap_or(0.0) * times,
                unit,
                sign,
                way,
                step,
                about: about.flat_map(|hit| hit.names.iter().cloned()).collect(),
                begin: m.start(),
                end: m.end(),
                gone: false,
            });
            let named = self.hits.iter().any(|hit| m.end() <= hit.begin && hit.begin < until);
            since = m.end() + if named { behind.len() } else { 0 };
        }
        for k in 1..out.len() {
            let (one, other) = (&out[k - 1], &out[k]);
            let between = &self.text[one.end..other.begin];
            let alike = one.unit == other.unit || one.unit.is_empty() || other.unit.is_empty();
            let named = self.hits.iter().any(|hit| one.end <= hit.begin && hit.begin < other.begin);
            let taken_back = rx!(
                r"(?i)\b(?:no|nah|wait|actually|sorry|scratch that|i mean|make (?:that|it)|rather|or rather|hmm|on second thought)\b"
            );
            let new_sentence = rx!(r"[.!?]\s+\S+\s+\S+\s+\S+\s+\S+").has(between);
            out[k - 1].gone = alike && !named && !new_sentence && taken_back.has(between);
        }
        out
    }

    /// The number of the message that this one stands for.
    pub fn number(&self, what: &str, value: f64, track: &str, step: Option<bool>) -> Result<&Number, No> {
        let (size, told) = (value.abs(), py::g(value.abs()));
        let of_kind: Vec<&Number> = self
            .numbers
            .iter()
            .filter(|n| units(what).contains(&n.unit.as_str()) && py::close(n.value, size, 1e-3, 1e-6))
            .collect();
        if of_kind.is_empty() {
            let of = if track.is_empty() { String::new() } else { format!(" of {track}") };
            return unclear(format!("the message doesn't say {told} for the {}{of}", called(what)));
        }
        let mut fits: Vec<&Number> = of_kind.into_iter().filter(|n| !n.gone).collect();
        if fits.is_empty() {
            return unclear(format!("the {told} was taken back in the message"));
        }
        let same = rx!(r"(?i)\b(?:same|also|too|likewise|as well|both|each|respectively|ditto|match\w*)\b");
        if !track.is_empty() && !same.has(&self.text) {
            fits.retain(|n| !self.of_another(n, track, what));
            if fits.is_empty() {
                return unclear(format!("the {told} is said of another track than {track}"));
            }
        }
        // "guitar up 1, drums down 1": each has its own
        let own: Vec<&Number> = fits.iter().filter(|n| n.about.contains(track)).copied().collect();
        let fits = if own.is_empty() { fits } else { own };
        let Some(step) = step else { return Ok(fits[0]) };
        let right: Vec<&Number> = fits.into_iter().filter(|n| n.step.is_none_or(|own| own == step)).collect();
        if right.is_empty() {
            return unclear(format!("{told}: is that a change, or the new value?"));
        }
        match right.into_iter().find(|n| !other_way(n, value, step)) {
            Some(n) => Ok(n),
            None if step => unclear(format!("{told} more or less?")),
            None => unclear(format!("is the new value {told} or -{told}?")),
        }
    }

    /// The number stands beside another track, and this one has a number of its own.
    fn of_another(&self, n: &Number, track: &str, what: &str) -> bool {
        let points = rx!(r"(?i)\b(?:it|its|it's|them|their|theirs|those|they|that|there|this|one)\b");
        let begin = n.begin - tail(&self.text[..n.begin], 60).len();
        let end = n.end + py::first(&self.text[n.end..], 30).len();
        if points.has(&self.text[begin..end]) {
            return false;
        }
        let has_one = self.numbers.iter().any(|m| {
            !m.gone && units(what).contains(&m.unit.as_str()) && m.value != n.value && m.about.contains(track)
        });
        !n.about.is_empty() && !n.about.contains(track) && has_one
    }

    pub fn side(&self, side: &str, size: Option<f64>, track: &str) -> Result<(), No> {
        let sides = rx!(r"(?i)\b(?:(?P<left>left|l)|(?P<right>right|r)|(?P<center>cent(?:er|re)\w*|middle|mono))\b");
        let of = |m: &Hit| ["left", "right", "center"].into_iter().find(|name| m.name(name).is_some()).unwrap_or("");
        let mirrored = rx!(r"(?i)\b(?:other|opposite) (?:side|way|direction)\b|\bopposite\b|\bmirror");
        let said = sides.all(&self.text).iter().any(|m| of(m) == side);
        if !said && !(side != "center" && mirrored.has(&self.text)) {
            return unclear(format!("the message doesn't say {side}"));
        }
        let fits: Vec<&Number> = self
            .numbers
            .iter()
            .filter(|n| units("pan").contains(&n.unit.as_str()) && Some(n.value) == size && !n.gone)
            .collect();
        let own: Vec<&Number> = fits.iter().filter(|n| n.about.contains(track)).copied().collect();
        let mut near = BTreeSet::new();
        for n in if own.is_empty() { fits } else { own } {
            let behind = words::split().before(&self.text[n.end..]);
            let front = words::split().after(&self.text[..n.begin]);
            near.insert(sides.find(behind).or_else(|| sides.last(front)).map_or(side, |m| of(&m)));
        }
        match near.first() {
            Some(other) if !near.contains(side) => {
                unclear(format!("{} to the {other}, or to the {side}?", py::g(size.unwrap_or(0.0))))
            }
            _ => Ok(()),
        }
    }

    // -- places

    /// The sections that the message names. Of two drops it has to say which.
    fn find_sections(&mut self) {
        let mut bases: Vec<(String, Vec<usize>)> = Vec::new();
        for (n, (name, _)) in self.song.sections.iter().enumerate() {
            let base = base(name);
            match bases.iter_mut().find(|(known, _)| *known == base) {
                Some((_, all)) => all.push(n),
                None => bases.push((base, vec![n])),
            }
        }
        let (mut out, mut spots) = (Vec::new(), Vec::new());
        let name_of = |n: usize| self.song.sections[n].0.to_lowercase();
        for (base, names) in bases {
            let there = Rx::new(format!(r"(?i)\b{}(?:down|up|s|es)?\b", escaped(&base)));
            for m in there.all(&self.text) {
                let before = self.text[..m.start()].to_lowercase();
                let words: Vec<&str> = before.split_whitespace().collect();
                let front = &words[words.len().saturating_sub(2)..];
                let rest = &self.text[m.end()..];
                let after = rx!(r"(?i)\A\s*(\d+)\b(?!\s*(?:db|%|hz|k|bars?))").find(rest);
                let last = front.last().map_or("", |word| word.trim_matches([',', '.']));
                let is_a_place = after.is_some()
                    || rx!(r"(?i)\A\s+(?:time|section|part)\b").has(rest)
                    || BEFORE_A_SECTION.contains(&last)
                    || front.iter().any(|word| ordinal(word).is_some());
                if VERBS.contains(&base.as_str()) && !is_a_place {
                    continue;
                }
                let said = m.all().to_lowercase();
                let mut exact: Vec<usize> =
                    names.iter().filter(|n| [&said, &base].contains(&&name_of(**n))).copied().collect();
                let nth = front.iter().rev().find_map(|word| ordinal(word));
                let nth = nth.or_else(|| after.and_then(|after| after.at(1).parse().ok()));
                let low = self.text.to_lowercase();
                let long = |n: &&usize| {
                    let name = name_of(**n);
                    name.chars().count() > base.chars().count() && low.contains(&name)
                };
                let full: Vec<usize> = names.iter().filter(long).copied().collect();
                if let Some(nth) = nth.filter(|_| full.is_empty()) {
                    let at = if nth > 0 { nth - 1 } else { names.len() as i64 + nth };
                    if let Some(one) = usize::try_from(at).ok().and_then(|at| names.get(at)).filter(|_| nth != 0) {
                        exact = vec![*one];
                    }
                }
                let every = front.iter().any(|word| ["both", "all", "each", "every"].contains(word))
                    || said == format!("{base}s");
                let picked = if every || names.len() == 1 {
                    names.clone()
                } else if full.is_empty() {
                    exact
                } else {
                    full
                };
                if !picked.is_empty() {
                    spots.push(m.start());
                }
                out.extend(picked.into_iter().map(|n| self.song.sections[n].1));
            }
        }
        self.sections = words::once(out);
        self.spots = spots;
    }

    /// Every bar at which a place of this message can begin (a place ends where the next one could begin).
    fn edges(&self, counted: bool) -> HashSet<i64> {
        let all = self.song.bars;
        let whole = |n: &&Number| n.value.fract() == 0.0;
        let bar = |n: &&Number| whole(n) && matches!(n.unit.as_str(), "" | "bars") && n.value < 10_000.0;
        let mut edges: HashSet<i64> =
            self.numbers.iter().filter(bar).flat_map(|n| [n.value as i64, n.value as i64 + 1]).collect();
        edges.extend(self.sections.iter().flat_map(|(a, b)| [*a, b + 1]));
        let ends = rx!(
            r"(?i)\b(?:first|last|begin\w*|start\w*|end\w*|until|till?|from|onwards?|before|after|rest|opening|whole|up to|entire|throughout|then on)\b"
        );
        if ends.has(&self.text) {
            edges.extend([1, all + 1]);
        }
        if !counted {
            return edges;
        }
        let count = rx!(r"(?i)(?:first|last|final|next|opening|previous|other|another)\s*$");
        let of_bars = |n: &&Number| n.unit == "bars" || (n.unit.is_empty() && count.has(&self.text[..n.begin]));
        let mut counts: HashSet<i64> = self
            .numbers
            .iter()
            .filter(|n| whole(n) && n.value <= 128.0 && of_bars(n))
            .map(|n| n.value as i64)
            .collect();
        if rx!(r"(?i)\b(?:first|last|final|single) bar\b|\b1 bar\b|\bbar (?:before|after)\b").has(&self.text) {
            counts.insert(1);
        }
        for (word, share) in [("half", 2), ("halves", 2), ("halfway", 2), ("third", 3), ("quarter", 4)] {
            if self.words.contains(word) {
                for (a, b) in self.sections.iter().copied().chain([(1, all)]) {
                    counts.extend((1..share).map(|k| (k * (b - a + 1)).div_euclid(share)));
                }
            }
        }
        let more: Vec<i64> =
            edges.iter().flat_map(|edge| counts.iter().flat_map(move |k| [edge - k, edge + k])).collect();
        edges.extend(more);
        edges
    }

    pub fn bars(&self, (first, last): Bars) -> Result<(), No> {
        let all = self.song.bars;
        if !(1 <= first && first <= last && last <= all) {
            return unclear(format!("bars {first} to {last} are no stretch of this song: it has {all} bars"));
        }
        let edges = self.edges(true);
        if (first, last) != (1, all) && !(edges.contains(&first) && edges.contains(&(last + 1))) {
            return unclear(format!("the message doesn't say bars {first} to {last}"));
        }
        Ok(())
    }

    pub fn goal(&self, bar: i64) -> Result<(), No> {
        let counted = words::any(&self.words, &["before", "after", "later", "earlier"]);
        if bar < 1 || !self.edges(counted).contains(&bar) {
            return unclear(format!("the message doesn't say bar {bar}"));
        }
        Ok(())
    }

    /// Where the parts begin that a rule cuts the message into, and the end of the last one.
    fn cuts(&self, rule: &Rx) -> Vec<(usize, usize)> {
        let ends: Vec<usize> = rule.all(&self.text).iter().map(Hit::end).collect();
        let begins = [0].into_iter().chain(ends.iter().copied());
        begins.zip(ends.iter().copied().chain([self.text.len()])).collect()
    }

    /// The words that say what happens to a track: its own clause, else its sentence, else the message.
    pub fn clause_of(&self, track: &str) -> String {
        for rule in [words::split(), rx!(r"[.!?;](?!\d)")] {
            let its = |hit: &&Spot| hit.names.iter().any(|name| name == track);
            let holds = |a: usize, b: usize| self.hits.iter().filter(its).any(|hit| a <= hit.begin && hit.begin < b);
            let found: Vec<&str> = self
                .cuts(rule)
                .into_iter()
                .filter(|(a, b)| holds(*a, *b))
                .map(|(a, b)| &self.text[a..b])
                .filter(|part| silences().has(part))
                .collect();
            if !found.is_empty() {
                return found.join(" ");
            }
        }
        self.text.clone()
    }

    /// "Second drop: hats down 3 and clap out": the place stands before every name, so it is said for all of it.
    pub fn opens_with_a_place(&self) -> bool {
        let first = self.spots.iter().copied().min().unwrap_or(self.text.len());
        let name = self.hits.iter().map(|hit| hit.begin).min().unwrap_or(self.text.len());
        first < name && !whole_song().has(&self.text)
    }

    /// "hats down 3 in the drop": the place stands in the same clause as the number, or as the track.
    pub fn said_in_a_place(&self, edit: &Edit) -> bool {
        let size = ["by", "to", "far"].iter().find_map(|name| edit.get(*name)).and_then(py::num).map(f64::abs);
        let track = edit.get("track").and_then(serde_json::Value::as_str).unwrap_or("");
        let of_it = |n: &&Number| Some(n.value) == size && !n.gone;
        let mut at: Vec<usize> = self.numbers.iter().filter(of_it).map(|n| n.begin).collect();
        if at.is_empty() {
            let its = self.hits.iter().filter(|hit| hit.names.iter().any(|name| name == track));
            at = its.map(|hit| hit.begin).collect();
        }
        let [at] = at.as_slice() else { return false };
        let clause = self.cuts(words::split()).into_iter().find(|(a, b)| a <= at && at < b);
        let Some((begin, end)) = clause else { return false };
        let until = if end == self.text.len() { end + 1 } else { end };
        !whole_song().has(&self.text[begin..end]) && self.spots.iter().any(|spot| begin <= *spot && *spot < until)
    }
}

/// Is this the other way than the message says?
fn other_way(n: &Number, value: f64, step: bool) -> bool {
    if value == 0.0 {
        return false;
    }
    let way = if value < 0.0 { -1 } else { 1 };
    let said = if n.sign != 0 {
        n.sign
    } else if !step {
        1
    } else if n.way != 0 {
        n.way
    } else {
        way
    };
    way != said
}

/// More or less, by the words of the same clause, and where that word in front of the number ends.
fn way(clause: &str, behind: &str) -> (i32, Option<usize>) {
    if words::wished().has(behind) || words::wished().has(clause) {
        return (0, None);
    }
    if let Some(close) = words::more_behind().find(behind) {
        if down().has(close.all()) {
            return (-1, None);
        }
        if up().has(close.all()) {
            return (1, None);
        }
    }
    if words::away().has(&format!("{clause} 1 {behind}")) {
        return (-1, Some(clause.len()));
    }
    let ends: HashMap<i32, Vec<usize>> =
        [(-1, down()), (1, up())].map(|(way, rule)| (way, rule.all(clause).iter().map(Hit::end).collect())).into();
    let last = ends.iter().flat_map(|(way, ends)| ends.iter().map(|end| (*end, *way))).max();
    if let Some((end, way)) = last {
        return (way, Some(end));
    }
    let late =
        [(-1, down()), (1, up())].into_iter().filter_map(|(way, rule)| Some((rule.find(behind)?.start(), way))).min();
    (late.map_or(0, |(_, way)| way), None)
}
