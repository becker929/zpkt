//! The plug-ins that stay open between renders, and who has them (`zpkt.daw.keep`, its `House` and `Crew`).

use std::any::Any;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::mpsc::{Receiver, channel};
use std::sync::{Arc, Mutex, Weak};
use std::time::{Duration, Instant};

use zpkt_base::json::Map;
use zpkt_base::plan::rack_devices;
use zpkt_base::project::{get, list, number, text, yes};
use zpkt_base::{Error, Result, Value};
use zpkt_host::book::{self, Book, SAME_DB};
use zpkt_host::hosted::{self, Hosted, Native, Parallel, Play};
use zpkt_host::kept::{KeptPlugin, Lent};
use zpkt_host::memory;
use zpkt_host::model::{known_as, no};

use crate::pool::{Enough, Pool, Scratch, caught, each, lock};
use crate::render::{Crew, Job, Jobs, Kind, Render, Say};
use crate::{Sound, rack};

/// So many plug-ins are kept open at most; the one not used for the longest is closed first.
pub const SEATS: usize = 64;
/// Nor do they keep more marks in a song than this, all together, once nothing is rendered: each is a process. The plug-ins of a
/// render that begins get as many, so for a moment there may be twice as many.
const MARKS: usize = 300;
/// Nor may they take more than one part in so many of the machine's memory: 204 marks of 16 GB. HW003 needs 113 of them (December
/// 29, 2026), so the song has its own, and an earlier state of it most of its own. A small model beside it needs 1 to 2 GB too.
const SHARE: u64 = 10;
/// A plug-in that nothing asked for since so long before the last render is of an earlier song, or of an earlier state of this one:
/// after each render all of the song's own are asked for (`House::warm`).
const OLD: Duration = Duration::from_secs(10 * 60);
/// So much of the machine's memory is left unused: one part in so many.
const SPARE: u64 = 16;
/// A plug-in that is open, before it holds anything of a song.
const SEAT_B: u64 = 60 << 20;
/// A mark: what the plug-in changes of its memory until the next one, 2 to 25 MB.
const MARK_B: u64 = 8 << 20;
/// Marks that each plug-in may leave all the same.
const LEAST: usize = 3;
/// Times real time: a plug-in that nobody has timed yet.
const PACE: f64 = 130.0;

fn is_plugin(device: &Value) -> bool {
    ["vst2", "vst3"].contains(&text(device, "kind"))
}

fn inside(device: &Value) -> Vec<&Value> {
    let chains = list(device, "parallel").iter().flat_map(|chain| chain.as_array().into_iter().flatten());
    chains.chain(rack_devices(get(device, "rack"))).collect()
}

/// Can every plug-in of this chain be kept open? Not an Audio Unit, nor one with an envelope on its own switch: those
/// chains are rendered by a process of their own.
pub fn keepable<'a>(devices: impl IntoIterator<Item = &'a Value>) -> bool {
    devices.into_iter().all(|device| {
        keepable(inside(device))
            && ["vst2", "vst3", "live", "parallel"].contains(&text(device, "kind"))
            // A device with a switch is given pieces of the song, one after another.
            && !(yes(device, "switch") && get(device, "native").is_null())
    })
}

/// The plug-ins of a chain, also those inside of racks.
fn plugins<'a>(devices: impl IntoIterator<Item = &'a Value>) -> Vec<&'a Value> {
    let mut out = Vec::new();
    for device in devices {
        out.extend(plugins(inside(device)));
        if is_plugin(device) {
            out.push(device);
        }
    }
    out
}

/// A chain, as names: its plug-ins with their settings, in order.
type Place = Vec<String>;

fn place(devices: &[Value]) -> Place {
    let name = |device: &Value| if is_plugin(device) { known_as(device) } else { text(device, "name").to_owned() };
    devices.iter().map(name).collect()
}

/// How much two places have in common: the devices that stand in the same spot of both chains.
fn shared(one: &Place, other: &Place) -> i64 {
    let same = one.iter().zip(other).filter(|(a, b)| a == b).count() as i64;
    same - (one.len() as i64 - other.len() as i64).abs()
}

fn kind(name: &str) -> &str {
    name.rsplit_once(' ').map_or(name, |(kind, _settings)| kind)
}

struct Resting {
    fx: Arc<KeptPlugin>,
    settings: String,
    place: Place,
    at: Instant,
}

struct Away {
    fx: Arc<KeptPlugin>,
    settings: String,
    place: Place,
}

#[derive(Default)]
struct Held {
    free: Vec<Resting>,
    out: Vec<Away>,
    /// Each plug-in, and the settings it has been asked for with.
    asked: HashMap<String, HashSet<String>>,
    /// One with no settings yet, for a plug-in that gets new ones.
    spares: HashMap<String, Arc<KeptPlugin>>,
    like: HashMap<String, (Value, u32)>,
    /// How many marks each plug-in of the song may leave (`plan`).
    most: HashMap<String, usize>,
    left_out: usize,
    warming: Vec<Arc<Loan>>,
    /// Something was played since the marks were counted (`House::ease`).
    played: bool,
}

/// How many marks each may keep, of plug-ins with so many, the one that was asked for last at the end. Those that nothing has
/// asked for the longest let go of theirs first, but for a few, and of those too where that is not enough.
fn kept(marks: &[usize], most: usize) -> Vec<usize> {
    let mut kept = marks.to_vec();
    let mut over = marks.iter().sum::<usize>().saturating_sub(most);
    for least in [LEAST, 0] {
        for one in &mut kept {
            let goes = over.min(one.saturating_sub(least));
            (*one, over) = (*one - goes, over - goes);
        }
    }
    kept
}

/// Were these last asked for long before the last one of them was?
fn old(at: &[Instant]) -> Vec<bool> {
    let last = at.iter().max();
    at.iter().map(|at| last.is_some_and(|last| last.duration_since(*at) > OLD)).collect()
}

/// So many marks at most. `ZPKT_DAW_MARKS` is for the tests.
fn most_marks() -> usize {
    let said = std::env::var("ZPKT_DAW_MARKS").ok().and_then(|text| text.trim().parse().ok());
    said.unwrap_or_else(|| marks_of(memory::total())).min(processes() / 3)
}

/// So many marks at most on a machine with so much memory.
fn marks_of(memory: u64) -> usize {
    MARKS.min((memory / SHARE / MARK_B) as usize)
}

impl Held {
    fn count(&self) -> usize {
        self.free.len() + self.out.len()
    }

    fn settings(&self) -> impl Iterator<Item = &String> {
        self.free.iter().map(|one| &one.settings).chain(self.out.iter().map(|one| &one.settings))
    }

    /// Those of these plug-ins that are not open.
    fn to_open<'a>(&self, devices: impl IntoIterator<Item = &'a Value>) -> Vec<String> {
        let mut there: HashMap<&str, usize> = HashMap::new();
        self.settings().for_each(|what| *there.entry(kind(what)).or_default() += 1);
        let mut names: Vec<String> = devices.into_iter().map(known_as).collect();
        names.retain(|name| match there.get_mut(name.as_str()) {
            Some(left) if *left > 0 => {
                *left -= 1;
                false
            }
            _ => true,
        });
        names
    }

    /// How many marks each plug-in may leave: a user may have only so many processes, and others need some too.
    fn marks(&self) -> usize {
        (most_marks() / self.count().max(1)).max(LEAST)
    }
}

/// So many processes a user may have.
fn processes() -> usize {
    // SAFETY: it only answers a number.
    usize::try_from(unsafe { libc::sysconf(libc::_SC_CHILD_MAX) }).unwrap_or(3 * MARKS)
}

/// How many times faster than the song each of these plays, as far as anybody has timed it.
fn paces(known: &Book, names: &[String]) -> Vec<f64> {
    let pace = |row: &Map<String, Value>| row.get("pace").and_then(Value::as_f64).filter(|pace| *pace > 0.0);
    let kinds: BTreeMap<&str, f64> = known.iter().filter_map(|(name, row)| Some((kind(name), pace(row)?))).collect();
    let one = |name: &String| known.get(name).and_then(pace).or_else(|| kinds.get(kind(name)).copied());
    names.iter().map(|name| one(name).unwrap_or(PACE)).collect()
}

/// What is known of a plug-in that a chain has.
pub struct Loan {
    pub fx: Arc<KeptPlugin>,
    /// Said: nobody wants to hear it any more (`House::warm`).
    enough: Mutex<Option<Arc<Enough>>>,
    plays: Mutex<bool>,
}

impl Loan {
    /// Once it is `enough`: end it if it plays. One that waits for its turn, or has played, stays open: whoever needs
    /// it next would have to open it again.
    fn stop(&self) {
        if *lock(&self.plays) {
            self.fx.stop();
        }
    }
}

/// A kept plug-in while a chain has it: dropped, it goes back.
pub struct Borrowed {
    house: Weak<House>,
    pub loan: Arc<Loan>,
    pub lent: Lent,
}

impl Hosted for Borrowed {
    fn name(&self) -> &str {
        self.lent.name()
    }

    fn is_instrument(&self) -> bool {
        self.lent.is_instrument()
    }

    fn delay(&self) -> usize {
        self.lent.delay()
    }

    fn set_lag(&mut self, lag: usize) {
        self.lent.set_lag(lag);
    }

    fn run(&mut self, audio: Option<&Sound>, play: &Play) -> Result<Sound> {
        {
            let mut plays = lock(&self.loan.plays);
            if lock(&self.loan.enough).as_ref().is_some_and(|enough| enough.is_said()) {
                return no(format!("{}: somebody waits for another render", self.name()));
            }
            *plays = true;
        }
        let made = self.lent.run(audio, play);
        *lock(&self.loan.plays) = false;
        made
    }

    fn did(&mut self) -> Map<String, Value> {
        self.lent.did()
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }
}

impl Drop for Borrowed {
    fn drop(&mut self) {
        if let Some(house) = self.house.upgrade() {
            house.back(&self.loan.fx);
        }
    }
}

pub type Chain = Vec<Box<dyn Hosted>>;

/// Every kept plug-in of a chain that is open, also those inside of racks.
fn borrowed(chain: &mut Chain, each: &mut dyn FnMut(&mut Borrowed)) {
    fn visit(fx: &mut Box<dyn Hosted>, each: &mut dyn FnMut(&mut Borrowed)) {
        if let Some(one) = fx.as_any().downcast_mut::<Borrowed>() {
            each(one);
        }
        fx.inner().into_iter().for_each(|fx| visit(fx, each));
    }
    chain.iter_mut().for_each(|fx| visit(fx, each));
}

fn loans(chain: &mut Chain) -> Vec<Arc<Loan>> {
    let mut out = Vec::new();
    borrowed(chain, &mut |one| out.push(one.loan.clone()));
    out
}

pub struct House {
    cores: usize,
    seats: usize,
    book: Option<PathBuf>,
    say: Say,
    held: Mutex<Held>,
}

/// What `House::warm` did.
#[derive(Clone, Copy, Debug, Default)]
pub struct Warmed {
    pub chains: usize,
    /// Plug-ins that it has not opened, for want of memory.
    pub left_out: usize,
}

impl House {
    pub fn new(cores: usize, seats: usize, book: Option<PathBuf>, say: Say) -> Arc<House> {
        Arc::new(House { cores: cores.max(1), seats, book, say, held: Mutex::default() })
    }

    /// A chain's devices as `hosted::open_chain` gives them, its plug-ins kept ones.
    pub fn open_chain(self: &Arc<Self>, devices: &[Value], blobs: &Path, rate: u32) -> Result<Chain> {
        let place = place(devices);
        devices.iter().map(|device| self.load(device, blobs, rate, &place)).collect()
    }

    fn load(self: &Arc<Self>, device: &Value, blobs: &Path, rate: u32, place: &Place) -> Result<Box<dyn Hosted>> {
        let load = |inner: &Value| self.load(inner, blobs, rate, place);
        if !get(device, "parallel").is_null() {
            return Ok(Box::new(Parallel::load(device, &load)?));
        }
        if text(device, "kind") == "live" {
            if !get(device, "rack").is_null() {
                return rack::open_with(device, rate, &load);
            }
            if !get(device, "native").is_null() {
                return Ok(Box::new(Native::load(device, blobs, rate)?));
            }
            return hosted::no_racks(device, blobs, rate);
        }
        Ok(Box::new(self.lend(device, blobs, rate, place)?))
    }

    /// The plug-in with these settings: the one that was last in this place (it holds that song), or any, or a new one.
    fn lend(self: &Arc<Self>, device: &Value, blobs: &Path, rate: u32, place: &Place) -> Result<Borrowed> {
        let mut gone = Vec::new(); // closed once nobody else has to wait for that
        let mut held = lock(&self.held);
        let name = known_as(device);
        let settings = format!("{name} {rate}");
        let plug = format!("{} {} {rate}", text(device, "path"), text(device, "name"));
        held.asked.entry(plug.clone()).or_default().insert(settings.clone());
        held.like.insert(plug.clone(), (device.clone(), rate));
        let mut at = 0;
        while at < held.free.len() {
            if held.free[at].fx.lives() {
                at += 1;
            } else {
                gone.push(held.free.remove(at)); // a plug-in may crash while nobody uses it
            }
        }
        let mut found: Option<(usize, i64)> = None;
        for (at, one) in held.free.iter().enumerate().filter(|(_, one)| one.settings == settings) {
            let much = shared(&one.place, place);
            if found.is_none_or(|(_, most)| much > most) {
                found = Some((at, much));
            }
        }
        let fx = if let Some((at, _)) = found {
            held.free.remove(at).fx
        } else {
            let spare = held.spares.remove(&plug).filter(|spare| spare.lives());
            self.make_room(&mut held, &mut gone);
            let fx = spare.map_or_else(|| KeptPlugin::spare(device, rate, self.cores), Ok)?;
            fx.be(device, blobs, self.book.as_deref());
            fx
        };
        held.out.push(Away { fx: fx.clone(), settings, place: place.clone() });
        let most = held.most.get(&name).copied().unwrap_or_else(|| held.marks());
        drop(held);
        let loan = Arc::new(Loan { fx: fx.clone(), enough: Mutex::default(), plays: Mutex::new(false) });
        // From here on it goes back when it is dropped, whatever happens.
        let lent = Lent { fx, moves: Vec::new(), lag: 0, most, exacting: false, afresh: None };
        let mut out = Borrowed { house: Arc::downgrade(self), loan, lent };
        out.lent.moves = zpkt_host::model::moves(device)?;
        Ok(out)
    }

    fn noted(&self) -> Book {
        book::noted(self.book.as_deref())
    }

    /// The jobs of a render that a plug-in comes after which makes much of the last bit, and the chains it is in: a
    /// join that is good enough anywhere else is not good enough there.
    pub fn exacting(&self, jobs: &Jobs) -> HashSet<String> {
        let known = self.noted();
        let touchy = |job: &&Arc<Job>| {
            job.kind == Kind::Ours
                && plugins(list(&job.more, "devices")).into_iter().any(|fx| book::touchy(&known, &known_as(fx)))
        };
        let mut stack: Vec<&String> = jobs.values().filter(touchy).map(|job| &job.fp).collect();
        let mut found = HashSet::new();
        while let Some(fp) = stack.pop() {
            if found.insert(fp.clone())
                && let Some(job) = jobs.get(fp)
            {
                stack.extend(&job.deps);
            }
        }
        found
    }

    /// How many marks may each plug-in of this render leave? Half of the memory that nobody uses, less what they need
    /// anyway, is for marks: while a song is played again its old marks are still there. A slow plug-in gets more of
    /// them: with n marks an edit waits for 1/n of what it takes to play the song, and the least all together comes of n
    /// that goes by the root of that.
    pub fn plan(&self, jobs: &Jobs, frames: usize) {
        let mut chains: BTreeMap<&str, &[Value]> = BTreeMap::new();
        for job in jobs.values().filter(|job| job.kind == Kind::Ours && keepable(list(&job.more, "devices"))) {
            chains.insert(text(&job.more, "slot"), list(&job.more, "devices"));
        }
        let new = lock(&self.held).to_open(chains.into_values().flat_map(plugins));
        if new.is_empty() {
            return;
        }
        let unused = memory::unused(memory::FRESH);
        let need = memory::total() / SPARE + new.len() as u64 * (SEAT_B + 16 * frames as u64);
        let marks = (unused.saturating_sub(need) / 2 / MARK_B).min(most_marks() as u64) as usize;
        let free = unused as f64 / f64::from(1 << 30);
        (self.say)(&format!("room for {marks} marks of {} plug-ins: nobody uses {free:.1} GB", new.len()));
        let slow: Vec<f64> = paces(&self.noted(), &new).into_iter().map(|pace| pace.powf(-0.5)).collect();
        let all: f64 = slow.iter().sum();
        let most = new.into_iter().zip(slow).map(|(name, by)| (name, ((marks as f64 * by / all) as usize).max(LEAST)));
        lock(&self.held).most.extend(most);
    }

    /// Close the plug-ins of an earlier song. Not those of the last one, however long ago that was.
    fn close_old(&self) {
        let gone: Vec<Resting> = {
            let mut held = lock(&self.held);
            if !held.out.is_empty() {
                return;
            }
            let mut old = old(&held.free.iter().map(|one| one.at).collect::<Vec<_>>()).into_iter();
            let (gone, stay) = std::mem::take(&mut held.free).into_iter().partition(|_| old.next().unwrap_or(false));
            held.free = stay;
            gone
        };
        if !gone.is_empty() {
            (self.say)(&format!("closed {} plug-ins that the song has no more", gone.len()));
        }
    }

    /// Nothing is played: are there more marks than `MARKS`? Then the plug-ins that nothing has asked for the longest let go of
    /// theirs. Is memory short all the same? Then every second mark goes. Answers how many are left, where any went.
    pub fn ease(&self) -> usize {
        self.close_old();
        let mut left = self.fewer(most_marks());
        for _ in 0..3 {
            let resting: Vec<Arc<KeptPlugin>> = {
                let held = lock(&self.held);
                let some = held.free.iter().filter(|one| held.out.is_empty() && one.fx.holds() > 0);
                some.map(|one| one.fx.clone()).collect()
            };
            if resting.is_empty() || memory::unused(Duration::ZERO) > memory::total() / SPARE / 2 {
                break;
            }
            left = resting.iter().map(|fx| fx.thin(LEAST).unwrap_or(0)).sum();
        }
        left
    }

    /// No more marks than this.
    fn fewer(&self, most: usize) -> usize {
        let mut resting: Vec<(Instant, Arc<KeptPlugin>)> = {
            let mut held = lock(&self.held);
            if !held.out.is_empty() || !std::mem::take(&mut held.played) {
                return 0;
            }
            held.free.iter().filter(|one| one.fx.holds() > 0).map(|one| (one.at, one.fx.clone())).collect()
        };
        resting.sort_by_key(|one| one.0);
        let marks: Vec<usize> = resting.iter().map(|(_, fx)| fx.thin(usize::MAX).unwrap_or(0)).collect();
        let (all, kept) = (marks.iter().sum::<usize>(), kept(&marks, most));
        if all <= most {
            return 0;
        }
        let left = resting
            .iter()
            .zip(marks.iter().zip(&kept))
            .map(|((_, fx), (had, most))| if most < had { fx.keep(*most).unwrap_or(0) } else { *had });
        let left = left.sum();
        (self.say)(&format!("{left} marks of {all} are kept, {most} at most"));
        left
    }

    /// Have a spare of each plug-in that has been asked for with more than one setting: a knob turned in Live is a new
    /// one each time. Only while nothing is rendered.
    fn stock(&self, held: &mut Held) {
        if !held.out.is_empty() {
            return;
        }
        let turned =
            held.asked.iter().filter(|(plug, settings)| settings.len() > 1 && !held.spares.contains_key(*plug));
        for plug in turned.map(|(plug, _)| plug.clone()).collect::<Vec<_>>() {
            if let Some((device, rate)) = held.like.get(&plug)
                && let Ok(spare) = KeptPlugin::spare(device, *rate, self.cores)
            {
                held.spares.insert(plug, spare);
            }
        }
    }

    /// For one more: close those that nothing has asked for the longest.
    fn make_room(&self, held: &mut Held, gone: &mut Vec<Resting>) {
        let mut short = memory::unused(memory::FRESH) < memory::total() / SPARE;
        while short || held.count() + held.spares.len() >= self.seats {
            let Some(oldest) = held.free.iter().enumerate().min_by_key(|(_, one)| one.at).map(|(k, _)| k) else {
                return;
            };
            gone.push(held.free.remove(oldest));
            short = false; // one for one: what it held is not back at once
        }
    }

    fn back(&self, fx: &Arc<KeptPlugin>) {
        let mut held = lock(&self.held);
        let Some(at) = held.out.iter().position(|one| Arc::ptr_eq(&one.fx, fx)) else { return };
        let Away { fx, settings, place } = held.out.remove(at);
        let broken = if fx.is_broken() {
            Some(fx)
        } else {
            held.free.push(Resting { fx, settings, place, at: Instant::now() });
            held.played = true;
            None
        };
        self.stock(&mut held);
        drop(held);
        drop(broken);
    }

    /// Close the plug-ins that nothing has asked for in so long.
    pub fn rest(&self, idle: Duration) {
        let mut held = lock(&self.held);
        let (old, young) = std::mem::take(&mut held.free).into_iter().partition(|one| one.at.elapsed() > idle);
        held.free = young;
        let _old: Vec<Resting> = old;
        let mut spares = HashMap::new();
        if held.count() == 0 {
            spares = std::mem::take(&mut held.spares);
            held.asked.clear();
        }
        drop(held);
        drop(spares);
    }

    fn resting(&self, which: impl Fn(&Resting) -> bool) -> Vec<Arc<KeptPlugin>> {
        lock(&self.held).free.iter().filter(|one| which(one)).map(|one| one.fx.clone()).collect()
    }

    /// What each open plug-in holds of its song against a render of it in one piece, a line each, the furthest first
    /// (`zpkt daw keep --check`).
    pub fn check(&self) -> Result<Vec<String>> {
        let one = |fx: Arc<KeptPlugin>| -> Result<(f64, String)> {
            let found = fx.check(true)?;
            if found.as_object().is_none_or(Map::is_empty) {
                return Ok((-400.0, format!("{}: nothing to compare", fx.name)));
            }
            let mut said = format!(
                "{}: {} dB from a render in one piece, most at {:.0} s",
                fx.name,
                found["apart_db"],
                number(&found, "worst_s")
            );
            if !found["rounding_db"].is_null() {
                said += &format!("; it answers a change of the last bit with {} dB", found["rounding_db"]);
            }
            if !found["repeat_db"].is_null() {
                said += &format!("; a second render of its own is {} dB from the first", found["repeat_db"]);
            }
            if !found["copy_db"].is_null() {
                let most = number(&found, "copy_s");
                said += &format!(", and a copy's in one piece {} dB, most at {most:.0} s", found["copy_db"]);
            }
            Ok((number(&found, "apart_db"), said))
        };
        let mut found = each(self.cores, self.resting(|_| true), one).into_iter().collect::<Result<Vec<_>>>()?;
        found.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| b.1.cmp(&a.1)));
        Ok(found.into_iter().map(|(_apart, said)| said).collect())
    }

    /// These chains turned out to be off. Answers which of their plug-ins are at fault (each has noted that), and which
    /// make so much of the last bit of what they hear that no join before them can be exact enough.
    pub fn doubt(&self, chains: &[Value], enough: &Enough) -> Result<(Vec<String>, Vec<String>)> {
        let places: Vec<Place> =
            chains.iter().map(|chain| place(chain.as_array().map_or(&[], Vec::as_slice))).collect();
        let (mut faults, mut touchy) = (Vec::new(), Vec::new());
        for fx in self.resting(|one| places.contains(&one.place)) {
            if enough.is_said() {
                break;
            }
            let found = fx.check(false)?;
            let _ = fx.hush(); // answered once it is open again: the next render shall not wait for that
            let most =
                |what: &str, at: &str| format!("{} ({} dB, most at {:.0} s)", fx.name, found[what], number(&found, at));
            if found["rounding_db"].as_f64().is_some_and(|found| found >= SAME_DB) {
                touchy.push(most("rounding_db", "rounding_s"));
            }
            if found["at_fault"] == true {
                faults.push(most("apart_db", "worst_s"));
            }
        }
        Ok((faults, touchy))
    }

    /// Have the plug-ins of every chain of this song open, and holding the song: then the first edit of a track is as
    /// quick as the next one. The song's sound is in the cache. Those that take longest come first, since memory may not
    /// be enough for all.
    pub fn warm(self: &Arc<Self>, made: &Render, enough: &Arc<Enough>) -> Result<Warmed> {
        let all = made.jobs();
        let mut slots: BTreeMap<&str, &Arc<Job>> = BTreeMap::new();
        for job in all.values().filter(|job| job.heavy() && keepable(list(&job.more, "devices"))) {
            slots.insert(text(&job.more, "slot"), job);
        }
        self.plan(&all, made.frames);
        let known = self.noted();
        let mut jobs: Vec<(f64, &Arc<Job>)> = slots
            .into_values()
            .map(|job| {
                let names: Vec<String> = plugins(list(&job.more, "devices")).into_iter().map(known_as).collect();
                (paces(&known, &names).iter().map(|pace| 1.0 / pace).sum(), job)
            })
            .collect();
        jobs.sort_by(|a, b| b.0.total_cmp(&a.0));
        let (mut chains, mut left_out) = (Vec::new(), 0);
        let mut left = memory::unused(memory::FRESH).saturating_sub(memory::total() / SPARE);
        for (_, job) in jobs {
            if enough.is_said() || !job.deps.iter().all(|fp| made.store().have(fp)) {
                continue;
            }
            let (room, new) = {
                let held = lock(&self.held);
                let new = held.to_open(plugins(list(&job.more, "devices"))).len();
                (self.seats.saturating_sub(held.count() + held.spares.len()), new)
            };
            let takes = new as u64 * (SEAT_B + 16 * made.frames as u64);
            if new > 0 && (new > room || takes > left) {
                left_out += new;
                continue;
            }
            left = left.saturating_sub(takes);
            let blobs = made.project().dir.join("blobs");
            if let Ok(chain) = self.open_chain(list(&job.more, "devices"), &blobs, made.options.rate) {
                chains.push((job.clone(), chain));
            }
        }
        lock(&self.held).left_out = left_out;
        let deps: HashSet<String> = chains.iter().flat_map(|(job, _)| job.deps.clone()).collect();
        made.store().settle(deps.iter().map(String::as_str))?;
        let played = each(3, chains, |(job, mut chain)| {
            let lent = loans(&mut chain);
            if lent.iter().any(|one| one.fx.holds() > 0) {
                return false; // a drum pad without notes holds nothing
            }
            lock(&self.held).warming.extend(lent.iter().cloned());
            let mut play = || -> Result<()> {
                for one in &lent {
                    *lock(&one.enough) = Some(enough.clone());
                    while !one.fx.is_open() {
                        // It goes on opening, whoever waits for something else.
                        if enough.wait(Duration::from_millis(10)) {
                            return no("enough");
                        }
                    }
                }
                heard(made, &job, &mut chain)
            };
            let done = play().is_ok(); // stopped, or it cannot be kept: whoever needs it says so
            lock(&self.held).warming.retain(|one| !lent.iter().any(|mine| Arc::ptr_eq(mine, one)));
            done
        });
        Ok(Warmed { chains: played.into_iter().filter(|done| *done).count(), left_out })
    }

    /// Have the plug-ins hear this song once more, each in one piece: all that hold a sound made of stretches or another
    /// song, those of the chains that were `off`, and all that come after them. They hold another one where a song came
    /// from the cache, as after an undo: the next edit would find their marks to be of no use. A stretch is as good as exact where it is joined, but a
    /// distortion further on can lift what is left of a difference by 50 dB, and every edit that goes on from there would
    /// have it too. Answers how many chains did.
    pub fn hear_again(self: &Arc<Self>, made: &Render, off: &HashSet<String>, enough: &Arc<Enough>) -> usize {
        // Where plug-ins hold something: is any not exact, and whose songs are they?
        let mut held: HashMap<Place, (bool, HashSet<String>)> = HashMap::new();
        for one in lock(&self.held).free.iter().filter(|one| one.fx.holds() > 0) {
            let (inexact, songs) = held.entry(one.place.clone()).or_default();
            *inexact |= !one.fx.is_exact();
            songs.insert(one.fx.song());
        }
        let mut fps: Vec<String> = made.jobs().into_keys().collect();
        fps.sort();
        let (mut again, mut chains) = (HashSet::new(), Vec::new());
        for fp in made.needed(&fps) {
            let Some(job) = made.job(&fp) else { continue };
            let mut fed = job.deps.iter().any(|fp| again.contains(fp));
            if job.heavy()
                && job.deps.iter().all(|fp| made.store().have(fp))
                && let Some((inexact, songs)) = held.get(&place(list(&job.more, "devices")))
                && (fed || off.contains(&fp) || *inexact || !songs.contains(&fp))
            {
                chains.push(job);
                fed = true;
            }
            if fed {
                again.insert(fp);
            }
        }
        let played = each(3, chains, |job| -> Result<()> {
            if enough.is_said() {
                return no("enough");
            }
            let blobs = made.project().dir.join("blobs");
            let mut chain = self.open_chain(list(&job.more, "devices"), &blobs, made.options.rate)?;
            borrowed(&mut chain, &mut |one| one.lent.afresh = Some(enough.flag()));
            heard(made, &job, &mut chain) // it fails where somebody waits for another render: they hold what they held
        });
        played.into_iter().filter(Result::is_ok).count()
    }

    /// Somebody waits for a render: the plug-ins that are still playing for `warm` end.
    pub fn cool(&self) {
        let warming = lock(&self.held).warming.clone();
        warming.iter().for_each(|one| one.stop());
    }

    pub fn close(&self) {
        let held = std::mem::take(&mut *lock(&self.held));
        held.out.iter().for_each(|one| one.fx.stop());
        // At once: each waits until its own process has ended.
        let all = held.free.into_iter().map(|one| one.fx).chain(held.spares.into_values()).collect();
        each(SEATS, all, drop::<Arc<KeptPlugin>>);
    }
}

/// Have an open chain play its job, for nobody.
fn heard(made: &Render, job: &Job, chain: &mut Chain) -> Result<()> {
    let folder = Scratch::new("heard")?;
    let mut asked = made.asks(job);
    asked["output"] = folder.0.join("heard.npy").to_string_lossy().into();
    hosted::run_chain(&asked, chain)?;
    borrowed(chain, &mut |one| one.loan.fx.plays(&job.fp));
    Ok(())
}

/// What renders a render's chains in this process: threads that borrow the house's plug-ins.
pub struct Keepers {
    house: Arc<House>,
    size: usize,
    opened: Mutex<HashMap<String, Chain>>,
    pool: Pool,
    others: Mutex<Option<Arc<zpkt_host::crew::Crew>>>,
    exacting: Mutex<HashSet<String>>,
    /// Somebody else is asked for: no plug-in begins any more.
    enough: Arc<Enough>,
}

impl Keepers {
    pub fn new(house: Arc<House>, size: usize) -> Arc<Keepers> {
        Arc::new(Keepers {
            house,
            size,
            opened: Mutex::default(),
            pool: Pool::new(size, "daw-keep"),
            others: Mutex::default(),
            exacting: Mutex::default(),
            enough: Arc::default(),
        })
    }

    /// Processes of their own, for what cannot be kept.
    fn other(&self) -> Arc<zpkt_host::crew::Crew> {
        let mut others = lock(&self.others);
        let crew = others.get_or_insert_with(|| Arc::new(zpkt_host::crew::Crew::new(self.size))).clone();
        if self.enough.is_said() {
            crew.stop();
        }
        crew
    }
}

/// `Keepers`, as a render has them.
pub struct Hired(pub Arc<Keepers>);

impl Crew for Hired {
    fn know(&self, jobs: &Jobs, frames: usize) {
        *lock(&self.0.exacting) = self.0.house.exacting(jobs);
        self.0.house.plan(jobs, frames);
    }

    fn expect(&self, name: &str, devices: &[Value], blobs: &Path, rate: u32) -> Result<()> {
        if !keepable(devices) {
            return self.0.other().expect(name, devices, blobs, rate);
        }
        if !lock(&self.0.opened).contains_key(name)
            && let Ok(chain) = self.0.house.open_chain(devices, blobs, rate)
        {
            // Else it is said when the chain is run.
            lock(&self.0.opened).insert(name.to_owned(), chain);
        }
        Ok(())
    }

    fn run(&self, name: &str, job: &Value) -> Result<Receiver<Result<Value>>> {
        if !keepable(list(job, "devices")) {
            return self.0.other().run(name, job);
        }
        let (tell, answer) = channel();
        let (keepers, name, job) = (self.0.clone(), name.to_owned(), job.clone());
        self.0.pool.submit(move || {
            let made = caught(|| keepers.play(&name, &job)).or_else(|first| {
                // A plug-in that cannot be kept, or a fault of zpkt's own: once more, in a process of its own.
                if !keepers.enough.is_said() {
                    (keepers.house.say)(&format!("{first}. So another process plays this chain"));
                }
                let answer = keepers.other().run(&name, &job)?;
                let made = answer.recv().unwrap_or_else(|_| no("a plug-in chain's worker died"));
                made.map_err(|why| Error(format!("{why} (and before that: {first})")))
            });
            let _ = tell.send(made);
        });
        Ok(answer)
    }

    /// Only a process of its own ends in the middle. A kept plug-in is soon done, and none begins after it: neither the
    /// next one of its chain, nor a chain that waits for its turn.
    fn stop(&self) {
        self.0.enough.say();
        if let Some(others) = lock(&self.0.others).as_ref() {
            others.stop();
        }
    }

    fn close(&self) {
        self.0.pool.close();
        let opened = std::mem::take(&mut *lock(&self.0.opened));
        drop(opened);
        if let Some(others) = lock(&self.0.others).take() {
            others.close();
        }
    }
}

impl Keepers {
    fn play(&self, name: &str, job: &Value) -> Result<Value> {
        if self.enough.is_said() {
            return no("somebody waits for another render");
        }
        let opened = lock(&self.opened).remove(name);
        let blobs = Path::new(text(job, "blobs"));
        let mut chain = match opened {
            Some(chain) => chain,
            None => self.house.open_chain(list(job, "devices"), blobs, number(job, "rate") as u32)?,
        };
        let exacting = lock(&self.exacting).contains(name);
        borrowed(&mut chain, &mut |one| {
            one.lent.exacting = exacting;
            *lock(&one.loan.enough) = Some(self.enough.clone());
        });
        // Each plug-in finds what changed in its own input, and has the song's marks to start from.
        let made = hosted::run_chain(job, &mut chain);
        borrowed(&mut chain, &mut |one| one.loan.fx.plays(if made.is_ok() { name } else { "" }));
        made
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use zpkt_base::json::json;

    #[test]
    fn a_plug_in_goes_back_to_the_place_that_it_was_in() {
        let of = |names: &[&str]| -> Place { names.iter().map(ToString::to_string).collect() };
        let here = of(&["a", "b", "c"]);
        assert_eq!(shared(&here, &here), 3);
        assert_eq!(shared(&here, &of(&["a", "x", "c"])), 2);
        assert_eq!(shared(&here, &of(&["a"])), -1);
    }

    #[test]
    fn who_was_asked_for_last_keeps_its_marks() {
        assert_eq!(kept(&[20, 20, 20], 60), [20, 20, 20]);
        assert_eq!(kept(&[20, 20, 20], 45), [5, 20, 20]);
        assert_eq!(kept(&[20, 2, 20, 20], 30), [3, 2, 5, 20]);
        assert_eq!(kept(&[20, 2, 20, 20], 5), [0, 0, 2, 3]);
        assert_eq!(kept(&[9; 64], 0), [0; 64]);
    }

    #[test]
    fn a_small_machine_keeps_fewer_marks() {
        assert_eq!([8, 16, 24, 64].map(|gb| marks_of(gb << 30)), [102, 204, 300, 300]);
    }

    #[test]
    fn a_plug_in_of_an_earlier_song_is_old() {
        let now = Instant::now() + 10 * OLD;
        assert_eq!(old(&[now - 3 * OLD, now, now - OLD / 2]), [true, false, false]);
        assert_eq!(old(&[now - 3 * OLD, now - 3 * OLD]), [false, false]); // nothing was rendered since
        assert!(old(&[]).is_empty());
    }

    #[test]
    fn what_can_be_kept_open() {
        let plug = json!({"kind": "vst3", "name": "a"});
        let row = json!([{"kind": "parallel", "name": "r", "parallel": [[plug], [{"kind": "au", "name": "b"}]]}]);
        assert!(keepable([&plug]));
        assert!(!keepable(row.as_array().unwrap()));
        assert_eq!(plugins(row.as_array().unwrap()), [&plug]);
        assert!(!keepable([&json!({"kind": "vst3", "switch": [[0, true]]})]));
        assert!(keepable([&json!({"kind": "live", "native": {"device": "Eq8"}, "switch": [[0, true]]})]));
    }
}
