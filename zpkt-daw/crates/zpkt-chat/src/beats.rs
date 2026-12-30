//! Clips by the beat: "start the vocals on beat 2", "the hats half a beat later", "shift them back".
//!
//! A kind of edit of `zpkt daw chat` (`crate::kinds`). A plain move goes from bar to bar. This one takes whole clips, and puts
//! them on any beat. The lines that it makes are those that `zpkt daw set` has had for long: `Vox: move 0 16 to 1`.
//!
//! ```text
//! {"do": "shift", "track": "Vox", "by": 1}                                all of its clips a beat later. -1 is earlier
//! {"do": "shift", "track": "Vox", "clip": [1, 1], "to": [1, 2]}           the clip at bar 1, beat 1 begins at beat 2
//! {"do": "shift", "track": "Vox", "bars": [1, 8], "by": 0.5, "copy": true}   those that begin in these bars, once more
//! {"do": "shift_back"}                                                    the last move, and nothing but that
//! ```
//!
//! **The model hears where the clips begin and end** (`words::clips_of`), as bar and beat: only for the tracks that such a
//! message is about, and only then. No name of a clip goes along.
//!
//! **"Try beats 2, 3 and 4" is one message with several meanings** (`words::readings`): each is heard, and none is made until
//! the person takes one. `Kind::readings` puts the names in, where the model wrote the places one after another.
//!
//! As an edit that is whole, `from` and `until` are the beats of the song that move, and `beats` is how far. `bars` are those in
//! which something sounds new.

use std::collections::HashSet;

use serde_json::{Value, json};
use zpkt_base::json::{self, PLAIN};
use zpkt_base::project::{get, list, number, text, truthy};
use zpkt_words::message::Message;
use zpkt_words::orders::Edit;
use zpkt_words::words::BAR;
use zpkt_words::{Project, Row, py, rx};

use crate::ears::{self, pair};
use crate::kinds::Kind;
use crate::words::{self, Meaning, bar_and_beat, rows, short_beat, track_of, tracks};
use crate::{Wrong, checks};

/// Beats: a clip that begins so close to a place begins there.
const NEAR: f64 = 0.05;
/// Bars that a song may grow by at once.
const LONGER: i64 = 512;

fn asks() -> &'static zpkt_words::rx::Rx {
    const SOME: &str = r"(?:an?|one|two|three|four|five|six|seven|half an?|a half|a quarter(?: of an?)?|a few|a couple(?: of)?|[\d.,/]+)";
    const UNIT: &str = r"(?:beats?|(?:quarter|eighth|sixteenth|8th|16th|1/4|1/8|1/16)s?(?:[- ]notes?)?|(?:quarter|half|1/2)[- ]notes?)";
    const SOONER: &str = r"(?:earlier|later|sooner|forwards?|backwards?|ahead|to the (?:left|right))";
    const OTHER: &str = r"(?:db|louder|quieter|up|down|pitch|octaves?|semitones?|fader|level|volume|pan|percent|%|left|right|cent(?:er|re)|bars? \d+ ?(?:-|\x{2013}|to) ?\d+)";
    rx!([
        format!(r"(?i)\b{SOME} {UNIT} {SOONER}\b|\b(?:by|for) {SOME} {UNIT}\b"),
        r"\bbeats? (?:\d|one\b|two\b|three\b|four\b)|\b(?:first|second|third|fourth|last|other|different|another|next|1st|2nd|3rd|4th) beats?\b".into(),
        r"\b(?:off|down|up)-?beats?\b|\bthe (?:one|two|three|four)\b(?= of (?:the |each |every )?(?:bars?|measures?))".into(),
        r"\b(?:first|last|latter|former|other|two|three|both|those|these|that|which) (?:\w+ ){0,2}?(?:clips?|cop(?:y|ies))\b".into(),
        format!(r"\b{SOME} (?:bars?|measures?) {SOONER}\b|\b(?:start|begin|come in|play|move|shift|put)\w*\b[^.;,!?]*\b(?:earlier|later|sooner)\b"),
        r"\bclips?\b[^.;,!?]*\b(?:start|begin|move|shift|sit|line up|align)\w*\b|\b(?:start|begin|move|shift|slide|line up|align|place|put)\w*\b[^.;,!?]*\bclips?\b".into(),
        format!(r"(?<!pitch )(?<!pitch-)\b(?:shift(?:ed|ing|s)?|slid(?:e|es|ing)|nudg(?:e|ed|es|ing))\b(?![^.;,!?]*(?<!\w){OTHER}(?!\w))"),
    ]
    .join("|"))
}

fn back() -> &'static zpkt_words::rx::Rx {
    rx!(concat!(
        r"(?i)\b(?:shift|move|put|slide|nudge|bring)\w*\b[^.;!?]*\bback\b|\bback (?:to )?(?:where|to their|to its|to the (?:old|original))\b|\bwhere (?:they|it) (?:were|was|sat)\b",
        r"|\bundo\b[^.;!?]*\b(?:move|shift|nudge)\b"
    ))
}

const WORDS: [(&str, u8); 8] =
    [("one", 1), ("two", 2), ("three", 3), ("four", 4), ("first", 1), ("second", 2), ("third", 3), ("fourth", 4)];

/// "The clips", "those two clips". Not "the clips of the pad", which has a # for each letter of a track's name.
fn the_clips() -> &'static zpkt_words::rx::Rx {
    rx!(concat!(
        r"(?i)\b(?:the|those|these|both|two|three|four)\s+(?:(?:two|three|four|new|copied|moved)\s+)?(?:clips|copies)\b(?! (?:of|in|on|from) (?:the )?#)",
        r"|\b(?:the|that|this)\s+(?:(?:new|copied|moved)\s+)?(?:clip|copy)\b(?! (?:of|in|on|from) (?:the )?#)"
    ))
}

fn first_bar() -> &'static zpkt_words::rx::Rx {
    rx!(r"(?i)\b(?:first|1st) (?:measure|bar)\b(?! (?:of|in) (?!the (?:song|track|arrangement)\b))")
}

/// Bars: for clips that begin in these, "the first measure" is bar 1 of the song.
const NEAR_THE_START: i64 = 8;

fn is(edit: &Edit, does: &str) -> bool {
    edit.get("do").is_some_and(|own| own == does)
}

fn beats(edit: &Edit, name: &str) -> f64 {
    edit.get(name).and_then(Value::as_f64).unwrap_or(0.0)
}

/// A field that says something: None for one that is missing or null.
fn given<'a>(edit: &'a Edit, name: &str) -> Option<&'a Value> {
    edit.get(name).filter(|value| !value.is_null())
}

pub struct Beats;

impl Kind for Beats {
    fn name(&self) -> &'static str {
        "beats"
    }

    fn does(&self) -> &'static [&'static str] {
        &["shift", "shift_back"]
    }

    fn clips(&self) -> bool {
        true
    }

    fn wanted(&self, message: &str, song: &Row, before: &[Row]) -> bool {
        let bare = checks::without_names(&checks::song_of(song), message, false);
        let last = before.last().cloned().unwrap_or_default();
        let shifts = |row: &Row| rows(row, "edits").iter().any(|edit| is(edit, "shift"));
        asks().has(&bare)
            || shifts(&last)
            || rows(&last, "versions").iter().any(shifts)
            || (py::yes(song, "moved") && back().has(&bare))
    }

    fn forms(&self, _message: &str, _project: &Project, song: &Row, _before: &[Row]) -> String {
        let back = if py::yes(song, "moved") {
            let last = rows(song.get("moved").and_then(Value::as_object).unwrap_or(&Row::new()), "edits");
            let last = last.iter().map(words::in_plain).collect::<Vec<_>>().join("; ");
            format!(
                r#"{{"do":"shift_back"}}  takes back the last move alone, and what was edited since stays. The last move: {last}"#
            )
        } else {
            "No clip was moved so far, so there is no move to take back. When the message wants that, say so, and say where the clips are.".into()
        };
        let put = song.get("put").and_then(Value::as_object).filter(|put| !put.is_empty());
        let told = |bars: &Value| json::dumps(bars, PLAIN);
        let those = |put: &Row| {
            let each = put.iter().map(|(name, bars)| format!(r#""track":{},"bars":{}"#, json!(name), told(bars)));
            each.collect::<Vec<_>>().join("; ")
        };
        let mine = put.map_or_else(
            || r#""The clips" are all of T."#.to_owned(),
            |put| format!(r#""The clips" or "those clips" are those that your last edits put there, and not the others of that track. Write them so: {}."#, those(put)),
        );
        let some = put
            .and_then(|put| put.values().next())
            .map_or_else(String::new, |bars| format!(r#","bars":{}"#, told(bars)));
        format!(
            r#"{{"do":"shift","track":T,"by":1}}  the clips of T begin that many beats later. "by":-1 is earlier, 0.5 is half a beat and 4 a bar. Clips can go to any beat
"to":[1,2] in place of "by": the first of these clips begins at bar 1, beat 2, and the others keep their distance to it.
Which clips: "clip":[5,3] only the one that begins at bar 5, beat 3. "bars":[1,8] those that begin in these bars. Neither of them: all of T.
"tracks" may be there in place of "track", also as a list of names. They move together. "copy":true leaves the clips where they are, and puts copies there.
{back}
{mine}
"The first measure" is bar 1 of the song, so its beat 2 is "to":[1,2]. Only for clips that begin after bar {NEAR_THE_START} it is the bar that they begin in.
Several clips of a track move in one edit: "to" is the place of the first of them. Never send two edits that go to the same place.
When the message has several places to try, each is one meaning, with a line before its edit. Each begins from the song as it is now:
{{"do":"reading","says":"start on beat 2"}}
{{"do":"shift","track":T{some},"to":[1,2]}}
{{"do":"reading","says":"start on beat 3"}}
{{"do":"shift","track":T{some},"to":[1,3]}}"#
        )
    }

    fn edits(&self, raw: &Edit, project: &Project, song: &Row) -> Result<Vec<Edit>, Wrong> {
        if is(raw, "shift_back") {
            return taken_back(project, song);
        }
        let names = tracks_of(raw, song)?;
        let by_rule = !raw.contains_key("track") || names.len() > 1;
        let mut spans: Vec<(&String, Taken)> = Vec::new();
        for name in &names {
            spans.extend(taken(project, name, raw, song)?.map(|span| (name, span)));
        }
        if spans.is_empty() {
            if py::yes(raw, "clip") {
                let some = names.iter().take(words::MOST_TRACKS).map(|name| words::clips_told(project, name));
                let some = some.collect::<Vec<_>>().join("; ");
                return Err(Wrong::new(format!(
                    "no clip begins at {}. The clips are: {some}",
                    json::dumps(&raw["clip"], PLAIN)
                )));
            }
            let place = raw.get("bars").filter(|bars| truthy(bars)).and_then(pair);
            let place = place.map_or_else(String::new, |place| format!(" in {}", bars_told(place)));
            let has = if by_rule { "have" } else { "has" };
            return Err(Wrong::never(format!("{} {has} no clip{place}", ears::some(&names))));
        }
        let first = spans.iter().map(|(_, span)| number_of(&span.begin)).fold(f64::INFINITY, f64::min);
        let last = spans.iter().map(|(_, span)| number_of(&span.end)).fold(f64::NEG_INFINITY, f64::max);
        let to = given(raw, "to");
        let by = match to {
            Some(to) => Some(beat_of(to)? - first),
            None => raw.get("by").ok_or_else(|| Wrong::new(py::repr("by")))?.as_f64(),
        };
        let by = by.filter(|by| by.is_finite()).ok_or_else(|| Wrong::new("\"by\" is a number of beats"))?;
        if last + by <= 0.0 {
            return Err(Wrong::never("that is before the song begins"));
        }
        let bars = song.get("bars").and_then(Value::as_i64).unwrap_or(1);
        if last + by > (bars + LONGER) as f64 * BAR {
            let what = if to.is_some() { "to" } else { "by" };
            return Err(Wrong::new(format!("\"{what}\" is far behind the end of the song")));
        }
        let mut more = Row::new();
        if raw.get("copy") == Some(&Value::Bool(true)) {
            more.insert("copy".into(), true.into());
        }
        for (name, own) in [("clip", "clip"), ("bars", "those")] {
            more.extend(raw.get(name).filter(|value| truthy(value)).map(|value| (own.to_owned(), value.clone())));
        }
        Ok(spans.into_iter().map(|(name, span)| made(name, span, by, project, &more)).collect())
    }

    fn lines(&self, edit: &Edit, _project: &Project) -> Result<Vec<String>, Wrong> {
        let (begin, until, by) = (beats(edit, "from"), beats(edit, "until"), beats(edit, "beats"));
        let begin = begin.max(-by); // what would be before the song goes
        if by == 0.0 || begin >= until {
            return Ok(vec![]);
        }
        let verb = if py::yes(edit, "copy") { "copy" } else { "move" };
        let (from, until, to) = (plain_number(begin), plain_number(until), plain_number((begin + by).max(0.0)));
        Ok(vec![format!("{}: {verb} {from} {until} to {to}", track_of(edit))])
    }

    fn plain(&self, edit: &Edit) -> String {
        let (begin, by, who) = (beats(edit, "from"), beats(edit, "beats"), track_of(edit));
        let (n, now) = (edit.get("clips").and_then(Value::as_i64).unwrap_or(0), place((begin + by).max(0.0)));
        if edit.contains_key("back") {
            return format!("{who} back where it was, from {now}");
        }
        if py::yes(edit, "copy") {
            let what = if n == 1 { "the clip".to_owned() } else { format!("{n} clips") };
            return format!("{who}: {what} from {} also from {now}", place(begin));
        }
        if n == 1 {
            return format!("{who}: the clip from {} now starts at {now}", place(begin));
        }
        let what = if n == 0 { "what plays there".to_owned() } else { format!("{n} clips") };
        format!("{who}: {what} {}, the first now at {now}", far(by))
    }

    /// What the move costs, and a way or a beat that the message doesn't say.
    fn doubt(&self, message: &str, raw: &Edit, edit: &Edit, project: &Project) -> String {
        if edit.contains_key("back") {
            return py::said(edit, "lost");
        }
        let (said, by) = (message.to_lowercase(), beats(edit, "beats"));
        let (earlier, later) = (rx!(r"\b(?:earlier|sooner)\b").has(&said), rx!(r"\blater\b").has(&said));
        if raw.contains_key("by") && by != 0.0 {
            let (other, same, word) = if by > 0.0 { (earlier, later, "earlier") } else { (later, earlier, "later") };
            if other && !same {
                return format!("you said {word}, and this is {}", far(by));
            }
        }
        let named = beats_said(message);
        if let Some(beat) = given(raw, "to").and_then(|to| beat_of(to).ok()).map(|to| bar_and_beat(to).1)
            && !named.is_empty()
            && !named.contains(&beat)
        {
            return format!("you didn't say beat {}", short_beat(beat));
        }
        let spans = words::places(message);
        if let Some(those) = edit.get("those").and_then(pair)
            && raw.contains_key("by")
            && !spans.is_empty()
            && !spans.contains(&those)
        {
            return format!("you didn't say {}", bars_told(those));
        }
        let from = beats(edit, "from");
        let (bar, own) = (bar_and_beat((from + by).max(0.0)).0, bar_and_beat(from.max(0.0)).0);
        if by != 0.0 && !named.is_empty() && bar == own && own != 1 && first_bar().has(message) {
            let begins = if edit.get("clips").and_then(Value::as_i64) == Some(1) { "it begins" } else { "they begin" };
            return format!("you said the first measure, and this is bar {bar}, where {begins}");
        }
        let some = [cost(edit), stays(project, edit)];
        some.into_iter().filter(|why| !why.is_empty()).collect::<Vec<_>>().join(". ")
    }

    fn told(&self, edit: &Edit) -> Edit {
        if edit.contains_key("back") {
            return Edit::from_iter([("do".to_owned(), "shift_back".into())]);
        }
        let mut out = Edit::from_iter([("do".to_owned(), "shift".into()), ("track".to_owned(), edit["track"].clone())]);
        for (name, own) in [("by", "beats"), ("clip", "clip"), ("copy", "copy"), ("bars", "those")] {
            let value = edit.get(own).filter(|value| name == "by" || truthy(value));
            out.extend(value.map(|value| (name.to_owned(), value.clone())));
        }
        out
    }

    /// The clips say for themselves where they are. Only a move of all of them is held against a place in the message.
    fn checked(&self, raw: &Edit, edit: &Edit) -> Edit {
        let mut out = edit.clone();
        let some = ["clip", "those"].iter().any(|name| py::yes(edit, name));
        if edit.contains_key("back") || some || given(raw, "to").is_some() {
            out.insert("placed".into(), true.into());
        } else {
            out.shift_remove("bars");
        }
        out
    }

    /// Three post hoc model adapters. Two clips that are sent to the same place would cover each other, so they go there together
    /// (`together`). "The clips" are those of the last edits, and "the first measure" is bar 1 (`as_meant`). And "try beats 2, 3
    /// and 4", answered with three moves of the same clips and no names, would end at the last place. So each of them becomes a
    /// meaning.
    fn readings(&self, message: &str, meant: Vec<Meaning>, project: &Project, song: &Row) -> Vec<Meaning> {
        let put = |text: &String| as_meant(message, together(text), project, song);
        let meant: Vec<Meaning> =
            meant.into_iter().map(|(says, texts)| (says, texts.iter().map(put).collect())).collect();
        let [(_, texts)] = meant.as_slice() else { return meant };
        let [one] = texts.as_slice() else { return meant };
        let (mut found, said, broken) = words::read(one);
        found.retain(|raw| !words::is_name(raw)); // one name is none for several places
        if !said.is_empty() || !broken.is_empty() || found.len() < 2 || found.iter().any(|raw| !is(raw, "shift")) {
            return meant;
        }
        let mut same: Vec<(String, Vec<Edit>)> = Vec::new();
        for raw in found {
            let rest: Row = raw.iter().filter(|(k, _)| !matches!(k.as_str(), "to" | "by")).map(both).collect();
            let key = json::dumps(&Value::Object(rest), json::Style { sort_keys: true, ..PLAIN });
            match same.iter_mut().find(|(own, _)| *own == key) {
                Some((_, some)) => some.push(raw),
                None => same.push((key, vec![raw])),
            }
        }
        let n = same[0].1.len();
        if same.iter().any(|(_, some)| some.len() != n) || !(2..=words::MOST_READINGS).contains(&n) {
            return meant;
        }
        let each = (0..n).map(|at| {
            let some: Vec<&Edit> = same.iter().map(|(_, each)| &each[at]).collect();
            let text = some.iter().map(|raw| json::dumps(&Value::Object((*raw).clone()), PLAIN));
            (says(some[0]), vec![text.collect::<Vec<_>>().join("\n")])
        });
        let out: Vec<Meaning> = each.collect();
        let names: HashSet<&String> = out.iter().map(|(says, _)| says).collect();
        if names.len() == n { out } else { meant }
    }
}

fn both((name, value): (&String, &Value)) -> (String, Value) {
    (name.clone(), value.clone())
}

// ---- which clips, and where ---------------------------------------------------------------------------------------------

/// [bar, beat] as a beat of the song. A bar alone is its first beat.
fn beat_of(place: &Value) -> Result<f64, Wrong> {
    let one = json!(1);
    let (bar, beat) = match place.as_array().map(Vec::as_slice) {
        Some([bar, beat]) => (bar, beat),
        _ => (place, &one),
    };
    let bar = bar.as_i64().filter(|bar| *bar >= 1);
    let beat = beat.as_f64().filter(|beat| (1.0..BAR + 1.0).contains(beat));
    let (Some(bar), Some(beat)) = (bar, beat) else {
        let place = json::dumps(place, PLAIN);
        return Err(Wrong::new(format!("a place is [bar, beat], and the beat goes from 1 to {BAR}: {place}")));
    };
    Ok((bar - 1) as f64 * BAR + beat - 1.0)
}

fn number_of(value: &Value) -> f64 {
    value.as_f64().unwrap_or(0.0)
}

/// The number as it stands in a line, "0.5" or "16".
fn plain_number(beat: f64) -> String {
    let told = json::dumps(&json!(beat), PLAIN);
    told.strip_suffix(".0").map_or(told.clone(), str::to_owned)
}

fn place(beat: f64) -> String {
    let (bar, its) = bar_and_beat(beat);
    if its == 1.0 { format!("bar {bar}") } else { format!("bar {bar}, beat {}", short_beat(its)) }
}

/// "2 bars".
fn long(by: f64) -> String {
    let size = by.abs();
    let (many, s) = (size / BAR, |one: bool| if one { "" } else { "s" });
    if size >= BAR && many.fract() == 0.0 {
        format!("{} bar{}", py::g(many), s(many == 1.0))
    } else if size == 0.5 {
        "half a beat".into()
    } else {
        format!("{} beat{}", short_beat(size), s(size == 1.0))
    }
}

fn far(by: f64) -> String {
    format!("{} {}", long(by), if by > 0.0 { "later" } else { "earlier" })
}

fn bars_told((first, last): (i64, i64)) -> String {
    if first == last { format!("bar {first}") } else { format!("bars {first} to {last}") }
}

fn clips<'a>(project: &'a Project, name: &str) -> Vec<&'a Value> {
    let track = project.tracks().iter().find(|t| text(t, "name") == name);
    let mut some: Vec<&Value> = track.map(|t| list(t, "clips").iter().collect()).unwrap_or_default();
    some.sort_by(|a, b| number(a, "start").total_cmp(&number(b, "start")));
    some
}

/// The tracks with clips that an edit is about. A bus is the tracks that play into it.
fn tracks_of(raw: &Edit, song: &Row) -> Result<Vec<String>, Wrong> {
    let some = match raw.get("tracks").filter(|some| truthy(some)) {
        Some(some) => some,
        None => raw.get("track").ok_or_else(|| Wrong::new(py::repr("track")))?,
    };
    let each = some.as_array().map_or_else(|| vec![some], |all| all.iter().collect());
    let kind = |name: &str| tracks(song).iter().rfind(|t| text(t, "name") == name).map_or("", |t| text(t, "kind"));
    let mut out: Vec<String> = Vec::new();
    for one in each {
        let (field, one) =
            if one.is_object() { ("tracks", one.clone()) } else { ("track", Value::from(py::text_of(one))) };
        let asked = Edit::from_iter([("do".to_owned(), "shift".into()), (field.to_owned(), one)]);
        for found in words::spread_out(&asked, song)? {
            let name = track_of(&found);
            let inside = if kind(name) == "group" { words::members(song, name) } else { vec![name.to_owned()] };
            let some: Vec<String> = inside.into_iter().filter(|n| matches!(kind(n), "audio" | "midi")).collect();
            if some.is_empty() {
                return Err(Wrong::never(format!("{name} is a {} track: it has no clips", kind(name))));
            }
            for name in some {
                if !out.contains(&name) {
                    out.push(name);
                }
            }
        }
    }
    Ok(out)
}

/// The beats from the first of the clips that are meant to the end of the last, and how many clips there are.
struct Taken {
    begin: Value,
    end: Value,
    /// 0: none begins there, and it is a piece of a longer one.
    clips: usize,
}

impl Taken {
    /// The clips stand side by side, so nothing else is between them.
    fn of(some: &[&Value]) -> Option<Taken> {
        let end = some
            .iter()
            .map(|clip| get(clip, "end"))
            .reduce(|most, end| if number_of(end) > number_of(most) { end } else { most })?;
        Some(Taken { begin: get(some[0], "start").clone(), end: end.clone(), clips: some.len() })
    }
}

fn taken(project: &Project, name: &str, raw: &Edit, song: &Row) -> Result<Option<Taken>, Wrong> {
    let mut some = clips(project, name);
    let start = |clip: &&Value| number(clip, "start");
    if let Some(at) = raw.get("clip").filter(|clip| truthy(clip)) {
        let at = beat_of(at)?;
        some.retain(|clip| (start(clip) - at).abs() < NEAR);
    } else if let Some(bars) = raw.get("bars").filter(|bars| truthy(bars)) {
        let last_bar = song.get("bars").and_then(Value::as_i64).unwrap_or(1);
        let (first, last) = pair(bars)
            .filter(|(first, last)| 1 <= *first && first <= last && *last <= last_bar)
            .ok_or_else(|| Wrong::new(format!("\"bars\" goes from a first to a last bar, up to {last_bar}")))?;
        let (begin, end) = ((first - 1) as f64 * BAR, last as f64 * BAR);
        let there: Vec<&Value> =
            some.iter().copied().filter(|clip| begin - NEAR <= start(clip) && start(clip) < end - NEAR).collect();
        if there.is_empty() && some.iter().any(|clip| start(clip) < end && number(clip, "end") > begin) {
            return Ok(Some(Taken { begin: json!(begin), end: json!(end), clips: 0 }));
        }
        some = there;
    }
    Ok(Taken::of(&some))
}

fn made(name: &str, span: Taken, by: f64, project: &Project, more: &Row) -> Edit {
    let (begin, until) = (number_of(&span.begin), number_of(&span.end));
    let copy = more.contains_key("copy");
    let low = if copy { begin + by } else { begin.min(begin + by) }.max(0.0);
    let high = if copy { until + by } else { until.max(until + by) };
    let bars = [((low + 1e-6) / BAR).floor() as i64 + 1, (((high - 1e-6) / BAR).ceil() as i64).max(1)];
    let edit = json!({
        "do": "shift", "track": name, "from": span.begin, "until": span.end, "beats": by, "clips": span.clips, "bars": bars,
    });
    let mut out = edit.as_object().cloned().unwrap_or_default();
    out.extend(more.iter().map(both));
    let over = if by == 0.0 { vec![] } else { covered(&out, project) };
    if !over.is_empty() {
        out.insert("over".into(), over.into());
    }
    out
}

/// Where the clips begin that lose a piece, because this one lands on them.
fn covered(edit: &Edit, project: &Project) -> Vec<Value> {
    let (begin, until, by) = (beats(edit, "from"), beats(edit, "until"), beats(edit, "beats"));
    let loses = |clip: &&Value| {
        let (start, end) = (number(clip, "start"), number(clip, "end"));
        let moves = begin - 1e-9 <= start && end <= until + 1e-9 && !py::yes(edit, "copy");
        !moves && start < until + by - 1e-6 && end > begin + by + 1e-6
    };
    clips(project, track_of(edit)).into_iter().filter(loses).map(|clip| get(clip, "start").clone()).collect()
}

/// What isn't heard any more after the move.
fn cost(edit: &Edit) -> String {
    let (begin, until, by) = (beats(edit, "from"), beats(edit, "until"), beats(edit, "beats"));
    let mut out = Vec::new();
    if begin + by < -1e-6 {
        let gone = until.min(-by) - begin;
        out.push(format!("the first {} of it would be before the song, and is cut off", long(gone)));
    }
    if let Some([first, more @ ..]) = edit.get("over").and_then(Value::as_array).map(Vec::as_slice) {
        let many = if more.is_empty() { String::new() } else { format!(" and {} more", more.len()) };
        out.push(format!("it covers a piece of the clip from {}{many}", place(number_of(first))));
    }
    if let Some((_, last)) = edit.get("those").and_then(pair)
        && py::yes(edit, "clips")
        && until > last as f64 * BAR + NEAR
    {
        out.push(format!("the last clip goes on until {}, and all of it moves", place(until)));
    }
    out.join(" and ")
}

/// The clips move. A mute or a level that is drawn over time stays where it is.
fn stays(project: &Project, edit: &Edit) -> String {
    let name = track_of(edit);
    let (begin, until) = (beats(edit, "from"), beats(edit, "until"));
    let Some(track) = project.tracks().iter().find(|t| text(t, "name") == name) else { return String::new() };
    let here = |(what, points): (&String, &Value)| {
        let told = match what.as_str() {
            "on" => "mutes",
            "volume" => "level moves",
            "pan" => "pan moves",
            _ => return None,
        };
        let at = |point: &Value| begin <= number_of(&point[0]) && number_of(&point[0]) < until;
        points.as_array().is_some_and(|points| points.iter().any(at)).then_some(told)
    };
    let some: Vec<&str> = get(track, "moves").as_object().into_iter().flatten().filter_map(here).collect();
    if some.is_empty() {
        return String::new();
    }
    format!("the {} of {name} stay where they are", some.join(" and "))
}

// ---- several places -----------------------------------------------------------------------------------------------------

/// The answer with one move for clips of a track that were sent to the same place one by one. The first of them goes there, and
/// the others keep their distance.
fn together(text: &str) -> String {
    let (found, said, _broken) = words::read(text);
    let many = found.len();
    let rest = |raw: &Edit, without: &[&str]| -> Edit {
        raw.iter().filter(|(k, _)| !without.contains(&k.as_str())).map(both).collect()
    };
    let bar_of = |clip: &Value| beat_of(clip).ok().map(|beat| (beat / BAR).floor() as i64 + 1);
    let mut out: Vec<Edit> = Vec::new();
    for raw in found {
        let clip = raw.get("clip").filter(|clip| truthy(clip));
        let bar = clip.filter(|_| is(&raw, "shift") && given(&raw, "to").is_some()).and_then(bar_of);
        let (Some(bar), key) = (bar, rest(&raw, &["clip"])) else {
            out.push(raw);
            continue;
        };
        let places = |one: &Edit| one.get("clip").is_some_and(truthy) || one.get("bars").is_some_and(truthy);
        let Some(twin) = out.iter_mut().find(|one| places(one) && rest(one, &["clip", "bars"]) == key) else {
            out.push(raw);
            continue;
        };
        let own = twin.shift_remove("clip").as_ref().filter(|clip| truthy(clip)).and_then(bar_of).map(|own| (own, own));
        let (first, last) = own.or_else(|| twin.get("bars").and_then(pair)).unwrap_or((bar, bar));
        twin.insert("bars".into(), json!([first.min(bar), last.max(bar)]));
    }
    if out.len() == many {
        return text.to_owned();
    }
    let said = Some(said).filter(|said| !said.is_empty());
    let edits = out.into_iter().map(|raw| json::dumps(&Value::Object(raw), PLAIN));
    said.into_iter().chain(edits).collect::<Vec<_>>().join("\n")
}

/// The answer with the clips and the bar that the message means. On December 29, 2026, the model moved every clip of a track for
/// "try starting the clips on different beats in the first measure", and on the beats of the bar that they were in.
fn as_meant(message: &str, answer: String, project: &Project, song: &Row) -> String {
    let (found, said, _broken) = words::read(&answer);
    let checked = checks::song_of(song);
    let bare = checks::without_names(&checked, message, false);
    let holds =
        |name: &String| words::track(song, name).is_some_and(|t| matches!(text(t, "kind"), "audio" | "midi" | "group"));
    let names_one = Message::new(&checked, message).hits.iter().any(|hit| hit.names.iter().any(holds));
    let every = rx!(r"(?i)\b(?:all|every|each|whole|entire|everything)\b").has(&bare);
    let them = rx!(r"(?i)\b(?:them|they|those|these)\b").has(&bare) && !names_one;
    let mine = !every && (the_clips().has(&bare) || them);
    let named = if first_bar().has(message) { beats_said(message) } else { vec![] };
    let put = |raw: &Edit| {
        let mut own = raw.clone();
        if is(raw, "shift") {
            if mine && let Ok(Some(better)) = those(&own, project, song) {
                own = better;
            }
            if !named.is_empty()
                && let Ok(Some(better)) = in_bar_1(&own, &named, project, song)
            {
                own = better;
            }
        }
        own
    };
    let out: Vec<Edit> = found.iter().map(put).collect();
    if out == found {
        return answer;
    }
    let edits = out.into_iter().map(|raw| json::dumps(&Value::Object(raw), PLAIN));
    Some(said).filter(|said| !said.is_empty()).into_iter().chain(edits).collect::<Vec<_>>().join("\n")
}

/// A move of all clips of a track as one of those that the last edits put there. None: it stays as it is.
fn those(raw: &Edit, project: &Project, song: &Row) -> Result<Option<Edit>, Wrong> {
    let names = tracks_of(raw, song)?;
    let put = song.get("put").and_then(Value::as_object);
    let place = |name: &String| put.and_then(|put| put.get(name)).and_then(pair);
    let (Some(places), false) =
        (names.iter().map(place).collect::<Option<Vec<_>>>(), py::yes(raw, "clip") || py::yes(raw, "bars"))
    else {
        return Ok(None);
    };
    let mut some: Vec<i64> = Vec::new();
    for (name, (first, last)) in names.iter().zip(places) {
        let bars: Vec<i64> =
            clips(project, name).into_iter().map(|clip| bar_and_beat(number(clip, "start")).0).collect();
        let there: Vec<i64> = bars.iter().copied().filter(|bar| (first..=last).contains(bar)).collect();
        if there.is_empty() || there.len() == bars.len() {
            return Ok(None);
        }
        some.extend(there);
    }
    Ok(some.iter().min().zip(some.iter().max()).map(|(first, last)| {
        let mut out = raw.clone();
        out.insert("bars".into(), json!([first, last]));
        out
    }))
}

/// A move inside the bar that the clips begin in as one to the same beat of bar 1, if they begin near the start of the song.
fn in_bar_1(raw: &Edit, named: &[f64], project: &Project, song: &Row) -> Result<Option<Edit>, Wrong> {
    let mut first = f64::INFINITY;
    for name in &tracks_of(raw, song)? {
        first = taken(project, name, raw, song)?.map_or(first, |span| first.min(number_of(&span.begin)));
    }
    let to = match given(raw, "to") {
        Some(to) => Some(beat_of(to)?),
        None => raw.get("by").and_then(Value::as_f64).map(|by| first + by),
    };
    let Some(to) = to.filter(|to| to.is_finite()) else { return Ok(None) };
    let (own, (bar, beat)) = (bar_and_beat(first).0, bar_and_beat(to));
    if !(2..=NEAR_THE_START).contains(&own) || bar != own || !named.contains(&beat) {
        return Ok(None);
    }
    let mut out: Edit = raw.iter().filter(|(k, _)| !matches!(k.as_str(), "to" | "by")).map(both).collect();
    out.insert("to".into(), if beat.fract() == 0.0 { json!([1, beat as i64]) } else { json!([1, beat]) });
    Ok(Some(out))
}

/// A name for one of several places.
fn says(raw: &Edit) -> String {
    match given(raw, "to") {
        Some(to) => match beat_of(to) {
            Ok(to) => {
                let (bar, beat) = bar_and_beat(to);
                format!("start on beat {} of bar {bar}", short_beat(beat))
            }
            Err(_) => json::dumps(to, PLAIN),
        },
        None => raw.get("by").and_then(Value::as_f64).map(far).unwrap_or_default(),
    }
}

/// The beats that a message names: "beats 2, 3 and 4", "different beats in the first measure: 2, 3, 4".
fn beats_said(message: &str) -> Vec<f64> {
    let Some(found) = rx!(r"(?i)\bbeats?\b").find(message) else { return vec![] };
    const SOME: &str = r"\d+(?:\.\d+)?|one|two|three|four|first|second|third|fourth";
    let before = rx!(format!(r"(?i)\b({SOME})\s*$")).find(&message[..found.start()]).map(|m| m.at(1).to_owned());
    let bars = rx!(
        r"(?i)\b(?:bars?|measures?)\s+\d+|\b(?:first|second|third|fourth|\d+(?:st|nd|rd|th)?)\s+(?:bars?|measures?)"
    );
    let rest = bars.sub(&message[found.end()..], |_| " ".into());
    let rest = rx!(format!(r"(?i)\b({SOME})\b")).all(&rest).iter().map(|m| m.at(1).to_owned()).collect::<Vec<_>>();
    let number = |word: String| {
        let low = word.to_lowercase();
        let own = WORDS.iter().find(|(name, _)| *name == low).map(|(_, n)| f64::from(*n));
        own.or_else(|| py::float(&py::digits(&word)))
    };
    before.into_iter().chain(rest).filter_map(number).collect()
}

// ---- back ---------------------------------------------------------------------------------------------------------------

/// The last move that is in the song and wasn't taken back: {"id", "edits"}. `turns`: those that changed something and stand, the
/// oldest first.
pub fn last_moved(turns: &[Row]) -> Option<Row> {
    let all: Vec<Edit> = turns.iter().flat_map(|turn| rows(turn, "edits")).collect();
    let gone: Vec<&Value> = all.iter().filter_map(|edit| edit.get("back")).collect();
    turns.iter().rev().find_map(|turn| {
        let mut its = rows(turn, "edits");
        its.retain(|e| (is(e, "shift") || is(e, "move")) && !e.contains_key("back") && !py::yes(e, "copy"));
        let id = turn.get("id")?;
        let there = !its.is_empty() && !gone.contains(&id);
        there.then(|| Row::from_iter([("id".to_owned(), id.clone()), ("edits".to_owned(), json!(its))]))
    })
}

/// The bars in which the last edits put clips, for each of these tracks: {"Vox": [2, 10]}. `turns`: those that stand, the oldest
/// first.
pub fn put_there(turns: &[Row], tracks: &[String]) -> Row {
    let mut out = Row::new();
    for turn in turns.iter().rev() {
        let mut found: Vec<(String, i64, i64)> = Vec::new();
        for edit in rows(turn, "edits") {
            let whole = |name: &str| edit.get(name).and_then(Value::as_i64);
            let bars = |name: &str| edit.get(name).and_then(pair);
            let place = match edit.get("do").and_then(Value::as_str).unwrap_or("") {
                "copy" | "move" => bars("bars").zip(whole("goal")).map(|((a, b), goal)| (goal, goal + b - a)),
                "repeat" => whole("goal").zip(bars("into")).map(|(goal, (_, last))| (goal, last)),
                "shift" if edit.contains_key("from") => {
                    let by = beats(&edit, "beats");
                    let last = ((beats(&edit, "until") + by) / BAR * 1e6).round_ties_even() / 1e6;
                    Some((bar_and_beat((beats(&edit, "from") + by).max(0.0)).0, last.ceil() as i64))
                }
                _ => None,
            };
            let Some((first, last)) = place else { continue };
            match found.iter_mut().find(|(name, ..)| name == track_of(&edit)) {
                Some((_, low, high)) => (*low, *high) = (first.min(last).min(*low), first.max(last).max(*high)),
                None => found.push((track_of(&edit).to_owned(), first.min(last), first.max(last))),
            }
        }
        for (name, first, last) in found {
            if tracks.contains(&name) && !out.contains_key(&name) {
                out.insert(name, json!([first, last]));
            }
        }
    }
    out
}

/// The last move the other way round, for each track that it moved.
fn taken_back(project: &Project, song: &Row) -> Result<Vec<Edit>, Wrong> {
    let last = song.get("moved").and_then(Value::as_object).filter(|last| !last.is_empty());
    let last = last.ok_or_else(|| Wrong::never("there is no move to take back"))?;
    let mut out = Vec::new();
    for edit in rows(last, "edits").iter().rev() {
        let name = track_of(edit);
        if words::track(song, name).is_none() {
            return Err(Wrong::never(format!("the last move was of {name}, and there is no such track now")));
        }
        let (from, until, by) = (beats(edit, "from"), beats(edit, "until"), beats(edit, "beats"));
        let (begin, until, by) = match edit.get("bars").and_then(pair).filter(|_| is(edit, "move")) {
            Some((a, b)) => {
                let goal = edit.get("goal").and_then(Value::as_i64).unwrap_or(a);
                ((a - 1) as f64 * BAR, b as f64 * BAR, (goal - a) as f64 * BAR)
            }
            None => (from.max(-by), until, by),
        };
        let there =
            |clip: &&Value| begin + by - 1e-4 <= number(clip, "start") && number(clip, "end") <= until + by + 1e-4;
        let some: Vec<&Value> = clips(project, name).into_iter().filter(there).collect();
        let span = Taken::of(&some)
            .ok_or_else(|| Wrong::never(format!("the clips of {name} are not where the last move put them")))?;
        let mut lost = Vec::new();
        if let Some(first) = edit.get("over").and_then(Value::as_array).and_then(|over| over.first()) {
            lost.push(format!("the clip from {} had lost a piece to that move", place(number_of(first))));
        }
        if is(edit, "shift") && from + by < -1e-6 {
            lost.push("its first beats had been cut off by that move".into());
        }
        let mut more = Row::from_iter([("back".to_owned(), last.get("id").cloned().unwrap_or_default())]);
        if !lost.is_empty() {
            let lost = format!("{}, and only Undo on that message brings it back", lost.join(" and "));
            more.insert("lost".into(), lost.into());
        }
        out.push(made(name, span, -by, project, &more));
    }
    Ok(out)
}
