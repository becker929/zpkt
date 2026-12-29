//! `zpkt daw knobs`: what the knobs of a song's plug-ins are called, and what they show.

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

use zpkt_base::json::{FILE, PLAIN, dumps, json};
use zpkt_base::project::{get, list, number, put_file, text};
use zpkt_base::rig::Rig;
use zpkt_base::{Error, Project, Result, Value, plan};
use zpkt_host::knobs as host;
use zpkt_project::args::Args;
use zpkt_project::commands::Failed;
use zpkt_project::knobs::{self, Knob, Knobs};
use zpkt_project::{commands, runs};

use crate::command::Talk;
use crate::pool::each;
use crate::render::RATE;

/// So many plug-ins are opened at once to be asked.
const AT_ONCE: usize = 4;

fn folder(rig: &Rig) -> PathBuf {
    rig.home().join("knobs")
}

/// A device's knobs, as `zpkt_host::knobs::ask` says them. They are written down, and read again only when the plug-in's
/// file or its state is another one.
pub fn read(rig: &Rig, device: &Value, blobs: &Path) -> Result<Value> {
    let file = folder(rig).join(format!("{}.json", host::known_as(device)));
    if let Some(held) = std::fs::read(&file).ok().and_then(|text| serde_json::from_slice(&text).ok()) {
        return Ok(held);
    }
    let made = host::ask(device, blobs, RATE, false)?;
    std::fs::create_dir_all(folder(rig))?;
    put_file(&file, dumps(&made, PLAIN).as_bytes())?;
    Ok(made)
}

/// Have every part of this program that needs a knob's name find it here.
pub fn teach(rig: &Rig) {
    let rig = rig.clone();
    knobs::read_by(move |device, blobs| read(&rig, device, blobs));
}

/// What the command was asked for.
pub fn command(rig: &Rig, args: &Args, talk: &Talk) -> std::result::Result<i32, Failed> {
    teach(rig);
    let Some(key) = args.text("project") else { return Ok(every(rig, args, talk)) };
    let project = commands::current_as(rig, key, &*talk.out)?;
    let (track, device) = args.text("of").map_or(("", ""), |of| split(&project, of));
    if !track.is_empty() {
        project.find(track)?;
    }
    let blobs = project.dir.join("blobs");
    let mut wanted: Vec<(String, &Value)> = Vec::new();
    for one in project.tracks().iter().filter(|one| track.is_empty() || text(one, "name") == track) {
        let its = knobs::plugins(one).into_iter();
        let its = its.filter(|its| device.is_empty() || is_called(its, device));
        wanted.extend(its.map(|its| (format!("{}/{}", text(one, "name"), text(its, "name")), its)));
    }
    if wanted.is_empty() {
        let what = args.text("of").map_or_else(|| project.name().to_owned(), str::to_owned);
        return Err(Error(format!("no plug-in in {what}")).into());
    }
    let read = each(AT_ONCE, wanted.clone(), |(_, device)| knobs::of(device, &blobs));
    let find = args.text("find").unwrap_or_default();
    // One plug-in, or a word to look for: every knob is told. Else only how many there are.
    let whole = wanted.len() == 1 || !find.is_empty();
    let mut out = Vec::new();
    for ((name, _), read) in wanted.iter().zip(read) {
        match read {
            Err(why) if args.yes("as_json") => out.push(json!({"device": name, "failed": why.0})),
            Err(why) => (talk.err)(&format!("{name}: {why}")),
            Ok(read) => {
                let some: Vec<&Knob> = if find.is_empty() { read.all.iter().collect() } else { read.like(find) };
                if args.yes("as_json") {
                    out.push(json!({"device": name, "knobs": some.iter().map(|knob| row(knob)).collect::<Vec<_>>()}));
                } else if find.is_empty() || !some.is_empty() {
                    told(talk, name, &read, if whole { &some } else { &[] });
                }
            }
        }
    }
    if args.yes("as_json") {
        (talk.out)(&dumps(&out.into(), FILE));
    }
    Ok(0)
}

/// `Kick bus/Drive` as a track and a device. A track's name may hold a slash.
fn split<'a>(project: &Project, of: &'a str) -> (&'a str, &'a str) {
    if project.find(of).is_ok() {
        return (of, "");
    }
    let places = of.match_indices('/').map(|(at, _)| (&of[..at], &of[at + 1..]));
    places.into_iter().find(|(track, _)| project.find(track).is_ok()).unwrap_or((of, ""))
}

fn is_called(device: &Value, key: &str) -> bool {
    text(device, "name") == key || get(device, "index").as_i64().is_some_and(|index| index.to_string() == key)
}

fn row(knob: &Knob) -> Value {
    json!({
        "param": knob.param, "name": knob.name, "group": knob.group, "value": knob.value, "shows": knob.shows,
        "goes": knob.scale.range(), "unit": knob.scale.unit,
    })
}

fn told(talk: &Talk, name: &str, read: &Knobs, some: &[&Knob]) {
    (talk.out)(&format!("{name}: {} knobs", read.all.len()));
    for knob in some {
        (talk.out)(&format!("  {}: {}   ({})", knob.called(), knob.shows, knob.scale.range()));
    }
}

/// Which plug-ins of all songs say what their knobs are: each once, with one of its states. Nothing of a song is named.
fn every(rig: &Rig, args: &Args, talk: &Talk) -> i32 {
    let mut seen = BTreeSet::new();
    let mut found: Vec<(String, Value, PathBuf)> = Vec::new();
    for name in runs::projects(rig).into_keys() {
        let Ok(project) = runs::find(rig, &name) else { continue };
        for device in project.tracks().iter().flat_map(knobs::plugins) {
            let name = plan::key(device);
            if seen.insert(name.clone()) {
                found.push((name, device.clone(), project.dir.join("blobs")));
            }
        }
    }
    found.sort_by(|a, b| a.0.cmp(&b.0));
    let sure = args.yes("sure");
    let read = each(if sure { 1 } else { AT_ONCE }, found, |(name, device, blobs)| {
        let made = match text(&device, "kind") {
            "au" => Err(Error("an Audio Unit: zpkt does not open those".into())),
            _ if sure => host::ask(&device, &blobs, RATE, true),
            _ => read(rig, &device, &blobs),
        };
        (name, made)
    });
    let mut out = BTreeMap::new();
    for (name, made) in read {
        let said = match &made {
            Err(why) => format!("{name}: {why}"),
            Ok(made) => {
                let rows = list(made, "knobs");
                let scales = rows.iter().filter(|row| !get(row, "scale").is_null()).count();
                let part = |k: usize| get(made, "seconds").get(k).and_then(Value::as_f64).unwrap_or_default();
                let mut said = format!(
                    "{name}: {} knobs, {scales} with values, {} left out, opened in {:.1} s, read in {:.1} s",
                    rows.len(),
                    get(made, "less"),
                    part(0),
                    part(1)
                );
                if let Some(agrees) = made.get("agrees") {
                    said += &format!(", {} of {} tries right", number(agrees, "right"), number(agrees, "of"));
                }
                said
            }
        };
        if !args.yes("as_json") {
            (talk.out)(&said);
        }
        out.insert(name, made.unwrap_or_else(|why| json!({"failed": why.0})));
    }
    if args.yes("as_json") {
        (talk.out)(&dumps(&json!(out), FILE));
    }
    0
}
