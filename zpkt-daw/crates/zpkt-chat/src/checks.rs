//! Where the edits of `zpkt daw chat` don't fit the message, by zpkt's own checks (`zpkt_words::say_several`). It holds nothing
//! back: the edit is made, the doubt is said beside it, and the person has the sound of before and `undo`.
//!
//! A person says less in a conversation than in one message. So a number, a name or a place is held against the message only
//! where the message has some itself, and what was said before counts too.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::LazyLock;

use serde_json::Value;
use zpkt_base::project::{get, list, text};
use zpkt_words::message::{Message, Number, units, whole_song};
use zpkt_words::orders::Edit;
use zpkt_words::rx::{Hit, Rx, escaped};
use zpkt_words::say_several::Song;
use zpkt_words::{No, Project, Row, no, planlog, py, rx};

use crate::ears::{self, pair};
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
        r"(?i)\bre-?name\b|\bempty (?:tracks?|bus(?:es)?|groups?|channels?|ones)\b",
        r"|\b(?:un)?mut(?:e|es|ed|ing)\b|\b(?:kill|remove|delete|solo|copy|paste|fade|pan|panned|swell|hp|lp|high-?pass|low-?pass|shelf|cut (?!through)",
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

const COUNT: [&str; 7] = ["two", "three", "four", "five", "six", "seven", "eight"];

/// "three" is 3.
pub fn count(word: &str) -> Option<i64> {
    let word = word.to_lowercase();
    COUNT.iter().position(|own| *own == word).map(|at| at as i64 + 2)
}

/// How many versions the message asks for, to choose from, so that none of them is made: 3 where it gives no number, and 0 if it
/// asks for none. The saved versions of the song are none of these.
/// `more`: up to twenty.
pub fn options(asked: &str, more: bool) -> usize {
    let some = rx!(concat!(
        r"(?i)(?<!saved )(?<!old )(?<!my )(?<!the )(?<!which )(?<!what )\b(?:options|versions|alternatives|variations|variants|choices)\b",
        r"|\b(?:each|every|all)\b[^.;!?]*\b(?:as|on|in|with|for) (?:its|their|an?|separate) (?:own )?(?:options?|versions?|buttons?|keys?)\b",
        r"|\b(?:[2-8]|two|three|four|five|six|seven|eight) (?:\w+ )?(?:ways|ideas|takes)\b"
    ));
    let asks = rx!(r"(?i)\A\s*(?:what|which|how|why|when|where|who|is|are|does|do|did|open|save|delete)\b");
    let above = rx!(
        r"(?i)\b(9|1\d|20|nine|ten|eleven|twelve)\s+(?:\w+\s+){0,2}?(?:options|versions|alternatives|variations|variants|choices|ways|ideas|takes)\b"
    );
    if !(some.has(asked) || more && above.has(asked)) || asks.has(asked) {
        return 0;
    }
    let many = rx!(
        r"(?i)\b([2-8]|two|three|four|five|six|seven|eight)\s+(?:\w+\s+){0,2}?(?:options|versions|alternatives|variations|variants|choices|ways|ideas|takes)\b"
    );
    let words =
        |word: &str| ["nine", "ten", "eleven", "twelve"].iter().position(|own| *own == word).map(|n| n as i64 + 9);
    let number = |m: Hit| {
        let word = m.at(1).to_lowercase();
        count(&word).or_else(|| words(&word)).or_else(|| word.parse().ok()).unwrap_or(3) as usize
    };
    many.find(asked).or_else(|| above.find(asked).filter(|_| more)).map_or(3, number)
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
const ALL: &str = concat!(
    r"\b(?:all|every|each)\s+(?:single\s+)?(?:of\s+)?(?:the\s+|my\s+)?(?:other\s+)?(?:tracks?|channels?|stems?)\b|\beverything\b",
    r"|\ball\s+of\s+(?:it|them)\b"
);

fn all_of_them() -> &'static Rx {
    rx!(format!("(?i){ALL}"))
}

fn all_are_on() -> &'static Rx {
    rx!(format!(r"(?i)\b(?:un-?mute|turn on|switch on|bring back)\s+(?:{ALL})"))
}

fn all_but() -> &'static Rx {
    rx!(format!(r"(?i)\bmute\s+(?:{ALL}|all|everyone)\s+(?:but|except(?:\s+for)?|besides|apart from|other than)\b"))
}

fn all_are_muted() -> &'static Rx {
    rx!(format!(
        r"(?i)\A\W*(?:(?:please|now|ok(?:ay)?|just|can you|could you)\W+)*mute\s+(?:{ALL}|all)(?:\W+(?:please|now))*\W*\z"
    ))
}

fn does_so(edit: &Edit, does: &str) -> bool {
    edit.get("do").is_some_and(|own| own == does)
}

fn does_to(does: &str, track: &str) -> Edit {
    Edit::from_iter([("do".to_owned(), does.into()), ("track".to_owned(), track.into())])
}

/// A post hoc adapter for "unmute all tracks": all means all. The model left out those that are muted in some bars only, since the
/// message gave no bars. The edits that are still missing.
pub fn all_on(asked: &str, project: &Project, edits: &[Edit]) -> Vec<Edit> {
    let but = rx!(r"(?i)\b(?:except|but|besides|apart|other|others|rest|not|bars?|until|from|\d+)\b");
    if !all_are_on().has(asked)
        || but.has(&all_are_on().sub(asked, |_| " ".into()))
        || edits.iter().any(|edit| does_so(edit, "mute"))
    {
        return vec![];
    }
    let done = |name: &str| {
        edits.iter().any(|edit| track_of(edit) == name && does_so(edit, "unmute") && !py::yes(edit, "bars"))
    };
    let off = |t: &&Value| {
        t.get("on").is_some_and(|on| !py::truthy(on))
            || list(get(t, "moves"), "on").iter().any(|point| !py::truthy(&point[1]))
    };
    let names = project.tracks().iter().filter(off).map(|t| text(t, "name"));
    names.filter(|name| !done(name)).map(|name| does_to("unmute", name)).collect()
}

/// "Unmute all other tracks": the ones that the message before muted are not among these. `lately` has its tracks.
pub fn is_no_other(asked: &str, edit: &Edit, lately: &[&str]) -> bool {
    let other = rx!(r"(?i)\b(?:un-?mute|turn(?: back)? on|bring back)\b[^.;!?]*\b(?:others?|rest|everything else)\b");
    does_so(edit, "unmute") && lately.contains(&track_of(edit)) && other.has(asked)
}

/// Is it about all tracks at once? Then it has one meaning.
pub fn of_all(asked: &str) -> bool {
    all_are_on().has(asked) || mutes_all(asked)
}

/// Is it "mute all tracks", or all but some?
pub fn mutes_all(asked: &str) -> bool {
    all_but().has(asked) || all_are_muted().has(asked)
}

/// A post hoc adapter for "mute all tracks", which a model once called impossible, and "mute all but the three saw tracks", where
/// one left the kick on. The mutes that are still missing. `now`: the song with these edits. Only where it is certain what stays:
/// nothing, as many as the message counts, or names in full.
pub fn all_off(asked: &str, state: &Row, now: &Row, edits: &[Edit]) -> Vec<Edit> {
    let sounds = |t: &&Value| py::truthy(get(t, "plays")) && py::truthy(get(t, "heard"));
    if all_are_muted().has(asked) {
        return tracks(now).iter().filter(sounds).map(|t| does_to("mute", text(t, "name"))).collect();
    }
    let song = song_of(state);
    let message = Message::new(&song, asked);
    let Some(said) = all_but().find(&message.text) else { return vec![] };
    let plain = |edit: &Edit| does_so(edit, "mute") && !py::yes(edit, "bars");
    if rx!(r"(?i)\bbars?\b").has(asked) || edits.is_empty() || !edits.iter().all(plain) {
        return vec![];
    }
    let mut on: Vec<&str> = Vec::new(); // each name once, the last one of it
    for t in tracks(now) {
        on.retain(|name| *name != text(t, "name"));
        on.extend(Some(t).filter(sounds).map(|t| text(t, "name")));
    }
    let hits: Vec<_> = message.hits.iter().filter(|hit| hit.begin >= said.end()).collect();
    let stays = |name: &str| hits.iter().any(|hit| hit.names.iter().any(|own| own == name));
    let many = rx!(r"(?i)\b(\d+|two|three|four|five|six|seven|eight)\b").find(&message.text[said.end()..]);
    let many = many.and_then(|m| count(m.at(1)).or_else(|| py::digits(m.at(1)).parse().ok()));
    let counted = many.is_some_and(|many| many == on.iter().filter(|name| stays(name)).count() as i64);
    let full = |hit: &&zpkt_words::words::Spot| matches!(&hit.names[..], [one] if message.text[hit.begin..hit.end].to_lowercase() == one.to_lowercase());
    let in_full = !hits.is_empty() && hits.iter().all(full);
    let a_group = tracks(now).iter().any(|t| text(t, "kind") == "group" && stays(text(t, "name")));
    if !(counted || in_full) || a_group {
        return vec![];
    }
    on.into_iter().filter(|name| !stays(name)).map(|name| does_to("mute", name)).collect()
}

/// The tracks that a common word means: "vocals" is each voice, and "fills" each track with a fill in its name. Nothing if it is no
/// such word, or if it is one track's name: "mute bass" is about Bass, and not about Sub bass.
fn of_a_kind(state: &Row, word: &str) -> Vec<String> {
    let many = word.ends_with('s') && !word.ends_with("ss");
    if !many && tracks(state).iter().any(|t| text(t, "name").to_lowercase() == word) {
        return vec![];
    }
    let part = planlog::role(word);
    let root = if many { &word[..word.len() - 1] } else { word };
    let by_name = Rx::new(format!(r"(?i)\b{}s?\b", escaped(root)));
    let fits = |t: &&Value| {
        py::truthy(get(t, "plays"))
            && !helper().has(text(t, "name"))
            && (by_name.has(text(t, "name")) || part.is_some_and(|part| text(t, "role") == part))
    };
    tracks(state).iter().filter(fits).map(|t| text(t, "name").to_owned()).collect()
}

/// For "mute vocals and kick" the tracks of each kind, else nothing. A bare word means all of its kind. "Mute the kick" may be the
/// one that is heard, and "mute Vocals" is a track of that name: those are left to the model.
pub fn kinds_muted(asked: &str, state: &Row) -> Vec<Vec<String>> {
    let mutes = rx!(concat!(
        r"\A(?:\W*(?i:(?:(?:please|now|ok(?:ay)?|just|can you|could you)\W+)*mute)\s+(?P<what>[a-z]+(?:(?:\s*,\s*and\s+|\s*(?:,|&|\+)\s*|\s+and\s+)[a-z]+)*",
        r"|(?:all|the|my|all the|all my)\s+(?P<many>[a-z]+))(?:\s+(?:in|from|for|over)\s+bars?\s+\d+(?:\s*(?:-|\x{2013}|to)\s*\d+)?)?(?:\W+(?:please|now|too))*\W*)\z"
    ));
    let Some(said) = mutes.find(asked) else { return vec![] };
    let what = said.name("what").unwrap_or_default();
    let words = match said.name("many") {
        Some(many) if !(rx!(r"[^s]s\z").has(many) || what.starts_with("all")) => return vec![],
        Some(many) => vec![many.to_owned()],
        None => rx!(r"\s*,\s*and\s+|\s*[,&+]\s*|\s+and\s+")
            .sub(what, |_| "\n".into())
            .split('\n')
            .map(str::to_owned)
            .collect(),
    };
    let found: Vec<_> = words.iter().map(|word| of_a_kind(state, word)).collect();
    if found.iter().all(|some| !some.is_empty()) { found } else { vec![] }
}

/// A post hoc adapter for "mute vocals and kick", where a model left "Vocals leftover" on, and "mute fills", where it muted one of
/// three. The mutes that are still missing. `now`: the song with these edits.
pub fn all_of_a_kind(asked: &str, state: &Row, now: &Row, edits: &[Edit]) -> Vec<Edit> {
    let kinds = kinds_muted(asked, state);
    let Some(first) = edits.first().filter(|_| !kinds.is_empty()) else { return vec![] };
    let bars = first.get("bars").filter(|bars| !bars.is_null());
    if edits.iter().any(|e| !does_so(e, "mute") || e.get("bars").filter(|bars| !bars.is_null()) != bars) {
        return vec![];
    }
    let (from, to) = bars.and_then(pair).unwrap_or((1, now.get("bars").and_then(Value::as_i64).unwrap_or(1)));
    let on = |name: &str| {
        let its = tracks(now).iter().rev().find(|t| text(t, "name") == name);
        its.is_some_and(|t| ears::within(get(t, "heard"), from, to))
    };
    let mut seen = HashSet::new();
    let left = kinds.iter().flatten().filter(|name| seen.insert(name.as_str()) && on(name));
    left.map(|name| {
        let mut mute = does_to("mute", name);
        mute.extend(bars.filter(|bars| py::truthy(bars)).map(|bars| ("bars".to_owned(), bars.clone())));
        mute
    })
    .collect()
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
    // edits of `crate::tracks` are about the empty ones too
    let whole =
        |edit: &&Edit| edit.get("do").and_then(Value::as_str).is_some_and(|does| crate::tracks::WHOLE.contains(&does));
    for name in edits.iter().filter(|edit| !whole(edit)).map(track_of).filter(|name| seen.insert(*name)) {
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

/// A word that says what to do, and the edits of which one does it.
fn asked() -> &'static [(Rx, &'static [&'static str])] {
    static ASKED: LazyLock<Vec<(Rx, &'static [&'static str])>> = LazyLock::new(|| {
        const NOT_IT: &str = r"(?i)(?<!don't )(?<!do not )(?<!not )(?<!without )(?<!never )(?<!no )";
        const SHIFTS: &str = r"\b(?:shift|nudge|slide|move)\b|\bstart(?:s|ing)? (?:\w+ ){0,4}?(?:on|at) (?:the )?(?:down-?beat|up-?beat|beat|bar)\b";
        let rows: [(&str, &'static [&'static str]); 6] = [
            (SHIFTS, &["shift", "shift_back", "move", "copy", "repeat", "cut", "group", "ungroup"]),
            (r"\b(?:copy|duplicate|repeat|loop|replace)\b", &["copy", "repeat", "shift", "move", "cut"]),
            (r"\bmute\b", &["mute", "cut", "fade_out", "delete"]),
            (r"\bun-?mute\b", &["unmute"]),
            (r"\bpan\b", &["pan"]),
            (r"\bfade\b", &["fade", "fade_in", "fade_out"]),
        ];
        rows.into_iter().map(|(says, does)| (Rx::new(format!("{NOT_IT}{says}")), does)).collect()
    });
    &ASKED
}

/// The parts of a message that say plainly what to do, and that no edit does: "unmute vocals. Also shift the two clips". On
/// December 29, 2026, the quick model made the first half of that, and said nothing of the other.
pub fn undone(song: &Song, text: &str, edits: &[Edit]) -> Vec<String> {
    let asks = Rx::at_start(r"(?i)\s*(?:what|which|how|why|when|where|who|is|are|does|do|did)\b");
    if asks.has(text) {
        return vec![];
    }
    let fader = rx!(r"(?i)\b(?:db|fader|level|volume|louder|quieter|left|right|cent(?:er|re)|pan)\b");
    let clause = rx!(r"(?i)(?<=[.!?;])\s+|\n+|,?\s+\b(?:and(?: also| then)?|also|then|but)\b\s+");
    let (parts, whole) = (clause.split(text), without_names(song, text, false));
    let bare = clause.split(&whole);
    let parts = if parts.len() == bare.len() { parts } else { bare.clone() }; // the one in the person's words
    let does = |own: &[&str]| edits.iter().any(|edit| own.iter().any(|does| does_so(edit, does)));
    let mut out = Vec::new();
    for (its, part) in bare.iter().zip(parts) {
        let missing = asked()
            .iter()
            .enumerate()
            .any(|(n, (says, own))| says.has(its) && !does(own) && !(n == 0 && fader.has(its)));
        if missing {
            let part = part.trim_matches([' ', ',', '.', ';', '!']);
            out.push(rx!(r"(?i)\A(?:and|also|then|but)\s+").sub(part, |_| String::new()));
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
    if py::yes(edit, "bars") || py::yes(edit, "placed") {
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
        let bars = edit.get("bars").filter(|_| !py::yes(edit, "placed")).and_then(pair);
        let Some((first, last)) = bars else { return Ok(()) };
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
