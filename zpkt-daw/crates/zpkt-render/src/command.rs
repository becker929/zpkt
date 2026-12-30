//! `zpkt daw render` (`zpkt.daw.cli`, its `_render`), in a process of its own or in the one that keeps the plug-ins open.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Instant;

use zpkt_base::json::{FILE, Map, dumps, json, repr};
use zpkt_base::project::{number, yes};
use zpkt_base::rig::Rig;
use zpkt_base::{Error, Project, Result, Value, plan};
use zpkt_project::args::Args;
use zpkt_project::commands::{self, Failed};
use zpkt_project::runs::Run;
use zpkt_project::{edits, logbook, near, renders, runs, substitute, tidy, trust, versions};

use crate::first::{self, Ask};
use crate::house::{Hired, Keepers};
use crate::keeper::Keeper;
use crate::lacks::{self, Without};
use crate::pool::lock;
use crate::prover::Proof;
use crate::render::{Done, Options, RATE, Say, Stopped, short};
use crate::{Render, wav};

/// Where a command's lines go.
#[derive(Clone)]
pub struct Talk {
    pub out: Say,
    pub err: Say,
    /// A program reads it, and not a person (`ZPKT_DAW_EVENTS=on`): the edited place, and what only Live has, are said
    /// as lines of JSON among the errors, also with `--json`.
    pub events: bool,
}

impl Talk {
    /// This process's own outputs. Nobody has to be there to read them.
    pub fn here() -> Talk {
        use std::io::Write;
        let out = |line: &str| {
            let mut out = std::io::stdout().lock();
            let _ = writeln!(out, "{line}").and_then(|()| out.flush());
        };
        let err = |line: &str| {
            let _ = writeln!(std::io::stderr(), "{line}");
        };
        Talk { out: Arc::new(out), err: Arc::new(err), events: said(&|name| std::env::var(name).ok()) }
    }
}

/// Does a program read what is said (`Talk::events`)?
pub fn said(env: &dyn Fn(&str) -> Option<String>) -> bool {
    env("ZPKT_DAW_EVENTS").is_some_and(|said| said == "on")
}

/// What a render was asked for, and of which song.
struct Asked {
    original: Project,
    /// With its stand-ins, where it has some.
    project: Project,
    stood_in: bool,
    /// May zpkt stand in for what only Live plays?
    stands: bool,
    /// The tracks that it does so on, with what every song has for it (`near`).
    near: OnceLock<HashSet<i64>>,
    /// Each variant's name and edits.
    wanted: Vec<(String, Vec<String>)>,
    targets: Vec<String>,
    pre: bool,
    start: f64,
    end: Option<f64>,
    rate: u32,
    workers: usize,
    whole: bool,
    /// Where the finished file goes as well.
    to: Option<PathBuf>,
    /// Play the rest where a track can't be played (`--rest`): the song of each variant without it, once worked out.
    rest: Option<Mutex<Played>>,
    /// The folder for files that only somebody's question needs: they are no render of the song's.
    into: Option<PathBuf>,
    /// Is there an edited place? Nothing is new in a version, so somebody has to say where to listen.
    hear_first: bool,
}

/// The song that is played for each variant's edits, and what it goes without.
type Played = HashMap<Vec<String>, (Project, Without)>;

/// A sound that a variant asked for: its label, its track, and its name in the cache.
type Made = (String, String, Option<String>);

impl Asked {
    /// The song with these edits.
    fn varied(&self, lines: &[String]) -> Result<Project> {
        let project = if lines.is_empty() {
            self.project.clone()
        } else if self.stood_in {
            substitute::edited(&self.original, lines, &mut |_| ())? // what a table says wrong was said once already
        } else {
            edits::apply(&self.project, lines)?
        };
        match self.near.get() {
            Some(on) if !on.is_empty() => Ok(near::added(&project, |id| on.contains(&id)).unwrap_or(project)),
            _ => Ok(project),
        }
    }

    /// The song with these edits, as this render can play it.
    fn played(&self, render: &Render, lines: &[String]) -> Result<(Project, Without)> {
        let Some(known) = &self.rest else { return Ok((self.varied(lines)?, Without::default())) };
        if let Some(found) = lock(known).get(lines) {
            return Ok(found.clone());
        }
        let found = lacks::rest(render, self.varied(lines)?, &self.targets)?;
        lock(known).insert(lines.to_vec(), found.clone());
        Ok(found)
    }

    /// Find the tracks that would stop the render, so that zpkt stands in there. A track that Live made earlier and that
    /// nothing has changed since comes out of the cache as it is, so what plays already stays as it was. All variants
    /// get the same tracks: they are heard one against the other.
    fn stand_in(&self, render: &Render) -> Result<()> {
        if !self.stands || self.near.get().is_some() {
            return Ok(());
        }
        let mut on = HashSet::new();
        let none = [(String::new(), Vec::new())];
        for (_, lines) in if self.wanted.is_empty() { &none[..] } else { &self.wanted[..] } {
            let missing = lacks::not_made(render, &self.varied(lines)?, &self.targets)?;
            on.extend(missing.into_iter().map(|(track, _)| track));
        }
        let _ = self.near.set(on);
        Ok(())
    }

    /// The fingerprint of each track that was asked for.
    fn goals(&self, fork: &mut Render) -> Result<Vec<Option<String>>> {
        let project = fork.project_arc();
        let tracks = self.targets.iter().map(|name| {
            let track = project.track(name)?;
            if self.pre { fork.pre(track) } else { fork.post(track) }
        });
        tracks.collect()
    }

    fn options(&self) -> Options {
        Options {
            rate: self.rate,
            workers: self.workers,
            merge: !self.stood_in,
            whole: self.whole,
            into: self.into.clone(),
            ..Options::default()
        }
    }

    /// Everything that was asked for, with this render, and the fingerprint of each variant's tracks.
    fn go(&self, render: &mut Render) -> std::result::Result<(Done, Vec<Made>), Stopped> {
        let mut forks = Vec::new();
        for (label, lines) in &self.wanted {
            forks.push((label, render.fork(self.played(render, lines)?.0)));
        }
        if self.rest.is_some() && forks.is_empty() {
            *render = render.fork(self.played(render, &[])?.0);
        }
        let mut made: Vec<Made> = Vec::new();
        for (label, fork) in &mut forks {
            for (name, fp) in self.targets.iter().zip(self.goals(fork)?) {
                if !made.iter().any(|(other, track, _)| other == *label && track == name) {
                    made.push(((*label).clone(), name.clone(), fp));
                }
            }
        }
        let extra: Vec<String> = made.iter().filter_map(|(_, _, fp)| fp.clone()).collect();
        let targets: Vec<&str> =
            if forks.is_empty() { self.targets.iter().map(String::as_str).collect() } else { Vec::new() };
        let done = render.run(&targets, self.pre, &extra)?;
        Ok((done, made))
    }
}

/// One file of the answer: how it is called, the track and the fingerprint of its sound.
struct Print {
    what: String,
    name: String,
    fp: Option<String>,
}

/// Does this ask for something that only Live makes? That is still done in Python.
pub fn goes_to_live(args: &Args) -> bool {
    args.yes("ableton_live") && !args.yes("no_live")
}

/// Is this a render that the process which keeps the plug-ins open does not make?
pub fn alone(args: &Args) -> bool {
    ["ableton_live", "on_its_own", "exact", "whole_chains", "fresh"].iter().any(|name| args.yes(name))
        || args.text("to").is_some()
}

fn told(why: Stopped) -> Failed {
    match why {
        Stopped::Failed(why) => why.into(),
        Stopped::NeedsLive(_) => Failed(why.to_string()),
    }
}

/// The song in an earlier project.json of it, with the sounds and the renders of the one that is there.
fn as_it_was(song: Project, file: &Path) -> Result<Project> {
    let name = file.file_name().unwrap_or_default().to_string_lossy();
    let no = |why: String| Error(format!("{name} is no state of a song: {why}"));
    let held = std::fs::read(file).map_err(|why| no(why.to_string()))?;
    let data: Value = serde_json::from_slice(&held).map_err(|why| no(why.to_string()))?;
    if ["name", "version", "source"].iter().any(|field| data.get(*field) != song.data.get(*field)) {
        return Err(Error(format!("{name} is no earlier state of {}", song.name())));
    }
    Ok(Project { dir: song.dir, data })
}

/// Render what was asked for. Answers the code to end with.
pub fn render(rig: &Rig, args: &Args, talk: &Talk, keeper: Option<&Arc<Keeper>>) -> std::result::Result<i32, Failed> {
    if goes_to_live(args) {
        return Err(Failed("RuntimeError: a render with Live is made in Python".into()));
    }
    let reached = |what: &str| {
        if let Some(keeper) = keeper {
            keeper.reached(what);
        }
    };
    let key = args.text("project").unwrap_or_default();
    let version = args.text("version").filter(|version| !version.is_empty() && *version != versions::NOW);
    let (original, table, wanted) = if let Some(version) = version {
        if !args.texts("vary").is_empty() || !args.texts("variant").is_empty() || args.text("state").is_some() {
            return Err(Error("a version is rendered as it is: open it to try edits on it".into()).into());
        }
        let song = runs::find(rig, key).map_err(|why| Failed(why.to_string()))?;
        let taken = versions::taken(&song, version)?;
        let label = format!("version {}", taken.row["n"]);
        taken.changed.iter().for_each(|line| (talk.err)(&format!("{label}: {line}")));
        (taken.project, taken.table, vec![(label, Vec::new())])
    } else {
        let mut song = commands::current_as(rig, key, &*talk.out)?;
        if let Some(file) = args.text("state") {
            song = as_it_was(song, Path::new(file))?;
        }
        let table = substitute::table(&song)?;
        (song, table, edits::variants(args.texts("vary"), args.texts("variant"))?)
    };
    let to = match args.text("to") {
        Some(_) if args.texts("track").len().max(1) * wanted.len().max(1) != 1 => {
            return Err(Error("--to takes one file: name one track and one version".into()).into());
        }
        Some(to) => Some(renders::place(&original, to)?),
        None => None,
    };
    let mut project = original.clone();
    let mut stood_in = false;
    let stands = args.yes("substitutes") || !args.yes("no_substitutes") && !args.yes("ableton_live");
    if stands && let Some(made) = substitute::applied_from(&original, &table, &mut |line| (talk.err)(line))? {
        (project, stood_in) = (made, true);
    }
    reached("to read the song");
    let book = trust::load(&rig.home());
    let unchecked = if args.yes("all_ours") {
        plan::use_trust(None, std::collections::HashSet::default());
        Vec::new()
    } else {
        plan::alone(&project, &trust::trusted(&book), trust::set_aside(&book))
    };
    let targets = if args.texts("track").is_empty() { vec!["Main".to_owned()] } else { args.texts("track").to_vec() };
    let asked = Arc::new(Asked {
        original,
        project,
        stood_in,
        stands,
        near: OnceLock::new(),
        wanted,
        targets,
        pre: args.yes("pre"),
        start: args.number("start").unwrap_or_default(),
        end: args.number("end"),
        rate: args.whole("rate").and_then(|rate| u32::try_from(rate).ok()).unwrap_or(RATE),
        workers: args.whole("workers").and_then(|many| usize::try_from(many).ok()).unwrap_or(0),
        whole: !args.yes("cold"),
        to,
        rest: args.yes("rest").then(Mutex::default),
        into: args.text("into").map(PathBuf::from),
        hear_first: version.is_none() || args.number("hear").is_some(),
    });
    let mut said = json!({
        "tracks": asked.targets, "start": asked.start, "end": asked.end, "rate": asked.rate, "live": false,
    });
    if !asked.wanted.is_empty() {
        said["variants"] = asked.wanted.iter().map(|(label, _)| Value::from(label.clone())).collect();
    }
    let run = Arc::new(Run::begin(&asked.project, "render", said)?);
    run.echo.store(false, Ordering::Relaxed); // the lines go where this command's go
    let log: Say = {
        let (run, out, quiet) = (run.clone(), talk.out.clone(), args.yes("as_json"));
        Arc::new(move |line: &str| {
            if !quiet {
                out(line);
            }
            run.log(line);
        })
    };
    if !unchecked.is_empty() {
        log(&format!("hosted, though no check has compared them with Live yet: {}", unchecked.join(", ")));
    }
    reached("to begin its record");
    let done = made(rig, args, &asked, &run, &log, talk, keeper);
    match done {
        Ok(answer) => {
            run.done();
            if args.yes("as_json") {
                (talk.out)(&dumps(&answer, FILE));
            }
            Ok(0)
        }
        Err(why) => {
            let kind = if let Stopped::NeedsLive(missing) = &why {
                run.result([("missing", lacks::as_json(missing))]);
                if talk.events {
                    (talk.err)(&json!({"missing": lacks::as_json(missing)}).to_string());
                }
                "NeedsLive"
            } else {
                "ProjectError"
            };
            let failed = format!("{kind}: {why}");
            run.failed(&failed);
            if !args.yes("as_json") {
                (talk.out)(&format!("failed: {failed}"));
            }
            Err(told(why))
        }
    }
}

fn made(
    rig: &Rig,
    args: &Args,
    asked: &Arc<Asked>,
    run: &Arc<Run>,
    log: &Say,
    talk: &Talk,
    keeper: Option<&Arc<Keeper>>,
) -> std::result::Result<Value, Stopped> {
    if let Some(keeper) = keeper {
        keeper.prover.make_way();
        keeper.reached("until the plug-ins were free");
    }
    let mut options = Options { log: log.clone(), quick: keeper.is_some(), ..asked.options() };
    if args.yes("fresh") {
        options.salt = repr(runs::now());
    }
    if let Some(keeper) = keeper {
        let house = keeper.house.clone();
        options.hire = Arc::new(move |size, _quick| Ok(Arc::new(Hired(Keepers::new(house.clone(), size)))));
    }
    let mut render = Render::new(asked.project.clone(), rig, asked.start, asked.end, options)?;
    asked.stand_in(&render)?;
    if asked.near.get().is_some_and(|on| !on.is_empty()) {
        let project = asked.varied(&[])?;
        let said = near::said(&asked.project, &project);
        if !said.is_empty() {
            log(&format!("zpkt's own in place of Live's, which sounds a little different: {said}"));
        }
        render = render.fork(project);
    }
    let edited = asked.wanted.first().map(|(_, lines)| lines.as_slice()).unwrap_or_default();
    let without = asked.played(&render, edited)?.1; // with several variants, what the first one goes without
    without.lines().iter().for_each(|line| log(line));
    if let Some(keeper) = keeper
        && asked.wanted.len() <= 1
        && !asked.pre
        && asked.into.is_none()
        && asked.hear_first
        && (talk.events || !args.yes("as_json"))
    {
        let mut state = match asked.wanted.first() {
            None if asked.rest.is_none() => render.clone(),
            _ => render.fork(asked.played(&render, edited)?.0),
        };
        let saved = asked.played(&render, &[])?.0;
        keeper.reached("to make the edit");
        let waited = keeper.got_ready();
        let names: Vec<&str> = asked.targets.iter().map(String::as_str).collect();
        let mut tell = |heard: &first::Heard| {
            if talk.events {
                let place = json!({"file": heard.file, "name": heard.name, "begin": heard.begin, "end": heard.end});
                (talk.err)(&json!({ "heard": place }).to_string());
            }
            log(&format!(
                "first, beats {} to {} of {}: {} (in {:.2} s, its first piece in {:.2} s, after {waited:.2} s to get \
                 ready)",
                short(heard.begin),
                short(heard.end),
                heard.name,
                heard.file.display(),
                heard.seconds,
                heard.soon,
            ));
        };
        let ask = Ask {
            at: args.number("hear"),
            until: args.number("until"),
            play: args.yes("play"),
            saved: Some(Arc::new(saved)),
            apart: talk.events, // it may show the player of an earlier edit for a long time
            tell: Some(&mut tell),
            ..Ask::default()
        };
        first::hear(&mut state, &keeper.house, &names, &**log, ask);
    }
    let (done, made) = asked.go(&mut render)?;
    let (mut files, mut prints) = (Map::new(), Vec::new());
    for ((name, path), (_, fp)) in done.files.iter().zip(&done.fingerprints) {
        files.insert(name.clone(), json!({"file": path.to_string_lossy()}));
        prints.push(Print { what: name.clone(), name: name.clone(), fp: fp.clone() });
        log(&format!("{name}: {}", path.display()));
    }
    for (label, name, fp) in made {
        let (what, file) = (format!("{name} [{label}]"), render.write(&name, fp.as_deref())?);
        files.insert(what.clone(), json!({"file": file.to_string_lossy(), "variant": label}));
        log(&format!("{what}: {}", file.display()));
        prints.push(Print { what, name, fp });
    }
    if let (Some(to), Some(print)) = (&asked.to, prints.first()) {
        let row = &mut files[&print.what];
        wav::put(Path::new(row["file"].as_str().unwrap_or_default()), to)?;
        row["exported"] = to.to_string_lossy().into();
        log(&format!("exported: {}", to.display()));
    }
    let mut answer = Map::from_iter([
        ("files".to_owned(), Value::Object(files.clone())),
        ("counts".to_owned(), done.counts.clone()),
        ("seconds".to_owned(), done.seconds.into()),
        ("spent".to_owned(), done.spent.clone()),
    ]);
    let fps: Vec<String> = prints.iter().filter_map(|print| print.fp.clone()).collect();
    if asked.rest.is_some() {
        answer.insert("left_out".into(), lacks::as_json(&without.tracks));
        answer.insert("played_without".into(), lacks::as_json(&without.devices));
    }
    let earlier = lacks::borrowed(&render, &fps);
    if !earlier.is_empty() {
        answer.insert("made_by_live_earlier".into(), lacks::as_json(&earlier));
        log(&lacks::borrowed_said(&earlier));
    }
    if asked.into.is_some() {
        // Who asked measures them and throws them away. So the record names no files, and they are nobody's latest.
        run.result(
            answer.iter().filter(|(name, _)| *name != "files").map(|(name, value)| (name.as_str(), value.clone())),
        );
        tidy::trim_caches(rig, &asked.project)?;
        if let Some(keeper) = keeper {
            keeper.prover.prove(proof_of_main(rig, asked, keeper, render.clone()));
        }
        return Ok(Value::Object(answer));
    }
    run.result(answer.iter().map(|(name, value)| (name.as_str(), value.clone())));
    let measured = Arc::new(Measured {
        log: logbook::file(rig),
        run: run.clone(),
        asked: asked.clone(),
        beats: (render.asked_start, render.asked_end),
        prints,
        files: Mutex::new(files),
    });
    match keeper {
        // A second or two that nobody waits for.
        Some(keeper) if !args.yes("as_json") => {
            let measured = measured.clone();
            keeper.later(move || measured.measure());
        }
        _ => {
            measured.measure();
            answer.insert("files".into(), Value::Object(lock(&measured.files).clone()));
        }
    }
    if let Some(keeper) = keeper {
        tidy::trim_caches(rig, &asked.project)?; // before the proof begins, which may read what is there
        keeper.prover.prove(proof(rig, asked, &measured, keeper, render.clone()));
    } else if !done.exact {
        log("quick: an edit was joined to the sound of before; --exact renders the same whole");
    }
    let (counts, spent) = (&done.counts, &done.spent);
    log(&format!(
        "{} s: {} jobs, {} from the cache, {} plug-in chains ours, {} stages by Live in {} waves",
        repr(done.seconds),
        counts["jobs"],
        counts["cached"],
        counts["ours"],
        counts["live"],
        counts["waves"]
    ));
    if yes(counts, "waves") || number(spent, "back") >= 1.0 {
        log(&format!(
            "of that: Live {} s, the song back in front {} s, our own jobs {} s, writing files {} s",
            spent["live"], spent["back"], spent["ours"], spent["files"]
        ));
    }
    if args.yes("fresh") {
        render.discard()?; // a fresh run's audio will never be asked for again
    }
    if keeper.is_none() {
        tidy::trim(rig, &asked.project)?;
    }
    Ok(Value::Object(answer))
}

/// The files of a render, to be measured.
struct Measured {
    log: std::path::PathBuf,
    run: Arc<Run>,
    asked: Arc<Asked>,
    beats: (f64, f64),
    prints: Vec<Print>,
    files: Mutex<Map<String, Value>>,
}

impl Measured {
    fn measure(&self) {
        let began = Instant::now();
        for Print { what, name, fp } in &self.prints {
            let Some(file) = lock(&self.files).get(what).map(|row| row["file"].as_str().unwrap_or_default().to_owned())
            else {
                continue;
            };
            let path = Path::new(&file);
            let sheet = logbook::rendered(&self.log, &self.asked.project, name, path, fp.as_deref(), self.beats, true);
            match sheet {
                Ok(Value::Object(sheet)) => {
                    if let Some(Value::Object(row)) = lock(&self.files).get_mut(what) {
                        row.extend(sheet);
                    }
                }
                Ok(_) => {}
                Err(why) => self.run.log(&format!("{what} was not measured: {why}")),
            }
        }
        let took = (began.elapsed().as_secs_f64() * 100.0).round_ties_even() / 100.0;
        self.run.result([("files", Value::Object(lock(&self.files).clone())), ("measured", took.into())]);
    }
}

/// The same render again, whole and by new plug-ins.
fn proof(rig: &Rig, asked: &Arc<Asked>, measured: &Arc<Measured>, keeper: &Arc<Keeper>, quick: Render) -> Proof {
    let (rig, asked, measured) = (rig.clone(), asked.clone(), measured.clone());
    let trimmed = (rig.clone(), asked.clone());
    let its = asked.clone();
    Proof {
        make: Box::new(move || Render::new(its.varied(&[])?, &rig, its.start, its.end, its.options())),
        run: Box::new(move |render| {
            let (_done, made) = asked.go(render)?;
            for (_label, name, fp) in made {
                render.write(&name, fp.as_deref())?;
            }
            let row = |row: &Value| -> Value {
                let kept = row.as_object().into_iter().flatten().filter(|(name, _)| *name != "devices");
                Value::Object(kept.map(|(name, value)| (name.clone(), value.clone())).collect())
            };
            let proven: Value = lock(&render.shared.proven).iter().map(row).collect();
            measured.run.result([("proven", proven)]);
            measured.measure();
            Ok(())
        }),
        say: keeper.say.clone(),
        last: Box::new(move || drop(tidy::trim(&trimmed.0, &trimmed.1.project))),
        quick: Some(quick),
    }
}

/// The song itself is proved after a question about it, since the question ended the proof of the last edit. It writes no
/// file.
fn proof_of_main(rig: &Rig, asked: &Arc<Asked>, keeper: &Arc<Keeper>, quick: Render) -> Proof {
    let trimmed = (rig.clone(), asked.clone());
    let (rig, asked, its) = (rig.clone(), asked.clone(), asked.clone());
    Proof {
        make: Box::new(move || {
            Render::new(its.project.clone(), &rig, 0.0, None, Options { into: None, ..its.options() })
        }),
        run: Box::new(move |render| {
            let main = asked.project.track("Main")?;
            let fp: Vec<String> = render.post(main)?.into_iter().collect();
            render.run(&[], false, &fp)?;
            Ok(())
        }),
        say: keeper.say.clone(),
        last: Box::new(move || drop(tidy::trim(&trimmed.0, &trimmed.1.project))),
        quick: Some(quick),
    }
}

/// The project that this names from a folder of somebody else's, and the folder that its files go into.
pub fn named_from(rig: &Rig, cwd: &Path, args: &mut Args) {
    if let Some(into) = args.text("into").map(|into| cwd.join(into)) {
        args.given.insert("into".into(), zpkt_project::args::Given::Text(into.to_string_lossy().into_owned()));
    }
    let Some(key) = args.text("project").map(str::to_owned) else { return };
    let there = cwd.join(&key);
    if !Path::new(&key).is_absolute() && !runs::projects(rig).contains_key(&key) && there.join("project.json").is_file()
    {
        args.given.insert("project".into(), zpkt_project::args::Given::Text(there.to_string_lossy().into_owned()));
    }
}

/// `ProjectError: ...`, for what went wrong beside a render.
pub fn wrong(why: impl Into<String>) -> Failed {
    Error(why.into()).into()
}
