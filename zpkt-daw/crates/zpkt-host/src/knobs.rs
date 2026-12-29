//! A plug-in's knobs: what each is called, what it shows, and which place of its way is which value.
//!
//! The sound of a plug-in needs none of that, and what a render opens is not touched here. A plug-in is opened once more for
//! it, in a process of its own (`ask`), which ends when it has answered. There its other half is made too, the controller of
//! a VST3, and every knob is turned to see what it shows. So nothing that a render holds ever hears of it.

use std::ffi::c_void;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use zpkt_base::json::{Map, Value, json};
use zpkt_base::project::{get, list, number, text, yes};
use zpkt_base::scale::{LOOKS, Scale};
use zpkt_base::{Error, Result, shown};

use crate::com::{self, OK, call};
use crate::compare::{apart_db, piece};
use crate::crew::end;
use crate::line::{self, Line, done, failed};
use crate::model::{Event, Sound, no, silence};
use crate::plugin::{Clock, Plugin, give_vst2, heard, settle, sides};
use crate::steps::BLOCK;
use crate::system;
use crate::vst2::Vst2;
use crate::vst3::{Vst3, asked};

/// Raise it when more is read, or in another way: what was written down before is then read again.
pub const VERSION: i64 = 4;
/// The main run loop's time that a plug-in gets to take its state in and to know its knobs' names.
const TAKE_IN_S: f64 = 0.3;
/// No longer than this is a plug-in asked what its knobs show. The ones after that are known by name and place.
const LOOK_S: f64 = 6.0;
/// A plug-in that has not answered by then never will.
const PATIENCE: Duration = Duration::from_secs(60);
/// So many steps of a switch are each looked at.
const MOST_STEPS: usize = 1024;

const CAN_AUTOMATE: i32 = 1;
const READ_ONLY: i32 = 1 << 1;
const HIDDEN: i32 = 1 << 4;
const PROGRAMS: i32 = 1 << 15;

#[repr(C)]
struct ParameterInfo {
    id: u32,
    title: [u16; 128],
    short: [u16; 128],
    units: [u16; 128],
    steps: i32,
    default: f64,
    unit: i32,
    flags: i32,
}

#[repr(C)]
struct UnitInfo {
    id: i32,
    parent: i32,
    name: [u16; 128],
    programs: i32,
}

fn wide(raw: &[u16]) -> String {
    String::from_utf16_lossy(raw.split(|ch| *ch == 0).next().unwrap_or_default()).trim().to_owned()
}

/// One knob as the plug-in names it.
struct Knob {
    param: i64,
    name: String,
    group: String,
    label: String,
    /// So many steps between its two ends, where it says so: 1 for a switch.
    steps: Option<usize>,
    value: f64,
}

/// A plug-in that can be asked what its knobs show.
trait Panel {
    /// Its knobs, and how many more it has that are not for people.
    fn knobs(&mut self) -> (Vec<Knob>, usize);
    /// What a knob shows at this place, and the plug-in's own number for it.
    fn shows(&mut self, knob: &Knob, at: f64) -> (String, Option<f64>);
    /// Put a knob back that was turned to see what it shows.
    fn back(&mut self, _knob: &Knob) {}
}

struct Second(Vst2);

impl Panel for Second {
    fn knobs(&mut self) -> (Vec<Knob>, usize) {
        let all: Vec<Knob> = (0..self.0.params)
            .map(|param| {
                let ((name, label), value) = (self.0.param_name(param), f64::from(self.0.get(param)));
                Knob { param: param as i64, name, group: String::new(), label, steps: None, value }
            })
            .collect();
        for_people(all)
    }

    fn shows(&mut self, knob: &Knob, at: f64) -> (String, Option<f64>) {
        self.0.set(knob.param as usize, at as f32);
        (self.0.param_shown(knob.param as usize), None)
    }

    fn back(&mut self, knob: &Knob) {
        self.0.set(knob.param as usize, knob.value as f32);
    }
}

/// Knobs with a name, less those that stand for a MIDI controller (some makers' tools add 2080 of them).
fn for_people(all: Vec<Knob>) -> (Vec<Knob>, usize) {
    let count = all.len();
    let kept: Vec<Knob> =
        all.into_iter().filter(|knob| !knob.name.is_empty() && !knob.name.starts_with("MIDI CC ")).collect();
    let less = count - kept.len();
    (kept, less)
}

/// A VST3's controller, connected to its other half and told the state.
struct Third {
    _fx: Vst3,
    controller: *mut c_void,
    _handler: com::Held<()>,
}

impl Third {
    fn new(mut fx: Vst3, state: &[u8], own: &[u8]) -> Result<Third> {
        let (controller, component, made) = fx.controls()?;
        let handler = com::handler();
        call!(controller, 16, (*mut c_void) -> i32, handler.at());
        if made {
            let ends = [component, controller].map(|half| asked(half, &com::CONNECTION));
            if let [one, other] = ends
                && !one.is_null()
                && !other.is_null()
            {
                call!(one, 3, (*mut c_void) -> i32, other);
                call!(other, 3, (*mut c_void) -> i32, one);
            }
        }
        // What the set holds, or else what the plug-in starts with.
        let state = if state.is_empty() { fx.state() } else { state.to_vec() };
        let held = com::stream(state);
        call!(controller, 5, (*mut c_void) -> i32, held.at());
        if !own.is_empty() {
            let held = com::stream(own.to_vec());
            call!(controller, 6, (*mut c_void) -> i32, held.at());
        }
        Ok(Third { _fx: fx, controller, _handler: handler })
    }

    /// The names of the groups that its knobs are in.
    fn groups(&self) -> Vec<(i32, String)> {
        let units = asked(self.controller, &com::UNITS);
        if units.is_null() {
            return Vec::new();
        }
        let count = call!(units, 3, () -> i32).clamp(0, 4096);
        let one = |k: i32| {
            let mut info = UnitInfo { id: 0, parent: 0, name: [0; 128], programs: 0 };
            let got = call!(units, 4, (i32, *mut UnitInfo) -> i32, k, &raw mut info);
            // 0 is the plug-in itself.
            (got == OK && info.id != 0).then(|| (info.id, wide(&info.name)))
        };
        let found = (0..count).filter_map(one).collect();
        call!(units, 2, () -> u32);
        found
    }
}

impl Panel for Third {
    fn knobs(&mut self) -> (Vec<Knob>, usize) {
        let groups = self.groups();
        let count = call!(self.controller, 8, () -> i32).max(0);
        let mut left = 0;
        let mut all = Vec::new();
        for k in 0..count {
            let mut info = ParameterInfo {
                id: 0,
                title: [0; 128],
                short: [0; 128],
                units: [0; 128],
                steps: 0,
                default: 0.0,
                unit: 0,
                flags: 0,
            };
            let got = call!(self.controller, 9, (i32, *mut ParameterInfo) -> i32, k, &raw mut info);
            let hidden = info.flags & (READ_ONLY | HIDDEN | PROGRAMS) != 0 || info.flags & CAN_AUTOMATE == 0;
            if got != OK || hidden {
                left += 1;
                continue;
            }
            let title = wide(&info.title);
            all.push(Knob {
                param: i64::from(info.id),
                name: if title.is_empty() { wide(&info.short) } else { title },
                group: groups.iter().find(|(id, _)| *id == info.unit).map(|(_, name)| name.clone()).unwrap_or_default(),
                label: wide(&info.units),
                steps: usize::try_from(info.steps).ok().filter(|steps| *steps > 0),
                value: call!(self.controller, 14, (u32) -> f64, info.id),
            });
        }
        let (kept, less) = for_people(all);
        (kept, left + less)
    }

    fn shows(&mut self, knob: &Knob, at: f64) -> (String, Option<f64>) {
        let mut room = [0u16; 512];
        let param = knob.param as u32;
        let got = call!(self.controller, 10, (u32, f64, *mut u16) -> i32, param, at, room.as_mut_ptr());
        let text = if got == OK { wide(&room) } else { String::new() };
        (text, Some(call!(self.controller, 12, (u32, f64) -> f64, param, at)))
    }
}

/// Turn a knob from one end to the other, and see what it shows. `closer`: once more in smaller steps where that is not enough.
fn scale(panel: &mut dyn Panel, knob: &Knob, closer: bool) -> Scale {
    let look = |panel: &mut dyn Panel, count: usize| -> Scale {
        let places: Vec<f64> = (0..count).map(|k| k as f64 / (count - 1) as f64).collect();
        let shows: Vec<(String, Option<f64>)> = places.iter().map(|at| panel.shows(knob, *at)).collect();
        // Some plug-ins say their numbers in the unit's other size ("1.2 kHz" and 1200): what counts is the same number.
        let plain: Option<Vec<f64>> = shows.iter().map(|(_, plain)| plain.filter(|plain| plain.is_finite())).collect();
        let looks: Vec<(f64, String)> = places.into_iter().zip(shows).map(|(at, (text, _))| (at, text)).collect();
        Scale::of(&looks, &knob.label, plain.as_deref())
    };
    if let Some(steps) = knob.steps.filter(|steps| *steps < MOST_STEPS) {
        return look(panel, steps + 1);
    }
    let found = look(panel, LOOKS);
    if !closer {
        return found;
    }
    // Many names: some may have fallen between two looks. And a steep curve is no line from one look to the next.
    let many = !found.has_numbers() && found.names().count() > LOOKS / 4;
    let wrong = |panel: &mut dyn Panel, scale: &Scale| misses(panel, knob, scale, &CHECKS).len();
    let missed = if found.is_empty() { 0 } else { wrong(panel, &found) };
    if !many && missed == 0 {
        return found;
    }
    let finer = look(panel, MOST_STEPS + 1);
    if many || wrong(panel, &finer) < missed { finer } else { found }
}

/// Places of a knob's way that its scale is not made from: to see whether it needs more looks,
const CHECKS: [f64; 5] = [0.0137, 0.0893, 0.219, 0.611, 0.989];
/// and to say in the end how good it is.
const TRIES: [f64; 5] = [0.111, 0.303, 0.502, 0.697, 0.913];

/// Is a knob put where its scale has "1.2 kHz" when it shows 1.2 kHz? Answers where it is not, in words.
fn misses(panel: &mut dyn Panel, knob: &Knob, scale: &Scale, places: &[f64]) -> Vec<String> {
    let near = |one: &shown::Shown, other: &shown::Shown| {
        (one.number - other.number).abs() <= 1.01 * one.step.max(0.005 * one.number.abs())
    };
    let mut out = Vec::new();
    for &at in places {
        let shows = with_unit(&panel.shows(knob, at).0, &knob.label);
        let place = match scale.find(&shows) {
            Ok(place) => place,
            Err(_) => {
                out.push(format!("{shows:?} at {at} is not found"));
                continue;
            }
        };
        let then = with_unit(&panel.shows(knob, place).0, &knob.label);
        // "--" is how some write a zero.
        let nothing = |text: &str| !text.chars().any(char::is_alphanumeric);
        let first = |text: &str| {
            let own = shown::halves(text).map_or(text.to_owned(), |(own, _)| own);
            shown::read(&own, "").or_else(|| shown::side(&own))
        };
        let same = then == shows
            || first(&then).zip(first(&shows)).is_some_and(|(one, other)| near(&one, &other))
            || nothing(&then) && first(&shows).is_some_and(|shown| shown.number.abs() <= shown.step);
        if !same {
            out.push(format!("{shows:?} at {at} is put at {place:.4}, which shows {then:?}"));
        }
    }
    out
}

/// The knobs that no scale was found for, by their place in the list.
fn rows_without(read: &Value) -> Vec<usize> {
    let rows = list(read, "knobs").iter().enumerate();
    rows.filter(|(_, row)| get(row, "scale").is_null()).map(|(at, _)| at).collect()
}

/// Of the knobs that show the same all the way: how many show nothing, and how many show another value a while later, once
/// the plug-in's own loop has run.
fn silent(panel: &mut dyn Panel, knobs: &[Knob], which: &[usize]) -> Value {
    const WAIT_S: f64 = 0.2;
    let mut later = |at: f64| -> Vec<String> {
        for k in which {
            panel.shows(&knobs[*k], at);
        }
        system::turn_run_loop(if which.is_empty() { 0.0 } else { WAIT_S });
        which.iter().map(|k| panel.shows(&knobs[*k], at).0).collect()
    };
    let (low, high) = (later(0.0), later(1.0));
    let blank = low.iter().filter(|text| text.trim().is_empty()).count();
    let late = low.iter().zip(&high).filter(|(low, high)| low != high).count();
    which.iter().for_each(|k| panel.back(&knobs[*k]));
    json!({"count": which.len(), "blank": blank, "late": late})
}

/// Every knob of a project's device, with the state that the project holds for it. `sure`: try its scales too (`right`).
fn read(device: &Value, blobs: &Path, rate: u32, sure: bool, closer: bool) -> Result<Value> {
    let (path, name) = (PathBuf::from(text(device, "path")), text(device, "name"));
    let blob = |key: &str| match text(device, key) {
        "" => Ok(Vec::new()),
        file => std::fs::read(blobs.join(file)).map_err(|why| Error(format!("{name}: its saved state {file}: {why}"))),
    };
    let state = blob("state")?;
    let began = Instant::now();
    let mut panel: Box<dyn Panel> = match text(device, "kind") {
        "vst2" => {
            let mut fx = Vst2::open(&path, rate, BLOCK)?;
            give_vst2(&mut fx, device, &state)?;
            Box::new(Second(fx))
        }
        "vst3" => {
            let mut fx = Vst3::open_for(com::talking_host(), &path, rate, BLOCK, name)?;
            if !state.is_empty() {
                fx.set_state(&state)?;
            }
            let own = blob("controller").unwrap_or_default(); // it lacks only what its window showed
            Box::new(Third::new(fx, &state, &own)?)
        }
        kind => return no(format!("{name} is an {kind} device, and its knobs cannot be read")),
    };
    system::turn_run_loop(TAKE_IN_S);
    let opened = began.elapsed();
    let (knobs, less) = panel.knobs();
    let first: Vec<String> = knobs.iter().map(|knob| panel.shows(knob, knob.value).0).collect();
    let (mut tried, mut wrong) = ((0, 0), Vec::new());
    let began = Instant::now();
    let rows: Vec<Value> = knobs
        .iter()
        .zip(first)
        .map(|(knob, shows)| {
            let known = began.elapsed().as_secs_f64() < LOOK_S;
            let scale = if known { scale(panel.as_mut(), knob, closer) } else { Scale::default() };
            if sure && !scale.is_empty() {
                let missed = misses(panel.as_mut(), knob, &scale, &TRIES);
                tried = (tried.0 + TRIES.len() - missed.len(), tried.1 + TRIES.len());
                if !missed.is_empty() {
                    wrong.push(json!({"param": knob.param, "missed": missed}));
                }
            }
            panel.back(knob);
            let mut row = Map::new();
            row.insert("param".into(), knob.param.into());
            row.insert("name".into(), knob.name.clone().into());
            if !knob.group.is_empty() {
                row.insert("group".into(), knob.group.clone().into());
            }
            row.insert("value".into(), knob.value.into());
            // Some plug-ins show six digits behind the point.
            let shows = if scale.is_empty() { with_unit(&shows, &knob.label) } else { scale.shown(knob.value) };
            row.insert("shows".into(), shows.into());
            if !scale.is_empty() {
                row.insert("scale".into(), scale.to_json());
            }
            row.into()
        })
        .collect();
    let seconds = [opened, began.elapsed()].map(|long| (long.as_secs_f64() * 1e3).round() / 1e3);
    let mut out = json!({"version": VERSION, "knobs": rows, "less": less, "seconds": seconds});
    if sure {
        out["agrees"] = json!({"right": tried.0, "of": tried.1, "wrong": wrong});
        out["silent"] = silent(panel.as_mut(), &knobs, &rows_without(&out));
    }
    std::mem::forget(panel); // some plug-ins crash while they are taken down
    Ok(out)
}

/// Of the test of a way: so long is heard.
const HEARD_S: f64 = 1.5;
/// Two sounds are the same up to here, in dB against their level.
const ONE_DB: f64 = -60.0;

/// A sound with something for every knob: a kick that falls from 400 to 50 Hz, loud and then soft, with a hiss on top.
fn tried_on(rate: u32) -> Sound {
    let frames = (HEARD_S * f64::from(rate)) as usize;
    let (mut turn, mut seed) = (0.0f64, 1u32);
    let side = (0..frames).map(|n| {
        let at = n as f64 / f64::from(rate);
        let (hit, loud) = (at % 0.5, 0.9 / (1.0 + (at / 0.5).floor() * 2.0));
        turn += (50.0 + 350.0 * (-hit * 30.0).exp()) / f64::from(rate);
        seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        let hiss = f64::from(seed) / f64::from(u32::MAX) - 0.5;
        (loud * (-hit * 8.0).exp() * ((std::f64::consts::TAU * turn).sin() + 0.1 * hiss)) as f32
    });
    let side: Vec<f32> = side.collect();
    [side.clone(), side]
}

/// How a device's knobs, as they are turned, reach its sound. It is opened four times side by side: once as the set saved
/// it, once told the knobs, and twice told them and then given its own new state.
fn way(device: &Value, blobs: &Path, rate: u32) -> Result<Value> {
    let with = |knobs: bool, by_state: bool| {
        let mut device = device.clone();
        device["knobs_by_state"] = by_state.into();
        if !knobs {
            device["knobs"] = json!([]);
        }
        Plugin::load(&device, blobs, rate, None)
    };
    let mut all = [with(false, false)?, with(true, false)?, with(true, true)?, with(true, true)?];
    settle(all.iter_mut().collect())?;
    let fed = tried_on(rate);
    let frames = fed[0].len();
    let notes: Vec<Event> = [36u8, 48, 60]
        .iter()
        .map(|pitch| (0, [0x90, *pitch, 100]))
        .chain([(frames as i64 / 2, [0x80, 48, 64])])
        .collect();
    let mut sounds = Vec::new();
    for plug in &mut all {
        let mut out = silence(frames);
        let (fed, notes) = if plug.is_instrument { (None, &notes[..]) } else { (Some(heard(&fed)), &[][..]) };
        // SAFETY: both are that long.
        unsafe { plug.span(fed, sides(&mut out), (0, frames), notes, &[], 0, Clock::new(120.0, 0.0))? };
        sounds.push(out);
    }
    let apart = |a: usize, b: usize| apart_db(piece(&sounds[a]), piece(&sounds[b])).unwrap_or(-300.0);
    let (told, itself) = (apart(2, 1), apart(2, 3));
    let (turned_told, turned_state) = (apart(1, 0), apart(2, 0));
    std::mem::forget(all); // some plug-ins crash while they are taken down
    let same = ONE_DB.max(itself + 6.0);
    // Some plug-ins hand out a state without the knob that they were told (COLDFIRE's VST3), so that state changes nothing.
    let by_state = told > same && turned_state > same;
    let turned = if by_state { turned_state } else { turned_told };
    Ok(json!({
        "by_state": by_state, "heard": turned > same,
        "told_db": told, "itself_db": itself, "turned_db": turned,
    }))
}

/// What a knob shows, with its unit where only the label has it.
fn with_unit(shows: &str, label: &str) -> String {
    let bare = shown::read(shows, "").is_some_and(|shown| shown.unit.is_empty());
    if bare && !label.is_empty() { format!("{shows} {label}") } else { shows.to_owned() }
}

/// The process that is asked (`ask`).
pub(crate) fn serve(line: &mut Line) {
    let Ok((asked, _)) = line.hear(|| false) else { return };
    let (device, blobs) = (get(&asked, "device"), PathBuf::from(text(&asked, "blobs")));
    let rate = number(&asked, "rate") as u32;
    let made = std::panic::catch_unwind(|| match yes(&asked, "way") {
        true => way(device, &blobs, rate),
        false => read(device, &blobs, rate, yes(&asked, "sure"), yes(&asked, "closer")),
    });
    let word = match made {
        Ok(Ok(knobs)) => done(knobs),
        Ok(Err(why)) => failed(why.0),
        Err(_) => failed("the plug-in's process gave up"),
    };
    let _ = line.say(word, None);
}

/// Every knob of a project's device: `{"knobs": [{"param", "name", "group", "value", "shows", "scale"}], "less"}`. `value` is
/// where the saved state has it, from 0 to 1, and `less` how many parameters are not for people.
/// `sure`: every scale is tried, and "agrees" says how many tries were right, and which knobs' were not.
pub fn ask(device: &Value, blobs: &Path, rate: u32, sure: bool) -> Result<Value> {
    let asked =
        |closer: bool| answer(json!({"device": device, "blobs": blobs, "rate": rate, "sure": sure, "closer": closer}));
    // Some plug-ins end when a knob is turned a thousand times in a row (ZynReverb's type).
    asked(true).or_else(|why| if why.0.contains(ENDED) { asked(false) } else { Err(why) })
}

/// Do the knobs that are turned on a device (`knobs`) sound the same when it is told them as when it gets a whole state
/// that has them? `{"by_state"}`: they do not, so it has to get them by a state. Most plug-ins take what they are told.
/// "turned_db": how far they are from the sound that the set saved, on a test sound. Not "heard": the knob does nothing to
/// it in this state (a filter that is off), so nobody knows yet how the plug-in takes it.
pub fn ask_way(device: &Value, blobs: &Path, rate: u32) -> Result<Value> {
    answer(json!({"device": device, "blobs": blobs, "rate": rate, "way": true}))
}

const ENDED: &str = "ended while its knobs were read";

fn answer(what: Value) -> Result<Value> {
    let name = text(get(&what, "device"), "name").to_owned();
    let (mut process, mut line) = line::start("--knobs")?;
    let _ = line.say(what, None); // it has ended: said below
    let began = Instant::now();
    let heard = line.hear(|| began.elapsed() > PATIENCE);
    let late = began.elapsed() > PATIENCE;
    if late {
        let _ = process.kill();
    }
    let answer = match heard {
        Ok((mut said, _)) => match said["failed"].as_str() {
            Some(why) => no(format!("{name}: its knobs could not be read: {why}")),
            None => Ok(said["done"].take()),
        },
        Err(_) if late => no(format!("{name} did not say its knobs in {} s", PATIENCE.as_secs())),
        Err(_) => {
            let how = process.wait().map_or_else(|why| why.to_string(), |how| how.to_string());
            no(format!("{name} {ENDED} ({how})"))
        }
    };
    end(&mut process, Duration::from_secs(2));
    answer
}

/// What names a plug-in with its state for its list of knobs: another file or another state is asked anew.
pub fn known_as(device: &Value) -> String {
    named(device, &["kind", "name", "path", "state", "controller", "program", "state_kind"])
}

/// What names a plug-in and one of its knobs for the way it takes that knob: another file of it is asked anew.
pub fn way_known_as(device: &Value, param: i64) -> String {
    format!("{}-{param}", named(device, &["kind", "name", "path"]))
}

fn named(device: &Value, what: &[&str]) -> String {
    let path = Path::new(text(device, "path"));
    // A bundle is a folder, and an update writes the files in it.
    let stamp = |file: PathBuf| -> Value {
        let held = std::fs::metadata(file).ok();
        let time = held.as_ref().and_then(|held| held.modified().ok()?.duration_since(std::time::UNIX_EPOCH).ok());
        json!([held.map(|held| held.len()), time.map(|time| time.as_secs())])
    };
    let what: Vec<Value> = what.iter().map(|key| get(device, key).clone()).collect();
    let files = [path.to_owned(), path.join("Contents/Info.plist"), path.join("Contents")].map(stamp).to_vec();
    let said = json!([VERSION, what, files]);
    zpkt_base::sha(said.to_string().as_bytes())[..32].to_owned()
}

const _: () = assert!(size_of::<ParameterInfo>() == 792);

#[cfg(test)]
mod tests {
    use super::*;

    struct Made(fn(f64) -> String);

    impl Panel for Made {
        fn knobs(&mut self) -> (Vec<Knob>, usize) {
            (Vec::new(), 0)
        }
        fn shows(&mut self, _knob: &Knob, at: f64) -> (String, Option<f64>) {
            (self.0(at), None)
        }
    }

    #[test]
    fn a_knob_that_a_few_looks_miss_is_looked_at_more_closely() {
        let shows: [fn(f64) -> String; 3] = [
            |at| format!("{:.1} Hz", 0.1 + 2e5 * at.powi(9)), // steep
            |at| if at < 0.09 { format!("1/{}", (at * 300.0) as usize) } else { "Free".into() },
            |at| format!("{:.0} %", at * 100.0),
        ];
        for show in shows {
            let mut panel = Made(show);
            let (name, group, label) = (String::new(), String::new(), String::new());
            let knob = Knob { param: 0, name, group, label, steps: None, value: 0.0 };
            let found = scale(&mut panel, &knob, true);
            for places in [CHECKS, TRIES] {
                assert_eq!(misses(&mut panel, &knob, &found, &places), Vec::<String>::new());
            }
        }
    }
}
