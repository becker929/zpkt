//! What the model behind `zpkt daw chat` reads, and what its answer means (`crate::chat`).
//!
//! **It reads three things**: rules that are always the same (`RULES`), the song in one line a track (`told`), and the
//! messages. No path, no device, no note and no sound is in it, and not the song's own name.
//!
//! **It answers with edits**, one JSON object on a line, in the form of `zpkt_words::orders`. An edit may name a rule in place
//! of a track ("every clap that plays in bars 33 to 64"): then `spread_out` finds the tracks. A quick model makes mistakes when
//! it has to go through a long song itself.

use std::collections::{BTreeSet, HashSet};
use std::sync::LazyLock;

use serde::de::{Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::{Value, json};
use zpkt_base::json::{PLAIN, dumps};
use zpkt_base::project::{get, list, number, text};
use zpkt_project::knobs::is_plugin;
use zpkt_project::{names, substitute};
use zpkt_words::message::Message;
use zpkt_words::orders::{self, Edit};
use zpkt_words::rx::Rx;
use zpkt_words::words::BAR;
use zpkt_words::{Project, Row, planlog, project, py, rx, say};

use crate::ears::{self, pair, pairs};
use crate::{Wrong, called, checks, hears, kinds};

/// A fader that is all the way down, where levels are compared.
const SILENT: f64 = -200.0;
/// Questions that one message becomes.
const MOST_PARTS: usize = 8;
/// Sentences: a message with fewer is as quick in one question.
const APART_FROM: usize = 3;
/// Stretches of bars that are told of a track (`planlog`).
const SPANS: usize = 12;
const MOST_NAMES: usize = 24;
/// Meanings of one message that are offered.
pub const MOST_READINGS: usize = 4;
/// Letters of the name of one.
const LONGEST: usize = 80;
/// Bars that a card plays at most, where the person listens to so many.
pub const MOST_LISTENED: i64 = 8;

pub const RULES: &str = include_str!("rules.txt");
/// What `RULES` goes on with where the versions get names (`crate::called`).
const NAMING: &str = "\n
Give what you make a name. Write it on a line of its own before the edits: {\"do\":\"name\",\"says\":\"Tighter low end\"}. It has 1 to 4
words and 28 letters or fewer, and tells what the person hears, not which knob moves. When you send several meanings, each has its own name,
right after its line {\"do\":\"reading\"}, and no two are alike. An answer without edits has none.";
/// What zpkt does by itself. Its page sends such a line back to it (`Turn::more`, "then"), so only where versions get names.
const ITSELF: &str = "\n
The person listens in zpkt, which plays, loops and solos by itself. It never needs an edit for that. When a message, or a part of it, only
wants to hear something, write what zpkt shall do on a line of its own, after the edits if there are any: {\"do\":\"zpkt\",\"say\":\"loop bars 9 to 16\"}.
\"say\" is one of: \"play from bar 9\", \"loop bars 9 to 16\", \"solo Kick and Clap\", \"unsolo\". Never copy, move, repeat or mute anything so that
the person can hear it. \"Loop bars 1 to 8 four times\" asks for copies, so that is an edit. zpkt also has \"undo\", which only the person types.";
/// How the versions of a vague message differ: each goes about it in another way.
pub const WAYS: [&str; 3] = [
    "with levels, the plainest way to get what the person wants",
    "with effects, width or EQ more than with levels",
    "by what plays when: mutes, cuts and fades more than levels",
];
const KINDS: [&str; 13] =
    ["level", "pan", "send", "send_off", "eq", "mute", "unmute", "cut", "fade", "fade_in", "fade_out", "copy", "move"];
const FIELDS: [&str; 15] = [
    "do", "track", "tracks", "return", "by", "to", "from", "side", "far", "far_by", "hz", "db", "band", "goal", "bars",
];

// ---- the song ---------------------------------------------------------------------------------------------------------

/// The rules, with those on names and on zpkt itself where `named`, which the page is.
pub fn rules(named: bool) -> &'static str {
    static BOTH: LazyLock<String> = LazyLock::new(|| format!("{RULES}{NAMING}{ITSELF}"));
    if named { &BOTH } else { RULES }
}

/// How each version goes about it that a message asks for by itself ("three options").
pub fn option(n: usize, many: usize) -> String {
    format!(
        "make only option {n} of the {many} that the message asks for. Each option is another one, and others make those"
    )
}

/// The song as `told` and `spread_out` take it. A track whose name doesn't say what it is has the part "other". "heard" are
/// the bars where a track is heard, "hush" says why it never is, and "empty" that nothing could be (`crate::ears`). "plugs" are
/// the names of its plug-ins, for `crate::knobs`: `told` leaves them out, so they stay on this machine. "was" is the name that a track had before, for
/// `crate::tracks`.
pub fn state(project: &Project) -> Row {
    let mut song = planlog::state(project);
    let rows = song.get_mut("tracks").and_then(Value::as_array_mut);
    let known = ears::heard(project).into_iter().zip(plugs(project)).zip(project.tracks());
    for (t, ((ears, plugs), own)) in rows.into_iter().flatten().filter_map(Value::as_object_mut).zip(known) {
        if !py::yes(t, "role") {
            t.insert("role".into(), "other".into());
        }
        t.insert("heard".into(), json!(ears::spans(&ears.bars)));
        t.insert("hush".into(), ears.why.into());
        t.insert("empty".into(), ears.empty.into());
        t.insert("plugs".into(), plugs.into());
        if let Some(was) = own.get("was") {
            t.insert("was".into(), was.clone());
        }
    }
    song
}

/// The names of each track's plug-ins. One that stands in for a device of Live's goes by both names.
fn plugs(project: &Project) -> Vec<Vec<String>> {
    let name = |device: &Value| text(device, "name").to_owned();
    let own = |t: &Value| list(t, "devices").iter().filter(|device| is_plugin(device)).map(name).collect();
    let mut out: Vec<Vec<String>> = project.tracks().iter().map(own).collect();
    for row in substitute::table(project).unwrap_or_default() {
        let Some(at) = names::in_set(project, text(&row, "track")) else { continue };
        let of = list(&project.tracks()[at], "devices").iter().find(|device| device["index"] == row["index"]);
        let stands: Vec<String> = list(&row, "with").iter().filter(|one| one.get("path").is_some()).map(name).collect();
        if let Some(of) = of.filter(|_| !stands.is_empty()) {
            out[at].push(name(of));
            out[at].extend(stands);
        }
    }
    out
}

pub fn tracks(song: &Row) -> &[Value] {
    song.get("tracks").and_then(Value::as_array).map(Vec::as_slice).unwrap_or_default()
}

/// The first track of this name.
pub fn track<'a>(song: &'a Row, name: &str) -> Option<&'a Value> {
    tracks(song).iter().find(|t| text(t, "name") == name)
}

fn bars_of(song: &Row) -> i64 {
    song.get("bars").and_then(Value::as_i64).unwrap_or(1)
}

fn returns(song: &Row) -> Vec<&str> {
    tracks(song).iter().filter(|t| text(t, "kind") == "return").map(|t| text(t, "name")).collect()
}

/// Format a single track summary line for `told`.
fn format_track_line(t: &Value, returns: &[&str]) -> String {
    let level = get(t, "db").as_f64().map_or("silent".to_owned(), |db| format!("{} dB", py::g(db)));
    let pan = get(t, "pan").as_f64().unwrap_or(0.0);
    let side = if pan < 0.0 { "left" } else { "right" };
    let side = if pan == 0.0 { String::new() } else { format!(", pan {:.0}% {side}", pan.abs() * 100.0) };
    let sends = returns.iter().zip(list(t, "sends")).filter_map(|(name, db)| Some((name, sent(db)?)));
    let sends: String = sends.map(|(name, db)| format!(", {name} {}", py::g(db))).collect();
    let part = if text(t, "kind") == "group" { "group of tracks" } else { text(t, "role") };
    let into = Some(text(t, "into")).filter(|into| !matches!(*into, "" | "main" | "none"));
    let into = into.map_or_else(String::new, |into| format!(", in {into}"));
    let what = [("volume", "its level moves"), ("pan", "its pan moves"), ("on", "muted in some bars")];
    let moves = what.iter().filter(|(name, _)| list(t, "moves").iter().any(|own| own == name));
    let moves: String = moves.map(|(_, says)| format!(", {says}")).collect();
    let hush = text(t, "hush");
    let there = pairs(get(t, if hush.is_empty() { "heard" } else { "plays" }));
    let hush = if hush.is_empty() { String::new() } else { format!(", NOT HEARD ({hush})") };
    let bars: Vec<String> = there.iter().take(SPANS).map(|(a, b)| format!("{a}-{b}")).collect();
    let bars = if bars.is_empty() { String::new() } else { format!(", bars {}", bars.join(" ")) };
    format!("{} ({part}): {level}{side}{sends}{into}{moves}{hush}{bars}", text(t, "name"))
}

/// The song in one line a track, so that no question is needed to look at it.
pub fn told(song: &Row) -> String {
    let returns = returns(song);
    let main = tracks(song).iter().find(|t| text(t, "kind") == "main").map_or("Main", |t| text(t, "name"));
    let tempo = song.get("tempo").and_then(Value::as_f64).unwrap_or(0.0);
    let names = if returns.is_empty() { "none".to_owned() } else { returns.join(", ") };
    let mut out = vec![
        format!("SONG: {} BPM, {} bars", py::g(tempo), bars_of(song)),
        format!("RETURNS: {names}. The master is {main}."),
        "TRACKS:".to_owned(),
    ];
    for t in tracks(song).iter().filter(|t| !matches!(text(t, "kind"), "return" | "main")) {
        out.push(format_track_line(t, &returns));
    }
    out.join("\n")
}

/// "17 to 32".
pub fn span() -> &'static Rx {
    rx!(r"\b(\d+)\s*(?:-|\x{2013}|to|through|until)\s*(\d+)\b")
}

/// The places "17 to 32" of a text.
pub fn places(text: &str) -> Vec<(i64, i64)> {
    let found = span().all(text);
    let bar = |digits: &str| py::digits(digits).parse().ok();
    found.iter().filter_map(|m| Some((bar(m.at(1))?, bar(m.at(2))?))).collect()
}

/// What is heard in the bars that the message names: a quick model overlooks it in a long list.
fn ears_of(message: &str, song: &Row, more: impl IntoIterator<Item = (i64, i64)>) -> String {
    let mut out: Vec<String> = Vec::new();
    for (first, last) in places(message).into_iter().chain(more) {
        if !(1 <= first && first <= last && last <= bars_of(song)) {
            continue;
        }
        let names = ears::at(song, first, last);
        let more = names.len().saturating_sub(MOST_NAMES);
        let more = if more > 0 { format!(" and {more} more") } else { String::new() };
        let all = names.iter().take(MOST_NAMES).cloned().collect::<Vec<_>>().join(", ");
        let all = if all.is_empty() { "nothing" } else { &all };
        let one = format!("Heard in bars {first} to {last}: {all}{more}.");
        if !out.contains(&one) {
            out.push(one);
        }
    }
    out.join("\n")
}

const PART: &str =
    r"pre-?chorus|chorus|verse|bridge|break(?:down)?|drop|build(?:-?up)?|hook|intro|outro|interlude|solo|groove|ending";
const NTH: [(&str, i64); 8] =
    [("first", 1), ("second", 2), ("third", 3), ("fourth", 4), ("1st", 1), ("2nd", 2), ("3rd", 3), ("4th", 4)];

/// "the drop is bars 33 to 64", "intro 1-16, second drop: 97-128", "bars 33 to 64 are the drop".
static NAMED: LazyLock<[Rx; 3]> = LazyLock::new(|| {
    let nth = NTH.map(|(word, _)| word).join("|");
    let part = format!(r"(?:(?P<nth>{nth})\s+)?(?P<part>{PART})(?:\s+(?P<n>\d)(?!\s*(?:-|\x{{2013}}|to|db)))?");
    let bars = r"(?P<a>\d+)\s*(?:-|\x{2013}|to|through|until)\s*(?P<b>\d+)(?!\s*(?:\.\d|db|hz|k\b|%|ms|bpm))";
    [
        format!(r"\b{part}\s*(?:(?:is|are|=|:|,|\(|runs?|goes|lasts)\s*)?(?:(?:from|in|at|over)\s+)?bars?\s+{bars}"),
        format!(r"\b{part}\s*(?:(?:is|=|:|\()\s*)?{bars}"),
        format!(r"\bbars?\s+{bars}\s*(?:is|are|=|:|\()\s*(?:the\s+|my\s+)?{part}\b"),
    ]
    .map(|rule| Rx::new(format!("(?i){rule}")))
});

/// The parts of the song whose bars this message tells: "drop 2", 97 to 128.
pub fn parts_named(asked: &str, bars: i64) -> Row {
    let mut out = Row::new();
    for m in NAMED.iter().flat_map(|rule| rule.all(asked)) {
        let bar = |name: &str| py::digits(m.name(name).unwrap_or("")).parse::<i64>().unwrap_or(0);
        let nth = m.name("nth").map(str::to_lowercase);
        let nth = NTH.iter().find(|(word, _)| nth.as_deref() == Some(*word)).map(|(_, n)| *n);
        let (first, last) = (bar("a"), bar("b"));
        if !(1 <= first && first < last && last <= bars) {
            continue;
        }
        let name = m.name("part").unwrap_or("").to_lowercase();
        let name = match m.name("n").map(|n| py::digits(n).into_owned()).or(nth.map(|n| n.to_string())) {
            Some(n) => format!("{name} {n}"),
            None => name,
        };
        out.entry(name).or_insert(json!([first, last]));
    }
    out
}

/// The parts of the song that this message is about, each with the bars that the person gave for it some time ago.
pub fn places_of(message: &str, song: &Row) -> Vec<(String, (i64, i64))> {
    let its = checks::song_of(song);
    if its.sections.is_empty() || !parts_named(message, bars_of(song)).is_empty() {
        return vec![];
    }
    let meant = Message::new(&its, message).sections;
    its.sections.iter().filter(|(_, bars)| meant.contains(bars)).cloned().collect()
}

/// Who says what: "user" or "assistant".
pub type Said = (&'static str, String);

/// The earlier messages with what came of them, and then this one, which stands apart. `before`: "message", "edits" and
/// "said" of each. `tells`: what may leave this machine (`daw_chat_tells`).
/// `who` answers: what others answered is a report to it.
pub fn question(message: &str, before: &[Row], song: &Row, tells: &[String], who: &str) -> (Vec<Said>, String) {
    let came = |row: &Row| match reported(row, tells, who) {
        Some(report) => [("user", report), ("assistant", "(noted)".to_owned())],
        None => [("user", py::said(row, "message")), ("assistant", came_of(row, tells))],
    };
    let earlier = before.iter().flat_map(came);
    let places = places_of(message, song);
    let mut ears: Vec<String> = places.iter().map(|(name, (a, b))| format!("The {name} is bars {a} to {b}.")).collect();
    ears.extend(Some(ears_of(message, song, places.into_iter().map(|(_, bars)| bars))).filter(|ears| !ears.is_empty()));
    let ears = ears.join("\n");
    let now = if ears.is_empty() { message.to_owned() } else { format!("{message}\n({ears})") };
    (earlier.collect(), now)
}

/// Clips that are told of one track.
const MOST_CLIPS: usize = 12;
/// Tracks whose clips are told.
pub const MOST_TRACKS: usize = 8;

pub fn short_beat(x: f64) -> String {
    py::g(py::round(x, 3))
}

/// A beat of the song as bar and beat, both from 1.
pub fn bar_and_beat(beat: f64) -> (i64, f64) {
    let beat = py::round(beat, 3);
    let bar = (beat / BAR).floor();
    (bar as i64 + 1, py::round(beat - bar * BAR + 1.0, 3))
}

/// Where the clips of a track begin and end: "Vox: [1,1] to [8,1.19], [69,1] to the end of bar 76". Of many the first and the
/// last ones.
pub fn clips_told(project: &Project, name: &str) -> String {
    let track = project.tracks().iter().find(|t| text(t, "name") == name);
    let mut some: Vec<&Value> =
        track.into_iter().flat_map(|t| list(t, "clips")).filter(|clip| !py::truthy(get(clip, "off"))).collect();
    some.sort_by(|a, b| number(a, "start").total_cmp(&number(b, "start")));
    let one = |clip: &&Value| {
        let ((bar, beat), (to, its)) = (bar_and_beat(number(clip, "start")), bar_and_beat(number(clip, "end")));
        let until =
            if its == 1.0 { format!("the end of bar {}", to - 1) } else { format!("[{to},{}]", short_beat(its)) };
        format!("[{bar},{}] to {until}", short_beat(beat))
    };
    let mut told: Vec<String> = some.iter().map(one).collect();
    if told.len() > MOST_CLIPS {
        let few = MOST_CLIPS / 2;
        let more = format!("{} more", told.len() - 2 * few);
        told.splice(few..told.len() - few, [more]);
    }
    format!("{name}: {}", if told.is_empty() { "no clips".to_owned() } else { told.join(", ") })
}

/// Where the clips are, for the tracks that the message is about: those that it names, or else those of the last edit. If there are
/// neither, those that are heard with a clip in its bars.
pub fn clips_of(message: &str, project: &Project, song: &Row) -> String {
    let kind = |name: &str| tracks(song).iter().rfind(|t| text(t, "name") == name).map_or("", |t| text(t, "kind"));
    let its = checks::song_of(song);
    let said = Message::new(&its, message);
    // "starting" is no slip for a track called Strings
    let hits = said.hits.iter().filter(|hit| !said.text[hit.begin..hit.end].to_lowercase().starts_with("start"));
    let named: Vec<&str> = hits
        .flat_map(|hit| hit.names.iter().map(String::as_str))
        .filter(|name| matches!(kind(name), "audio" | "midi" | "group"))
        .collect();
    let lately = song.get("lately").and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str);
    let some = if named.is_empty() { lately.filter(|name| !kind(name).is_empty()).collect() } else { named };
    let mut names: Vec<String> = Vec::new();
    for name in some {
        names.extend(if kind(name) == "group" { members(song, name) } else { vec![name.to_owned()] });
    }
    if names.is_empty() && !rx!(r"(?i)\bclips?\b|\bcopies\b").has(message) {
        return String::new(); // all of a part of the song: the bars are enough for that
    }
    if names.is_empty() {
        let mut spans = places(message);
        let one = rx!(r"(?i)\b(?:bar|measure) (\d+)\b").all(message);
        spans.extend(one.iter().filter_map(|m| py::digits(m.at(1)).parse().ok()).map(|bar: i64| (bar, bar)));
        let (first, last) = spans.into_iter().find(|(a, b)| 1 <= *a && a <= b).unwrap_or((1, bars_of(song)));
        let there = |t: &&Value| py::truthy(get(t, "heard")) && ears::within(get(t, "plays"), first, last);
        names = tracks(song).iter().filter(there).map(|t| text(t, "name").to_owned()).collect();
    }
    let mut seen = HashSet::new();
    names.retain(|name| seen.insert(name.clone()) && matches!(kind(name), "audio" | "midi"));
    let mut lines = vec!["THE CLIPS now, each from [bar, beat] to where it ends:".to_owned()];
    lines.extend(names.iter().take(MOST_TRACKS).map(|name| clips_told(project, name)));
    if names.is_empty() {
        lines.push("none".into());
    }
    if names.len() > MOST_TRACKS {
        lines.push(format!("and {} more tracks with clips", names.len() - MOST_TRACKS));
    }
    lines.join("\n")
}

fn written(edits: &[Edit], tells: &[String]) -> String {
    let one = |edit: &Edit| py::dumps(&Value::Object(plainly(&kinds::told(edit, tells))));
    edits.iter().map(one).collect::<Vec<_>>().join("\n")
}

/// The rows of a list in a row.
pub fn rows(row: &Row, name: &str) -> Vec<Row> {
    row.get(name).and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_object).cloned().collect()
}

/// An earlier message that went to several models, or to another one than this. A model takes what stands as its own answer for its
/// own words, so it hears of the others by name, in one report. None: this model alone answered.
fn reported(row: &Row, tells: &[String], who: &str) -> Option<String> {
    let mut replies = rows(row, "replies");
    replies.retain(|reply| !passed(reply) || py::said(reply, "by") == who); // who only passed it on has no part in it
    let own = |reply: &Row| [who, "zpkt"].contains(&py::said(reply, "by").as_str());
    if replies.is_empty() || replies.iter().all(own) {
        return None;
    }
    let of = |row: &Row| {
        let by = row.get("by").and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str);
        by.map(|by| if by == who { "you" } else { name_of(by) }).collect::<Vec<_>>().join(" and ")
    };
    let mut out = vec![format!(
        "{}\n\n(Several models answer the person's messages. This is what came of that one, as a report. None of it is asked of you.",
        py::said(row, "message")
    )];
    let (versions, kept) = (rows(row, "versions"), py::said(row, "kept"));
    let called =
        |row: &Row| Some(py::said(row, "called")).filter(|own| !own.is_empty()).unwrap_or_else(|| "a change".into());
    for one in &versions {
        out.push(format!("Offered by {}: \"{}\"\n{}", of(one), called(one), written(&rows(one, "edits"), tells)));
    }
    if versions.is_empty() && py::yes(row, "edits") {
        out.push(format!("Made by {}: \"{}\"\n{}", of(row), called(row), written(&rows(row, "edits"), tells)));
    }
    for reply in replies.iter().filter(|reply| !py::yes(reply, "made") && py::yes(reply, "said")) {
        let words = py::first(&py::spaced(&py::said(reply, "said")), 300).replace('"', "'");
        let by = py::said(reply, "by");
        out.push(format!("{} answered in words: \"{words}\"", if by == who { "You" } else { name_of(&by) }));
    }
    let own_version = versions.iter().find(|one| py::said(one, "name") == kept);
    let kept_edits = match own_version {
        Some(one) => rows(one, "edits"),
        None if kept == "after" => rows(row, "edits"),
        None => vec![],
    };
    let own = own_version.map(called);
    let since = crate::time::since(&kept_edits);
    out.push(match own.or_else(|| (kept == "after").then(|| called(row))) {
        Some(own) => format!("\"{own}\" is in the song.){since}"),
        None => "None of it is in the song.)".into(),
    });
    Some(out.join("\n"))
}

/// Do these words of a model say that it can't tell what is meant? A question back does not, and neither does "that can't be done".
pub fn unsure(said: &str) -> bool {
    let said = said.replace('\u{2019}', "'");
    rx!(
        r"(?ix)\b(?: unsure | uncertain | unclear | ambiguous | no\ idea | hard\ to\ (?:tell|say)
            | (?:not|n't)\ (?:\w+\ )?(?:sure|certain|clear)
            | (?:can't|cannot|can\ not|couldn't|could\ not)\ (?:\w+\ )?(?:tell|say|know|work\ out|make\ out|figure|be\ sure|understand)
            | (?:don't|do\ not|didn't|did\ not)\ (?:\w+\ )?(?:know|understand)
        )\b"
    )
    .has(&said)
}

/// A reply that went on to the next model. The one that got it answers in its place.
pub fn passed(reply: &Row) -> bool {
    py::yes(reply, "passed")
}

fn name_of(by: &str) -> &str {
    match crate::chat::Who::of(by) {
        Some(who) => who.name(),
        None => by,
    }
}

/// The answer to an earlier message, and which of it is in the song, so that "like C, but less" is understood.
fn came_of(row: &Row, tells: &[String]) -> String {
    let (kept, versions, edits) = (py::said(row, "kept"), rows(row, "versions"), rows(row, "edits"));
    if py::yes(row, "solos") {
        return "(The person listened to tracks alone. Nothing was changed.)".into();
    }
    if py::yes(row, "here") {
        // what was measured stays here
        let back = !edits.is_empty() && kept == "before";
        return hears::left_here(&edits) + if back { "\n(The person took this back.)" } else { "" };
    }
    let written = |edits: &[Edit]| written(edits, tells);
    if !versions.is_empty() {
        let each = versions.iter().map(|v| {
            let says = Some(py::said(v, "says")).filter(|says| !says.is_empty());
            let says = says.map_or_else(String::new, |says| format!(" ({says})"));
            let called = Some(py::said(v, "called")).filter(|called| !called.is_empty());
            let called = called.map_or_else(String::new, |called| format!(", \"{called}\""));
            format!("Version {}{called}{says}:\n{}", py::said(v, "name"), written(&rows(v, "edits")))
        });
        let made = match kept.as_str() {
            "" | "now" => "None of them is made.".to_owned(),
            kept => format!("The person took {kept}, and it is made."),
        };
        let kept_edits = versions
            .iter()
            .find(|v| py::said(v, "name") == kept)
            .map(|v| rows(v, "edits"))
            .unwrap_or_default();
        let since = crate::time::since(&kept_edits);
        return format!("(Offered to choose from. {made})\n{}{since}", each.collect::<Vec<_>>().join("\n"));
    }
    if !edits.is_empty() && kept == "before" {
        return format!("{}\n(The person took this back. The song is as it was before.)", written(&edits));
    }
    if !edits.is_empty() {
        // what the sound said of an edit stays here
        let measured =
            rx!(r"(?i)Bars? \d+(?: to \d+)? (?:(?:is|are) silent, before and after|sounds? the same as before)\.");
        let why = measured.sub(&py::said(row, "silent"), |_| String::new());
        let why = Some(why.trim()).filter(|why| !why.is_empty());
        let why = why.map_or_else(String::new, |why| format!("\n(Nobody hears that. {why})"));
        return written(&edits) + &why + &crate::time::since(&edits);
    }
    let own = rows(row, "replies")
        .iter()
        .find(|reply| !passed(reply))
        .map(|reply| py::said(reply, "said"))
        .unwrap_or_default();
    let said = [own, py::said(row, "said"), "(nothing was changed)".to_owned()];
    said.into_iter().find(|text| !text.is_empty()).unwrap_or_default()
}

/// An edit as the model writes it: it has no word for a unit.
pub fn plainly(edit: &Edit) -> Edit {
    edit.iter().filter(|(name, _)| *name != "unit").map(|(name, value)| (name.clone(), value.clone())).collect()
}

pub fn sentences(message: &str) -> Vec<String> {
    let parts = rx!(r"(?<=[.!?])\s+|;\s+|\n+").split(message);
    parts.into_iter().map(|part| part.trim().to_owned()).filter(|part| !part.is_empty()).collect()
}

/// A long message as the parts that are asked about side by side, which halves the wait. Neighbours stay together where there
/// are too many. A short message is one part.
pub fn parts_of(message: &str) -> Vec<String> {
    let some = sentences(message);
    let n = some.len();
    if n < APART_FROM {
        return vec![message.to_owned()];
    }
    let most = n.min(MOST_PARTS);
    (0..most).map(|i| some[n * i / most..n * (i + 1) / most].join("; ")).collect()
}

// ---- the answer -------------------------------------------------------------------------------------------------------

/// What is said twice in one rule counts twice: `"not_role"` and once more `"not_role"` means both of them.
struct Held(Value);

impl<'de> Deserialize<'de> for Held {
    fn deserialize<D: Deserializer<'de>>(from: D) -> Result<Held, D::Error> {
        struct Any;
        impl<'de> Visitor<'de> for Any {
            type Value = Value;
            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("some JSON")
            }
            fn visit_bool<E>(self, x: bool) -> Result<Value, E> {
                Ok(x.into())
            }
            fn visit_i64<E>(self, x: i64) -> Result<Value, E> {
                Ok(x.into())
            }
            fn visit_u64<E>(self, x: u64) -> Result<Value, E> {
                Ok(x.into())
            }
            fn visit_f64<E>(self, x: f64) -> Result<Value, E> {
                Ok(x.into())
            }
            fn visit_str<E>(self, x: &str) -> Result<Value, E> {
                Ok(x.into())
            }
            fn visit_unit<E>(self) -> Result<Value, E> {
                Ok(Value::Null)
            }
            fn visit_seq<A: SeqAccess<'de>>(self, mut all: A) -> Result<Value, A::Error> {
                let mut out = Vec::new();
                while let Some(Held(one)) = all.next_element()? {
                    out.push(one);
                }
                Ok(out.into())
            }
            fn visit_map<A: MapAccess<'de>>(self, mut all: A) -> Result<Value, A::Error> {
                let mut out = Row::new();
                while let Some((key, Held(value))) = all.next_entry::<String, Held>()? {
                    let both = ["role", "not_role", "but_not", "sends_to", "not_sent_to"].contains(&key.as_str());
                    let value = match out.get(&key).filter(|_| both) {
                        Some(first) => many(Some(first)).into_iter().chain(many(Some(&value))).cloned().collect(),
                        None => value,
                    };
                    out.insert(key, value);
                }
                Ok(out.into())
            }
        }
        from.deserialize_any(Any).map(Held)
    }
}

/// Partition a parsed JSON value (either a single edit or `{"edits": [...]}`) into valid edits and broken fragments.
fn collect_json_edits(value: Value, found: &mut Vec<Edit>, broken: &mut Vec<String>) {
    let all = value.get("edits").and_then(Value::as_array).cloned().unwrap_or_else(|| vec![value]);
    for one in all {
        match one {
            Value::Object(one) if one.contains_key("do") => found.push(one),
            other => broken.push(py::first(&py::dumps(&other), 200).to_owned()),
        }
    }
}

/// Strip stray markdown code fences and bare JSON list delimiters from the non-JSON prose around edits.
fn clean_prose(words: &str) -> String {
    let cleaned = rx!(r"```\w*|(?<![^\s\[,])[\[\],]+(?![^\s\],])").sub(words, |_| " ".into());
    py::spaced(&cleaned)
}

/// The edits of an answer, its other words, and the pieces that look like an edit and can't be read. Those are told: an edit
/// that is lost in silence is worse than none.
pub fn read(answer: &str) -> (Vec<Edit>, String, Vec<String>) {
    let (mut found, mut words, mut broken, mut at) = (Vec::new(), String::new(), Vec::new(), 0);
    while let Some(start) = answer[at..].find('{').map(|n| at + n) {
        words += &answer[at..start];
        let mut some = serde_json::Deserializer::from_str(&answer[start..]).into_iter::<Held>();
        let Some(Ok(Held(value))) = some.next() else {
            at = answer[start..].find('\n').map_or(answer.len(), |n| start + n);
            broken.push(py::first(answer[start..at].trim(), 200).to_owned());
            continue;
        };
        at = start + some.byte_offset();
        collect_json_edits(value, &mut found, &mut broken);
    }
    words += &answer[at..];
    (found, clean_prose(&words), broken)
}

/// A meaning of a message: what it does, in the model's words, and the answers with its edits alone.
pub type Meaning = (String, Vec<String>);

/// What a message can mean, the best guess first. Mostly there is one, and it has no words. What stands before the first belongs to
/// each. Where a long message was asked about in parts, only one part is taken in several ways.
pub fn readings(texts: &[String]) -> Vec<Meaning> {
    let each: Vec<Vec<(String, String)>> = texts.iter().map(|text| apart(text)).collect();
    let at = each.iter().position(|some| some.len() > 1).unwrap_or(0);
    let Some(some) = each.get(at) else { return vec![(String::new(), vec![])] };
    let with = |(says, text): &(String, String)| {
        let mut all: Vec<String> = each.iter().map(|some| some[0].1.clone()).collect();
        all[at].clone_from(text);
        (says.clone(), all)
    };
    some.iter().map(with).collect()
}

/// The model's name for what an answer makes, "" without one. Where it gives several, the last one stands closest to the edits.
/// An answer in parts is named after the first.
pub fn name_in(texts: &[String]) -> String {
    let of = |text: &String| {
        let own = read(text).0.into_iter().rfind(is_name)?;
        Some(called::tidy(&py::said(&own, "says"))).filter(|name| !name.is_empty())
    };
    let mut all = texts.iter().filter_map(of);
    let Some(first) = all.next() else { return String::new() };
    if all.next().is_some() { called::tidy(&format!("{first} and more")) } else { first }
}

pub fn is_name(raw: &Edit) -> bool {
    raw.get("do").is_some_and(|does| does == "name")
}

/// What a model gives back to zpkt itself: "loop bars 9 to 16".
pub fn for_zpkt(raw: &Edit) -> Option<String> {
    raw.get("do").is_some_and(|does| does == "zpkt").then(|| py::said(raw, "say").trim().to_owned())
}

/// Every version of an answer that gives several, each as an answer of its own.
pub fn versions_in(text: &str) -> Vec<String> {
    all_apart(text).into_iter().map(|(_, text)| text).collect()
}

fn apart(text: &str) -> Vec<(String, String)> {
    let mut all = all_apart(text);
    all.truncate(MOST_READINGS);
    all
}

fn all_apart(text: &str) -> Vec<(String, String)> {
    let mut marks: Vec<(usize, usize, String, String)> = Vec::new();
    for found in rx!(r#"\{\s*"do"\s*:\s*"reading""#).all(text) {
        let mut some = serde_json::Deserializer::from_str(&text[found.start()..]).into_iter::<Value>();
        let Some(Ok(value)) = some.next() else { continue };
        // some put the edits into it
        let own = value.get("edits").filter(|own| py::truthy(own));
        let own: Vec<String> = many(own).into_iter().map(|edit| dumps(edit, PLAIN)).collect();
        let says = value.get("says").filter(|says| py::truthy(says)).map(py::text_of).unwrap_or_default();
        let says = py::first(&py::spaced(&says), LONGEST).trim_end_matches([' ', '.']).to_owned();
        marks.push((found.start(), found.start() + some.byte_offset(), says, own.join("\n")));
    }
    let Some(begin) = marks.first().map(|mark| mark.0) else { return vec![(String::new(), text.to_owned())] };
    let ends: Vec<usize> = marks[1..].iter().map(|mark| mark.0).chain([text.len()]).collect();
    let one = |((_, end, says, own), until): ((usize, usize, String, String), usize)| {
        (says, format!("{}{own}\n{}", &text[..begin], text.get(end..until).unwrap_or_default()))
    };
    marks.into_iter().zip(ends).map(one).collect()
}

/// Some hosts break the names of fields: "hz drum" for "hz", "goal:" for "goal". A name that only begins with that of a field
/// is taken for it, when that field isn't there.
fn mended(raw: &Edit) -> Edit {
    let mut out = Edit::new();
    for (key, value) in raw {
        let known = FIELDS.contains(&key.as_str());
        let close = FIELDS.iter().filter(|name| key.starts_with(**name)).max_by_key(|name| name.len());
        let close = close.filter(|close| !known && !raw.contains_key(**close));
        out.insert(close.map_or_else(|| key.clone(), |close| (*close).to_owned()), value.clone());
    }
    out
}

/// Keep only the fields known for edit kind `does` that carry non-empty values.
fn filter_known_fields(raw: &Edit, does: &str) -> Edit {
    let (must, may) = orders::fields(does).unwrap_or_default();
    let known = |name: &str| name == "do" || must.contains(&name) || may.contains(&name);
    let said = |value: &Value| !value.is_null() && value != "" && value.as_array().is_none_or(|all| !all.is_empty());
    raw.iter()
        .filter(|(name, value)| known(name) && said(value))
        .map(|(name, value)| (name.clone(), value.clone()))
        .collect()
}

/// Normalize pan fields: positive `far` gets `%`, zero `far` becomes `"center"`, and `"center"` drops `far`/`unit`.
fn normalize_pan_edit(one: &mut Edit) {
    if let Some(far) = one.get("far").filter(|far| far.is_number()).cloned() {
        if py::truthy(&far) {
            one.insert("far".into(), away(&far));
            one.insert("unit".into(), "%".into());
        } else {
            one.insert("side".into(), "center".into());
        }
    }
    if one.get("side").is_some_and(|side| side == "center") {
        one.shift_remove("far");
        one.shift_remove("unit");
    }
}

fn has_duplicate_track_name(song: &Row, name: &Value) -> bool {
    tracks(song).iter().filter(|t| &t["name"] == name).count() > 1
}

/// What the model wrote as edits that are complete, one for each track that is meant.
pub fn edits_of(raw: &Edit, song: &Row) -> Result<Vec<Edit>, Wrong> {
    let does = raw.get("do").unwrap_or(&Value::Null);
    if !does.as_str().is_some_and(|does| KINDS.contains(&does)) {
        return Err(Wrong::never(format!("there is no edit {}", py::repr_of(does))));
    }
    let mut out = Vec::new();
    if let Some(names) = raw.get("tracks").and_then(Value::as_array).filter(|all| all.iter().all(Value::is_string)) {
        // it lists them, though it was told to give a rule
        let mut seen = HashSet::new();
        for name in names.iter().filter(|name| seen.insert(name.as_str())) {
            let mut one = raw.clone();
            one.shift_remove("tracks");
            one.insert("track".into(), name.clone());
            out.extend(edits_of(&one, song)?);
        }
        return Ok(out);
    }
    for one in spread_out(&mended(raw), song)? {
        out.extend(of_a_bus(complete(&one, song)?, song));
    }
    Ok(out)
}

/// The tracks that play into a bus, also by way of another one.
pub fn members(song: &Row, bus: &str) -> Vec<String> {
    let row = |name: &str| tracks(song).iter().rfind(|t| text(t, "name") == name);
    let inside = |name: &str| {
        let (mut name, mut seen) = (name, HashSet::new());
        while let Some(t) = row(name).filter(|_| seen.insert(name)) {
            name = text(t, "into");
            if name == bus {
                return true;
            }
        }
        false
    };
    let mut names: Vec<String> = Vec::new();
    for name in tracks(song).iter().map(|t| text(t, "name")) {
        if inside(name) && !names.iter().any(|own| own == name) {
            names.push(name.to_owned());
        }
    }
    names
}

/// A bus has no clips. So where one is to be copied, moved or cut, it is done with each track that plays into it there.
fn of_a_bus(edit: Edit, song: &Row) -> Vec<Edit> {
    let row = |name: &str| tracks(song).iter().rfind(|t| text(t, "name") == name);
    let bus = track_of(&edit);
    if !matches!(edit.get("do").and_then(Value::as_str), Some("copy" | "move" | "cut"))
        || row(bus).is_none_or(|t| text(t, "kind") != "group")
    {
        return vec![edit];
    }
    let (first, last) = edit.get("bars").and_then(pair).unwrap_or((1, bars_of(song)));
    let there = |name: &String| row(name).is_some_and(|t| ears::within(get(t, "plays"), first, last));
    let one = |name: String| {
        let mut one = edit.clone();
        one.insert("track".into(), name.into());
        one
    };
    let some: Vec<Edit> = members(song, bus).into_iter().filter(there).map(one).collect();
    if some.is_empty() { vec![edit] } else { some }
}

fn complete(raw: &Edit, song: &Row) -> Result<Edit, Wrong> {
    let does = raw.get("do").and_then(Value::as_str).unwrap_or_default().to_owned();
    let mut one = filter_known_fields(raw, &does);
    if does == "eq" && one.get("bars").and_then(pair) == Some((1, bars_of(song))) {
        one.shift_remove("bars"); // what rings on after the last bar has it too
    }
    if does == "pan" {
        normalize_pan_edit(&mut one);
    }
    if does == "send" {
        one.insert("unit".into(), "db".into());
    }
    if let Some(name) = one.get("track")
        && has_duplicate_track_name(song, name)
    {
        let name = py::text_of(name);
        return Err(Wrong::new(format!("two tracks are called {name}, so nobody knows which one is meant")));
    }
    Ok(orders::checked(&Value::Object(one), song)?)
}

/// `abs` of a number: a whole one stays whole, without overflowing on `i64::MIN`.
fn away(x: &Value) -> Value {
    x.as_i64().map_or_else(|| x.as_f64().unwrap_or(0.0).abs().into(), |x| x.unsigned_abs().into())
}

// ---- a rule in place of a track -----------------------------------------------------------------------------------------

const RULE: [&str; 13] = [
    "role",
    "not_role",
    "plays_in",
    "silent_in",
    "left_over",
    "right_over",
    "louder_than",
    "quieter_than",
    "sends_to",
    "not_sent_to",
    "but_not",
    "leave_out",
    "only",
];

/// One, or each of a list. None: nothing is said.
fn many(what: Option<&Value>) -> Vec<&Value> {
    match what {
        None | Some(Value::Null) => vec![],
        Some(Value::Array(all)) => all.iter().collect(),
        Some(one) => vec![one],
    }
}

fn db(track: &Value) -> f64 {
    get(track, "db").as_f64().unwrap_or(SILENT)
}

/// A send's level, where anybody hears it.
fn sent(db: &Value) -> Option<f64> {
    db.as_f64().filter(|db| *db > -60.0)
}

fn size(what: &Value) -> Result<f64, Wrong> {
    what.as_f64().ok_or_else(|| Wrong::new(format!("{} is no number", py::repr_of(what))))
}

/// A loudness: a number, or the name of the track that has it.
fn loud(what: &Value, song: &Row) -> Result<f64, Wrong> {
    let Some(name) = what.as_str() else { return size(what) };
    let found: Vec<&Value> = tracks(song).iter().filter(|t| text(t, "name") == name).collect();
    match found.as_slice() {
        [one] => Ok(db(one)),
        found => {
            let how = if found.is_empty() { "no" } else { "more than one" };
            Err(Wrong::new(format!("this song has {how} track {}", py::repr(name))))
        }
    }
}

fn plays(track: &Value, bars: &Value) -> Result<bool, Wrong> {
    let (first, last) =
        pair(bars).ok_or_else(|| Wrong::new(format!("{} are no first and last bar", py::repr_of(bars))))?;
    let own = get(track, "plays");
    Ok(ears::within(if py::truthy(own) { own } else { get(track, "heard") }, first, last))
}

/// Return any sorted rule keys in `who` that are not part of `RULE`.
fn unknown_rule_keys(who: &Row) -> Vec<&str> {
    let wrong: BTreeSet<&str> = who.keys().map(String::as_str).filter(|key| !RULE.contains(key)).collect();
    wrong.into_iter().collect()
}

/// Split `not_role`, `leave_out`, and `but_not` into `(excluded_names_or_roles, excluded_ends)`.
fn split_exclusions(who: &Row) -> (Vec<&Value>, Vec<&Value>) {
    let (mut but, mut ends) = (many(who.get("not_role")), many(who.get("leave_out")));
    for one in many(who.get("but_not")) {
        // some write an end or a role in here
        let what = if one.is_object() { one.get("role") } else { Some(one) };
        if one == "quietest" || one == "loudest" { &mut ends } else { &mut but }.extend(many(what));
    }
    (but, ends)
}

/// Check whether `track` sends audible signal to the named return track.
fn track_matches_send(track: &Value, return_name: &Value, returns: &[&str]) -> Result<bool, Wrong> {
    let at = returns
        .iter()
        .position(|own| return_name == own)
        .ok_or_else(|| Wrong::new(format!("this song has no return {}", py::repr_of(return_name))))?;
    Ok(list(track, "sends").get(at).and_then(sent).is_some())
}

/// Evaluate whether a single audio/midi track satisfies all per-track predicates in `who`.
fn track_matches_rule(t: &Value, who: &Row, song: &Row, returns: &[&str], but: &[&Value]) -> Result<bool, Wrong> {
    let is = |own: &Value| *own == t["name"] || *own == t["role"];
    let pan = get(t, "pan").as_f64().unwrap_or(0.0) * 100.0;
    if !matches!(text(t, "kind"), "audio" | "midi")
        || who.get("role").is_some_and(|role| py::truthy(role) && !many(Some(role)).contains(&&t["role"]))
        || but.iter().any(|own| is(own))
    {
        return Ok(false);
    }
    if let Some(bars) = who.get("plays_in")
        && !plays(t, bars)?
    {
        return Ok(false);
    }
    if let Some(bars) = who.get("silent_in")
        && plays(t, bars)?
    {
        return Ok(false);
    }
    if let Some(over) = who.get("left_over")
        && pan >= -size(over)?.abs()
    {
        return Ok(false);
    }
    if let Some(over) = who.get("right_over")
        && pan <= size(over)?.abs()
    {
        return Ok(false);
    }
    if let Some(than) = who.get("louder_than")
        && db(t) <= loud(than, song)?
    {
        return Ok(false);
    }
    if let Some(than) = who.get("quieter_than")
        && db(t) >= loud(than, song)?
    {
        return Ok(false);
    }
    for name in many(who.get("sends_to")) {
        if !track_matches_send(t, name, returns)? {
            return Ok(false);
        }
    }
    for name in many(who.get("not_sent_to")) {
        if track_matches_send(t, name, returns)? {
            return Ok(false);
        }
    }
    Ok(true)
}

/// The tracks that fit all that `who` says. A group is none of them: its members are, and it would count them twice.
pub fn picked<'a>(who: &Row, song: &'a Row) -> Result<Vec<&'a Value>, Wrong> {
    let wrong = unknown_rule_keys(who);
    if !wrong.is_empty() {
        return Err(Wrong::new(format!("tracks can't be picked by {}", wrong.join(", "))));
    }
    let returns = returns(song);
    let (but, ends) = split_exclusions(who);
    let mut out = Vec::new();
    for t in tracks(song) {
        if track_matches_rule(t, who, song, &returns, &but)? {
            out.push(t);
        }
    }
    for end in ends {
        out = ends_of(out, end, false)?;
    }
    match who.get("only").filter(|only| py::truthy(only)) {
        Some(only) => ends_of(out, only, true),
        None => Ok(out),
    }
}

/// Parse `"loudest"`, `"quietest"`, or `"<n> loudest|quietest"` into `(count, is_loudest)`.
fn parse_end_spec(what: &Value) -> Result<(usize, bool), Wrong> {
    let what = what.as_str().ok_or_else(|| Wrong::new(format!("{} is no text", py::repr_of(what))))?;
    let (number, end) = what.rsplit_once(' ').unwrap_or(("", what));
    if !matches!(end, "quietest" | "loudest") {
        return Err(Wrong::new(format!("{} is neither quietest nor loudest", py::repr(what))));
    }
    let number: usize = if number.is_empty() { Ok(1) } else { number.trim().parse() }
        .map_err(|_| Wrong::new(format!("invalid literal for int() with base 10: {}", py::repr(number))))?;
    Ok((number, end == "loudest"))
}

/// Only the "loudest" or "2 quietest" of some tracks, or all but `these`.
fn ends_of<'a>(tracks: Vec<&'a Value>, what: &Value, these: bool) -> Result<Vec<&'a Value>, Wrong> {
    let (number, is_loudest) = parse_end_spec(what)?;
    let mut order: Vec<usize> = (0..tracks.len()).collect();
    order.sort_by(|a, b| {
        let (a, b) = (db(tracks[*a]), db(tracks[*b]));
        if is_loudest { b.total_cmp(&a) } else { a.total_cmp(&b) }
    });
    order.truncate(number);
    Ok(tracks.into_iter().enumerate().filter(|(n, _)| order.contains(n) == these).map(|(_, t)| t).collect())
}

fn named<'a>(name: &str, song: &'a Row) -> Vec<&'a Value> {
    if let Some(exact) = track(song, name) {
        return vec![exact];
    }
    let bare = |name: &str| name.trim().to_lowercase();
    let by = |field: &str| tracks(song).iter().filter(|t| bare(text(t, field)) == bare(name)).collect::<Vec<_>>();
    ["name", "was"].into_iter().map(by).find(|some| some.len() == 1).unwrap_or_default()
}

fn nobody(who: &Value) -> String {
    let role = who.get("role").filter(|role| py::truthy(role));
    match role.filter(|_| who.as_object().is_some_and(|who| who.len() == 1)) {
        Some(role) => {
            let roles: Vec<String> = many(Some(role)).into_iter().map(py::text_of).collect();
            format!("no track is called like {}", roles.join(" or "))
        }
        None => "no track is like that".into(),
    }
}

/// Resolve an object `to` target (`{"same_as": ...}` or `{"halfway": [...]}`) into a plain dB value.
fn resolve_target_level(goal: &Value, song: &Row) -> Result<Value, Wrong> {
    let halfway = goal.get("halfway").filter(|names| py::truthy(names));
    let names = halfway.map_or_else(|| vec![goal.get("same_as").unwrap_or(&Value::Null)], |all| many(Some(all)));
    if names.is_empty() {
        return Err(Wrong::new("target level names no tracks"));
    }
    let mut sum = 0.0;
    for name in &names {
        sum += loud(name, song)?;
    }
    let avg = sum / names.len() as f64;
    if !avg.is_finite() {
        return Err(Wrong::new("target level is not finite"));
    }
    Ok(py::round(avg, 2).into())
}

/// One edit for each track that is meant, with plain numbers.
pub fn spread_out(edit: &Edit, song: &Row) -> Result<Vec<Edit>, Wrong> {
    let mut plain = edit.clone();
    plain.shift_remove("tracks");
    plain.shift_remove("far_by");
    if let Some(goal) = edit.get("to").filter(|goal| goal.is_object()) {
        plain.insert("to".into(), resolve_target_level(goal, song)?);
    }
    let name = edit.get("track").unwrap_or(&Value::Null);
    let who = match edit.get("tracks") {
        Some(Value::Object(rule)) => picked(rule, song)?,
        Some(other) => return Err(Wrong::new(format!("{} is no rule for tracks", py::repr_of(other)))),
        None => named(&py::text_of(name), song),
    };
    if who.is_empty() {
        return Err(Wrong::never(match edit.get("tracks") {
            Some(rule) => nobody(rule),
            None => format!("this song has no track {}", py::repr_of(name)),
        }));
    }
    let far_by = edit.get("far_by").map(size).transpose()?;
    let one = |t: &Value| {
        let mut one = plain.clone();
        one.insert("track".into(), t["name"].clone());
        if let Some(by) = far_by {
            let pan = get(t, "pan").as_f64().unwrap_or(0.0);
            one.insert("side".into(), if pan < 0.0 { "left" } else { "right" }.into());
            one.insert("far".into(), py::round(pan.abs() * 100.0 + by, 1).into());
        }
        one
    };
    Ok(who.into_iter().map(one).collect())
}

// ---- in a person's words ------------------------------------------------------------------------------------------------

/// The same for two edits that do the same to different tracks.
pub fn alike(edit: &Edit) -> String {
    let mut rest: Vec<(&String, &Value)> = edit.iter().filter(|(name, _)| *name != "track").collect();
    rest.sort_by_key(|(name, _)| *name);
    py::dumps(&json!(rest))
}

/// What was changed, a line for each thing, told from the edits themselves and never from what the model says of them. The same
/// thing done to several tracks is one line. A new level is told as it is in the song now. `short`: many tracks are only counted.
pub fn in_words(made: &[Edit], before: &Row, after: &Row, short: bool) -> Vec<String> {
    let mut groups: Vec<(String, Vec<&Edit>)> = Vec::new();
    for edit in made {
        let key = alike(edit);
        match groups.iter_mut().find(|(own, _)| *own == key) {
            Some((_, some)) => some.push(edit),
            None => groups.push((key, vec![edit])),
        }
    }
    groups.iter().map(|(_, some)| line(some, before, after, short)).collect()
}

pub fn track_of(edit: &Edit) -> &str {
    edit.get("track").and_then(Value::as_str).unwrap_or_default()
}

fn line(some: &[&Edit], before: &Row, after: &Row, short: bool) -> String {
    let mut names: Vec<&str> = Vec::new();
    for name in some.iter().map(|edit| track_of(edit)) {
        if !names.contains(&name) {
            names.push(name);
        }
    }
    let edit = some[0];
    if names.len() > 1 {
        let many = short && names.len() > ears::FEW;
        let who = if many { format!("{} tracks", names.len()) } else { ears::listed(&names) };
        let mut all = edit.clone();
        all.insert("track".into(), who.into());
        return in_plain(&all);
    }
    let mut then = String::new();
    if edit.get("do").is_some_and(|does| does == "level") && !edit.contains_key("bars") && edit.contains_key("by") {
        let [was, now] = [before, after].map(|song| track(song, names[0]));
        let level = |t: Option<&Value>| t.and_then(|t| get(t, "db").as_f64());
        let moves = now.is_some_and(|now| list(now, "moves").iter().any(|own| own == "volume"));
        if let (Some(was), Some(now), false) = (level(was), level(now), moves) {
            then = format!(" ({} to {} dB)", py::g(was), py::g(now));
        }
    }
    in_plain(edit) + &then
}

pub fn in_plain(edit: &Edit) -> String {
    kinds::plain(edit).filter(|said| !said.is_empty()).unwrap_or_else(|| orders::plain(edit))
}

/// An edit of the small model's, complete: clips are cut from a bar to a bar.
pub fn whole(edit: &Edit, project: &Project) -> Edit {
    let mut edit = edit.clone();
    if edit.get("do").is_some_and(|does| does == "cut") && !py::yes(&edit, "bars") {
        edit.insert("bars".into(), json!([1, planlog::state(project)["bars"]]));
    }
    edit
}

/// Extract `(track_name, first_bar, last_bar)` for an edit with explicit `bars` (shifted to `goal` if present).
fn edit_bar_span(edit: &Edit) -> Option<(String, i64, i64)> {
    let (first, last) = edit.get("bars").and_then(pair)?;
    let goal = edit.get("goal").and_then(Value::as_i64);
    let (first, last) = goal.map_or((first, last), |goal| (goal, goal.saturating_add(last.saturating_sub(first))));
    Some((track_of(edit).to_owned(), first, last))
}

/// Intersect `heard` bar spans with `[first, end]`.
fn overlapping_heard_spans(heard: &[(i64, i64)], first: i64, end: i64) -> Vec<(i64, i64)> {
    heard.iter().filter(|&&(a, b)| a <= end && first <= b).map(|&(a, b)| (a.max(first), b.min(end))).collect()
}

/// Return the starting bar of the longest span in `spans` (defaulting to 1 if empty).
fn longest_span_start(spans: &[(i64, i64)]) -> i64 {
    let longest = spans.iter().map(|&(a, b)| b.saturating_sub(a)).max().unwrap_or(0);
    spans.iter().find(|&&(a, b)| b.saturating_sub(a) == longest).map_or(1, |&(a, _)| a)
}

/// The bars to listen to, first and last: from the first changed bar in which an edited track is heard. An edit of the whole
/// song is heard where the last one was, if the track is heard there, so that a person hears "a bit less" at the same place.
/// Else where it is heard for the longest.
pub fn place_of(made: &[Edit], song: &Row, last: Option<(i64, i64)>) -> (i64, i64) {
    let ears = |name: &str| {
        let own = tracks(song).iter().rfind(|t| text(t, "name") == name);
        own.map(|t| pairs(get(t, "heard"))).unwrap_or_default()
    };
    let places: Vec<(String, i64, i64)> = made.iter().filter_map(edit_bar_span).collect();
    if let Some(found) =
        places.iter().flat_map(|(name, first, end)| overlapping_heard_spans(&ears(name), *first, *end)).min()
    {
        return found;
    }
    let whole: Vec<(i64, i64)> = made
        .iter()
        .filter(|edit| edit.get("bars").and_then(pair).is_none())
        .flat_map(|edit| ears(track_of(edit)))
        .collect();
    if let Some((last, _)) = last.filter(|(last, _)| whole.iter().any(|(a, b)| a <= last && last <= b)) {
        return (last, last.saturating_add(1));
    }
    if !whole.is_empty() {
        let all = whole == [(1, bars_of(song))];
        let busiest = Some(busiest(song)).filter(|bar| all && *bar != 0);
        let first = busiest.unwrap_or_else(|| longest_span_start(&whole));
        return (first, first.saturating_add(1));
    }
    if let Some((_, first, last)) = places.first() {
        return (*first, *last); // nobody hears it, and that is said
    }
    let first = last.map_or_else(|| busiest(song).max(1), |(first, _)| first);
    (first, first.saturating_add(1))
}

/// The bars that the person hears, as the page tells them: {"bars": [first, last] that go round, "at": the bar that plays}. Of a
/// long stretch it is the four bars around the one that plays. None: nothing is played yet.
pub fn listened(here: &Value, song_bars: i64) -> Option<(i64, i64)> {
    let whole = |value: &Value| match value {
        Value::String(text) => text.trim().parse().ok(),
        value => value.as_i64().or_else(|| value.as_f64().map(|x| x as i64)),
    };
    let [first, last] = get(here, "bars").as_array()?.as_slice() else { return None };
    let (mut first, mut last) = (whole(first)?, whole(last)?);
    if last.saturating_sub(first) >= MOST_LISTENED {
        first = (whole(here.get("at")?)? - 1).div_euclid(4) * 4 + 1;
        last = first + 3;
    }
    last = last.min(song_bars);
    (1 <= first && first <= last).then_some((first, last))
}

/// Does one of these edits change a track that is heard in these bars, in one of these songs (before and after)?
pub fn heard_in(made: &[Edit], songs: &[&Row], here: (i64, i64)) -> bool {
    made.iter().any(|edit| {
        let (mut first, mut last) = edit.get("bars").and_then(pair).unwrap_or(here);
        if let Some(goal) = edit.get("goal").and_then(Value::as_i64) {
            (first, last) = (goal, goal + last - first);
        }
        (first, last) = (first.max(here.0), last.min(here.1));
        let mut its = songs.iter().flat_map(|song| tracks(song)).filter(|t| text(t, "name") == track_of(edit));
        first <= last && its.any(|t| ears::within(get(t, "heard"), first, last))
    })
}

/// The bars in which each of these meanings is heard: those that the person hears, or else the four or eight in which each has the
/// most. None: there are no such bars. `songs`: before, and after each.
pub fn for_all(some: &[Vec<Edit>], songs: &[&Row], here: Option<(i64, i64)>) -> Option<(i64, i64)> {
    if let Some(here) = here.filter(|here| some.iter().all(|edits| heard_in(edits, songs, *here))) {
        return Some(here);
    }
    let last = songs.iter().map(|song| bars_of(song)).max().unwrap_or(1);
    let heard = |edits: &Vec<Edit>| (1..=last).map(|bar| heard_in(edits, songs, (bar, bar))).collect();
    let each: Vec<Vec<bool>> = some.iter().map(heard).collect();
    for long in [4usize, 8] {
        let there = |bars: &Vec<bool>, at: usize| bars.iter().skip(at).take(long).filter(|heard| **heard).count();
        let begins = 0..(last as usize + 1).saturating_sub(long).max(1);
        let least: Vec<usize> = begins.map(|at| each.iter().map(|bars| there(bars, at)).min().unwrap_or(0)).collect();
        let most = least.iter().copied().max().unwrap_or(0);
        if most >= long / 4 {
            let first = least.iter().position(|own| *own == most)? as i64 + 1;
            return Some((first, last.min(first + long as i64 - 1)));
        }
    }
    None
}

/// `place` for several versions. An edit of the whole song is heard for longer, as far as its track goes on.
pub fn for_a_round(made: &[Edit], song: &Row, place: (i64, i64), most: i64) -> (i64, i64) {
    let whole: Vec<&str> = made.iter().filter(|edit| !py::yes(edit, "bars")).map(track_of).collect();
    let own = tracks(song).iter().filter(|t| whole.contains(&text(t, "name")));
    let ends = own.flat_map(|t| pairs(get(t, "heard"))).filter(|(a, b)| *a <= place.0 && place.0 <= *b);
    let end = ends.map(|(_, b)| b).max().unwrap_or(0);
    let limit = place.0.saturating_add(most.saturating_sub(1));
    (place.0, place.1.max(end.min(limit)))
}

/// The bar from which the most tracks are heard. 0: nobody is.
pub fn busiest(song: &Row) -> i64 {
    let playing = tracks(song).iter().filter(|t| py::truthy(get(t, "plays")));
    let every: Vec<(i64, i64)> = playing.flat_map(|t| pairs(get(t, "heard"))).collect();
    let begins: BTreeSet<i64> = every.iter().map(|(a, _)| *a).collect();
    let (mut best, mut most) = (0, 0);
    for bar in begins {
        let many = every.iter().filter(|(a, b)| *a <= bar && bar <= *b).count();
        if many > most {
            (best, most) = (bar, many);
        }
    }
    best
}

/// The song with one more edit, and its lines. The song that was given stays as it is.
pub fn tried(project: &Project, made: &[Edit]) -> Result<(Project, Vec<String>), Wrong> {
    let (mut project, mut lines) = (project.clone(), Vec::new());
    for edit in made {
        let some = match kinds::lines(&project, edit)? {
            Some(some) => some,
            None => say::lines(&project, &[orders::step_of(edit)?])?,
        };
        project = project::apply(&project, &some)?;
        lines.extend(some);
    }
    Ok((project, lines))
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Rng(u64);

    impl Rng {
        fn new(seed: u64) -> Self {
            Self(seed)
        }
        fn next_u64(&mut self) -> u64 {
            self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
            let mut z = self.0;
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
            z ^ (z >> 31)
        }
        fn usize(&mut self, bound: usize) -> usize {
            if bound == 0 { 0 } else { (self.next_u64() as usize) % bound }
        }
        fn i64_edge(&mut self) -> i64 {
            const EDGES: [i64; 10] = [i64::MIN, i64::MAX, -100, -1, 0, 1, 2, 16, 33, 64];
            if self.usize(2) == 0 { EDGES[self.usize(EDGES.len())] } else { (self.next_u64() as i64) % 256 }
        }
        fn str_chunk(&mut self, max_tokens: usize) -> String {
            const TOKENS: [&str; 28] = [
                "",
                " ",
                "\n",
                "{",
                "}",
                "[",
                "]",
                ",",
                ":",
                "\"",
                "```json",
                "```",
                "do",
                "level",
                "pan",
                "track",
                "tracks",
                "edits",
                "not_role",
                "role",
                "loudest",
                "quietest",
                "2 loudest",
                "-1 quietest",
                "bars 1-16",
                "drop 2 is 33 to 64",
                "Kick",
                "Snare",
            ];
            let n = self.usize(max_tokens + 1);
            let mut out = String::new();
            for _ in 0..n {
                out.push_str(TOKENS[self.usize(TOKENS.len())]);
            }
            out
        }
    }

    fn sample_song() -> Row {
        serde_json::from_value(json!({
            "tempo": 128.0,
            "bars": 64,
            "tracks": [
                {"name": "Kick", "kind": "audio", "role": "kick", "db": -3.0, "pan": 0.0, "sends": [-60.0], "heard": [[1, 64]], "plays": [[1, 64]], "moves": []},
                {"name": "Hat L", "kind": "audio", "role": "hat", "db": -12.0, "pan": -0.4, "sends": [-10.0], "heard": [[17, 48]], "plays": [[17, 48]], "moves": []},
                {"name": "Hat R", "kind": "audio", "role": "hat", "db": -9.0, "pan": 0.5, "sends": [-100.0], "heard": [[17, 48]], "plays": [[17, 48]], "moves": []},
                {"name": "Reverb", "kind": "return", "role": "return", "db": 0.0, "pan": 0.0, "sends": []},
                {"name": "Main", "kind": "main", "role": "main", "db": 0.0, "pan": 0.0, "sends": []}
            ]
        }))
        .unwrap()
    }

    #[test]
    fn away_handles_i64_min_without_overflow() {
        assert_eq!(away(&json!(i64::MIN)), json!(i64::MIN.unsigned_abs()));
        assert_eq!(away(&json!(-25)), json!(25));
        assert_eq!(away(&json!(-12.5)), json!(12.5));
    }

    #[test]
    fn extreme_bar_numbers_never_overflow_place_of_or_for_a_round() {
        let song = sample_song();
        let edit: Edit = serde_json::from_value(json!({
            "do": "copy",
            "track": "Kick",
            "bars": [i64::MIN, i64::MAX],
            "goal": i64::MAX
        }))
        .unwrap();
        let span = edit_bar_span(&edit).unwrap();
        assert_eq!(span.0, "Kick");
        let _ = place_of(std::slice::from_ref(&edit), &song, Some((i64::MAX, i64::MAX)));
        let _ = for_a_round(&[edit], &song, (i64::MAX, i64::MAX), i64::MAX);
    }

    #[test]
    fn picked_and_parse_end_spec_and_normalize_pan_work() {
        let song = sample_song();
        let rule: Row = serde_json::from_value(json!({
            "role": "hat",
            "sends_to": "Reverb"
        }))
        .unwrap();
        let found = picked(&rule, &song).unwrap();
        assert_eq!(found.len(), 1);
        assert_eq!(found[0]["name"], "Hat L");

        assert_eq!(parse_end_spec(&json!("loudest")).unwrap(), (1, true));
        assert_eq!(parse_end_spec(&json!("2 quietest")).unwrap(), (2, false));
        assert!(parse_end_spec(&json!("medium")).is_err());

        let mut pan_edit: Edit = serde_json::from_value(json!({"do": "pan", "far": -30, "side": "left"})).unwrap();
        normalize_pan_edit(&mut pan_edit);
        assert_eq!(pan_edit["far"], json!(30));
        assert_eq!(pan_edit["unit"], json!("%"));

        let mut zero_pan: Edit = serde_json::from_value(json!({"do": "pan", "far": 0, "side": "left"})).unwrap();
        normalize_pan_edit(&mut zero_pan);
        assert_eq!(zero_pan["side"], json!("center"));
        assert!(!zero_pan.contains_key("far"));
    }

    #[test]
    fn fuzz_words_pure_helpers() {
        let mut rng = Rng::new(0x57_4F_52_44);
        let song = sample_song();
        let returns = returns(&song);

        for _ in 0..3_000 {
            let text = rng.str_chunk(12);
            let _ = read(&text);
            let _ = clean_prose(&text);
            let _ = places(&text);
            let _ = parts_named(&text, rng.i64_edge());
            let _ = sentences(&text);
            let parts = parts_of(&text);
            assert!(!parts.is_empty() && parts.len() <= MOST_PARTS);

            // Fuzz parse_end_spec & away
            let _ = parse_end_spec(&Value::String(text.clone()));
            let _ = away(&json!(rng.i64_edge()));

            // Fuzz bar span math with extreme i64 values
            let mut edit = Edit::new();
            edit.insert("do".into(), json!("copy"));
            edit.insert("track".into(), json!("Kick"));
            edit.insert("bars".into(), json!([rng.i64_edge(), rng.i64_edge()]));
            if rng.usize(2) == 0 {
                edit.insert("goal".into(), json!(rng.i64_edge()));
            }
            let _ = edit_bar_span(&edit);
            let _ = place_of(std::slice::from_ref(&edit), &song, Some((rng.i64_edge(), rng.i64_edge())));
            let _ = for_a_round(&[edit], &song, (rng.i64_edge(), rng.i64_edge()), rng.i64_edge());

            let spans: Vec<(i64, i64)> = (0..rng.usize(6)).map(|_| (rng.i64_edge(), rng.i64_edge())).collect();
            let _ = overlapping_heard_spans(&spans, rng.i64_edge(), rng.i64_edge());
            let _ = longest_span_start(&spans);

            // Fuzz rule helpers and track_matches_rule
            let mut who = Row::new();
            let rule_keys = ["role", "not_role", "but_not", "leave_out", "only", "left_over", "bogus"];
            for _ in 0..rng.usize(4) {
                let k = rule_keys[rng.usize(rule_keys.len())].to_owned();
                let v = match rng.usize(4) {
                    0 => json!(text),
                    1 => json!(rng.i64_edge()),
                    2 => json!(["hat", "loudest"]),
                    _ => Value::Null,
                };
                who.insert(k, v);
            }
            let _ = unknown_rule_keys(&who);
            let (but, _) = split_exclusions(&who);
            for t in tracks(&song) {
                let _ = format_track_line(t, &returns);
                let _ = track_matches_rule(t, &who, &song, &returns, &but);
            }
            let _ = picked(&who, &song);

            // Fuzz resolve_target_level & pan normalization
            let goal = json!({"halfway": ["Kick", "Hat L"], "same_as": text});
            let _ = resolve_target_level(&goal, &song);
            let mut pan_edit = Edit::new();
            pan_edit.insert("do".into(), json!("pan"));
            pan_edit.insert("far".into(), json!(rng.i64_edge()));
            pan_edit.insert("side".into(), json!(if rng.usize(2) == 0 { "center" } else { "left" }));
            normalize_pan_edit(&mut pan_edit);
            let _ = filter_known_fields(&pan_edit, "pan");
        }
    }
}
