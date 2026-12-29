//! `zpkt daw parts`: what each track plays, measured from its sound on this machine, with no model (`zpkt_dsp::hits`).
//!
//! Two tracks can be layers of one kick though none of them is called so.
//! The chat asks this when a person speaks of a part by what it plays.
//!
//! A track is heard as it leaves its own fader, for four bars from where a stretch of it begins. What it plays later in that
//! stretch may be another thing.
//!
//! **A muted track is listened to as well**, as if it were on: "unmute the kick" is said while the kick is muted. Its part names
//! what is off, and stands behind those that are heard. The song itself stays as it is.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

use serde_json::{Value, json};
use zpkt_base::rig::Rig;
use zpkt_dsp::hits::{self, Plays};
use zpkt_project::{args::Args, commands::current_as};

use crate::audible::{self, Ways};
use crate::hear::{Rendered, and, read_file};
use crate::no::No;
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

/// Some tracks that play one thing together, mostly one alone.
#[derive(Clone, Debug)]
pub struct Part {
    pub tracks: Vec<String>,
    /// The bus that they play into, "" for the master.
    pub into: String,
    pub plays: Plays,
    pub bars: Vec<Bars>,
    /// Those of the tracks that nobody hears there, and what is muted or all the way down so that they aren't.
    pub muted: Vec<String>,
    pub by: Vec<String>,
}

impl Part {
    pub fn json(&self) -> Value {
        json!({"tracks": self.tracks, "into": self.into, "kind": self.plays.kind, "beat": self.plays.beat(),
               "bars": self.bars, "muted": self.muted, "by": self.by})
    }

    fn said(&self) -> String {
        let bars: Vec<String> =
            self.bars.iter().map(|(a, b)| if a == b { a.to_string() } else { format!("{a} to {b}") }).collect();
        let into = if self.into.is_empty() { String::new() } else { format!(", in {}", self.into) };
        let off = match (self.muted.len(), self.by.len()) {
            (0, _) => String::new(),
            (n, many) => {
                let who = if n == self.tracks.len() {
                    "not heard".to_owned()
                } else {
                    format!("without {}", and(&self.muted))
                };
                format!(" ({who}, since {} {} off)", and(&self.by), if many == 1 { "is" } else { "are" })
            }
        };
        format!("{}: {} {}, bars {}{into}{off}", and(&self.tracks), self.plays.kind, self.plays.beat(), bars.join(", "))
    }
}

/// A stretch of a track, and where its sound is in the file of the place where it is heard.
struct Heard {
    track: String,
    bars: Bars,
    into: (Value, Value),
    file: PathBuf,
    samples: (usize, usize),
    plays: Plays,
    /// What stands in its way to the master, none where it is heard.
    by: Vec<String>,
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

/// A track's stretches with clips, and what is off there so that nobody hears them.
type Stretch = (Bars, Vec<String>);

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
        let names = its_way.iter().filter(|one| muted.iter().chain(&shut).any(|off| off["id"] == one["id"]));
        names.map(|one| named(one).to_owned()).collect::<Vec<_>>()
    };
    let longest = |mut some: Vec<Stretch>| {
        some.sort_by_key(|((a, b), _)| (a - b, *a));
        some.truncate(EACH);
        some
    };
    let on = within(&on).into_iter().map(|bars| (bars, Vec::new())).collect();
    let off = within(&off).into_iter().map(|bars| (bars, why(bars))).filter(|(_, by)| !by.is_empty()).collect();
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
    let mut heard = listen(project, &on, bars, end, render, &folder.join("on"))?;
    let audible = heard.len();
    heard.extend(listen(project, &off, bars, end, render, &folder.join("off"))?);
    let mut out = together(project, heard[..audible].iter().collect())?;
    out.extend(together(project, heard.iter().collect())?.into_iter().filter(|part| !part.muted.is_empty()));
    Ok(out)
}

/// The sound of these stretches, each from its beginning, and where something is off as if it were on.
fn listen(
    project: &Project,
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
        let lines: Vec<String> = some.iter().flat_map(|(track, (_, by))| switched_on(track, by)).collect();
        let beats = ((place.0 - 1) as f64 * BAR, (place.1 as f64 * BAR).min(project.end_beat()));
        let made = render(&names, &lines, beats, &into).map_err(No::Project)?;
        for ((track, (span, by)), file) in some.into_iter().zip(made.files) {
            if made.left_out.iter().any(|name| name == named(track)) {
                continue;
            }
            let (sides, rate) = read_file(&file)?;
            let at = |bars: i64| ((bars as f64 * bar * rate).round() as usize).min(sides[0].len());
            let samples = (at(span.0.max(place.0) - place.0), at(span.1.min(place.1) + 1 - place.0));
            let Some(plays) = hits::plays(&cut(&sides, samples), rate, bar) else { continue };
            let into = (track["group"].clone(), track["out"].clone());
            heard.push(Heard { track: named(track).to_owned(), bars: span, into, file, samples, plays, by });
        }
    }
    Ok(heard)
}

/// The edits that switch a track itself on. Its file is made before the buses that it plays into, so they can stay off.
fn switched_on(track: &Value, by: &[String]) -> Vec<String> {
    let name = named(track);
    if !by.iter().any(|one| one == name) || name.contains([';', ':', '=', '@']) {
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
    while !heard.is_empty() {
        let one = heard.remove(0);
        let long = |(a, b): Bars| b - a + 1;
        let alike = |other: &&Heard| {
            let both = (one.bars.0.max(other.bars.0), one.bars.1.min(other.bars.1));
            let same = one.plays.steps.iter().filter(|step| other.plays.steps.contains(step)).count();
            other.into == one.into
                && other.samples.1 - other.samples.0 == one.samples.1 - one.samples.0
                && 2 * long(both) >= long(one.bars).max(long(other.bars))
                && same > 1
                && 4 * same >= 3 * one.plays.steps.len().max(other.plays.steps.len())
        };
        let (layers, rest): (Vec<&Heard>, Vec<&Heard>) = heard.into_iter().partition(alike);
        heard = rest;
        let (mut plays, mut bars) = (one.plays.clone(), one.bars);
        if !layers.is_empty() {
            let (mut sides, rate) = one.sides()?;
            for layer in &layers {
                bars = (bars.0.max(layer.bars.0), bars.1.min(layer.bars.1));
                for (side, more) in sides.iter_mut().zip(&layer.sides()?.0) {
                    side.iter_mut().zip(more).for_each(|(sample, more)| *sample += more);
                }
            }
            plays = hits::plays(&sides, rate, bar).unwrap_or(plays);
        }
        let all = || std::iter::once(&one).chain(&layers);
        let tracks: Vec<String> = all().map(|one| one.track.clone()).collect();
        let muted: Vec<String> = all().filter(|one| !one.by.is_empty()).map(|one| one.track.clone()).collect();
        let mut by: Vec<String> = Vec::new();
        for name in all().flat_map(|one| &one.by) {
            if !by.contains(name) {
                by.push(name.clone());
            }
        }
        let group = project.tracks().iter().find(|track| track["id"] == one.into.0 && track["kind"] == "group");
        let into = group.map(|group| named(group).to_owned()).unwrap_or_default();
        let same = |part: &&mut Part| {
            part.tracks == tracks && part.plays.kind == plays.kind && part.plays.beat() == plays.beat() && part.by == by
        };
        match out.iter_mut().find(same) {
            Some(part) => part.bars.push(bars),
            None => out.push(Part { tracks, into, plays, bars: vec![bars], muted, by }),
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
