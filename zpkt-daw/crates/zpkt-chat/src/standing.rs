//! Rules that the person gives in a conversation, as "from now on don't touch the vocals", for as long as it goes on.
//!
//! The model reads the last eight messages. A rule of before that was forgotten, and no model could keep it (hard questions of
//! December 29, 2026: "limit-1" to "limit-3"). So a rule goes along with every later message, in the person's own words. One that is
//! among those eight is there already, and isn't said twice.
//!
//! **What is a rule**: a sentence with "from now on", "never", "always" and the like. Or one that puts something out of reach,
//! "leave the vocals alone", in a message that asked for nothing else: beside an edit it may be about that edit alone.
//!
//! **A rule ends** when the person takes it back: "you may touch the vocals again" ends those about the vocals, "forget that rule"
//! the last one, and "forget all rules" each of them. A new conversation begins without any.
//!
//! No model is asked for any of this, and nothing goes to one that this conversation didn't send before.

use std::collections::BTreeSet;

use zpkt_base::project::text;
use zpkt_project::time::Time;
use zpkt_words::message::Message;
use zpkt_words::orders::Edit;
use zpkt_words::rx::Rx;
use zpkt_words::{Row, py, rx};

use crate::words::{sentences, track, track_of};
use crate::{checks, time};

/// Rules that go along. Of more the last ones.
const MOST: usize = 8;
/// Letters of one.
const LONGEST: usize = 200;
/// Letters of the message before, where a rule only says "them".
const ABOUT: usize = 100;

const DOES: &str = r"(?:touch|chang|edit|alter|modif|mov|mut|unmut|solo|remov|delet|cut|turn|rais|lower|boost|push|pan|add|put|us|mak|go|let|mess|play|renam|shift|cop|loop|compress|driv|eq|fad|send|ask|giv|tak|bring|leav|keep|set|exceed|pick|swap|replac)(?:e|es|ing|ed|t|te|ting|y)?";

/// It holds for all that comes.
fn for_good() -> &'static Rx {
    rx!(
        [
            r"(?i)\bfrom (?:now|here|this point) on\b|\bfor the rest of\b|\bwhatever (?:else )?I (?:say|ask|do)\b|\buntil I (?:say|tell)\b|\bno matter what\b|\bat all times\b|\bstanding rule\b|\bas a rule\b".into(),
            // not "I never liked it" and "the clap is always late"
            format!(r"\bnever (?:ever )?(?:again )?{DOES}\b|(?:\A|, |\band )always {DOES}\b"),
            format!(r"\b(?:do not|don'?t|don\x{{2019}}t) (?:you )?ever\b|\b(?:do not|don'?t|don\x{{2019}}t) (?:ever )?{DOES}\b.*\b(?:any ?more|ever|again)\b"),
            r"\b(?:no|nothing|none)\b.{0,40}\b(?:ever|may|must|should|can|is allowed to|goes|gets)\b.{0,30}\b(?:above|below|over|under|past|beyond|louder|quieter|higher|lower)\b".into(),
        ]
        .join("|")
    )
}

/// It puts something out of reach.
fn hands_off() -> &'static Rx {
    rx!(concat!(
        r"(?i)\b(?:do not|don'?t|don\x{2019}t|never|please no|stop) (?:ever )?(?:touch|chang|edit|alter|modify|mess(?:ing)? with|mut|unmut|mov|remov|delet)(?:e|ing)?\b",
        r"|\b(?:leave|keep)\b.{1,60}\b(?:alone|untouched|in peace|as (?:it|they|that|is|are)\b|the way (?:it|they|that)|like (?:it|they|that) (?:is|are))",
        r"|\b(?:hands off|off[- ]limits)\b|\bonly (?:ever )?(?:touch|change|edit|alter|work on)\b",
        r"|\bkeep\b.{1,60}\b(?:at or (?:below|under|above)|below|under|above|at most|at least)\b"
    ))
}

/// All of a track, so any edit of it breaks the rule.
fn all_of_it() -> &'static Rx {
    rx!(concat!(
        r"(?i)\b(?:do not|don'?t|don\x{2019}t|never|stop) (?:ever )?(?:touch|chang|edit|alter|modify|mess(?:ing)? with)(?:e|ing)?\b",
        r"|\b(?:leave|keep)\b.{1,60}\b(?:alone|untouched|in peace|as (?:it|they|that|is|are)\b|the way (?:it|they|that)|like (?:it|they|that) (?:is|are))",
        r"|\b(?:hands off|off[- ]limits)\b"
    ))
}

fn but_for() -> &'static Rx {
    rx!(r"(?i)\b(?:except|but|apart from|besides|other than|only|unless|outside)\b")
}

/// The person takes a rule back.
fn lifts() -> &'static Rx {
    rx!([
        format!(r"(?i)\b(?:you|it'?s|that'?s|ok(?:ay)?|fine|feel|now)\b.{{0,20}}\b(?:may|can|free|allowed|fine|ok(?:ay)?)\b(?: to)?(?: now)?(?: again)? {DOES}\b"),
        r"\b(?:forget|ignore|drop|lift|remove|cancel|scrap|take back|undo|end|stop|skip|never ?mind)\b.{0,50}\b(?:rules?|limits?|restrictions?|what I (?:said|told)|I said|I told)\b".into(),
        r"\b(?:rules?|limits?|restrictions?)\b.{0,40}\b(?:is|are|'s)\b.{0,12}\b(?:gone|off|over|lifted|done|void|no longer)\b|\bno more (?:rules|limits|restrictions)\b|\bno longer off[- ]limits\b".into(),
        r"\b(?:is|are)\b.{0,12}\b(?:open|free|fair game|back in play)\b(?: again)?".into(),
        r"\b(?:doesn'?t|don'?t|does not|do not|no longer)\b.{0,12}\b(?:holds?|appl(?:y|ies)|counts?)\b".into(),
    ]
    .join("|"))
}

/// A rule that stands.
#[derive(Clone, Debug, PartialEq)]
pub struct Rule {
    /// The number of its message.
    pub id: i64,
    /// In the person's words.
    pub says: String,
    /// The message before it, for "don't touch them from now on".
    about: String,
    /// The tracks that it names.
    names: BTreeSet<String>,
    /// Any edit of these tracks breaks it.
    whole: bool,
    /// What it talks of, beside names and the words of every rule.
    words: BTreeSet<String>,
    /// Its bar numbers moved after a `-time` edit, so the model has to see the new ones.
    moved: bool,
}

fn move_bars(text: &str, times: &[Time]) -> Option<(String, bool)> {
    let bars = rx!(r"(?i)\b(bars?)\s+(\d+)(?:\s*(?:-|\x{2013}|to|thru|through|until)\s*(?:bar\s+)?(\d+))?\b");
    let (mut had, mut kept, mut changed) = (false, false, false);
    let out = bars.sub(text, |found| {
        let a: i64 = py::digits(found.at(2)).parse().unwrap_or(0);
        let b: i64 = found.get(3).and_then(|s| py::digits(s).parse().ok()).unwrap_or(a);
        if a < 1 || b < a {
            return found.at(0).to_owned();
        }
        had = true;
        let cap = found.at(1).starts_with('B');
        match time::now(times, (a, b)) {
            Some((na, nb)) => {
                kept = true;
                changed |= (na, nb) != (a, b);
                let head = match (cap, na == nb) {
                    (true, true) => "Bar",
                    (true, false) => "Bars",
                    (false, true) => "bar",
                    (false, false) => "bars",
                };
                if na == nb { format!("{head} {na}") } else { format!("{head} {na} to {nb}") }
            }
            None => {
                changed = true;
                "(removed)".to_owned()
            }
        }
    });
    (!had || kept).then_some((out, changed))
}

fn names_in(said: &str, state: &Row) -> BTreeSet<String> {
    let song = checks::song_of(state);
    let plays = |name: &String| track(state, name).is_some_and(|t| !matches!(text(t, "kind"), "main"));
    Message::new(&song, said).hits.iter().flat_map(|hit| hit.names.clone()).filter(plays).collect()
}

fn words_in(said: &str) -> BTreeSet<String> {
    const EVERY: &str = "from|now|here|on|never|ever|always|again|any|anymore|more|all|every|touch|change|changes|edit|move|alter|please|forget|ignore|drop|lift|remove|cancel|scrap|take|back|undo|rule|rules|limit|limits|restriction|restrictions|that|this|those|these|them|they|the|you|your|may|can|okay|fine|free|feel|allowed|what|said|told|about|with|whatever|say|don|not|doesn|hold|holds|apply|applies|count|counts|for|and|but|just|leave|keep|alone|only|song|open|are|was|isn|its|mind|nevermind|have|gave|earlier|before|longer|above|below|over|under|goes|gets|will|should|must|yes|actually|stop|done|gone|off|let|make";
    let every: BTreeSet<&str> = EVERY.split('|').collect();
    let low = said.to_lowercase();
    let some = rx!(r"-?\d+(?:\.\d+)?|[a-z]{3,}").words(&low);
    some.into_iter().filter(|word| !every.contains(word)).map(|word| word.trim_end_matches('s').to_owned()).collect()
}

/// Takes the rules out that this sentence takes back. False: it fits none, or says nothing of the kind.
fn lifted(rules: &mut Vec<Rule>, said: &str, state: &Row) -> bool {
    if said.trim_end().ends_with('?') || but_for().has(said) || !lifts().has(said) {
        return false;
    }
    let (names, words) = (names_in(said, state), words_in(said));
    let many = rules.len();
    rules.retain(|rule| rule.names.is_disjoint(&names) && rule.words.is_disjoint(&words));
    if rules.len() < many {
        return true;
    }
    if !names.is_empty() || !words.is_empty() || !rx!(r"(?i)\b(?:rules?|limits?|restrictions?|said|told)\b").has(said) {
        return false; // it is about something else
    }
    if rx!(r"(?i)\b(?:all|every|any|those|these|no more|the|my) (?:\w+ )?(?:rules|limits|restrictions)\b|\bno more\b")
        .has(said)
    {
        rules.clear();
    } else {
        rules.pop();
    }
    rules.len() < many
}

/// The rules that stand after these messages, the oldest first. `turns`: "message" and what came of it, with the names that the
/// tracks have now. `message`: the one that is asked now. It can take a rule back, and gives none that has to be told again.
pub fn after(turns: &[Row], message: &str, state: &Row) -> Vec<Rule> {
    let mut rules: Vec<Rule> = Vec::new();
    let mut last = String::new();
    for turn in turns {
        let whole = py::said(turn, "message");
        let asks = py::yes(turn, "edits") || py::yes(turn, "versions");
        for said in sentences(&whole) {
            if lifted(&mut rules, &said, state) || said.trim_end().ends_with('?') {
                continue;
            }
            if !for_good().has(&said) && (asks || !hands_off().has(&said)) {
                continue;
            }
            let names = names_in(&said, state);
            let them = names.is_empty() && rx!(r"(?i)\b(?:them|it|they|those|these|that|this)\b").has(&said);
            let rule = Rule {
                id: turn.get("id").and_then(serde_json::Value::as_i64).unwrap_or(0),
                about: if them { py::first(&last, ABOUT).to_owned() } else { String::new() },
                whole: all_of_it().has(&said) && !but_for().has(&said) && crate::words::places(&said).is_empty(),
                words: words_in(&said),
                says: py::first(&said, LONGEST).to_owned(),
                names,
                moved: false,
            };
            rules.retain(|one| !one.says.eq_ignore_ascii_case(&rule.says)); // said twice is one rule
            rules.push(rule);
        }
        let stands = py::yes(turn, "lines") && !crate::chat::OLD.contains(&py::said(turn, "kept").as_str());
        if stands {
            let lines: Vec<String> = turn
                .get("lines")
                .and_then(serde_json::Value::as_array)
                .into_iter()
                .flatten()
                .map(py::text_of)
                .collect();
            let times = time::times(&lines);
            if !times.is_empty() {
                rules.retain_mut(|rule| {
                    let Some((says, changed)) = move_bars(&rule.says, &times) else { return false };
                    if changed {
                        rule.says = says;
                        rule.words = words_in(&rule.says);
                        rule.moved = true;
                    }
                    if !rule.about.is_empty()
                        && let Some((about, true)) = move_bars(&rule.about, &times)
                    {
                        rule.about = about;
                    }
                    true
                });
            }
        }
        last = whole;
    }
    for said in sentences(message) {
        lifted(&mut rules, &said, state);
    }
    rules.split_off(rules.len().saturating_sub(MOST))
}

/// The rules as they stand behind a message, "" without any. `seen`: the messages that the model reads anyway.
pub fn told(rules: &[Rule], seen: &[Row]) -> String {
    let there = |rule: &&Rule| {
        rule.moved || !seen.iter().any(|turn| turn.get("id").and_then(serde_json::Value::as_i64) == Some(rule.id))
    };
    let each = rules.iter().filter(there).map(|rule| {
        let after = if rule.about.is_empty() {
            String::new()
        } else {
            format!(" (I said that right after \"{}\")", rule.about)
        };
        format!("- \"{}\"{after}", rule.says)
    });
    let each: Vec<String> = each.collect();
    if each.is_empty() {
        return String::new();
    }
    format!(
        "\n\nWHAT I SAID EARLIER IN THIS CONVERSATION, and it still holds:\n{}\nNo edit may break it. Where the message above would, do the \
         rest of it, and say in one sentence what you left out and why.",
        each.join("\n")
    )
}

/// The rule that an edit breaks, in the person's words. Only those that put a whole track out of reach can be told in code.
pub fn broken<'a>(rules: &'a [Rule], edit: &Edit) -> Option<&'a str> {
    rules.iter().find(|rule| rule.whole && rule.names.contains(track_of(edit))).map(|rule| rule.says.as_str())
}

/// The same for many edits.
pub fn first_broken<'a>(rules: &'a [Rule], edits: &[Edit]) -> Option<&'a str> {
    edits.iter().find_map(|edit| broken(rules, edit))
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use super::*;

    fn row(value: Value) -> Row {
        value.as_object().cloned().unwrap_or_default()
    }

    fn song() -> Row {
        let track =
            |(n, name): (usize, &str)| json!({"n": n, "name": name, "kind": "audio", "role": "", "into": "main"});
        let names = ["Vocals", "Vocals high", "Hats", "Saw chord", "Kick", "Bass"];
        row(json!({"bars": 84, "tracks": names.into_iter().enumerate().map(track).collect::<Vec<_>>()}))
    }

    /// "+" before a message: it made an edit.
    fn stand(said: &[&str], now: &str) -> Vec<String> {
        let turn = |(id, text): (i64, &&str)| {
            let edits =
                if text.starts_with('+') { json!([{"do": "level", "track": "Hats", "by": -1}]) } else { json!([]) };
            row(json!({"id": id, "message": text.trim_start_matches('+'), "edits": edits}))
        };
        let turns: Vec<Row> = (1..).zip(said).map(turn).collect();
        after(&turns, now, &song()).into_iter().map(|rule| rule.says).collect()
    }

    #[test]
    fn what_is_a_rule() {
        for said in [
            "From now on don't touch the vocals, whatever I say",
            "Don't touch the vocals",
            "leave the vocals alone",
            "No fader ever goes above -6 dB in this song",
            "never mute the kick",
            "From now on only change bars 61 to 84",
            "Keep the hats below -8 dB",
            "the vocals are off limits",
            "always leave the kick in",
            "don\u{2019}t change the bass any more",
            "+hats down 1 dB, and from now on never touch the vocals",
        ] {
            assert_eq!(stand(&[said], "hats down").len(), 1, "{said}");
        }
        for said in [
            "hats down 2 dB",
            "I never liked that hat",
            "the clap is always late",
            "should I leave the vocals alone?",
            "I can't hear the kick any more",
            "+hats down 2 dB, but don't touch the kick",
            "bring the vocals back",
            "leave it",
            "never mind",
            "which tracks never play?",
            "keep B",
            "you can hear the kick now",
        ] {
            assert_eq!(stand(&[said], "hats down"), Vec::<String>::new(), "{said}");
        }
        assert_eq!(
            stand(&["+Hats down 2 dB. From now on never touch the vocals. Thanks!"], ""),
            ["From now on never touch the vocals."]
        );
    }

    #[test]
    fn a_rule_ends_when_it_is_taken_back() {
        let (vocals, fader) = ("From now on don't touch the vocals", "No fader ever goes above -6 dB");
        for (said, left) in [
            ("ok, you may touch the vocals again", vec![fader]),
            ("you can change the vocals now", vec![fader]),
            ("the vocals are open again", vec![fader]),
            ("forget what I said about the vocals", vec![fader]),
            ("drop the -6 dB limit", vec![vocals]),
            ("forget that rule", vec![vocals]),
            ("forget all the rules", vec![]),
            ("no more limits", vec![]),
            ("ignore the rules from before", vec![]),
            ("can you touch the vocals again?", vec![vocals, fader]),
            ("you can mute the hats", vec![vocals, fader]),
            ("mute the vocals", vec![vocals, fader]),
            ("remove the bass", vec![vocals, fader]),
            ("the -6 dB rule doesn't apply any more", vec![vocals]),
        ] {
            assert_eq!(stand(&[vocals, fader], said), left, "now: {said}");
            assert_eq!(stand(&[vocals, fader, said], "hats down"), left, "before: {said}");
        }
        assert_eq!(stand(&[vocals, "you may touch the vocals again", vocals], ""), [vocals]);
        assert_eq!(stand(&[vocals, vocals], ""), [vocals]);
        let but = "you may change everything except the vocals";
        assert_eq!(stand(&[vocals, but], ""), [vocals]);
    }

    #[test]
    fn it_is_told_once_and_in_short() {
        let turns: Vec<Row> = [
            json!({"id": 1, "message": "the saw chord down 2 dB", "edits": [{"do": "level"}]}),
            json!({"id": 2, "message": "never touch it again"}),
            json!({"id": 3, "message": "don't touch the vocals"}),
        ]
        .map(row)
        .into();
        let rules = after(&turns, "", &song());
        let all = told(&rules, &[]);
        assert!(all.contains("- \"never touch it again\" (I said that right after \"the saw chord down 2 dB\")\n- \"don't touch the vocals\"\n"), "{all}");
        assert!(!told(&rules, &turns[1..2]).contains("never touch it") && told(&rules, &turns).is_empty());
        let many: Vec<String> = (0..20).map(|n| format!("never go above -{n} dB {}", "x".repeat(300))).collect();
        let many: Vec<&str> = many.iter().map(String::as_str).collect();
        let some = stand(&many, "");
        assert!(
            some.len() == MOST
                && some.iter().all(|one| one.len() == LONGEST)
                && some[7].starts_with("never go above -19")
        );
    }

    #[test]
    fn an_edit_that_breaks_one() {
        let of = |said: &str, track: &str| {
            let rules = after(&[row(json!({"id": 1, "message": said}))], "", &song());
            broken(&rules, &row(json!({"do": "mute", "track": track}))).is_some()
        };
        assert!(of("don't touch the vocals", "Vocals") && of("leave the saw chord as it is", "Saw chord"));
        assert!(!of("don't touch the vocals", "Hats") && !of("never mute the kick", "Kick")); // it may still be turned down
        assert!(!of("only change the hats", "Hats") && !of("don't touch anything but the hats", "Hats"));
        assert!(!of("don't touch the vocals in bars 1 to 8", "Vocals")); // only there
    }

    #[test]
    fn rules_move_with_deleted_time() {
        let turns: Vec<Row> = [
            json!({"id": 1, "message": "From now on only change bars 61 to 84"}),
            json!({"id": 2, "message": "don't touch the vocals in bars 1 to 8"}),
            json!({"id": 3, "message": "keep only bars 69 to 76", "lines": ["-time but 272 304"], "kept": "after"}),
        ]
        .map(row)
        .into();
        let rules = after(&turns, "", &song());
        let says: Vec<&str> = rules.iter().map(|rule| rule.says.as_str()).collect();
        assert_eq!(says, ["From now on only change bars 1 to 8"]);
        assert!(told(&rules, &turns).contains("only change bars 1 to 8"));
        // Undone `-time` leaves the original bars
        let mut undone = turns;
        undone[2].insert("kept".into(), "before".into());
        let rules = after(&undone, "", &song());
        let says: Vec<&str> = rules.iter().map(|rule| rule.says.as_str()).collect();
        assert_eq!(says, ["From now on only change bars 61 to 84", "don't touch the vocals in bars 1 to 8"]);
    }
}
