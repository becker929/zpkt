//! Which tracks of a song can be heard, and in which bars: the one rule for the chat and for `zpkt daw hear`.
//!
//! A track with clips can be silent: it is muted, or a track, group or bus on its way to the master is. And a bus has no clips,
//! and is heard where its members are. This goes by the project alone: clips, switches, faders and where each track plays into.
//! (`zpkt.daw.chat_ears.heard` is the same in Python.)

use std::collections::{BTreeSet, HashMap, HashSet};

use serde_json::Value;
use zpkt_base::Project;
use zpkt_base::project::{get, id, list, number, text, truthy};

use crate::words::BAR;

/// A fader or a send this low (-60 dB) is as good as shut.
const FAINT: f64 = 1e-3;

pub type Bars = BTreeSet<i64>;

/// Where a track is heard, and why it never is, or "".
pub struct Heard {
    /// By any way, also by a return that it sends to.
    pub bars: Bars,
    pub why: String,
    /// Has it no clip, and nothing that plays into it one, switched on or not?
    pub empty: bool,
    /// The bars in which every track, group and bus on its own way to the master is on, whatever it plays.
    pub way: Bars,
}

impl Heard {
    /// Does it get to the master itself in one of these bars, and not only what it sends to a return?
    pub fn itself(&self, first: i64, last: i64) -> bool {
        self.bars.range(first..=last).any(|bar| self.way.contains(bar))
    }
}

/// Bars as stretches, first and last.
pub fn spans(bars: &Bars) -> Vec<[i64; 2]> {
    let mut out: Vec<[i64; 2]> = Vec::new();
    for bar in bars {
        match out.last_mut() {
            Some(last) if *bar == last[1] + 1 => last[1] = *bar,
            _ => out.push([*bar, *bar]),
        }
    }
    out
}

/// The bars in which a track has clips that are on.
pub fn clips(track: &Value) -> Bars {
    let on = list(track, "clips").iter().filter(|clip| !truthy(get(clip, "off")));
    on.flat_map(|clip| {
        let first = (number(clip, "start") / BAR).floor() as i64 + 1;
        first..=first.max((number(clip, "end") / BAR).ceil() as i64)
    })
    .collect()
}

/// The bars in which it is switched on, also where that is drawn.
fn open(track: &Value, bars: i64) -> Bars {
    let drawn = list(get(track, "moves"), "on");
    let Some(first) = drawn.first() else {
        let on = track.get("on").is_none_or(truthy);
        return if on { (1..=bars).collect() } else { Bars::new() };
    };
    let (at, on) = (|point: &Value| point[0].as_f64().unwrap_or(0.0), |point: &Value| truthy(&point[1]));
    let first = on(first);
    let is_on = |bar: &i64| {
        let (from, to) = ((*bar - 1) as f64 * BAR, *bar as f64 * BAR);
        let begins = drawn.iter().rfind(|point| at(point) <= from).map_or(first, on);
        begins || drawn.iter().any(|point| from < at(point) && at(point) < to && on(point))
    };
    (1..=bars).filter(is_on).collect()
}

fn both(one: &Bars, other: &Bars) -> Bars {
    one.intersection(other).copied().collect()
}

/// The song's tracks, and who plays into whom.
pub struct Ways<'a> {
    project: &'a Project,
    bars: i64,
    open: HashMap<i64, Bars>,
    shut: HashSet<i64>,
    returns: Vec<&'a Value>,
    feeds: HashMap<i64, Vec<&'a Value>>,
    into: HashMap<i64, &'a Value>,
    made: HashMap<i64, Bars>,
    out: HashMap<i64, (Bars, String)>,
}

/// Does it send there? A return sends nothing on.
fn sent(track: &Value, at: usize) -> bool {
    text(track, "kind") != "return"
        && list(track, "sends").get(at).and_then(Value::as_f64).is_some_and(|size| size >= FAINT)
}

impl<'a> Ways<'a> {
    pub fn of(project: &'a Project) -> Ways<'a> {
        let (tracks, bars) = (project.tracks(), ((project.end_beat() / BAR).ceil() as i64).max(1));
        let feeds: HashMap<i64, Vec<&Value>> = tracks.iter().map(|t| (id(t), project.feeders(t))).collect();
        let faint = |t: &&Value| number(t, "volume") < FAINT && get(t, "moves").get("volume").is_none();
        Ways {
            project,
            bars,
            open: tracks.iter().map(|t| (id(t), open(t, bars))).collect(),
            shut: tracks.iter().filter(faint).map(id).collect(),
            returns: project.returns(),
            into: tracks.iter().flat_map(|t| feeds[&id(t)].iter().map(move |f| (id(f), t))).collect(),
            feeds,
            made: HashMap::new(),
            out: HashMap::new(),
        }
    }

    /// How many bars the song has.
    pub fn bars(&self) -> i64 {
        self.bars
    }

    /// The bars in which something comes out of it.
    fn own(&mut self, track: &'a Value, seen: &[i64]) -> Bars {
        let me = id(track);
        if self.made.contains_key(&me) || seen.contains(&me) {
            return self.made.get(&me).cloned().unwrap_or_default();
        }
        let further = [seen, &[me]].concat();
        let mut comes = if matches!(text(track, "kind"), "audio" | "midi") { clips(track) } else { Bars::new() };
        for one in self.feeds[&me].clone() {
            comes.extend(self.own(one, &further));
        }
        if text(track, "kind") == "return"
            && let Some(at) = self.returns.iter().position(|one| id(one) == me)
        {
            for one in self.project.tracks().iter().filter(|one| sent(one, at)) {
                comes.extend(self.own(one, &further));
            }
        }
        let comes = if self.shut.contains(&me) { Bars::new() } else { both(&comes, &self.open[&me]) };
        self.made.insert(me, comes.clone());
        comes
    }

    /// The bars in which what comes out of it reaches the master by where it plays into, and what stands in its way.
    fn onward(&mut self, track: &Value, seen: &[i64]) -> (Bars, String) {
        let me = id(track);
        if text(track, "kind") == "main" {
            return ((1..=self.bars).collect(), String::new());
        }
        let nowhere = || (Bars::new(), "it goes nowhere".to_owned());
        if self.out.contains_key(&me) || seen.contains(&me) {
            return self.out.get(&me).cloned().unwrap_or_else(nowhere);
        }
        let (mut found, mut why) = nowhere();
        if let Some(to) = self.into.get(&me).copied() {
            let (its, shut) = (id(to), self.shut.contains(&id(to)));
            (found, why) = self.onward(to, &[seen, &[me]].concat());
            found = if shut { Bars::new() } else { both(&found, &self.open[&its]) };
            if found.is_empty() && why.is_empty() {
                why = format!("{} is {}", text(to, "name"), if shut { "all the way down" } else { "muted" });
            }
        }
        self.out.insert(me, (found.clone(), why.clone()));
        (found, why)
    }

    /// The bars in which what it sends to a return reaches the master.
    fn by_returns(&mut self, track: &Value) -> Bars {
        let mut found = Bars::new();
        for (at, back) in self.returns.clone().into_iter().enumerate() {
            if sent(track, at) && !self.shut.contains(&id(back)) {
                found.extend(both(&self.onward(back, &[]).0, &self.open[&id(back)]));
            }
        }
        found
    }

    /// The tracks with a clip, and those that they play into, on and on.
    fn full(&self) -> HashSet<i64> {
        let own = |t: &&Value| matches!(text(t, "kind"), "audio" | "midi") && !clips(t).is_empty();
        let mut full: HashSet<i64> = self.project.tracks().iter().filter(own).map(id).collect();
        let mut more = full.clone();
        while !more.is_empty() {
            let mut next: HashSet<i64> = more.iter().filter_map(|one| self.into.get(one)).map(|to| id(to)).collect();
            for track in self.project.tracks().iter().filter(|t| more.contains(&id(t))) {
                let sent = self.returns.iter().enumerate().filter(|(at, _)| sent(track, *at));
                next.extend(sent.map(|(_, back)| id(back)));
            }
            more = next.difference(&full).copied().collect();
            full.extend(&more);
        }
        full
    }

    /// For each track of the project, in its order.
    pub fn heard(&mut self) -> Vec<Heard> {
        let (full, mut out) = (self.full(), Vec::new());
        for track in self.project.tracks() {
            let (me, comes, (way, stop)) = (id(track), self.own(track, &[]), self.onward(track, &[]));
            let mut bars = both(&comes, &way);
            bars.extend(both(&comes, &self.by_returns(track)));
            let why = if !bars.is_empty() {
                String::new()
            } else if self.shut.contains(&me) {
                "it is all the way down".into()
            } else if self.open[&me].is_empty() {
                "it is muted".into()
            } else if comes.is_empty() {
                "nothing plays on it".into()
            } else if stop.is_empty() {
                "nothing of it comes through".into()
            } else {
                stop
            };
            out.push(Heard { bars, why, empty: !full.contains(&me), way });
        }
        out
    }

    /// What it plays into, on and on, without the master.
    pub fn after(&self, track: &Value) -> Vec<&'a Value> {
        let mut out: Vec<&Value> = Vec::new();
        let mut at = self.into.get(&id(track)).copied();
        while let Some(to) = at.filter(|to| text(to, "kind") != "main" && !out.iter().any(|one| id(one) == id(to))) {
            out.push(to);
            at = self.into.get(&id(to)).copied();
        }
        out
    }

    /// What is muted in all of these bars, and what is all the way down, so that the track isn't heard: itself, what it plays
    /// into, and what plays into it and has clips there.
    pub fn stops(&self, track: &'a Value, first: i64, last: i64) -> (Vec<&'a Value>, Vec<&'a Value>) {
        let mut ones = vec![track];
        ones.extend(self.after(track));
        let (mut at, mut seen) = (vec![track], vec![id(track)]);
        while let Some(one) = at.pop() {
            for from in self.feeds.get(&id(one)).into_iter().flatten() {
                if seen.contains(&id(from)) {
                    continue;
                }
                seen.push(id(from));
                at.push(from);
                if clips(from).range(first..=last).next().is_some() {
                    ones.push(from);
                }
            }
        }
        let shut = |one: &&Value| self.shut.contains(&id(one));
        let muted = |one: &&Value| !shut(one) && self.open[&id(one)].range(first..=last).next().is_none();
        (ones.iter().copied().filter(muted).collect(), ones.iter().copied().filter(shut).collect())
    }
}

/// For each track of the project, in its order: where it is heard, and why it never is.
pub fn heard(project: &Project) -> Vec<Heard> {
    Ways::of(project).heard()
}
