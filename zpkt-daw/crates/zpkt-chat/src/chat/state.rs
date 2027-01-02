//! Pure, I/O-free state-machine core for multi-model chat turns (`chat::pool`) and page views (`page`).
//!
//! All concurrency invariants (pass-on routing, stop propagation, auto-apply gating, pick/undo/re-render
//! transitions, and crash-recovery settling) live here as pure functions so they can be property-tested
//! and fuzzed directly under `cargo test` in milliseconds without files, sockets, or models.

use std::collections::HashSet;

use serde_json::{Value, json};
use zpkt_words::{Row, py};

use super::pool::{EVERY, Pool, Who, land_of, old_of};
use super::{Turn, id_of, stands, texts};
use crate::words::{self, rows};

/// Determines the next model to receive a passed-on message, or `None` if pass-on does not apply.
pub(crate) fn next_pass_on<F>(
    from: Who,
    passes_on: bool,
    goes_on: bool,
    cascade_smart_slow: bool,
    replies: &[Row],
    can_answer: F,
) -> Option<Who>
where
    F: Fn(Who) -> bool,
{
    if !passes_on || !goes_on {
        return None;
    }
    let later = || EVERY.into_iter().skip_while(|who| *who != from).skip(1);
    let next = later().find(|who| (*who != Who::Depth || cascade_smart_slow) && can_answer(*who))?;
    if replies.iter().any(|reply| later().any(|who| py::said(reply, "by") == who.key())) {
        return None;
    }
    Some(next)
}

/// Computes all models in the transitive pass-on chain starting from `start` (capped for cycle safety).
pub(crate) fn stop_chain(replies: &[Row], start: Who) -> Vec<Who> {
    let went = |who: Who| {
        let last = replies.iter().rev().find(|reply| py::said(reply, "by") == who.key())?;
        Who::of(&py::said(last, "passed"))
    };
    std::iter::successors(Some(start), |who| went(*who)).take(EVERY.len()).collect()
}

/// Inputs to the pure auto-apply gate (`Chat::may_make`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct AutoApplyCheck {
    pub base_matches_now: bool,
    pub non_passed_replies: usize,
    pub has_versions: bool,
    pub has_kept: bool,
    pub has_lines: bool,
    pub has_later_turn: bool,
    pub other_turn_begun: bool,
    pub goes_on: bool,
}

/// Whether a single clear answer may be applied directly into the song without waiting for a pick.
pub(crate) fn can_auto_apply(check: AutoApplyCheck) -> bool {
    let alone = check.non_passed_replies == 1;
    let first = alone && !check.has_versions && !check.has_kept && !check.has_lines;
    first && !check.has_later_turn && !check.other_turn_begun && check.base_matches_now && check.goes_on
}

/// Pure inputs describing a pick/undo request on a multi-model turn.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct PickContext<'a> {
    pub name: &'a str,
    pub old: &'a str,
    pub kept: &'a str,
    pub heard: &'a str,
    pub base_mark: &'a str,
    pub version_exists: bool,
    pub clear_after: bool,
    pub stood: bool,
    pub later_turn_stands: bool,
    pub now_matches_base: bool,
    pub mine_matches_now: bool,
}

/// Pure transition outcome for `Chat::pick`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum PickDecision {
    Reject(&'static str),
    NoOp,
    RerenderAnew,
    Apply { use_base_swap: bool },
}

/// Decides how `Chat::pick` should transition the song and turn state.
pub(crate) fn decide_pick(ctx: PickContext<'_>) -> PickDecision {
    if !(ctx.name == ctx.old || ctx.version_exists || ctx.clear_after) {
        return PickDecision::Reject("this version is not here any more");
    }
    if ctx.name != ctx.old && !ctx.heard.is_empty() && ctx.heard != ctx.base_mark {
        return PickDecision::NoOp;
    }
    let effective_kept = if ctx.kept.is_empty() { ctx.old } else { ctx.kept };
    if ctx.name == effective_kept && !(ctx.name == ctx.old && ctx.kept.is_empty()) {
        return PickDecision::NoOp;
    }
    if ctx.stood && ctx.later_turn_stands {
        return PickDecision::Reject("a later message changed the song. Undo that one first");
    }
    if ctx.name != ctx.old && !ctx.now_matches_base && !(ctx.stood && ctx.mine_matches_now) {
        if ctx.stood {
            return PickDecision::Reject(
                "the song was changed in another way since. Undo this one first, then pick again",
            );
        }
        return PickDecision::RerenderAnew;
    }
    PickDecision::Apply { use_base_swap: ctx.stood && ctx.mine_matches_now }
}

/// Pure check for whether a pending `"about"` crash-marker still needs settling.
pub(crate) fn pending_about_index(rows: &[Row]) -> Option<usize> {
    let of = |row: &Row, what: &str| row.get("type").is_some_and(|t| t == what);
    let last = rows.iter().rposition(|row| of(row, "about"))?;
    let already_closed = rows[last + 1..].iter().any(|row| of(row, "turn") || of(row, "undo") || of(row, "settled"));
    (!already_closed).then_some(last)
}

/// Reconciles an interrupted `"about"` turn against the current on-disk song state.
pub(crate) fn settle_interrupted_turn(
    next_row: &Row,
    was_mark: &str,
    now_mark: &str,
    song_edits: &[String],
    now_equals_base: bool,
    max_land: i64,
) -> Option<Turn> {
    if now_mark == was_mark {
        return None;
    }
    let lines = texts(next_row, "lines");
    let mut turn = Turn::of(next_row);
    if lines.is_empty() || !song_edits.ends_with(&lines) || now_equals_base {
        turn.kept = old_of(&turn).into();
        (turn.edits, turn.lines, turn.changed) = (vec![], vec![], vec![]);
    }
    turn.pool.get_or_insert_default().land = max_land + 1;
    Some(turn)
}

/// Computes all `"thinking"` turns and orphaned `"prompt"` rows that must be marked failed on startup.
pub(crate) fn settle_abandoned_turns(
    all_rows: &[Row],
    since_new_turns: &[Row],
    known_turn_ids: &HashSet<i64>,
    why: &str,
) -> Vec<Turn> {
    let mut out = Vec::new();
    for mut turn in since_new_turns.iter().map(Turn::of) {
        let mut ended = false;
        for reply in turn.pool.iter_mut().flat_map(|pool| &mut pool.replies) {
            if reply.get("state").is_some_and(|state| state == "thinking") {
                reply.insert("state".into(), "failed".into());
                reply.insert("failed".into(), why.into());
                ended = true;
            }
        }
        if ended {
            out.push(turn);
        }
    }
    let of = |row: &Row, what: &str| row.get("type").is_some_and(|t| t == what);
    let begun = all_rows.iter().rposition(|row| of(row, "new")).map_or(0, |at| at + 1);
    for row in all_rows[begun..].iter().filter(|row| of(row, "prompt") && row.contains_key("to")) {
        let Some(id) = row.get("seq").and_then(Value::as_i64).filter(|id| !known_turn_ids.contains(id)) else {
            continue;
        };
        let reply = json!({"by": row["to"], "state": "failed", "failed": why});
        let pool = Pool { replies: reply.as_object().cloned().into_iter().collect(), ..Pool::default() };
        out.push(Turn { message: py::said(row, "text"), id, pool: Some(pool), ..Turn::default() });
    }
    out
}

/// Pure check for whether any other standing turn landed strictly after `turn_row`.
pub(crate) fn has_later_standing_turn(turns: &[Row], turn_row: &Row) -> bool {
    let id = id_of(turn_row);
    let this_land = land_of(turn_row);
    turns.iter().any(|own| id_of(own) != id && stands(own) && land_of(own) > this_land)
}

/// Pure view builder for `/daw/chat` cards (`Page::take`), parameterized by an abstract sound-mark function.
pub(crate) fn build_take<F>(turn: &Row, mark_file: F) -> Value
where
    F: Fn(&str) -> String,
{
    let said = |name: &str| py::said(turn, name);
    let held = |name: &str, or: Value| turn.get(name).cloned().unwrap_or(or);
    let (versions, edits, kept) = (rows(turn, "versions"), rows(turn, "edits"), said("kept"));
    let several = !versions.is_empty();
    let whole_turn = Turn::of(turn);
    let old = if several { old_of(&whole_turn) } else { "before" };
    let mut files = vec![(old.to_owned(), said("before"))];
    if several {
        files.extend(versions.iter().map(|version| (py::said(version, "name"), py::said(version, "after"))));
    } else {
        files.push(("after".into(), said("after")));
    }
    let mut whole = Vec::new();
    if py::yes(turn, "song") || py::yes(turn, "no_sound") {
        whole.push((old.to_owned(), said("song_before")));
    }
    if py::yes(turn, "song") && !kept.is_empty() && kept != old {
        whole.push((kept.clone(), said("song")));
    }
    let places: Vec<(i64, i64)> =
        edits.iter().filter_map(|edit| edit.get("bars").and_then(crate::ears::pair)).collect();
    let first = places.iter().map(|(first, _)| first).min();
    let changed = first.zip(places.iter().map(|(_, last)| last).max()).filter(|_| places.len() == edits.len());
    let mut keys = vec![json!({"key": old, "name": py::capitalized(old)})];
    if several {
        keys.extend(versions.iter().map(|version| {
            let called = version.get("called").unwrap_or(&version["name"]);
            json!({"key": version["name"], "name": called, "says": version["changed"],
                   "by": version.get("by"), "means": py::said(version, "says"), "louder": version["louder"], "failed": py::yes(version, "no_sound")})
        }));
    } else {
        let called = Some(said("called")).filter(|called| !called.is_empty()).unwrap_or_else(|| "After".into());
        keys.push(json!({"key": "after", "name": called, "by": turn.get("by"), "louder": held("louder", Value::Null)}));
    }
    let solos = rows(turn, "solos");
    if !solos.is_empty() {
        files.truncate(1);
        keys = vec![json!({"key": old, "name": "All"})];
        for (n, one) in (1..).zip(&solos) {
            files.push((format!("solo{n}"), py::said(one, "file")));
            keys.push(json!({"key": format!("solo{n}"), "name": one["name"], "n": n, "bars": one.get("bars")}));
        }
    }
    let typed = said("typed");
    let mut doubts = Vec::new();
    let own = versions.iter().filter(|version| py::said(version, "name") == kept);
    for doubt in rows(turn, "doubts").into_iter().chain(own.flat_map(|version| rows(version, "doubts"))) {
        if !doubts.contains(&doubt) {
            doubts.push(doubt);
        }
    }
    let lines = |of: &[Row]| -> Vec<String> {
        of.iter().map(|row| format!("{}: {}", py::said(row, "edit"), py::said(row, "why"))).collect()
    };
    let marks = |of: &[(String, String)]| -> Row {
        let marks = of.iter().map(|(key, file)| (key.clone(), mark_file(file)));
        marks.filter(|(_, mark)| !mark.is_empty()).map(|(key, mark)| (key, mark.into())).collect()
    };
    let used = match kept.as_str() {
        "" if several || edits.is_empty() => old,
        "" => "after",
        kept => kept,
    };
    let replies = rows(turn, "replies");
    let mut last = replies.iter().filter(|reply| !words::passed(reply));
    let sole = last.next().filter(|_| last.next().is_none());
    let words_of = |name: &str| {
        let (own, more) = (sole.map(|reply| py::said(reply, name)).unwrap_or_default(), said(name));
        let more = if more == own { String::new() } else { more };
        [own, more].into_iter().filter(|text| !text.is_empty()).collect::<Vec<_>>().join(" ")
    };
    let told: Vec<Value> = replies
        .iter()
        .map(|reply| {
            json!({"by": reply["by"], "state": reply["state"], "said": py::said(reply, "said"), "failed": py::said(reply, "failed"),
                   "passed": py::said(reply, "passed"),
                   "left_out": lines(&rows(reply, "left_out")), "made": reply.get("made").cloned().unwrap_or_else(|| json!([])),
                   "seconds": reply.get("seconds").and_then(|all| all.get("answer")), "model": py::said(reply, "model")})
        })
        .collect();
    let left_out = [rows(turn, "left_out"), sole.map(|reply| rows(reply, "left_out")).unwrap_or_default()].concat();
    let left_out: Vec<Row> = left_out.into_iter().fold(vec![], |mut all, row| {
        all.extend((!all.contains(&row)).then_some(row));
        all
    });
    let by = if said("model").is_empty() {
        sole.map(|own| py::said(own, "model")).unwrap_or_default()
    } else {
        said("model")
    };
    let some = !edits.is_empty() || py::yes(turn, "lines") || several || !solos.is_empty();
    let mut take = json!({
        "id": held("id", json!(0)), "message": if typed.is_empty() { said("message") } else { typed }, "what": held("changed", json!([])),
        "said": words_of("said"), "failed": words_of("failed"), "doubts": lines(&doubts),
        "replies": told, "note": said("said"), "base": said("base"), "rev": held("rev", json!(0)), "land": held("land", held("id", json!(0))),
        "left_out": lines(&left_out), "no_sound": said("no_sound"), "silent": said("silent"),
        "missing": held("missing", json!([])), "short": held("short", json!({})),
        "blind": several, "used": used, "picked": !kept.is_empty(),
        "meant": versions.iter().any(|version| py::yes(version, "says")),
        "solo": !solos.is_empty(), "in_order": py::yes(turn, "in_order"),
        "plays": turn.get("plays").filter(|plays| zpkt_base::project::truthy(plays)), "keys": if some { keys } else { vec![] },
        "bars": held("bars", json!([])), "changed": changed.map(|(first, last)| [first, last]),
        "sounds": marks(&files), "whole": marks(&whole), "seconds": held("seconds", json!({})), "by": by,
    });
    if py::yes(turn, "then") {
        take["then"] = said("then").into();
    }
    take
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Rng(u64);
    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            self.0
        }
        fn bit(&mut self) -> bool {
            (self.next() >> 63) == 1
        }
        fn pick(&mut self, n: usize) -> usize {
            (self.next() as usize) % n
        }
    }

    fn row_of(v: Value) -> Row {
        v.as_object().cloned().unwrap_or_default()
    }

    #[test]
    fn pass_on_never_repeats_and_respects_order() {
        let enabled = |w: Who| matches!(w, Who::Lightning | Who::Superfast | Who::Power | Who::Depth);
        // Lightning -> Superfast
        assert_eq!(next_pass_on(Who::Lightning, true, true, false, &[], enabled), Some(Who::Superfast));
        // If Superfast already replied, Lightning does NOT pass on to Power
        let replies = vec![row_of(json!({"by": "superfast", "state": "done"}))];
        assert_eq!(next_pass_on(Who::Lightning, true, true, false, &replies, enabled), None);
        // Superfast -> Power
        assert_eq!(next_pass_on(Who::Superfast, true, true, false, &replies, enabled), Some(Who::Power));
        // Power stops when cascade_smart_slow (Depth) is false
        assert_eq!(next_pass_on(Who::Power, true, true, false, &replies, enabled), None);
        // Power -> Depth when cascade_smart_slow is true
        assert_eq!(next_pass_on(Who::Power, true, true, true, &replies, enabled), Some(Who::Depth));
        // Depth has no enabled successor
        assert_eq!(next_pass_on(Who::Depth, true, true, true, &replies, enabled), None);
        // If Depth already replied, Power does NOT pass on again
        let with_depth = vec![row_of(json!({"by": "depth", "state": "done"}))];
        assert_eq!(next_pass_on(Who::Power, true, true, true, &with_depth, enabled), None);
        // Superfast skips Depth when Power is unavailable and cascade_smart_slow is false
        let no_power = |w: Who| matches!(w, Who::Lightning | Who::Superfast | Who::Depth);
        assert_eq!(next_pass_on(Who::Superfast, true, true, false, &[], no_power), None);
        assert_eq!(next_pass_on(Who::Superfast, true, true, true, &[], no_power), Some(Who::Depth));
        // Disabled passes_on or halted turn blocks pass-on
        assert_eq!(next_pass_on(Who::Lightning, false, true, true, &[], enabled), None);
        assert_eq!(next_pass_on(Who::Lightning, true, false, true, &[], enabled), None);
    }

    #[test]
    fn stop_chain_follows_transitive_pass_on_and_breaks_cycles() {
        let chain = vec![
            row_of(json!({"by": "lightning", "state": "passed", "passed": "superfast"})),
            row_of(json!({"by": "superfast", "state": "passed", "passed": "power"})),
        ];
        assert_eq!(stop_chain(&chain, Who::Lightning), vec![Who::Lightning, Who::Superfast, Who::Power]);
        // Synthetic cycle never loops beyond EVERY.len()
        let cyclic = vec![
            row_of(json!({"by": "lightning", "passed": "superfast"})),
            row_of(json!({"by": "superfast", "passed": "lightning"})),
        ];
        assert_eq!(stop_chain(&cyclic, Who::Lightning).len(), EVERY.len());
    }

    #[test]
    fn fuzz_pick_and_auto_apply_invariants() {
        let mut rng = Rng(0x5EED_C0DE);
        let names = ["before", "now", "after", "A", "B", "missing"];
        for _ in 0..3000 {
            let check = AutoApplyCheck {
                base_matches_now: rng.bit(),
                non_passed_replies: rng.pick(4),
                has_versions: rng.bit(),
                has_kept: rng.bit(),
                has_lines: rng.bit(),
                has_later_turn: rng.bit(),
                other_turn_begun: rng.bit(),
                goes_on: rng.bit(),
            };
            let allowed = can_auto_apply(check);
            if allowed {
                assert!(check.base_matches_now && check.goes_on);
                assert_eq!(check.non_passed_replies, 1);
                assert!(!check.has_versions && !check.has_kept && !check.has_lines);
                assert!(!check.has_later_turn && !check.other_turn_begun);
            }

            let old = if rng.bit() { "before" } else { "now" };
            let name = names[rng.pick(names.len())];
            let kept = if rng.bit() { "" } else { names[rng.pick(4)] };
            let base_mark = "mark1";
            let heard = ["", "mark1", "mark_stale"][rng.pick(3)];
            let ctx = PickContext {
                name,
                old,
                kept,
                heard,
                base_mark,
                version_exists: matches!(name, "A" | "B"),
                clear_after: name == "after" && rng.bit(),
                stood: rng.bit(),
                later_turn_stands: rng.bit(),
                now_matches_base: rng.bit(),
                mine_matches_now: rng.bit(),
            };
            let decision = decide_pick(ctx);
            // Invariant: never apply a non-old pick onto a drifted song without mine_matches_now
            if let PickDecision::Apply { .. } = decision
                && ctx.name != ctx.old
            {
                assert!(ctx.now_matches_base || (ctx.stood && ctx.mine_matches_now));
                assert!(ctx.heard.is_empty() || ctx.heard == ctx.base_mark);
            }
            // Invariant: never undo or switch a standing turn if a later turn stands on it
            if ctx.stood
                && ctx.later_turn_stands
                && (ctx.name == ctx.old || ctx.version_exists || ctx.clear_after)
                && (ctx.name == ctx.old || ctx.heard.is_empty() || ctx.heard == ctx.base_mark)
            {
                assert!(!matches!(decision, PickDecision::Apply { .. } | PickDecision::RerenderAnew));
            }
        }
    }

    #[test]
    fn fuzz_settle_leaves_no_thinking_or_orphan_prompts() {
        let mut rng = Rng(0xDEAD_BEEF);
        for _ in 0..500 {
            let mut all = Vec::new();
            let mut since_new = Vec::new();
            let mut known = HashSet::new();
            let n = 1 + rng.pick(10);
            for i in 1..=n as i64 {
                all.push(row_of(json!({"type": "prompt", "seq": i, "text": format!("edit {i}"), "to": "deepseek"})));
                if rng.bit() {
                    known.insert(i);
                    let state = ["thinking", "done", "failed"][rng.pick(3)];
                    let turn = row_of(json!({
                        "type": "turn", "id": i, "message": format!("edit {i}"),
                        "replies": [{"by": "deepseek", "state": state}]
                    }));
                    all.push(turn.clone());
                    since_new.push(turn);
                }
            }
            let fixed = settle_abandoned_turns(&all, &since_new, &known, "restarted");
            // Every returned turn must have zero remaining "thinking" replies
            for t in &fixed {
                let pool = t.pool.as_ref().expect("settled turns carry a pool");
                assert!(pool.replies.iter().all(|r| r.get("state").and_then(Value::as_str) != Some("thinking")));
            }
            // Every orphaned prompt id (not in known) must be recovered
            let recovered_ids: HashSet<i64> = fixed.iter().map(|t| t.id).collect();
            for i in 1..=n as i64 {
                if !known.contains(&i) {
                    assert!(recovered_ids.contains(&i));
                }
            }
        }
    }

    #[test]
    fn build_take_never_leaks_paths_and_handles_edge_turns() {
        let turn = row_of(json!({
            "id": 7,
            "message": "cut bars 9 to 12",
            "before": "/secret/path/before.wav",
            "song_before": "/secret/path/song_before.wav",
            "song": "/secret/path/song_after.wav",
            "kept": "A",
            "versions": [
                {"name": "A", "called": "Bars 9 to 12 gone", "changed": ["Removed bars 9 to 12"], "after": "/secret/path/a.wav", "louder": -0.2, "no_sound": "", "by": ["zpkt"]},
                {"name": "B", "called": "Bars 9 to 12 empty", "changed": ["Cleared bars 9 to 12"], "after": "/secret/path/b.wav", "louder": -1.5, "no_sound": "", "by": ["zpkt"]}
            ],
            "replies": [
                {"by": "lfm3", "state": "passed", "passed": "deepseek", "said": "passed on"},
                {"by": "deepseek", "state": "done", "said": "Two options ready", "made": ["A", "B"]}
            ]
        }));
        let view =
            build_take(&turn, |path| if path.is_empty() { String::new() } else { format!("tok_{}", path.len()) });
        let serialized = view.to_string();
        assert!(!serialized.contains("/secret/path"), "raw file path leaked into page view: {serialized}");
        assert_eq!(view["used"], "A");
        assert_eq!(view["blind"], true);
        assert_eq!(view["picked"], true);
        assert_eq!(view["sounds"]["A"], format!("tok_{}", "/secret/path/a.wav".len()));
        assert_eq!(view["whole"]["A"], format!("tok_{}", "/secret/path/song_after.wav".len()));
    }
}
