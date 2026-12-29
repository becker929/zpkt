//! `zpkt daw parts`: what each track plays, measured from its sound on this machine, with no model (`zpkt_dsp::hits`).
//!
//! Two tracks can be layers of one kick though none of them is called so.
//! The chat asks this when a person speaks of a part by what it plays.
//!
//! A track is heard as it leaves its own fader, for four bars from where a stretch of it begins. What it plays later in that
//! stretch may be another thing.
//!
//! **A muted track is listened to as well**, as if it were on: "unmute the kick" is said while the kick is muted. Its part names
//! what is muted, and stands behind those that are heard. The song itself stays as it is. One whose fader is all the way down
//! comes last, since no unmute brings it back.
//!
//! **What plays into a bus that is named for a kick is judged as one sound first.** On December 29, 2026, such a bus held one
//! kick that was split into its lows, mids and highs, and none of them alone was a kick. The name is a hint only: the sum has to
//! sound like one.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

use serde_json::{Value, json};
use zpkt_base::rig::Rig;
use zpkt_dsp::hits::{self, Plays};
use zpkt_project::{args::Args, commands::current_as};

use crate::audible::{self, Ways};
use crate::hear::{Rendered, and, read_file};
use crate::no::No;
use crate::planlog;
use crate::project::{Project, kind, named};
use crate::rx;
use crate::words::{self, BAR, Bars};

/// Bars that are heard of a stretch.
const LONG: i64 = 4;
/// Places of a song that are listened to at most: each is a trip to the sounds that are kept.
const PLACES: usize = 24;
/// Stretches of one track that are heard at most, the longest ones. A fill comes back again and again.
const EACH: usize = 3;

/// Renders these tracks from a beat to a beat into a folder, with these edits, which are not kept.
pub type Tries<'a> = &'a mut dyn FnMut(&[String], &[String], (f64, f64), &Path) -> Result<Rendered, String>;

/// Tracks that are layers of one sound at most, where no bus holds them together. More of them only play to the same beat.
const CROWD: usize = 4;

/// Some tracks that play one thing together, mostly one alone.
#[derive(Clone, Debug)]
pub struct Part {
    pub tracks: Vec<String>,
    /// The bus that they play into, "" for the master.
    pub into: String,
    pub plays: Plays,
    pub bars: Vec<Bars>,
    /// Those of the tracks that nobody hears there, and what is muted so that they aren't.
    pub muted: Vec<String>,
    pub by: Vec<String>,
    /// What is all the way down in place of that.
    pub down: Vec<String>,
}

impl Part {
    pub fn json(&self) -> Value {
        json!({"tracks": self.tracks, "into": self.into, "kind": self.plays.kind, "beat": self.plays.beat(),
               "bars": self.bars, "muted": self.muted, "by": self.by, "down": self.down})
    }

    fn said(&self) -> String {
        let bars: Vec<String> =
            self.bars.iter().map(|(a, b)| if a == b { a.to_string() } else { format!("{a} to {b}") }).collect();
        let into = if self.into.is_empty() { String::new() } else { format!(", in {}", self.into) };
        let are = |names: &[String], how: &str| {
            let verb = if names.len() == 1 { "is" } else { "are" };
            if names.is_empty() { None } else { Some(format!("{} {verb} {how}", and(names))) }
        };
        let why: Vec<String> =
            [are(&self.by, "muted"), are(&self.down, "turned all the way down")].into_iter().flatten().collect();
        let who = if self.muted.len() == self.tracks.len() {
            "not heard".into()
        } else {
            format!("without {}", and(&self.muted))
        };
        let off = if why.is_empty() { String::new() } else { format!(" ({who}, since {})", why.join(" and ")) };
        format!("{}: {} {}, bars {}{into}{off}", and(&self.tracks), self.plays.kind, self.plays.beat(), bars.join(", "))
    }
}

/// A stretch of a track, and where its sound is in the file of the place where it is heard.
struct Heard {
    track: String,
    bars: Bars,
    into: Option<String>,
    file: PathBuf,
    samples: (usize, usize),
    plays: Plays,
    off: Off,
}

impl Heard {
    fn sides(&self) -> Result<(Vec<Vec<f64>>, f64), No> {
        let (sides, rate) = read_file(&self.file)?;
        Ok((cut(&sides, self.samples), rate))
    }
}

fn cut(sides: &[Vec<f64>], (from, to): (usize, usize)) -> Vec<Vec<f64>> {
    sides.iter().map(|side| side[from..to].to_vec()).collect()
}

/// What stands in a track's way to the master, nothing where it is heard.
#[derive(Clone, Default)]
struct Off {
    muted: Vec<String>,
    down: Vec<String>,
}

impl Off {
    fn is_none(&self) -> bool {
        self.muted.is_empty() && self.down.is_empty()
    }
}

/// A track's stretches with clips, and what is off there so that nobody hears them.
type Stretch = (Bars, Off);

/// The stretches in which a track has clips and is heard, and those in which something is off: its first and last bar.
fn stretches<'a>(
    ways: &Ways<'a>,
    track: &'a Value,
    heard: &audible::Heard,
    bars: Bars,
) -> (Vec<Stretch>, Vec<Stretch>) {
    let clips: audible::Bars = audible::clips(track).range(1..=ways.bars()).copied().collect();
    let within = |bars_: &audible::Bars| {
        let mut out: Vec<Bars> = audible::spans(bars_).into_iter().map(|[a, b]| (a, b)).collect();
        out.retain(|(a, b)| *a <= bars.1 && bars.0 <= *b);
        out
    };
    let (on, off): (audible::Bars, audible::Bars) = clips.into_iter().partition(|bar| heard.itself(*bar, *bar));
    let its_way: Vec<&Value> = [vec![track], ways.after(track)].concat();
    let why = |(first, last): Bars| {
        let (muted, shut) = ways.stops(track, first, last);
        let names = |some: Vec<&Value>| -> Vec<String> {
            let its = its_way.iter().filter(|one| some.iter().any(|off| off["id"] == one["id"]));
            its.map(|one| named(one).to_owned()).collect()
        };
        Off { muted: names(muted), down: names(shut) }
    };
    let longest = |mut some: Vec<Stretch>| {
        some.sort_by_key(|((a, b), _)| (a - b, *a));
        some.truncate(EACH);
        some
    };
    let on = within(&on).into_iter().map(|bars| (bars, Off::default())).collect();
    let off = within(&off).into_iter().map(|bars| (bars, why(bars))).filter(|(_, off)| !off.is_none()).collect();
    (longest(on), longest(off))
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

/// What the tracks play in these bars: first those that are heard there, then those that something is off for. No bars: the whole
/// song.
pub fn parts(project: &Project, bars: Option<Bars>, render: Tries, folder: &Path) -> Result<Vec<Part>, No> {
    let end = words::bars_of(project);
    let mut ways = Ways::of(project);
    let known = ways.heard();
    let (mut on, mut off) = (Vec::new(), Vec::new());
    for (track, heard) in project.tracks().iter().zip(&known) {
        if matches!(kind(track), "audio" | "midi") {
            let (its, silent) = stretches(&ways, track, heard, bars.unwrap_or((1, end)));
            on.push((track, its));
            off.push((track, silent));
        }
    }
    let mut heard = listen(project, &ways, &on, bars, end, render, &folder.join("on"))?;
    let audible = heard.len();
    heard.extend(listen(project, &ways, &off, bars, end, render, &folder.join("off"))?);
    let mut out = together(project, heard[..audible].iter().collect())?;
    let (down, near): (Vec<&Heard>, Vec<&Heard>) = heard.iter().partition(|one| !one.off.down.is_empty());
    out.extend(together(project, near)?.into_iter().filter(|part| !part.muted.is_empty()));
    out.extend(together(project, down)?);
    Ok(out)
}

/// The sound of these stretches, each from its beginning, and where something is off as if it were on.
fn listen(
    project: &Project,
    ways: &Ways,
    all: &[(&Value, Vec<Stretch>)],
    bars: Option<Bars>,
    end: i64,
    render: Tries,
    folder: &Path,
) -> Result<Vec<Heard>, No> {
    let every: Vec<Bars> = all.iter().flat_map(|(_, spans)| spans.iter().map(|(span, _)| *span)).collect();
    let places =
        if every.is_empty() { Vec::new() } else { bars.map_or_else(|| places(&every, end), |bars| vec![bars]) };
    let (bar, mut heard) = (BAR * 60.0 / project.tempo(), Vec::<Heard>::new());
    for (n, place) in places.iter().enumerate() {
        let new = |track: &Value, spans: &[Stretch]| {
            let known = |span: &Bars| heard.iter().any(|one| one.track == named(track) && one.bars == *span);
            spans.iter().find(|(span, _)| span.0 <= place.1 && place.0 <= span.1 && !known(span)).cloned()
        };
        let some: Vec<(&Value, Stretch)> =
            all.iter().filter_map(|(track, spans)| Some((*track, new(track, spans)?))).collect();
        if some.is_empty() {
            continue;
        }
        let names: Vec<String> = some.iter().map(|(track, _)| named(track).to_owned()).collect();
        let into = folder.join(n.to_string());
        std::fs::create_dir_all(&into)?;
        let lines: Vec<String> = some.iter().flat_map(|(track, (_, off))| switched_on(track, off)).collect();
        let beats = ((place.0 - 1) as f64 * BAR, (place.1 as f64 * BAR).min(project.end_beat()));
        let made = render(&names, &lines, beats, &into).map_err(No::Project)?;
        for ((track, (span, off)), file) in some.into_iter().zip(made.files) {
            if made.left_out.iter().any(|name| name == named(track)) {
                continue;
            }
            let (sides, rate) = read_file(&file)?;
            let at = |bars: i64| ((bars as f64 * bar * rate).round() as usize).min(sides[0].len());
            let samples = (at(span.0.max(place.0) - place.0), at(span.1.min(place.1) + 1 - place.0));
            let Some(plays) = hits::plays(&cut(&sides, samples), rate, bar) else { continue };
            let into = ways.after(track).first().map(|bus| named(bus).to_owned());
            heard.push(Heard { track: named(track).to_owned(), bars: span, into, file, samples, plays, off });
        }
    }
    Ok(heard)
}

/// The edits that switch a track itself on. Its file is made before the buses that it plays into, so they can stay off.
fn switched_on(track: &Value, off: &Off) -> Vec<String> {
    let name = named(track);
    if ![&off.muted, &off.down].iter().any(|some| some.iter().any(|one| one == name))
        || name.contains([';', ':', '=', '@'])
    {
        return Vec::new(); // such a name is no part of an edit line, so the track stays silent and is left out
    }
    let mut out = vec![format!("{name}.on=true")];
    if track["moves"]["on"].is_array() {
        out.insert(0, format!("{name}.on@"));
    }
    if track["volume"].as_f64().is_some_and(|size| size < 1e-3) {
        out.push(format!("{name}.volume=-6dB"));
    }
    out
}

/// Tracks that hit at the same moments, on the way into the same bus, are layers of one sound. That sound is judged as one.
fn together(project: &Project, mut heard: Vec<&Heard>) -> Result<Vec<Part>, No> {
    let mut out: Vec<Part> = Vec::new();
    let bar = BAR * 60.0 / project.tempo();
    let sum = |one: &Heard, layers: &[&Heard]| -> Result<Option<Plays>, No> {
        let (mut sides, rate) = one.sides()?;
        for layer in layers {
            for (side, more) in sides.iter_mut().zip(&layer.sides()?.0) {
                side.iter_mut().zip(more).for_each(|(sample, more)| *sample += more);
            }
        }
        Ok(hits::plays(&sides, rate, bar))
    };
    let mut crowd: Vec<(String, Bars)> = Vec::new();
    let mut kicks: Vec<(String, Bars)> = Vec::new(); // the buses that were judged as one kick already, or not found to be one
    while !heard.is_empty() {
        let long = |(a, b): Bars| b - a + 1;
        let beside = |one: &Heard, other: &Heard| {
            let both = (one.bars.0.max(other.bars.0), one.bars.1.min(other.bars.1));
            other.into == one.into
                && other.samples.1 - other.samples.0 == one.samples.1 - one.samples.0
                && 2 * long(both) >= long(one.bars).max(long(other.bars))
                && (one.into.is_some() || one.bars == other.bars)
        };
        let alike = |one: &[usize], other: &[usize]| {
            let same = one.iter().filter(|step| other.contains(step)).count();
            same > 1 && 4 * same >= 3 * one.len().max(other.len())
        };
        let one = heard.remove(0);
        let (mut layers, mut plays) = (Vec::new(), None);
        let bus = one.into.as_ref().filter(|bus| planlog::role(bus) == Some("kick"));
        if let Some(bus) = bus.filter(|bus| !kicks.contains(&((*bus).clone(), one.bars))) {
            kicks.push((bus.clone(), one.bars));
            let all: Vec<&Heard> = heard.iter().copied().filter(|other| beside(one, other)).collect();
            if !all.is_empty() {
                plays = sum(one, &all)?.filter(|plays| plays.kind == "kick");
            }
            if plays.is_some() {
                heard.retain(|other| !beside(one, other));
                layers = all;
            }
        }
        if layers.is_empty() {
            let same = |other: &&Heard| {
                let (a, b) = (&one.plays, &other.plays);
                beside(one, other) && (alike(&a.steps, &b.steps) || alike(&a.strong, &b.strong))
            };
            layers = heard.iter().copied().filter(same).collect();
            if one.into.is_none() && layers.len() >= CROWD {
                crowd.extend(layers.drain(..).map(|one| (one.track.clone(), one.bars)));
            }
            if crowd.contains(&(one.track.clone(), one.bars)) {
                layers.clear();
            }
            heard.retain(|other| !layers.iter().any(|one| std::ptr::eq(*one, *other)));
            plays = if layers.is_empty() { None } else { sum(one, &layers)? };
        }
        let plays = plays.unwrap_or_else(|| one.plays.clone());
        let bars = layers.iter().fold(one.bars, |all, one| (all.0.max(one.bars.0), all.1.min(one.bars.1)));
        let all: Vec<&Heard> = std::iter::once(one).chain(layers).collect();
        let names = |of: fn(&Heard) -> &[String]| {
            let mut out: Vec<String> = Vec::new();
            for name in all.iter().flat_map(|one| of(one)) {
                if !out.contains(name) {
                    out.push(name.clone());
                }
            }
            out
        };
        let tracks: Vec<String> = all.iter().map(|one| one.track.clone()).collect();
        let muted: Vec<String> = all.iter().filter(|one| !one.off.is_none()).map(|one| one.track.clone()).collect();
        let (by, down) = (names(|one| &one.off.muted), names(|one| &one.off.down));
        let same = |part: &&mut Part| {
            part.tracks == tracks && part.plays.kind == plays.kind && part.plays.beat() == plays.beat() && part.by == by
        };
        match out.iter_mut().find(same) {
            Some(part) => part.bars.push(bars),
            None => {
                let into = one.into.clone().unwrap_or_default();
                out.push(Part { tracks, into, plays, bars: vec![bars], muted, by, down });
            }
        }
    }
    out.iter_mut().for_each(|part| part.bars.sort_unstable());
    Ok(out)
}

/// `zpkt daw parts SONG [BARS]`, with `--json` as one line for a program.
pub fn command(rig: &Rig, args: &Args, render: Tries) -> i32 {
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

fn told(rig: &Rig, args: &Args, render: Tries, folder: &Path) -> Result<Vec<Part>, No> {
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
