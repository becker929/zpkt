//! Who is heard: "which tracks are audible?" is answered from the song on this machine, with names and bars. No model is asked.
//!
//! Only tracks with clips count. A bus is no sound of its own, and a track into a muted bus isn't heard (`crate::ears`).

use std::collections::BTreeSet;

use serde_json::Value;
use zpkt_base::project::{get, text, truthy};
use zpkt_words::rx::{Rx, escaped};
use zpkt_words::{Row, py, rx};

use crate::ears::{self, pairs};
use crate::words::{self, tracks};

type Bars = (i64, i64);

/// What such a question may say besides.
const ELSE: &str = "and so ok okay now but hey please can you tell me show list say name which what what's whats how many who who's are is am i we do does \
    of the my all these those tracks track instruments instrument sounds things channels stems elements parts here there right currently \
    at in on from to through until bar bars moment this song whole entire section part that actually still not";

/// Which of the two a question is about.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Asks {
    Heard,
    Muted,
}

fn muted() -> &'static Rx {
    rx!(r"(?i)\b(?:muted|silent|inaudible|not audible|not playing|off)\b")
}

/// Is it about the bars that the person hears?
pub fn is_here(message: &str) -> bool {
    rx!(r"(?i)\b(?:here|there|these bars|this (?:part|section)|(?:that|do|can) i hear)\b").has(message)
}

/// What the message asks, None for another message. `before`: the conversation, for "how many are audible?" and then "which ones?".
pub fn wanted(message: &str, before: &[Row]) -> Option<Asks> {
    let text = message.replace('\u{2019}', "'");
    let again = rx!(
        r"(?i)\A\W*(?:(?:and|so|ok(?:ay)?)\W+)*(?:(?:which|what)(?: (?:ones?|are they|tracks?|are those))?|(?:name|list) them)\W*\z"
    );
    if again.has(&text) {
        let (last, before) = before.split_last()?;
        return py::yes(last, "here").then(|| wanted(&py::said(last, "message"), before))?;
    }
    let asks = rx!(
        r"(?i)\A\W*(?:(?:and|so|ok(?:ay)?|now|but|hey|please|can you|tell me|show me|list|say|name)\W+)*(?:which|what(?:'s|s)?|how many|who(?:'s)?|list|name)\b"
    );
    if !asks.has(&text) {
        return None;
    }
    let heard = rx!(
        r"(?i)\b(?:audible|unmuted|not muted|play|plays|playing|sound|sounds|sounding|hear|hearing|heard|active|on)\b"
    );
    let is_muted = muted().has(&text) && !rx!(r"(?i)\bnot muted\b").has(&text);
    let rest = (if is_muted { muted() } else { heard }).sub(&words::span().sub(&text, |_| " ".into()), |_| " ".into());
    let usual = |word: &str| ELSE.split_whitespace().any(|own| own == word) || rx!(r"\A\d+\z").has(word);
    if !(is_muted || heard.has(&text))
        || rx!(r"[\w']+").words(&rest.to_lowercase()).into_iter().any(|word| !usual(word))
    {
        return None;
    }
    let on = rx!(r"(?i)\bon\b").has(&text) && !rx!(r"(?i)\bon\b\W*(?:$|now|right|here|in\b|at\b)").has(&text);
    if !is_muted && on {
        return None;
    }
    Some(if is_muted { Asks::Muted } else { Asks::Heard })
}

/// The tracks, and the answer. `shut`: they have clips there, but no sound comes through their gate.
pub fn answer(what: Asks, song: &Row, bars: Bars, shut: &[String]) -> (Vec<String>, String) {
    let (first, last) = bars;
    let all: Vec<&Value> = tracks(song).iter().filter(|t| truthy(get(t, "plays"))).collect();
    let whole = song.get("bars").and_then(Value::as_i64).unwrap_or(1);
    let place = if first == last && bars != (1, whole) { format!("in bar {first}") } else { place(song, bars) };
    let names = |some: &[&Value]| some.iter().map(|t| text(t, "name").to_owned()).collect::<Vec<_>>();
    if what == Asks::Muted {
        let some: Vec<&Value> = all.into_iter().filter(|t| !silent(t, first, last).is_empty()).collect();
        if some.is_empty() {
            return (vec![], format!("Nothing with clips is silent {place}."));
        }
        let told: Vec<String> = some.iter().map(|t| format!("{} ({})", text(t, "name"), why(t, first, last))).collect();
        return (names(&some), format!("{} silent {place}, though there are clips: {}.", count(&some), listed(&told)));
    }
    let sounds =
        |t: &&Value| ears::within(get(t, "heard"), first, last) && !shut.iter().any(|name| name == text(t, "name"));
    let some: Vec<&Value> = all.into_iter().filter(sounds).collect();
    let told = |t: &&Value| {
        let its = pairs(get(t, "heard")).into_iter().filter(|(a, b)| *a <= last && first <= *b);
        let its: Vec<Bars> = its.map(|(a, b)| (a.max(first), b.min(last))).collect();
        let own = if its == [bars] { String::new() } else { format!(" ({})", stretches(&its)) };
        format!("{}{own}", text(t, "name"))
    };
    let told: Vec<String> = some.iter().map(told).collect();
    let mut said = match told.as_slice() {
        [] => format!("Nothing is heard {place}."),
        told => format!("{} heard {place}: {}.", count(&some), listed(told)),
    };
    for name in shut {
        said += &format!(" {name} has clips there, but its gate lets nothing through.");
    }
    (names(&some), said)
}

fn place(song: &Row, (first, last): Bars) -> String {
    let whole = song.get("bars").and_then(Value::as_i64).unwrap_or(1);
    if (first, last) == (1, whole) { "in the song".into() } else { format!("in bars {first} to {last}") }
}

/// What the song knows, for a message with such a question and something else: "What is audible? How many tracks have a kick?" A
/// model named the buses too. It is told only what stands in its list of tracks already.
pub fn also_asked(message: &str, song: &Row, bars: Bars) -> String {
    let split = rx!(r"(?<=[?!.;])\s+").sub(message.trim(), |_| "\n\n".into());
    let parts: Vec<&str> = split.split("\n\n").filter(|part| !part.is_empty()).collect();
    if parts.len() < 2 || !parts.iter().any(|part| wanted(part, &[]) == Some(Asks::Heard)) {
        return String::new();
    }
    let names = ears::at(song, bars.0, bars.1);
    let names = if names.is_empty() { "nothing".to_owned() } else { names.join(", ") };
    let place = place(song, bars);
    format!("\n(Heard {place}, without buses and groups, which are no tracks of their own: {names}.)")
}

/// "9 to 12, 20".
fn stretches(some: &[Bars]) -> String {
    let one = |(a, b): &Bars| if a < b { format!("{a} to {b}") } else { a.to_string() };
    some.iter().map(one).collect::<Vec<_>>().join(", ")
}

fn bars_in(spans: &Value, first: i64, last: i64) -> BTreeSet<i64> {
    pairs(spans).into_iter().flat_map(|(a, b)| a.max(first)..=b.min(last)).collect()
}

/// The bars in which it has clips and nobody hears them.
fn silent(track: &Value, first: i64, last: i64) -> BTreeSet<i64> {
    let heard = bars_in(get(track, "heard"), first, last);
    bars_in(get(track, "plays"), first, last).difference(&heard).copied().collect()
}

fn why(track: &Value, first: i64, last: i64) -> String {
    let (hush, silent) = (text(track, "hush"), silent(track, first, last));
    if !hush.is_empty() {
        return hush.strip_prefix("it is ").unwrap_or(hush).to_owned();
    }
    if silent == bars_in(get(track, "plays"), first, last) && first != 1 {
        return "muted there".into();
    }
    let spans: Vec<Bars> = ears::spans(&silent).into_iter().map(|[a, b]| (a, b)).collect();
    format!("muted in {}", stretches(&spans))
}

/// An answer of the model that calls something heard, with what the song knows better behind it. Once it said that a copy is
/// heard, on a bus on which nothing plays.
pub fn put_right(said: &str, song: &Row) -> String {
    let claims = rx!(r"(?i)\b(?:heard|audible|plays?|playing|sounds)\b");
    let doubts = rx!(
        r"(?i)\b(?:not|no|nothing|nobody|never|muted|silent|off|if|once|until|would|will|could|can|may|where|when)\b|n't\b"
    );
    let mut wrong: Vec<(&str, String)> = Vec::new();
    for part in words::sentences(said).iter().filter(|part| claims.has(part) && !doubts.has(part)) {
        let bar = |digits: &str| py::digits(digits).parse::<i64>().unwrap_or(i64::MAX);
        let bars: Vec<Bars> = rx!(r"(?i)\bbars?\s+(\d+)\s*(?:-|\x{2013}|to)\s*(\d+)")
            .all(part)
            .iter()
            .map(|m| (bar(m.at(1)), bar(m.at(2))))
            .collect();
        for track in tracks(song) {
            let (name, heard) = (text(track, "name"), get(track, "heard"));
            if matches!(text(track, "kind"), "return" | "main")
                || !Rx::new(format!(r"(?<!\w){}(?!\w)", escaped(name))).has(part)
            {
                continue;
            }
            let better = if !truthy(heard) {
                format!("{name} isn't heard: {}", text(track, "hush"))
            } else if let [(first, last)] = bars[..]
                && !ears::within(heard, first, last)
            {
                format!("{name} is heard in bars {} only", stretches(&pairs(heard)))
            } else {
                continue;
            };
            match wrong.iter_mut().find(|(own, _)| *own == name) {
                Some(own) => own.1 = better,
                None => wrong.push((name, better)),
            }
        }
    }
    if wrong.is_empty() {
        return said.to_owned();
    }
    format!("{said} But {}.", wrong.into_iter().map(|(_, better)| better).collect::<Vec<_>>().join("; "))
}

fn count(some: &[&Value]) -> String {
    format!("{} track{}", some.len(), if some.len() == 1 { " is" } else { "s are" })
}

fn listed(told: &[String]) -> String {
    if told.len() > 1 { crate::order::numbered(told) } else { ears::listed(told) }
}
