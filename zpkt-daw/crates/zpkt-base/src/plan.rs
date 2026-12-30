//! Who renders what: each track's signal path cut into stages that the renderer runs itself and stages that only Live
//! can play (`zpkt.daw.plan`, where every case is written down).

use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::{PoisonError, RwLock};

use crate::json::json;
use crate::project::{PLUGIN_KINDS, get, id, list, number, text, truthy, yes};
use crate::{Project, Value};

pub const MIN_GAIN: f64 = 0.000317; // the bottom of a fader or a send in Live (-70 dB, shown as -inf): it is silence

const WHOLE_FLAGS: [&str; 6] =
    ["mixer automation", "track delay", "takes its input", "frozen", "tempo automation", "clip envelopes"];

/// Which plug-ins are ours: every one, or only the ones named ("Name (kind)"), but for those in `but`.
#[derive(Clone, Debug, Default)]
struct Trust {
    only: Option<HashSet<String>>,
    but: HashSet<String>,
}

static TRUST: RwLock<Option<Trust>> = RwLock::new(None);

/// Choose which plug-ins the plan gives to the renderer: these, or every one that it can host. The ones in `but` are
/// left out either way.
pub fn use_trust(only: Option<HashSet<String>>, but: HashSet<String>) {
    *TRUST.write().unwrap_or_else(PoisonError::into_inner) = Some(Trust { only, but });
}

/// The trust of a render without Live: every plug-in is ours, but for those that a person set aside. Answers the ones
/// in the song that no check has passed.
pub fn alone(project: &Project, trusted: &HashSet<String>, set_aside: HashSet<String>) -> Vec<String> {
    use_trust(None, set_aside);
    let needed = heard(project);
    let ours: BTreeSet<String> = project
        .tracks()
        .iter()
        .filter(|track| needed.contains(&id(track)))
        .flat_map(|track| list(track, "devices"))
        .filter(|device| yes(device, "on") && !yes(device, "substitute") && plugin(device) && hosted(device))
        .map(key)
        .collect();
    ours.into_iter().filter(|name| !trusted.contains(name)).collect()
}

fn plugin(device: &Value) -> bool {
    PLUGIN_KINDS.contains(&text(device, "kind"))
}

/// The name that a device earns trust under (`trust.key`).
pub fn key(device: &Value) -> String {
    if !get(device, "native").is_null() && text(device, "kind") == "live" {
        return format!("{} (native)", text(device, "tag"));
    }
    format!("{} ({})", text(device, "name"), text(device, "kind"))
}

/// The names Live shows, where the tag in its files is another word.
const SHOWN: [(&str, &str); 11] = [
    ("AudioEffectGroupDevice", "Audio Effect Rack"),
    ("DrumGroupDevice", "Drum Rack"),
    ("Eq8", "EQ Eight"),
    ("FilterEQ3", "EQ Three"),
    ("InstrumentGroupDevice", "Instrument Rack"),
    ("InstrumentVector", "Wavetable"),
    ("MidiEffectGroupDevice", "MIDI Effect Rack"),
    ("MultiSampler", "Sampler"),
    ("OriginalSimpler", "Simpler"),
    ("StereoGain", "Utility"),
    ("UltraAnalog", "Analog"),
];

/// A device by the name a person knows it by: "GlueCompressor" is "Glue Compressor".
pub fn shown(device: &Value) -> String {
    let tag = text(device, "tag");
    if text(device, "kind") != "live" || tag.starts_with("MxDevice") {
        return text(device, "name").to_owned(); // a plug-in, or a Max for Live device
    }
    if let Some((_, name)) = SHOWN.iter().find(|(known, _)| *known == tag) {
        return (*name).to_owned();
    }
    let mut spaced = String::new();
    for ch in tag.trim_end_matches(|ch: char| ch.is_ascii_digit()).chars() {
        if ch.is_ascii_uppercase() && spaced.ends_with(|last: char| last.is_ascii_lowercase()) {
            spaced.push(' ');
        }
        spaced.push(ch);
    }
    spaced
}

/// Every device that a Drum Rack's pads have, the racks inside included.
pub fn rack_devices(rack: &Value) -> Vec<&Value> {
    let mut out = Vec::new();
    for pad in list(rack, "pads") {
        out.extend(list(pad, "devices"));
        if yes(pad, "rack") {
            out.extend(rack_devices(get(pad, "rack")));
        }
    }
    out
}

/// Pure eligibility check for whether our renderer can host `device` under an explicit `trust` policy.
fn hosted_with_trust(device: &Value, trust: Option<&Trust>) -> bool {
    let moving = yes(device, "automated") && !yes(device, "followed");
    let rack = get(device, "rack");
    if !rack.is_null() && !moving {
        return rack_devices(rack).into_iter().all(|dev| hosted_with_trust(dev, trust));
    }
    if !get(device, "parallel").is_null() {
        let chains = list(device, "parallel").iter();
        return chains
            .flat_map(|chain| chain.as_array().into_iter().flatten())
            .all(|dev| hosted_with_trust(dev, trust));
    }
    if moving || !(plugin(device) || !get(device, "native").is_null()) {
        return false;
    }
    if yes(device, "substitute") {
        return true; // put there to be ours: Live has no such device to be asked for
    }
    let Some(trust) = trust else { return true };
    let name = key(device);
    !trust.but.contains(&name) && trust.only.as_ref().is_none_or(|only| only.contains(&name))
}

/// Is this device rendered by our renderer: a plug-in in its own hosts, or a device of Live's in its own version?
pub fn hosted(device: &Value) -> bool {
    let trust = TRUST.read().unwrap_or_else(PoisonError::into_inner);
    hosted_with_trust(device, trust.as_ref())
}

/// Is this a device of Live's that the renderer has its own version of?
pub fn arithmetic_device(device: &Value) -> bool {
    text(device, "kind") == "live" && !get(device, "native").is_null()
}

/// Is it on, and does it do anything to the sound?
pub fn active(device: &Value) -> bool {
    yes(device, "on") && text(device, "kind") != "pass"
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Source {
    None,
    /// Plain audio: ours.
    Clips,
    /// Notes into a hosted instrument.
    Midi,
    /// Clips or an instrument that only Live can play.
    Live,
}

impl Source {
    pub fn said(self) -> &'static str {
        match self {
            Source::None => "none",
            Source::Clips => "clips",
            Source::Midi => "midi",
            Source::Live => "live",
        }
    }
}

/// Where the track's own sound starts.
pub fn source(track: &Value) -> Source {
    let clips = list(track, "clips");
    if clips.is_empty() {
        return Source::None;
    }
    if clips.iter().all(|clip| text(clip, "kind") == "audio") {
        return if clips.iter().all(|clip| yes(clip, "plain")) { Source::Clips } else { Source::Live };
    }
    let playing = || list(track, "devices").iter().filter(|device| active(device));
    // On a track that was made here, or whose instrument was taken off here, notes without an instrument are silent. A
    // set's own track may play into something that the project does not know.
    let ours = yes(track, "added") || yes(track, "bare");
    if ours && text(track, "kind") == "midi" && playing().all(|device| text(device, "role") != "instrument") {
        return Source::None;
    }
    match playing().next() {
        Some(first) if hosted(first) && get(first, "native").is_null() && text(track, "kind") == "midi" => Source::Midi,
        _ => Source::Live,
    }
}

/// Why the track is asked of Live as one stem (nothing when it is not).
pub fn whole(track: &Value) -> Vec<&str> {
    flagged(track, &WHOLE_FLAGS)
}

pub fn flagged<'a>(track: &'a Value, with: &[&str]) -> Vec<&'a str> {
    let flags = list(track, "flags").iter().filter_map(Value::as_str);
    flags.filter(|flag| with.iter().any(|start| flag.starts_with(start))).collect()
}

/// Devices next to each other that the renderer runs, or that Live does.
#[derive(Clone, Debug)]
pub struct Stage {
    pub ours: bool,
    /// By their index.
    pub devices: Vec<i64>,
    /// It starts at the track's own clips, which only Live can play.
    pub source: bool,
    pub keys: Vec<Value>,
}

/// The track's stages in order, before its fader.
pub fn stages(track: &Value) -> Vec<Stage> {
    let mut out: Vec<Stage> = Vec::new();
    if source(track) == Source::Live {
        out.push(Stage { ours: false, devices: Vec::new(), source: true, keys: Vec::new() });
    }
    for device in list(track, "devices").iter().filter(|device| active(device)) {
        let ours = hosted(device);
        if out.last().is_none_or(|last| last.ours != ours) {
            out.push(Stage { ours, devices: Vec::new(), source: false, keys: Vec::new() });
        }
        if let Some(last) = out.last_mut() {
            last.devices.push(get(device, "index").as_i64().unwrap_or_default());
            if yes(device, "key") {
                last.keys.push(get(device, "key").clone());
            }
        }
    }
    out
}

/// The tracks that a render of the Main needs, by id: they sound, and what they make gets there, over groups, buses and
/// returns, or a sidechain listens to it.
pub fn heard(project: &Project) -> HashSet<i64> {
    let mut ears = Ears { project, plays: HashMap::new(), silent: HashSet::new() };
    let mains: Vec<&Value> = project.tracks().iter().filter(|track| text(track, "kind") == "main").collect();
    let mut found: Vec<&Value> = mains.into_iter().filter(|track| ears.sounds(track)).collect();
    let mut needed = HashSet::new();
    while let Some(track) = found.pop() {
        if !needed.insert(id(track)) {
            continue;
        }
        let keys: HashSet<i64> = list(track, "devices")
            .iter()
            .filter(|device| yes(device, "on") && yes(device, "key"))
            .map(|device| get(get(device, "key"), "track").as_i64().unwrap_or(i64::MIN))
            .collect();
        found.extend(ears.plays.get(&id(track)).into_iter().flatten());
        let keyed: Vec<&Value> = project.tracks().iter().filter(|track| keys.contains(&id(track))).collect();
        found.extend(keyed.into_iter().filter(|track| ears.sounds(track)));
    }
    needed
}

struct Ears<'a> {
    project: &'a Project,
    /// Each track that makes a sound, and what of it others make.
    plays: HashMap<i64, Vec<&'a Value>>,
    silent: HashSet<i64>,
}

impl<'a> Ears<'a> {
    /// Does anything come out of the track's chain?
    fn sounds(&mut self, track: &'a Value) -> bool {
        let its = id(track);
        if let std::collections::hash_map::Entry::Vacant(new) = self.plays.entry(its) {
            new.insert(Vec::new()); // a routing loop ends here
            let project = self.project;
            let mut into: Vec<&Value> = project
                .feeders(track)
                .into_iter()
                .filter(|from| opened(from, !whole(from).is_empty()) && self.sounds(from))
                .collect();
            if text(track, "kind") == "return" {
                let index = return_index(project, track);
                let senders = project.tracks().iter();
                into.extend(
                    senders.filter(|from| sends(from, index) && opened(from, yes(track, "pre")) && self.sounds(from)),
                );
            }
            if into.is_empty() && list(track, "clips").is_empty() {
                self.silent.insert(its);
            }
            self.plays.insert(its, into);
        }
        !self.silent.contains(&its)
    }
}

/// Which of the returns it is.
pub fn return_index(project: &Project, track: &Value) -> usize {
    project.returns().iter().position(|one| id(one) == id(track)).unwrap_or(usize::MAX)
}

/// Does the track let its sound out (`pre`: whatever its fader says)?
pub fn opened(track: &Value, pre: bool) -> bool {
    yes(track, "on") && (pre || number(track, "volume") > MIN_GAIN || get(track, "moves").get("volume").is_some())
}

/// Does the track send anything to this return?
pub fn sends(track: &Value, index: usize) -> bool {
    if matches!(text(track, "kind"), "return" | "main") {
        return false;
    }
    let Some(gain) = list(track, "sends").get(index) else { return false };
    gain.as_f64().unwrap_or_default() > MIN_GAIN || get(track, "send_moves").get(index.to_string()).is_some()
}

fn count(rows: &[Value], of: impl Fn(&Value) -> i64) -> i64 {
    rows.iter().filter(|row| yes(row, "heard")).map(of).sum()
}

/// The names with their numbers, the largest number first.
fn ranked(found: Vec<String>) -> Value {
    let mut out: Vec<(String, i64)> = Vec::new();
    for name in found {
        match out.iter_mut().find(|(held, _)| *held == name) {
            Some((_, count)) => *count += 1,
            None => out.push((name, 1)),
        }
    }
    out.sort_by_key(|a| std::cmp::Reverse(a.1));
    out.into_iter().map(|(name, count)| (name, json!(count))).collect()
}

/// Human-readable summary of a track's render stages (e.g., `"clips > ours[2] > live[1]"`).
fn format_stage_path(stages: &[Stage]) -> String {
    stages
        .iter()
        .map(|stage| {
            let by = if stage.ours { "ours" } else { "live" };
            match (stage.source, stage.devices.len()) {
                (true, 0) => "clips".to_owned(),
                (false, 0) => by.to_owned(),
                (true, some) => format!("clips+{by}[{some}]"),
                (false, some) => format!("{by}[{some}]"),
            }
        })
        .collect::<Vec<_>>()
        .join(" > ")
}

/// What the renderer does itself in this project and what only Live can play. The totals count the tracks that are
/// `heard`: a render of the song asks for no other.
pub fn coverage(project: &Project) -> Value {
    let needed = heard(project);
    let rows: Vec<Value> = project
        .tracks()
        .iter()
        .map(|track| {
            let stages = stages(track);
            let active: Vec<&Value> = list(track, "devices").iter().filter(|device| active(device)).collect();
            json!({
                "id": id(track),
                "name": get(track, "name"),
                "kind": get(track, "kind"),
                "heard": needed.contains(&id(track)),
                "source": source(track).said(),
                "clips": list(track, "clips").len(),
                "devices": active.len(),
                "ours": active.iter().filter(|device| hosted(device)).count(),
                "live_stages": stages.iter().filter(|stage| !stage.ours).count(),
                "keyed": stages.iter().filter(|stage| !stage.keys.is_empty()).count(),
                "whole": whole(track),
                "path": format_stage_path(&stages),
            })
        })
        .collect();
    let (mut live, mut plugins) = (Vec::new(), Vec::new());
    let sounding = project.tracks().iter().filter(|track| needed.contains(&id(track)));
    for device in sounding.flat_map(|track| list(track, "devices")).filter(|device| yes(device, "on")) {
        if text(device, "kind") == "live" && !hosted(device) {
            live.push(text(device, "tag").to_owned());
        } else if plugin(device) || text(device, "kind") == "live" {
            plugins.push(key(device));
        }
    }
    let of = |row: &Value, name: &str| get(row, name).as_i64().unwrap_or_default();
    let whole = |row: &Value| truthy(get(row, "whole"));
    let totals = json!({
        "tracks": rows.len(),
        "all_ours": count(&rows, |row| i64::from(of(row, "live_stages") == 0 && !whole(row))),
        "sounding": count(&rows, |_| 1),
        "devices": count(&rows, |row| of(row, "devices")),
        "devices_ours": count(&rows, |row| of(row, "ours")),
        "live_stages": count(&rows, |row| of(row, "live_stages")),
        "keyed": count(&rows, |row| of(row, "keyed")),
        "whole": count(&rows, |row| i64::from(whole(row))),
    });
    json!({
        "tracks": rows,
        "totals": totals,
        "live_devices": ranked(live),
        "plugins": ranked(plugins),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fuzz::Rng;

    #[test]
    fn shown_key_and_hosted_with_trust_rules() {
        assert_eq!(shown(&json!({"kind": "live", "tag": "Eq8"})), "EQ Eight");
        assert_eq!(shown(&json!({"kind": "live", "tag": "GlueCompressor2"})), "Glue Compressor");
        assert_eq!(shown(&json!({"kind": "vst3", "tag": "PluginDevice", "name": "Pro-Q 3"})), "Pro-Q 3");
        assert_eq!(key(&json!({"kind": "live", "tag": "Eq8", "native": {}})), "Eq8 (native)");
        assert_eq!(key(&json!({"kind": "vst3", "name": "Serum"})), "Serum (vst3)");

        let vst = json!({"kind": "vst3", "name": "Serum", "automated": false});
        assert!(hosted_with_trust(&vst, None));
        let blocked = Trust { only: None, but: HashSet::from(["Serum (vst3)".to_owned()]) };
        assert!(!hosted_with_trust(&vst, Some(&blocked)));
        let sub = json!({"kind": "vst3", "name": "Serum", "substitute": true});
        assert!(hosted_with_trust(&sub, Some(&blocked)));
        let unfollowed = json!({"kind": "vst3", "name": "Serum", "automated": true, "followed": false});
        assert!(!hosted_with_trust(&unfollowed, None));
    }

    #[test]
    fn format_stage_path_ranked_and_routing_predicates() {
        let path = format_stage_path(&[
            Stage { ours: false, devices: vec![], source: true, keys: vec![] },
            Stage { ours: true, devices: vec![0, 1], source: false, keys: vec![] },
            Stage { ours: false, devices: vec![2], source: true, keys: vec![] },
        ]);
        assert_eq!(path, "clips > ours[2] > clips+live[1]");

        let r = ranked(vec!["b".into(), "a".into(), "a".into(), "c".into(), "a".into(), "b".into()]);
        let keys: Vec<&str> = r.as_object().unwrap().keys().map(String::as_str).collect();
        assert_eq!(keys, vec!["a", "b", "c"]);

        assert!(opened(&json!({"on": true, "volume": 0.5}), false));
        assert!(!opened(&json!({"on": true, "volume": 0.0}), false));
        assert!(opened(&json!({"on": true, "volume": 0.0}), true));
        assert!(opened(&json!({"on": true, "volume": 0.0, "moves": {"volume": []}}), false));
        assert!(!sends(&json!({"kind": "return", "sends": [1.0]}), 0));
        assert!(sends(&json!({"kind": "audio", "sends": [0.5]}), 0));
    }

    #[test]
    fn fuzz_plan_pure_helpers() {
        let mut rng = Rng::new(0x5a50_4b54_1999_0006);
        let kinds = ["live", "vst2", "vst3", "au", "pass", ""];
        let track_kinds = ["audio", "midi", "group", "return", "main"];

        for _ in 0..1_000 {
            let tag = rng.string(4);
            let name = rng.string(4);
            let kind = *rng.choose(&kinds);
            let mut dev = json!({
                "kind": kind,
                "tag": tag,
                "name": name,
                "on": rng.bool(),
                "automated": rng.bool(),
                "followed": rng.bool(),
                "substitute": rng.bool(),
                "index": rng.usize(16) as i64,
            });
            if rng.bool() {
                dev["native"] = json!({});
            }
            let _ = shown(&dev);
            let k = key(&dev);
            let trust = Trust {
                only: if rng.bool() { Some(HashSet::from([k.clone()])) } else { None },
                but: if rng.bool() { HashSet::from([k]) } else { HashSet::new() },
            };
            let _ = hosted_with_trust(&dev, if rng.bool() { Some(&trust) } else { None });
            let _ = arithmetic_device(&dev);
            let _ = active(&dev);

            let track = json!({
                "id": rng.usize(8) as i64,
                "name": rng.string(3),
                "kind": *rng.choose(&track_kinds),
                "on": rng.bool(),
                "volume": if rng.bool() { rng.f64().clamp(-1.0, 2.0) } else { 0.0 },
                "sends": [0.0, 0.5, 1.0],
                "clips": if rng.bool() { json!([{"kind": "audio", "plain": rng.bool()}]) } else { json!([]) },
                "devices": [dev],
                "flags": [rng.string(3), "frozen"],
            });
            let _ = source(&track).said();
            let st = stages(&track);
            let _ = format_stage_path(&st);
            let _ = whole(&track);
            let _ = opened(&track, rng.bool());
            let _ = sends(&track, rng.usize(4));
        }

        for _ in 0..500 {
            let n = rng.usize(12);
            let items: Vec<String> = (0..n).map(|_| rng.string(2)).collect();
            let r = ranked(items);
            let counts: Vec<i64> = r.as_object().unwrap().values().filter_map(Value::as_i64).collect();
            assert!(counts.windows(2).all(|w| w[0] >= w[1]));
        }
    }
}
