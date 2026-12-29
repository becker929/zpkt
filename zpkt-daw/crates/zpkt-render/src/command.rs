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
use crate::lacks::{self, ByTrack, Without};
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

// ---- pure core -------------------------------------------------------------------------------------------------------

/// Does a program read what is said (`Talk::events`)?
pub fn said(env: &dyn Fn(&str) -> Option<String>) -> bool {
    env("ZPKT_DAW_EVENTS").is_some_and(|said| said == "on")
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

/// Extract the requested saved version name, if any (ignoring empty strings and `versions::NOW`).
fn requested_version(args: &Args) -> Option<&str> {
    args.text("version").filter(|version| !version.is_empty() && *version != versions::NOW)
}

/// Reject `--vary`/`--variant`/`--state` when rendering a fixed saved `--version`.
fn validate_version_args(has_version: bool, vary: &[String], variant: &[String], has_state: bool) -> Result<()> {
    if has_version && (!vary.is_empty() || !variant.is_empty() || has_state) {
        return Err(Error("a version is rendered as it is: open it to try edits on it".into()));
    }
    Ok(())
}

/// Ensure `--to` targets at most one track and one variant without risking multiplication overflow.
fn validate_export_target(has_to: bool, track_count: usize, variant_count: usize) -> Result<()> {
    if has_to && (track_count.max(1) != 1 || variant_count.max(1) != 1) {
        return Err(Error("--to takes one file: name one track and one version".into()));
    }
    Ok(())
}

/// Whether substitute devices/stand-ins are enabled for this render.
fn should_stand_in(args: &Args) -> bool {
    args.yes("substitutes") || !args.yes("no_substitutes") && !args.yes("ableton_live")
}

/// Target track list, defaulting to `["Main"]` when none were named.
fn resolve_targets(tracks: &[String]) -> Vec<String> {
    if tracks.is_empty() { vec!["Main".to_owned()] } else { tracks.to_vec() }
}

/// Sample rate from CLI args: rejects zero or negative values by falling back to `RATE`.
fn parse_rate(raw: Option<i64>) -> u32 {
    raw.and_then(|rate| u32::try_from(rate).ok()).filter(|&rate| rate > 0).unwrap_or(RATE)
}

/// Worker count from CLI args, falling back to `0` (auto) on negative or missing values.
fn parse_workers(raw: Option<i64>) -> usize {
    raw.and_then(|many| usize::try_from(many).ok()).unwrap_or(0)
}

/// Decide whether the keeper should audition the edited place before finishing the full render.
fn should_hear_first(
    has_keeper: bool,
    wanted_len: usize,
    pre: bool,
    has_into: bool,
    hear_first: bool,
    events: bool,
    as_json: bool,
) -> bool {
    has_keeper && wanted_len <= 1 && !pre && !has_into && hear_first && (events || !as_json)
}

/// Build the JSON payload recorded when a render run starts.
fn run_begin_payload(
    targets: &[String],
    start: f64,
    end: Option<f64>,
    rate: u32,
    wanted: &[(String, Vec<String>)],
) -> Value {
    let mut said = json!({
        "tracks": targets, "start": start, "end": end, "rate": rate, "live": false,
    });
    if !wanted.is_empty() {
        said["variants"] = wanted.iter().map(|(label, _)| Value::from(label.clone())).collect();
    }
    said
}

/// Classify a render stop into its error kind label and optional `missing` event payload.
fn failure_kind_and_missing(why: &Stopped) -> (&'static str, Option<Value>) {
    match why {
        Stopped::NeedsLive(missing) => ("NeedsLive", Some(lacks::as_json(missing))),
        Stopped::Failed(_) => ("ProjectError", None),
    }
}

/// Format the human-readable log line for an early auditioned snippet.
fn format_heard_line(begin: f64, end: f64, name: &str, file: &Path, seconds: f64, soon: f64, waited: f64) -> String {
    format!(
        "first, beats {} to {} of {}: {} (in {:.2} s, its first piece in {:.2} s, after {waited:.2} s to get ready)",
        short(begin),
        short(end),
        name,
        file.display(),
        seconds,
        soon,
    )
}

/// Assemble the structured JSON answer map for a completed render.
fn build_answer(
    files: Map<String, Value>,
    counts: Value,
    seconds: f64,
    spent: Value,
    without: Option<&Without>,
    earlier: &ByTrack,
) -> Map<String, Value> {
    let mut answer = Map::from_iter([
        ("files".to_owned(), Value::Object(files)),
        ("counts".to_owned(), counts),
        ("seconds".to_owned(), seconds.into()),
        ("spent".to_owned(), spent),
    ]);
    if let Some(without) = without {
        answer.insert("left_out".into(), lacks::as_json(&without.tracks));
        answer.insert("played_without".into(), lacks::as_json(&without.devices));
    }
    if !earlier.is_empty() {
        answer.insert("made_by_live_earlier".into(), lacks::as_json(earlier));
    }
    answer
}

/// Format the 1–2 closing timing/count summary lines for a completed render.
fn format_summary_lines(seconds: f64, counts: &Value, spent: &Value) -> Vec<String> {
    let mut lines = vec![format!(
        "{} s: {} jobs, {} from the cache, {} plug-in chains ours, {} stages by Live in {} waves",
        repr(seconds),
        counts["jobs"],
        counts["cached"],
        counts["ours"],
        counts["live"],
        counts["waves"]
    )];
    if yes(counts, "waves") || number(spent, "back") >= 1.0 {
        lines.push(format!(
            "of that: Live {} s, the song back in front {} s, our own jobs {} s, writing files {} s",
            spent["live"], spent["back"], spent["ours"], spent["files"]
        ));
    }
    lines
}

/// Drop the `"devices"` field from a proven-chain row before recording it in the run log.
fn strip_devices_field(row: &Value) -> Value {
    let kept = row.as_object().into_iter().flatten().filter(|(name, _)| *name != "devices");
    Value::Object(kept.map(|(name, value)| (name.clone(), value.clone())).collect())
}

/// Round an elapsed duration to hundredths of a second (`0.0` for non-finite or negative inputs).
fn round_centis(seconds: f64) -> f64 {
    if !seconds.is_finite() || seconds <= 0.0 {
        return 0.0;
    }
    let rounded = (seconds * 100.0).round_ties_even() / 100.0;
    if rounded.is_finite() { rounded } else { 0.0 }
}

/// Resolve relative `--into` and local folder `project` paths against `cwd`.
fn resolve_cwd_paths(
    into: Option<&str>,
    project: Option<&str>,
    cwd: &Path,
    known_project: bool,
    has_project_json: bool,
) -> (Option<PathBuf>, Option<PathBuf>) {
    let resolved_into = into.map(|into| cwd.join(into));
    let resolved_project = project.and_then(|key| {
        (!Path::new(key).is_absolute() && !known_project && has_project_json).then(|| cwd.join(key))
    });
    (resolved_into, resolved_project)
}

fn told(why: Stopped) -> Failed {
    match why {
        Stopped::Failed(why) => why.into(),
        Stopped::NeedsLive(_) => Failed(why.to_string()),
    }
}

// ---- effectful shell -------------------------------------------------------------------------------------------------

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
    let version = requested_version(args);
    validate_version_args(version.is_some(), args.texts("vary"), args.texts("variant"), args.text("state").is_some())?;
    let (original, table, wanted) = if let Some(version) = version {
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
    validate_export_target(args.text("to").is_some(), args.texts("track").len(), wanted.len())?;
    let to = args.text("to").map(|to| renders::place(&original, to)).transpose()?;
    let mut project = original.clone();
    let mut stood_in = false;
    let stands = should_stand_in(args);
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
    let targets = resolve_targets(args.texts("track"));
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
        rate: parse_rate(args.whole("rate")),
        workers: parse_workers(args.whole("workers")),
        whole: !args.yes("cold"),
        to,
        rest: args.yes("rest").then(Mutex::default),
        into: args.text("into").map(PathBuf::from),
        hear_first: version.is_none() || args.number("hear").is_some(),
    });
    let said = run_begin_payload(&asked.targets, asked.start, asked.end, asked.rate, &asked.wanted);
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
            let (kind, missing) = failure_kind_and_missing(&why);
            if let Some(missing) = missing {
                run.result([("missing", missing.clone())]);
                if talk.events {
                    (talk.err)(&json!({"missing": missing}).to_string());
                }
            }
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
    if should_hear_first(
        keeper.is_some(),
        asked.wanted.len(),
        asked.pre,
        asked.into.is_some(),
        asked.hear_first,
        talk.events,
        args.yes("as_json"),
    ) && let Some(keeper) = keeper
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
            log(&format_heard_line(
                heard.begin,
                heard.end,
                &heard.name,
                &heard.file,
                heard.seconds,
                heard.soon,
                waited,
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
    let fps: Vec<String> = prints.iter().filter_map(|print| print.fp.clone()).collect();
    let earlier = lacks::borrowed(&render, &fps);
    if !earlier.is_empty() {
        log(&lacks::borrowed_said(&earlier));
    }
    let mut answer = build_answer(
        files.clone(),
        done.counts.clone(),
        done.seconds,
        done.spent.clone(),
        asked.rest.is_some().then_some(&without),
        &earlier,
    );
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
    for line in format_summary_lines(done.seconds, &done.counts, &done.spent) {
        log(&line);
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
        let took = round_centis(began.elapsed().as_secs_f64());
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
            let proven: Value = lock(&render.shared.proven).iter().map(strip_devices_field).collect();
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
    let into = args.text("into").map(str::to_owned);
    let project = args.text("project").map(str::to_owned);
    let (known, has_json) = match project.as_deref() {
        Some(key) => (runs::projects(rig).contains_key(key), cwd.join(key).join("project.json").is_file()),
        None => (false, false),
    };
    let (resolved_into, resolved_project) = resolve_cwd_paths(into.as_deref(), project.as_deref(), cwd, known, has_json);
    if let Some(into) = resolved_into {
        args.given.insert("into".into(), zpkt_project::args::Given::Text(into.to_string_lossy().into_owned()));
    }
    if let Some(project) = resolved_project {
        args.given.insert("project".into(), zpkt_project::args::Given::Text(project.to_string_lossy().into_owned()));
    }
}

/// `ProjectError: ...`, for what went wrong beside a render.
pub fn wrong(why: impl Into<String>) -> Failed {
    Error(why.into()).into()
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Rng(u64);

    impl Rng {
        fn new(seed: u64) -> Self {
            Self(seed)
        }
        fn next_u64(&mut self) -> u64 {
            self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
            let mut z = self.0;
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
            z ^ (z >> 31)
        }
        fn bool(&mut self) -> bool {
            self.next_u64() & 1 == 1
        }
        fn usize(&mut self, bound: usize) -> usize {
            if bound == 0 { 0 } else { (self.next_u64() as usize) % bound }
        }
        fn f64_edge(&mut self) -> f64 {
            const EDGES: [f64; 10] =
                [0.0, -0.0, -1.0, 0.005, 1.2345, 1e12, f64::MAX, f64::INFINITY, f64::NEG_INFINITY, f64::NAN];
            if self.bool() { EDGES[self.usize(EDGES.len())] } else { f64::from_bits(self.next_u64()) }
        }
    }

    #[test]
    fn pure_validation_and_rate_parsing_handle_edges() {
        assert_eq!(parse_rate(None), RATE);
        assert_eq!(parse_rate(Some(0)), RATE);
        assert_eq!(parse_rate(Some(-48_000)), RATE);
        assert_eq!(parse_rate(Some(96_000)), 96_000);
        assert_eq!(parse_workers(Some(-4)), 0);
        assert_eq!(parse_workers(Some(8)), 8);

        assert!(validate_export_target(false, usize::MAX, usize::MAX).is_ok());
        assert!(validate_export_target(true, 0, 0).is_ok());
        assert!(validate_export_target(true, 1, 1).is_ok());
        assert!(validate_export_target(true, 2, 1).is_err());
        assert!(validate_export_target(true, usize::MAX, usize::MAX).is_err());

        assert!(validate_version_args(false, &["level".into()], &[], true).is_ok());
        assert!(validate_version_args(true, &[], &[], false).is_ok());
        assert!(validate_version_args(true, &["level".into()], &[], false).is_err());
        assert!(validate_version_args(true, &[], &[], true).is_err());
    }

    #[test]
    fn pure_payloads_and_cwd_resolution() {
        let payload = run_begin_payload(&["Main".into()], 0.0, Some(32.0), 48_000, &[("v1".into(), vec![])]);
        assert_eq!(payload["rate"], json!(48_000));
        assert_eq!(payload["variants"], json!(["v1"]));

        let stripped = strip_devices_field(&json!({"track": "Kick", "devices": [1, 2], "ok": true}));
        assert!(stripped.get("devices").is_none());
        assert_eq!(stripped["track"], json!("Kick"));

        let (into, proj) = resolve_cwd_paths(Some("out"), Some("song"), Path::new("/tmp/work"), false, true);
        assert_eq!(into, Some(PathBuf::from("/tmp/work/out")));
        assert_eq!(proj, Some(PathBuf::from("/tmp/work/song")));

        let (_, proj_abs) = resolve_cwd_paths(None, Some("/abs/song"), Path::new("/tmp/work"), false, true);
        assert_eq!(proj_abs, None);
    }

    #[test]
    fn fuzz_command_pure_helpers() {
        let mut rng = Rng::new(0x43_4D_44_01);

        for _ in 0..4_000 {
            let raw_rate = rng.bool().then_some(rng.next_u64() as i64);
            let rate = parse_rate(raw_rate);
            assert!(rate > 0);

            let raw_workers = rng.bool().then_some(rng.next_u64() as i64);
            let _ = parse_workers(raw_workers);

            let tc = if rng.usize(4) == 0 { usize::MAX } else { rng.usize(5) };
            let vc = if rng.usize(4) == 0 { usize::MAX } else { rng.usize(5) };
            let res = validate_export_target(rng.bool(), tc, vc);
            if tc <= 1 && vc <= 1 {
                assert!(res.is_ok());
            }

            let has_ver = rng.bool();
            let vary: Vec<String> = (0..rng.usize(3)).map(|i| format!("v{i}")).collect();
            let variant: Vec<String> = (0..rng.usize(3)).map(|i| format!("a{i}")).collect();
            let _ = validate_version_args(has_ver, &vary, &variant, rng.bool());

            let _ = should_hear_first(
                rng.bool(),
                rng.usize(4),
                rng.bool(),
                rng.bool(),
                rng.bool(),
                rng.bool(),
                rng.bool(),
            );

            let sec = rng.f64_edge();
            let centis = round_centis(sec);
            assert!(centis.is_finite() && centis >= 0.0);

            let counts = json!({
                "jobs": rng.usize(100),
                "cached": rng.usize(100),
                "ours": rng.usize(100),
                "live": rng.usize(100),
                "waves": rng.usize(5)
            });
            let spent = json!({
                "live": 0.5,
                "back": if rng.bool() { 2.0 } else { 0.0 },
                "ours": 0.1,
                "files": 0.05
            });
            let lines = format_summary_lines(if sec.is_finite() { sec } else { 0.0 }, &counts, &spent);
            assert!((1..=2).contains(&lines.len()));

            let _ = format_heard_line(
                rng.f64_edge(),
                rng.f64_edge(),
                "Main",
                Path::new("/tmp/a.wav"),
                rng.f64_edge(),
                rng.f64_edge(),
                rng.f64_edge(),
            );

            let _ = build_answer(
                Map::new(),
                counts,
                if sec.is_finite() { sec } else { 0.0 },
                spent,
                rng.bool().then_some(&Without::default()),
                &ByTrack::new(),
            );

            let _ = resolve_cwd_paths(
                rng.bool().then_some("sub"),
                rng.bool().then_some(if rng.bool() { "/abs" } else { "rel" }),
                Path::new("/work"),
                rng.bool(),
                rng.bool(),
            );
        }
    }
}
