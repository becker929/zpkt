//! What a device of Live's is set to, read from its part of a set (`native.read`).

use std::collections::HashMap;

use serde_json::Value;

use crate::Num;
use crate::compressor::Compressor;
use crate::device::Settings;
use crate::eq8::{Band, Eq8};
use crate::utility::Utility;

const ALL_DRY: f64 = 1e-9;

/// The device's own part of a set: each value by where it is (`Bands.0/ParameterA/Freq`).
#[derive(Clone, Debug)]
pub struct Dev {
    pub tag: String,
    values: HashMap<String, String>,
}

impl Dev {
    pub fn parse(xml: &str) -> Result<Dev, String> {
        let document = roxmltree::Document::parse(xml).map_err(|why| why.to_string())?;
        let root = document.root_element();
        let mut values = HashMap::new();
        gather(root, "", &mut values);
        Ok(Dev { tag: root.tag_name().name().to_owned(), values })
    }

    /// Set what an envelope moves, as the set would hold it.
    pub fn put(&mut self, path: &str, value: &Value) {
        let text = match value {
            Value::String(text) => text.clone(),
            Value::Number(number) if number.is_f64() => format!("{:?}", number.as_f64().unwrap_or_default()),
            other => other.to_string(),
        };
        self.values.insert(path.to_owned(), text);
    }

    pub(crate) fn text(&self, path: &str) -> Option<&str> {
        self.values.get(path).map(String::as_str)
    }

    pub(crate) fn on(&self, path: &str) -> bool {
        self.text(path) == Some("true")
    }

    /// None: it does not read as a number, and Live knows what it means.
    pub(crate) fn number(&self, path: &str, default: f64) -> Option<f64> {
        self.text(path).map_or(Some(default), |text| text.trim().parse().ok())
    }

    pub(crate) fn choice(&self, path: &str, default: i64) -> Option<i64> {
        self.text(path).map_or(Some(default), |text| text.trim().parse().ok())
    }

    /// Does it listen to another track?
    pub(crate) fn keyed(&self) -> bool {
        let target = self.text("SideChain/RoutedInput/Routable/Target");
        self.on("SideChain/OnOff") && target.is_some_and(|target| target != "AudioIn/None")
    }

    fn bands(&self, side: &str) -> Option<Vec<Band>> {
        let mut out = Vec::new();
        for number in 0..8 {
            let at = |name: &str| format!("Bands.{number}/{side}/{name}");
            if self.on(&at("IsOn")) {
                out.push(Band {
                    number,
                    mode: self.choice(&at("Mode"), 3)?,
                    freq: self.number(&at("Freq"), 1000.0)?,
                    gain: self.number(&at("Gain"), 0.0)?,
                    q: self.number(&at("Q"), 1.0 / 2f64.sqrt())?,
                });
            }
        }
        Some(out)
    }

    /// What the device is set to; None where the renderer leaves it to Live.
    pub fn read(&self) -> Option<Settings> {
        match self.tag.as_str() {
            "Eq8" => self.eq8().map(Settings::Eq8),
            "StereoGain" => self.utility().map(Settings::StereoGain),
            "Compressor2" => self.compressor().map(Settings::Compressor2),
            "Saturator" => self.dry_saturator().then_some(Settings::Saturator { wet: 0.0 }),
            _ => None,
        }
    }

    fn eq8(&self) -> Option<Eq8> {
        if self.text("Precision").unwrap_or("0") != "0" {
            return None; // oversampling: not measured
        }
        let channels = self.choice("Mode", 0)?;
        let eq = Eq8 {
            channels,
            scale: self.number("Scale", 1.0)?,
            gain_db: self.number("GlobalGain", 0.0)?,
            adaptive: self.on("AdaptiveQ"),
            factor: self.number("AdaptiveQFactor", 1.12)?,
            shelves: self.on("AdaptiveQAffectsShelves"),
            legacy: self.on("Live8ShelfScaleLegacyMode"),
            bands: self.bands("ParameterA")?,
            bands_b: if channels == 0 { Vec::new() } else { self.bands("ParameterB")? },
        };
        eq.known().then_some(eq)
    }

    fn utility(&self) -> Option<Utility> {
        let channels = self.choice("ChannelMode", 1)?;
        if self.on("LegacyMode") || !(0..=3).contains(&channels) {
            return None; // not measured
        }
        Some(Utility {
            dc: self.on("DcFilter"),
            invert_l: self.on("PhaseInvertL"),
            invert_r: self.on("PhaseInvertR"),
            channels,
            width: Num::One(self.number("StereoWidth", 1.0)?),
            ms_on: self.on("MidSideBalanceOn"),
            ms: Num::One(self.number("MidSideBalance", 1.0)?),
            mono: self.on("Mono"),
            bass_mono: self.on("BassMono"),
            bass_freq: self.number("BassMonoFrequency", 120.0)?,
            balance: Num::One(self.number("Balance", 0.0)?),
            gain: Num::One(self.number("Gain", 1.0)?),
            mute: self.on("Mute"),
        })
    }

    /// Only a Saturator that is all dry: it passes its input on untouched, whatever its curve is set to.
    fn dry_saturator(&self) -> bool {
        self.number("DryWet", 1.0).is_some_and(|wet| (0.0..=ALL_DRY).contains(&wet))
            && !self.on("PreDcFilter")
            && self.number("PostDrive", 0.0) == Some(0.0)
            && self.text("PostClip").unwrap_or("0") == "0"
    }

    /// A Compressor in peak or RMS mode, listening to its own input or to another track. The rest is Live's.
    fn compressor(&self) -> Option<Compressor> {
        let model = self.choice("Model", 1)?;
        if !(0..=1).contains(&model) || !self.on("LogEnvelope") || self.on("AutoReleaseControlOnOff") {
            return None;
        }
        if self.on("SideListen") || self.on("Live8LegacyMode") {
            return None;
        }
        let keyed = self.on("SideChain/OnOff");
        let nothing = "AudioIn/None";
        let routed = self.text("SideChain/RoutedInput/Routable/Target").unwrap_or(nothing) != nothing;
        let plain =
            self.number("SideChain/DryWet", 1.0)? == 1.0 && self.number("SideChain/RoutedInput/Volume", 1.0)? == 1.0;
        let look = self.choice("LookAhead", 0)?;
        let filtered = self.on("SideChainEq_On");
        if (keyed && routed && !plain)
            || !(0..=2).contains(&look)
            || (filtered && self.choice("SideChainEq_Mode", 5)? != 5)
        {
            return None; // not measured
        }
        Some(Compressor {
            threshold: Num::One(self.number("Threshold", 1.0)?),
            ratio: Num::One(self.number("Ratio", 4.0)?),
            attack: self.number("Attack", 1.0)?,
            release: self.number("Release", 30.0)?,
            knee: self.number("Knee", 6.0)?,
            peak: model == 0,
            look: look as usize,
            gain: Num::One(self.number("Gain", 0.0)?),
            makeup: self.on("GainCompensation"),
            wet: self.number("DryWet", 1.0)?,
            key_cut: if filtered {
                Some([self.number("SideChainEq_Freq", 80.0)?, self.number("SideChainEq_Q", 1.0 / 2f64.sqrt())?])
            } else {
                None
            },
            keyed,
        })
    }
}

/// The value of each element, by its path from the device: its `Manual`'s, or its own. Of elements with one name the
/// first counts.
fn gather(of: roxmltree::Node, at: &str, values: &mut HashMap<String, String>) {
    for node in of.children().filter(roxmltree::Node::is_element) {
        let name = node.tag_name().name();
        let path = if at.is_empty() { name.to_owned() } else { format!("{at}/{name}") };
        if values.contains_key(&path) {
            continue;
        }
        let manual = node.children().find(|child| child.has_tag_name("Manual")).unwrap_or(node);
        if let Some(value) = manual.attribute("Value") {
            values.insert(path.clone(), value.to_owned());
        }
        gather(node, &path, values);
    }
}
