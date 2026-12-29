//! What a device of Live's is set to, and whether the renderer follows its envelopes (`zpkt.daw.native`: `read` and
//! `follows`; the sound itself is in zpkt-dsp).

use serde_json::{Value, json};
use zpkt_base::project::{get, list, text, yes};
use zpkt_base::{Error, Result, project::dict};

use crate::py;
use crate::xml::{Elem, setting};

/// `1.0 / math.sqrt(2.0)`, a band's Q where nothing else is said. `FRAC_1_SQRT_2` is another number in its last bit.
pub const ROOT_HALF: f64 = 1.0 / std::f64::consts::SQRT_2;
const ALL_DRY: f64 = 1e-9;

fn on(dev: Elem, path: &str) -> bool {
    setting(dev, path, "false") == "true"
}

fn number(dev: Elem, path: &str, default: f64) -> Result<f64> {
    let held = setting(dev, path, "");
    if held.is_empty() && dev.find(path).is_none_or(|e| e.find("Manual").unwrap_or(e).get("Value").is_none()) {
        return Ok(default);
    }
    py::finite(held)
}

fn choice(dev: Elem, path: &str, default: &str) -> Result<i64> {
    py::int(setting(dev, path, default))
}

/// What the device is set to, as project.json holds it; None where the renderer has no version of it, or it is set to
/// something that was not measured, or that does not read as a number.
pub fn read(dev: Elem) -> Option<Value> {
    let read = match dev.tag() {
        "Eq8" => eq8(dev),
        "StereoGain" => utility(dev),
        "Saturator" => saturator(dev),
        "Compressor2" => compressor(dev),
        _ => return None,
    };
    read.ok().flatten()
}

fn bands(dev: Elem, side: &str) -> Result<Vec<Value>> {
    let mut out = Vec::new();
    for i in 0..8 {
        let at = |name: &str| format!("Bands.{i}/{side}/{name}");
        if on(dev, &at("IsOn")) {
            out.push(json!({
                "mode": choice(dev, &at("Mode"), "3")?,
                "freq": number(dev, &at("Freq"), 1000.0)?,
                "gain": number(dev, &at("Gain"), 0.0)?,
                "q": number(dev, &at("Q"), ROOT_HALF)?,
            }));
        }
    }
    Ok(out)
}

fn eq8(dev: Elem) -> Result<Option<Value>> {
    if setting(dev, "Precision", "0") != "0" {
        return Ok(None); // oversampling: not measured
    }
    let channels = choice(dev, "Mode", "0")?;
    if !(0..=2).contains(&channels) {
        return Ok(None);
    }
    let first = bands(dev, "ParameterA")?;
    let second = if channels == 0 { Vec::new() } else { bands(dev, "ParameterB")? };
    let value = |band: &Value, key: &str| band[key].as_f64().unwrap_or_default();
    let known = |band: &Value| {
        (0.0..=7.0).contains(&value(band, "mode")) && value(band, "q") > 0.0 && value(band, "freq") > 0.0
    };
    if !first.iter().chain(&second).all(known) {
        return Ok(None);
    }
    Ok(Some(dict([
        ("device", "Eq8".into()),
        ("channels", channels.into()),
        ("scale", number(dev, "Scale", 1.0)?.into()),
        ("gain_db", number(dev, "GlobalGain", 0.0)?.into()),
        ("adaptive", on(dev, "AdaptiveQ").into()),
        ("factor", number(dev, "AdaptiveQFactor", 1.12)?.into()),
        ("shelves", on(dev, "AdaptiveQAffectsShelves").into()),
        ("legacy", on(dev, "Live8ShelfScaleLegacyMode").into()),
        ("bands", first.into()),
        ("bands_b", second.into()),
    ])))
}

fn utility(dev: Elem) -> Result<Option<Value>> {
    if on(dev, "LegacyMode") {
        return Ok(None); // not measured
    }
    let channels = choice(dev, "ChannelMode", "1")?;
    if !(0..=3).contains(&channels) {
        return Ok(None);
    }
    Ok(Some(dict([
        ("device", "StereoGain".into()),
        ("dc", on(dev, "DcFilter").into()),
        ("invert_l", on(dev, "PhaseInvertL").into()),
        ("invert_r", on(dev, "PhaseInvertR").into()),
        ("channels", channels.into()),
        ("width", number(dev, "StereoWidth", 1.0)?.into()),
        ("ms_on", on(dev, "MidSideBalanceOn").into()),
        ("ms", number(dev, "MidSideBalance", 1.0)?.into()),
        ("mono", on(dev, "Mono").into()),
        ("bass_mono", on(dev, "BassMono").into()),
        ("bass_freq", number(dev, "BassMonoFrequency", 120.0)?.into()),
        ("balance", number(dev, "Balance", 0.0)?.into()),
        ("gain", number(dev, "Gain", 1.0)?.into()),
        ("mute", on(dev, "Mute").into()),
    ])))
}

/// Only a Saturator that is all dry: it passes its input on untouched, whatever its curve is set to.
fn saturator(dev: Elem) -> Result<Option<Value>> {
    let wet = number(dev, "DryWet", 1.0)?;
    if !(0.0..=ALL_DRY).contains(&wet)
        || on(dev, "PreDcFilter")
        || number(dev, "PostDrive", 0.0)? != 0.0
        || setting(dev, "PostClip", "0") != "0"
    {
        return Ok(None);
    }
    Ok(Some(json!({"device": "Saturator", "wet": wet})))
}

/// A Compressor in peak or RMS mode, listening to its own input or to another track. The rest is Live's.
fn compressor(dev: Elem) -> Result<Option<Value>> {
    let model = choice(dev, "Model", "1")?;
    if !(0..=1).contains(&model) || !on(dev, "LogEnvelope") || on(dev, "AutoReleaseControlOnOff") {
        return Ok(None);
    }
    let keyed = on(dev, "SideChain/OnOff");
    if on(dev, "SideListen") || on(dev, "Live8LegacyMode") {
        return Ok(None);
    }
    let routed = setting(dev, "SideChain/RoutedInput/Routable/Target", "AudioIn/None") != "AudioIn/None";
    let plain =
        number(dev, "SideChain/DryWet", 1.0)? == 1.0 && number(dev, "SideChain/RoutedInput/Volume", 1.0)? == 1.0;
    if keyed && routed && !plain {
        return Ok(None); // the key mixed with the input, or with a gain of its own: not measured
    }
    let look = choice(dev, "LookAhead", "0")?;
    let filtered = on(dev, "SideChainEq_On");
    if !(0..=2).contains(&look) || (filtered && choice(dev, "SideChainEq_Mode", "5")? != 5) {
        return Ok(None);
    }
    let key_cut = if filtered {
        json!([number(dev, "SideChainEq_Freq", 80.0)?, number(dev, "SideChainEq_Q", ROOT_HALF)?])
    } else {
        Value::Null
    };
    let mut out = dict([
        ("device", "Compressor2".into()),
        ("threshold", number(dev, "Threshold", 1.0)?.into()),
        ("ratio", number(dev, "Ratio", 4.0)?.into()),
        ("attack", number(dev, "Attack", 1.0)?.into()),
        ("release", number(dev, "Release", 30.0)?.into()),
        ("knee", number(dev, "Knee", 6.0)?.into()),
        ("peak", (model == 0).into()),
        ("look", look.into()),
        ("gain", number(dev, "Gain", 0.0)?.into()),
        ("makeup", on(dev, "GainCompensation").into()),
        ("wet", number(dev, "DryWet", 1.0)?.into()),
        ("key_cut", key_cut),
    ]);
    if keyed {
        out["keyed"] = true.into(); // only then, so that one that hears itself keeps the name it had in the cache
    }
    Ok(Some(out))
}

/// Does the renderer know how this number of the device glides (`native.scale`)?
fn scaled(tag: &str, path: &str) -> bool {
    match tag {
        "StereoGain" => matches!(path, "Gain" | "StereoWidth" | "Balance" | "MidSideBalance"),
        "Eq8" => {
            let band = || {
                let (number, rest) = path.strip_prefix("Bands.")?.split_once('/')?;
                let (side, knob) = rest.split_once('/')?;
                let one = number.len() == 1 && number.as_bytes()[0].is_ascii_digit();
                Some(one && matches!(side, "ParameterA" | "ParameterB") && matches!(knob, "Gain" | "Freq" | "Q"))
            };
            matches!(path, "GlobalGain" | "Scale") || band() == Some(true)
        }
        _ => false,
    }
}

/// Is the envelope one that the Compressor's rule was measured on (`native.eases`)?
fn eases(events: &[Value], tempo: f64) -> bool {
    let gap = 0.010 * tempo / 60.0;
    let number = |value: &Value| py::Num::read(value).map_or(0.0, py::Num::get);
    let points: Vec<(f64, f64)> = events.iter().map(|e| (number(&e[0]), number(&e[1]))).collect();
    (1..points.len()).all(|i| {
        let ((beat, value), (before, was)) = (points[i], points[i - 1]);
        let apart = beat - before;
        let next = points.get(i + 1);
        !((0.0 < apart && apart < gap && (value != was || next.is_some()))
            || (apart == 0.0 && i >= 2 && points[i - 2].0 == beat)
            || (apart == 0.0 && value != was && next.is_some_and(|next| next.1 != value)))
    })
}

/// Can the renderer play this device of Live's with these envelopes on its settings (its own switch aside)?
pub fn follows(dev: Elem, moves: &[Value], tempo: f64) -> Result<bool> {
    if !matches!(dev.tag(), "Eq8" | "StereoGain" | "Saturator" | "Compressor2") {
        return Ok(false);
    }
    let Some(paths) = moves.iter().map(|m| get(m, "path").as_str()).collect::<Option<Vec<_>>>() else {
        return Ok(false);
    };
    let glides = || moves.iter().filter(|m| !yes(m, "step"));
    if dev.tag() == "Compressor2" {
        let eased = |m: &Value| matches!(text(m, "path"), "Threshold" | "Ratio" | "Gain");
        if glides().any(|m| !eased(m) || !eases(list(m, "events"), tempo)) {
            return Ok(false);
        }
        let level = glides().any(|m| text(m, "path") != "Gain");
        if level && choice(dev, "LookAhead", "0")? != 0 && on(dev, "GainCompensation") {
            return Ok(false); // with lookahead and makeup, what moves the level is not measured
        }
    } else if glides().any(|m| !scaled(dev.tag(), text(m, "path"))) {
        return Ok(false);
    }
    let mut at = dev.copied();
    let beat = |event: &Value| py::Num::read(&event[0]).map_or(0.0, py::Num::get);
    let mut beats: Vec<f64> = moves.iter().flat_map(|m| list(m, "events")).map(beat).collect();
    beats.sort_by(f64::total_cmp);
    beats.dedup();
    for now in beats {
        for (one, path) in moves.iter().zip(&paths) {
            let Some(manual) = at.root().find(&format!("{path}/Manual")).map(|found| found.at) else {
                return Ok(false);
            };
            if let Some(event) = list(one, "events").iter().rfind(|event| beat(event) <= now) {
                at.set(manual, "Value", &py::as_set(&event[1]));
            }
        }
        if read(at.root()).is_none() {
            return Ok(false);
        }
    }
    Ok(true)
}

/// The plug-ins whose parameter envelopes the renderer plays, each with the parameters that take a new value at once
/// (`host.PARAMS`, where it is said how they were found).
pub const PARAMS: [(&str, &[i64]); 5] = [
    ("ValhallaSupermassive (vst2)", &[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]),
    ("ValhallaSupermassive (vst3)", &[48, 49, 51, 52, 54, 55, 56, 57, 1567, 1568, 1569, 1570]),
    ("kHs Transient Shaper (vst3)", &[0, 1, 2, 3]),
    ("SSL Native FlexVerb (vst2)", &[0, 1, 4, 5, 7, 8, 9, 10, 12, 13, 14, 15, 26, 29, 33, 37, 42]),
    ("Decapitator (vst2)", &[2]),
];

/// Does the renderer play these envelopes on a hosted plug-in's parameters (`host.follows`)?
pub fn plugin_follows(device: &Value, moves: &[Value]) -> bool {
    let name = format!("{} ({})", text(device, "name"), text(device, "kind"));
    let known = PARAMS.iter().find(|(known, _)| *known == name).map_or(&[][..], |(_, params)| params);
    let whole = |m: &Value| !yes(m, "range") || py::same(&m["range"], &json!([0.0, 1.0]));
    !moves.is_empty()
        && moves.iter().all(|m| {
            get(m, "param").as_i64().is_some_and(|param| known.contains(&param))
                && (text(device, "kind") == "vst3" || whole(m))
        })
}

/// Write a value into a setting (`parts._put`).
pub fn put(tree: &mut crate::xml::Tree, path: &str, value: &Value) -> Result<()> {
    let root = tree.root();
    let found = root.find(path).ok_or_else(|| Error(format!("the model of {} has no {path}", root.tag())))?;
    let at = found.find("Manual").unwrap_or(found).at;
    tree.set(at, "Value", &py::as_set(value));
    Ok(())
}
