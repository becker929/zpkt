//! Time taken out of the whole song: "keep only bars 69 to 76", "delete bars 9 to 16".
//!
//! A kind of edit of `zpkt daw chat` (`crate::kinds`). `zpkt_project::time` has the rules of the edit itself: every track goes
//! along, and what is drawn over time too.
//!
//! ```text
//! {"do": "keep_only", "bars": [69, 76]}       these bars are the song from bar 1 on
//! {"do": "delete_time", "bars": [9, 16]}      they go, and what follows closes up
//! {"do": "clear_bars", "bars": [9, 16]}       every track is silent there, and the song stays as long
//! ```
//!
//! **The words decide** between the last two. "Delete bars 9 to 16" takes the bars themselves, and "delete everything in bars 9 to 16"
//! or "clear bars 9 to 16" what plays in them. "Cut bars 9 to 16" can be either, so both are offered (`choices`). Of one track, as in
//! "cut the clap in bars 9 to 16", it is a plain cut, as ever.
//!
//! **A message that says only this needs no model** (`said`): most of a song goes with it, so nobody has to guess.
//!
//! **Bars have other numbers afterwards.** [`since`] tells that to the model, and [`now`] takes bars that the person named before to
//! where they are now.

use std::sync::LazyLock;

use serde_json::{Value, json};
use zpkt_base::project::text;
use zpkt_project::time::{self, Time};
use zpkt_words::orders::Edit;
use zpkt_words::rx::{Rx, escaped};
use zpkt_words::words::BAR;
use zpkt_words::{Project, Row, py, rx};

use crate::ears::{pair, some};
use crate::kinds::Kind;
use crate::{Wrong, checks};

const KEEP: &str = "keep_only";
const DELETE: &str = "delete_time";
const CLEAR: &str = "clear_bars";

type Bars = (i64, i64);

fn do_of(edit: &Edit) -> &str {
    edit.get("do").and_then(Value::as_str).unwrap_or_default()
}

fn bars_of(edit: &Edit) -> Bars {
    edit.get("bars").and_then(pair).unwrap_or((1, 1))
}

fn long(song: &Row) -> i64 {
    song.get("bars").and_then(Value::as_i64).unwrap_or(1)
}

fn named((first, last): Bars) -> String {
    if first == last { format!("bar {first}") } else { format!("bars {first} to {last}") }
}

fn edit(does: &str, (first, last): Bars, song: i64) -> Edit {
    let mut out = Edit::new();
    out.insert("do".into(), does.into());
    out.insert("bars".into(), json!([first, last]));
    match does {
        KEEP => out.insert("goal".into(), 1.into()),
        // from a bar before the seam on, or before the new end
        DELETE => {
            out.insert("tail".into(), (last >= song).into());
            out.insert("goal".into(), (first - if last >= song { 2 } else { 1 }).max(1).into())
        }
        _ => None,
    };
    out
}

// ---- the words -------------------------------------------------------------------------------------------------------------

const SONG: &str = r"(?:(?:the|my|this) )?(?:(?:whole|entire|full) )?(?:song|track|arrangement|project|thing|piece|tune|timeline|it|everything)";
const GO: &str = r"(?:delete|remove|erase|get rid of|throw (?:out|away)|take out|cut out)";
const TO: &str = r"\s*(?:-|\x{2013}|to|thru|through|until|till)\s*";

/// Which bars some words mean, and nothing else is in them.
fn place(words: &str, song: &Row) -> Option<Bars> {
    let end = long(song);
    let number = |digits: Option<&str>| {
        let digits = digits?;
        checks::count(digits).or_else(|| py::digits(digits).parse().ok()).or((digits == "sixteen").then_some(16))
    };
    let many = r"(?P<n>\d+|two|three|four|five|six|seven|eight|sixteen)";
    let forms: [String; 6] = [
        format!(r"\A(?:just |only )?(?:the )?bars? (?P<a>\d+){TO}(?:bar )?(?P<b>\d+)\z"),
        format!(r"\A(?:just |only )?(?P<a>\d+){TO}(?P<b>\d+)\z"),
        format!(r"\A(?:the )?{many} bars (?:(?:starting|beginning) )?(?:from|at|on) (?:bar )?(?P<a>\d+)(?: on)?\z"),
        format!(r"\A(?:the )?(?P<end>first|last) {many} bars\z"),
        r"\Abars? (?P<a>\d+) (?:on|onwards?|to the (?:very )?end|until the (?:very )?end|and (?:on|after|later))\z"
            .into(),
        r"\A(?:just |only )?bar (?P<only>\d+)\z".into(),
    ];
    static FORMS: LazyLock<std::sync::Mutex<Vec<Rx>>> = LazyLock::new(Default::default);
    let mut known = FORMS.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
    if known.is_empty() {
        known.extend(forms.iter().map(|form| Rx::new(form.clone())));
    }
    for form in known.iter() {
        let Some(found) = form.find(words) else { continue };
        let (a, b, n) = (number(found.name("a")), number(found.name("b")), number(found.name("n")));
        return Some(match (a, b, n, found.name("end"), number(found.name("only"))) {
            (.., Some(only)) => (only, only),
            (Some(a), Some(b), ..) => (a, b),
            (Some(a), None, Some(n), ..) => (a, a.checked_add(n)? - 1),
            (Some(a), ..) => (a, end),
            (_, _, Some(n), Some("first"), _) => (1, n),
            (_, _, Some(n), ..) => ((end - n + 1).max(1), end),
            _ => return None,
        });
    }
    // "the drop", as the person named it
    let part = words.strip_prefix("the ").unwrap_or(words);
    let parts = song.get("sections").and_then(Value::as_object)?;
    parts.iter().find(|(name, _)| name.as_str() == part).and_then(|(_, bars)| pair(bars))
}

/// What a message is that says only this, and its bars.
fn wanted(message: &str, song: &Row) -> Option<(&'static str, Bars)> {
    let text = py::spaced(&message.replace('\u{2019}', "'").to_lowercase());
    let polite = rx!(
        r"\A(?:(?:please|now|ok(?:ay)?|so|then|and|can you|could you|let'?s|i want to|i'd like to|i want you to)[, ]+)*"
    );
    let text = polite.sub(&text, |_| String::new());
    let text = rx!(r"(?:[, ]+(?:please|now|instead|for me|thanks?|thank you))*[.! ]*\z").sub(&text, |_| String::new());
    let rest = r"(?:the rest|(?:everything|all) else|all the rest|the other bars|the others)";
    let gone = r"(?:delete|remove|cut|drop|erase|get rid of|throw (?:out|away)|lose)";
    let up = r"(?:,? (?:and|then|and then) (?:close (?:it |that )?(?:up|the gap)|close up the gap|move (?:the rest|everything (?:else|after(?: it| that)?)) up))";
    let gap = r"(?:,? (?:and|but) (?:leave|keep) (?:the|a) (?:gap|space|hole|silence)(?: there)?)";
    let all: [(&'static str, String); 11] = [
        (
            KEEP,
            format!(
                r"\A(?:only keep|keep only|keep just|just keep|only leave|leave only) (?P<w>.+?)(?: (?:of|from|in) {SONG})?(?:,? and {gone} {rest})?\z"
            ),
        ),
        (KEEP, format!(r"\Akeep (?P<w>.+?)(?: only|,? (?:and|then) {gone} {rest})\z")),
        (
            KEEP,
            format!(
                r"\A(?:crop|trim|reduce|shorten|cut|strip|bring) (?:{SONG} )?(?:down )?to (?:only |just )?(?P<w>.+?)(?:,? and {gone} {rest})?\z"
            ),
        ),
        (KEEP, r"\A(?:crop|trim) (?P<w>.+?)\z".to_owned()),
        (
            KEEP,
            format!(
                r"\A(?:{GO}|cut|clear) (?:everything|all|all bars|all the bars|{SONG})(?: else)? (?:but|except(?: for)?|other than|besides|apart from|outside(?: of)?) (?P<w>.+?)\z"
            ),
        ),
        (DELETE, format!(r"\A(?:{GO}|cut) (?:the )?time (?:(?:in|from|of|at|between|for|over) )?(?P<w>.+?){up}?\z")),
        (DELETE, format!(r"\A{GO} (?:the time (?:in|of) )?(?P<w>.+?)(?: (?:of|from|in) {SONG})?{up}?\z")),
        (DELETE, format!(r"\A(?:cut|take) (?P<w>.+?)(?: (?:of|from) {SONG})?(?: out(?: of {SONG})?{up}?|{up})\z")),
        (CLEAR, format!(r"\A(?:clear|clear out|empty|empty out|blank) (?:everything (?:in|from) )?(?P<w>.+?){gap}?\z")),
        (
            CLEAR,
            format!(
                r"\A(?:{GO}|cut) (?:everything|all of it|all clips|all the clips|the clips)(?: that(?: i|')s| that plays)? (?:in|from) (?P<w>.+?){gap}?\z"
            ),
        ),
        (CLEAR, format!(r"\A(?:{GO}|cut) (?P<w>.+?){gap}\z")),
    ];
    static RULES: LazyLock<std::sync::Mutex<Vec<(&'static str, Rx)>>> = LazyLock::new(Default::default);
    let mut rules = RULES.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
    if rules.is_empty() {
        rules.extend(all.into_iter().map(|(does, rule)| (does, Rx::new(rule))));
    }
    let side = rx!(format!(
        r"\A(?:{GO}|cut|trim) (?:everything|all|all bars|the bars|the rest|{SONG}) (?P<way>before|after|from|up to|until|past|behind) (?:bar )?(?P<n>\d+)(?: (?:on|onwards?))?\z"
    ));
    if let Some(found) = side.find(&text) {
        let n: i64 = py::digits(found.name("n")?).parse().ok()?;
        let end = long(song);
        return Some((
            DELETE,
            match found.name("way")? {
                "before" => (1, n - 1),
                "up to" | "until" => (1, n),
                "from" => (n, end),
                _ => (n + 1, end),
            },
        ));
    }
    rules.iter().find_map(|(does, rule)| Some((*does, place(rule.find(&text)?.name("w")?, song)?)))
}

/// Both would do for these words: the bars themselves, or what plays in them.
fn open(message: &str) -> bool {
    rx!(r"(?i)\A\W*(?:(?:please|now|ok(?:ay)?|can you|could you|let'?s)\W+)*cut (?:the )?(?:(?:first|last) \w+ )?bars?\b[^.;!?]*\z")
        .has(message)
        && !rx!(r"(?i)\b(?:out|gap|space|silence|time|up|track|tracks|everything|to only|of|in|from|on)\b").has(message)
}

/// The edits of a message that says only this, or why it can't be. None: it is a message for a model.
pub fn said(message: &str, song: &Row) -> Option<Result<Vec<Edit>, String>> {
    let (does, bars) = match wanted(message, song) {
        Some(found) => found,
        None if open(message) => {
            let words = rx!(r"(?i)\bcut (.+?)[.! ]*\z").find(message)?;
            (DELETE, place(&words.at(1).to_lowercase(), song)?)
        }
        None => return None,
    };
    Some(checked(does, bars, song).map(|edit| vec![edit]).map_err(|why| why.why))
}

fn checked(does: &str, (first, last): Bars, song: &Row) -> Result<Edit, Wrong> {
    let end = long(song);
    if first > end {
        return Err(Wrong::never(format!("The song ends with bar {end}")));
    }
    if first < 1 || last < first {
        return Err(Wrong::new("\"bars\" goes from a first to a last bar"));
    }
    let bars = (first, last.min(end));
    if bars == (1, end) {
        return Err(Wrong::never(match does {
            KEEP => format!("The song has only these bars already, 1 to {end}"),
            _ => "That is the whole song, so nothing would be left".into(),
        }));
    }
    Ok(edit(does, bars, end))
}

// ---- the edit --------------------------------------------------------------------------------------------------------------

pub struct Times;

impl Kind for Times {
    fn name(&self) -> &'static str {
        "time"
    }

    fn does(&self) -> &'static [&'static str] {
        &[KEEP, DELETE, CLEAR]
    }

    fn wanted(&self, message: &str, song: &Row, _before: &[Row]) -> bool {
        const BARS: &str = r"(?:the )?(?:(?:first|last|next) )?(?:\w+ )?bars?\b";
        let text = checks::without_names(&checks::song_of(song), message, false);
        let parts = song.get("sections").and_then(Value::as_object).into_iter().flatten();
        let parts: Vec<String> = parts.map(|(name, _)| escaped(name)).collect();
        let place =
            if parts.is_empty() { r"\bbars?\b".to_owned() } else { format!(r"\bbars?\b|\b(?:{})\b", parts.join("|")) };
        let place = Rx::new(format!("(?i){place}"));
        rx!([
            format!(r"(?i)\b(?:delete|remove|erase|get rid of|take out|cut out|cut|clear|empty) {BARS}"),
            r"\b(?:delete|remove|cut|close|insert) (?:the |some |that )?(?:time|gap)\b|\bclose (?:it )?up\b".into(),
            r"\b(?:delete|remove|cut|clear|erase|get rid of) (?:everything|all(?: of it)?) (?:but|except|before|after|outside|else|other|from|up to|until|besides|apart)\b".into(),
        ]
        .join("|"))
        .has(&text)
            || place.has(&text)
                && rx!(concat!(
                    r"(?i)\b(?:crop|trim)\b|\b(?:only keep|keep only|keep just|just keep|only leave|leave only)\b(?! the\b)|\bkeep\b[^.;!?]*\b(?:the rest|everything else)\b",
                    r"|\b(?:reduce|shorten|cut|strip|bring|get)\b[^.;!?]*\b(?:song|track|arrangement|it|everything)\b[^.;!?]*\b(?:down )?to\b"
                ))
                .has(&text)
    }

    fn forms(&self, _message: &str, _project: &Project, song: &Row, _before: &[Row]) -> String {
        format!(
            r#"{{"do":"keep_only","bars":[69,76]}}  the whole song becomes these bars: every track, muted ones too, with all that is drawn over time. They are bars 1 to 8 afterwards, and all else is gone
{{"do":"delete_time","bars":[9,16]}}  takes these bars out of the whole song. What follows moves up, so bar 17 is bar 9 afterwards
{{"do":"clear_bars","bars":[9,16]}}  takes out what every track plays there. The bars stay, in silence
These three are for the whole song, and have no "track" and no "tracks". For the bars of some tracks only, write "cut". "Delete bars 9 to 16" is "delete_time". An edit behind a "keep_only" or a "delete_time" counts the bars as they are after it. The song ends with bar {}."#,
            long(song)
        )
    }

    fn edits(&self, raw: &Edit, _project: &Project, song: &Row) -> Result<Vec<Edit>, Wrong> {
        let does = do_of(raw);
        let every =
            raw.get("tracks").is_none_or(|all| all.as_object().is_some_and(serde_json::Map::is_empty) || all == "all");
        if py::yes(raw, "track") || !every {
            return Err(Wrong::new(format!(
                "\"{does}\" is for the whole song. For the bars of some tracks write \"cut\""
            )));
        }
        let bars =
            raw.get("bars").and_then(pair).ok_or_else(|| Wrong::new("\"bars\" goes from a first to a last bar"))?;
        checked(does, bars, song).map(|edit| vec![edit])
    }

    fn lines(&self, edit: &Edit, project: &Project) -> Result<Vec<String>, Wrong> {
        let (first, last) = bars_of(edit);
        let (begin, end) = ((first - 1) as f64 * BAR, last as f64 * BAR);
        Ok(match do_of(edit) {
            KEEP => vec![Time::But(begin, end).line()],
            DELETE => vec![Time::Out(begin, end.min(project.end_beat())).line()],
            _ => {
                let there = |track: &&Value| {
                    zpkt_base::project::list(track, "clips").iter().any(|clip| {
                        zpkt_base::project::number(clip, "start") < end
                            && zpkt_base::project::number(clip, "end") > begin
                    })
                };
                let cut = |track: &Value| format!("{}: cut {} {}", text(track, "name"), py::g(begin), py::g(end));
                project.tracks().iter().filter(there).map(cut).collect()
            }
        })
    }

    fn plain(&self, edit: &Edit) -> String {
        let bars = bars_of(edit);
        let all = py::capitalized(&named(bars));
        let is = if bars.0 == bars.1 { "is" } else { "are" };
        match do_of(edit) {
            KEEP => format!(
                "Kept only {}. {}",
                named(bars),
                if bars.0 == 1 {
                    "All after that is gone".into()
                } else {
                    format!(
                        "{} {} now",
                        if bars.0 == bars.1 { "It is" } else { "They are" },
                        named((1, bars.1 - bars.0 + 1))
                    )
                }
            ),
            DELETE if py::yes(edit, "tail") => format!("{all} {is} gone, and the song ends there"),
            DELETE => format!("{all} {is} gone, and what followed starts at bar {} now", bars.0),
            _ => format!("{all} {is} empty on every track"),
        }
    }

    /// The bars or what plays in them: where the words say neither, the person hears both.
    fn choices(&self, edit: &Edit, project: &Project, message: &str) -> Vec<Edit> {
        if matches!(do_of(edit), DELETE | CLEAR) && open(message) {
            let end = (project.end_beat() / BAR).ceil().max(1.0) as i64;
            let bars = bars_of(edit);
            let time = if do_of(edit) == DELETE { edit.clone() } else { self::edit(DELETE, bars, end) };
            let gap = if do_of(edit) == CLEAR { edit.clone() } else { self::edit(CLEAR, bars, end) };
            return vec![time, gap];
        }
        vec![edit.clone()]
    }

    fn tells(&self, edit: &Edit, before: &Project, after: &Project, message: &str) -> String {
        let count = |project: &Project| (project.end_beat() / BAR).ceil().max(1.0) as i64;
        let (was, now) = (count(before), count(after));
        let does = do_of(edit);
        if does == CLEAR {
            return String::new();
        }
        let bars = if now == 1 { "1 bar".to_owned() } else { format!("{now} bars") };
        let mut out = vec![format!("The song has {bars} now, and had {was}. Type \"undo\" and it is as it was.")];
        let plain = rx!(r"(?i)\btime\b|\bgap\b|\bup\b").has(message);
        if does == DELETE && !py::yes(edit, "tail") && !plain {
            out.push(format!(
                "For silence there in place of that, type \"undo\", and then \"clear {}\".",
                named(bars_of(edit))
            ));
        }
        for time in times(&self.lines(edit, before).unwrap_or_default()) {
            let held = time::begins_anew(before, time);
            if !held.is_empty() {
                out.push(format!("Notes of {} that are held over the edge begin anew there.", some(&held)));
            }
        }
        let stay = time::stays_behind(before);
        if !stay.is_empty() {
            out.push(format!(
                "The fader moves of {} are only in the Live set, so they stay where they were.",
                some(&stay)
            ));
        }
        out.join(" ")
    }

    fn told(&self, edit: &Edit) -> Edit {
        edit.iter()
            .filter(|(name, _)| matches!(name.as_str(), "do" | "bars"))
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect()
    }
}

// ---- bars that have other numbers now -------------------------------------------------------------------------------------------

/// The lines among these that take time out.
pub fn times<S: AsRef<str>>(lines: &[S]) -> Vec<Time> {
    lines.iter().map(AsRef::as_ref).filter(|line| time::is_one(line)).filter_map(time::read).collect()
}

/// What the model has to know behind an earlier message whose edits took time out, "" for others.
pub fn since(edits: &[Edit]) -> String {
    let some = edits
        .iter()
        .filter(|edit| matches!(do_of(edit), KEEP | DELETE) && !(do_of(edit) == DELETE && py::yes(edit, "tail")));
    let each: Vec<String> = some
        .map(|edit| {
            let (first, last) = bars_of(edit);
            match do_of(edit) {
                KEEP => format!(
                    "bar {first} is bar 1 now, bar {last} is bar {}, and the other bars are gone",
                    last - first + 1
                ),
                _ => format!("bar {} is bar {first} now, and so on", last + 1),
            }
        })
        .collect();
    if each.is_empty() {
        return String::new();
    }
    format!("\n(From here on bars have other numbers than in the messages above: {}.)", each.join("; then "))
}

/// Where bars are after all of these. None: they went.
pub fn now(times: &[Time], bars: Bars) -> Option<Bars> {
    let beats = ((bars.0 - 1) as f64 * BAR, bars.1 as f64 * BAR);
    let (begin, end) = times.iter().try_fold(beats, |(begin, end), time| time.now(begin, end))?;
    Some(((begin / BAR).floor() as i64 + 1, (end / BAR).ceil() as i64))
}

/// Where beats of the song now were before these edits, if they were in one piece.
pub fn before<S: AsRef<str>>(lines: &[S], begin: f64, end: f64) -> Option<(f64, f64)> {
    times(lines).iter().rev().try_fold((begin, end), |(begin, end), time| time.before(begin, end))
}

/// Are these the same song, also in how long it is?
pub fn same_song(one: &Project, other: &Project) -> bool {
    py::equal(&one.data["tracks"], &other.data["tracks"]) && one.end_beat() == other.end_beat()
}

/// Lines that another program made after `lines`, said for the song without those.
pub fn as_before(lines: &[String], since: &[String]) -> Result<Vec<String>, Wrong> {
    let times = times(lines);
    if times.is_empty() {
        return Ok(since.to_vec());
    }
    Ok(time::as_before(&times, since)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn song() -> Row {
        json!({
            "bars": 84,
            "sections": {"drop": [69, 76], "intro": [1, 8]},
            "tracks": [{"name": "Kick", "kind": "audio", "role": "", "into": "main"},
                       {"name": "Clap", "kind": "audio", "role": "", "into": "main"}],
        })
        .as_object()
        .cloned()
        .unwrap_or_default()
    }

    fn project(bars: i64) -> Project {
        Project {
            dir: "/nowhere".into(),
            data: json!({
                "name": "s",
                "tempo": 120.0,
                "tracks": [{
                    "id": 1, "name": "Kick", "kind": "audio", "group": -1, "out": "main",
                    "volume": 1.0, "pan": 0.0, "on": true, "sends": [], "devices": [], "flags": [],
                    "clips": [{"kind": "audio", "start": 0.0, "end": bars as f64 * BAR}],
                }],
            }),
        }
    }

    #[test]
    fn words_become_time_edits_without_a_model() {
        let song = song();
        let got = |msg: &str| {
            let edits = said(msg, &song).expect(msg).expect(msg);
            (do_of(&edits[0]).to_owned(), bars_of(&edits[0]))
        };
        assert_eq!(got("keep only bars 69 to 76"), (KEEP.into(), (69, 76)));
        assert_eq!(got("Please crop the song down to bars 69-76"), (KEEP.into(), (69, 76)));
        assert_eq!(got("keep only the drop"), (KEEP.into(), (69, 76)));
        assert_eq!(got("delete everything except bars 69 to 76"), (KEEP.into(), (69, 76)));
        assert_eq!(got("delete bars 9 to 16"), (DELETE.into(), (9, 16)));
        assert_eq!(got("remove the first 8 bars"), (DELETE.into(), (1, 8)));
        assert_eq!(got("delete everything after bar 76"), (DELETE.into(), (77, 84)));
        assert_eq!(got("clear bars 9 to 16"), (CLEAR.into(), (9, 16)));
        assert_eq!(got("delete everything in bars 9 to 16"), (CLEAR.into(), (9, 16)));
        assert_eq!(got("delete bars 9 to 16 and leave a gap"), (CLEAR.into(), (9, 16)));
        assert_eq!(got("cut bars 9 to 16"), (DELETE.into(), (9, 16)));
        assert!(open("cut bars 9 to 16") && !open("cut the clap in bars 9 to 16"));
        // Messages for a model
        for msg in [
            "cut the clap in bars 9 to 16",
            "keep only around bar 69 to 76",
            "delete bars 9 to 16 and turn the kick up 2 dB",
            "hats down 2 dB",
        ] {
            assert!(said(msg, &song).is_none(), "{msg}");
        }
        // Impossible spans fail cleanly without asking a model
        assert!(said("delete bars 1 to 84", &song).expect("said").is_err());
        assert!(said("keep only bars 1 to 84", &song).expect("said").is_err());
        assert!(said("delete bars 90 to 96", &song).expect("said").is_err());
        assert!(said("delete everything after bar 84", &song).expect("said").is_err());
    }

    #[test]
    fn cut_bars_offers_both_and_moves_bars() {
        let proj = project(24);
        let del = edit(DELETE, (9, 16), 24);
        let both = Times.choices(&del, &proj, "cut bars 9 to 16");
        assert_eq!(both.len(), 2);
        assert_eq!((do_of(&both[0]), do_of(&both[1])), (DELETE, CLEAR));
        assert_eq!(Times.choices(&del, &proj, "delete bars 9 to 16").len(), 1);
        assert_eq!(now(&[Time::But(272.0, 304.0)], (69, 76)), Some((1, 8)));
        assert_eq!(now(&[Time::But(272.0, 304.0)], (1, 8)), None);
        assert_eq!(now(&[Time::Out(32.0, 64.0)], (17, 24)), Some((9, 16)));
        assert_eq!(before(&["-time but 272 304"], 0.0, 20.0), Some((272.0, 292.0)));
        assert_eq!(before(&["-time 32 64"], 28.0, 48.0), None);
        assert!(since(&[edit(KEEP, (69, 76), 84)]).contains("bar 69 is bar 1 now, bar 76 is bar 8"));
        assert!(since(&[edit(DELETE, (9, 16), 84)]).contains("bar 17 is bar 9 now"));
        assert!(since(&[edit(DELETE, (77, 84), 84)]).is_empty());
    }
}
