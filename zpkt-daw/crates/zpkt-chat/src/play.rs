//! Playing, and nothing else: "play from bar 1", "loop 9 to 16", "let me hear the drop", "extend the loop to 32 bars".
//!
//! It is no edit. No model is asked, nothing leaves this machine, and the song stays as it is.
//!
//! A message is taken for this only if every word of it is about playing or a place. "Loop bars 1 to 8 four times" is an edit.
//!
//! **To hear bars again never changes the song.** On December 29, 2026 "Loop 8 bars starting at 69" went to a model, which can only
//! copy, and so 17 tracks were copied. Since then every way of asking for a loop is read here, in the words that a person types:
//! "thru", a length without a place ("loop 16 bars"), and a loop that is changed ("make it 8 bars longer"). A length counts from
//! where the person listens. What still goes to a model meets [`about_hearing`] on its way back.

use zpkt_words::rx::{Hit, Rx, escaped};
use zpkt_words::{Row, py, rx};

use crate::{checks, words};

/// Bars that play from a place, where the message gives no end (the page's wide part).
pub const LONG: i64 = 32;
/// Bars that go round at most: a phone has to hold them.
pub const MOST: i64 = 64;
/// Bars that go round, where the message only says where they begin.
const SOME: i64 = 8;

/// The first bar and the last one to play. No last one: it plays on from there.
pub type Place = (i64, Option<i64>);

/// What the person hears while they write.
#[derive(Clone, Copy, Debug, Default)]
pub struct Now {
    /// The bars that go round, or the four around the one that plays (`words::listened`).
    pub bars: Option<(i64, i64)>,
    /// The bars that were asked for last, if the message before this one only wanted to hear the song. Then "8 bars longer" is
    /// about that, and "no, what plays is 85 to 87" is a complaint.
    pub asked: Option<Place>,
}

impl Now {
    /// The loop that "it" means: the one that was asked for, or else what plays.
    fn it(&self) -> Option<(i64, i64)> {
        let asked = self.asked.and_then(|(first, last)| Some((first, last?)));
        asked.or(self.bars)
    }

    /// Where so many bars begin, when nobody says where.
    fn begin(&self) -> i64 {
        self.it().map_or(1, |(first, _)| first)
    }
}

const LOOP: &str = r"loop(?:s|ed|ing)?";

fn starts() -> &'static Rx {
    rx!([
        r"(?i)\b(?:play(?:back|er)?|hear|listen|loop|jump|skip|go(?: back)? to|take me",
        r"|start(?: playing| the song| it)?(?: again)? (?:at|from|in)|focus",
        r"|looped|looping|playing|replay|repeat|cycle|region|round and round|on repeat|over and over)\b",
    ]
    .concat())
}

fn looped() -> &'static Rx {
    rx!(format!(
        r"(?i)\b(?:{LOOP}|focus|only|just|repeat|cycle|region|round and round|on repeat|over and over|again and again|playback (?:range|area|section))\b"
    ))
}

fn place() -> &'static Rx {
    rx!(concat!(
        r"(?i)\b(?:bars?\s*)?(?P<a>\d+)(?:\s*(?:-+|\x{2013}|\x{2014}|\.{2,}|to|through|until|and)\s*(?:bars?\s*)?(?P<b>\d+))?(?!\w|%|\.\d)",
        r"|\bfirst\s+(?P<many>\d+|two|three|four|five|six|seven|eight|sixteen)?\s*bars?\b|\bthe\s+(?:very\s+)?(?P<top>beginning|start|top)\b"
    ))
}

/// What such a message may say besides.
const ELSE: &str = "please can could would you we i id i'd want would like need to let let's lets me us just only now ok okay so then and again back \
    once more a an the this that it its there here for from at in on of with over around round bar bars until end song whole entire \
    full track everything all mix part section loop looped looping playing playback play player hear listen go give show start \
    starting focus jump skip take";

/// And what one may say that is about a loop, or about bars that were just asked for.
const OF_A_LOOP: &str = "set update change switch adjust make move shift put extend expand lengthen widen stretch shorten narrow grow keep have \
    region range area selection window point points replay repeat repeating cycle be is as by long longer shorter instead rather actually \
    beginning begin ending ends through onwards onward up forward forwards ahead on should will i'll i'm no not sorry meant mean said asked want wanted \
    try do point first last next previous prior another other these those bars' off out time my your thanks hey yes yeah alright \
    continuously nonstop non stop repeatedly forever gonna going same current new to: between inclusive nice cool great";

/// Is it a word that a message about playing has anyway?
pub fn is_usual(word: &str) -> bool {
    ELSE.split_whitespace().any(|own| own == word)
}

fn is_of_a_loop(word: &str) -> bool {
    is_usual(word) || OF_A_LOOP.split_whitespace().any(|own| own == word)
}

/// A number of a message. One that no song has so many bars for is the largest there is.
fn number(digits: &str) -> i64 {
    py::digits(digits).parse().unwrap_or(i64::MAX)
}

const ONES: [&str; 20] = [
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

/// The message as it is read here: slips of the finger, short forms and numbers in words are put right. "Loop 69 thru 76", "looo",
/// "sixty nine to seventy six". What says how often ("four times") stays as it is, since nothing here has such a word.
pub fn tidied(message: &str) -> String {
    let text = message.replace('\u{2019}', "'");
    let text = rx!(r"(?i)\b(?:lo{3,}p*|lo+pp+|lo{3,}|lop|llop+|looop+|loup|lupe|loope)(?P<end>ed|ing|s)?\b")
        .sub(&text, |m| format!("loop{}", m.name("end").unwrap_or_default()));
    let text = rx!(r"(?i)\bun-?loop\b").sub(&text, |_| "stop looping".into());
    let text = rx!(r"(?i)\b(?:(?:up|through|thru)\s+(?:to|until|till)(?=\s+(?:bars?\s*)?\d)|thru|throu|throught|trough|thorugh|til|till|upto)\b")
        .sub(&text, |_| "to".into());
    let said = rx!({
        let (ones, few, tens) = (ONES[1..].join("|"), ONES[1..10].join("|"), TENS.join("|"));
        format!(r"(?i)\b(?:(?P<ten>{tens})(?:[\s-]+(?P<unit>{few}))?|(?P<one>{ones}))\b")
    });
    let value = |word: Option<&str>, of: &[&str]| {
        word.and_then(|word| of.iter().position(|own| own.eq_ignore_ascii_case(word))).map_or(0, |at| at as i64)
    };
    let digits = |m: &Hit| {
        let ten = m.name("ten").map_or(0, |ten| 10 * (value(Some(ten), &TENS) + 2));
        let some = ten + value(m.name("unit").or(m.name("one")), &ONES);
        // "this one", "one more time"
        if some == 1 { m.all().to_owned() } else { some.to_string() }
    };
    said.sub(&text, digits)
}

/// The first bar and the last one to play. None: the message wants something else.
pub fn wanted(message: &str, song: &Row, now: &Now) -> Option<Place> {
    let end = song.get("bars").and_then(serde_json::Value::as_i64).unwrap_or(1);
    as_ever(message, song).or_else(|| {
        let text = tidied(message);
        let (text, about) = (text.trim(), now.asked.is_some());
        unsoloed(text, now)
            .or_else(|| complaint(text, now))
            .or_else(|| stopped(text, now))
            .or_else(|| of_a_length(text, now, end, about))
            .or_else(|| of_a_loop(text, song, now, end, about))
    })
}

/// Every word that is left is one that such a message has.
fn nothing_else(rest: &str) -> bool {
    rx!(r"[\w']+").words(&rest.to_lowercase()).into_iter().all(is_of_a_loop)
}

/// A place as the message says it: "play from bar 9", "loop 1 to 8", "play the drop".
fn as_ever(message: &str, song: &Row) -> Option<Place> {
    let text = message.replace('\u{2019}', "'");
    if !rx!(concat!(
        r"(?i)\b(?:play(?:back|er)?|hear|listen|loop|jump|skip|go(?: back)? to|take me",
        r"|start(?: playing| the song| it)?(?: again)? (?:at|from|in)|focus)\b"
    ))
    .has(&text)
        || length().has(&text)
    {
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
            && rx!(r"(?i)\bplay|\bhear|\blisten|\bloop").has(&text);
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
        let from = rx!(r"(?i)\b(?:from|at|starting|start|to|until|end)\b").has(&text) && rx!(r"(?i)\bloop").has(&text);
        return if from { None } else { Some((first, Some(first).filter(|first| *first != 0))) };
    }
    Some((first, Some(last).filter(|last| *last != 0)))
}

/// "8 bars", "an 8-bar loop", "the next 16 bars", "4 more bars". Not "the first 8 bars", which says where.
fn length() -> &'static Rx {
    rx!(
        r"(?i)(?<!bar )(?<!bars )(?<![\d.])\b(?:(?P<which>next|last|previous|prior|another|other|following|final)\s+)?(?P<n>\d+)(?P<more>\s+more)?[\s-]*bars?\b(?!\s*(?:\d|louder|quieter))(?<!\bfirst \d bars)(?<!\bfirst \d\d bars)"
    )
}

/// So many bars: from where the message says, or from where the person listens.
fn of_a_length(text: &str, now: &Now, end: i64, about: bool) -> Option<Place> {
    let all = length().all(text);
    let [one] = all.as_slice() else { return None };
    if !(starts().has(text) || about) || rx!(r"(?i)\bfirst\s+\d+\s*bars?\b").has(text) {
        return None;
    }
    let (long, mut rest) = (number(one.name("n").unwrap_or_default()), length().sub(text, |_| " ".into()));
    let from = rx!(r"(?i)\b(?:bars?\s*)?(?P<a>\d+)(?!\w|%|\.\d)").all(&rest);
    if from.len() > 1 || long < 1 {
        return None;
    }
    let from = from.first().map(|m| number(m.name("a").unwrap_or_default()));
    rest = rx!(r"\b\d+\b").sub(&rest, |_| " ".into());
    let by = rx!(r"(?i)\b(?:longer|shorter)\b|\bby\b").has(&rest) || one.name("more").is_some();
    if !nothing_else(&rest) {
        return None;
    }
    if let Some(from) = from {
        // "the last 8 bars until 84" ends there
        let until = rx!(r"(?i)\b(?:until|ending|ends|to|up to)\s+(?:at\s+|on\s+)?(?:bars?\s*)?\d")
            .has(&length().sub(text, |_| " ".into()));
        let first = if until { from.saturating_sub(long - 1).max(1) } else { from };
        return Some((first, Some(first.saturating_add(long - 1))));
    }
    let it = now.it();
    let less = rx!(r"(?i)\b(?:shorten|shorter|narrow)\b").has(&rest);
    let which = one.name("which").unwrap_or_default().to_lowercase();
    if let Some((first, last)) = it {
        if by
            && (less
                || one.name("more").is_some()
                || rx!(r"(?i)\b(?:extend|expand|lengthen|widen|stretch|grow|longer)\b").has(&rest))
        {
            let last = if less { last - long } else { last.saturating_add(long) };
            return Some((first, Some(last.max(first))));
        }
        let moves = rx!(r"(?i)\b(?:move|shift|jump|skip|go)\b").has(&rest);
        let back = rx!(r"(?i)\bback\b").has(&rest);
        match which.as_str() {
            "next" | "following" | "another" | "other" if first == 1 && last == end => {}
            "next" | "following" | "another" | "other" => return Some((last + 1, Some(last.saturating_add(long)))),
            "previous" | "prior" => return Some(((first - long).max(1), Some((first - 1).max(1)))),
            // "move the loop 8 bars on"
            "" if moves && looped().has(text) => {
                let by = if back { -long.min(first - 1) } else { long };
                return Some((first.saturating_add(by), Some(last.saturating_add(by))));
            }
            _ => {}
        }
    }
    if matches!(which.as_str(), "last" | "final") {
        return Some(((end - long + 1).max(1), Some(end)));
    }
    let first = now.begin();
    Some((first, Some(first.saturating_add(long - 1))))
}

/// Every other way to ask for a loop: in the words of a program ("set the playback region to 69 thru 76"), a loop that is changed
/// ("end it at bar 80", "twice as long"), or bars alone right after some were asked for ("no, 69 to 76").
fn of_a_loop(text: &str, song: &Row, now: &Now, end: i64, about: bool) -> Option<Place> {
    if !(starts().has(text) || about) || length().has(text) {
        return None;
    }
    let text = rx!(r"(?i)\bbetween\b").sub(text, |_| "from".into());
    let sections = words::places_of(&text, song);
    let found: Vec<Hit> = place().all(&text);
    let mut rest = place().sub(&text, |_| " ".into());
    if let ([(name, _)], []) = (sections.as_slice(), found.as_slice()) {
        let own = name.split_whitespace().map(escaped).collect::<Vec<_>>().join("|");
        rest =
            Rx::new(format!(r"(?i)\b(?:{own})\b")).sub(&checks::section().sub(&rest, |_| " ".into()), |_| " ".into());
    }
    let bigger = rx!(
        r"(?i)\b(?:(?:twice|double|2 times|2x) (?:as long|the length|the size|it|the loop|that)|double|half (?:as long|the length|the size|of (?:it|that))|halve)\b"
    );
    let much = bigger.find(&rest).map(|m| m.all().to_lowercase());
    rest = bigger.sub(&rest, |_| " ".into());
    rest = rx!(r"(?i)\b(?:round and round|over and over|again and again|on repeat|to the end)\b")
        .sub(&rest, |_| " ".into());
    if !nothing_else(&rest) || found.len() > 1 {
        return None;
    }
    let (it, is_loop) = (now.it(), looped().has(&text));
    if let Some(much) = much {
        let ((first, last), more) = (it.filter(|_| is_loop || about)?, !much.starts_with("hal"));
        let long = last - first + 1;
        return Some((first, Some(first + if more { 2 * long } else { (long / 2).max(1) } - 1)));
    }
    let Some(one) = found.first() else {
        if let Some((_, (first, last))) = sections.first() {
            return Some((*first, Some(*last)));
        }
        // "loop it", "keep looping"
        let placeless = rx!(format!(r"(?i)\b(?:{LOOP}|round and round|on repeat|over and over)\b")).has(&text);
        return it.filter(|_| placeless).map(|(first, last)| (first, Some(last)));
    };
    if one.name("top").is_some() || one.name("a").is_none() {
        let many = one.name("many").map(|many| checks::count(many).unwrap_or_else(|| number(many)));
        let first_bars = one.name("top").is_none();
        return Some((1, first_bars.then(|| many.unwrap_or(1))));
    }
    let first = number(one.name("a").unwrap_or_default());
    if let Some(last) = one.name("b") {
        return Some((first, Some(number(last))));
    }
    let behind = &text[..one.start()];
    let to_the_end = rx!(r"(?i)\b(?:to|until) the end\b").has(&text);
    if to_the_end && is_loop {
        return Some((first, Some(end)));
    }
    if !is_loop && !about {
        return Some((first, None));
    }
    let long = it.map_or(SOME, |(first, last)| last - first + 1);
    // "end the loop at 76", "extend the loop to bar 84"
    let ends = rx!(
        r"(?i)\b(?:end|ending|ends)\b[^\d]*$|\b(?:extend|expand|lengthen|widen|stretch|shorten|narrow|until)\b[^\d]*$"
    )
    .has(behind);
    if let Some((begin, _)) = it.filter(|(begin, _)| ends && first >= *begin) {
        return Some((begin, Some(first)));
    }
    if ends && !rx!(r"(?i)\bbar\s*\d").has(one.all()) {
        // "extend it to 16", which is before it begins: so it says how long
        return it.map(|(begin, _)| (begin, Some(begin.saturating_add(first - 1))));
    }
    // "start the loop at 69"
    if let Some((_, last)) = it.filter(|(_, last)| {
        rx!(r"(?i)\b(?:start|beginning|begin)\s+(?:(?:the|it|this|that|loop|point)\s+)*(?:to|at)\b[^\d]*$").has(behind)
            && first <= *last
            && about
    }) {
        return Some((first, Some(last)));
    }
    if rx!(r"(?i)\b(?:from|at|starting|start|begin|beginning|to)\b[^\d]*$").has(behind) {
        return Some((first, Some(first.saturating_add(if about { long } else { SOME } - 1))));
    }
    Some((first, Some(first)))
}

/// "Stop looping": it plays on from there.
fn stopped(text: &str, now: &Now) -> Option<Place> {
    let stops = rx!(format!(
        r"(?i)\b(?:stop|end|quit|exit|leave|cancel|no more|don't|do not|without)\s+(?:the\s+|this\s+|that\s+|a\s+|any\s+)?{LOOP}\b|\b{LOOP}\s+off\b|\bturn\s+(?:the\s+)?{LOOP}\s+off\b"
    ));
    if !stops.has(text) || !nothing_else(&stops.sub(text, |_| " ".into())) || rx!(r"\d").has(text) {
        return None;
    }
    Some((now.it().map_or(1, |(first, _)| first), None))
}

/// "Unsolo", "back to everything": the bars that are heard, with every track.
fn unsoloed(text: &str, now: &Now) -> Option<Place> {
    let all = rx!(
        r"(?i)\b(?:un-?solo(?:ed)?|(?:stop|end|no more|clear|turn off)\s+(?:the\s+|all\s+)?(?:solos?|soloing)|solos?\s+off|back to (?:everything|all(?: of it| tracks)?|the (?:whole|full) (?:mix|song))|(?:hear|play) (?:everything|all tracks) again)\b"
    );
    if !all.has(text) || !nothing_else(&all.sub(text, |_| " ".into())) {
        return None;
    }
    Some(now.it().map_or((1, None), |(first, last)| (first, Some(last))))
}

/// "No, what plays is 85 thru 87", right after other bars were asked for: those play again.
fn complaint(text: &str, now: &Now) -> Option<Place> {
    let asked = now.asked?;
    let says = rx!(
        r"(?i)\b(?:what(?:'s| is)?\s+(?:plays|playing|looping|heard)(?:\s+is)?|(?:it|this|that)(?:'s| is)?\s+(?:still\s+|now\s+|only\s+)?(?:plays|playing|played|loops|looping|looped)|(?:i'm|i am|i)\s+(?:still\s+|only\s+)?(?:hear|hearing)|you(?:'re| are)?\s+(?:still\s+)?(?:playing|played|looping|looped))\b"
    );
    let found = says.find(text)?;
    let place = words::places(&text[found.end()..]).first().copied();
    let other = place.is_some_and(|(a, b)| (a, Some(b)) != asked);
    (other && !text.trim_end().ends_with('?')).then_some(asked)
}

/// Is this message about hearing the song, though it wasn't read above? Then clips that a model copies for it are only offered.
/// "Loop bars 1 to 8 four times" and "copy the loop to bar 17" say that clips are wanted.
pub fn about_hearing(message: &str) -> bool {
    let text = tidied(message);
    let hears = rx!(format!(
        r"(?i)\b(?:{LOOP}|playback|replay|region|hear|listen(?:ing)?(?: to)?|round and round|on repeat)\b|\A\W*(?:(?:please|ok(?:ay)?|now|so|no|can you|could you|just)\W+)*(?:play|cycle)\b"
    ));
    let copies = rx!(
        r"(?i)\b(?:cop(?:y|ies|ied)|duplicate|paste|times|twice|thrice|until|till|throughout|instead of|(?:the )?(?:whole|entire|rest of the) song|more bars of|every \d+ bars|onto|arrange(?:ment)?)\b|\bto bar \d+\b(?!\s*(?:-|to))|\d\s*x\b"
    );
    hears.has(&text) && !copies.has(&text)
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use super::*;

    fn song() -> Row {
        let own = json!({"bars": 100, "tracks": [{"name": "Kick", "kind": "audio"}, {"name": "Fill loop", "kind": "audio"}], "sections": {"drop": [33, 64]}});
        own.as_object().cloned().unwrap_or_default()
    }

    fn after(message: &str, now: Now) -> Option<Place> {
        let mut song = song();
        if message.contains("drop") {
            let Value::Object(own) = json!({"drop": [33, 64]}) else { unreachable!() };
            song.insert("sections".into(), own.into());
        }
        wanted(message, &song, &now)
    }

    /// The messages of December 29, 2026, 10:39 to 10:55 PM, in their order, and what each one means.
    #[test]
    fn that_night() {
        let at = |first, last| Now { bars: Some((first, last)), asked: None };
        let asked = |first, last| Now { bars: Some((first, last)), asked: Some((first, Some(last))) };
        for (message, now, place) in [
            ("Loop the first 8 bars", at(9, 12), (1, 8)),
            ("Loop bars 1-8", at(9, 12), (1, 8)),
            ("Loop 8 bars", asked(1, 8), (1, 8)),
            ("Loop 8 bars", at(21, 23), (21, 28)),
            ("Loop 8 bars starting at 69", at(5, 8), (69, 76)),
            ("Loop 16 bars", asked(69, 76), (69, 84)),
            ("Loop 16 bars starting at 69", at(77, 79), (69, 84)),
            ("Extend the looo to 32 bars long", asked(69, 84), (69, 100)),
            ("Loop 69 thru 76", at(85, 87), (69, 76)),
            ("Play the track looped from 69 to 76", at(85, 87), (69, 76)),
            ("No what plays is 85 thru 87", Now { bars: Some((85, 87)), asked: Some((69, Some(76))) }, (69, 76)),
            ("Please loop 69 thru 76", at(85, 87), (69, 76)),
            ("Please update the playback region to 69 thru 76", at(85, 87), (69, 76)),
        ] {
            assert_eq!(after(message, now), Some((place.0, Some(place.1))), "{message}");
        }
    }

    #[test]
    fn other_ways_to_ask_for_a_loop() {
        let now = Now { bars: Some((17, 24)), asked: Some((17, Some(24))) };
        let mut wrong = Vec::new();
        for (message, first, last) in [
            ("loop bars 69 through 76", 69, Some(76)),
            ("loop from 69 till 76", 69, Some(76)),
            ("loop from bar 69 up to bar 76", 69, Some(76)),
            ("Loop sixty nine thru seventy six", 69, Some(76)),
            ("loop 69 \u{2014} 76 please", 69, Some(76)),
            ("loop between 69 and 76", 69, Some(76)),
            ("loop between bars 69 and 76", 69, Some(76)),
            ("can you loop bars 69..76 for me", 69, Some(76)),
            ("set the loop to 69-76", 69, Some(76)),
            ("set loop points to 69 and 76", 69, Some(76)),
            ("Change the playback region to bars 69 to 76", 69, Some(76)),
            ("change the play range to 69-76", 69, Some(76)),
            ("move the loop to 69 thru 76", 69, Some(76)),
            ("repeat bars 69 to 76", 69, Some(76)),
            ("play bars 69 to 76 on repeat", 69, Some(76)),
            ("play 69 to 76 over and over", 69, Some(76)),
            ("keep playing 69 to 76", 69, Some(76)),
            ("replay 69 to 76", 69, Some(76)),
            ("I want to hear 69 to 76 looped", 69, Some(76)),
            ("I said loop 69 to 76", 69, Some(76)),
            ("no, 69 to 76", 69, Some(76)),
            ("I meant 69 thru 76", 69, Some(76)),
            ("loop an 8 bar section from 69", 69, Some(76)),
            ("play an 8-bar loop starting on bar 69", 69, Some(76)),
            ("loop eight bars from 69", 69, Some(76)),
            ("loop 69 for 8 bars", 69, Some(76)),
            ("starting at 69 loop 8 bars", 69, Some(76)),
            ("loop the last 8 bars", 93, Some(100)),
            ("loop the next 8 bars", 25, Some(32)),
            ("loop the previous 8 bars", 9, Some(16)),
            ("make the loop 16 bars", 17, Some(32)),
            ("make it 16 bars long", 17, Some(32)),
            ("16 bars please", 17, Some(32)),
            ("now 4 bars", 17, Some(20)),
            ("extend the loop to 16 bars", 17, Some(32)),
            ("extend the loop by 8 bars", 17, Some(32)),
            ("make the loop 8 bars longer", 17, Some(32)),
            ("8 more bars", 17, Some(32)),
            ("extend it to bar 40", 17, Some(40)),
            ("extend the loop until 40", 17, Some(40)),
            ("end the loop at bar 20", 17, Some(20)),
            ("shorten the loop to 4 bars", 17, Some(20)),
            ("shorten the loop by 4 bars", 17, Some(20)),
            ("double the loop", 17, Some(32)),
            ("make the loop twice as long", 17, Some(32)),
            ("halve the loop", 17, Some(20)),
            ("move the loop 8 bars forward", 25, Some(32)),
            ("move the loop back 8 bars", 9, Some(16)),
            ("start the loop at 21", 21, Some(24)),
            ("start the loop at 69", 69, Some(76)),
            ("loop from 69", 69, Some(76)),
            ("loop from 69 to the end", 69, Some(100)),
            ("loop it", 17, Some(24)),
            ("keep looping that", 17, Some(24)),
            ("loop this part again", 17, Some(24)),
            ("loop the drop", 33, Some(64)),
            ("set the loop to the drop", 33, Some(64)),
            ("loop bar 69", 69, Some(69)),
            ("unsolo", 17, Some(24)),
            ("Unsolo please", 17, Some(24)),
            ("stop solo", 17, Some(24)),
            ("back to everything", 17, Some(24)),
            ("stop looping", 17, None),
            ("turn the loop off", 17, None),
            ("loop the whole song", 1, None),
            ("play from 69", 69, None),
            ("play it from bar 69 on", 69, None),
            ("it's still playing 85 to 87", 17, Some(24)),
        ] {
            let found = after(message, now);
            if found != Some((first, last)) {
                wrong.push(format!("{message}: {found:?}"));
            }
        }
        assert!(wrong.is_empty(), "{}", wrong.join("\n"));
    }

    #[test]
    fn what_is_an_edit_stays_one() {
        let now = Now { bars: Some((17, 24)), asked: None };
        for message in [
            "Loop bars 1 to 8 four times",
            "loop bars 1 to 8 4 times",
            "loop the kick in bars 1 to 8",
            "loop the fill loop in bars 1 to 8",
            "copy bars 69 to 76 to bar 77",
            "copy the loop to bar 77",
            "repeat bars 1 to 8 until bar 33",
            "repeat the kick of bars 69 to 76 through the whole song",
            "extend bars 1 to 8 to 16",
            "move bars 69 to 76 to 77",
            "delete bars 9 to 16",
            "keep only bars 69 to 76",
            "mute bars 17 to 24",
            "hats down 2 dB in bars 1 to 8",
            "make bars 1 to 8 louder",
            "drop the last 8 bars",
            "the pad should play from bar 9",
            "play bars 5 to 8 twice",
            "make it 16 bars long",
            "69 to 76",
            "no, 69 to 76",
            "extend the song to 128 bars",
            "it's still playing 85 to 87",
            "repeat that",
            "8 bars louder",
            "delete the loop",
            "loop the kick",
            "which bars loop?",
        ] {
            assert_eq!(after(message, now), None, "{message}");
        }
        for (message, about) in [
            ("Loop bars 1 to 8 four times", false),
            ("copy the loop to bar 77", false),
            ("loop the vocals 69 to 76", true),
            ("go round 69 and then 76 in the loop window thing", true),
            ("play me the bit at 69 through 76 with the claps", true),
            ("set the brace to the playback area 69", true),
            ("the pad should play from bar 9", false),
            ("hats down 2 dB", false),
            ("repeat bars 1 to 8 until bar 33", false),
        ] {
            assert_eq!(about_hearing(message), about, "{message}");
        }
    }
}
