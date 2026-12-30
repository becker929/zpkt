//! Playing, and nothing else: "play from bar 1", "loop 9 to 16", "let me hear the drop".
//!
//! It is no edit. No model is asked, nothing leaves this machine, and the song stays as it is.
//!
//! A message is taken for this only if every word of it is about playing or a place. "Loop bars 1 to 8 four times" is an edit.

use zpkt_words::rx::{Rx, escaped};
use zpkt_words::{Row, py, rx};

use crate::{checks, words};

/// Bars that play from a place, where the message gives no end (the page's wide part).
pub const LONG: i64 = 32;
/// Bars that go round at most: a phone has to hold them.
pub const MOST: i64 = 64;

fn starts() -> &'static Rx {
    rx!(concat!(
        r"(?i)\b(?:play(?:back|er)?|hear|listen|loop|jump|skip|go(?: back)? to|take me",
        r"|start(?: playing| the song| it)?(?: again)? (?:at|from|in)|focus)\b"
    ))
}

fn place() -> &'static Rx {
    rx!(concat!(
        r"(?i)\b(?:bars?\s*)?(?P<a>\d+)(?:\s*(?:-|\x{2013}|to|through|until|and)\s*(?:bars?\s*)?(?P<b>\d+))?(?!\w|%|\.\d)",
        r"|\bfirst\s+(?P<many>\d+|two|three|four|five|six|seven|eight|sixteen)?\s*bars?\b|\bthe\s+(?:very\s+)?(?P<top>beginning|start|top)\b"
    ))
}

/// What such a message may say besides.
const ELSE: &str = "please can could would you we i id i'd want would like need to let let's lets me us just only now ok okay so then and again back \
    once more a an the this that it its there here for from at in on of with over around round bar bars until end song whole entire \
    full track everything all mix part section loop looped looping playing playback play player hear listen go give show start \
    starting focus jump skip take";

/// Is it a word that a message about playing has anyway?
pub fn is_usual(word: &str) -> bool {
    ELSE.split_whitespace().any(|own| own == word)
}

/// A number of a message. One that no song has so many bars for is the largest there is.
fn number(digits: &str) -> i64 {
    py::digits(digits).parse().unwrap_or(i64::MAX)
}

/// The first bar and the last one to play. No last one: it plays on from there. None: the message wants something else.
pub fn wanted(message: &str, song: &Row) -> Option<(i64, Option<i64>)> {
    let text = message.replace('\u{2019}', "'");
    if !starts().has(&text) {
        return None;
    }
    let places = words::places_of(message, song);
    let (mut rest, found) = (place().sub(&text, |_| " ".into()), place().all(&text));
    if let ([(name, _)], []) = (places.as_slice(), found.as_slice()) {
        // "play the drop"
        let own = name.split_whitespace().map(escaped).collect::<Vec<_>>().join("|");
        rest = Rx::new(format!(r"\b(?:{own})\b")).sub(&checks::section().sub(&rest, |_| " ".into()), |_| " ".into());
    }
    if rx!(r"[\w']+").words(&rest.to_lowercase()).into_iter().any(|word| !is_usual(word)) || found.len() > 1 {
        return None;
    }
    let Some(one) = found.first() else {
        if let Some((_, (first, last))) = places.first() {
            return Some((*first, (!rx!(r"(?i)\bfrom\b").has(&text)).then_some(*last)));
        }
        let whole = rx!(r"(?i)\b(?:song|everything|mix|track|all)\b").has(&text)
            && rx!(r"(?i)\bplay|\bhear|\blisten").has(&text);
        return whole.then_some((1, None));
    };
    if one.name("top").is_some() {
        return Some((1, None));
    }
    let Some(a) = one.name("a") else {
        let many = one.name("many").unwrap_or("1").to_lowercase();
        let known = if many == "sixteen" { Some(16) } else { checks::count(&many) };
        return Some((1, Some(known.unwrap_or_else(|| number(&many)))));
    };
    let (first, last) = (number(a), one.name("b").map_or(0, number));
    if last == 0 && rx!(r"(?i)\bloop|\bfocus|\bonly\b|\bjust\b").has(&text) {
        return Some((first, Some(first).filter(|first| *first != 0)));
    }
    Some((first, Some(last).filter(|last| *last != 0)))
}
