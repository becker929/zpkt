//! What a Drum Rack of Live's holds (`zpkt.daw.drumrack`: `read`, `switches`, `devices` and `files`).

use serde_json::{Value, json};
use zpkt_base::Result;
use zpkt_base::project::{dict, get, list, text, yes};

use crate::importer::{Automated, points};
use crate::py;
use crate::xml::{Elem, setting};

fn float(elem: Elem, path: &str, default: &str) -> Result<f64> {
    py::finite(setting(elem, path, default))
}

/// Are all of these settings this number? They are read in turn, and only as far as it takes to know.
fn all(elem: Elem, paths: &[(&str, &str, f64)]) -> Result<bool> {
    for (path, default, wanted) in paths {
        if float(elem, path, default)? != *wanted {
            return Ok(false);
        }
    }
    Ok(true)
}

/// Simpler playing one sample from start to end; None where it is set to anything else.
pub(crate) fn simpler(dev: Elem) -> Result<Option<Value>> {
    let parts = dev.findall("Player/MultiSampleMap/SampleParts/MultiSamplePart");
    let [part] = parts[..] else { return Ok(None) };
    let off = |path: &str| setting(dev, path, "false") == "false";
    let plain = setting(dev, "Globals/PlaybackMode", "") == "1"
        && setting(dev, "VolumeAndPan/OneShotEnvelope/SustainMode", "") == "0"
        && all(dev, &[("VolumeAndPan/OneShotEnvelope/FadeInTime", "0", 0.0)])?
        && ["Filter/IsOn", "Lfo/IsOn", "Pitch/Envelope/IsOn", "AuxEnv/IsOn"].into_iter().all(off)
        && dev.findall("AuxLfos/*").into_iter().all(|aux| setting(aux, "IsOn", "false") == "false")
        && setting(part, "SampleWarpProperties/IsWarped", "false") == "false"
        && all(
            dev,
            &[
                ("VolumeAndPan/Panorama", "0", 0.0),
                ("VolumeAndPan/PanoramaRnd", "0", 0.0),
                ("VolumeAndPan/VolumeKeyScale", "0", 0.0),
                ("VolumeAndPan/VolumeLfoAmount", "0", 0.0),
                ("Pitch/PitchLfoAmount", "0", 0.0),
                ("Globals/SpreadAmount", "0", 0.0),
            ],
        )?
        && all(
            part,
            &[("Volume", "1", 1.0), ("Panorama", "0", 0.0), ("Detune", "0", 0.0), ("TuneScale", "100", 100.0)],
        )?;
    let file = setting(part, "SampleRef/FileRef/Path", "");
    if !plain || file.is_empty() {
        return Ok(None);
    }
    Ok(Some(dict([
        ("file", file.into()),
        ("start", py::int(setting(part, "SampleStart", "0"))?.into()),
        ("end", py::int(setting(part, "SampleEnd", "0"))?.into()),
        ("root", py::int(setting(part, "RootKey", "60"))?.into()),
        (
            "transpose",
            (float(dev, "Pitch/TransposeKey", "0")? + float(dev, "Pitch/TransposeFine", "0")? / 100.0).into(),
        ),
        ("volume_db", float(dev, "VolumeAndPan/Volume", "0")?.into()),
        ("velocity", float(dev, "VolumeAndPan/VolumeVelScale", "0")?.into()),
        ("fade_out_ms", float(dev, "VolumeAndPan/OneShotEnvelope/FadeOutTime", "0")?.into()),
        ("snap", (setting(dev, "Player/Snap", "false") == "true").into()),
    ])))
}

/// The automation targets of the pads' own switches, by id.
pub fn switches<'a>(dev: Elem<'a>) -> Vec<&'a str> {
    dev.findall("Branches/DrumBranch")
        .into_iter()
        .filter_map(|branch| branch.find("MixerDevice/Speaker/AutomationTarget"))
        .map(|target| target.get("Id").unwrap_or(""))
        .collect()
}

/// What the rack holds; None when it has something that the renderer does not play. `describe` makes a pad's device
/// into a device of the project.
pub fn read<'a>(
    dev: Elem<'a>,
    describe: &mut dyn FnMut(Elem<'a>, i64) -> Result<Value>,
    automated: Option<&Automated>,
) -> Result<Option<Value>> {
    if dev.tag() != "DrumGroupDevice" || dev.find("ReturnBranches/*").is_some() {
        return Ok(None);
    }
    let mut pads = Vec::new();
    for branch in dev.findall("Branches/DrumBranch") {
        let chain = branch.findall("DeviceChain/MidiToAudioDeviceChain/Devices/*");
        let target = branch.find("MixerDevice/Speaker/AutomationTarget").and_then(|t| t.get("Id")).unwrap_or("");
        let drawn = automated.and_then(|found| found.get(target)).filter(|points| !points.is_empty());
        let Some(first) = chain.first().copied() else { continue };
        if setting(branch, "MixerDevice/Speaker", "true") != "true" && drawn.is_none() {
            continue; // a pad that is switched off, or an empty one, makes no sound
        }
        if setting(branch, "BranchInfo/ChokeGroup", "0") != "0" || float(branch, "MixerDevice/Panorama", "0")? != 0.0 {
            return Ok(None);
        }
        if setting(first, "On", "true") != "true" {
            continue;
        }
        let played = match first.tag() {
            "OriginalSimpler" => simpler(first)?.map(|sample| ("simpler", sample)),
            "DrumGroupDevice" => read(first, describe, None)?.map(|inside| ("rack", inside)),
            _ => None,
        };
        let Some(played) = played else { return Ok(None) };
        // Live counts the pads from the top: 128 less the number is the note; 0 hears every note.
        let hears = setting(branch, "BranchInfo/ReceivingNote", "0");
        let note = if hears == "0" { Value::Null } else { (128 - py::int(hears)?).into() };
        let mut pad = dict([
            ("name", setting(branch, "Name/EffectiveName", "").into()),
            ("note", note),
            ("plays", py::int(setting(branch, "BranchInfo/SendingNote", "60"))?.into()),
            ("volume", float(branch, "MixerDevice/Volume", "1")?.into()),
            played,
        ]);
        let mut devices = Vec::new();
        for (i, elem) in chain.iter().enumerate().skip(1) {
            let made = describe(*elem, i as i64)?;
            if yes(&made, "on") {
                devices.push(made);
            }
        }
        pad["devices"] = devices.into();
        if let Some(drawn) = drawn {
            pad["switch"] = points(drawn);
        }
        pads.push(pad);
    }
    Ok(Some(json!({ "pads": pads })))
}

/// Every device that the rack's pads have, the racks inside included.
pub fn devices(rack: &Value) -> Vec<&Value> {
    let mut out = Vec::new();
    for pad in list(rack, "pads") {
        out.extend(list(pad, "devices"));
        if yes(pad, "rack") {
            out.extend(devices(&pad["rack"]));
        }
    }
    out
}

/// The sample files that the rack plays.
pub fn files(rack: &Value) -> Vec<&str> {
    let mut out = Vec::new();
    for pad in list(rack, "pads") {
        if yes(pad, "simpler") {
            out.push(text(&pad["simpler"], "file"));
        }
        if yes(pad, "rack") {
            out.extend(files(get(pad, "rack")));
        }
    }
    out
}
