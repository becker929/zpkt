//! `zpkt daw parts`: what each track plays, measured from its sound on this machine, with no model (`zpkt_dsp::hits`).
//!
//! "Kick on every beat, bars 33 to 40: Fill 2, Air 1 and Air 2, together in Drums". A name doesn't say that: these three are
//! layers of one kick, and none is called so. The chat asks this when a person speaks of a part by what it plays.
//!
//! A track is heard as it leaves its own fader, for four bars from where a stretch of it begins. What it plays later in that
//! stretch may be another thing.

use std::collections::BTreeSet;
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};

use serde_json::{Value, json};
use zpkt_base::rig::Rig;
use zpkt_dsp::hits::{self, Plays};
use zpkt_project::{args::Args, commands::current_as};

use crate::audible;
use crate::hear::{Renders, and, read_file};
use crate::no::No;
use crate::project::{Project, kind, list, named};
use crate::rx;
use crate::words::{self, BAR, Bars};

/// Bars that are heard of a stretch.
const LONG: i64 = 4;
/// Places of a song that are listened to at most: each is a trip to the sounds that are kept.
const PLACES: usize = 24;
/// Stretches of one track that are heard at most, the longest ones. A fill comes back again and again.
const EACH: usize = 3;

/// Some tracks that play one thing together, mostly one alone.
#[derive(Clone, Debug)]
pub struct Part {
    pub tracks: Vec<String>,
    /// The bus that they play into, "" for the master.
    pub into: String,
    pub plays: Plays,
    pub bars: Vec<Bars>,
}

impl Part {
    pub fn json(&self) -> Value {
        json!({"tracks": self.tracks, "into": self.into, "kind": self.plays.kind, "beat": self.plays.beat(),
               "bars": self.bars})
    }

    fn said(&self) -> String {
        let bars: Vec<String> =
            self.bars.iter().map(|(a, b)| if a == b { a.to_string() } else { format!("{a} to {b}") }).collect();
        let into = if self.into.is_empty() { String::new() } else { format!(", in {}", self.into) };
        format!("{}: {} {}, bars {}{into}", and(&self.tracks), self.plays.kind, self.plays.beat(), bars.join(", "))
    }
}

/// A stretch of a track, and its sound in the place where it is heard.
struct Heard {
    track: String,
    bars: Bars,
    into: (Value, Value),
    sides: Vec<Vec<f64>>,
    rate: f64,
    plays: Plays,
}

/// The stretches in which a track has clips, first and last bar.
fn stretches(track: &Value, end: i64) -> Vec<Bars> {
    let mut bars = BTreeSet::new();
    for clip in list(track, "clips") {
        let at = |name: &str| clip[name].as_f64().unwrap_or(0.0) / BAR;
        let first = at("start").floor() as i64 + 1;
        bars.extend(first..=(at("end").ceil() as i64).max(first).min(end));
    }
    let mut out: Vec<Bars> = Vec::new();
    for bar in bars {
        match out.last_mut() {
            Some((_, last)) if *last + 1 == bar => *last = bar,
            _ => out.push((bar, bar)),
        }
    }
    out
}

/// Where to listen, so that each stretch of these tracks is heard from its beginning.
fn places(spans: &[Bars], end: i64) -> Vec<Bars> {
    let mut out: Vec<Bars> = Vec::new();
    let mut starts: Vec<&Bars> = spans.iter().collect();
    starts.sort_by_key(|(a, b)| (-(b - a + 1).min(LONG), *a)); // a fill of one bar can wait
    for (first, last) in starts {
        let need = (first + LONG - 1).min(*last).min(first + 1); // two bars tell a pattern
        if !out.iter().any(|(a, b)| a <= first && need <= *b) {
            let phrase = (first - 1) / LONG * LONG + 1;
            let from = if phrase + LONG > need { phrase } else { *first };
            out.push((from, (from + LONG - 1).min(end)));
        }
    }
    out.truncate(PLACES);
    out.sort_unstable();
    out
}

/// What the tracks that sound in these bars play there. No bars: the whole song's tracks.
pub fn parts(project: &Project, bars: Option<Bars>, render: Renders, folder: &Path) -> Result<Vec<Part>, No> {
    let end = words::bars_of(project);
    let beats = |(a, b): Bars| ((a - 1) as f64 * BAR, (b as f64 * BAR).min(project.end_beat()));
    let (first, last) = bars.unwrap_or((1, end));
    let sounds = |(track, heard): &(&Value, audible::Heard)| {
        matches!(kind(track), "audio" | "midi")
            && audible::clips(track).range(first..=last).next().is_some()
            && heard.itself(first, last)
    };
    let all: Vec<String> = project
        .tracks()
        .iter()
        .zip(audible::heard(project))
        .filter(sounds)
        .map(|(track, _)| named(track).to_owned())
        .collect();
    let own = |name: &str| project.tracks().iter().find(|track| named(track) == name);
    let spans = |name: &str| {
        let mut spans = own(name).map(|track| stretches(track, end)).unwrap_or_default();
        spans.retain(|(a, b)| bars.is_none_or(|(first, last)| *a <= last && first <= *b));
        spans.sort_by_key(|(a, b)| (a - b, *a));
        spans.truncate(EACH);
        spans
    };
    let every: Vec<Bars> = all.iter().flat_map(|name| spans(name)).collect();
    let places = bars.map_or_else(|| places(&every, end), |bars| vec![bars]);
    let mut heard: Vec<Heard> = Vec::new();
    for (n, place) in places.iter().enumerate() {
        let within = |span: &Bars| span.0 <= place.1 && place.0 <= span.1;
        let known = |name: &String, span: &Bars| heard.iter().any(|one| one.track == *name && one.bars == *span);
        let new = |name: &String| spans(name).into_iter().find(|span| within(span) && !known(name, span));
        let some: Vec<(String, Bars)> = all.iter().filter_map(|name| Some((name.clone(), new(name)?))).collect();
        if some.is_empty() {
            continue;
        }
        let (names, into) = (some.iter().map(|one| one.0.clone()).collect::<Vec<_>>(), folder.join(n.to_string()));
        std::fs::create_dir_all(&into)?;
        let made = render(&names, beats(*place), &into).map_err(No::Project)?;
        for ((track, span), file) in some.into_iter().zip(&made.files) {
            if made.left_out.contains(&track) {
                continue;
            }
            let (sides, rate) = read_file(file)?;
            let bar = BAR * 60.0 / project.tempo();
            let at = |bars: i64| ((bars as f64 * bar * rate).round() as usize).min(sides[0].len());
            let (from, to) = (at(span.0.max(place.0) - place.0), at(span.1.min(place.1) + 1 - place.0));
            let sides: Vec<Vec<f64>> = sides.iter().map(|side| side[from..to].to_vec()).collect();
            let Some(plays) = hits::plays(&sides, rate, bar) else { continue };
            let into = own(&track).map(|track| (track["group"].clone(), track["out"].clone())).unwrap_or_default();
            heard.push(Heard { track, bars: span, into, sides, rate, plays });
        }
        let _ = std::fs::remove_dir_all(&into);
    }
    Ok(together(project, heard))
}

/// Tracks that hit at the same moments, on the way into the same bus, are layers of one sound. That sound is judged as one.
fn together(project: &Project, mut heard: Vec<Heard>) -> Vec<Part> {
    let mut out: Vec<Part> = Vec::new();
    let bar = BAR * 60.0 / project.tempo();
    while !heard.is_empty() {
        let one = heard.remove(0);
        let long = |(a, b): Bars| b - a + 1;
        let alike = |other: &Heard| {
            let both = (one.bars.0.max(other.bars.0), one.bars.1.min(other.bars.1));
            let same = one.plays.steps.iter().filter(|step| other.plays.steps.contains(step)).count();
            other.into == one.into
                && other.sides[0].len() == one.sides[0].len()
                && 2 * long(both) >= long(one.bars).max(long(other.bars))
                && same > 1
                && 4 * same >= 3 * one.plays.steps.len().max(other.plays.steps.len())
        };
        let (layers, rest): (Vec<Heard>, Vec<Heard>) = heard.into_iter().partition(alike);
        heard = rest;
        let (mut tracks, mut sides, mut bars) = (vec![one.track.clone()], one.sides.clone(), one.bars);
        for layer in &layers {
            tracks.push(layer.track.clone());
            bars = (bars.0.max(layer.bars.0), bars.1.min(layer.bars.1));
            for (side, more) in sides.iter_mut().zip(&layer.sides) {
                side.iter_mut().zip(more).for_each(|(sample, more)| *sample += more);
            }
        }
        let plays = if layers.is_empty() { None } else { hits::plays(&sides, one.rate, bar) }.unwrap_or(one.plays);
        let group = project.tracks().iter().find(|track| track["id"] == one.into.0 && track["kind"] == "group");
        let into = group.map(|group| named(group).to_owned()).unwrap_or_default();
        match out
            .iter_mut()
            .find(|part| part.tracks == tracks && part.plays.kind == plays.kind && part.plays.beat() == plays.beat())
        {
            Some(part) => part.bars.push(bars),
            None => out.push(Part { tracks, into, plays, bars: vec![bars] }),
        }
    }
    out.iter_mut().for_each(|part| part.bars.sort_unstable());
    out
}

/// `zpkt daw parts SONG [BARS]`, with `--json` as one line for a program.
pub fn command(rig: &Rig, args: &Args, render: Renders) -> i32 {
    static COUNT: AtomicUsize = AtomicUsize::new(0);
    let n = COUNT.fetch_add(1, Ordering::Relaxed);
    let folder = std::env::temp_dir().join(format!("zpkt-parts-{}-{n}", std::process::id()));
    let done = told(rig, args, render, &folder);
    let _ = std::fs::remove_dir_all(&folder); // its own, and made for this alone
    match done {
        Ok(found) if args.yes("as_json") => {
            println!("{}", json!({"parts": found.iter().map(Part::json).collect::<Vec<_>>()}));
        }
        Ok(found) => found.iter().for_each(|part| println!("{}", part.said())),
        Err(why) => {
            eprintln!("{why}");
            return 1;
        }
    }
    0
}

fn told(rig: &Rig, args: &Args, render: Renders, folder: &Path) -> Result<Vec<Part>, No> {
    let project = current_as(rig, args.text("project").unwrap_or_default(), &|line| eprintln!("{line}"))
        .map_err(|why| No::Project(why.0))?;
    let bars = match args.text("bars") {
        None => None,
        Some(text) => {
            let found = rx!(r"\A(\d{1,5})(?:-(\d{1,5}))?\z").find(text);
            let bar = |text: &str| text.parse::<i64>().unwrap_or(0);
            let (first, last) = found.map(|hit| (bar(hit.at(1)), bar(hit.at(2)))).unwrap_or_default();
            let bars = (first, if last == 0 { first } else { last });
            if first < 1 || bars.1 < first || first > words::bars_of(&project) {
                return Err(No::Form(format!("{text} are no bars of this song, such as 33-40")));
            }
            Some(bars)
        }
    };
    parts(&project, bars, render, folder)
}
