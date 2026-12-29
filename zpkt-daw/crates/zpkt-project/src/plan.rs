//! Who renders what: each track's signal path cut into stages that the renderer runs itself, and stages that only Live
//! can make (`zpkt.daw.plan`).

use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::Path;

use serde_json::{Map, Value, json};
use zpkt_base::Project;
use zpkt_base::project::{PLUGIN_KINDS, dict, get, id, list, number, text, yes};

use crate::{drumrack, trust};

/// The bottom of a fader or a send in Live (-70 dB, shown as -inf): measured, it is silence.
pub const MIN_GAIN: f64 = 0.000317;
pub const WHOLE_FLAGS: [&str; 6] =
    ["mixer automation", "track delay", "takes its input", "frozen", "tempo automation", "clip envelopes"];

/// Which plug-ins the plan gives to the renderer. The default is every one that it can host.
#[derive(Clone, Debug, Default)]
pub struct Trust {
    /// None: every hosted plug-in; a set: only these ("Name (kind)").
    pub only: Option<BTreeSet<String>>,
    /// Never ours, whatever `only` says.
    pub but: BTreeSet<String>,
}

impl Trust {
    /// The trust of a render without Live: every plug-in is ours, but for those that a person set aside. Also the ones
    /// in the song that no check has passed. `home`: the rig's folder for zpkt daw.
    pub fn alone(project: &Project, home: &Path) -> (Trust, Vec<String>) {
        let book = trust::load(home);
        let given = Trust { only: None, but: trust::set_aside(&book) };
        let (checked, needed) = (trust::trusted(&book), heard(project));
        let mut ours = BTreeSet::new();
        for device in project.tracks().iter().filter(|t| needed.contains(&id(t))).flat_map(|t| list(t, "devices")) {
            let plugin = PLUGIN_KINDS.contains(&text(device, "kind"));
            if yes(device, "on") && !yes(device, "substitute") && plugin && given.hosted(device) {
                ours.insert(trust::key(device));
            }
        }
        (given, ours.difference(&checked).cloned().collect())
    }

    /// Is this device rendered by our renderer?
    pub fn hosted(&self, device: &Value) -> bool {
        let still = !yes(device, "automated") || yes(device, "followed");
        if device.get("rack").is_some_and(|rack| !rack.is_null()) && still {
            return drumrack::devices(&device["rack"]).into_iter().all(|inner| self.hosted(inner));
        }
        if let Some(chains) = get(device, "parallel").as_array() {
            return chains.iter().filter_map(Value::as_array).flatten().all(|inner| self.hosted(inner));
        }
        let kind = text(device, "kind");
        if !still || !(PLUGIN_KINDS.contains(&kind) || !get(device, "native").is_null()) {
            return false;
        }
        if yes(device, "substitute") {
            return true; // put there to be ours: Live has no such device to be asked for
        }
        let name = trust::key(device);
        !self.but.contains(&name) && self.only.as_ref().is_none_or(|only| only.contains(&name))
    }

    /// Where the track's own sound starts: "none", "clips" (plain audio, ours), "midi" (into a hosted instrument) or
    /// "live" (clips or an instrument that only Live can play).
    pub fn source(&self, track: &Value) -> &'static str {
        let clips = list(track, "clips");
        if clips.is_empty() {
            return "none";
        }
        if clips.iter().all(|clip| text(clip, "kind") == "audio") {
            return if clips.iter().all(|clip| yes(clip, "plain")) { "clips" } else { "live" };
        }
        let first = active(track).next();
        let hears = |device: &Value| self.hosted(device) && get(device, "native").is_null();
        if text(track, "kind") == "midi" && first.is_some_and(hears) { "midi" } else { "live" }
    }

    /// The track's stages in order, before its fader: `{"by", "devices", "source", "keys"}` each.
    pub fn stages(&self, track: &Value) -> Vec<Value> {
        let mut out = Vec::new();
        let stage = |by: &str, source: bool| json!({"by": by, "devices": [], "source": source, "keys": []});
        if self.source(track) == "live" {
            out.push(stage("live", true));
        }
        for device in active(track) {
            let by = if self.hosted(device) { "ours" } else { "live" };
            if out.last().is_none_or(|last| last["by"] != by) {
                out.push(stage(by, false));
            }
            let Some(last) = out.last_mut() else { continue };
            push(&mut last["devices"], device["index"].clone());
            if yes(device, "key") {
                push(&mut last["keys"], device["key"].clone());
            }
        }
        out
    }

    /// What the renderer does itself in this project, and what it still asks of Live. The totals count the tracks that
    /// are `heard`: a render of the song asks for no other.
    pub fn coverage(&self, project: &Project) -> Value {
        let needed = heard(project);
        let mut rows = Vec::new();
        for track in project.tracks() {
            let stages = self.stages(track);
            let count = |is: &dyn Fn(&Value) -> bool| stages.iter().filter(|stage| is(stage)).count();
            rows.push(dict([
                ("id", track["id"].clone()),
                ("name", track["name"].clone()),
                ("kind", track["kind"].clone()),
                ("heard", needed.contains(&id(track)).into()),
                ("source", self.source(track).into()),
                ("clips", list(track, "clips").len().into()),
                ("devices", active(track).count().into()),
                ("ours", active(track).filter(|device| self.hosted(device)).count().into()),
                ("live_stages", count(&|stage| stage["by"] == "live").into()),
                ("keyed", count(&|stage| yes(stage, "keys")).into()),
                ("whole", whole(track).into()),
                ("path", stages.iter().map(shown).collect::<Vec<_>>().join(" > ").into()),
            ]));
        }
        let (mut live_tags, mut plugins) = (Map::new(), Map::new());
        for device in project.tracks().iter().filter(|t| needed.contains(&id(t))).flat_map(|t| list(t, "devices")) {
            let kind = text(device, "kind");
            if !yes(device, "on") {
                continue;
            }
            if kind == "live" && !self.hosted(device) {
                add(&mut live_tags, text(device, "tag"));
            } else if PLUGIN_KINDS.contains(&kind) || kind == "live" {
                add(&mut plugins, &trust::key(device));
            }
        }
        let sounding: Vec<&Value> = rows.iter().filter(|row| yes(row, "heard")).collect();
        let sum = |key: &str| sounding.iter().filter_map(|row| row[key].as_u64()).sum::<u64>();
        let count = |is: &dyn Fn(&Value) -> bool| sounding.iter().filter(|row| is(row)).count();
        let totals = json!({
            "tracks": rows.len(),
            "all_ours": count(&|row| row["live_stages"] == 0 && !yes(row, "whole")),
            "sounding": sounding.len(),
            "devices": sum("devices"),
            "devices_ours": sum("ours"),
            "live_stages": sum("live_stages"),
            "keyed": sum("keyed"),
            "whole": count(&|row| yes(row, "whole")),
        });
        json!({"tracks": rows, "totals": totals, "live_devices": most_first(live_tags), "plugins": most_first(plugins)})
    }
}

fn push(list: &mut Value, one: Value) {
    if let Some(list) = list.as_array_mut() {
        list.push(one);
    }
}

fn add(counts: &mut Map<String, Value>, name: &str) {
    let before = counts.get(name).and_then(Value::as_u64).unwrap_or(0);
    counts.insert(name.to_owned(), (before + 1).into());
}

fn most_first(counts: Map<String, Value>) -> Value {
    let mut rows: Vec<_> = counts.into_iter().collect();
    rows.sort_by_key(|(_, count)| std::cmp::Reverse(count.as_u64()));
    Value::Object(rows.into_iter().collect())
}

/// A stage in a few letters: "clips+live[2]".
fn shown(stage: &Value) -> String {
    let (by, n, source) = (text(stage, "by"), list(stage, "devices").len(), yes(stage, "source"));
    match (source, n) {
        (true, 0) => "clips".into(),
        (true, n) => format!("clips+{by}[{n}]"),
        (false, 0) => by.into(),
        (false, n) => format!("{by}[{n}]"),
    }
}

/// The devices that do something: switched on, and no meter.
pub fn active(track: &Value) -> impl Iterator<Item = &Value> {
    list(track, "devices").iter().filter(|device| yes(device, "on") && text(device, "kind") != "pass")
}

/// Why the track is asked of Live as one stem (nothing when it is not).
pub fn whole(track: &Value) -> Vec<&str> {
    let flags = list(track, "flags").iter().filter_map(Value::as_str);
    flags.filter(|flag| WHOLE_FLAGS.iter().any(|start| flag.starts_with(start))).collect()
}

/// Does the track let its sound out (`pre`: whatever its fader says)?
pub fn opened(track: &Value, pre: bool) -> bool {
    yes(track, "on") && (pre || number(track, "volume") > MIN_GAIN || get(track, "moves").get("volume").is_some())
}

/// Does the track send anything to this return?
pub fn sends(track: &Value, index: usize) -> bool {
    let sends = list(track, "sends");
    !matches!(text(track, "kind"), "return" | "main")
        && index < sends.len()
        && (sends[index].as_f64().unwrap_or_default() > MIN_GAIN
            || get(track, "send_moves").get(index.to_string()).is_some())
}

/// The tracks that a render of the Main needs, by id: they sound, and what they make gets there, over groups, buses
/// and returns, or a sidechain listens to it.
pub fn heard(project: &Project) -> HashSet<i64> {
    struct Look<'a> {
        project: &'a Project,
        plays: HashMap<i64, Vec<&'a Value>>,
        silent: HashSet<i64>,
    }
    impl<'a> Look<'a> {
        /// Does anything come out of the track's chain?
        fn sounds(&mut self, track: &'a Value) -> bool {
            let me = id(track);
            if !self.plays.contains_key(&me) {
                self.plays.insert(me, Vec::new()); // a routing loop ends here
                let mut into = Vec::new();
                for feeder in self.project.feeders(track) {
                    if opened(feeder, !whole(feeder).is_empty()) && self.sounds(feeder) {
                        into.push(feeder);
                    }
                }
                if text(track, "kind") == "return" {
                    let index = self.project.returns().iter().position(|ret| *ret == track).unwrap_or(usize::MAX);
                    for sender in self.project.tracks() {
                        if sends(sender, index) && opened(sender, yes(track, "pre")) && self.sounds(sender) {
                            into.push(sender);
                        }
                    }
                }
                if into.is_empty() && list(track, "clips").is_empty() {
                    self.silent.insert(me);
                }
                self.plays.insert(me, into);
            }
            !self.silent.contains(&me)
        }
    }
    let mut look = Look { project, plays: HashMap::new(), silent: HashSet::new() };
    let mut needed = HashSet::new();
    let mains = project.tracks().iter().filter(|track| text(track, "kind") == "main");
    let mut found: Vec<&Value> = mains.filter(|track| look.sounds(track)).collect();
    while let Some(track) = found.pop() {
        if !needed.insert(id(track)) {
            continue;
        }
        let keys = list(track, "devices").iter().filter(|device| yes(device, "on") && yes(device, "key"));
        let keys: HashSet<i64> = keys.filter_map(|device| device["key"]["track"].as_i64()).collect();
        found.extend(look.plays.get(&id(track)).into_iter().flatten());
        found.extend(project.tracks().iter().filter(|track| keys.contains(&id(track)) && look.sounds(track)));
    }
    needed
}
