//! The commands of `zpkt daw` that need no sound: new, import, list, plan, set, trust, status, clean, fast,
//! save, versions, open and renders. They say what
//! Python's say (`zpkt.daw.cli`), on the same outputs and with the same codes.

use std::collections::HashMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{LazyLock, Mutex, PoisonError};
use std::time::SystemTime;

use serde_json::{Value, json};
use zpkt_base::json::{FILE, dumps, sha};
use zpkt_base::project::{VERSION, get, list, loosely, number, text, truthy, yes};
use zpkt_base::rig::{self, Rig};
use zpkt_base::{Error, Project, Result, plan};

use crate::args::Args;
use crate::places::{Places, resolved, source};
use crate::renders::{self, Found};
use crate::{edits, importer, lenient, near, py, runs, song, substitute, tidy, trust, versions};

/// Why a command stopped, as it is said.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Failed(pub String);

impl From<Error> for Failed {
    fn from(why: Error) -> Failed {
        Failed(format!("ProjectError: {why}"))
    }
}

type Done = std::result::Result<i32, Failed>;

/// Say a line. Nobody has to be there to read it (`zpkt daw list | head -1`).
fn say(line: &str) {
    let _ = writeln!(std::io::stdout(), "{line}");
}

fn aside(line: &str) {
    let _ = writeln!(std::io::stderr(), "{line}");
}

/// Do what was asked, where it is one of these commands, and answer the code to end with.
pub fn run(rig: &Rig, args: &Args) -> Option<i32> {
    let done = match args.command.as_str() {
        "new" => new(rig, args),
        "import" => import(rig, args),
        "list" => known(rig),
        "plan" => planned(rig, args),
        "set" => set(rig, args),
        "trust" => trusted(rig, args),
        "status" => status(rig, args),
        "clean" => clean(rig, args),
        "fast" => fast(rig, args),
        "save" => save(rig, args),
        "versions" => all_versions(rig, args),
        "open" => open(rig, args),
        "renders" => old_renders(rig, args),
        _ => return None,
    };
    Some(done.unwrap_or_else(|why| {
        aside(&why.0);
        1
    }))
}

/// The project of this name or in this folder, as it is.
fn find(rig: &Rig, key: &str) -> std::result::Result<Project, Failed> {
    runs::find(rig, key).map_err(|why| Failed(why.to_string()))
}

fn named(rig: &Rig, args: &Args) -> Vec<String> {
    args.text("project").map_or_else(|| runs::projects(rig).into_keys().collect(), |name| vec![name.to_owned()])
}

fn new(rig: &Rig, args: &Args) -> Done {
    let tempo =
        args.number("tempo").ok_or_else(|| Error("say how fast it is: zpkt daw new NAME --tempo 128".into()))?;
    let to = args.text("to").filter(|to| !to.is_empty()).map(typed);
    let song = song::new(rig, args.text("name").unwrap_or_default(), tempo, args.whole("bars"), to)?;
    let long = if number(&song.data, "beats") > 0.0 {
        format!("{} bars", py::g(song.end_beat() / song::BAR))
    } else {
        "as long as what you put into it".to_owned()
    };
    let (name, dir) = (song.name(), song.dir.display());
    say(&format!("{name}: a new song at {} BPM, {long}, in {dir}", py::g(tempo)));
    say(&format!("a first track: zpkt daw set {} \"+track Bass midi\"", in_quotes(name)));
    Ok(0)
}

/// A name as a command line takes it.
fn in_quotes(name: &str) -> String {
    let plain = |ch: char| ch.is_alphanumeric() || matches!(ch, '_' | '-' | '.');
    if name.chars().all(plain) { name.to_owned() } else { format!("'{}'", name.replace('\'', "'\\''")) }
}

fn import(rig: &Rig, args: &Args) -> Done {
    let asked = args.text("set").unwrap_or_default();
    let als = if asked.ends_with(".als") { typed(asked) } else { rig.set_path(asked) };
    if !als.is_file() {
        aside(&format!("no set at {}", als.display()));
        return Ok(1);
    }
    let beside = || als.with_file_name("daw").join(als.file_stem().unwrap_or_default());
    let folder = args.text("to").filter(|to| !to.is_empty()).map_or_else(beside, typed);
    let project = importer::from_als(&als, folder, args.text("name"))?;
    runs::register(rig, &project)?;
    let cover = plan::coverage(&project);
    let totals = &cover["totals"];
    let (tracks, devices) = (&totals["tracks"], &totals["devices"]);
    say(&format!("{}: {tracks} tracks, {devices} devices, in {}", project.name(), project.dir.display()));
    Ok(0)
}

/// A path as somebody typed it.
fn typed(text: &str) -> PathBuf {
    py::path(&rig::expanded(text, &rig::env).to_string_lossy())
}

/// The fingerprint of a set. A process that stays reads a set again only once it is another file.
fn sha_of(als: &Path) -> Result<String> {
    type Stamp = (SystemTime, u64);
    static KNOWN: LazyLock<Mutex<HashMap<PathBuf, (Stamp, String)>>> = LazyLock::new(Mutex::default);
    let found = std::fs::metadata(als)?;
    let stamp = (found.modified()?, found.len());
    let mut known = KNOWN.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((held, sha)) = known.get(als)
        && *held == stamp
    {
        return Ok(sha.clone());
    }
    let made = sha(&std::fs::read(als)?);
    known.insert(als.to_owned(), (stamp, made.clone()));
    Ok(made)
}

/// The project, imported again first when the set it came from has changed since.
pub fn current(rig: &Rig, key: &str) -> std::result::Result<Project, Failed> {
    current_as(rig, key, &say)
}

/// `current`, for who has a `say` of its own.
pub fn current_as(rig: &Rig, key: &str, say: &dyn Fn(&str)) -> std::result::Result<Project, Failed> {
    let project = find(rig, key)?;
    let Some(als) = source(&project).map(PathBuf::from).filter(|als| als.is_file()) else { return Ok(project) };
    let name = als.file_name().unwrap_or_default().to_string_lossy();
    if sha_of(&als)? != text(get(&project.data, "source"), "sha") {
        say(&format!("{name} has changed since the import: importing it again"));
    } else if get(&project.data, "version").as_i64() != Some(VERSION) {
        say(&format!("{} was imported by an older version: importing it again", project.name()));
    } else {
        return Ok(project);
    }
    Ok(again(rig, &project, true)?)
}

/// Import the project's set again. The project's own edits are made again on top, or dropped.
fn again(rig: &Rig, was: &Project, keep_edits: bool) -> Result<Project> {
    let als = source(was).ok_or_else(|| {
        let how =
            "it was not made from a Live set, so there is none to go back to. An earlier state: zpkt daw versions";
        Error(format!("{}: {how}", was.name()))
    })?;
    let mut project = importer::from_als(Path::new(als), &was.dir, Some(was.name()))?;
    // How late Live plays its returns: that holds while the tracks and devices do.
    if yes(&was.data, "late") {
        project.data["late"] = was.data["late"].clone();
        project.save()?;
    }
    let made: Vec<&str> = list(&was.data, "edits").iter().filter_map(Value::as_str).collect();
    if keep_edits && !made.is_empty() {
        edits::keep(&mut project, &made)?;
    }
    runs::register(rig, &project)?;
    Ok(project)
}

fn set(rig: &Rig, args: &Args) -> Done {
    let alone = runs::alone(rig, &find(rig, args.text("project").unwrap_or_default())?.dir)?;
    let mut project = current(rig, args.text("project").unwrap_or_default())?;
    if args.yes("clear") {
        project = again(rig, &project, false)?;
    }
    let lines = args.texts("edit");
    edits::keep(&mut project, lines)?;
    drop(alone);
    for (track, _) in lines.iter().filter_map(|line| edits::arranges(line)).filter(|(_, verb)| *verb == "clips") {
        // "<track>: clips" asks what the track holds now.
        let rows: String = edits::listed(project.track(track)?).iter().map(|row| format!("\n  {row}")).collect();
        say(&format!("{track}:{rows}"));
    }
    let made = list(&project.data, "edits");
    let lines: String = made.iter().filter_map(Value::as_str).map(|line| format!("\n  {line}")).collect();
    say(&format!("{}: {} edit(s){lines}", project.name(), made.len()));
    Ok(0)
}

fn save(rig: &Rig, args: &Args) -> Done {
    let key = args.text("project").unwrap_or_default();
    let row = versions::save(&current(rig, key)?, args.text("name").unwrap_or_default())?;
    let label = versions::label(&row);
    say(&if args.yes("as_json") {
        dumps(&row, FILE)
    } else if yes(&row, "new") {
        format!("saved as version {label}. To go back to it: zpkt daw open {key} {}", row["n"])
    } else {
        format!("the song is version {label} already, so nothing was saved")
    });
    Ok(0)
}

fn all_versions(rig: &Rig, args: &Args) -> Done {
    let key = args.text("project").unwrap_or_default();
    let rows = versions::listed(&find(rig, key)?)?;
    if args.yes("as_json") {
        say(&dumps(&rows.into(), FILE));
        return Ok(0);
    }
    for row in &rows {
        let (saved, now) = (number(row, "saved"), if yes(row, "now") { ", as the song is now" } else { "" });
        say(&format!("{}: {}, {} edit(s){now}", versions::label(row), runs::when(saved), row["edits"]));
    }
    if rows.is_empty() {
        say(&format!("no versions yet: zpkt daw save {key}"));
    }
    Ok(0)
}

fn open(rig: &Rig, args: &Args) -> Done {
    let key = args.text("project").unwrap_or_default();
    let alone = runs::alone(rig, &find(rig, key)?.dir)?;
    let done = versions::put_back(&find(rig, key)?, args.text("version").unwrap_or_default())?;
    drop(alone);
    if args.yes("as_json") {
        say(&dumps(&done, FILE));
        return Ok(0);
    }
    say(&format!("the song is version {} now", versions::label(&done["opened"])));
    if yes(&done, "saved") {
        say(&format!("what was there is version {}", versions::label(&done["saved"])));
    }
    list(&done, "notes").iter().filter_map(Value::as_str).for_each(|line| say(&format!("note: {line}")));
    Ok(0)
}

fn old_renders(rig: &Rig, args: &Args) -> Done {
    let mut places = Places::read(&rig.home());
    let song = args.text("project").filter(|song| !song.is_empty());
    if let Some(asked) = args.text("keep") {
        let many = if asked == "all" { Some(0) } else { asked.parse().ok().filter(|many| *many > 0) };
        let many = many.ok_or_else(|| Error("--keep takes a number from 1, or `all`".into()))?;
        places.set_renders(many)?;
        if many == 0 {
            say("every render stays from now on");
        } else {
            say(&format!(
                "from now on the latest {asked} renders of each song stay, and older ones are deleted after a render."
            ));
            say("What was made before now is only deleted with --clear.");
        }
        if song.is_none() {
            return Ok(0);
        }
    }
    let clear = args.yes("clear");
    if clear && song.is_none() {
        let how = "name the song whose old renders are to be deleted: zpkt daw renders SONG --clear";
        return Err(Error(how.into()).into());
    }
    let keep = Some(places.renders().0).filter(|keep| *keep > 0).unwrap_or(renders::KEEP);
    let mut out = serde_json::Map::new();
    for name in named(rig, args) {
        let project = find(rig, &name)?;
        let rows = if clear { renders::clear(rig, &project, keep, 0.0)? } else { renders::found(rig, &project, keep) };
        if !args.yes("as_json") {
            renders_said(&name, &rows, keep, clear).iter().for_each(|line| say(line));
        }
        let row = |row: &Found| {
            let file = row.file.to_string_lossy();
            json!({"file": file, "bytes": row.bytes, "made": row.made, "stays": row.stays})
        };
        out.insert(name, rows.iter().map(row).collect());
    }
    if args.yes("as_json") {
        say(&dumps(&out.into(), FILE));
    }
    Ok(0)
}

fn renders_said(name: &str, rows: &[Found], keep: usize, cleared: bool) -> Vec<String> {
    let files = |some: &[&Found]| {
        let gb = some.iter().map(|row| row.bytes).sum::<u64>() as f64 / 1e9;
        format!("{} file(s), {gb:.1} GB", some.len())
    };
    let all: Vec<&Found> = rows.iter().collect();
    if cleared {
        return vec![format!("{name}: deleted {}", files(&all))];
    }
    let (Some(first), Some(last)) = (rows.first(), rows.last()) else { return vec![format!("{name}: no renders")] };
    let (goes, stay): (Vec<&Found>, Vec<&Found>) = rows.iter().partition(|row| row.stays.is_empty());
    let mut why: Vec<(&str, usize)> = Vec::new();
    for row in &stay {
        match why.iter_mut().find(|(reason, _)| *reason == row.stays) {
            Some((_, many)) => *many += 1,
            None => why.push((row.stays, 1)),
        }
    }
    let why: Vec<String> = why
        .iter()
        .map(|(reason, many)| match *reason {
            "latest" => format!("{many} of the latest {keep} renders"),
            reason => format!("{many} because {reason}"),
        })
        .collect();
    let mut out =
        vec![format!("{name}: {}, from {} to {}", files(&all), runs::when(first.made), runs::when(last.made))];
    out.push(format!("  stay: {} ({})", files(&stay), why.join(", ")));
    if let Some(newest) = goes.last() {
        out.push(format!("  can go: {}, the newest from {}", files(&goes), runs::when(newest.made)));
        out.push("  a deleted render can only be made again where its song was saved as a version".into());
        out.push(format!("  to delete them: zpkt daw renders {name} --clear"));
    }
    out
}

fn known(rig: &Rig) -> Done {
    let known = runs::projects(rig);
    for (name, folder) in &known {
        say(&format!("{name}\t{}", folder.display()));
    }
    if known.is_empty() {
        say("no projects yet: zpkt daw new NAME --tempo 128, or zpkt daw import SET");
    }
    Ok(0)
}

fn planned(rig: &Rig, args: &Args) -> Done {
    let mut project = current(rig, args.text("project").unwrap_or_default())?;
    let stands = if args.yes("no_substitutes") { None } else { substitute::applied(&project, &mut aside)? };
    let stood_in = stands.is_some();
    project = stands.unwrap_or(project);
    let near = if args.yes("no_substitutes") { None } else { loosely(|| near::added(&project, |_| true)) };
    let instead = near.as_ref().map(|near| near::said(&project, near)).filter(|said| !said.is_empty());
    project = near.unwrap_or(project);
    if args.yes("all") {
        plan::use_trust(None, Default::default());
    } else {
        let book = trust::load(&rig.home());
        plan::alone(&project, &trust::trusted(&book), trust::set_aside(&book));
    }
    let mut cover = plan::coverage(&project);
    if let Some(instead) = &instead {
        cover["our_own"] = instead.as_str().into();
    }
    if args.yes("as_json") {
        say(&dumps(&cover, FILE));
        return Ok(0);
    }
    let t = &cover["totals"];
    say(&format!(
        "heard: {} of {} tracks. {} of their {} devices are ours; {} stages are missing; {} of the tracks are whole",
        t["sounding"], t["tracks"], t["devices_ours"], t["devices"], t["live_stages"], t["all_ours"]
    ));
    let rows = list(&cover, "tracks").iter();
    let (heard, silent): (Vec<&Value>, Vec<&Value>) =
        rows.filter(|row| yes(row, "path") || yes(row, "whole")).partition(|row| yes(row, "heard"));
    let names = |of: &[&str]| of.join(", ");
    for row in heard {
        let whole: Vec<&str> = list(row, "whole").iter().filter_map(Value::as_str).collect();
        let whole = if whole.is_empty() {
            String::new()
        } else {
            format!("   (the whole track is missing: {})", names(&whole))
        };
        let name: String = text(row, "name").chars().take(28).collect();
        say(&format!("  {} {}{whole}", py::pad(&name, 28), text(row, "path")));
    }
    let needed = get(&cover, "live_devices").as_object().into_iter().flatten();
    let needed: Vec<String> = needed.map(|(name, count)| format!("{name} x{count}")).collect();
    let needed = if needed.is_empty() { "none".to_owned() } else { needed.join(", ") };
    say(&format!("devices that need a stand-in: {needed}"));
    if stood_in {
        say("the project's stand-ins are in place (--no-substitutes: the plan without them)");
    }
    if let Some(instead) = &instead {
        say(&format!("zpkt's own in place of Live's: {instead}"));
    }
    if !silent.is_empty() {
        let stages: i64 = silent.iter().filter_map(|row| row["live_stages"].as_i64()).sum();
        let of: Vec<&str> = silent.iter().map(|row| text(row, "name")).collect();
        say(&format!(
            "not heard in the song, and not counted: {} tracks ({stages} stages missing there): {}",
            silent.len(),
            names(&of)
        ));
    }
    Ok(0)
}

fn trusted(rig: &Rig, args: &Args) -> Done {
    let home = rig.home();
    let (ours, auto) = (args.yes("ours"), args.yes("auto"));
    if let Some(name) = args.text("name").filter(|name| !name.is_empty())
        && (ours || auto || args.yes("ableton_live"))
    {
        trust::set_override(&home, name, (!auto).then_some(ours))?;
    }
    let mut book: Vec<(String, Value)> = trust::load(&home).into_iter().collect();
    book.sort_by(|a, b| a.0.cmp(&b.0));
    for (name, row) in book {
        let who = if yes(&row, "ours") { "ours" } else { "Live" };
        let forced = if get(&row, "override").is_null() { "" } else { "  (a person's decision)" };
        let worst = row.get("worst").and_then(Value::as_str).unwrap_or("unchecked");
        let checks = get(&row, "checks").as_object().map_or(0, serde_json::Map::len);
        say(&format!("{} {} {worst}, {checks} checks{forced}", py::pad(who, 5), py::pad(&name, 40)));
    }
    Ok(0)
}

fn status(rig: &Rig, args: &Args) -> Done {
    let mut out = serde_json::Map::new();
    for name in named(rig, args) {
        let records = runs::recent(&find(rig, &name)?, 8);
        out.insert(name, records.into());
    }
    if args.yes("as_json") {
        say(&lenient::written(&dumps(&out.into(), FILE)));
        return Ok(0);
    }
    for (name, records) in &out {
        say(name);
        for record in records.as_array().into_iter().flatten() {
            let error = get(record, "error");
            let error = if truthy(error) { format!("  {}", error.as_str().unwrap_or_default()) } else { String::new() };
            say(&format!("  {} {}{error}", py::pad(text(record, "state"), 8), text(record, "id")));
            if text(record, "state") == "running" {
                let lines = list(record, "lines");
                for line in lines[lines.len().saturating_sub(5)..].iter().filter_map(Value::as_str) {
                    say(&format!("           {line}"));
                }
            }
        }
    }
    Ok(0)
}

fn clean(rig: &Rig, args: &Args) -> Done {
    let places = Places::read(&rig.home());
    let said = |bytes: Vec<(&str, u64)>| -> String {
        let each: Vec<String> =
            bytes.into_iter().map(|(what, bytes)| format!("{what} {:.1} GB", bytes as f64 / 1e9)).collect();
        each.join(", ")
    };
    for name in named(rig, args) {
        let project = find(rig, &name)?;
        let (mut freed, left) = tidy::tidy(&places, &project, args.number("cache_gb").unwrap_or(tidy::CACHE_GB))?;
        freed.retain(|(_, bytes)| *bytes > 0);
        let freed = if freed.is_empty() { "nothing".to_owned() } else { said(freed) };
        say(&format!("{}: freed {freed}; left: {}", project.name(), said(left)));
    }
    Ok(0)
}

fn fast(rig: &Rig, args: &Args) -> Done {
    let mut places = Places::read(&rig.home());
    let was = places.fast();
    if args.yes("off") {
        places.set_fast(None, None)?;
        if let Some(was) = was.filter(|was| was.is_dir()) {
            // All of it can be made again, and nothing reads it from here on.
            let freed = tidy::size(&was);
            for folder in folders(&was) {
                if folder.join("cache").is_dir() || folder.join("patch").is_dir() {
                    std::fs::remove_dir_all(folder).map_err(Error::from)?;
                }
            }
            let freed = freed as f64 / 1e9;
            say(&format!("off: caches are each project's own again; {freed:.1} GB deleted from {}", was.display()));
        }
        return Ok(0);
    }
    let (folder, gb) = (args.text("folder").filter(|folder| !folder.is_empty()), args.number("gb"));
    if folder.is_some() || gb.is_some() {
        let Some(named) = folder.map(|folder| resolved(&typed(folder))).or(was) else {
            aside("name a folder: zpkt daw fast DIR");
            return Ok(1);
        };
        places.set_fast(Some(&named), gb)?;
    }
    let Some(now) = places.fast() else {
        say("no fast folder: each project keeps its cache and its trips' files in its own folder");
        return Ok(0);
    };
    let (used, free) = (tidy::size(&now) as f64 / 1e9, free(&now) as f64 / 1e9);
    let most = py::g(places.fast_gb());
    say(&format!("{}: {used:.1} of {most} GB used, {free:.0} GB free on its disk", now.display()));
    for folder in folders(&now) {
        let name = folder.file_name().unwrap_or_default().to_string_lossy();
        say(&format!("  {name}: {:.1} GB", tidy::size(&folder) as f64 / 1e9));
    }
    Ok(0)
}

/// The folders in this one, by name.
fn folders(home: &Path) -> Vec<PathBuf> {
    let found = std::fs::read_dir(home).into_iter().flatten().flatten().map(|entry| entry.path());
    let mut out: Vec<PathBuf> = found.filter(|path| path.is_dir()).collect();
    out.sort();
    out
}

/// What is free on the disk of this folder, 0 where it is not there.
fn free(folder: &Path) -> u64 {
    use std::os::unix::ffi::OsStrExt;
    let Ok(path) = std::ffi::CString::new(folder.as_os_str().as_bytes()) else { return 0 };
    // SAFETY: the path ends with a zero, and the answer has room of its own.
    unsafe {
        let mut found: libc::statvfs = std::mem::zeroed();
        if !folder.is_dir() || libc::statvfs(path.as_ptr(), &raw mut found) != 0 {
            return 0;
        }
        #[allow(clippy::useless_conversion, clippy::unnecessary_cast)] // it is a shorter number on a Mac
        (found.f_bavail as u64 * found.f_frsize as u64)
    }
}
