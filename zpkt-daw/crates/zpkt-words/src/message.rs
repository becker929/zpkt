//! What the words of a whole message back up, in one song: its names, its numbers and its places.
//! For the third form of the edit model ([`crate::say_several`]).

use std::collections::{BTreeSet, HashMap, HashSet};
use std::ops::Range;
use std::sync::LazyLock;

use crate::adapters;
use crate::no::{No, unclear};
use crate::orders::Edit;
use crate::py;
use crate::rx;
use crate::rx::{Hit, Rx};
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
    let listed = rx!(r"\s*\n\s*(?:[-*\u{2022}]\s+)?|\s[-\u{2013}\u{2014}]\s+(?!\d)"); // the lines of a list
    let text = listed.sub(text.trim(), |_| "; ".into());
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

/// Between two names, it says that the second goes with the first.
fn also_not() -> &'static Rx {
    rx!(r"(?i)\A\s*(?:,|and|or|&|,\s*and)\s+(?:(?:both|all|also|even)\s+)?(?:of\s+)?(?:the\s+|my\s+)?$")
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

/// A clause points back to a place.
fn there() -> &'static Rx {
    rx!(
        r"(?i)\bthere\b(?!'s| is| are|\s*$)|\bin there\b|\b(?:in|over|during|for|across|through) (?:that|those|these|the same) (?:\w+ )?(?:bars?|sections?|parts?|half|stretch|spots?|place)\b"
    )
}

pub fn whole_song() -> &'static Rx {
    rx!(
        r"(?i)\b(?:everywhere|overall|throughout|(?:whole|entire) (?:song|track|thing|way|tune)|across the (?:song|track)|all the way through|not just|in general)\b"
    )
}

fn other_side() -> &'static Rx {
    rx!(
        r"(?i)\b(?:other|opposite) (?:side|way|direction|one)\b|\bopposite\b|\bmirror|\bflip|\bswap|\bsame (?:distance|amount|number)\b|\bbalance|\b(?:left|right)\b[^\w]*(?:no|nah|sorry|wait|i mean|actually|hang on)\b"
    )
}

pub fn units(what: &str) -> &'static [&'static str] {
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

/// What a part of a song is called, and how it is shortened. The first of each is the one it goes by here.
const SECTION_WORDS: [&[&str]; 13] = [
    &["chorus", "ch", "cho", "chor", "refrain", "ref"],
    &["verse", "v", "vs", "vrs", "ver"],
    &["pre", "prechorus", "pc"],
    &["bridge", "br", "brdg"],
    &["break", "breakdown", "brk", "brkdwn", "bkdn", "brkdown"],
    &["drop", "drp"],
    &["build", "buildup", "bld"],
    &["hook", "hk"],
    &["intro", "opening", "beginning"],
    &["outro", "ending"],
    &["middle", "mid"],
    &["solo", "sol"],
    &["interlude", "inter"],
];
/// The second to the sixteenth.
const NTH_BAR: [&str; 15] = [
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
    "eleventh",
    "twelfth",
    "thirteenth",
    "fourteenth",
    "fifteenth",
    "sixteenth",
];
const FILLS: [&str; 14] =
    ["in", "out", "big", "real", "again", "cold", "lol", "last", "first", "the", "dj", "loop", "one", "zone"];

/// A word of the message: where it is, and what it is called as part of a section's name.
type Word = (usize, usize, String);
/// The words of a name, and the sections that have it, by their places.
type Group = (Vec<String>, Vec<usize>);

fn roman(word: &str) -> Option<i64> {
    ["ii", "iii", "iv"].iter().position(|one| *one == word).map(|n| n as i64 + 2)
}

/// One word of a section's name, or one that may stand for it, in one spelling.
fn called_as(word: &str) -> String {
    let word = word.to_lowercase();
    let some = [&word, word.strip_suffix("es").unwrap_or(&word), word.strip_suffix('s').unwrap_or(&word)];
    let found = some.iter().find_map(|word| SECTION_WORDS.iter().find(|family| family.contains(word)));
    found.map_or_else(|| word.clone(), |family| family[0].to_owned())
}

/// "Second drop", "Drop 2" and "Drop" are all a drop; "CH1" is a chorus and "Breakdown" a break.
fn base(section: &str) -> Vec<String> {
    let low = section.to_lowercase();
    let mut said = rx!(r"[^\W\d_]+").words(&low);
    said.retain(|word| ordinal(word).is_none() && roman(word).is_none());
    match said.as_slice() {
        ["in"] => return vec!["intro".into()],
        ["out"] => return vec!["outro".into()],
        _ => {}
    }
    let mut kept: Vec<String> = said.into_iter().map(called_as).collect();
    if kept.is_empty() {
        kept.push(low);
    }
    let known = |word: &String| SECTION_WORDS.iter().any(|family| family.contains(&word.as_str()));
    if kept.iter().any(known) && kept.iter().all(|word| known(word) || FILLS.contains(&word.as_str())) {
        kept.retain(known); // "DROP 2 real"
    }
    if kept == ["pre", "chorus"] {
        kept.pop();
    }
    kept
}

/// The number in a section's name.
fn nth_of(section: &str) -> Option<i64> {
    let low = section.to_lowercase();
    let said = rx!("[a-z0-9]+").words(&low).into_iter().find_map(|word| ordinal(word).or_else(|| roman(word)));
    said.or_else(|| Some(py::digits(rx!(r"\d+").find(section)?.all()).parse().unwrap_or(i64::MAX)))
}

/// How many words from here on name a section, and the sections that fit.
fn section_at(told: &[Word], groups: &[Group]) -> (usize, Vec<usize>) {
    // the same words, or one letter off in a long one
    let same = |a: &str, b: &str| {
        let near_enough = || b.chars().count() > 4 && a.chars().count() > 3 && a.chars().next() == b.chars().next();
        a == b || near_enough() && near(a, b) >= 0.8
    };
    let fits = |name: &[String]| told.len() >= name.len() && told.iter().zip(name).all(|((_, _, a), b)| same(a, b));
    let mut best: Option<&Group> = None;
    for group in groups.iter().filter(|(name, _)| fits(name)) {
        if best.is_none_or(|best| group.0.len() > best.0.len()) {
            best = Some(group);
        }
    }
    if let Some((name, all)) = best {
        return (name.len(), all.clone());
    }
    let word = &told[0].2;
    let in_part = |name: &[String]| name.len() > 1 && word.chars().count() > 2 && name.contains(word);
    let part = groups.iter().filter(|(name, _)| !FILLS.contains(&word.as_str()) && in_part(name));
    (1, part.flat_map(|(_, all)| all.iter().copied()).collect())
}

/// `text.isupper()`.
fn is_upper(text: &str) -> bool {
    text.chars().any(char::is_uppercase) && !text.chars().any(char::is_lowercase)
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
    pub way: i32,
    /// A change (true), a new value (false), or the words do not say.
    pub step: Option<bool>,
    /// The tracks around it.
    about: HashSet<String>,
    pub begin: usize,
    end: usize,
    /// It was corrected: "3 dB, no, make that 2".
    pub gone: bool,
}

pub struct Message<'a> {
    pub song: &'a Song,
    pub asked: String,
    pub text: String,
    words: HashSet<String>,
    pub hits: Vec<Spot>,
    /// Tracks that it names to leave them out.
    pub unwanted: HashSet<String>,
    pub numbers: Vec<Number>,
    /// Where the message names a place.
    pub spots: Vec<Range<usize>>,
    /// And where that place is a section.
    parts: Vec<Range<usize>>,
    pub sections: Vec<Bars>,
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
            parts: Vec::new(),
            sections: Vec::new(),
        };
        it.hits = it.named();
        it.unwanted = song.tracks.iter().filter(|name| it.is_unwanted(name)).cloned().collect();
        it.numbers = it.numbers();
        it.find_sections();
        let bars = rx!(r"(?i)\bbars?\s+\d+|\b\d+\s+bars?\b|\b(?:first|last) bar\b").all(&it.text);
        it.spots.extend(bars.iter().map(Hit::range));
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
                if fits.is_empty() && own.chars().count() > 2 {
                    // "glock", "ukes"
                    let long = own.chars().count() + 2;
                    fits = with(&|held| held.iter().any(|p| p.chars().count() > long && p.starts_with(&own)));
                }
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
                if !both.is_empty() && rx!(r"\A(?:'s)?[ \-_]*\z").has(between) {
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
        let past = self.hits.iter().rfind(|one| one.end <= hit.begin);
        past.is_some_and(|past| also_not().has(&self.text[past.end..hit.begin]) && self.left_out(past))
    }

    /// "just the crackle, everything else muted": the crackle is not.
    pub fn plays_alone(&self, track: &str) -> bool {
        let rest = rx!(
            r"(?i)\b(?:every(?:thing|one|body) else|all else|(?:all )?the rest|(?:all )?(?:the )?others?|no(?:thing|body| one) else|every other)\b"
        );
        if !rest.has(&self.text) {
            return false;
        }
        let just = rx!(
            r"(?i)(?<!mute )(?<!cut )(?<!lose )(?<!kill )(?<!drop )\b(?:just|only|nothing but)\s+(?:the\s+|my\s+)?$"
        );
        let (mut alone, mut past) = (false, 0);
        for hit in &self.hits {
            // "just the kick, the clap and the bass"
            let front = self.text.get(past..hit.begin).unwrap_or("");
            alone = just.has(front) || alone && also_not().has(front);
            if alone && hit.names == [track] {
                return true;
            }
            past = hit.end;
        }
        false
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
                value: m.name("value").and_then(py::float).unwrap_or(0.0) * times,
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
        if side != "center" && other_side().has(&self.text) {
            return Ok(()); // "the choir on the opposite side", "40 right, no, left"
        }
        let fits: Vec<&Number> = self
            .numbers
            .iter()
            .filter(|n| units("pan").contains(&n.unit.as_str()) && Some(n.value) == size && !n.gone)
            .collect();
        let own: Vec<&Number> = fits.iter().filter(|n| n.about.contains(track)).copied().collect();
        let mut near = BTreeSet::new();
        // "10 left in the intro, 10 right in the drop"
        let once = self.hits.iter().filter(|hit| hit.names.iter().any(|name| name == track)).count() < 2;
        for n in if once || own.is_empty() { fits } else { own } {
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

    /// The sections that the message names, also in short: "ch2" and "the second chorus" for "CH2". Of two drops it has to
    /// say which, else none of them is meant.
    fn find_sections(&mut self) {
        let all = &self.song.sections;
        let mut groups: Vec<Group> = Vec::new();
        for (n, (name, _)) in all.iter().enumerate() {
            let base = base(name);
            match groups.iter_mut().find(|(known, _)| *known == base) {
                Some((_, held)) => held.push(n),
                None => groups.push((base, vec![n])),
            }
        }
        let found = rx!(r"[^\W\d_]+|\d+").all(&self.text);
        let said: Vec<Word> = found.iter().map(|m| (m.start(), m.end(), called_as(m.all()))).collect();
        let (mut out, mut spots, mut parts, mut i) = (Vec::new(), Vec::new(), Vec::new(), 0);
        while i < said.len() {
            let (long, names) = section_at(&said[i..], &groups);
            if !names.is_empty() && self.is_a_place(&said, i, long) {
                let (begin, end) = (said[i].0, said[i + long - 1].1);
                let picked = self.picked(&said, i, (begin, end), &names);
                // "the solo guitar", where a section is a solo
                let named = self.hits.iter().any(|hit| hit.begin <= begin && begin < hit.end);
                if !picked.is_empty() {
                    parts.push(begin..end);
                    if !named {
                        spots.push(begin..end);
                    }
                }
                out.extend(picked.into_iter().map(|n| all[n].1));
            }
            i += long;
        }
        self.sections = words::once(out);
        (self.spots, self.parts) = (spots, parts);
    }

    /// Of the sections that a name fits, those that are meant.
    fn picked(&self, said: &[Word], i: usize, (begin, end): (usize, usize), names: &[usize]) -> Vec<usize> {
        let name_of = |n: usize| self.song.sections[n].0.as_str();
        let front: Vec<&str> = said[i.saturating_sub(2)..i].iter().map(|(_, _, word)| word.as_str()).collect();
        let after = rx!(r"(?i)\A\s*(\d+|ii|iii|iv)\b(?!\s*(?:db|%|hz|k|bars?|bpm|percent))").find(&self.text[end..]);
        let behind = || {
            let digits = after.as_ref()?.at(1).to_lowercase();
            Some(roman(&digits).unwrap_or_else(|| py::digits(&digits).parse().unwrap_or(i64::MAX)))
        };
        let nth = front.iter().rev().find_map(|word| ordinal(word)).or_else(behind);
        let word = self.text[begin..end].to_lowercase();
        let mut exact = names.to_vec();
        if names.len() > 1 {
            exact.retain(|n| [&word, &said[i].2].contains(&&name_of(*n).to_lowercase()));
        }
        if let Some(nth) = nth {
            let numbered: Vec<usize> = names.iter().copied().filter(|n| nth_of(name_of(*n)) == Some(nth)).collect();
            let at = if nth > 0 { nth - 1 } else { names.len() as i64 + nth };
            if !numbered.is_empty() {
                exact = numbered;
            } else if let Some(one) = usize::try_from(at).ok().and_then(|at| names.get(at)).filter(|_| nth != 0) {
                exact = vec![*one];
            }
        }
        let every = front.iter().any(|word| ["both", "all", "each", "every"].contains(word))
            || nth.is_none() && rx!("[^s]s$").has(&word) && said[i].2 != word;
        let how_many = names.len();
        let all_of = || {
            Rx::new(format!(r"(?i)\b(?:both|every|each|all (?:of (?:them|those)|two|three|four|{how_many}))\b"))
                .has(&self.text)
        };
        if every || nth.is_none() && exact.is_empty() && all_of() { names.to_vec() } else { exact }
    }

    /// "Drop the hats" is no drop, and "a bit" no section A.
    fn is_a_place(&self, said: &[Word], i: usize, long: usize) -> bool {
        let (begin, end, word) = (said[i].0, said[i + long - 1].1, said[i].2.as_str());
        let before = if i > 0 { said[i - 1].2.as_str() } else { "" };
        let (raw, rest) = (&self.text[begin..end], &self.text[end..]);
        let one = word.chars().count() == 1;
        if one || ["in", "out", "end", "rest", "turn", "close", "count"].contains(&word) {
            let part = if one { rx!(r"(?i)\A\s*(?:section|part)\b") } else { rx!(r"(?i)\A\s*(?:section|part|bit)\b") };
            return part.has(rest)
                || !one && raw.starts_with(char::is_uppercase) && rest.starts_with(':')
                || BEFORE_A_SECTION.contains(&before) && (!one || is_upper(raw))
                || ["part", "section"].contains(&before)
                || is_upper(raw) && word != "a";
        }
        if VERBS.contains(&word) && long == 1 {
            let after = rx!(r"(?i)\A\s*(?:\d+\b(?!\s*(?:db|%|hz|k|bars?))|(?:time|section|part|bit)\b)");
            return after.has(rest)
                || is_upper(raw) && !is_upper(&self.text)
                || BEFORE_A_SECTION.contains(&before)
                || said[i.saturating_sub(2)..i].iter().any(|(_, _, word)| ordinal(word).is_some())
                || rx!(r"\A\s*(?:[:!,]|\.\.)").has(rest);
        }
        true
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
            r"(?i)\b(?:(?P<of>first|last|begin\w*|start\w*|end|ending|opening)|ends|ended|until|till?|from|onwards?|before|after|rest|whole|up to|entire|throughout|then on)\b"
        );
        if ends.all(&self.text).iter().any(|m| m.name("of").is_none() || !self.of_a_section(m.end())) {
            edges.extend([1, all + 1]);
        }
        if !counted {
            return edges;
        }
        let counts = self.counts();
        let more: Vec<i64> =
            edges.iter().flat_map(|edge| counts.iter().flat_map(move |k| [edge - k, edge + k])).collect();
        edges.extend(more);
        edges
    }

    /// "the first 8 bars of drop 1" and "the first chorus" say nothing about where the song begins.
    fn of_a_section(&self, at: usize) -> bool {
        let between = rx!(r"(?i)\A(?:\s|\d+|half|bars?|few|of|in|the)*\z");
        let part = self.parts.iter().find(|part| part.start >= at);
        part.is_some_and(|part| between.has(&self.text[at..part.start]))
    }

    /// These bars lie between two sections that the message names, and it names nothing there.
    fn between(&self, first: i64, last: i64) -> bool {
        let joined = rx!(
            r"(?i)\b(?:until|till?|between|after|before|from(?!\s*-?\d)|onwards?|up to|through\w*|rest|then on|leading|into|starts?|ends?|gap|middle)\b"
        );
        let whole = self.numbers.iter().map(|n| n.value).filter(|value| value.fract() == 0.0 && *value < 10_000.0);
        let said: HashSet<i64> = whole.flat_map(|value| [value as i64, value as i64 + 1]).collect();
        self.sections.iter().any(|(_, b)| b + 1 == first)
            && self.sections.iter().any(|(a, _)| *a == last + 1)
            && !self.sections.contains(&(first, last))
            && !said.contains(&first)
            && !said.contains(&(last + 1))
            && !joined.has(&self.text)
    }

    /// How many bars the message speaks of: "the last 4 bars", "half of the drop", "from its ninth bar on".
    fn counts(&self) -> HashSet<i64> {
        let count = rx!(r"(?i)(?:first|last|final|next|opening|previous|other|another)\s*$");
        let of_bars = |n: &&Number| n.unit == "bars" || (n.unit.is_empty() && count.has(&self.text[..n.begin]));
        let mut counts: HashSet<i64> = self
            .numbers
            .iter()
            .filter(|n| n.value.fract() == 0.0 && n.value <= 128.0 && of_bars(n))
            .map(|n| n.value as i64)
            .collect();
        if rx!(r"(?i)\b(?:first|last|final|single) bar\b|\b1 bar\b|\bbar (?:before|after)\b").has(&self.text) {
            counts.insert(1);
        }
        for (word, share) in [("half", 2), ("halves", 2), ("halfway", 2), ("third", 3), ("quarter", 4)] {
            if self.words.contains(word) {
                for (a, b) in self.sections.iter().copied().chain([(1, self.song.bars)]) {
                    counts.extend((1..share).map(|k| (k * (b - a + 1)).div_euclid(share)));
                }
            }
        }
        static NTH: LazyLock<Rx> = LazyLock::new(|| {
            let nth = NTH_BAR.join("|");
            Rx::new(format!(r"(?i)\b({nth})(?:\s+(?:and|to|through)\s+(?:{nth}))?\s+bars?\b"))
        });
        for m in NTH.all(&self.text) {
            for word in rx!("[a-z]+").words(&m.all().to_lowercase()) {
                let at = NTH_BAR.iter().position(|one| *one == word).map(|n| n as i64 + 2);
                counts.extend(at.into_iter().flat_map(|n| [n, n - 1]));
            }
        }
        counts
    }

    /// `beside`: places of the same answer that this one can lean on: "in the new spot", "for the next 4 bars".
    pub fn bars(&self, (first, last): Bars, beside: &[Bars]) -> Result<(), No> {
        let all = self.song.bars;
        if !(1 <= first && first <= last && last <= all) {
            return unclear(format!("bars {first} to {last} are no stretch of this song: it has {all} bars"));
        }
        if self.between(first, last) {
            return unclear(format!("the message doesn't say bars {first} to {last}"));
        }
        let mut edges = self.edges(true);
        let there = |edges: &HashSet<i64>| edges.contains(&first) && edges.contains(&(last + 1));
        if (first, last) == (1, all) || beside.contains(&(first, last)) || there(&edges) {
            return Ok(());
        }
        let further = rx!(
            r"(?i)\b(?:next|then|after|following|new|cop(?:y|ies|ied)|it|its|them|those|there|that|rest|paste\w*|spot|until|ahead)\b"
        );
        if !beside.is_empty() && further.has(&self.text) {
            let counts = self.counts();
            for edge in beside.iter().flat_map(|(a, b)| [*a, b + 1]) {
                edges.insert(edge);
                edges.extend(counts.iter().flat_map(|n| [edge - n, edge + n]));
            }
            if there(&edges) {
                return Ok(());
            }
        }
        unclear(format!("the message doesn't say bars {first} to {last}"))
    }

    pub fn goal(&self, bar: i64) -> Result<(), No> {
        let counted = words::any(&self.words, &["before", "after", "later", "earlier"]);
        if bar < 1 || !self.edges(counted).contains(&bar) {
            return unclear(format!("the message doesn't say bar {bar}"));
        }
        Ok(())
    }

    /// Where the parts begin that a rule cuts the message into, and the end of the last one.
    fn cuts(&self, rule: &Rx, but_for: &[Range<usize>]) -> Vec<(usize, usize)> {
        let inside = |end: &usize| but_for.iter().any(|spot| spot.start < *end && *end < spot.end);
        let ends: Vec<usize> = rule.all(&self.text).iter().map(Hit::end).filter(|end| !inside(end)).collect();
        let begins = [0].into_iter().chain(ends.iter().copied());
        begins.zip(ends.iter().copied().chain([self.text.len()])).collect()
    }

    /// The words that say what happens to a track: its own clause, else its sentence, else the message.
    pub fn clause_of(&self, track: &str) -> String {
        for rule in [words::split(), rx!(r"[.!?;](?!\d)")] {
            let its = |hit: &&Spot| hit.names.iter().any(|name| name == track);
            let holds = |a: usize, b: usize| self.hits.iter().filter(its).any(|hit| a <= hit.begin && hit.begin < b);
            let found: Vec<&str> = self
                .cuts(rule, &[])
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
        let first = self.spots.iter().map(|spot| spot.start).min().unwrap_or(self.text.len());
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
        let clause = self.cuts(words::split(), &self.spots).into_iter().find(|(a, b)| a <= at && at < b);
        let Some((begin, end)) = clause else { return false };
        let until = if end == self.text.len() { end + 1 } else { end };
        let clause = &self.text[begin..end];
        !whole_song().has(clause)
            && (self.spots.iter().any(|spot| begin <= spot.start && spot.start < until)
                || (!self.spots.is_empty() && there().has(clause)))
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
