//! `zpkt daw knobs`: what the knobs of a song's plug-ins are called, and what they show.

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

use zpkt_base::json::{FILE, PLAIN, dumps, json};
use zpkt_base::project::{get, list, number, put_file, text, yes};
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

/// The devices inside of one: on the pads of a Drum Rack, or side by side in one place.
fn inside(device: &Value) -> Vec<&Value> {
    let side_by_side = list(device, "parallel").iter().filter_map(Value::as_array).flatten();
    side_by_side.chain(plan::rack_devices(get(device, "rack"))).collect()
}

/// The knobs that are turned on a device and on those inside of it, for a fingerprint. None: as the set saved it.
pub fn turned(device: &Value) -> Vec<Value> {
    let own = zpkt_host::model::knobs(device);
    let mut out: Vec<Value> = own.iter().map(|(param, at)| json!([param, at])).collect();
    if !own.is_empty() && zpkt_host::model::by_state(device) {
        out.push("by state".into());
    }
    for (k, one) in inside(device).into_iter().enumerate() {
        let its = turned(one);
        if !its.is_empty() {
            out.push(json!([k, its]));
        }
    }
    out
}

/// The project with a note at every plug-in with a turned knob that takes such a knob only out of a whole state.
pub fn ready(rig: &Rig, mut project: Project, log: &dyn Fn(&str)) -> Project {
    let blobs = project.dir.join("blobs");
    for track in project.tracks_mut() {
        let name = text(track, "name").to_owned();
        for device in track["devices"].as_array_mut().into_iter().flatten() {
            mark(device, &|device| {
                let its = format!("{name}/{}", text(device, "name"));
                zpkt_host::model::knobs(device).iter().any(|knob| way(rig, device, *knob, &blobs, &its, log))
            });
        }
    }
    project
}

fn mark(device: &mut Value, by_state: &dyn Fn(&Value) -> bool) {
    if !turned(device).is_empty() {
        for pads in device.pointer_mut("/rack/pads").and_then(Value::as_array_mut).into_iter().flatten() {
            marked(pads, by_state);
        }
        let chains = device.get_mut("parallel").and_then(Value::as_array_mut).into_iter().flatten();
        chains.filter_map(Value::as_array_mut).flatten().for_each(|one| mark(one, by_state));
        if !list(device, "knobs").is_empty() && by_state(device) {
            device["knobs_by_state"] = true.into();
        }
    }
}

fn marked(pad: &mut Value, by_state: &dyn Fn(&Value) -> bool) {
    pad["devices"].as_array_mut().into_iter().flatten().for_each(|one| mark(one, by_state));
    for inner in pad.pointer_mut("/rack/pads").and_then(Value::as_array_mut).into_iter().flatten() {
        marked(inner, by_state);
    }
}

/// Does this plug-in take this knob only out of a whole state? It is tried once, and written down.
fn way(rig: &Rig, device: &Value, (param, at): (i64, f64), blobs: &Path, its: &str, log: &dyn Fn(&str)) -> bool {
    // A knob that does nothing in this state may do something in the next: that answer is for this state alone.
    let known = [host::way_known_as(device, param), format!("{}-{param}-{at}", host::known_as(device))];
    let [file, idle] = known.map(|name| folder(rig).join(format!("{name}.json")));
    for file in [&file, &idle] {
        if let Some(held) = std::fs::read(file).ok().and_then(|text| serde_json::from_slice::<Value>(&text).ok()) {
            return yes(&held, "by_state");
        }
    }
    let mut one = device.clone();
    one["knobs"] = json!([{"param": param, "value": at}]);
    match host::ask_way(&one, blobs, RATE) {
        Ok(made) => {
            let kept = std::fs::create_dir_all(folder(rig)).map_err(Error::from);
            let file = if yes(&made, "heard") { &file } else { &idle };
            if let Err(why) = kept.and_then(|()| put_file(file, dumps(&made, PLAIN).as_bytes())) {
                log(&format!("{its}: how it takes a knob could not be written down ({why})"));
            }
            yes(&made, "by_state")
        }
        Err(why) => {
            log(&format!("{its}: it could not be tried how it takes a knob ({why}). It is told"));
            false
        }
    }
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
    let mut wanted: Vec<(String, Value)> = Vec::new();
    let mut keys = Vec::new();
    for one in project.tracks().iter().filter(|one| track.is_empty() || text(one, "name") == track) {
        let all = knobs::heard(&project, one)?;
        for its in all.iter().filter(|its| device.is_empty() || its.is_called(device)) {
            keys.push((text(one, "name").to_owned(), its.key(&all)));
            wanted.push((format!("{}/{}", text(one, "name"), its.called()), its.device.clone()));
        }
    }
    if wanted.is_empty() {
        let what = args.text("of").map_or_else(|| project.name().to_owned(), str::to_owned);
        return Err(Error(format!("no plug-in in {what}")).into());
    }
    let read = each(AT_ONCE, wanted.clone(), |(_, device)| knobs::of(&device, &blobs));
    let (find, about) = (args.text("find").unwrap_or_default(), args.text("about"));
    // One plug-in, or a word to look for: every knob is told. Else only how many there are.
    let whole = wanted.len() == 1 || !find.is_empty() || about.is_some();
    let mut out = Vec::new();
    for (((name, device), (track, key)), read) in wanted.iter().zip(keys).zip(read) {
        match read {
            Err(why) if args.yes("as_json") => out.push(json!({"device": name, "failed": why.0})),
            Err(why) => (talk.err)(&format!("{name}: {why}")),
            Ok(read) => {
                let turned: Vec<i64> = zpkt_host::model::knobs(device).iter().map(|knob| knob.0).collect();
                let some: Vec<&Knob> = match about {
                    Some(said) => read.about(said, &turned),
                    None if find.is_empty() => read.all.iter().collect(),
                    None => read.like(find),
                };
                if args.yes("as_json") {
                    let rows: Vec<Value> = some.iter().map(|knob| row(knob)).collect();
                    out.push(json!({"device": name, "track": track, "key": key, "knobs": rows}));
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

/// So many knobs of a plug-in have to be heard when they are turned, and no more than so many are turned for it.
const HEARD: usize = 3;
const MOST_TURNS: usize = 12;
/// The beginnings of the names of knobs that are heard in most states, the surest first.
const SURE: [&[&str]; 5] = [
    &["main", "master", "output", "volume", "vol"],
    &["level", "gain", "out"],
    &["mix", "dry", "wet", "drive", "amount"],
    &["cutoff", "freq", "frequency"],
    &["tone", "resonance", "res", "attack", "threshold", "pan"],
];

/// The knobs that are most likely heard, one of each sort before the next of the same.
fn likely(all: &Knobs) -> Vec<&Knob> {
    let mut of: Vec<Vec<&Knob>> = vec![Vec::new(); SURE.len() + 1];
    for knob in all.all.iter().filter(|knob| knob.scale.has_numbers()) {
        let name = knob.name.to_lowercase();
        let words: Vec<&str> = name.split(|ch: char| !ch.is_alphanumeric()).collect();
        let sort = SURE.iter().position(|some| words.iter().any(|word| some.contains(word)));
        of[sort.unwrap_or(SURE.len())].push(knob);
    }
    let rest = of.pop().unwrap_or_default();
    let most = of.iter().map(Vec::len).max().unwrap_or_default();
    let turns = (0..most).flat_map(|k| of.iter().filter_map(move |some| some.get(k).copied()));
    turns.chain(rest).collect()
}

/// Turn a few knobs of a plug-in that is opened for it, and say how it takes them. One that nobody hears proves nothing, so
/// the next is turned.
fn tries(device: &Value, blobs: &Path, made: &Value) -> Vec<String> {
    let all = knobs::read(text(device, "name"), made);
    let (mut heard, mut said) = (0, Vec::new());
    for knob in likely(&all).into_iter().take(MOST_TURNS) {
        if heard == HEARD {
            break;
        }
        let at = if knob.value < 0.5 { knob.value + 0.3 } else { knob.value - 0.3 };
        let mut one = device.clone();
        one["knobs"] = json!([{"param": knob.param, "value": at}]);
        let what = format!("{} from {} to {}", knob.called(), knob.scale.shown(knob.value), knob.scale.shown(at));
        said.push(match host::ask_way(&one, blobs, RATE) {
            Err(why) => format!("{what}: {why}"),
            Ok(way) if !yes(&way, "heard") => format!("{what}: not heard with this state, so it proves nothing"),
            Ok(way) => {
                heard += 1;
                format!(
                    "{what}: heard, {:.0} dB. It {}",
                    number(&way, "turned_db"),
                    if yes(&way, "by_state") { "needs a whole state" } else { "takes what it is told" },
                )
            }
        });
    }
    said.push(match heard {
        0 => "NOT PROVEN: no knob was heard".into(),
        many => format!("proven: {many} of {} knobs heard", said.len()),
    });
    said
}

/// The knobs whose scale missed, and how. A knob with names of its own is told by its number of misses only: they may be
/// somebody's.
fn missed(made: &Value) -> Vec<String> {
    const MOST: usize = 24;
    let all = knobs::read("", made);
    let wrong = list(get(made, "agrees"), "wrong");
    let mut out: Vec<String> = wrong
        .iter()
        .take(MOST)
        .filter_map(|one| {
            let (knob, how) = (all.by_number(get(one, "param").as_i64()?)?, list(one, "missed"));
            let first = how.first().and_then(Value::as_str).filter(|_| knob.is_told()).unwrap_or("not said");
            let goes = if knob.is_told() { knob.scale.range() } else { "names".into() };
            Some(format!("missed {} times: {} ({goes}): {first}", how.len(), knob.called()))
        })
        .collect();
    if wrong.len() > MOST {
        out.push(format!("and {} more knobs missed", wrong.len() - MOST));
    }
    // Knobs with many values that are no numbers to zpkt: nobody can ask one of them for 3 dB less. Only the form of what
    // they show is told, since it may be somebody's preset.
    let mut forms: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for knob in all.all.iter().filter(|knob| !knob.scale.has_numbers() && knob.scale.names().count() > 24) {
        let names: Vec<&str> = knob.scale.names().collect();
        let ends = [names[0], &knob.shows, names[names.len() - 1]].map(form);
        forms.entry(ends.join(" .. ")).or_default().push(knob.called());
    }
    for (form, names) in forms {
        let some = names.iter().take(4).cloned().collect::<Vec<_>>().join(", ");
        out.push(format!("read as names: {} knobs that show {form:?}: {some}", names.len()));
    }
    let silent = get(made, "silent");
    let of = |key: &str| get(silent, key).as_u64().unwrap_or_default();
    if of("count") > 0 {
        let (count, blank, late) = (of("count"), of("blank"), of("late"));
        out.push(format!(
            "{count} knobs show the same all the way: {blank} show nothing, {late} show it a while later"
        ));
    }
    out
}

/// The form of a text: "75% (-5.0 dB)" is "99% (-9.9 dB)", and "My bass 2" is "aa aaaa 9".
fn form(text: &str) -> String {
    const UNITS: [&str; 7] = ["db", "hz", "khz", "ms", "s", "st", "inf"];
    let (mut out, mut word) = (String::new(), String::new());
    for ch in text.chars().chain([' ']) {
        if ch.is_alphabetic() {
            word.push(ch);
            continue;
        }
        let unit = UNITS.contains(&word.to_lowercase().as_str());
        out += &if unit { word.clone() } else { "a".repeat(word.chars().count()) };
        word.clear();
        out.push(if ch.is_numeric() { '9' } else { ch });
    }
    out.trim_end().to_owned()
}

/// Which plug-ins of all songs, stand-ins too, say what their knobs are: each once, with one of its states. Nothing of a song is named.
fn every(rig: &Rig, args: &Args, talk: &Talk) -> i32 {
    let words: Vec<String> = args.text("find").unwrap_or_default().split_whitespace().map(str::to_lowercase).collect();
    let mut seen = BTreeSet::new();
    let mut found: Vec<(String, Value, PathBuf)> = Vec::new();
    for name in runs::projects(rig).into_keys() {
        let Ok(project) = runs::find(rig, &name) else { continue };
        // A stand-in is as much of the song as a plug-in of its own. One that cannot be looked up is no reason to stop.
        for one in project.tracks().iter().flat_map(|track| knobs::heard(&project, track).unwrap_or_default()) {
            let name = plan::key(&one.device);
            let asked = words.is_empty() || words.iter().any(|word| name.to_lowercase().contains(word));
            if asked && seen.insert(name.clone()) {
                found.push((name, one.device, project.dir.join("blobs")));
            }
        }
    }
    found.sort_by(|a, b| a.0.cmp(&b.0));
    let sure = args.yes("sure");
    let read = each(if sure { 1 } else { AT_ONCE }, found, |(name, device, blobs)| {
        let made = match text(&device, "kind") {
            "au" => Err(Error("an Audio Unit: zpkt does not open those".into())),
            _ if sure => host::ask(&device, &blobs, RATE, true).map(|mut made| {
                let mut said = missed(&made);
                said.extend(tries(&device, &blobs, &made));
                made["turned"] = said.into();
                made
            }),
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
                for one in list(made, "turned") {
                    said += &format!("\n  {}", one.as_str().unwrap_or_default());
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

#[cfg(test)]
mod tests {
    #[test]
    fn a_form_says_no_word_but_a_unit() {
        assert_eq!(super::form("75% (-5.0 dB)"), "99% (-9.9 dB)");
        assert_eq!(super::form("My bass 2"), "aa aaaa 9");
    }
}
