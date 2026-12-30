//! Other plug-ins in the place of Live's devices, so a song renders with no trip to Live (`zpkt.daw.substitute`): the
//! project's own substitutes.json says which.

use serde_json::{Value, json};
use zpkt_base::json::{PLAIN, dumps, sha};
use zpkt_base::project::{dict, get, list, text, yes};
use zpkt_base::{Error, Project, Result, rig};

use crate::importer::sorted;
use crate::{edits, knobs, names, turns};

pub const FILE: &str = "substitutes.json";
const B64: &[u8; 64] = b".ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+";

/// The bytes of JUCE's own base64 ("<size>.<characters>", six bits a character, low bit first).
fn unjuce(coded: &str) -> Result<Vec<u8>> {
    let wrong = || Error("a pedalboard state that does not read".into());
    let (size, chars) = crate::py::strip(coded).split_once('.').ok_or_else(wrong)?;
    let size: usize = size.parse().map_err(|_| wrong())?;
    let mut out = Vec::with_capacity(size);
    let (mut held, mut bits) = (0u32, 0);
    for ch in chars.bytes() {
        let value = B64.iter().position(|known| *known == ch).ok_or_else(wrong)?;
        held |= (value as u32) << bits;
        bits += 6;
        if bits >= 8 {
            out.push(held as u8);
            held >>= 8;
            bits -= 8;
        }
    }
    if bits > 0 {
        out.push(held as u8);
    }
    out.resize(size, 0);
    Ok(out)
}

/// (processor state, controller state) of a state file: pedalboard's wrapping taken off, or the bytes as they are when
/// it is a processor state already.
pub fn states(data: &[u8]) -> Result<(Vec<u8>, Vec<u8>)> {
    if !data.starts_with(b"VC2!") {
        return Ok((data.to_vec(), Vec::new()));
    }
    let xml = String::from_utf8_lossy(data.get(8..).unwrap_or_default());
    let part = |tag: &str| {
        let open = format!("<{tag}>");
        xml.match_indices(&open).find_map(|(at, _)| {
            let inside = &xml[at + open.len()..];
            let end = inside.find('<')?;
            inside[end..].starts_with(&format!("</{tag}>")).then(|| &inside[..end])
        })
    };
    let Some(processor) = part("IComponent") else {
        return Err("a pedalboard state without a processor state in it".into());
    };
    Ok((unjuce(processor)?, part("IEditController").map(unjuce).transpose()?.unwrap_or_default()))
}

/// The rows of the project's table; none when it has no table.
pub fn table(project: &Project) -> Result<Vec<Value>> {
    std::fs::read(project.dir.join(FILE)).map_or_else(|_| Ok(Vec::new()), |held| rows(&held))
}

/// The rows of a table.
pub fn rows(held: &[u8]) -> Result<Vec<Value>> {
    let rows: Vec<Value> = serde_json::from_slice(held).map_err(|why| Error(format!("{FILE}: {why}")))?;
    for key in ["track", "index", "tag"] {
        if rows.iter().any(|row| row.get(key).is_none()) {
            return Err(Error(format!("{FILE}: a row without its {key}")));
        }
    }
    Ok(rows)
}

/// Why a stand-in could not be made: its file is not there, or something else.
enum Bad {
    Gone(String),
    Other(Error),
}

impl From<Error> for Bad {
    fn from(why: Error) -> Bad {
        Bad::Other(why)
    }
}

/// The device that stands in for one of Live's. `n`: its place among those of its row.
fn device(project: &Project, original: &Value, row: &Value, n: i64, one: &Value) -> std::result::Result<Value, Bad> {
    let need = |of: &Value, key: &str| match of.get(key) {
        Some(value) => Ok(value.clone()),
        None => Err(Error(format!("{FILE}: a row without its {key}"))),
    };
    let place = need(row, "index")?;
    let index = place.as_i64().ok_or_else(|| Error(format!("{FILE}: {place} is no place in a chain")))?;
    let mut out = dict([
        ("name", need(one, "name")?),
        ("on", true.into()),
        ("index", (1000 + 10 * index + n).into()), // a number that no device of the set has
        ("xml", original["xml"].clone()),
        ("automated", false.into()),
        ("role", "audio".into()),
        ("substitute", format!("{} {place}", text(row, "tag")).into()),
    ]);
    if let Some(chains) = one.get("parallel") {
        let mut made = Vec::new();
        for (b, chain) in (0..).zip(chains.as_array().into_iter().flatten()) {
            let mut devices = Vec::new();
            for (k, inner) in (0..).zip(chain.as_array().into_iter().flatten()) {
                devices.push(device(project, original, row, 100 * (n + 1) + 10 * b + k, inner)?);
            }
            made.push(devices);
        }
        let marks: Vec<Vec<&Value>> = made.iter().map(|chain| chain.iter().map(|d| &d["print"]).collect()).collect();
        out["kind"] = "parallel".into();
        out["tag"] = "AudioEffectGroupDevice".into();
        out["print"] = sha(dumps(&json!(marks), PLAIN).as_bytes()).into();
        out["parallel"] = made.into();
        // As Python has them: the chains, then the print.
        let print = out.as_object_mut().and_then(|out| out.shift_remove("print")).unwrap_or_default();
        out["print"] = print;
        return Ok(out);
    }
    if let Some(settings) = one.get("native") {
        out["kind"] = "live".into();
        out["tag"] = need(settings, "device")?;
        out["native"] = settings.clone();
        out["print"] = sha(sorted(settings).as_bytes()).into();
        return Ok(out);
    }
    let file = rig::expanded(need(one, "state")?.as_str().unwrap_or(""), &rig::env);
    let held = std::fs::read(&file).map_err(|_| Bad::Gone(file.to_string_lossy().into_owned()))?;
    let (state, controller) = states(&held)?;
    let path = need(one, "path")?;
    out["kind"] = "vst3".into();
    out["tag"] = "PluginDevice".into();
    out["print"] = sha(&[path.as_str().unwrap_or("").as_bytes(), &state, &controller].concat()).into();
    out["path"] = path;
    out["state"] = project.put(&state)?.into();
    out["controller"] = project.put(&controller)?.into();
    let index = out["index"].as_i64().unwrap_or(-1);
    turns::keep(&mut out, turns::handed(original, index));
    Ok(out)
}

/// The plug-ins that stand in for this device of the track, also those side by side in one place. A stand-in whose file is
/// gone is left out, as in the song.
pub(crate) fn plugins_for(project: &Project, track: &Value, original: &Value) -> Result<Vec<Value>> {
    let mut out = Vec::new();
    for row in table(project)? {
        let same = |key: &str| get(&row, key) == get(original, key);
        if text(&row, "track") != names::set_name(track) || !same("tag") || !same("index") {
            continue;
        }
        let made: std::result::Result<Vec<Value>, Bad> =
            (0..).zip(list(&row, "with")).map(|(n, one)| device(project, original, &row, n, one)).collect();
        match made {
            Ok(made) => made.into_iter().for_each(|made| plugins_of(made, &mut out)),
            Err(Bad::Other(why)) => return Err(why),
            Err(Bad::Gone(_)) => {}
        }
    }
    Ok(out)
}

fn plugins_of(mut made: Value, out: &mut Vec<Value>) {
    match made["parallel"].take() {
        Value::Array(chains) => chains
            .into_iter()
            .filter_map(|chain| if let Value::Array(chain) = chain { Some(chain) } else { None })
            .flatten()
            .for_each(|inner| plugins_of(inner, out)),
        _ if knobs::is_plugin(&made) => out.push(made),
        _ => {}
    }
}

/// A copy of the project with its table's stand-ins in place of Live's devices, and with its stretched audio clips
/// played by a stretcher of ours. It shares the folder. None: it has neither, so the project itself is the one.
pub fn applied(project: &Project, log: &mut dyn FnMut(&str)) -> Result<Option<Project>> {
    applied_from(project, &table(project)?, log)
}

/// The same with another table than the one in the folder: a version's own.
pub fn applied_from(project: &Project, rows: &[Value], log: &mut dyn FnMut(&str)) -> Result<Option<Project>> {
    let stretched = |clip: &Value| yes(clip, "stretchable");
    if rows.is_empty() && !project.tracks().iter().any(|track| list(track, "clips").iter().any(stretched)) {
        return Ok(None);
    }
    let mut variant = project.clone();
    for track in variant.tracks_mut() {
        for clip in track["clips"].as_array_mut().into_iter().flatten().filter(|clip| yes(clip, "stretchable")) {
            for key in ["plain", "free", "stretch"] {
                clip[key] = true.into();
            }
        }
    }
    for row in rows {
        let (name, tag, place) = (text(row, "track"), text(row, "tag"), get(row, "index"));
        if names::is_deleted(&variant, name) {
            continue;
        }
        let track = names::in_set(&variant, name);
        let at = track.and_then(|track| {
            let devices = list(&variant.tracks()[track], "devices");
            let at = devices.iter().position(|device| &device["index"] == place)?;
            (text(&devices[at], "tag") == tag).then_some((track, at))
        });
        let Some((track, at)) = at else {
            log(&format!("substitute left out: {name} has no {tag} at {place} any more"));
            continue;
        };
        let original = variant.tracks()[track]["devices"][at].clone();
        if !yes(&original, "on") {
            continue; // switched off, in the set or by an edit: so is what stands in for it
        }
        let made: std::result::Result<Vec<Value>, Bad> =
            (0..).zip(list(row, "with")).map(|(n, one)| device(&variant, &original, row, n, one)).collect();
        let mut stands = match made {
            Ok(stands) => stands,
            Err(Bad::Other(why)) => return Err(why),
            Err(Bad::Gone(file)) => {
                log(&format!("substitute left out: {name} has one for its {tag}, but {file} is not there"));
                continue;
            }
        };
        if list(&original, "knobs").iter().any(|row| get(row, "of").is_null()) {
            log(&format!(
                "{name}: the knobs turned on its {} are not those of what stands in for it",
                text(&original, "name")
            ));
        }
        if stands.is_empty() {
            stands.push(original);
            stands[0]["on"] = false.into();
        }
        if let Some(devices) = variant.tracks_mut()[track]["devices"].as_array_mut() {
            devices.splice(at..=at, stands);
        }
    }
    Ok(Some(variant))
}

/// The project with these edits made and then its stand-ins put in, so a line can name a device of Live's that has
/// one. A line that names a stand-in itself is made on the project with the stand-ins.
pub fn edited<L: AsRef<str>>(project: &Project, lines: &[L], log: &mut dyn FnMut(&str)) -> Result<Project> {
    match edits::apply(project, lines) {
        Ok(variant) => Ok(applied(&variant, log)?.unwrap_or(variant)),
        Err(_) => match applied(project, log)? {
            Some(stood_in) => edits::apply(&stood_in, lines),
            None => edits::apply(project, lines),
        },
    }
}
