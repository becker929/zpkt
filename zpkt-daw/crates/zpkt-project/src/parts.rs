//! New parts of a project, made from the command line: a track, and a device on a track (`zpkt.daw.parts`, where the
//! lines are explained).

use std::sync::LazyLock;

use regex::Regex;
use serde_json::{Value, json};
use zpkt_base::json::sha;
use zpkt_base::project::{dict, get, id, list, quoted, text, yes};
use zpkt_base::{Error, Project, Result};

use crate::importer::{self, Automated};
use crate::native::{self, ROOT_HALF};
use crate::xml::Tree;
use crate::{edits, py};
use zpkt_base::plan;

static TRACK: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^\+track\s+(?P<name>.+?)\s+(?P<kind>audio|midi)(?P<rest>(?:\s+(?:after|out)=.*)?)$").expect("ours")
});
static DEVICE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^(?P<track>.+?)/\+device\s+(?P<rest>.+)$").expect("a pattern of ours"));
static PLACE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?:^|\s)at=(\d+)\s*$").expect("a pattern of ours"));
static BEATS: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?:^|\s)beats=(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)(\s|$)").expect("a pattern of ours"));
/// An EQ for some beats comes and goes in so many seconds, so that nothing clicks.
const FADE_S: f64 = 0.02;
/// The first number of a device made here: no chain of a set is that long.
const ADDED_FROM: i64 = 5000;
const BANDS: [(&str, i64); 8] =
    [("hp48", 0), ("hp", 1), ("ls", 2), ("bell", 3), ("notch", 4), ("hs", 5), ("lp", 6), ("lp48", 7)];
/// Live's Analog Clip, Soft Sine and Digital Clip.
const CURVES: [(&str, i64); 3] = [("analog", 0), ("soft", 1), ("hard", 5)];
const COMP_KEY: &str = "SideChain/RoutedInput/Routable/Target";
/// The devices that come with the package, Live 12's.
const MODELS: &str = include_str!("../../../../src/zpkt/daw/static/devices.xml");

fn no<T>(line: &str, why: impl std::fmt::Display) -> Result<T> {
    Err(Error(format!("{}: {why}", quoted(line))))
}

pub fn is_device(line: &str) -> bool {
    DEVICE.is_match(line)
}

/// Where in the line of a new device its beats are, "128-192".
pub(crate) fn beats_of(line: &str) -> Option<std::ops::Range<usize>> {
    let hit = BEATS.captures(line).filter(|_| is_device(line))?;
    Some(hit.get(1)?.start()..hit.get(2)?.end())
}

pub fn is_part(line: &str) -> bool {
    TRACK.is_match(line) || is_device(line)
}

/// `after=Bass out=Drums bus` as (Some("Bass"), Some("Drums bus")): a value runs to the next option.
fn options(rest: &str) -> (Option<String>, Option<String>) {
    static KEY: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(after|out)=").expect("a pattern of ours"));
    static NEXT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\s+(?:after|out)=").expect("a pattern of ours"));
    let (mut after, mut out) = (None, None);
    let mut rest = py::strip(rest);
    while let Some(hit) = KEY.captures(rest) {
        let from = hit.get(0).map_or(0, |hit| hit.end());
        let until = NEXT.find(&rest[from..]).map_or(rest.len(), |next| from + next.start());
        let value = Some(py::strip(&rest[from..until]).to_owned());
        if &hit[1] == "after" {
            after = value
        } else {
            out = value
        }
        rest = &rest[until..];
    }
    (after, out)
}

fn named(project: &Project, line: &str, name: &str) -> Result<usize> {
    edits::named(project, name).map_or_else(|| no(line, format!("no track {}", quoted(name))), Ok)
}

/// The track and, for a group, everything in it (members of members too), as they stand in the project.
pub(crate) fn family(project: &Project, at: usize) -> Vec<usize> {
    let (mut out, mut ids) = (vec![at], vec![id(&project.tracks()[at])]);
    for (k, track) in project.tracks().iter().enumerate() {
        let inside = track["group"].as_i64().is_some_and(|group| ids.contains(&group));
        if inside && !matches!(text(track, "kind"), "main" | "return") {
            out.push(k);
            ids.push(id(track));
        }
    }
    out
}

/// `+track NAME audio|midi [after=TRACK] [out=TRACK|main]`: the new track, put into the project.
pub fn add_track(project: &mut Project, line: &str) -> Result<()> {
    let Some(hit) = TRACK.captures(line) else {
        return no(line, "write +track <name> audio|midi [after=<track>] [out=<track>|main]");
    };
    let (name, kind) = (py::strip(&hit["name"]), &hit["kind"]);
    let tracks = project.tracks();
    if edits::named(project, name).is_some() {
        return no(line, format!("there is a track {} already", quoted(name)));
    }
    let kind_of = |at: usize| text(&tracks[at], "kind");
    let (asked_after, asked_out) = options(&hit["rest"]);
    let mut after = asked_after.map(|after| named(project, line, &after)).transpose()?;
    if let Some(at) = after.filter(|at| matches!(kind_of(*at), "return" | "main")) {
        let behind = text(&tracks[at], "name");
        return no(line, format!("a track cannot stand behind {behind}: the returns and the main come last"));
    }
    let mut group = after.map_or(-1, |at| tracks[at]["group"].as_i64().unwrap_or(-1));
    let mut out = if group == -1 { "main".to_owned() } else { "group".to_owned() };
    let target = asked_out.unwrap_or_default();
    if !target.is_empty() && target.to_lowercase() != "main" {
        let into = named(project, line, &target)?;
        match kind_of(into) {
            "main" => out = "main".into(),
            "return" => return no(line, "a track plays into a return by its send, not by its output"),
            "group" => {
                // A member stands among the group's members: behind the last of them.
                let members = family(project, into);
                after = after.filter(|at| members.contains(at) && *at != into).or(members.last().copied());
                (group, out) = (id(&tracks[into]), "group".into());
            }
            _ => out = format!("track:{}", id(&tracks[into])),
        }
    } else if !target.is_empty() {
        out = "main".into();
    }
    if let Some(at) = after.filter(|at| kind_of(*at) == "group" && group != id(&tracks[*at])) {
        after = family(project, at).last().copied(); // behind a group is behind all of it
    }
    let last = |track: &Value| matches!(text(track, "kind"), "return" | "main");
    let at = match after {
        Some(after) => after + 1,
        None => tracks.iter().position(last).unwrap_or(tracks.len()), // in front of the returns and the main
    };
    let returns = tracks.iter().filter(|track| text(track, "kind") == "return").count();
    let new = dict([
        ("id", (tracks.iter().map(id).max().unwrap_or(0).max(0) + 1).into()),
        ("name", name.into()),
        ("kind", kind.into()),
        ("group", group.into()),
        ("out", out.into()),
        ("volume", 1.0.into()),
        ("pan", 0.0.into()),
        ("on", true.into()),
        ("sends", vec![0.0; returns].into()),
        ("clips", json!([])),
        ("devices", json!([])),
        ("xml", "".into()), // no track of Live's stands behind it: a set written from the project makes one
        ("print", sha(format!("a new {kind} track").as_bytes()).into()),
        ("flags", json!([])),
        ("added", true.into()),
        ("clips_edited", true.into()), // whatever it will hold, the set does not
    ]);
    project.tracks_mut().insert(at, new);
    Ok(())
}

// ---- devices -----------------------------------------------------------------------------------------------------------

/// A device of this kind to write settings into: the project's own first one, or the one of the package.
pub fn model(project: &Project, tag: &str) -> Result<Tree> {
    for device in project.tracks().iter().flat_map(|track| list(track, "devices")) {
        if text(device, "tag") == tag
            && (!get(device, "native").is_null() || tag == "Saturator") // that one is played by a stand-in
            && !yes(device, "automated")
            && let Ok(tree) = project.blob(text(device, "xml")).and_then(|xml| Tree::parse(&xml))
        {
            return Ok(tree);
        }
    }
    let models = Tree::parse(MODELS.as_bytes())?;
    let found = models.root().find(tag).ok_or_else(|| {
        Error(format!("no track of this song has a {tag} to take as a model, and none comes with zpkt"))
    })?;
    Ok(found.copied())
}

/// The settings that `native::read` gives, written into a device of Live's.
pub fn write(tree: &mut Tree, settings: &Value) -> Result<()> {
    native::put(tree, "On", &true.into())?;
    if tree.root().tag() == "StereoGain" {
        for (path, key) in [
            ("DcFilter", "dc"),
            ("PhaseInvertL", "invert_l"),
            ("PhaseInvertR", "invert_r"),
            ("ChannelMode", "channels"),
            ("StereoWidth", "width"),
            ("MidSideBalanceOn", "ms_on"),
            ("MidSideBalance", "ms"),
            ("Mono", "mono"),
            ("BassMono", "bass_mono"),
            ("BassMonoFrequency", "bass_freq"),
            ("Balance", "balance"),
            ("Gain", "gain"),
            ("Mute", "mute"),
        ] {
            native::put(tree, path, &settings[key])?;
        }
        if tree.root().find("LegacyMode").is_some() {
            native::put(tree, "LegacyMode", &false.into())?;
        }
        return Ok(());
    }
    if tree.root().tag() == "Compressor2" {
        for (path, key) in [
            ("Threshold", "threshold"),
            ("Ratio", "ratio"),
            ("Attack", "attack"),
            ("Release", "release"),
            ("Knee", "knee"),
            ("LookAhead", "look"),
            ("Gain", "gain"),
            ("GainCompensation", "makeup"),
            ("DryWet", "wet"),
        ] {
            native::put(tree, path, &settings[key])?;
        }
        native::put(tree, "Model", &i64::from(!yes(settings, "peak")).into())?;
        native::put(tree, "LogEnvelope", &true.into())?;
        // The model may listen to another track, or to a part of the sound.
        for path in ["AutoReleaseControlOnOff", "SideListen", "Live8LegacyMode", "SideChain/OnOff", "SideChainEq_On"] {
            if tree.root().find(path).is_some() {
                native::put(tree, path, &false.into())?;
            }
        }
        if tree.root().find(COMP_KEY).is_some() {
            native::put(tree, COMP_KEY, &"AudioIn/None".into())?;
        }
        return Ok(());
    }
    if tree.root().tag() == "Saturator" {
        for (path, key) in [("Type", "type"), ("PreDrive", "drive"), ("PostDrive", "out"), ("DryWet", "wet")] {
            native::put(tree, path, &settings[key])?;
        }
        native::put(tree, "Oversampling", &true.into())?;
        // A switch once, and a choice of three since.
        let clip = tree.root().find("PostClip/Manual").and_then(|clip| clip.get("Value"));
        let none: Value = if matches!(clip, Some("true" | "false")) { false.into() } else { 0.into() };
        native::put(tree, "PostClip", &none)?;
        for path in ["ColorOn", "PreDcFilter"] {
            native::put(tree, path, &false.into())?;
        }
        return Ok(());
    }
    for (path, key) in [
        ("Mode", "channels"),
        ("Scale", "scale"),
        ("GlobalGain", "gain_db"),
        ("AdaptiveQ", "adaptive"),
        ("AdaptiveQFactor", "factor"),
        ("AdaptiveQAffectsShelves", "shelves"),
        ("Live8ShelfScaleLegacyMode", "legacy"),
    ] {
        native::put(tree, path, &settings[key])?;
    }
    native::put(tree, "Precision", &0.into())?;
    for (side, bands) in [("ParameterA", list(settings, "bands")), ("ParameterB", list(settings, "bands_b"))] {
        for i in 0..8 {
            let at = format!("Bands.{i}/{side}");
            native::put(tree, &format!("{at}/IsOn"), &(i < bands.len()).into())?;
            let Some(band) = bands.get(i) else { continue };
            native::put(tree, &format!("{at}/Mode"), &(band["mode"].as_f64().unwrap_or(0.0) as i64).into())?;
            for (path, key) in [("Freq", "freq"), ("Gain", "gain"), ("Q", "q")] {
                native::put(tree, &format!("{at}/{path}"), &band[key].as_f64().unwrap_or(0.0).into())?;
            }
        }
    }
    Ok(())
}

/// None: the word does not read as a setting.
type Said = Result<Option<()>>;

fn within(line: &str, what: &str, value: f64, low: f64, high: f64) -> Result<Value> {
    if (low..=high).contains(&value) {
        return Ok(value.into());
    }
    let (low, high) = (py::g(low), py::g(high));
    no(line, format!("{what} is {}, and Live's goes from {low} to {high}", py::g(value)))
}

fn utility(line: &str, words: &[&str]) -> Result<Value> {
    let mut settings = json!({
        "device": "StereoGain", "dc": false, "invert_l": false, "invert_r": false, "channels": 1, "width": 1.0,
        "ms_on": false, "ms": 1.0, "mono": false, "bass_mono": false, "bass_freq": 120.0, "balance": 0.0, "gain": 1.0,
        "mute": false,
    });
    for word in words {
        let (key, value) = word.split_once('=').unwrap_or(("", ""));
        let mut set = || -> Said {
            settings[key] = match key {
                "gain" => {
                    let Ok(gain) = edits::gain(value) else { return Ok(None) };
                    within(line, "the gain", gain, 0.0, zpkt_dsp::pow(10.0, 35.0 / 20.0))?
                }
                "width" | "balance" => {
                    let Ok(read) = py::finite(value) else { return Ok(None) };
                    let (low, high) = if key == "width" { (0.0, 4.0) } else { (-1.0, 1.0) };
                    within(line, &format!("the {key}"), read, low, high)?
                }
                "mono" | "mute" | "dc" => edits::switch(value)?.into(),
                _ => return Ok(None),
            };
            Ok(Some(()))
        };
        if set()?.is_none() {
            let why = "is not a setting of a Utility here: gain=-6dB width=0.5 balance=-0.3 mono=on mute=on dc=on";
            return no(line, format!("{} {why}", quoted(word)));
        }
    }
    Ok(settings)
}

fn comp(line: &str, words: &[&str]) -> Result<Value> {
    let mut settings = json!({
        "device": "Compressor2", "threshold": 1.0, "ratio": 4.0, "attack": 1.0, "release": 30.0, "knee": 6.0,
        "peak": false, "look": 0, "gain": 0.0, "makeup": false, "wet": 1.0, "key_cut": null,
    });
    for word in words {
        let (key, value) = word.split_once('=').unwrap_or(("", ""));
        let mut set = || -> Said {
            let (low, high) = match key {
                "threshold" => {
                    let Ok(gain) = edits::gain(value) else { return Ok(None) };
                    let (low, high) = (zpkt_dsp::pow(10.0, -70.0 / 20.0), zpkt_dsp::pow(10.0, 6.0 / 20.0));
                    settings[key] = within(line, "the threshold", gain, low, high)?;
                    return Ok(Some(()));
                }
                "gain" => {
                    let level = py::strip(value).to_lowercase();
                    let Ok(level) = py::finite(level.strip_suffix("db").unwrap_or(&level)) else { return Ok(None) };
                    settings[key] = within(line, "the gain", level, -36.0, 36.0)?;
                    return Ok(Some(()));
                }
                "peak" | "makeup" => {
                    settings[key] = edits::switch(value)?.into();
                    return Ok(Some(()));
                }
                "ratio" => (1.0, 100.0),
                "attack" => (0.01, 1000.0),
                "release" => (1.0, 3000.0),
                "knee" => (0.0, 18.0),
                "wet" => (0.0, 1.0),
                _ => return Ok(None),
            };
            let Ok(read) = py::finite(value) else { return Ok(None) };
            settings[key] = within(line, &format!("the {key}"), read, low, high)?;
            Ok(Some(()))
        };
        if set()?.is_none() {
            let why = "is not a setting of a Compressor here: threshold=-18dB ratio=4 attack=10 release=80 (ms) knee=6 \
                       gain=3dB wet=0.5 peak=on makeup=on";
            return no(line, format!("{} {why}", quoted(word)));
        }
    }
    Ok(settings)
}

fn drive(line: &str, words: &[&str]) -> Result<Value> {
    let mut settings = json!({"device": "Saturator", "type": 1, "drive": 0.0, "out": 0.0, "wet": 1.0});
    for word in words {
        let (key, value) = word.split_once('=').unwrap_or(("", ""));
        let mut set = || -> Said {
            settings[key] = match key {
                "drive" | "out" => {
                    let level = py::strip(value).to_lowercase();
                    let Ok(level) = py::finite(level.strip_suffix("db").unwrap_or(&level)) else { return Ok(None) };
                    let (what, high) = if key == "drive" { ("the drive", 36.0) } else { ("the output", 0.0) };
                    within(line, what, level, -36.0, high)?
                }
                "wet" => {
                    let Ok(read) = py::finite(value) else { return Ok(None) };
                    within(line, "the wet", read, 0.0, 1.0)?
                }
                "type" => match CURVES.iter().find(|(name, _)| *name == value) {
                    Some((_, curve)) => (*curve).into(),
                    None => return Ok(None),
                },
                _ => return Ok(None),
            };
            Ok(Some(()))
        };
        if set()?.is_none() {
            let why = "is not a setting of a Saturator here: drive=9dB type=soft (or analog, hard) out=-6dB wet=0.5";
            return no(line, format!("{} {why}", quoted(word)));
        }
    }
    Ok(settings)
}

fn eq(line: &str, words: &[&str]) -> Result<Value> {
    let mut settings = json!({
        "device": "Eq8", "channels": 0, "scale": 1.0, "gain_db": 0.0, "adaptive": false, "factor": 1.12,
        "shelves": false, "legacy": false, "bands": [], "bands_b": [],
    });
    let mut bands: Vec<Value> = Vec::new();
    for word in words {
        let (key, value) = word.split_once('=').unwrap_or(("", ""));
        let mut set = || -> Said {
            if let Some((_, mode)) = BANDS.iter().find(|(name, _)| *name == key) {
                let Ok(numbers) = value.split(',').map(py::finite).collect::<Result<Vec<f64>>>() else {
                    return Ok(None);
                };
                let [freq, more @ ..] = &numbers[..] else { return Ok(None) };
                if more.len() > 2 {
                    return Ok(None);
                }
                let (gain, q) = (more.first().unwrap_or(&0.0), more.get(1).unwrap_or(&ROOT_HALF));
                bands.push(json!({
                    "mode": mode,
                    "freq": within(line, "a band's frequency", *freq, 10.0, 22000.0)?,
                    "gain": within(line, "a band's gain", *gain, -15.0, 15.0)?,
                    "q": within(line, "a band's Q", *q, 0.1, 18.0)?,
                }));
                return Ok(Some(()));
            }
            match key {
                "gain" => {
                    let level = py::strip(value).to_lowercase();
                    let Ok(level) = py::finite(level.strip_suffix("db").unwrap_or(&level)) else { return Ok(None) };
                    settings["gain_db"] = within(line, "the output gain", level, -12.0, 12.0)?;
                }
                "scale" => {
                    let Ok(scale) = py::finite(value) else { return Ok(None) };
                    settings["scale"] = within(line, "the scale", scale, -2.0, 2.0)?;
                }
                "adaptive" => settings["adaptive"] = edits::switch(value)?.into(),
                _ => return Ok(None),
            }
            Ok(Some(()))
        };
        if set()?.is_none() {
            let why = "is not a setting of an EQ Eight here: a band is hp, hp48, ls, bell, notch, hs, lp or lp48 = \
                       Hz[,dB[,Q]] (bell=1000,-3,2); also gain=-1dB scale=1 adaptive=on";
            return no(line, format!("{} {why}", quoted(word)));
        }
    }
    if bands.len() > 8 {
        return no(line, "an EQ Eight has eight bands");
    }
    settings["bands"] = bands.into();
    Ok(settings)
}

/// The device is on in these beats only, and fades in and out just before them: on the first beat it is all there.
fn some_beats(project: &Project, device: &mut Value, line: &str, begin: f64, end: f64) -> Result<()> {
    let fade = FADE_S * project.tempo() / 60.0;
    let long = end - begin;
    if long.is_nan() || long <= 2.0 * fade {
        return no(line, "the beats go from a first to a later one, as in beats=128-192");
    }
    let (into, out) = (begin - fade, end - fade);
    let events = if into > 0.0 {
        json!([[edits::BEFORE, false], [into, true], [out, false]])
    } else {
        json!([[edits::BEFORE, true], [out, false]])
    };
    let moves = vec![json!({"path": "On", "events": events, "step": true, "fade": FADE_S})];
    device["automated"] = true.into();
    let tree = Tree::parse(&project.blob(text(device, "xml"))?)?;
    importer::followed(device, tree.root(), moves, true, project.tempo())?;
    device["drawn"] = json!(["on"]);
    Ok(())
}

/// `TRACK/+device ...`: the new device, put into the track's chain.
pub fn add_device(project: &mut Project, line: &str) -> Result<()> {
    let Some(hit) = DEVICE.captures(line) else {
        return no(line, "write <track>/+device from=<track>/<device>, or utility ..., eq ..., comp ... or drive ...");
    };
    let owner = named(project, line, py::strip(&hit["track"]))?;
    let track = &project.tracks()[owner];
    let (name, devices) = (text(track, "name"), list(track, "devices"));
    let mut rest = py::strip(&hit["rest"]);
    let mut at = devices.len();
    if let Some(place) = PLACE.captures(rest) {
        at = place[1].parse().unwrap_or(usize::MAX);
        rest = py::strip(&rest[..place.get(0).map_or(0, |place| place.start())]);
    }
    if at > devices.len() {
        return no(line, format!("{name} has {} devices: at={at} is past its end", devices.len()));
    }
    let whole;
    let mut beats = None;
    if let Some(hit) = BEATS.captures(rest) {
        beats = Some((py::finite(&hit[1])?, py::finite(&hit[2])?));
        let its = hit.get(0).map_or(0..0, |its| its.start()..its.end() - hit[3].len());
        whole = format!("{}{}", &rest[..its.start], &rest[its.end..]);
        rest = py::strip(&whole);
    }
    let index = devices.iter().filter_map(|d| d["index"].as_i64()).fold(ADDED_FROM - 1, i64::max) + 1;
    let words = py::words(rest);
    let what = words.first().map(|word| word.to_lowercase()).unwrap_or_default();
    let tree = if let Some(from) = rest.strip_prefix("from=") {
        let Some((source, key)) = py::strip(from).rsplit_once('/') else {
            return no(line, "write from=<track>/<device>, the device by its place or its name");
        };
        let source = &project.tracks()[named(project, line, py::strip(source))?];
        let original = &source["devices"][edits::device_at(source, py::strip(key))?];
        let mut tree = Tree::parse(&project.blob(text(original, "xml"))?)?;
        native::put(&mut tree, "On", &yes(original, "on").into())?;
        tree
    } else if matches!(what.as_str(), "utility" | "eq" | "eq8" | "comp" | "drive") {
        let settings = match what.as_str() {
            "utility" => utility(line, &words[1..])?,
            "comp" => comp(line, &words[1..])?,
            "drive" => drive(line, &words[1..])?,
            _ => eq(line, &words[1..])?,
        };
        let mut tree = model(project, text(&settings, "device"))?;
        write(&mut tree, &settings)?;
        for at in tree.root().iter_tag("UserName").map(|name| name.at).collect::<Vec<_>>() {
            tree.set(at, "Value", "");
        }
        let got = native::read(tree.root());
        if what != "drive" && !got.as_ref().is_some_and(|got| py::same(got, &settings)) {
            let got = got.unwrap_or_default();
            return no(line, format!("the device's XML does not read back as it was written: {got}"));
        }
        tree
    } else {
        return no(line, "write from=<track>/<device>, or utility ..., eq ..., comp ... or drive ...");
    };
    let before: Vec<&str> =
        devices[..at].iter().filter(|d| text(d, "kind") != "pass").map(|d| text(d, "role")).collect();
    let kind = text(track, "kind");
    if importer::role(tree.root()) != "audio" {
        // An instrument or a MIDI effect.
        if kind != "midi" || before.iter().any(|role| *role != "midi") {
            return no(line, "it takes notes: it stands on a MIDI track, in front of what gives sound");
        }
    } else if kind == "midi" && !before.contains(&"instrument") {
        return no(line, format!("{name} has no instrument in front of that place: no sound to work on"));
    }
    let mut device = importer::device(project, tree.root(), index, &Automated::new())?;
    if what != "drive" && !plan::hosted(&device) {
        let (name, tag) = (text(&device, "name"), text(&device, "tag"));
        let why = format!(
            "{name} ({tag}) is a device only Live can run: the renderer cannot add it yet (a hosted plug-in, an EQ \
             Eight, a Utility, a Compressor or a Saturator can be added)"
        );
        return no(line, why);
    }
    device["added"] = true.into();
    if let Some((begin, end)) = beats {
        if !matches!(what.as_str(), "eq" | "eq8") {
            return no(line, "only an EQ can be for some beats");
        }
        some_beats(project, &mut device, line, begin, end)?;
    }
    if let Some(devices) = project.tracks_mut()[owner]["devices"].as_array_mut() {
        devices.insert(at, device);
    }
    Ok(())
}
