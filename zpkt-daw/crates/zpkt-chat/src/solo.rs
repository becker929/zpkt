//! Tracks alone, to listen to: "solo each track on a key of its own".
//!
//! It is no edit, and the song stays as it is. No model is asked, and nothing leaves this machine. Each track of the message that
//! sounds in the bars that the person hears gets a key of its own, as many as there are.
//!
//! What plays is a track as it leaves its own fader, before the bus that it goes into.

use std::collections::HashSet;

use serde_json::Value;
use zpkt_base::project::{get, text, truthy};
use zpkt_words::message::Message;
use zpkt_words::rx::Rx;
use zpkt_words::{Row, rx};

use crate::ears::{self, pairs};
use crate::words::{self, tracks};
use crate::{checks, play};

pub type Place = (i64, i64);

/// Does the person want to hear them one after another?
pub fn in_order(message: &str) -> bool {
    rx!(
        r"(?i)\b(?:(?:one|1) (?:at a time|by (?:one|1)|after (?:another|the other))|in (?:order|sequence|turn|a row)|(?:the|their) order)\b"
    )
    .has(message)
}

/// Does this message only want to hear tracks alone? "Instead of solo, use mutes" does too: nobody wants these in the song.
pub fn wanted(message: &str, song: &Row) -> bool {
    let bare = checks::without_names(&checks::song_of(song), message, false);
    // a part of the song or of a player
    let a_solo = rx!(concat!(
        r"(?i)\b(?:in|into|during|before|after|until|through|over|for|of|from)\s+(?:the|my|his|her|their|that|this|a)\s+(?:\w+\s+)?solo\b",
        r"|\b(?:a|an)\s+(?:\w+\s+)?solo\b|\bsolo(?:\s+(?:section|part|is|starts|begins|ends|has|needs|sounds)\b|\s*(?:bars?\s*)?\d)"
    ));
    let alone = rx!(concat!(
        r"(?i)\b(?:hear|listen(?:ing)? to|play|give me|show me)\b[^.;!?]*\b(?:alone|by (?:itself|themselves)|on (?:its|their) own|isolated",
        r"|in isolation|separately|(?:one|1) (?:at a time|by (?:one|1)|after (?:another|the other)))\b"
    ));
    // what else would change the song
    let changes = rx!(concat!(
        r"(?i)\d\s*(?:db|%|hz|khz|ms)\b|\b(?:up|down|louder|quieter|softer|pan(?:ned)?|copy|move|cut|fade|boost|add|delete|replace|repeat|eq|compress|drive",
        r"|clip|loop|turn|remove|raise|lower|bring|swap)\b"
    ));
    let names_some = !named(message, song).0.is_empty();
    let usual = || rx!(r"[a-z']+").words(&bare.to_lowercase()).into_iter().all(play::is_usual);
    let only = rx!(r"(?i)\b(?:play|hear|listen to)\b").has(&bare) && names_some && !rx!(r"\d").has(&bare) && usual(); // "play the hats"
    let solo = rx!(r"(?i)\bsolo(?:s|ed|ing|'?d)?\b").has(&bare) && !a_solo.has(&bare);
    if !(solo || only || alone.has(&bare)) || changes.has(&bare) {
        return false;
    }
    !(rx!(r"(?i)\b(?:un)?mut(?:e|es|ed|ing)\b").has(&bare) && names_some)
}

/// The tracks that the message names, and those that it leaves out.
fn named(message: &str, song: &Row) -> (Vec<String>, HashSet<String>) {
    let its = checks::song_of(song);
    let said = Message::new(&its, message);
    let known = |name: &String| {
        tracks(song).iter().any(|t| text(t, "name") == name && !matches!(text(t, "kind"), "return" | "main"))
    };
    let mut out: Vec<String> = Vec::new();
    for name in said.hits.iter().flat_map(|hit| &hit.names).filter(|name| known(name)) {
        if !out.contains(name) && !said.unwanted.contains(name) {
            out.push(name.clone());
        }
    }
    (out, said.unwanted)
}

/// The song with the muted tracks on that the message wants alone, and their names. Who solos a muted track wants to hear it.
/// `last`: the tracks of the message before, for "solo it".
pub fn with_muted(message: &str, song: &Row, last: &[String]) -> (Row, Vec<String>) {
    let (mut wants, _) = named(message, song);
    if wants.is_empty() && rx!(r"(?i)\b(?:it|this|that|these|those|them)\b").has(message) {
        wants = last.to_vec();
    }
    let (mut song, mut muted) = (song.clone(), Vec::new());
    for track in song.get_mut("tracks").and_then(Value::as_array_mut).into_iter().flatten() {
        let name = text(track, "name").to_owned();
        let is_muted = rx!(r"(?i)\bmuted\b").has(text(track, "hush")) && !name.contains(';');
        if wants.contains(&name) && is_muted && truthy(get(track, "plays")) {
            track["heard"] = get(track, "plays").clone();
            track["hush"] = "".into();
            muted.push(name);
        }
    }
    (song, muted)
}

/// A message that wants an edit and then to listen: "unmute and solo the kick", "mute the hats and unsolo", "bring the pad up and loop
/// 9 to 16". The edit is for a model, and zpkt does the other part once it is made. None: it is one thing.
pub fn in_two(message: &str, song: &Row) -> Option<(String, String)> {
    let both = rx!(
        r"(?i)\A(?P<before>.*?)\b(?:(?P<mute>(?:un)?mute)\s*(?:,|and|&|then|\+)+\s*(?:then\s+)?solo|solo\s*(?:,|and|&|\+)+\s*(?P<other>unmute))\s+(?P<what>.+)\z"
    );
    if let Some(m) = both.find(message) {
        let (verb, what) = (m.name("mute").or(m.name("other"))?, m.name("what")?);
        return Some((format!("{}{verb} {what}", m.name("before").unwrap_or_default()), format!("solo {what}")));
    }
    let cut = rx!(
        r"(?i)(?:\s*[,.;]\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)(?=(?:un-?solo|stop solo|solo|loop|play|let me hear)\b)"
    );
    let at = cut.last(message)?;
    let (edit, then) = (message[..at.start()].trim(), message[at.end()..].trim());
    let (some, _) = named(edit, song);
    let then = if rx!(r"(?i)\Asolo(?:ing)?\s+(?:it|them|that|those|this|these)\W*\z").has(then) {
        if some.is_empty() {
            return None;
        }
        format!("solo {}", ears::listed(&some))
    } else {
        then.to_owned()
    };
    let listens = |text: &str| wanted(text, song) || play::wanted(text, song, &play::Now::default()).is_some();
    (edit.contains(' ') && !listens(edit) && listens(&then)).then(|| (edit.to_owned(), then))
}

/// The bars that the message names.
pub fn bars_of(message: &str, song: &Row, most: i64) -> Option<Place> {
    let end = song.get("bars").and_then(Value::as_i64).unwrap_or(1);
    let mut spans = words::places(message);
    spans.extend(words::places_of(message, song).into_iter().map(|(_, bars)| bars));
    let (a, b) = spans.into_iter().find(|(a, b)| 1 <= *a && a <= b && *b <= end)?;
    Some((a, b.min(a + most - 1)))
}

/// The tracks to hear, in the song's order, each with its bars, and what to say. A track that the message names plays where it
/// sounds, as long as the others do. `last`: the tracks of the message before, for "solo it".
pub fn tracks_of(message: &str, song: &Row, mut bars: Place, last: &[String]) -> (Vec<(String, Place)>, String) {
    let (mut named, but) = named(message, song);
    if named.is_empty()
        && rx!(r"(?i)\b(?:it|this|that|these|those|them)\b").has(message)
        && !rx!(r"(?i)\b(?:each|every|all)\b").has(message)
    {
        named = last.to_vec();
    }
    let mut every: Vec<String> = Vec::new(); // each name once
    for name in tracks(song).iter().map(|t| text(t, "name")) {
        if !every.iter().any(|own| own == name) {
            every.push(name.to_owned());
        }
    }
    if named.is_empty() {
        let mut out: Vec<(String, Place)> = Vec::new();
        for name in ears::at(song, bars.0, bars.1) {
            if !but.contains(&name) && !out.iter().any(|(own, _)| *own == name) {
                out.push((name, bars));
            }
        }
        return (out, String::new());
    }
    let row = |name: &str| tracks(song).iter().rfind(|t| text(t, "name") == name).unwrap_or(&Value::Null);
    let heard = |name: &str| pairs(get(row(name), "heard"));
    let some: Vec<String> = every.into_iter().filter(|name| named.contains(name)).collect();
    let (long, end) = (bars.1 - bars.0, song.get("bars").and_then(Value::as_i64).unwrap_or(1));
    let sounds = |name: &str, (first, last): Place| ears::within(get(row(name), "heard"), first, last);
    let here: Vec<&String> = some.iter().filter(|name| sounds(name, bars)).collect();
    let others = some.iter().filter(|name| !here.contains(name) && truthy(get(row(name), "heard")));
    let mut away: Vec<(&String, Place)> = others.map(|name| (name, place_of(&heard(name), long, end))).collect();
    let silent: Vec<String> = some
        .iter()
        .filter(|name| !truthy(get(row(name), "heard")))
        .map(|name| format!("{name}: {}", text(row(name), "hush")))
        .collect();
    let mut said = if silent.is_empty() { String::new() } else { format!("Not heard. {}.", silent.join("; ")) };
    if !away.is_empty() && here.is_empty() {
        // all of them where the longest of them is, and else each in its own place
        let longest = |name: &str| heard(name).iter().map(|(a, b)| b - a).max().unwrap_or(0);
        let most = away.iter().map(|(name, _)| longest(name)).max().unwrap_or(0);
        bars = away.iter().find(|(name, _)| longest(name) == most).map_or(bars, |(_, place)| *place);
        for (name, place) in &mut away {
            if sounds(name, bars) {
                *place = bars;
            }
        }
        let verb = if some.len() == 1 { "doesn't" } else { "don't" };
        let who = ears::some(&away.iter().map(|(name, _)| name).collect::<Vec<_>>());
        said = format!("{who} {verb} sound in the bars that you hear, so this plays from bar {}. {said}", bars.0);
    }
    let there: Vec<String> = away
        .iter()
        .filter(|(_, place)| *place != bars)
        .map(|(name, place)| format!("{name} plays from bar {}", place.0))
        .collect();
    if !there.is_empty() {
        said = format!("{} {}.", said.trim(), ears::listed(&there));
    }
    let place = |name: &String| {
        if here.contains(&name) {
            Some(bars)
        } else {
            away.iter().find(|(own, _)| *own == name).map(|(_, place)| *place)
        }
    };
    (some.iter().filter_map(|name| Some((name.clone(), place(name)?))).collect(), said.trim().to_owned())
}

/// As many bars as the others have, where this track is heard the longest.
fn place_of(heard: &[Place], long: i64, end: i64) -> Place {
    let most = heard.iter().map(|(a, b)| b - a).max().unwrap_or(0);
    let begins = heard.iter().find(|(a, b)| b - a == most).map_or(1, |(a, _)| *a);
    let first = begins.min(end - long).max(1);
    (first, first + long)
}

/// `NAME: FILE.wav`, as `zpkt daw render --track` says it.
pub fn file_line() -> &'static Rx {
    rx!(r": (?P<file>[^:]+\.wav)$")
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn a_message_that_wants_two_things() {
        let track = |name: &str| json!({"name": name, "kind": "audio", "heard": [[1, 24]], "plays": [[1, 24]], "hush": "", "on": true});
        let song = json!({"bars": 24, "tracks": [track("Old kick"), track("Clap"), track("Hats"), track("Pad")]});
        let song = song.as_object().unwrap();
        for (message, edit, then) in [
            ("Unmute and solo old kick and clap", "Unmute old kick and clap", "solo old kick and clap"),
            ("solo and unmute the pad", "unmute the pad", "solo the pad"),
            ("unmute the pad and solo it", "unmute the pad", "solo Pad"),
            ("Mute the hats and unsolo", "Mute the hats", "unsolo"),
            ("bring the pad up 2 dB and loop 9 to 16", "bring the pad up 2 dB", "loop 9 to 16"),
            ("mute the hats, then play from bar 9", "mute the hats", "play from bar 9"),
        ] {
            assert_eq!(in_two(message, song), Some((edit.to_owned(), then.to_owned())), "{message}");
        }
        for message in [
            "solo the kick",
            "unmute the pad",
            "mute the hats and the pad",
            "loop 9 to 16",
            "play the kick and solo the hats",
            "make the pad play from bar 9",
            "unmute the pad and bring it up 2 dB",
            "copy bars 1 to 8 and loop them four times",
        ] {
            assert_eq!(in_two(message, song), None, "{message}");
        }
    }
}
