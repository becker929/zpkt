//! A part of the song over many bars at once: "repeat the kick of bars 69 to 76 through the whole song".
//!
//! A kind of edit of `zpkt daw chat` (`crate::kinds`). A plain copy goes to one place. This one goes on until a bar, and it can
//! go onto another track: "let Kick 2 play what Kick plays". It tells the model nothing that a plain edit doesn't.
//!
//! ```text
//! {"do": "repeat", "track": "Kick", "bars": [69, 76], "into": [1, 128]}
//! {"do": "repeat", "track": "Kick", "onto": "Kick 2", "bars": [1, 128], "into": [1, 128]}
//! {"do": "repeat", "track": "Fill 1", "bars": [56, 56], "into": [104, 128], "every": 8}      in bars 104, 112, 120 and 128
//! ```
//!
//! As an edit that is whole, `track` is the one that is changed, `of` another one that it comes from, and `goal` the first bar
//! that sounds new.

use std::collections::HashSet;

use serde_json::{Value, json};
use zpkt_base::project::{get, list, number, text, truthy};
use zpkt_words::orders::Edit;
use zpkt_words::rx::Rx;
use zpkt_words::words::BAR;
use zpkt_words::{Project, Row, py, rx};

use crate::ears::pair;
use crate::kinds::Kind;
use crate::words::{spread_out, track_of, tracks};
use crate::{Wrong, checks};

/// Bars that a song may grow by at once.
const LONGER: i64 = 512;

fn asks() -> &'static Rx {
    const ON_AND_ON: &str = concat!(
        r"until|till|throughout|all the way|again and again|on and on|(?:to|through) the (?:very )?end",
        r"|(?:over|across|for|through|in) (?:the|my) (?:whole|entire|rest|full)|as long as"
    );
    const SPAN: &str =
        r"(?:over|across|into|through|in|to|on|for|from|at)\s+bars?\s+\d+\s*(?:-|\x{2013}|to|through)\s*\d+";
    rx!([
        format!(r"(?i)\b(?:repeat|loop|copy|duplicate|paste|extend|spread|continue|lay)\b[^.;!?]*?(?:\b(?:{ON_AND_ON}|everywhere|\d+ (?:more )?times)\b|\bbars?\s+\d+[^.;!?]*{SPAN})"),
        format!(r"\b(?:play|plays|put|keep|bring|use|let|have|want|run|carry|need)\b[^.;,!?]*\b(?:{ON_AND_ON})\b"),
        r"\bgo(?:es)? on\b[^.;!?]*\b(?:through|until|till|over|into)\b".into(),
        r"\b(?:once more|one more time)\b[^.;!?]+\b(?:until|till|after)\b".into(),
        r"\bplays? (?:what|the same|exactly what)\b".into(),
        r"\bsame (?:pattern|notes|part|hits|rhythm|clips) as\b".into(),
        r"\breplace\b[^.;!?]*\b(?:with|by)\b".into(),
        r"\b(?:instead|in place) of\b".into(),
        r"\bswap\b[^.;!?]*\b(?:for|with)\b".into(),
    ]
    .join("|"))
}

pub struct Arrange;

impl Kind for Arrange {
    fn name(&self) -> &'static str {
        "arrange"
    }

    fn does(&self) -> &'static [&'static str] {
        &["repeat"]
    }

    fn clips(&self) -> bool {
        true
    }

    fn wanted(&self, message: &str, song: &Row, _before: &[Row]) -> bool {
        // "loop it": to do it, and no track's name
        let said = rx!(r"(?i)\bloop (?=(?:bars?|it|that|this|the|my|its)\b)").sub(message, |_| "repeat ".into());
        let bare = checks::without_names(&checks::song_of(song), &said, false);
        let every =
            rx!(r"(?i)[^.;!?:]*\bevery (?:\d+|two|four|eight|sixteen|other|second|fourth|eighth) bars?\b[^.;!?]*");
        let away = rx!(r"(?i)\b(?:take|away|out|mutes?|muted|cut|drop|remove|kill|lose|no|without|less|down|up)\b");
        asks().has(&bare) || every.all(&bare).iter().any(|m| !away.has(m.all()))
    }

    fn forms(&self, _message: &str, _project: &Project, song: &Row, _before: &[Row]) -> String {
        format!(
            r#"{{"do":"repeat","track":T,"bars":[17,24],"into":[25,96]}}  what T plays in "bars", again and again from the first to the last bar of "into". What was there makes room.
{{"do":"repeat","track":T,"onto":U,"bars":[1,64],"into":[1,64]}}  the notes or the audio of T on the track U, which has to be of the same kind
{{"do":"repeat","track":T,"bars":[56,56],"into":[104,128],"every":8}}  once at bar 104 and then every 8 bars, here also at 112, 120 and 128. What is between stays
"tracks" may be there in place of "track". "tracks":{{}} is every track, so a whole part of the song is repeated. The song ends with bar {}, and gets longer when "into" goes on.
A part that is looped or extended "to bar 96" goes on until that bar. So it is a "repeat", and no "copy"."#,
            song["bars"]
        )
    }

    fn edits(&self, raw: &Edit, project: &Project, song: &Row) -> Result<Vec<Edit>, Wrong> {
        let bars = song.get("bars").and_then(Value::as_i64).unwrap_or(1);
        let (first, last) = span(raw, "bars", bars)?;
        let (begin, end) = span(raw, "into", bars + LONGER)?;
        let (every, long) = (raw.get("every").filter(|every| !every.is_null()), last - first + 1);
        let step = every.and_then(py::int).filter(|every| (long..=end - begin + 1).contains(every));
        if every.is_some() && step.is_none() {
            return Err(Wrong::new(format!("\"every\" is a number of bars, from {long} to {}", end - begin + 1)));
        }
        let by_rule = raw.contains_key("tracks");
        let onto = raw.get("onto").filter(|onto| truthy(onto));
        let kind = |name: &str| tracks(song).iter().rfind(|t| text(t, "name") == name).map_or("", |t| text(t, "kind"));
        let mut out = Vec::new();
        let who = raw.iter().filter(|(name, _)| matches!(name.as_str(), "do" | "track" | "tracks"));
        for one in spread_out(&who.map(|(name, value)| (name.clone(), value.clone())).collect(), song)? {
            let name = track_of(&one).to_owned();
            let goal = match onto {
                Some(onto) => {
                    let to = [("do".to_owned(), json!("repeat")), ("track".to_owned(), onto.clone())];
                    let found = spread_out(&to.into_iter().collect(), song)?;
                    found.first().map(|one| track_of(one).to_owned()).unwrap_or_default()
                }
                None => name.clone(),
            };
            if !matches!(kind(&name), "audio" | "midi") || kind(&goal) != kind(&name) {
                let what = format!("{name} is a {} track", kind(&name));
                return Err(Wrong::never(if onto.is_some() {
                    format!("{what}, and {goal} a {} track", kind(&goal))
                } else {
                    format!("{what}: it has no clips")
                }));
            }
            if !plays(project, &name, first, last) && (!by_rule || !plays(project, &goal, begin, end)) {
                if by_rule {
                    continue;
                }
                return Err(Wrong::never(format!("{name} plays nothing in bars {first} to {last}")));
            }
            let new = if goal == name && begin == first { step.map_or(last + 1, |every| begin + every) } else { begin };
            if new > end {
                return Err(Wrong::new("\"into\" is where it already plays"));
            }
            let mut edit = Edit::new();
            edit.insert("do".into(), "repeat".into());
            edit.insert("track".into(), goal.into());
            if onto.is_some() {
                edit.insert("of".into(), name.into());
            }
            edit.insert("bars".into(), json!([first, last]));
            edit.insert("into".into(), json!([begin, end]));
            edit.insert("goal".into(), new.into());
            if let Some(every) = step {
                edit.insert("every".into(), every.into());
            }
            out.push(edit);
        }
        if out.is_empty() {
            return Err(Wrong::never(format!("nothing plays in bars {first} to {last}")));
        }
        Ok(out)
    }

    fn lines(&self, edit: &Edit, _project: &Project) -> Result<Vec<String>, Wrong> {
        let ((first, last), (begin, end)) = places(edit);
        let of = edit.get("of").and_then(Value::as_str);
        let name = of.unwrap_or(track_of(edit));
        let onto = if of.is_some() { format!(" on {}", track_of(edit)) } else { String::new() };
        let beat = |bar: i64| py::g(bar as f64 * BAR);
        let source = format!("{name}: copy {} {} to ", beat(first - 1), beat(last));
        if let Some(every) = every(edit) {
            let bars = (begin..=end - (last - first)).step_by(every).filter(|bar| of.is_some() || *bar != first);
            return Ok(bars.map(|bar| format!("{source}{}{onto}", beat(bar - 1))).collect());
        }
        Ok(vec![format!("{source}{} until {}{onto}", beat(begin - 1), beat(end))])
    }

    fn plain(&self, edit: &Edit) -> String {
        let (bars, into) = places(edit);
        let (source, goal, track) = (said(bars), said(into), track_of(edit));
        let of = edit.get("of").and_then(Value::as_str);
        if let Some(every) = every(edit) {
            let who = of.map_or_else(|| format!("{track}: {source}"), |of| format!("{of}'s {source} on {track}"));
            return format!("{who} every {every} bars, from bar {} to {}", into.0, into.1);
        }
        match of {
            Some(of) if bars == into => format!("{track} plays what {of} plays, {goal}"),
            Some(of) => format!("{track} plays what {of} plays in {source}, over {goal}"),
            None => format!("{track}: {source} repeated over {goal}"),
        }
    }

    /// The bars that it goes over, where the message has bars of its own. And what a copy leaves behind.
    fn doubt(&self, message: &str, _raw: &Edit, edit: &Edit, project: &Project) -> String {
        let bars = rx!(r"\d+").words(message);
        let bars: HashSet<i64> = bars.iter().filter_map(|n| py::digits(n).parse().ok()).collect();
        let stays = stays(project, edit);
        if bars.len() < 2 {
            return stays;
        }
        let ((first, last), (begin, end)) = places(edit);
        let song = (project.end_beat() / BAR).ceil() as i64;
        let begins = bars.contains(&begin) || [1, first, last + 1, song + 1].contains(&begin);
        let ends = bars.contains(&end) || [song, last].contains(&end) || bars.contains(&(end + 1));
        if begins && ends { stays } else { format!("you didn't say {}", said((begin, end))) }
    }
}

fn every(edit: &Edit) -> Option<usize> {
    edit.get("every")?.as_u64().map(|every| every.max(1) as usize)
}

/// Where it comes from, and where it goes.
fn places(edit: &Edit) -> ((i64, i64), (i64, i64)) {
    let of = |name: &str| edit.get(name).and_then(pair).unwrap_or((1, 1));
    (of("bars"), of("into"))
}

fn span(raw: &Edit, name: &str, most: i64) -> Result<(i64, i64), Wrong> {
    let bars = raw.get(name).ok_or_else(|| Wrong::new(py::repr(name)))?;
    let found = pair(bars).filter(|(first, last)| 1 <= *first && first <= last && *last <= most);
    found.ok_or_else(|| Wrong::new(format!("\"{name}\" goes from a first to a last bar, up to {most}")))
}

fn plays(project: &Project, name: &str, first: i64, last: i64) -> bool {
    let Some(track) = project.tracks().iter().find(|t| text(t, "name") == name) else { return false };
    let (begin, end) = ((first - 1) as f64 * BAR, last as f64 * BAR);
    let there = |clip: &&Value| number(clip, "start") < end && number(clip, "end") > begin;
    list(track, "clips").iter().filter(there).any(|clip| !truthy(get(clip, "off")))
}

/// A copy takes the clips. A mute or a level that is drawn over time stays where it is, and is told.
fn stays(project: &Project, edit: &Edit) -> String {
    let name = edit.get("of").and_then(Value::as_str).unwrap_or(track_of(edit));
    let Some(track) = project.tracks().iter().find(|t| text(t, "name") == name) else { return String::new() };
    let (bars, _) = places(edit);
    let (begin, end) = ((bars.0 - 1) as f64 * BAR, bars.1 as f64 * BAR);
    let moves = get(track, "moves").as_object().into_iter().flatten();
    let some = moves.filter_map(|(what, points)| {
        let what = match what.as_str() {
            "on" => "mutes",
            "volume" => "level moves",
            "pan" => "pan moves",
            _ => return None,
        };
        let within = |point: &Value| point[0].as_f64().is_some_and(|at| begin <= at && at < end);
        points.as_array()?.iter().any(within).then_some(what)
    });
    let some: Vec<&str> = some.collect();
    if some.is_empty() {
        return String::new();
    }
    format!("the {} of {name} in {} stay there, and aren't copied", some.join(" and "), said(bars))
}

fn said((first, last): (i64, i64)) -> String {
    if first == last { format!("bar {first}") } else { format!("bars {first} to {last}") }
}
