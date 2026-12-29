//! Which tracks of a song are heard, and in which bars, as `zpkt daw chat` tells it to its model and to the person.
//!
//! A track with clips can be silent: it is muted, or the bus that it plays into is. And a bus has no clips, and is heard where
//! its members are. This goes by the project alone: clips, switches, faders and where each track plays into. What a plug-in
//! makes of it nobody knows before the render, so the last word is the sound's own (`compared`).

use std::collections::{BTreeSet, HashMap, HashSet};

use serde_json::{Value, json};
use zpkt_base::audio::Sides;
use zpkt_base::project::{get, id, list, number, text, truthy};
use zpkt_words::orders::Edit;
use zpkt_words::words::BAR;
use zpkt_words::{Project, Row, py, rx};

/// A fader or a send this low (-60 dB) is as good as shut.
const FAINT: f64 = 1e-3;
/// The loudest sample of a sound that nobody hears: -80 dB.
const SILENT: f32 = 1e-4;
/// Of the difference between two sounds that nobody can tell apart: -90 dB.
const ALIKE: f32 = 3.162_277_7e-5;

type Bars = BTreeSet<i64>;

/// Tracks that a sentence names. Of more it gives the count, and their names are behind it.
pub const FEW: usize = 4;

/// Where a track is heard, and why it never is, or "".
pub struct Heard {
    pub bars: Bars,
    pub why: String,
    /// Has it no clip, and nothing that plays into it one, switched on or not?
    pub empty: bool,
}

pub fn listed<S: AsRef<str>>(names: &[S]) -> String {
    let names: Vec<&str> = names.iter().map(AsRef::as_ref).collect();
    match names.as_slice() {
        [first @ .., last] if !first.is_empty() => format!("{} and {last}", first.join(", ")),
        names => names.concat(),
    }
}

/// The first of many names, and how many more there are.
pub fn some<S: AsRef<str>>(names: &[S]) -> String {
    if names.len() <= FEW {
        return listed(names);
    }
    let first: Vec<&str> = names[..3].iter().map(AsRef::as_ref).collect();
    format!("{} and {} more", first.join(", "), names.len() - 3)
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

fn clips(track: &Value) -> Bars {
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
struct Ways<'a> {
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

fn sent(track: &Value, at: usize) -> bool {
    list(track, "sends").get(at).and_then(Value::as_f64).is_some_and(|size| size >= FAINT)
}

impl<'a> Ways<'a> {
    fn of(project: &'a Project) -> Ways<'a> {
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
            for one in self.project.tracks().iter().filter(|one| text(one, "kind") != "return" && sent(one, at)) {
                comes.extend(self.own(one, &further));
            }
        }
        let comes = if self.shut.contains(&me) { Bars::new() } else { both(&comes, &self.open[&me]) };
        self.made.insert(me, comes.clone());
        comes
    }

    /// The bars in which what comes out of it reaches the end, and what stands in its way.
    fn onward(&mut self, track: &Value, seen: &[i64]) -> (Bars, String) {
        let me = id(track);
        if self.out.contains_key(&me) || text(track, "kind") == "main" || seen.contains(&me) {
            return self.out.get(&me).cloned().unwrap_or_else(|| ((1..=self.bars).collect(), String::new()));
        }
        let (mut found, mut why) = (Bars::new(), "it goes nowhere".to_owned());
        if let Some(to) = self.into.get(&me).copied() {
            let (its, shut) = (id(to), self.shut.contains(&id(to)));
            (found, why) = self.onward(to, &[seen, &[me]].concat());
            found = if shut { Bars::new() } else { both(&found, &self.open[&its]) };
            if found.is_empty() && why.is_empty() {
                why = format!("{} is {}", text(to, "name"), if shut { "all the way down" } else { "muted" });
            }
        }
        for (at, back) in self.returns.iter().enumerate() {
            if id(back) != me && sent(track, at) && !self.shut.contains(&id(back)) {
                found.extend(&self.open[&id(back)]);
            }
        }
        let why = if found.is_empty() { why } else { String::new() };
        self.out.insert(me, (found.clone(), why.clone()));
        (found, why)
    }

    /// The tracks with a clip, and those that they play into, on and on.
    fn full(&self) -> HashSet<i64> {
        let own = |t: &&Value| matches!(text(t, "kind"), "audio" | "midi") && !clips(t).is_empty();
        let mut full: HashSet<i64> = self.project.tracks().iter().filter(own).map(id).collect();
        let mut more = full.clone();
        while !more.is_empty() {
            let mut next: HashSet<i64> = more.iter().filter_map(|one| self.into.get(one)).map(|to| id(to)).collect();
            let play = self.project.tracks().iter().filter(|t| more.contains(&id(t)) && text(t, "kind") != "return");
            for track in play {
                let sent = self.returns.iter().enumerate().filter(|(at, _)| sent(track, *at));
                next.extend(sent.map(|(_, back)| id(back)));
            }
            more = next.difference(&full).copied().collect();
            full.extend(&more);
        }
        full
    }
}

/// For each track of the project, in its order: where it is heard, and why it never is.
pub fn heard(project: &Project) -> Vec<Heard> {
    let (mut ways, mut out) = (Ways::of(project), Vec::new());
    let full = ways.full();
    for track in project.tracks() {
        let (me, comes, (reach, way)) = (id(track), ways.own(track, &[]), ways.onward(track, &[]));
        let bars = both(&comes, &reach);
        let why = if !bars.is_empty() {
            String::new()
        } else if ways.shut.contains(&me) {
            "it is all the way down".into()
        } else if ways.open[&me].is_empty() {
            "it is muted".into()
        } else if comes.is_empty() {
            "nothing plays on it".into()
        } else if way.is_empty() {
            "nothing of it comes through".into()
        } else {
            way
        };
        out.push(Heard { bars, why, empty: !full.contains(&me) });
    }
    out
}

/// The names of a song's tracks (`words::state`) that have clips and are heard in these bars.
pub fn at(song: &Row, first: i64, last: i64) -> Vec<String> {
    let heard = |t: &&Value| truthy(get(t, "plays")) && within(get(t, "heard"), first, last);
    crate::words::tracks(song).iter().filter(heard).map(|t| text(t, "name").to_owned()).collect()
}

/// Two whole numbers, as bars stand in an edit and in a song.
pub fn pair(value: &Value) -> Option<(i64, i64)> {
    match value.as_array()?.as_slice() {
        [a, b] => Some((a.as_i64()?, b.as_i64()?)),
        _ => None,
    }
}

/// The pairs of a list of them.
pub fn pairs(value: &Value) -> Vec<(i64, i64)> {
    value.as_array().into_iter().flatten().filter_map(pair).collect()
}

pub fn within(those: &Value, first: i64, last: i64) -> bool {
    pairs(those).iter().any(|(a, b)| *a <= last && first <= *b)
}

/// The tracks of edits that nobody will hear there, each with why. One that is heard before or after is none.
pub fn unheard(edits: &[Edit], before: &Row, after: &Row) -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = Vec::new();
    for edit in edits {
        let name = edit.get("track").and_then(Value::as_str).unwrap_or_default();
        let whole = (1, after["bars"].as_i64().unwrap_or(1));
        let (mut first, mut last) = edit.get("bars").and_then(pair).unwrap_or(whole);
        if let Some(goal) = edit.get("goal").and_then(Value::as_i64) {
            (first, last) = (goal, goal + last - first);
        }
        let rows = [before, after].map(|song| crate::words::track(song, name));
        if rows.iter().any(|row| row.is_none_or(|row| within(get(row, "heard"), first, last))) {
            out.retain(|(own, _)| own != name);
            continue;
        }
        let hush = rows[1].map_or("", |row| text(row, "hush"));
        let why = match hush {
            "" if first == last => format!("nothing plays on it in bar {first}"),
            "" => format!("nothing plays on it in bars {first} to {last}"),
            hush => hush.to_owned(),
        };
        match out.iter_mut().find(|(own, _)| own == name) {
            Some(own) => own.1 = why,
            None => out.push((name.to_owned(), why)),
        }
    }
    out
}

/// What `unheard` found, in words, and in one line where that is long. Of many tracks nobody has to hear that the empty ones
/// are silent.
pub fn hushed(rows: &[(String, String)], edited: usize) -> (String, String) {
    let told = |(_, why): &&(String, String)| edited <= FEW || !why.starts_with("nothing plays on it");
    let rows: Vec<&(String, String)> = rows.iter().filter(told).collect();
    if rows.is_empty() {
        return Default::default();
    }
    let every: Vec<String> = rows.iter().map(|(name, why)| format!("{name}: {why}")).collect();
    let names: Vec<&String> = rows.iter().map(|(name, _)| name).collect();
    let line =
        if rows.len() > 2 { format!("{} of these tracks: {}.", rows.len(), some(&names)) } else { String::new() };
    (every.join("; ") + ".", line)
}

/// A track that a render had to go without (`heard` false), or a bus that it played without some of its devices.
#[derive(Clone, Debug, PartialEq)]
pub struct Gone {
    pub track: String,
    pub what: String,
    pub heard: bool,
}

impl Gone {
    pub fn row(&self) -> Value {
        json!({"track": self.track, "what": self.what, "heard": self.heard})
    }

    pub fn of(row: &Row) -> Gone {
        Gone { track: py::said(row, "track"), what: py::said(row, "what"), heard: py::yes(row, "heard") }
    }
}

/// `zpkt daw render --rest` says so in a line (`zpkt_render::lacks`).
pub fn gone(line: &str) -> Option<Gone> {
    let says = rx!(
        r"\A(?:(?P<out>left out, zpkt daw cannot play it yet)|played without what zpkt daw cannot play yet): (?P<name>.+): (?P<what>.+?)\z"
    );
    let found = says.find(line)?;
    Some(Gone {
        track: found.name("name")?.into(),
        what: found.name("what")?.into(),
        heard: found.name("out").is_none(),
    })
}

/// What a person has to know of `gone`: a line for each, and one line for all. `before`: what the last sound went without. That
/// is named once, and again when one of them is edited.
pub fn missing(rows: &[Gone], before: &[Gone], edited: &HashSet<String>) -> (Vec<String>, String) {
    if rows.is_empty() {
        return Default::default();
    }
    let mut out: Vec<&Gone> = rows.iter().filter(|row| !row.heard).collect();
    out.sort_by_key(|row| !edited.contains(&row.track));
    let less: Vec<&Gone> = rows.iter().filter(|row| row.heard).collect();
    let mut every: Vec<String> = out.iter().map(|row| format!("{}: {}", row.track, row.what)).collect();
    let without = |row: &&Gone| {
        let what: Vec<&str> = row.what.split(", ").collect();
        format!("{} plays without its {}", row.track, listed(&what))
    };
    every.extend(less.iter().map(without));
    let names: Vec<&String> = out.iter().map(|row| &row.track).collect();
    let buses: Vec<&String> = less.iter().map(|row| &row.track).collect();
    let count = format!("{} track{} can't be played yet", names.len(), if names.len() == 1 { "" } else { "s" });
    if rows == before && !rows.iter().any(|row| edited.contains(&row.track)) {
        let line = match (names.len(), less.len()) {
            (0, 1) => format!("{}, as before", every[0]),
            (0, _) => format!("Still without some effects of {}", some(&buses)),
            _ => format!("Still left out: {count}"),
        };
        return (every, line);
    }
    if names.is_empty() {
        let line =
            if less.len() == 1 { every[0].clone() } else { format!("{} play without some effects", some(&buses)) };
        return (every, line);
    }
    let own = match names.as_slice() {
        [one] => format!("{one} can't be played yet, so it's left out"),
        names => format!("{count}: {}", some(names)),
    };
    let also = match less.len() {
        0 => String::new(),
        n => format!(". {} play{} without some effects", some(&buses), if n == 1 { "s" } else { "" }),
    };
    (every, own + &also)
}

/// The loudest sample.
fn peak<'a>(samples: impl Iterator<Item = &'a f32>) -> f32 {
    samples.fold(0.0, |most, x| x.abs().max(most))
}

/// What the sound itself says of an edit: "silent" before and after, the "same", or "".
pub fn compared(old: Option<&Sides>, new: Option<&Sides>) -> &'static str {
    let long = |sound: &Sides| sound.first().map_or(0, Vec::len);
    let Some(new) = new.filter(|new| long(new) > 0) else { return "" };
    let loudest = [old, Some(new)].into_iter().flatten().map(|sound| peak(sound.iter().flatten())).fold(0.0, f32::max);
    if loudest < SILENT {
        return "silent";
    }
    let Some(old) = old.filter(|old| old.len() == new.len() && long(old) == long(new)) else { return "" };
    let apart = old.iter().flatten().zip(new.iter().flatten()).fold(0f32, |most, (a, b)| (a - b).abs().max(most));
    if apart < ALIKE { "same" } else { "" }
}

/// The renderer's own words, in one line for a person.
pub fn short(why: &str) -> String {
    let unplayed = rx!(r"(?s)zpkt daw cannot play \d+ tracks? of this song yet[^\n]*\n(?P<list>.*?)(?:\nGive each|\Z)");
    let bare = |text: &str| text.lines().map(str::trim).filter(|line| !line.is_empty()).map(str::to_owned).collect();
    if let Some(found) = unplayed.find(why) {
        let names: Vec<String> = bare(found.name("list").unwrap_or(""));
        return format!("zpkt daw can't play this yet. {}", names.join("; "));
    }
    let lines: Vec<String> = bare(why);
    lines.last().map_or_else(|| "the render said nothing".into(), |last| py::first(last, 200).to_owned())
}
