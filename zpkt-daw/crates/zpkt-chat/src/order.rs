//! Counting in a list. "Bring up the second, mute the last two": which tracks that means, said by code and not by the model.
//!
//! The chat gives a list: tracks alone, numbered on their keys, or an answer that names some. A person then counts in it. So the
//! words that count become names before anything else reads the message. "This" is the track whose key plays, where one is heard
//! alone.

use std::sync::LazyLock;

use zpkt_words::rx::{Hit, Rx, escaped};
use zpkt_words::{Row, py, rx};

use crate::words::{rows, track_of};
use crate::{Wrong, checks, ears};

const NTHS: [&str; 24] = [
    "first", "1st", "second", "2nd", "third", "3rd", "fourth", "4th", "fifth", "5th", "sixth", "6th", "seventh", "7th",
    "eighth", "8th", "ninth", "9th", "tenth", "10th", "eleventh", "11th", "twelfth", "12th",
];
/// What stands behind such a word where it means a track. "The second drop" and "the last change" mean something else.
const GOES_ON: &str = concat!(
    r"(?=\s*(?:$|[.,;:!?)&]|-\s)|\s+(?:is|isn't|was|are|aren't|were|should|shouldn't|must|can|needs?|sounds?|has|have|plays?|to|and|or|in|at|by|up|down|out",
    r"|off|on|back|too|instead|but|from|louder|quieter|again|with|then|for|only|alone|as|so|because|contains?|goes)\b)"
);

fn nth() -> String {
    format!("(?:{}|last|final)", NTHS.join("|"))
}

/// The place that such a word means. None: it is the last one.
fn place_of(word: &str) -> Option<i64> {
    let word = word.to_lowercase();
    NTHS.iter().position(|own| *own == word).map(|at| at as i64 / 2 + 1)
}

static COUNTED: LazyLock<Rx> = LazyLock::new(|| {
    let nth = nth();
    let so_many = r"(?:\s+(?P<many>[2-8]|two|three|four|five|six|seven|eight)\b)?";
    let list = r"(?:\s+(?:in|of|from|on)\s+(?:your|the|that|my)\s+(?:(?:earlier|last|first|previous)\s+)?(?:sequence|list|order|solos?|options?|row|keys)\b)?";
    let one = r"(?:\s+(?:ones?|tracks?|sounds?|solos?|options?|keys?|layers?))?";
    Rx::new(format!(
        r"(?i)\b(?:the|your|that|my)\s+(?P<nths>{nth}(?:(?:\s*,\s*|\s+)(?:(?:and|or)\s+)?(?:the\s+)?{nth})*){so_many}{one}{list}{GOES_ON}|(?:\b(?:number|option|key|solo)\s*|#)(?P<n>\d{{1,2}})\b{list}{GOES_ON}"
    ))
});

/// The tracks of the list that was given last, in its order. None: there is none, or versions came after it.
pub fn given(turns: &[Row], names: &[String]) -> Vec<String> {
    for turn in turns.iter().rev() {
        if py::yes(turn, "versions") {
            return vec![];
        }
        if py::yes(turn, "listed") {
            return turn["listed"].as_array().into_iter().flatten().map(py::text_of).collect();
        }
        if !py::yes(turn, "edits") {
            let some = mentioned(&py::said(turn, "said"), names);
            if some.len() > 1 {
                return some;
            }
        }
    }
    let mut out: Vec<String> = Vec::new();
    for edit in turns.last().map(|turn| rows(turn, "edits")).unwrap_or_default() {
        if !out.iter().any(|name| name == track_of(&edit)) {
            out.push(track_of(&edit).to_owned());
        }
    }
    out
}

/// This name where it stands by itself.
pub fn by_itself(name: &str) -> Rx {
    Rx::new(format!(r"(?i)(?<!\w){}(?!\w)", escaped(name)))
}

/// The tracks that a text names, in its order. "Pad" isn't named by "Pad 2".
pub fn mentioned(text: &str, names: &[String]) -> Vec<String> {
    let (mut found, mut rest) = (Vec::<(usize, &String)>::new(), text.to_owned());
    let mut longest: Vec<&String> = names.iter().collect();
    longest.sort_by_key(|name| std::cmp::Reverse(name.chars().count()));
    for name in longest {
        for place in by_itself(name).all(&rest.clone()).iter().map(Hit::range) {
            found.push((place.start, name));
            rest.replace_range(place.clone(), &"\0".repeat(place.len()));
        }
    }
    found.sort_by_key(|(at, _)| *at);
    let mut out: Vec<String> = Vec::new();
    for (_, name) in found {
        if !out.contains(name) {
            out.push(name.clone());
        }
    }
    out
}

/// "1 Kick, 2 Hats and 3 Clap".
pub fn numbered(names: &[String]) -> String {
    ears::listed(&names.iter().zip(1..).map(|(name, n)| format!("{n} {name}")).collect::<Vec<_>>())
}

/// The message with names in place of words that count in the list. `alone`: the track that is heard alone now. It is wrong where
/// the list is shorter than that.
pub fn in_names(message: &str, listed: &[String], alone: &str, names: &[String]) -> Result<String, Wrong> {
    let spans = |name: &String| by_itself(name).all(message).iter().map(Hit::range).collect::<Vec<_>>();
    let named: Vec<_> = names.iter().flat_map(spans).collect();
    let long = listed.len() as i64;
    let one = |m: &Hit| -> Result<String, Wrong> {
        if named.iter().any(|own| own.start < m.end() && m.start() < own.end) {
            return Ok(m.all().to_owned());
        }
        let mut places: Vec<i64> = match m.name("n") {
            Some(n) => vec![py::digits(n).parse().unwrap_or(0)],
            None => {
                let nths = Rx::new(format!("(?i){}", nth()));
                let words = nths.words(m.name("nths").unwrap_or_default());
                let mut places: Vec<i64> = words.iter().map(|word| place_of(word).unwrap_or(long)).collect();
                if let Some(many) = m.name("many") {
                    let many = checks::count(many).unwrap_or_else(|| py::digits(many).parse().unwrap_or(1));
                    let last = places.pop().unwrap_or(long);
                    let first =
                        if words.last().is_some_and(|word| place_of(word).is_some()) { last } else { long - many + 1 };
                    places.extend(first..first + many);
                }
                places
            }
        };
        if places.iter().any(|place| !(1..=long).contains(place)) {
            return Err(Wrong::new(format!("That list has {long}: {}", numbered(listed))));
        }
        let mut seen: Vec<i64> = Vec::new();
        places.retain(|place| {
            let new = !seen.contains(place);
            seen.push(*place);
            new
        });
        Ok(ears::listed(&places.iter().map(|place| &listed[*place as usize - 1]).collect::<Vec<_>>()))
    };
    let mut message = message.to_owned();
    let takes_back = rx!(r"(?i)\b(?:undo|take (?:it |that )?back|revert|versions?|bars?|time)\b");
    if long > 1 && !takes_back.has(&message) {
        message = COUNTED.try_sub(&message, one)?;
    }
    if !alone.is_empty() {
        let this = rx!(format!(r"(?i)\b(?:this|that|it)(?:\s+(?:one|track|sound|solo|key))?{GOES_ON}"));
        let it = this.find(&message).map(|it| it.range());
        if let Some(it) = it.filter(|it| mentioned(&message[..it.start], names).is_empty()) {
            message.replace_range(it, alone);
        }
    }
    Ok(message)
}
