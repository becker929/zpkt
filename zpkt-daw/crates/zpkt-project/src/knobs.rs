//! The knobs of a song's plug-ins, by name.
//!
//! Only a plug-in can say what its knobs are called and show. Who can open one hands that in (`read_by`); this crate opens
//! none. What it said is kept, so a list is there at once the next time, with the plug-in closed.

use std::path::Path;
use std::sync::OnceLock;

use zpkt_base::plan::rack_devices;
use zpkt_base::project::{PLUGIN_KINDS, get, list, number, text};
use zpkt_base::scale::Scale;
use zpkt_base::{Error, Project, Result, Value};

use crate::substitute;

type Reader = Box<dyn Fn(&Value, &Path) -> Result<Value> + Send + Sync>;

static READER: OnceLock<Reader> = OnceLock::new();

/// Say who reads the knobs of a device, given it and the folder of the song's blobs.
pub fn read_by(reader: impl Fn(&Value, &Path) -> Result<Value> + Send + Sync + 'static) {
    let _ = READER.set(Box::new(reader));
}

/// Can anybody here open a plug-in?
pub fn readable() -> bool {
    READER.get().is_some()
}

/// One knob of a plug-in, as the song's saved state has it.
#[derive(Clone, Debug, PartialEq)]
pub struct Knob {
    /// The plug-in's own number for it.
    pub param: i64,
    pub name: String,
    /// Which part of the plug-in it is on, where the plug-in says so.
    pub group: String,
    /// Where it stands, from 0 to 1.
    pub value: f64,
    pub shows: String,
    pub scale: Scale,
}

impl Knob {
    /// May its name and what it shows be told? Not of a knob that shows a name that somebody gave.
    pub fn is_told(&self) -> bool {
        let own = words(&self.called()).iter().any(|word| OWN.contains(&word.as_str()));
        !own && (self.scale.has_numbers() || self.scale.names().count() <= MOST_NAMES)
    }

    /// Its name, and its part of the plug-in.
    pub fn called(&self) -> String {
        if self.group.is_empty() { self.name.clone() } else { format!("{} ({})", self.name, self.group) }
    }
}

/// Every knob of a plug-in.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Knobs {
    /// The plug-in's name.
    pub of: String,
    pub all: Vec<Knob>,
    /// So many more parameters are not for people.
    pub less: usize,
}

/// Ask for a device's knobs, where the song has them now: its saved state, and what is turned since.
pub fn of(device: &Value, blobs: &Path) -> Result<Knobs> {
    let name = text(device, "name");
    if text(device, "kind") == "au" {
        return Err(Error(format!("{name} is an Audio Unit, and zpkt opens only VST2 and VST3 plug-ins")));
    }
    if !is_plugin(device) {
        return Err(Error(format!("{name} is no plug-in, so it has no knobs here")));
    }
    let reader = READER.get().ok_or_else(|| Error("nobody here can open a plug-in to read its knobs".into()))?;
    let mut out = read(name, &reader(device, blobs)?);
    for turned in list(device, "knobs") {
        let param = get(turned, "param").as_i64();
        if let Some(knob) = out.all.iter_mut().find(|knob| Some(knob.param) == param) {
            (knob.value, knob.shows) = (number(turned, "value"), text(turned, "shows").to_owned());
        }
    }
    Ok(out)
}

/// The list as it was written down.
pub fn read(name: &str, held: &Value) -> Knobs {
    let one = |row: &Value| Knob {
        param: get(row, "param").as_i64().unwrap_or(-1),
        name: text(row, "name").to_owned(),
        group: text(row, "group").to_owned(),
        value: number(row, "value"),
        shows: text(row, "shows").to_owned(),
        scale: Scale::from_json(get(row, "scale")),
    };
    let less = get(held, "less").as_u64().unwrap_or_default() as usize;
    Knobs { of: name.to_owned(), all: list(held, "knobs").iter().map(one).collect(), less }
}

/// Words as they are compared: letters and digits, small.
fn words(text: &str) -> Vec<String> {
    let split = text.split(|ch: char| !ch.is_alphanumeric()).filter(|word| !word.is_empty());
    split.map(str::to_lowercase).collect()
}

/// A plug-in with no more knobs than this is told whole.
const FEW: usize = 16;
/// A knob with more names than this to choose from shows somebody's own: presets, wavetables, samples.
const MOST_NAMES: usize = 24;
/// Words in the names of knobs that show such names.
const OWN: [&str; 11] =
    ["preset", "presets", "program", "patch", "bank", "wavetable", "table", "sample", "file", "user", "name"];
/// Words of a message that name no knob: "a bit less drive on it" is not about a Bit or an On.
const SMALL: [&str; 22] = [
    "a", "an", "and", "at", "bit", "by", "down", "in", "it", "its", "less", "little", "more", "of", "off", "on", "out",
    "the", "to", "too", "turn", "up",
];
/// What somebody says, and the beginnings of the names of knobs that it is about.
const MEANT: [(&str, &str); 10] = [
    ("loud louder quiet quieter volume level", "output out gain level volume master"),
    ("bright brighter dark darker open close closed dull muffled filter", "cutoff freq filter tone high"),
    (
        "dirt dirty dirtier grit gritty crunch crunchy distort distortion saturate saturation hot hard harder",
        "drive amount satur dist crush",
    ),
    ("punch punchy punchier snap snappy click hit", "attack punch pump transient"),
    ("long longer short shorter tail ring tight tighter", "decay release sustain size time"),
    ("wet wetter dry drier subtle strong stronger", "mix dry wet amount"),
    ("wide wider narrow narrower stereo", "width spread stereo"),
    ("wobble wobbly wobbles vibrato tremolo", "lfo rate depth"),
    ("squash squashed compress compression pumping", "threshold ratio attack release"),
    ("fat fatter thick thicker thin thinner", "unison detune sub voices drive"),
];
const COMMON: [&str; 10] =
    ["drive", "mix", "output", "threshold", "ratio", "attack", "release", "cutoff", "tone", "amount"];

impl Knobs {
    /// The knobs that a message may be about, for who has to know them by name and may not have them all: those that it
    /// names or means, those of `turned`, and a few that most messages are about, the likeliest first. None shows a name that somebody gave.
    pub fn about(&self, said: &str, turned: &[i64]) -> Vec<&Knob> {
        let all: Vec<&Knob> = self.all.iter().filter(|knob| knob.is_told()).collect();
        if all.len() <= FEW {
            return all;
        }
        let said: Vec<String> = words(said).into_iter().filter(|word| !SMALL.contains(&word.as_str())).collect();
        let meant: Vec<&str> = MEANT
            .iter()
            .filter(|(spoken, _)| spoken.split(' ').any(|word| said.iter().any(|said| said == word)))
            .flat_map(|(_, names)| names.split(' '))
            .collect();
        let worth = |knob: &Knob| -> usize {
            let (name, group) = (words(&knob.name), words(&knob.group));
            let spoken = |of: &[String]| {
                let same =
                    |word: &&String| said.iter().any(|said| said == *word || word.len() > 3 && said.starts_with(*word));
                of.iter().filter(same).filter(|word| word.len() > 1).count()
            };
            let begins = |with: &[&str]| name.iter().any(|word| with.iter().any(|with| word.starts_with(with)));
            8 * spoken(&name)
                + 4 * spoken(&group)
                + 6 * usize::from(turned.contains(&knob.param))
                + 3 * usize::from(begins(&meant))
                + usize::from(begins(&COMMON))
        };
        let mut found: Vec<(usize, usize)> =
            all.iter().enumerate().map(|(at, knob)| (worth(knob), at)).filter(|(worth, _)| *worth > 0).collect();
        if found.is_empty() {
            return all.into_iter().take(FEW).collect(); // names that say nothing: "al", "at"
        }
        found.sort_by_key(|(worth, at)| (usize::MAX - worth, *at));
        found.truncate(FEW);
        found.into_iter().map(|(_, at)| all[at]).collect()
    }

    pub fn by_number(&self, param: i64) -> Option<&Knob> {
        self.all.iter().find(|knob| knob.param == param)
    }

    /// The knob that these words name: by all of its name, with or without its part, or by words that no other knob has.
    /// `param12` is the knob with that number.
    pub fn find(&self, said: &str) -> Result<&Knob> {
        if let Some(param) = param_of(said) {
            return self.by_number(param).ok_or_else(|| Error(format!("{} has no knob {said}", self.of)));
        }
        let wanted = words(said);
        let is = |of: &dyn Fn(&Knob) -> String| -> Vec<&Knob> {
            self.all.iter().filter(|knob| words(&of(knob)) == wanted).collect()
        };
        let whole = |knob: &Knob| format!("{} {}", knob.group, knob.name);
        // "Mix -" and "Mix +" have the same words.
        let to_the_letter: Vec<&Knob> = self.all.iter().filter(|knob| knob.name == said.trim()).collect();
        for found in [to_the_letter, is(&|knob| knob.name.clone()), is(&whole), is(&Knob::called)] {
            match found[..] {
                [] => {}
                [one] => return Ok(one),
                _ => return Err(self.which(said, &found)),
            }
        }
        if wanted.is_empty() {
            return Err(Error(format!("{said:?} names no knob")));
        }
        let near = self.like(said);
        match near[..] {
            [] => Err(Error(format!("{} has no knob {said:?}{}", self.of, self.some()))),
            [one] => Ok(one),
            _ => Err(self.which(said, &near)),
        }
    }

    /// Every knob that has all of these words, or the beginnings of them.
    pub fn like(&self, said: &str) -> Vec<&Knob> {
        let wanted = words(said);
        let has = |knob: &&Knob| {
            let its = words(&format!("{} {}", knob.group, knob.name));
            wanted.iter().all(|word| its.iter().any(|its| its.starts_with(word)))
        };
        self.all.iter().filter(has).collect()
    }

    fn which(&self, said: &str, some: &[&Knob]) -> Error {
        let same = some.windows(2).all(|two| two[0].called() == two[1].called());
        let named = |knob: &&Knob| {
            if same { format!("param{} ({})", knob.param, knob.called()) } else { knob.called() }
        };
        let shown: Vec<String> = some.iter().take(8).map(named).collect();
        let more = if some.len() > 8 { format!(" and {} more", some.len() - 8) } else { String::new() };
        Error(format!("{} has {} knobs for {said:?}: {}{more}", self.of, some.len(), shown.join(", ")))
    }

    fn some(&self) -> String {
        let names: Vec<String> = self.all.iter().take(12).map(Knob::called).collect();
        let more = if self.all.len() > 12 { ", ..." } else { "" };
        if names.is_empty() { ": it names none".into() } else { format!(". It has {}{more}", names.join(", ")) }
    }
}

/// `param12` as 12.
pub fn param_of(field: &str) -> Option<i64> {
    let digits = field.trim().strip_prefix("param")?;
    (!digits.is_empty() && digits.bytes().all(|byte| byte.is_ascii_digit())).then(|| digits.parse().ok()).flatten()
}

pub fn is_plugin(device: &Value) -> bool {
    PLUGIN_KINDS.contains(&text(device, "kind"))
}

/// A plug-in that is heard on a track, and what it stands in for, if it does.
pub struct Heard {
    pub device: Value,
    pub instead: Option<Value>,
}

impl Heard {
    /// Does somebody mean it with this name or place?
    pub fn is_called(&self, key: &str) -> bool {
        let is = |device: &Value| {
            text(device, "name") == key || get(device, "index").as_i64().is_some_and(|index| index.to_string() == key)
        };
        is(&self.device) || self.instead.as_ref().is_some_and(is)
    }

    /// What it is written as in an edit's line: its name, or its place where another one on the track has that name too.
    pub fn key(&self, all: &[Heard]) -> String {
        let name = text(&self.device, "name");
        let same = all.iter().filter(|one| text(&one.device, "name") == name).count();
        if same > 1 { get(&self.device, "index").to_string() } else { name.to_owned() }
    }

    /// Its name, and that of what it stands in for.
    pub fn called(&self) -> String {
        let name = text(&self.device, "name");
        self.instead.as_ref().map_or_else(|| name.to_owned(), |of| format!("{name} (for {})", text(of, "name")))
    }
}

/// The plug-ins that are heard on a track: its own, also those on the pads of its Drum Racks, and the stand-ins.
pub fn heard(project: &Project, track: &Value) -> Result<Vec<Heard>> {
    let mut out = Vec::new();
    for device in list(track, "devices") {
        let stands = substitute::plugins_for(project, text(track, "name"), device)?;
        if stands.is_empty() {
            let its = std::iter::once(device).chain(rack_devices(get(device, "rack")));
            out.extend(its.filter(|one| is_plugin(one)).map(|one| Heard { device: one.clone(), instead: None }));
        }
        out.extend(stands.into_iter().map(|made| Heard { device: made, instead: Some(device.clone()) }));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn some() -> Knobs {
        let row =
            |param: i64, group: &str, name: &str| json!({"param": param, "group": group, "name": name, "value": 0.5});
        read(
            "toy",
            &json!({"less": 2, "knobs": [
                row(0, "", "Drive"), row(1, "Osc A", "Level"), row(2, "Osc B", "Level"), row(3, "Filter 1", "Freq"),
                row(4, "", "Drive Mix"), row(5, "", "Mix +"), row(6, "", "Mix -"), row(7, "", "Out"), row(8, "", "Out"),
            ]}),
        )
    }

    #[test]
    fn only_what_a_message_is_about_is_told_of_a_big_plug_in() {
        let mut rows: Vec<Value> = (0..200).map(|n| json!({"param": n, "name": format!("Macro {n}")})).collect();
        rows.extend((200..204).map(|n| json!({"param": n, "name": format!("Bit Inverter Bit {n}"), "group": "On"})));
        for (param, group, name) in [
            (300, "Filter 1", "Freq"),
            (301, "Filter 1", "Res"),
            (302, "Env 1", "Attack"),
            (303, "", "Preset"),
            (304, "LFO 1", "Rate"),
            (305, "Osc A", "Wavetable Pos"),
        ] {
            rows.push(json!({"param": param, "group": group, "name": name}));
        }
        let knobs = read("big", &json!({"knobs": rows}));
        let about = |said: &str, turned: &[i64]| -> Vec<i64> {
            knobs.about(said, turned).iter().map(|knob| knob.param).collect()
        };
        assert_eq!(about("open the filter on the lead", &[]), [300, 301, 302]);
        assert_eq!(about("a bit less attack on it", &[]), [302]);
        assert_eq!(about("the lfo rate twice as fast", &[7]), [304, 7, 302]);
        assert_eq!(about("load another preset with a wavetable", &[]), [302]);
        assert_eq!(some().about("anything", &[]).len(), 9);
    }

    #[test]
    fn a_knob_is_named_by_words_that_only_it_has() {
        let knobs = some();
        for (said, param) in [
            ("drive", 0),
            ("Drive Mix", 4),
            ("osc a level", 1),
            ("Level (Osc B)", 2),
            ("filter freq", 3),
            ("Mix -", 6),
            ("param8", 8),
            ("frequ", -1),
        ] {
            let found = knobs.find(said);
            assert_eq!(found.map_or(-1, |knob| knob.param), param, "{said}");
        }
        let said = |words: &str| knobs.find(words).unwrap_err().0;
        assert_eq!(said("level"), "toy has 2 knobs for \"level\": Level (Osc A), Level (Osc B)");
        assert_eq!(said("out"), "toy has 2 knobs for \"out\": param7 (Out), param8 (Out)");
        assert!(said("cutoff").starts_with("toy has no knob \"cutoff\". It has Drive, Level (Osc A)"));
        assert_eq!(said("param9"), "toy has no knob param9");
    }
}
