//! Racks and samplers of Live's as racks of ours (`zpkt_render::rack`): Drum Racks beyond plain one-shots, Instrument
//! Racks, Simpler, Sampler and Wavetable; and Audio Effect Racks as chains side by side.
//!
//! An instrument on a track is a rack of one pad that hears every note.

use serde_json::{Value, json};
use zpkt_base::project::{dict, text, yes};
use zpkt_base::{Project, Result, plan};
use zpkt_dsp::near::{Player, sampler, wavetable};
use zpkt_dsp::set::Dev;

use crate::drumrack;
use crate::importer::{self, Automated};
use crate::py;
use crate::xml::{Elem, Tree, setting};

const NOTHING: f64 = 0.000_32; // the bottom of a send

/// The device as one of ours, where it is a rack or an instrument that has one. None: it is neither, or it holds what
/// only Live plays, or it has envelopes, which are not followed here.
pub fn read(project: &Project, one: &Value, xml: &[u8]) -> Result<Option<Value>> {
    let known = ["DrumGroupDevice", "InstrumentGroupDevice", "OriginalSimpler", "MultiSampler", "InstrumentVector"];
    let effects = text(one, "tag") == "AudioEffectGroupDevice";
    if yes(one, "automated") || !(effects || known.contains(&text(one, "tag"))) {
        return Ok(None);
    }
    let tree = Tree::parse(xml)?;
    if effects {
        return parallel(project, one, tree.root());
    }
    let pads = match text(one, "tag") {
        "DrumGroupDevice" | "InstrumentGroupDevice" => pads(project, tree.root())?,
        _ => player(tree.root())?.map(|plays| vec![pad([("note", Value::Null), ("volume", 1.0.into()), plays])]),
    };
    Ok(pads.map(|pads| super::with_rack(one, json!({ "pads": pads }))))
}

fn float(elem: Elem, path: &str, default: f64) -> f64 {
    py::float(setting(elem, path, "")).filter(|value| value.is_finite()).unwrap_or(default)
}

fn on(elem: Elem, path: &str, default: bool) -> bool {
    setting(elem, path, if default { "true" } else { "false" }) == "true"
}

fn pad<const N: usize>(of: [(&'static str, Value); N]) -> Value {
    let mut out = dict([("name", "".into()), ("note", Value::Null), ("plays", 60.into()), ("devices", json!([]))]);
    for (name, value) in of {
        out[name] = value;
    }
    out
}

/// The chains of a rack that sound: not those that are switched off, or that another one's solo silences.
fn sounding<'a>(rack: Elem<'a>, tag: &str) -> Vec<Elem<'a>> {
    let all = rack.findall(&format!("Branches/{tag}"));
    let solo = all.iter().any(|branch| on(*branch, "IsSoloed", false));
    let heard = |branch: &Elem| on(*branch, "MixerDevice/Speaker", true) && (!solo || on(*branch, "IsSoloed", false));
    all.into_iter().filter(heard).collect()
}

/// A chain's devices from the `skip`th on, those that are on. None: one of them only Live plays.
fn devices(project: &Project, chain: &[Elem], skip: usize) -> Result<Option<Vec<Value>>> {
    let mut out = Vec::new();
    for (i, elem) in chain.iter().enumerate().skip(skip) {
        let one = importer::device(project, *elem, i as i64, &Automated::default())?;
        if !plan::active(&one) {
            continue;
        }
        let Some(one) = super::whole(project, one)? else { return Ok(None) };
        out.push(one);
    }
    Ok(Some(out))
}

fn chain<'a>(branch: Elem<'a>, kind: &str) -> Vec<Elem<'a>> {
    branch.findall(&format!("DeviceChain/{kind}/Devices/*"))
}

/// What of the sound of each chain goes to each of the rack's return chains.
fn sends(branch: Elem, many: usize) -> Vec<f64> {
    let found = branch.find("MixerDevice").into_iter().flat_map(|mixer| mixer.iter_tag("Send"));
    let mut out: Vec<f64> = found.map(|send| float(send, "Manual", 0.0)).collect();
    out.resize(many, 0.0);
    out.into_iter().map(|level| if level <= NOTHING { 0.0 } else { level }).collect()
}

/// The pads of a Drum Rack, or the chains of an Instrument Rack, and its return chains.
fn pads(project: &Project, rack: Elem) -> Result<Option<Vec<Value>>> {
    let drums = rack.tag() == "DrumGroupDevice";
    let returns = rack.findall("ReturnBranches/ReturnBranch");
    let mut out = Vec::new();
    let mut sent: Vec<Vec<f64>> = Vec::new();
    for branch in sounding(rack, if drums { "DrumBranch" } else { "InstrumentBranch" }) {
        let chain = chain(branch, "MidiToAudioDeviceChain");
        let Some(first) = chain.iter().position(|elem| on(*elem, "On", true)) else { continue }; // it makes no sound
        let plays = match chain[first].tag() {
            "DrumGroupDevice" | "InstrumentGroupDevice" => {
                pads(project, chain[first])?.map(|pads| ("rack", json!({ "pads": pads })))
            }
            _ => player(chain[first])?,
        };
        let Some(plays) = plays else { return Ok(None) };
        let Some(devices) = devices(project, &chain, first + 1)? else { return Ok(None) };
        let mut made = pad([
            ("name", setting(branch, "Name/EffectiveName", "").into()),
            ("volume", float(branch, "MixerDevice/Volume", 1.0).into()),
            ("pan", float(branch, "MixerDevice/Panorama", 0.0).into()),
            ("devices", devices.into()),
            plays,
        ]);
        if drums {
            // Live counts the pads from the top: 128 less the number is the note; 0 hears every note.
            let hears = float(branch, "BranchInfo/ReceivingNote", 0.0) as i64;
            made["note"] = if hears == 0 { Value::Null } else { (128 - hears).into() };
            made["plays"] = (float(branch, "BranchInfo/SendingNote", 60.0) as i64).into();
            let group = float(branch, "BranchInfo/ChokeGroup", 0.0) as i64;
            if group != 0 {
                made["choke"] = group.into();
            }
        } else {
            for (name, zone, low) in [("keys", "KeyRange", 0.0), ("velocities", "VelocityRange", 1.0)] {
                let range = [
                    float(branch, &format!("ZoneSettings/{zone}/Min"), low),
                    float(branch, &format!("ZoneSettings/{zone}/Max"), 127.0),
                ];
                if range != [low, 127.0] {
                    made[name] = json!(range);
                }
            }
        }
        sent.push(sends(branch, returns.len()));
        out.push(made);
    }
    for (n, branch) in returns.into_iter().enumerate() {
        let takes: Vec<f64> = sent.iter().map(|sends| sends[n]).collect();
        if takes.iter().all(|level| *level == 0.0) || !on(branch, "MixerDevice/Speaker", true) {
            continue; // nobody hears it
        }
        let Some(devices) = devices(project, &chain(branch, "AudioToAudioDeviceChain"), 0)? else { return Ok(None) };
        out.push(pad([
            ("name", setting(branch, "Name/EffectiveName", "").into()),
            ("volume", float(branch, "MixerDevice/Volume", 1.0).into()),
            ("pan", float(branch, "MixerDevice/Panorama", 0.0).into()),
            ("devices", devices.into()),
            ("takes", takes.into()),
        ]));
    }
    Ok(Some(out))
}

/// An Audio Effect Rack: each chain is fed the same sound, and what they make is summed.
fn parallel(project: &Project, one: &Value, rack: Elem) -> Result<Option<Value>> {
    let at = float(rack, "ChainSelector", 0.0);
    let mut chains = Vec::new();
    for branch in sounding(rack, "AudioEffectBranch") {
        let range = |name: &str, default: f64| float(branch, &format!("BranchSelectorRange/{name}"), default);
        if !(range("Min", 0.0)..=range("Max", 127.0)).contains(&at) {
            continue; // the chain selector is on another one
        }
        let Some(mut devices) = devices(project, &chain(branch, "AudioToAudioDeviceChain"), 0)? else {
            return Ok(None);
        };
        let (volume, pan) = (float(branch, "MixerDevice/Volume", 1.0), float(branch, "MixerDevice/Panorama", 0.0));
        if volume != 1.0 || pan != 0.0 {
            devices.push(fader(volume, pan));
        }
        chains.push(Value::from(devices));
    }
    let chains = Value::from(chains);
    let mut out = one.clone();
    out["print"] = super::marked(one, &chains);
    out["name"] = plan::shown(one).into();
    out["kind"] = "parallel".into();
    out["parallel"] = chains;
    out["substitute"] = "of our own".into();
    Ok(Some(out))
}

/// A chain's fader and place, as a Utility.
fn fader(volume: f64, pan: f64) -> Value {
    json!({
        "kind": "live", "tag": "StereoGain", "name": "Utility", "on": true, "index": -1, "substitute": "of our own",
        "native": {
            "device": "StereoGain", "dc": false, "invert_l": false, "invert_r": false, "channels": 1, "width": 1.0,
            "ms_on": false, "ms": 1.0, "mono": false, "bass_mono": false, "bass_freq": 120.0, "balance": pan,
            "gain": volume, "mute": false,
        },
    })
}

/// What a pad plays for this instrument: the plain one-shot that is measured, or an instrument of ours. None: it has
/// none, or is set to something that ours don't do.
fn player(dev: Elem) -> Result<Option<(&'static str, Value)>> {
    Ok(match dev.tag() {
        "OriginalSimpler" | "MultiSampler" => {
            if dev.tag() == "OriginalSimpler"
                && let Some(plain) = drumrack::simpler(dev)?
            {
                return Ok(Some(("simpler", plain)));
            }
            simpler(dev).map(|set| ("player", json!(Player::Sampler(set))))
        }
        "InstrumentVector" => {
            let set = Dev::parse(&String::from_utf8_lossy(&dev.to_bytes())).ok().and_then(|dev| wavetable::read(&dev));
            set.map(|set| ("player", json!(Player::Wavetable(set))))
        }
        _ => None,
    })
}

/// A share of a sample that an LFO moves by, below which nobody hears it.
const STILL: f64 = 0.05;

fn simpler(dev: Elem) -> Option<sampler::Sampler> {
    let get = |path: &str, default: f64| float(dev, path, default);
    let mode = get("Globals/PlaybackMode", 0.0) as i64;
    let moving = on(dev, "Lfo/IsOn", false)
        && ["VolumeAndPan/VolumeLfoAmount", "Pitch/PitchLfoAmount", "VolumeAndPan/PanoramaLfoAmount"]
            .into_iter()
            .any(|path| get(path, 0.0).abs() > STILL);
    if mode == 2 || moving || on(dev, "Pitch/Envelope/IsOn", false) || on(dev, "Shaper/IsOn", false) {
        return None;
    }
    // Slices, a moving pitch and the waveshaper are not played.
    let one_shot = dev.tag() == "OriginalSimpler" && mode == 1;
    let parts = dev.findall("Player/MultiSampleMap/SampleParts/MultiSamplePart");
    let place =
        |path: &str| get(&format!("Player/LoopModulators/{path}"), if path.ends_with("Start") { 0.0 } else { 1.0 });
    let modulated = on(dev, "Player/LoopModulators/IsModulated", false);
    let mut zones = Vec::new();
    for part in parts {
        let its = |path: &str, default: f64| float(part, path, default);
        let file = setting(part, "SampleRef/FileRef/Path", "");
        if file.is_empty() || !on(part, "IsActive", true) {
            continue;
        }
        let (start, end) = (its("SampleStart", 0.0).max(0.0), its("SampleEnd", 0.0).max(0.0));
        // Simpler's own Start and Length are shares of what is chosen of the sample.
        let from = if modulated { start + (end - start) * place("SampleStart").clamp(0.0, 1.0) } else { start };
        let to = if modulated { from + (end - from) * place("SampleLength").clamp(0.0, 1.0) } else { end };
        let turn = if modulated {
            let long = (to - from) * place("LoopLength").clamp(0.0, 1.0);
            let fade = get("Player/LoopModulators/LoopFade", 0.0) * long;
            on(dev, "Player/LoopModulators/LoopOn", false).then_some((to - long, to, false, fade))
        } else {
            let kind = its("SustainLoop/Mode", 0.0) as i64;
            let ends = (its("SustainLoop/Start", 0.0), its("SustainLoop/End", 0.0));
            ((1..=2).contains(&kind)).then_some((ends.0, ends.1, kind == 2, its("SustainLoop/Crossfade", 0.0)))
        };
        zones.push(sampler::Zone {
            file: file.to_owned(),
            start: from as usize,
            end: to as usize,
            root: its("RootKey", 60.0),
            detune: its("Detune", 0.0) / 100.0,
            scale: its("TuneScale", 100.0) / 100.0,
            level: its("Volume", 1.0),
            pan: its("Panorama", 0.0),
            keys: [its("KeyRange/Min", 0.0), its("KeyRange/Max", 127.0)],
            velocities: [its("VelocityRange/Min", 0.0), its("VelocityRange/Max", 127.0)],
            turn: turn.map(|(begin, stop, back, fade)| (begin as usize, stop as usize, back, fade)),
        });
    }
    if zones.is_empty() {
        return None;
    }
    let shape = |path: &str, default: f64| get(&format!("VolumeAndPan/Envelope/{path}"), default);
    let filter = if on(dev, "Filter/IsOn", false) {
        let slot = "Filter/Slot/Value/SimplerFilter";
        let freq = dev.find(&format!("{slot}/Freq"))?;
        let kind = get(&format!("{slot}/Type"), 0.0) as i64;
        let steep = matches!(setting(dev, &format!("{slot}/Slope"), "true"), "true" | "1");
        // Morph and the older shapes are played as the nearest of these.
        Some((kind.clamp(0, 3), steep, float(freq, "Manual", 22000.0), get(&format!("{slot}/Res"), 0.0) / 1.25))
    } else {
        None
    };
    Some(sampler::Sampler {
        zones,
        one_shot,
        fades: ["FadeInTime", "FadeOutTime"]
            .map(|name| get(&format!("VolumeAndPan/OneShotEnvelope/{name}"), 0.0) / 1000.0),
        envelope: sampler::Envelope {
            attack: shape("AttackTime", 0.1) / 1000.0,
            decay: shape("DecayTime", 600.0) / 1000.0,
            // At its lowest it is -70 dB, which Live shows as nothing.
            sustain: Some(shape("SustainLevel", 1.0)).filter(|level| *level > NOTHING).unwrap_or(0.0),
            release: shape("ReleaseTime", 50.0) / 1000.0,
            slopes: [shape("AttackSlope", 0.0), shape("DecaySlope", 1.0), shape("ReleaseSlope", 1.0)],
            trigger: shape("LoopMode", 0.0) as i64 == 4,
        },
        reverse: on(dev, "Player/Reverse", false),
        snap: on(dev, "Player/Snap", false),
        transpose: get("Pitch/TransposeKey", 0.0) + get("Pitch/TransposeFine", 0.0) / 100.0,
        volume_db: get("VolumeAndPan/Volume", -12.0),
        velocity: get("VolumeAndPan/VolumeVelScale", 0.0),
        pan: get("VolumeAndPan/Panorama", 0.0),
        filter,
    })
}
