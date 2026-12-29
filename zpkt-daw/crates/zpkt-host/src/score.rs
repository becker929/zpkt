//! What a plug-in is told in a song, notes and knobs, when it goes on from the middle of another version of that song.

use std::collections::{BTreeMap, BTreeSet, HashSet};

use crate::model::{Change, Event, Midi};

/// What each parameter was that is moved, by the saved state. None: the plug-in cannot say it.
pub type Saved = BTreeMap<i64, Option<f64>>;

/// The notes that are on when `frame` starts, each with the message that began it.
fn sounding(events: &[Event], frame: i64) -> Vec<Midi> {
    let mut on = Vec::<Midi>::new();
    for (_at, data) in events.iter().take_while(|event| event.0 < frame) {
        let known = on.iter().position(|begun| begun[1] == data[1]);
        match (data[0] == 0x90, known) {
            (true, Some(k)) => on[k] = *data,
            (true, None) => on.push(*data),
            (false, Some(k)) => {
                on.remove(k);
            }
            (false, None) => {}
        }
    }
    on
}

/// `events` from `frame` on, for a plug-in that has played `before` until there: a note it holds that is not in
/// `events` ends at `frame`, one it does not hold yet begins.
pub fn joined(events: &[Event], before: &[Event], frame: i64) -> Vec<Event> {
    let (held, wanted) = (sounding(before, frame), sounding(events, frame));
    let has = |notes: &[Midi], pitch: u8| notes.iter().any(|note| note[1] == pitch);
    let ends = held.iter().filter(|note| !has(&wanted, note[1])).map(|note| (frame, [0x80, note[1], 64]));
    let begins = wanted.iter().filter(|note| !has(&held, note[1])).map(|note| (frame, *note));
    ends.chain(begins).chain(events[events.partition_point(|event| event.0 < frame)..].iter().copied()).collect()
}

/// The first and the last frame at which the two differ.
pub fn changed(events: &[Event], before: &[Event]) -> Option<(i64, i64)> {
    let (now, then): (HashSet<_>, HashSet<_>) = (events.iter().collect(), before.iter().collect());
    let apart = || now.symmetric_difference(&then).map(|event| event.0);
    Some((apart().min()?, apart().max()?))
}

/// What each parameter has been told to be before `frame`, in the order they were first told.
pub fn told(changes: &[Change], frame: i64) -> Vec<(i64, f64)> {
    let mut found = Vec::<(i64, f64)>::new();
    for (_at, param, value) in changes.iter().take_while(|change| change.0 < frame) {
        match found.iter_mut().find(|known| known.0 == *param) {
            Some(known) => known.1 = *value,
            None => found.push((*param, *value)),
        }
    }
    found
}

/// `changes`, for a plug-in that was told `before` until `frame` and goes on there: a parameter that stands elsewhere
/// than it should is set right at `frame`. One that `changes` leaves alone goes back to what it was `saved` as.
pub fn turned(changes: &[Change], before: &[Change], frame: i64, saved: &Saved) -> Vec<Change> {
    let has: BTreeMap<i64, f64> = told(before, frame).into_iter().collect();
    let wanted: BTreeMap<i64, f64> = told(changes, frame).into_iter().collect();
    let params: BTreeSet<i64> = has.keys().chain(wanted.keys()).copied().collect();
    let now = params.into_iter().filter_map(|param| {
        let value = wanted.get(&param).copied().or_else(|| saved.get(&param).copied().flatten())?;
        (has.get(&param) != Some(&value)).then_some((frame, param, value))
    });
    let (first, rest) = changes.split_at(changes.partition_point(|change| change.0 < frame));
    first.iter().copied().chain(now).chain(rest.iter().copied()).collect()
}

/// `changes` for a plug-in that starts at `frame` and was told in its lead-in what holds there.
pub fn come_in_with(changes: &[Change], frame: i64) -> Vec<Change> {
    changes.iter().map(|(at, param, value)| (if *at <= frame { frame - 1 } else { *at }, *param, *value)).collect()
}

/// The first frame at which a parameter is told another value than before, and the last.
pub fn moved(changes: &[Change], before: &[Change], total: i64) -> Option<(i64, i64)> {
    let params: BTreeSet<i64> = changes.iter().chain(before).map(|change| change.1).collect();
    let mut spans = Vec::<(i64, i64)>::new();
    for param in params {
        let of = |made: &[Change]| -> BTreeMap<i64, f64> {
            made.iter().filter(|change| change.1 == param).map(|change| (change.0, change.2)).collect()
        };
        let (one, other) = (of(changes), of(before));
        let (mut now, mut then) = (None, None); // not told anything
        let mut since = None;
        for at in one.keys().chain(other.keys()).copied().collect::<BTreeSet<i64>>() {
            now = one.get(&at).copied().or(now);
            then = other.get(&at).copied().or(then);
            match since {
                None if now != then => since = Some(at),
                Some(from) if now == then => {
                    spans.push((from, at));
                    since = None;
                }
                _ => {}
            }
        }
        spans.extend(since.map(|from| (from, total)));
    }
    Some((spans.iter().map(|span| span.0).min()?, spans.iter().map(|span| span.1).max()?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_note_across_the_place_where_it_starts_is_begun_or_ended() {
        let (on, off, other) = ([0x90, 60, 100], [0x80, 60, 64], [0x90, 64, 90]);
        assert_eq!(joined(&[(10, on), (90, off)], &[], 50), [(50, on), (90, off)]);
        let made = joined(&[(10, other), (90, other)], &[(10, on), (90, off)], 50);
        assert_eq!(made, [(50, off), (50, other), (90, other)]);
        assert_eq!(changed(&[(10, on), (90, off)], &[(10, on), (80, off)]), Some((80, 90)));
        assert_eq!(changed(&[(10, on)], &[(10, on)]), None);
    }

    #[test]
    fn a_parameter_stands_right_when_a_copy_goes_on() {
        let before = [(0, 1, 0.5), (0, 2, 0.1), (100, 1, 0.7)];
        let after = [(0, 1, 0.5), (200, 1, 0.9)];
        let now = turned(&after, &before, 150, &Saved::from([(1, Some(0.0)), (2, Some(0.3))]));
        assert_eq!(now, [(0, 1, 0.5), (150, 1, 0.5), (150, 2, 0.3), (200, 1, 0.9)]);
        assert_eq!(told(&now, 151), [(1, 0.5), (2, 0.3)]);
        assert_eq!(moved(&after, &before, 1000), Some((0, 1000))); // the second is not moved any more
        assert_eq!(moved(&after, &[(0, 1, 0.5)], 1000), Some((200, 1000)));
        assert_eq!(moved(&[(0, 1, 0.5), (100, 1, 0.7), (300, 1, 0.5)], &[(0, 1, 0.5)], 1000), Some((100, 300)));
        assert_eq!(moved(&after, &after, 1000), None);
    }
}
