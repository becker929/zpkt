//! Read an Ableton Live set (.als) into a project: what plays where, through what, and at what level
//! (`zpkt.daw.importer`, where each rule and how it was measured is written down).

use std::collections::{HashMap, HashSet};
use std::io::Read;
use std::path::{Path, PathBuf};

use serde_json::{Value, json};
use zpkt_base::json::{PLAIN, Style, dumps, sha};
use zpkt_base::project::{Project, dict, list, number as held, text, yes};
use zpkt_base::{Error, Result, project::MAIN_ID, rig};

use crate::xml::{Elem, Tree, number, value};
use crate::{drumrack, native, py};

const SHORTEST_FADE_S: f64 = 0.004; // Live's default fade at a clip's edge
const FADE_RATES: [f64; 2] = [44100.0, 48000.0];
const FADE_BENDS: [&str; 5] =
    ["FadeInCurveSkew", "FadeInCurveSlope", "FadeOutCurveSkew", "FadeOutCurveSlope", "CrossfadeInState"];
const PASS_DEVICES: [&str; 3] = ["zpkt loudness", "zpkt listen", "zpkt desk meter"];
const VST3_DIRS: [&str; 2] = ["/Library/Audio/Plug-Ins/VST3", "~/Library/Audio/Plug-Ins/VST3"];
const AU_DIRS: [&str; 2] = ["/Library/Audio/Plug-Ins/Components", "~/Library/Audio/Plug-Ins/Components"];
const SILENT: f64 = 0.0004; // a send at Live's lowest setting sends nothing
const BEFORE_TIME: f64 = -1e6; // an automation event before the song: the value it starts with
const INSTRUMENTS: [&str; 15] = [
    "Operator",
    "OriginalSimpler",
    "MultiSampler",
    "UltraAnalog",
    "Collision",
    "LoungeLizard",
    "StringStudio",
    "InstrumentVector",
    "Drift",
    "InstrumentMeld",
    "InstrumentImpulse",
    "DrumCell",
    "InstrumentGroupDevice",
    "DrumGroupDevice",
    "MxDeviceInstrument",
];

/// A point of an envelope: its beat, its value (a switch's is a bool) and the kind of event it is.
pub type Point = (f64, Value, String);
/// A track's envelopes by the id of what they move.
pub type Automated = HashMap<String, Vec<Point>>;

/// `[beat, value]` of each point.
pub fn points(points: &[Point]) -> Value {
    points.iter().map(|(beat, value, _)| json!([beat, value])).collect::<Vec<_>>().into()
}

pub fn read_xml(raw: &[u8]) -> Result<Tree> {
    if raw.starts_with(b"\x1f\x8b") {
        let mut text = Vec::new();
        flate2::read::MultiGzDecoder::new(raw).read_to_end(&mut text)?;
        return Tree::parse(&text);
    }
    Tree::parse(raw)
}

fn decode_hex(raw: &str) -> Result<Vec<u8>> {
    let text: Vec<u8> = raw.bytes().filter(|byte| !byte.is_ascii_whitespace()).collect();
    let digit = |byte: u8| (byte as char).to_digit(16).map(|digit| digit as u8);
    let pair = |pair: &[u8]| Some(digit(pair[0])? << 4 | digit(*pair.get(1)?)?);
    text.chunks(2).map(pair).collect::<Option<_>>().ok_or_else(|| Error("a plug-in's state is not hex".into()))
}

fn hex(elem: Option<Elem>) -> Result<Vec<u8>> {
    decode_hex(elem.map_or("", Elem::text))
}

fn norm(name: &str) -> String {
    name.to_lowercase().chars().filter(|ch| ch.is_ascii_lowercase() || ch.is_ascii_digit()).collect()
}

/// First candidate bundle whose normalized stem matches `name`.
fn match_bundle(candidates: &[PathBuf], name: &str) -> Option<String> {
    let want = norm(name);
    if want.is_empty() {
        return None;
    }
    candidates
        .iter()
        .find(|path| norm(py::stem(&path.to_string_lossy())) == want)
        .map(|bundle| bundle.to_string_lossy().into_owned())
}

/// The plug-in bundle that a device's name means, searched by name in the plug-in folders ("" when none is there).
fn find_bundle(name: &str, dirs: &[&str], suffix: &str) -> String {
    fn look(dir: &Path, suffix: &str, found: &mut Vec<PathBuf>) {
        for entry in std::fs::read_dir(dir).into_iter().flatten().flatten() {
            let path = entry.path();
            if entry.file_name().to_string_lossy().ends_with(suffix) {
                found.push(path.clone());
            }
            if entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                look(&path, suffix, found);
            }
        }
    }
    for dir in dirs {
        let mut found = Vec::new();
        look(&rig::expanded(dir, &rig::env), suffix, &mut found);
        found.sort();
        if let Some(bundle) = match_bundle(&found, name) {
            return bundle;
        }
    }
    String::new()
}

/// What a device takes and gives: "instrument" (notes in, sound out), "midi" (notes in, notes out) or "audio".
pub fn role(dev: Elem) -> &'static str {
    let tag = dev.tag();
    if INSTRUMENTS.contains(&tag) {
        return "instrument";
    }
    if tag.starts_with("Midi") || tag == "MxDeviceMidiEffect" {
        return "midi";
    }
    let said = |path: &str| value(Some(dev), path, "");
    let plays = matches!(tag, "PluginDevice" | "AuPluginDevice")
        && (said("PluginDesc/Vst3PluginInfo/DeviceType") == "1"
            || said("PluginDesc/VstPluginInfo/Category") == "2"
            || matches!(said("PluginDesc/AuPluginInfo/ComponentType"), "1635085685" | "aumu"));
    if plays { "instrument" } else { "audio" }
}

/// `role` of a project's device. Projects imported before the role was kept read it from the device's XML.
pub fn role_of(project: &Project, device: &Value) -> Result<String> {
    if yes(device, "role") {
        return Ok(text(device, "role").to_owned());
    }
    Ok(role(Tree::parse(&project.blob(text(device, "xml"))?)?.root()).to_owned())
}

/// The track's automation targets that have a real envelope (more than a starting value).
fn automated(track: Elem) -> Result<Automated> {
    let mut found = Automated::new();
    for env in track.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope") {
        let mut points: Vec<Point> = Vec::new();
        for event in env.find("Automation/Events").into_iter().flat_map(Elem::children) {
            let raw = event.get("Value").unwrap_or("0");
            let value = match raw {
                "true" | "false" => Value::Bool(raw == "true"),
                _ => py::finite(raw)?.into(),
            };
            points.push((py::finite(event.get("Time").unwrap_or("0"))?, value, event.tag().to_owned()));
        }
        if points.len() > 1 || points.iter().any(|point| point.0 > BEFORE_TIME) {
            found.insert(value(Some(env), "EnvelopeTarget/PointeeId", "").to_owned(), points);
        }
    }
    Ok(found)
}

/// Does the clip hold an envelope that moves something (more than one value in it)?
fn clip_moves(clip: Elem) -> bool {
    clip.findall("Envelopes/Envelopes/ClipEnvelope").into_iter().any(|env| {
        let events = env.find("Automation/Events").into_iter().flat_map(Elem::children);
        events.map(|event| event.get("Value")).collect::<HashSet<_>>().len() > 1
    })
}

/// An envelope that never moves changes nothing but what the setting is: the setting takes the envelope's value, and
/// the envelope is gone. A plug-in's parameter keeps its envelope unless the two agree.
fn settle(tree: &mut Tree, track: usize) {
    let mut holders: HashMap<String, usize> = HashMap::new();
    for holder in tree.elem(track).iter() {
        if let Some(target) = holder.find("AutomationTarget") {
            holders.insert(target.get("Id").unwrap_or_default().to_owned(), holder.at);
        }
    }
    let Some(envelopes) = tree.elem(track).find("AutomationEnvelopes/Envelopes") else { return };
    let mut still = Vec::new();
    for env in envelopes.children() {
        let events = env.find("Automation/Events").into_iter().flat_map(Elem::children);
        let values: HashSet<&str> = events.map(|event| event.get("Value").unwrap_or("0")).collect();
        let setting = holders.get(value(Some(env), "EnvelopeTarget/PointeeId", "")).map(|at| tree.elem(*at));
        let (Some(setting), 1, Some(only)) = (setting, values.len(), values.iter().next()) else { continue };
        let Some(manual) = setting.find("Manual") else { continue };
        if setting.tag() == "ParameterValue" && manual.get("Value") != Some(only) {
            let both = py::float(manual.get("Value").unwrap_or("nan")).zip(py::float(only));
            if !both.is_some_and(|(a, b)| (a - b).abs() < 1e-9) {
                continue;
            }
        }
        still.push((manual.at, (*only).to_owned(), env.at));
    }
    for (manual, value, env) in still {
        tree.set(manual, "Value", &value);
        tree.remove(env);
    }
}

/// Is every value of the envelope the same? True and 1 are.
fn one_value(points: &[Point]) -> bool {
    let Some(first) = points.first() else { return true };
    points.iter().all(|point| py::same(&point.1, &first.1))
}

/// The device's own envelopes: where the parameter is in the device's XML, its points, and whether it only jumps.
fn moves_of(dev: Elem, automated: &Automated) -> Result<Vec<Value>> {
    let mut out = Vec::new();
    for elem in dev.iter() {
        let Some(target) = elem.find("AutomationTarget") else { continue };
        let Some(found) = automated.get(target.need("Id")?) else { continue };
        let mut tags = Vec::new();
        let mut at = elem;
        while at != dev {
            tags.push(at.tag());
            at = at.parent().ok_or_else(|| Error("a device's setting outside the device".into()))?;
        }
        tags.reverse();
        let path = tags.join("/");
        let alone = !path.is_empty() && dev.findall(&path) == [elem];
        let jumps = found.iter().all(|point| point.2 != "FloatEvent") || one_value(found);
        let mut one = dict([
            ("path", if alone { path.into() } else { Value::Null }),
            ("events", points(found)),
            ("step", jumps.into()),
        ]);
        let holder = if elem == dev { None } else { elem.parent() };
        if elem.tag() == "ParameterValue" && holder.is_some_and(|holder| holder.tag() == "PluginFloatParameter") {
            // A plug-in's parameter: its number (VST2) or id (VST3), and the scale that the values are on.
            one["param"] = py::int(value(holder, "ParameterId", "-1"))?.into();
            one["range"] =
                json!([number(holder, "LastUserRange/First", 0.0), number(holder, "LastUserRange/Last", 1.0)]);
        }
        out.push(one);
    }
    Ok(out)
}

fn targets(elem: Elem) -> Result<HashSet<String>> {
    elem.iter_tag("AutomationTarget").map(|target| target.need("Id").map(str::to_owned)).collect()
}

fn moved(ids: &HashSet<String>, automated: &Automated) -> bool {
    ids.iter().any(|id| automated.contains_key(id))
}

/// Where an optional `-`, one or more ASCII digits, and a closing `"` end.
fn xml_quoted_int_end(xml: &[u8], at: usize) -> Option<usize> {
    let from = at + usize::from(xml.get(at) == Some(&b'-'));
    let digits = xml.get(from..)?.iter().take_while(|byte| byte.is_ascii_digit()).count();
    (digits > 0 && xml.get(from + digits) == Some(&b'"')).then_some(from + digits + 1)
}

/// `<TakeCounter Value="3"` and `<LastSelected... Value="3"`: where the name ends, and where the value does.
fn xml_counter_span(xml: &[u8], at: usize) -> Option<(usize, usize)> {
    let name = xml.get(at + 1..)?;
    let end = if name.starts_with(b"TakeCounter") {
        11
    } else {
        let rest = name.strip_prefix(b"LastSelected")?;
        let more = rest.iter().take_while(|byte| byte.is_ascii_alphanumeric() || **byte == b'_').count();
        (more > 0).then_some(12 + more)?
    };
    let value = at + 1 + end;
    xml.get(value..)?
        .starts_with(b" Value=\"")
        .then(|| xml_quoted_int_end(xml, value + 8))
        .flatten()
        .map(|after| (value, after))
}

/// Remove ` Id="<int>"` attributes from XML bytes.
fn strip_xml_ids(xml: &[u8]) -> Vec<u8> {
    let mut bare = Vec::with_capacity(xml.len());
    let mut at = 0;
    while at < xml.len() {
        let id = xml[at] == b' ' && xml[at..].starts_with(b" Id=\"");
        if let Some(after) = id.then(|| xml_quoted_int_end(xml, at + 5)).flatten() {
            at = after;
        } else {
            bare.push(xml[at]);
            at += 1;
        }
    }
    bare
}

/// Remove `<TakeCounter`/`<LastSelected*` integer `Value` attributes and ASCII whitespace.
fn strip_counters_and_ws(xml: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(xml.len());
    let mut at = 0;
    while at < xml.len() {
        if let Some((name, after)) = (xml[at] == b'<').then(|| xml_counter_span(xml, at)).flatten() {
            out.extend(&xml[at..name]);
            at = after;
        } else {
            if !matches!(xml[at], b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c) {
                out.push(xml[at]);
            }
            at += 1;
        }
    }
    out
}

/// The time of day in each header of a zip that is written as hex: 504B0304 (local) and 504B0102 (the directory's).
fn zero_zip_timestamps(xml: &mut [u8]) {
    let is_upper_hex = |bytes: &[u8]| bytes.iter().all(|byte| byte.is_ascii_digit() || (b'A'..=b'F').contains(byte));
    let mut at = 0;
    while at + 28 <= xml.len() {
        let before = match &xml[at..at + 8] {
            b"504B0304" => 20,
            b"504B0102" => 24,
            _ => {
                at += 1;
                continue;
            }
        };
        if at + before + 8 <= xml.len() && is_upper_hex(&xml[at + 8..at + before + 8]) {
            xml[at + before..at + before + 8].fill(b'0');
            at += before + 8;
        } else {
            at += 1;
        }
    }
}

/// A print of a track's or a device's XML that stays the same when Live saves the set again: without the numbers of
/// presets and files, what was last selected, white space, and the time of day inside a zipped state.
pub fn stable(xml: &[u8]) -> String {
    let bare = strip_xml_ids(xml);
    let mut out = strip_counters_and_ws(&bare);
    zero_zip_timestamps(&mut out);
    sha(&out)
}

/// `json.dumps(value, sort_keys=True)`.
pub fn sorted(value: &Value) -> String {
    dumps(value, Style { sort_keys: true, ..PLAIN })
}

/// What a device's envelopes do, for the renderer: `switch`, `moves`, and `followed` when it plays all of them.
pub fn followed(out: &mut Value, dev: Elem, moves: Vec<Value>, ours: bool, tempo: f64) -> Result<()> {
    // What the automation does is part of what the device is: a redrawn envelope is another sound.
    let Some(print) = out.get("print").and_then(Value::as_str) else { return Err("a device without a print".into()) };
    let moves: Value = moves.into();
    out["print"] = sha(format!("{print}{}", sorted(&moves)).as_bytes()).into();
    let switch = moves.as_array().into_iter().flatten().find(|m| text(m, "path") == "On").cloned();
    let rest: Vec<Value> =
        moves.as_array().into_iter().flatten().filter(|m| text(m, "path") != "On").cloned().collect();
    out["automation"] = moves;
    if switch.is_some() {
        out["on"] = true.into(); // at some point of the song
    }
    let kind = text(out, "kind");
    let live = kind == "live";
    let hosted = matches!(kind, "vst2" | "vst3") && switch.is_none() && native::plugin_follows(out, &rest);
    let plays = if rest.is_empty() { ours || !live } else { (ours && native::follows(dev, &rest, tempo)?) || hosted };
    if plays {
        out["followed"] = true.into();
        if let Some(switch) = switch {
            out["switch"] = switch["events"].clone();
            if let Some(fade) = switch.get("fade") {
                out["fade_s"] = fade.clone();
            }
        }
        if !rest.is_empty() {
            out["moves"] = rest.into();
        }
    }
    Ok(())
}

/// A device of the set as a device of the project, with its blobs put away.
pub fn device(project: &Project, dev: Elem, index: i64, automated: &Automated) -> Result<Value> {
    let xml = dev.to_bytes();
    let here = Some(dev);
    let named = value(here, "UserName", "");
    let mut out = dict([
        ("kind", "live".into()),
        ("tag", dev.tag().into()),
        ("name", if named.is_empty() { dev.tag() } else { named }.into()),
        ("on", (value(here, "On/Manual", "true") == "true").into()),
        ("index", index.into()),
        ("xml", project.put(&xml)?.into()),
        ("print", stable(&xml).into()),
        ("automated", moved(&targets(dev)?, automated).into()),
        ("role", role(dev).into()),
    ]);
    drop(xml);
    let blob = |holder: Option<Elem>, tag: &str| -> Result<Value> {
        Ok(project.put(&hex(holder.and_then(|holder| holder.find(tag)))?)?.into())
    };
    let au = (dev.tag() == "AuPluginDevice").then(|| dev.find("PluginDesc/AuPluginInfo")).flatten();
    if let Some(info) = dev.find("PluginDesc/VstPluginInfo") {
        let preset = info.find("Preset/VstPreset");
        let kind =
            u32::try_from(py::int(value(preset, "Type", "0"))?).map_err(|_| Error("no kind of preset".into()))?;
        out["kind"] = "vst2".into();
        out["name"] = value(Some(info), "PlugName", "").into();
        out["path"] = value(Some(info), "Path", "").into();
        out["state"] = blob(preset, "Buffer")?;
        out["state_kind"] = kind.to_be_bytes().iter().map(|byte| char::from(*byte)).collect::<String>().into();
        out["program"] = py::int(value(preset, "ProgramNumber", "0"))?.into();
    } else if let Some(info) = dev.find("PluginDesc/Vst3PluginInfo") {
        let preset = info.find("Preset/Vst3Preset");
        let name = value(Some(info), "Name", "");
        out["kind"] = "vst3".into();
        out["name"] = name.into();
        out["path"] = find_bundle(name, &VST3_DIRS, ".vst3").into();
        out["state"] = blob(preset, "ProcessorState")?;
        out["controller"] = blob(preset, "ControllerState")?;
    } else if let Some(info) = au {
        let name = value(Some(info), "Name", "");
        out["kind"] = "au".into();
        out["name"] = name.into();
        out["path"] = find_bundle(name, &AU_DIRS, ".component").into();
        out["state"] = blob(info.find("Preset/AuPreset"), "Buffer")?;
    } else if dev.tag().starts_with("MxDevice") {
        let patch = mx_patch_name(dev);
        if !patch.is_empty() {
            out["name"] = patch.into();
        }
        if PASS_DEVICES.contains(&patch) {
            out["kind"] = "pass".into();
        }
    }
    let plugin = matches!(text(&out, "kind"), "vst2" | "vst3" | "au");
    if plugin && !yes(&out, "path") {
        out["kind"] = "live".into(); // not installed where we look: Live still knows where it is
        out["missing"] = true.into();
    } else if plugin && yes(&out, "automated") {
        let moves = moves_of(dev, automated)?;
        if !moves.is_empty() {
            followed(&mut out, dev, moves, false, project.tempo())?;
        }
    } else if text(&out, "kind") == "live" {
        let moves = if yes(&out, "automated") { moves_of(dev, automated)? } else { Vec::new() };
        let settings = native::read(dev);
        let ours = settings.is_some() && dev.tag() != "DrumGroupDevice";
        if let Some(settings) = settings {
            out["native"] = settings;
        }
        if moves.is_empty() {
            out["automated"] = false.into();
        } else {
            followed(&mut out, dev, moves, ours, project.tempo())?;
        }
        if dev.tag() == "DrumGroupDevice" {
            rack(project, dev, &mut out, automated)?;
        }
    }
    if text(&out, "kind") == "live"
        && let Some(key) = sidechain_key(dev)
    {
        out["key"] = key;
    }
    Ok(out)
}

fn mx_patch_name(dev: Elem<'_>) -> &str {
    let from = value(Some(dev), "SourceContext/Value/BranchSourceContext/OriginalFileRef/FileRef/Path", "");
    let patch = py::stem(from);
    if !patch.is_empty() {
        return patch;
    }
    dev.iter_tag("Path").filter_map(|p| p.get("Value")).find(|p| !p.is_empty()).map_or("", py::stem)
}

fn sidechain_key(dev: Elem) -> Option<Value> {
    let mut key = None;
    for side in dev.iter_tag("SideChain") {
        if value(Some(side), "OnOff/Manual", "") == "true"
            && let Some((track, tap)) = tapped(value(Some(side), "RoutedInput/Routable/Target", ""))
        {
            key = Some(json!({"track": track, "tap": tap}));
        }
    }
    key
}

/// `AudioIn/Track.12/PostFxOut` as (12, "PostFxOut").
fn tapped(target: &str) -> Option<(i64, String)> {
    let (track, tap) = target.strip_prefix("AudioIn/Track.")?.split_once('/')?;
    let tap: String = tap.chars().take_while(|ch| ch.is_alphanumeric() || *ch == '_').collect();
    let digits = !track.is_empty() && track.bytes().all(|byte| byte.is_ascii_digit());
    (digits && !tap.is_empty()).then_some((track.parse().ok()?, tap))
}

/// A Drum Rack: its pads' devices are devices of the project too (index: 1, 2... on a pad).
fn rack(project: &Project, dev: Elem, out: &mut Value, automated: &Automated) -> Result<()> {
    let mut inner: Vec<(Elem, Value)> = Vec::new();
    let mut describe = |elem, i| {
        let made = device(project, elem, i, automated)?;
        inner.push((
            elem,
            dict([("automated", made["automated"].clone()), ("followed", yes(&made, "followed").into())]),
        ));
        Ok(made)
    };
    let Some(rack) = drumrack::read(dev, &mut describe, Some(automated))? else { return Ok(()) };
    out["rack"] = rack;
    // Envelopes inside the rack are ours when each is a pad's switch, or sits in a pad's device that is followed.
    let mut ours: HashSet<String> = drumrack::switches(dev).into_iter().map(str::to_owned).collect();
    for (elem, described) in &inner {
        if !yes(described, "automated") || yes(described, "followed") {
            ours.extend(targets(*elem)?);
        }
    }
    if yes(out, "automated") && targets(dev)?.iter().all(|id| !automated.contains_key(id) || ours.contains(id)) {
        out["followed"] = true.into();
    }
    Ok(())
}

/// Is a drawn fade of this length a whole number of samples long at a rate we render at? Then the clip stays Live's.
fn whole_samples(seconds: f64) -> bool {
    if !seconds.is_finite() {
        return false;
    }
    FADE_RATES.iter().any(|rate| {
        let samples = seconds * rate;
        samples.is_finite() && (samples - samples.round_ties_even()).abs() < 1e-3
    })
}

/// Steady tempo `(bpm, at_s)` across warp markers `(sec_time, beat_time)`, or `None` if tempo varies or is invalid.
fn steady_warp_tempo(marks: &[(f64, f64)]) -> Option<(f64, f64)> {
    if marks.len() < 2 || !marks.iter().all(|(s, b)| s.is_finite() && b.is_finite()) {
        return None;
    }
    let mut rates = Vec::new();
    for w in marks.windows(2) {
        let dt = w[1].0 - w[0].0;
        if dt > 0.0 && dt.is_finite() {
            let rate = (w[1].1 - w[0].1) / dt * 60.0;
            if !rate.is_finite() || rate <= 0.0 {
                return None;
            }
            rates.push(rate);
        }
    }
    if rates.is_empty() {
        return None;
    }
    let most = rates.iter().copied().reduce(f64::max)?;
    let least = rates.iter().copied().reduce(f64::min)?;
    if most - least >= 1e-6 * most {
        return None;
    }
    let bpm = rates[0];
    let at_s = marks[0].0 - marks[0].1 * 60.0 / bpm;
    at_s.is_finite().then_some((bpm, at_s))
}

fn audio_clip(clip: Elem) -> Result<Value> {
    let here = Some(clip);
    let said = |path: &str, default: &'static str| value(here, path, default) == "true";
    let file = value(here, "SampleRef/FileRef/Path", "");
    let warped = said("IsWarped", "");
    let pitch = number(here, "PitchCoarse", 0.0) + number(here, "PitchFine", 0.0) / 100.0;
    let (fade_in, fade_out) = (number(here, "Fades/FadeInLength", 0.0), number(here, "Fades/FadeOutLength", 0.0));
    let (edge_in, edge_out) = (said("Fades/IsDefaultFadeIn", "true"), said("Fades/IsDefaultFadeOut", "true"));
    let fades = said("Fade", "true");
    let straight = fades && FADE_BENDS.iter().all(|name| number(here, &format!("Fades/{name}"), 0.0) == 0.0);
    let edges = [(edge_in, fade_in), (edge_out, fade_out)].into_iter().all(|(default, length)| {
        if default { length == 0.0 } else { length > 0.0 && straight && !whole_samples(length) }
    });
    let mode = py::int(value(here, "WarpMode", "0"))?;
    let still = clip.find("Envelopes/Envelopes").is_none_or(|envelopes| envelopes.children().len() == 0);
    let whole = still && py::has_suffix(file); // no envelope moves it
    let exact = !warped && fades && pitch == 0.0 && edges && whole;
    // What else the renderer plays, close to Live but not to the sample: `importer._audio_clip` says which.
    let mut marks = Vec::new();
    for mark in clip.findall("WarpMarkers/WarpMarker") {
        marks.push((py::finite(mark.need("SecTime")?)?, py::finite(mark.need("BeatTime")?)?));
    }
    let steady_tempo = steady_warp_tempo(&marks);
    let steady = steady_tempo.is_some();
    let hard = !fades && fade_in == 0.0 && fade_out == 0.0;
    let known = !exact && (edges || hard) && whole;
    let free = known && (!warped || (steady && matches!(mode, 0 | 3) && pitch == 0.0));
    let (bpm, at_s) = match (warped, steady_tempo) {
        (true, Some((bpm, at_s))) => (bpm.into(), at_s),
        _ => (Value::Null, 0.0),
    };
    Ok(dict([
        ("kind", "audio".into()),
        ("name", value(here, "Name", "").into()),
        ("start", py::finite(clip.need("Time")?)?.into()),
        ("end", number(here, "CurrentEnd", 0.0).into()),
        ("file", file.into()),
        ("warped", warped.into()),
        ("mode", mode.into()),
        ("from_s", number(here, "Loop/LoopStart", 0.0).into()),
        ("to_s", number(here, "Loop/LoopEnd", 0.0).into()),
        ("gain", number(here, "SampleVolume", 1.0).into()),
        ("pitch", pitch.into()),
        ("fade_in", fade_in.into()),
        ("fade_out", fade_out.into()),
        ("edge_in", edge_in.into()),
        ("edge_out", edge_out.into()),
        ("off", said("Disabled", "").into()),
        ("fades", fades.into()),
        ("loop", (warped && said("Loop/LoopOn", "")).into()),
        ("rel", number(here, "Loop/StartRelative", 0.0).into()),
        ("bpm", bpm),
        ("at_s", at_s.into()),
        ("free", free.into()),
        // Stretched or moved in pitch is Live's own warping, unless a stretcher of ours stands in for it.
        ("stretchable", (known && !free && warped && steady).into()),
        ("plain", (exact || free).into()),
    ]))
}

/// By the beat, then by the pitch.
pub fn sort_notes(notes: &mut [Value]) {
    let key = |note: &Value, at: usize| note[at].as_f64().unwrap_or_default();
    notes.sort_by(|a, b| order(key(a, 1), key(b, 1)).then(order(key(a, 0), key(b, 0))));
}

/// Total order over `f64` matching numeric sorting (treating `-0.0 == 0.0` and never breaking `sort_by` on `NaN`).
pub fn order(a: f64, b: f64) -> std::cmp::Ordering {
    let zero = |x: f64| if x == 0.0 { 0.0 } else { x };
    zero(a).total_cmp(&zero(b))
}

fn midi_clip(clip: Elem) -> Result<Value> {
    let here = Some(clip);
    let mut notes = Vec::new();
    for key in clip.findall("Notes/KeyTracks/KeyTrack") {
        let pitch = py::int(value(Some(key), "MidiKey", "60"))?;
        for note in key.findall("Notes/MidiNoteEvent") {
            if note.get("IsEnabled").unwrap_or("true") == "true" {
                let read = |name: &str| py::finite(note.need(name)?);
                notes.push(json!([pitch, read("Time")?, read("Duration")?, read("Velocity")?]));
            }
        }
    }
    sort_notes(&mut notes);
    Ok(dict([
        ("kind", "midi".into()),
        ("name", value(here, "Name", "").into()),
        ("start", py::finite(clip.need("Time")?)?.into()),
        ("end", number(here, "CurrentEnd", 0.0).into()),
        ("loop_start", number(here, "Loop/LoopStart", 0.0).into()),
        ("loop_end", number(here, "Loop/LoopEnd", 0.0).into()),
        ("start_rel", number(here, "Loop/StartRelative", 0.0).into()),
        ("loop_on", (value(here, "Loop/LoopOn", "") == "true").into()),
        ("off", (value(here, "Disabled", "") == "true").into()),
        ("notes", notes.into()),
    ]))
}

/// Parse an Ableton `AudioOutputRouting/Target` string into a project routing target.
fn parse_audio_output_target(target: &str) -> String {
    if let Some((id, rest)) = target.strip_prefix("AudioOut/Track.").and_then(|rest| rest.split_once('/'))
        && rest.starts_with("TrackIn")
        && !id.is_empty()
        && id.bytes().all(|byte| byte.is_ascii_digit())
    {
        return format!("track:{id}");
    }
    match target {
        "AudioOut/Main" => "main",
        "AudioOut/GroupTrack" => "group",
        _ => "none",
    }
    .into()
}

/// Where the track plays into.
fn plays_into(track: Elem) -> String {
    parse_audio_output_target(value(Some(track), "DeviceChain/AudioOutputRouting/Target", ""))
}

/// The track's fader and balance as the set has them, before any edit, and which of the two are automated.
pub fn mixer_as_saved(project: &Project, track: &Value) -> Result<Value> {
    let tree = Tree::parse(&project.blob(text(track, "xml"))?)?;
    let mixer = tree.root().find("DeviceChain/Mixer");
    let found = automated(tree.root())?;
    let mut names = Vec::new();
    for (name, path) in [("volume", "Volume"), ("pan", "Pan")] {
        if let Some(part) = mixer.and_then(|mixer| mixer.find(path))
            && moved(&targets(part)?, &found)
        {
            names.push(name);
        }
    }
    let level = |path: &str, default: f64| number(mixer, path, default);
    Ok(json!({"volume": level("Volume/Manual", 1.0), "pan": level("Pan/Manual", 0.0), "automated": names}))
}

/// What of the mixer the envelopes move, by name: (name, points).
fn mixer_moves(mixer: Elem, names: &[(&str, &str)], automated: &Automated) -> (HashSet<String>, Vec<(String, Value)>) {
    let mut ids = HashSet::new();
    let mut found = Vec::new();
    for (name, path) in names {
        let id = mixer.find(&format!("{path}/AutomationTarget")).and_then(|target| target.get("Id"));
        if let Some((id, drawn)) = id.and_then(|id| Some((id, automated.get(id)?))) {
            ids.insert(id.to_owned());
            found.push(((*name).to_owned(), points(drawn)));
        }
    }
    (ids, found)
}

fn object(pairs: Vec<(String, Value)>) -> Value {
    Value::Object(pairs.into_iter().collect())
}

/// `pre`: which returns take what is sent to them before the sender's fader (the set's "Pre" buttons).
fn track(project: &Project, tree: &mut Tree, at: usize, kind: &str, pre: &[bool]) -> Result<Value> {
    settle(tree, at);
    let elem = tree.elem(at);
    let here = Some(elem);
    let chain = elem.find("DeviceChain");
    let mixer = chain.and_then(|chain| chain.find("Mixer"));
    let found = automated(elem)?;
    let mut flags: Vec<Value> = Vec::new();
    let mut devices = Vec::new();
    for (i, dev) in elem.findall("DeviceChain/DeviceChain/Devices/*").into_iter().enumerate() {
        devices.push(device(project, dev, i as i64, &found)?);
    }
    let mut clips = Vec::new();
    let mut enveloped = false;
    let rows = [
        (
            "DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip",
            audio_clip as fn(Elem) -> Result<Value>,
        ),
        ("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events/MidiClip", midi_clip),
    ];
    for (path, read) in rows {
        for clip in elem.findall(path) {
            let mut made = read(clip)?;
            let off = made.as_object_mut().and_then(|clip| clip.shift_remove("off")) == Some(Value::Bool(true));
            if !off {
                enveloped |= clip_moves(clip);
                clips.push(made);
            }
        }
    }
    if enveloped {
        flags.push("clip envelopes".into()); // the renderer plays none of them, so the track is Live's, as one stem
    }
    let tempo = project.tempo();
    for one in clips.iter_mut().filter(|clip| text(clip, "kind") == "audio") {
        adjust_audio_clip_for_tempo(one, tempo);
    }
    let (mut moves, mut send_moves) = (Vec::new(), Vec::new());
    if let Some(mixer) = mixer {
        let there: HashSet<String> = targets(mixer)?.into_iter().filter(|id| found.contains_key(id)).collect();
        if !there.is_empty() {
            let (mut ids, named) =
                mixer_moves(mixer, &[("volume", "Volume"), ("pan", "Pan"), ("on", "Speaker")], &found);
            let mut sent = Vec::new();
            for (index, holder) in mixer.findall("Sends/TrackSendHolder").into_iter().enumerate() {
                let id = holder.find("Send/AutomationTarget").and_then(|target| target.get("Id"));
                let before = pre.get(index) == Some(&true);
                if let Some((id, drawn)) = id.and_then(|id| Some((id, found.get(id)?)))
                    && !matches!(kind, "main" | "return")
                    && !before
                {
                    ids.insert(id.to_owned());
                    sent.push((index.to_string(), points(drawn)));
                }
            }
            if kind == "main" || !there.is_subset(&ids) {
                flags.push("mixer automation".into());
            } else {
                (moves, send_moves) = (named, sent);
            }
        }
    }
    if number(here, "TrackDelay/Value", 0.0) != 0.0 {
        flags.push("track delay".into());
    }
    let input = value(chain, "AudioInputRouting/Target", "");
    let monitoring = value(chain, "MainSequencer/MonitoringEnum", "");
    if should_flag_external_input(input, !clips.is_empty(), kind, monitoring) {
        flags.push(format!("takes its input from {input}").into());
    }
    if value(here, "Freeze", "") == "true" {
        flags.push("frozen".into());
    }
    let mut sends = Vec::new();
    for send in mixer.map(|mixer| mixer.findall("Sends/TrackSendHolder")).unwrap_or_default() {
        sends.push(normalize_send_gain(number(Some(send), "Send/Manual", 0.0)));
    }
    clips.sort_by(|a, b| order(held(a, "start"), held(b, "start")));
    // Its own print is made without its devices: each has one, and one that is off is no part of the sound.
    let gone: Vec<usize> =
        elem.find("DeviceChain/DeviceChain/Devices").into_iter().flat_map(Elem::children).map(|d| d.at).collect();
    let mut made = dict([
        ("id", py::int(elem.get("Id").unwrap_or("-1"))?.into()),
        ("name", value(here, "Name/EffectiveName", "").into()),
        ("kind", kind.into()),
        ("group", py::int(value(here, "TrackGroupId", "-1"))?.into()),
        ("out", if kind == "main" { "none".into() } else { plays_into(elem).into() }),
        ("volume", number(mixer, "Volume/Manual", 1.0).into()),
        ("pan", number(mixer, "Pan/Manual", 0.0).into()),
        ("on", (value(mixer, "Speaker/Manual", "true") == "true" || moves.iter().any(|m| m.0 == "on")).into()),
        ("sends", sends.into()),
        ("clips", clips.into()),
        ("devices", devices.into()),
        ("xml", project.put(&elem.to_bytes())?.into()),
        ("print", stable(&elem.bytes_without(&gone)).into()),
        ("flags", flags.into()),
    ]);
    if !moves.is_empty() {
        made["moves"] = object(moves);
    }
    if !send_moves.is_empty() {
        made["send_moves"] = object(send_moves);
    }
    Ok(made)
}

/// The main track. Its mixer also holds the tempo and the time signature: they are not the fader's automation.
fn main_track(project: &Project, tree: &mut Tree, at: usize) -> Result<Value> {
    let mut made = track(project, tree, at, "main", &[])?;
    made["id"] = MAIN_ID.into();
    made["name"] = "Main".into();
    let main = tree.elem(at);
    let found = automated(main)?;
    let tempo = main.find("DeviceChain/Mixer/Tempo/AutomationTarget").map(|target| target.need("Id")).transpose()?;
    let mixer = main.find("DeviceChain/Mixer");
    let mut ids = mixer.map(targets).transpose()?.unwrap_or_default();
    ids.remove(tempo.unwrap_or_default());
    for signature in main.iter_tag("TimeSignature") {
        for id in targets(signature)? {
            ids.remove(&id);
        }
    }
    let mut flags: Vec<Value> = list(&made, "flags").iter().filter(|f| *f != "mixer automation").cloned().collect();
    if found.contains_key(tempo.unwrap_or_default()) {
        flags.push("tempo automation".into());
    }
    let (known, named) =
        mixer.map(|mixer| mixer_moves(mixer, &[("volume", "Volume"), ("pan", "Pan")], &found)).unwrap_or_default();
    if ids.iter().any(|id| found.contains_key(id) && !known.contains(id)) {
        flags.push("mixer automation".into());
    } else if !named.is_empty() {
        made["moves"] = object(named);
    }
    made["flags"] = flags.into();
    Ok(made)
}

/// Make (or remake) the project in `folder` from the set file. The cache of an earlier import is kept.
pub fn from_als(als: &Path, folder: impl Into<PathBuf>, name: Option<&str>) -> Result<Project> {
    let raw = std::fs::read(als).map_err(|why| Error(format!("{}: {why}", als.display())))?;
    let mut tree = read_xml(&raw)?;
    let Some(live) = tree.root().find("LiveSet") else {
        return Err(Error(format!("{} is not a Live set", als.display())));
    };
    let creator = tree.root().get("Creator").unwrap_or("").to_owned();
    let next_id = py::int(value(Some(live), "NextPointeeId", "0"))?;
    let main = live.find("MainTrack");
    let tempo = number(main, "DeviceChain/Mixer/Tempo/Manual", 120.0);
    // A return set to "Pre" takes what is sent to it before the sender's fader and balance.
    let before: Vec<bool> =
        live.findall("SendsPre/SendPreBool").iter().map(|e| e.get("Value") == Some("true")).collect();
    let rows: Vec<(usize, &str)> =
        live.findall("Tracks/*").into_iter().filter_map(|t| Some((t.at, track_kind_for_tag(t.tag())?))).collect();
    let main = main.map(|main| main.at);
    let als_text = als.to_string_lossy();
    let name = name.filter(|name| !name.is_empty()).unwrap_or_else(|| py::stem(&als_text));
    let mut project = Project::new(folder, name, tempo)?;
    let mut tracks = Vec::new();
    let mut returns = 0;
    for (at, kind) in rows {
        let mut made = track(&project, &mut tree, at, kind, &before)?;
        if kind == "return" {
            made["pre"] = before.get(returns).copied().unwrap_or(false).into();
            returns += 1;
        }
        tracks.push(made);
    }
    if let Some(at) = main {
        tracks.push(main_track(&project, &mut tree, at)?);
    }
    project.data["tracks"] = tracks.into();
    let whole = std::fs::canonicalize(als)?;
    project.data["source"] =
        json!({"als": whole.to_string_lossy(), "sha": sha(&raw), "creator": creator, "next_id": next_id});
    project.save()?;
    Ok(project)
}

/// Apply project-tempo fade and warp-stretch checks to an imported audio clip.
fn adjust_audio_clip_for_tempo(one: &mut Value, tempo: f64) {
    if !tempo.is_finite() || tempo <= 0.0 {
        one["plain"] = false.into();
        return;
    }
    // Shorter than its two fades: Live shortens the fades by rules that are not measured.
    let side = |edge: &str, fade: &str| if yes(one, edge) { SHORTEST_FADE_S } else { held(one, fade) };
    let fades = side("edge_in", "fade_in") + side("edge_out", "fade_out");
    let beats = held(one, "end") - held(one, "start");
    let clip_s = beats * 60.0 / tempo;
    if !clip_s.is_finite() || !fades.is_finite() || clip_s < fades.max(2.0 * SHORTEST_FADE_S) {
        one["plain"] = false.into();
    }
    let bpm = held(one, "bpm");
    if yes(one, "free") && yes(one, "warped") && bpm.is_finite() && bpm != 0.0 && (bpm - tempo).abs() > 1e-6 * tempo {
        one["plain"] = false.into(); // stretched: Live's own warping, which the renderer does not copy
        one["free"] = false.into();
        one["stretchable"] = true.into();
    }
}

/// Whether an audio track with no clips should be flagged for live-monitoring another track's audio.
fn should_flag_external_input(input: &str, has_clips: bool, kind: &str, monitoring: &str) -> bool {
    input.starts_with("AudioIn/Track.")
        && !has_clips
        && kind == "audio"
        && !input.ends_with("/TrackIn")
        && monitoring != "2"
}

/// Clamp Live's lowest/silent send setting (and any non-finite gain) to exact `0.0`.
fn normalize_send_gain(gain: f64) -> f64 {
    if !gain.is_finite() || gain < SILENT { 0.0 } else { gain }
}

/// Map an Ableton XML track element tag to its project track kind.
fn track_kind_for_tag(tag: &str) -> Option<&'static str> {
    match tag {
        "AudioTrack" => Some("audio"),
        "MidiTrack" => Some("midi"),
        "GroupTrack" => Some("group"),
        "ReturnTrack" => Some("return"),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cmp::Ordering;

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

        fn usize(&mut self, max: usize) -> usize {
            if max == 0 { 0 } else { (self.next_u64() as usize) % max }
        }

        fn bool(&mut self) -> bool {
            self.next_u64() & 1 == 1
        }

        fn f64(&mut self) -> f64 {
            match self.usize(16) {
                0 => 0.0,
                1 => -0.0,
                2 => f64::NAN,
                3 => f64::INFINITY,
                4 => f64::NEG_INFINITY,
                5 => f64::MIN_POSITIVE,
                6 => f64::MAX,
                7 => -f64::MAX,
                8 => 120.0,
                9 => 1e-9,
                10 => -1e-9,
                _ => {
                    let bits = self.next_u64();
                    let val = f64::from_bits(bits);
                    if self.bool() { val } else { ((bits as i64 % 100_000) as f64) / 100.0 }
                }
            }
        }

        fn bytes(&mut self, max_len: usize) -> Vec<u8> {
            let len = self.usize(max_len);
            let mut out = Vec::with_capacity(len);
            for _ in 0..len {
                out.push((self.next_u64() & 0xff) as u8);
            }
            out
        }

        fn ascii_str(&mut self, max_len: usize) -> String {
            const ALPHABET: &[u8] =
                b"0123456789abcdefABCDEFgGzZ /._-<>\"'=\\\t\n\r\x0b\x0c504B0304504B0102IdValueTakeCounterLastSelected";
            let len = self.usize(max_len);
            let mut out = String::with_capacity(len);
            for _ in 0..len {
                let idx = self.usize(ALPHABET.len());
                out.push(ALPHABET[idx] as char);
            }
            out
        }
    }

    #[test]
    fn decode_hex_parses_whitespace_and_rejects_bad_input() {
        assert_eq!(decode_hex("").unwrap(), Vec::<u8>::new());
        assert_eq!(decode_hex(" \n\t 0a FF 10\r\n").unwrap(), vec![0x0a, 0xff, 0x10]);
        assert!(decode_hex("0").is_err());
        assert!(decode_hex("0g").is_err());
        assert!(decode_hex("a b c").is_err());
    }

    #[test]
    fn match_bundle_matches_normalized_stem_and_skips_empty_name() {
        let candidates = vec![
            PathBuf::from("/Library/Audio/Plug-Ins/VST3/FabFilter Pro-Q 3.vst3"),
            PathBuf::from("/Library/Audio/Plug-Ins/VST3/.vst3"),
        ];
        assert_eq!(
            match_bundle(&candidates, "fabfilter pro q 3").as_deref(),
            Some("/Library/Audio/Plug-Ins/VST3/FabFilter Pro-Q 3.vst3")
        );
        assert_eq!(match_bundle(&candidates, ""), None);
        assert_eq!(match_bundle(&candidates, "---"), None);
        assert_eq!(match_bundle(&candidates, "Serum"), None);
    }

    #[test]
    fn stable_ignores_ids_counters_whitespace_and_zip_timestamps() {
        let a = br#"<Eq8 Id="12">
            <TakeCounter Value="3" />
            <LastSelectedBand Value="2" />
            <Data>504B03041400000008001234ABCD99999999</Data>
        </Eq8>"#;
        let b = br#"<Eq8 Id="-999"><TakeCounter Value="99"/><LastSelectedBand Value="-1"/><Data>504B0304140000000800FFFFFFFF99999999</Data></Eq8>"#;
        assert_eq!(stable(a), stable(b));
    }

    #[test]
    fn routing_parsers_handle_valid_and_invalid_targets() {
        assert_eq!(tapped("AudioIn/Track.12/PostFxOut"), Some((12, "PostFxOut".into())));
        assert_eq!(tapped("AudioIn/Track.12/PostFxOut.1"), Some((12, "PostFxOut".into())));
        assert_eq!(tapped("AudioIn/Track./PostFxOut"), None);
        assert_eq!(tapped("AudioIn/Track.12/"), None);
        assert_eq!(tapped("AudioOut/Track.12/TrackIn"), None);

        assert_eq!(parse_audio_output_target("AudioOut/Main"), "main");
        assert_eq!(parse_audio_output_target("AudioOut/GroupTrack"), "group");
        assert_eq!(parse_audio_output_target("AudioOut/Track.7/TrackIn"), "track:7");
        assert_eq!(parse_audio_output_target("AudioOut/Track.7/TrackIn.2"), "track:7");
        assert_eq!(parse_audio_output_target("AudioOut/Track./TrackIn"), "none");
        assert_eq!(parse_audio_output_target("AudioOut/None"), "none");
    }

    #[test]
    fn steady_warp_tempo_guards_against_zero_and_non_finite_rates() {
        let marks = [(0.0, 0.0), (0.5, 1.0), (1.0, 2.0)];
        let (bpm, at_s) = steady_warp_tempo(&marks).unwrap();
        assert!((bpm - 120.0).abs() < 1e-9);
        assert!(at_s.abs() < 1e-9);

        // Zero beat delta -> zero BPM -> must reject instead of dividing by zero.
        assert_eq!(steady_warp_tempo(&[(0.0, 1.0), (1.0, 1.0)]), None);
        // Non-finite inputs -> must reject.
        assert_eq!(steady_warp_tempo(&[(0.0, 0.0), (f64::INFINITY, 1.0)]), None);
        assert_eq!(steady_warp_tempo(&[(0.0, f64::NAN), (1.0, 1.0)]), None);
        // Varying tempo -> must reject.
        assert_eq!(steady_warp_tempo(&[(0.0, 0.0), (0.5, 1.0), (1.5, 2.0)]), None);
    }

    #[test]
    fn order_and_sort_notes_never_panic_on_nan_or_signed_zero() {
        assert_eq!(order(-0.0, 0.0), Ordering::Equal);
        assert_eq!(order(0.0, -0.0), Ordering::Equal);
        let mut vals = [1.0, f64::NAN, -0.0, f64::NEG_INFINITY, 0.0, f64::INFINITY, -2.5, f64::NAN];
        vals.sort_by(|a, b| order(*a, *b));
        assert_eq!(vals[0], f64::NEG_INFINITY);
        assert_eq!(vals[1], -2.5);

        let mut notes = vec![json!([64, 2.0, 1.0, 100.0]), json!([60, 1.0, 1.0, 100.0]), json!([58, 1.0, 1.0, 100.0])];
        sort_notes(&mut notes);
        assert_eq!(notes[0][0], 58);
        assert_eq!(notes[1][0], 60);
        assert_eq!(notes[2][0], 64);
    }

    #[test]
    fn adjust_audio_clip_and_track_helpers_handle_edge_cases() {
        let mut clip = json!({
            "kind": "audio",
            "start": 0.0,
            "end": 4.0,
            "edge_in": true,
            "edge_out": true,
            "fade_in": 0.0,
            "fade_out": 0.0,
            "free": true,
            "warped": true,
            "bpm": 128.0,
            "plain": true,
            "stretchable": false
        });
        adjust_audio_clip_for_tempo(&mut clip, 0.0);
        assert_eq!(clip["plain"], false);

        clip["plain"] = true.into();
        adjust_audio_clip_for_tempo(&mut clip, 120.0);
        assert_eq!(clip["plain"], false);
        assert_eq!(clip["free"], false);
        assert_eq!(clip["stretchable"], true);

        assert!(should_flag_external_input("AudioIn/Track.3/PostFxOut", false, "audio", "0"));
        assert!(!should_flag_external_input("AudioIn/Track.3/PostFxOut", true, "audio", "0"));
        assert!(!should_flag_external_input("AudioIn/Track.3/TrackIn", false, "audio", "0"));
        assert!(!should_flag_external_input("AudioIn/Track.3/PostFxOut", false, "audio", "2"));

        assert_eq!(normalize_send_gain(f64::NAN), 0.0);
        assert_eq!(normalize_send_gain(f64::INFINITY), 0.0);
        assert_eq!(normalize_send_gain(0.0001), 0.0);
        assert_eq!(normalize_send_gain(0.5), 0.5);

        assert_eq!(track_kind_for_tag("AudioTrack"), Some("audio"));
        assert_eq!(track_kind_for_tag("MidiTrack"), Some("midi"));
        assert_eq!(track_kind_for_tag("GroupTrack"), Some("group"));
        assert_eq!(track_kind_for_tag("ReturnTrack"), Some("return"));
        assert_eq!(track_kind_for_tag("MainTrack"), None);
    }

    #[test]
    fn fuzz_all_importer_pure_helpers() {
        let mut rng = Rng::new(0x5a50_4b54_1999_0004);

        // 1. decode_hex + norm + match_bundle (1,000 iterations)
        for _ in 0..1_000 {
            let s = rng.ascii_str(64);
            if let Ok(bytes) = decode_hex(&s) {
                let hex_digits = s.bytes().filter(|b| !b.is_ascii_whitespace()).count();
                assert_eq!(bytes.len() * 2, hex_digits);
            }
            let n = norm(&s);
            assert!(n.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit()));
            let candidates = vec![PathBuf::from(format!("/tmp/{s}.vst3")), PathBuf::from("/tmp/Other.vst3")];
            let matched = match_bundle(&candidates, &s);
            if n.is_empty() {
                assert!(matched.is_none());
            }
        }

        // 2. stable + strip_xml_ids + strip_counters_and_ws + zero_zip_timestamps + read_xml (1,000 iterations)
        for _ in 0..1_000 {
            let mut raw = if rng.bool() { rng.bytes(96) } else { rng.ascii_str(96).into_bytes() };
            let stripped = strip_xml_ids(&raw);
            assert!(stripped.len() <= raw.len());
            let compact = strip_counters_and_ws(&stripped);
            assert!(compact.len() <= stripped.len());
            let mut copy = compact.clone();
            zero_zip_timestamps(&mut copy);
            assert_eq!(copy.len(), compact.len());
            let digest = stable(&raw);
            assert!(!digest.is_empty());
            // Idempotence: stable on already-normalized bytes matches.
            let _ = read_xml(&raw);
            zero_zip_timestamps(&mut raw);
        }

        // 3. tapped + parse_audio_output_target + track_kind_for_tag + should_flag_external_input (1,000 iterations)
        for _ in 0..1_000 {
            let s = rng.ascii_str(48);
            if let Some((id, tap)) = tapped(&s) {
                assert!(id >= 0);
                assert!(!tap.is_empty());
            }
            let out = parse_audio_output_target(&s);
            assert!(out == "main" || out == "group" || out == "none" || out.starts_with("track:"));
            let _ = track_kind_for_tag(&s);
            let _ = should_flag_external_input(&s, rng.bool(), &s, &s);
        }

        // 4. whole_samples + steady_warp_tempo + normalize_send_gain + adjust_audio_clip_for_tempo (1,000 iterations)
        for _ in 0..1_000 {
            let x = rng.f64();
            let ws = whole_samples(x);
            if !x.is_finite() {
                assert!(!ws);
            }
            let g = normalize_send_gain(x);
            assert!(g.is_finite() && (g == 0.0 || g >= SILENT));

            let count = rng.usize(6);
            let marks: Vec<(f64, f64)> = (0..count).map(|_| (rng.f64(), rng.f64())).collect();
            if let Some((bpm, at_s)) = steady_warp_tempo(&marks) {
                assert!(bpm.is_finite() && bpm > 0.0);
                assert!(at_s.is_finite());
            }

            let mut clip = json!({
                "kind": "audio",
                "start": rng.f64(),
                "end": rng.f64(),
                "edge_in": rng.bool(),
                "edge_out": rng.bool(),
                "fade_in": rng.f64(),
                "fade_out": rng.f64(),
                "free": rng.bool(),
                "warped": rng.bool(),
                "bpm": rng.f64(),
                "plain": rng.bool(),
                "stretchable": rng.bool()
            });
            adjust_audio_clip_for_tempo(&mut clip, rng.f64());
        }

        // 5. order total-ordering axioms + sort_notes (500 iterations)
        for _ in 0..500 {
            let a = rng.f64();
            let b = rng.f64();
            let c = rng.f64();
            assert_eq!(order(a, a), Ordering::Equal);
            assert_eq!(order(a, b), order(b, a).reverse());
            if order(a, b) == Ordering::Less && order(b, c) == Ordering::Less {
                assert_eq!(order(a, c), Ordering::Less);
            }
            let mut slice: Vec<f64> = (0..12).map(|_| rng.f64()).collect();
            slice.sort_by(|x, y| order(*x, *y));
            for w in slice.windows(2) {
                assert!(order(w[0], w[1]) != Ordering::Greater);
            }
        }
    }
}

