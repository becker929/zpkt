//! Where the edits of `zpkt daw chat` don't fit the message, by zpkt's own checks (`zpkt_words::say_several`). It holds nothing
//! back: the edit is made, the doubt is said beside it, and the person has the sound of before and `undo`.
//!
//! A person says less in a conversation than in one message. So a number, a name or a place is held against the message only
//! where the message has some itself, and what was said before counts too.

use std::collections::{BTreeSet, HashMap, HashSet};

use serde_json::Value;
use zpkt_base::project::{get, text};
use zpkt_words::message::{Message, Number, units, whole_song};
use zpkt_words::orders::Edit;
use zpkt_words::rx::{Rx, escaped};
use zpkt_words::say_several::Song;
use zpkt_words::{No, Row, no, planlog, py, rx};

use crate::ears::pair;
use crate::words::{alike, places, rows, track_of, tracks};

/// "the drop", "second verse", "in chorus 2". Not "drop 2 dB".
pub fn section() -> &'static Rx {
    const NTH: &str = r"(?:first|second|third|fourth|last|final|next|1st|2nd|3rd|4th)";
    const PART: &str = r"(?:pre-?chorus|chorus(?:es)?|verses?|bridge|break(?:down)?s?|drops?|build(?:-?up)?s?|hook|intro|outro|interlude|solo|middle|ending)";
    rx!(format!(
        r"(?i)\b(?:the|my|this|that|each|every|both|{NTH})\s+(?:{NTH}\s+)?{PART}\b|\b(?:in|into|of|during|over|through|for|from|until|before|after)\s+{PART}(?:\s+\d+)?\b"
    ))
}

/// The song as the checks take it, from `words::state`, with the parts that the person named (`chat::Book`).
pub fn song_of(state: &Row) -> Song {
    let of = |fits: &dyn Fn(&str) -> bool| {
        let fit = tracks(state).iter().filter(|t| fits(text(t, "kind")));
        fit.map(|t| text(t, "name").to_owned()).collect::<Vec<_>>()
    };
    let mut all = of(&|kind| !matches!(kind, "return" | "main"));
    all.extend(of(&|kind| kind == "main"));
    let bars = state.get("bars").and_then(Value::as_i64).unwrap_or(1);
    let sections = state.get("sections").and_then(Value::as_object).into_iter().flatten();
    let sections = sections.filter_map(|(name, bars)| Some((name.clone(), pair(bars)?))).collect();
    Song { tracks: all, returns: of(&|kind| kind == "return"), bars, sections, ..Song::default() }
}

/// The message with a # for each letter of a track's name, for a look at its other words: "Loop" may be a track. `main`: also
/// of the words for all of it, such as "the whole song".
pub fn without_names(song: &Song, asked: &str, main: bool) -> String {
    let message = Message::new(song, asked);
    let mut bare = message.text.clone();
    for hit in message.hits.iter().filter(|hit| main || hit.names != ["Main"]) {
        bare.replace_range(hit.begin..hit.end, &"#".repeat(hit.end - hit.begin));
    }
    bare
}

/// What a person wants to hear, and not what to do.
fn wished() -> &'static Rx {
    rx!(concat!(
        r"(?i)\b(?:big(?:ger)?|huge|fuller|fatter|thicker|thinner|warm(?:er|th)?|cold(?:er)?|dark(?:er)?|bright(?:er)?|airy|airier|punch(?:y|ier)?|",
        r"energy|energetic|hype|impact|hit(?:s|ting)? harder|wide(?:r)?|space|spacious|room|breathe|dreamy|dreamier|lush|intimate|tighter|looser|",
        r"cleaner|clearer|muddy|muddiness|busy|empty|emptier|boring|interesting|exciting|tension|build[- ]up more|lift|groove|groovier|vibe|feel(?:s|ing)?|",
        r"stands? out|cut through|sit(?:s)? better|pop(?:s)?|glue|smooth(?:er)?|harsh|better|special|surprise|dramatic|softer|calm(?:er)?)\b"
    ))
}

/// What to do, plainly.
fn does() -> &'static Rx {
    rx!(concat!(
        r"(?i)\b(?:un)?mut(?:e|es|ed|ing)\b|\b(?:kill|remove|delete|solo|copy|paste|fade|pan|panned|swell|hp|lp|high-?pass|low-?pass|shelf|cut (?!through)",
        r"|take .{1,40}\bout|bring .{1,40}\bback)\b"
    ))
}

/// Does the message have a size, such as "2 dB"?
pub fn sized(song: &Song, asked: &str) -> bool {
    has_a_size(&Message::new(song, asked))
}

fn has_a_size(message: &Message) -> bool {
    message.numbers.iter().any(|n| !n.unit.is_empty() || n.way != 0)
}

fn crosses(a: usize, b: usize, from: usize, to: usize) -> bool {
    a < to && from < b
}

/// Does the message say what it should be like, and not what to do? Then there is more than one good answer to it. Only when it
/// is plain: at most one track, no size, no word that says to take something out, and no question.
pub fn vague(song: &Song, asked: &str) -> bool {
    let message = Message::new(song, asked);
    if message.hits.len() > 1 || has_a_size(&message) || does().has(&message.text) {
        return false;
    }
    if rx!(r"(?i)\A\s*(?:what|which|how|why|when|where|who|is|are|does|do|did)\b").has(asked) {
        return false;
    }
    let in_a_name = |a: usize, b: usize| message.hits.iter().any(|hit| crosses(hit.begin, hit.end, a, b));
    wished().all(&message.text).iter().any(|m| !in_a_name(m.start(), m.end()))
}

fn with_sections<'a>(song: &'a Song, asked: &str) -> Message<'a> {
    let mut out = Message::new(song, asked);
    let names: Vec<_> = out.hits.iter().map(|hit| hit.begin..hit.end).collect();
    let found: Vec<_> = section().all(&out.text).iter().map(|m| m.range()).collect();
    for m in found {
        // not where it is part of a track's name
        if !names.iter().chain(&out.spots).any(|own| crosses(own.start, own.end, m.start, m.end)) {
            out.spots.push(m);
        }
    }
    out
}

/// A post hoc model adapter (`zpkt_words::adapters` has those of the small model). "Hats down 2 dB" is 2 dB from now. The quick
/// model once made it 1 dB, because an earlier message had left the hats 1 dB down: it reckoned from the song of before. So
/// where a message has one size, a plain change, and all its level edits go that way, they get that size.
pub fn as_said(song: &Song, asked: &str, edits: &[Edit]) -> Vec<Edit> {
    let message = Message::new(song, asked);
    let sized =
        |n: &&Number| units("level").contains(&n.unit.as_str()) && (!n.unit.is_empty() || n.way != 0) && !n.gone;
    let sizes: Vec<&Number> = message.numbers.iter().filter(sized).collect();
    let is_level = |edit: &Edit| edit.get("do").is_some_and(|does| does == "level");
    let corrects =
        rx!(r"(?i)\b(?:no|not|instead|rather|make (?:that|it)|meant?|only|just|back|again|total|altogether|than)\b");
    let ([size], false, true) = (sizes.as_slice(), corrects.has(&message.text), edits.iter().any(is_level)) else {
        return edits.to_vec();
    };
    let way = f64::from(if size.sign != 0 { size.sign } else { size.way });
    let goes = |edit: &Edit| edit.get("by").and_then(Value::as_f64).is_some_and(|by| by * way > 0.0);
    let plain = size.step != Some(false) && way != 0.0 && size.value != 0.0;
    if !(plain && edits.iter().filter(|edit| is_level(edit)).all(goes)) {
        return edits.to_vec();
    }
    let one = |edit: &Edit| {
        let mut edit = edit.clone();
        if is_level(&edit) {
            edit.insert("by".into(), py::whole(way * size.value));
        }
        edit
    };
    edits.iter().map(one).collect()
}

/// Every track there is.
fn all_of_them() -> &'static Rx {
    rx!(concat!(
        r"(?i)\b(?:all|every|each)\s+(?:single\s+)?(?:of\s+)?(?:the\s+|my\s+)?(?:other\s+)?(?:tracks?|channels?|stems?)\b|\beverything\b",
        r"|\ball\s+of\s+(?:it|them)\b"
    ))
}

fn helper() -> &'static Rx {
    rx!(
        r"(?i)\b(?:clicks?|click track|metro(?:nomes?)?|mon|monitors?|monitoring|ref|refs|references?|guides?|count[- ]?in)\b"
    )
}

/// A post hoc adapter for "all tracks": a person means the music. So these tracks are no part of it: helpers such as a click or a
/// monitor track, and empty ones. Not if the message names them, and a helper that is heard can still be muted. The helpers, and
/// the empty ones.
pub fn left_alone(state: &Row, asked: &str, edits: &[Edit]) -> (Vec<String>, Vec<String>) {
    let (mut helpers, mut empty) = (Vec::new(), Vec::new());
    let Some(said) = all_of_them().find(asked) else { return (helpers, empty) };
    let bare = format!("{}{}", &asked[..said.start()], &asked[said.end()..]);
    let named = |name: &str| Rx::new(format!(r"(?i)(?<!\w){}(?!\w)", escaped(name))).has(&bare);
    let mut seen = HashSet::new();
    for name in edits.iter().map(track_of).filter(|name| seen.insert(*name)) {
        // the last one of a name, as Python's dict has it
        let Some(row) = tracks(state).iter().rfind(|t| text(t, "name") == name) else { continue };
        if matches!(text(row, "kind"), "return" | "main") || named(name) {
            continue;
        }
        if py::truthy(get(row, "empty")) && !rx!(r"(?i)\bempty\b").has(&bare) {
            empty.push(name.to_owned());
        } else if helper().has(name) && !helper().has(&bare) {
            let quiet = |edit: &Edit| track_of(edit) == name && matches!(py::said(edit, "do").as_str(), "mute" | "cut");
            if !(py::truthy(get(row, "heard")) && edits.iter().any(quiet)) {
                helpers.push(name.to_owned());
            }
        }
    }
    (helpers, empty)
}

/// What the message asks for by a common name that no track of this song has: "mute all claps" in a song without one. `roles`:
/// the parts that its tracks have by their names. The quick model leaves such a part out without a word.
pub fn left_out(song: &Song, asked: &str, roles: &BTreeSet<&str>) -> Vec<String> {
    let (message, mut out) = (Message::new(song, asked), Vec::new());
    for m in rx!(r"(?i)\b(?:the|all|both|every|each|my|any|more|less|no)\s+(\w+)\b").all(&message.text) {
        let Some(part) = planlog::role(m.at(1)) else { continue };
        let known = roles.contains(part) || ["reverb", "delay", "effect", "drums"].contains(&part);
        if known || section().has(m.all()) {
            continue;
        }
        let at = m.span(1).unwrap_or_default();
        let spoken = message.hits.iter().any(|hit| crosses(hit.begin, hit.end, at.start, at.end));
        let name = m.at(1).to_lowercase();
        if !spoken && !out.contains(&name) {
            out.push(name);
        }
    }
    out
}

/// What the message is held against.
struct Asked<'a> {
    message: Message<'a>,
    earlier: Vec<Message<'a>>,
    /// Bars that were spoken of before.
    known: Vec<(i64, i64)>,
}

/// The edits that the message doesn't back up, by their places, each with why.
///
/// `made`: what the model wrote and the edit that it became, for each edit. `before`: earlier messages, with "message" and
/// "edits". `into`: the bus that each track plays into. The edits of one rule ("all hats") are doubted once.
/// `one_of`: they are one of several versions, which are heard before one is made. zpkt chose their bars and tracks, so a
/// track is not doubted, and bars only are when the message has a place.
pub fn doubts(
    song: &Song,
    asked: &str,
    made: &[(Edit, Edit)],
    before: &[Row],
    into: &HashMap<String, String>,
    one_of: bool,
) -> Vec<(usize, String)> {
    let said = |row: &Row| py::said(row, "message");
    let edits: Vec<Edit> = before.iter().flat_map(|row| rows(row, "edits")).collect();
    let mut known: Vec<(i64, i64)> = edits.iter().filter_map(|edit| pair(edit.get("bars")?)).collect();
    known.extend(before.iter().flat_map(|row| places(&said(row))));
    let earlier = before.iter().map(|row| with_sections(song, &said(row))).collect();
    let asked_for = Asked { message: with_sections(song, asked), earlier, known };
    let message = &asked_for.message;
    let loose = one_of || vague(song, asked);
    let all: Vec<&Edit> = made.iter().map(|(_, edit)| edit).collect();
    let (mut out, mut seen) = (Vec::new(), HashSet::new());
    for (n, (raw, edit)) in made.iter().enumerate() {
        let (name, own) = (track_of(edit), alike(edit));
        let together: HashSet<String> =
            all.iter().filter(|e| alike(e) == own).map(|e| track_of(e).to_owned()).collect();
        let changed: Vec<&Edit> = edits.iter().filter(|e| e.get("track") == edit.get("track")).collect();
        let mut why = place(message, edit, &all, &changed);
        if why.is_empty() && (!message.spots.is_empty() || !loose) {
            why = told(asked_for.bars(edit)); // "make it bigger": where is left to the model
        }
        let named = one_of || message.hits.is_empty() || covers(message, name, into);
        if why.is_empty() && raw.contains_key("track") && !named {
            why = told(message.names(name, &together));
        }
        if why.is_empty() && changed.is_empty() {
            why = told(size(message, raw, edit));
        }
        let same = own + &why;
        if !why.is_empty() && !(raw.contains_key("tracks") && seen.contains(&same)) {
            out.push((n, why));
        }
        seen.insert(same);
    }
    out
}

/// "All pads" fits "Pads" and "Pad group", and the one plays into the other: so either of them is meant.
fn covers(message: &Message, track: &str, into: &HashMap<String, String>) -> bool {
    let chain = |name: &str| {
        let mut out = vec![name.to_owned()];
        while let Some(now) = into.get(&out[out.len() - 1]).filter(|now| !now.is_empty() && !out.contains(now)) {
            out.push(now.clone());
        }
        out
    };
    let own = chain(track);
    message.hits.iter().any(|hit| {
        let of_it = |one: &String| own.contains(one) || chain(one).iter().any(|name| name == track);
        hit.names.len() > 1 && hit.names.iter().any(|name| name == track) && hit.names.iter().all(of_it)
    })
}

/// Why the message doesn't back this up, or "".
fn told(checked: Result<(), No>) -> String {
    match checked {
        Err(No::Unclear(why)) => why,
        _ => String::new(),
    }
}

/// An edit of the whole song, though the message, or the one that it goes on from, is about a part of it.
fn place(message: &Message, edit: &Edit, all: &[&Edit], changed: &[&Edit]) -> String {
    if py::yes(edit, "bars") {
        return String::new();
    }
    if !message.spots.is_empty() {
        let some = all.iter().any(|e| py::yes(e, "bars"));
        let everywhere = !(some || whole_song().has(&message.text)) || message.opens_with_a_place();
        let wrong = everywhere || message.said_in_a_place(edit);
        return if wrong { "you named a place, and this changes the whole song" } else { "" }.into();
    }
    let last = changed.iter().rfind(|e| e.get("do") == edit.get("do")).and_then(|e| pair(e.get("bars")?));
    match last.filter(|_| message.hits.is_empty() && !whole_song().has(&message.text)) {
        Some((a, b)) => format!("the last one was for bars {a} to {b}, and this changes the whole song"),
        None => String::new(),
    }
}

impl Asked<'_> {
    fn bars(&self, edit: &Edit) -> Result<(), No> {
        let Some((first, last)) = edit.get("bars").and_then(pair) else { return Ok(()) };
        if self.known.contains(&(first, last)) || self.earlier.iter().any(|one| one.bars((first, last), &[]).is_ok()) {
            return Ok(());
        }
        if self.message.bars((first, last), &[]).is_err() {
            let bars = if last > first { format!("s {first} to {last}") } else { format!(" {first}") };
            return no::unclear(format!("you didn't say bar{bars}"));
        }
        edit.get("goal").and_then(Value::as_i64).map_or(Ok(()), |goal| self.message.goal(goal))
    }
}

/// The number of an edit, where the message has one of that kind, and the side of a pan.
fn size(message: &Message, raw: &Edit, edit: &Edit) -> Result<(), No> {
    let what = edit.get("do").and_then(Value::as_str).unwrap_or_default();
    let name = match what {
        "level" | "send" => {
            if edit.contains_key("by") {
                "by"
            } else {
                "to"
            }
        }
        "pan" => "far",
        "eq" => "hz",
        _ => return Ok(()),
    };
    let Some(value) = raw.get(name).and_then(Value::as_f64) else { return Ok(()) };
    let kind = if what == "eq" { "hz" } else { what };
    // "cut the mud in bars 13 to 16" has a way, and no number of an EQ
    let sized =
        |n: &Number| units(kind).contains(&n.unit.as_str()) && (!n.unit.is_empty() || (kind != "hz" && n.way != 0));
    if message.numbers.iter().any(sized) {
        let step = matches!(name, "by" | "to").then_some(name == "by");
        message.number(kind, value, if raw.contains_key("track") { track_of(edit) } else { "" }, step)?;
        let side = edit.get("side").and_then(Value::as_str).filter(|side| matches!(*side, "left" | "right"));
        if let Some(side) = side.filter(|_| what == "pan") {
            message.side(side, Some(value.abs()), track_of(edit))?;
        }
    }
    Ok(())
}
