//! A knob of a plug-in, turned for the whole song: `Kick bus/Dist.Drive=40%`, `+=10%`, `-=3dB`, `=saved`.
//!
//! The device keeps it as `knobs`, beside the state that the set saved for it, and who opens the plug-in tells it so. The
//! line that is kept has the plug-in's own number for the knob, its place from 0 to 1, and in brackets what that is to a
//! person: `Kick bus/Dist.param12=0.4123 (Drive: 40 %)`. So it is made again with the plug-in closed, by Python too.

use std::sync::LazyLock;

use regex::Regex;
use serde_json::{Value, json};
use zpkt_base::plan;
use zpkt_base::project::{get, list, text};
use zpkt_base::{Error, Project, Result};

use crate::edits::{no, on_pads, placed};
use crate::knobs::{self, Knob, is_plugin, param_of};
use crate::{py, substitute};

/// Puts a knob back to where the saved state has it.
const SAVED: &str = "saved";

/// A place from 0 to 1, or "saved", and what a kept line says of it.
static KEPT: LazyLock<Regex> = LazyLock::new(|| {
    let number = r"\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?";
    Regex::new(&format!(r"^(?P<at>{number}|saved)(?:\s*\((?P<name>.*?)(?:: (?P<shows>[^:]*))?\))?$"))
        .expect("a pattern of ours")
});

/// A plug-in that a line may mean.
struct Spot {
    /// The track's device that holds its knobs' new places, as a JSON pointer.
    place: String,
    /// It stands in for that device: its number (`substitute`).
    of: Option<i64>,
    device: Value,
}

/// Every device of the track that `key` names: by its name or place, one on a pad, or a plug-in that stands in for one of
/// Live's, by either's name.
fn spots(project: &Project, track: &Value, key: &str) -> Result<Vec<Spot>> {
    let devices = list(track, "devices");
    let stands = |at: usize| -> Result<Vec<Spot>> {
        let made = substitute::plugins_for(project, text(track, "name"), &devices[at])?;
        let spot = |device: Value| Spot { place: format!("/devices/{at}"), of: get(&device, "index").as_i64(), device };
        Ok(made.into_iter().map(spot).collect())
    };
    let found: Vec<usize> = (0..devices.len()).filter(|at| placed(&devices[*at], key)).collect();
    if let [at] = found[..] {
        let made = stands(at)?;
        let itself = || vec![Spot { place: format!("/devices/{at}"), of: None, device: devices[at].clone() }];
        return Ok(if made.is_empty() { itself() } else { made });
    }
    if !found.is_empty() {
        return Ok(Vec::new());
    }
    let mut out = Vec::new();
    for pad in on_pads(track).into_iter().filter(|pad| pad.own == key || pad.name == key) {
        let place = format!("/devices/{}{}", pad.rack, pad.place);
        out.extend(track.pointer(&place).cloned().map(|device| Spot { place, of: None, device }));
    }
    for at in 0..devices.len() {
        out.extend(stands(at)?.into_iter().filter(|spot| placed(&spot.device, key)));
    }
    Ok(out)
}

#[derive(Clone, Copy, PartialEq)]
enum Ask {
    To,
    Up,
    Down,
}

/// Every way to read a knob's name and what follows it, the likeliest first: a name may end in a plus.
fn ways(field: &str) -> Vec<(&str, Ask)> {
    let up = field.strip_suffix('+').map(|name| (name, Ask::Up));
    let down = field.strip_suffix('-').map(|name| (name, Ask::Down));
    let all = [up, down, Some((field, Ask::To))].into_iter().flatten();
    all.map(|(name, ask)| (py::strip(name), ask)).filter(|(name, _)| !name.is_empty()).collect()
}

/// A knob's new place. None: where the saved state has it.
struct Turned {
    param: i64,
    name: String,
    at: Option<(f64, String)>,
}

/// Six digits behind the point are more than any knob shows, and are read as the same number everywhere.
fn six(value: f64) -> f64 {
    format!("{value:.6}").parse().unwrap_or(value)
}

fn shows(knob: &Knob, at: f64) -> String {
    if knob.scale.is_empty() { py::g(at) } else { knob.scale.shown(at) }
}

/// `param12=0.4 (Drive: 40 %)`: the place itself. It needs no plug-in.
fn as_kept(name: &str, ask: Ask, value: &str) -> Result<Option<Turned>> {
    let (Some(param), Ask::To, Some(hit)) = (param_of(name), ask, KEPT.captures(value)) else { return Ok(None) };
    let part = |of: &str| hit.name(of).map(|part| part.as_str().to_owned());
    let at = match &hit["at"] {
        SAVED => None,
        at => Some(six(py::finite(at)?)),
    };
    if at.is_some_and(|at| at > 1.0) {
        return Err(Error(format!("{name} is set by its place: 0 to 1")));
    }
    let at = at.map(|at| (at, part("shows").unwrap_or_else(|| py::g(at))));
    Ok(Some(Turned { param, name: part("name").unwrap_or_default(), at }))
}

/// The knob of this plug-in that the words name, turned as they say.
fn turned(project: &Project, device: &Value, name: &str, ask: Ask, value: &str) -> Result<Turned> {
    let kept = as_kept(name, ask, value)?;
    if let Some(kept) = kept.filter(|kept| !kept.name.is_empty() || !knobs::readable()) {
        return Ok(Turned { name: if kept.name.is_empty() { name.to_owned() } else { kept.name }, ..kept });
    }
    let read = knobs::of(device, &project.dir.join("blobs"))?;
    let knob = read.find(name)?;
    let at = match (as_kept(name, ask, value)?, ask) {
        (Some(kept), _) => kept.at.map(|(at, _)| at),
        _ if value.eq_ignore_ascii_case(SAVED) => None,
        (None, Ask::To) => Some(knob.scale.find(value)?),
        (None, Ask::Up) => Some(knob.scale.turned(knob.value, value, 1.0)?),
        (None, Ask::Down) => Some(knob.scale.turned(knob.value, value, -1.0)?),
    };
    if at.is_some_and(|at| !(0.0..=1.0).contains(&at)) {
        return Err(Error(format!("{value} is no place of {}: {}", knob.called(), knob.scale.range())));
    }
    Ok(Turned { param: knob.param, name: knob.called(), at: at.map(six).map(|at| (at, shows(knob, at))) })
}

/// Turn a knob: `rest` is `<device>.<knob>`, with a plus or minus behind it for a turn from where it is. Answers the line
/// that is kept.
pub fn turn(project: &mut Project, at: usize, line: &str, rest: &str, value: &str) -> Result<String> {
    let track = &project.tracks()[at];
    let mut why: Option<Error> = None;
    let mut hit: Option<(&str, Spot, Turned)> = None;
    // A device's name may hold a dot, and so may a knob's.
    'found: for (dot, _) in rest.match_indices('.') {
        let (key, field) = (py::strip(&rest[..dot]), py::strip(&rest[dot + 1..]));
        let mut there = spots(project, track, key)?;
        if !there.is_empty() && !there.iter().any(|spot| is_plugin(&spot.device)) {
            why = why.or(Some(Error("of a device only `on` can be edited yet".into())));
        }
        there.retain(|spot| is_plugin(&spot.device));
        for (name, ask) in ways(field) {
            let mut fits: Vec<(Spot, Turned)> = Vec::new();
            let mut other = Vec::new();
            for spot in there {
                match turned(project, &spot.device, name, ask, value) {
                    Ok(turned) => fits.push((spot, turned)),
                    Err(not) => {
                        why = why.or(Some(not));
                        other.push(spot);
                    }
                }
            }
            if fits.len() > 1 {
                let names: Vec<&str> = fits.iter().map(|(spot, _)| text(&spot.device, "name")).collect();
                return no(line, format!("{key} is {} plug-ins with such a knob: {}", names.len(), names.join(", ")));
            }
            if let Some((spot, turned)) = fits.pop() {
                hit = Some((key, spot, turned));
                break 'found;
            }
            there = other;
        }
    }
    let Some((key, spot, turned)) = hit else {
        return no(line, why.unwrap_or_else(|| missing(track)));
    };
    let mut stands = spot.device.clone();
    stands["substitute"] = true.into();
    if !plan::hosted(&stands) || text(&stands, "kind") == "au" {
        return no(line, format!("{key} is played by Live, as the set has it"));
    }
    let its = |row: &Value| get(row, "param").as_i64() == Some(turned.param);
    if ["automation", "moves"].iter().any(|moves| list(&spot.device, moves).iter().any(its)) {
        return no(line, format!("an envelope moves {}. Draw another, or take it away", turned.name));
    }
    let line = format!(
        "{}/{key}.param{}={}",
        text(track, "name"),
        turned.param,
        match &turned.at {
            None => format!("{SAVED} ({})", turned.name),
            Some((at, shows)) => format!("{at} ({}: {shows})", turned.name),
        }
    );
    if let Some(device) = project.tracks_mut()[at].pointer_mut(&spot.place) {
        put(device, spot.of, turned);
    }
    Ok(line)
}

fn missing(track: &Value) -> Error {
    let named = |device: &Value| format!("{} {}", get(device, "index"), text(device, "name"));
    let names = list(track, "devices").iter().map(named).chain(on_pads(track).into_iter().map(|pad| pad.name));
    Error(format!("{} has no such device: {}", text(track, "name"), names.collect::<Vec<_>>().join(", ")))
}

/// Which knob a row of `knobs` is of: the plug-in that stands in, if one does, and the plug-in's own number.
fn whose(row: &Value) -> (i64, i64) {
    (get(row, "of").as_i64().unwrap_or(-1), get(row, "param").as_i64().unwrap_or(-1))
}

fn put(device: &mut Value, of: Option<i64>, turned: Turned) {
    let which = (of.unwrap_or(-1), turned.param);
    let mut rows: Vec<Value> = list(device, "knobs").iter().filter(|row| whose(row) != which).cloned().collect();
    if let Some((at, shows)) = turned.at {
        let mut row = json!({"param": turned.param, "value": at, "name": turned.name, "shows": shows});
        if let Some(of) = of {
            row["of"] = of.into();
        }
        rows.push(row);
    }
    rows.sort_by_key(whose);
    keep(device, rows);
}

/// The knobs that are turned on a device: none of them leaves no trace.
pub(crate) fn keep(device: &mut Value, rows: Vec<Value>) {
    if let Some(held) = device.as_object_mut() {
        held.shift_remove("knobs");
        if !rows.is_empty() {
            held.insert("knobs".into(), rows.into());
        }
    }
}

/// An envelope says where a knob is at any time, so it takes the place of a turn.
pub(crate) fn drop_param(device: &mut Value, param: i64) {
    let rows = list(device, "knobs").iter().filter(|row| whose(row) != (-1, param)).cloned().collect();
    keep(device, rows);
}

/// The knobs that are turned on the plug-in with this number that stands in for `original`.
pub(crate) fn handed(original: &Value, index: i64) -> Vec<Value> {
    let its = list(original, "knobs").iter().filter(|row| get(row, "of").as_i64() == Some(index));
    its.map(|row| {
        let mut row = row.clone();
        row.as_object_mut().map(|row| row.shift_remove("of"));
        row
    })
    .collect()
}
