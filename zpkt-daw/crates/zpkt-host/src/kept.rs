//! One plug-in kept open between renders, used like one that is open here. An edit then costs what it changes and not
//! the song. The plug-in is in a process of its own (`seat`), and its sound in memory that both see.

use std::any::Any;
use std::path::Path;
use std::process::Child;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::time::{Duration, Instant};

use zpkt_base::Result;
use zpkt_base::json::{Map, Value, json};
use zpkt_base::project::{get, number, text, yes};

use crate::compare::{HEARD_AS_ONE, is_silent, piece, seconds};
use crate::crew::end;
use crate::hosted::{Hosted, Play};
use crate::line::{self, Line};
use crate::model::{Event, Move, Sound, moves, no, silence};
use crate::seat::{Asked, Listen, put};
use crate::shared::{Block, Rows, unlink};
use crate::song::{Shape, slate_of};
use crate::steps::{self, BLOCK, SILENCE_BLOCK};

/// Who hears the song while nobody waits looks up from it this often.
const HEAR_S: f64 = 4.0;

/// How a render of it is asked for.
#[derive(Clone, Copy)]
pub struct Way<'a> {
    pub moves: &'a [Move],
    /// How late the sound reaches it.
    pub lag: usize,
    /// Marks that it may leave in a song: each is a process.
    pub most: usize,
    /// Is there a plug-in after it that makes much of the last bit?
    pub exacting: bool,
    /// Nobody waits for this render: play the song in one piece from its start, so that what is held of it is exact to
    /// the last bit. Until somebody has `enough`, which ends it: what is held already then stays.
    pub afresh: Option<&'a AtomicBool>,
}

impl Default for Way<'_> {
    fn default() -> Self {
        Way { moves: &[], lag: 0, most: 64, exacting: false, afresh: None }
    }
}

#[derive(Debug)]
struct Known {
    delay: usize,
    is_instrument: bool,
}

pub struct KeptPlugin {
    pub name: String,
    pub rate: u32,
    process: Mutex<Child>,
    known: OnceLock<Known>,
    broken: AtomicBool,
    sure: AtomicBool,
    exact: AtomicBool,
    holds: AtomicUsize,
    /// The fingerprint of the job it last played: whose song it holds.
    song: Mutex<String>,
    inner: Mutex<Inner>,
}

struct Inner {
    line: Line,
    names: Vec<String>,
    blocks: Vec<Block>,
    /// Which blocks of its raw output are quiet (`pass_on`).
    quiet: Vec<bool>,
    last: Map<String, Value>,
}

fn locked<T>(held: &Mutex<T>) -> MutexGuard<'_, T> {
    held.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
}

impl KeptPlugin {
    /// A spare: loaded and with no settings yet, which `be` gives it. That is most of the way of opening it, made
    /// before anyone waits for it.
    pub fn spare(device: &Value, rate: u32, cores: usize) -> Result<Arc<KeptPlugin>> {
        let (process, mut line) = line::start("--seat")?;
        let _ = line.say(json!({"blank": {"device": device, "rate": rate, "cores": cores}}), None);
        Ok(Arc::new(KeptPlugin {
            name: text(device, "name").to_owned(),
            rate,
            process: Mutex::new(process),
            known: OnceLock::new(),
            broken: AtomicBool::new(false),
            sure: AtomicBool::new(false),
            exact: AtomicBool::new(false),
            holds: AtomicUsize::new(0),
            song: Mutex::default(),
            inner: Mutex::new(Inner {
                line,
                names: Vec::new(),
                blocks: Vec::new(),
                quiet: Vec::new(),
                last: Map::new(),
            }),
        }))
    }

    /// It opens in the background: `wait` is over when it is open.
    pub fn new(device: &Value, blobs: &Path, rate: u32, cores: usize, book: Option<&Path>) -> Result<Arc<KeptPlugin>> {
        let made = KeptPlugin::spare(device, rate, cores)?;
        made.be(device, blobs, book);
        Ok(made)
    }

    /// Take this device's settings, once.
    pub fn be(&self, device: &Value, blobs: &Path, book: Option<&Path>) {
        let mut device = device.clone();
        if let Some(row) = device.as_object_mut() {
            row.shift_remove("moves");
        }
        let be = json!({"be": {"device": device, "blobs": blobs, "book": book}});
        let _ = locked(&self.inner).line.say(be, None); // it has ended: `wait` says so
    }

    pub fn lives(&self) -> bool {
        matches!(locked(&self.process).try_wait(), Ok(None))
    }

    /// Its process has ended: nothing more comes from it.
    pub fn is_broken(&self) -> bool {
        self.broken.load(Relaxed)
    }

    /// Has it been seen to sound as before again for good?
    pub fn is_sure(&self) -> bool {
        self.sure.load(Relaxed)
    }

    /// Is what it holds of the song what one piece makes, and not stretches put together?
    pub fn is_exact(&self) -> bool {
        self.exact.load(Relaxed)
    }

    /// Bytes of sound: the song as it goes in and as it comes out.
    pub fn holds(&self) -> usize {
        self.holds.load(Relaxed)
    }

    /// Whose song it holds, as who had it play said (`plays`).
    pub fn song(&self) -> String {
        locked(&self.song).clone()
    }

    pub fn plays(&self, fp: &str) {
        fp.clone_into(&mut locked(&self.song));
    }

    /// Is `wait` over at once?
    pub fn is_open(&self) -> bool {
        self.known.get().is_some()
            || !self.lives()
            || self.inner.try_lock().is_ok_and(|inner| inner.line.waits(Duration::ZERO))
    }

    /// Until the plug-in is open and warm.
    pub fn wait(&self) -> Result<()> {
        if self.known.get().is_none() {
            self.open(&mut locked(&self.inner))?;
        }
        Ok(())
    }

    fn open(&self, inner: &mut Inner) -> Result<()> {
        if self.known.get().is_none() {
            let (said, _) = self.answer(inner)?;
            let open = get(&said, "open");
            let known = Known { delay: number(open, "delay") as usize, is_instrument: yes(open, "instrument") };
            let _ = self.known.set(known);
        }
        Ok(())
    }

    /// What it holds the sound back by, once it is open.
    pub fn delay(&self) -> Result<usize> {
        self.wait()?;
        Ok(self.known.get().map_or(0, |known| known.delay))
    }

    pub fn is_instrument(&self) -> bool {
        self.known.get().is_some_and(|known| known.is_instrument)
    }

    fn answer(&self, inner: &mut Inner) -> Result<(Value, Option<Sound>)> {
        // A process that has ended may still have copies that hold its end of the line, so that alone would never say
        // that it has ended.
        while !inner.line.waits(Duration::from_millis(250)) && self.lives() {}
        let heard = if inner.line.waits(Duration::ZERO) { inner.line.hear(|| false).ok() } else { None };
        let Some((said, sound)) = heard else {
            self.broken.store(true, Relaxed);
            let how = locked(&self.process).wait().map_or_else(|why| why.to_string(), |how| how.to_string());
            return no(format!("{}: its process ended ({how})", self.name));
        };
        if let Some(why) = said["failed"].as_str() {
            self.broken.store(true, Relaxed);
            return no(format!("{} failed in its process: {why}", self.name));
        }
        Ok((said, sound))
    }

    fn ask(&self, inner: &mut Inner, word: &str, what: Value, sound: Option<&Sound>) -> Result<(Value, Option<Sound>)> {
        let _ = inner.line.say(json!({"ask": word, "what": what}), sound); // it has ended: `answer` says so
        let (mut said, sound) = self.answer(inner)?;
        Ok((said["done"].take(), sound))
    }

    /// Have the seat make room for a song of this shape, if it has not. Answers whether it is the room of before.
    fn attach(&self, inner: &mut Inner, shape: &Shape, most: usize) -> Result<bool> {
        let (names, _) = self.ask(inner, "shape", json!([shape, most]), None)?;
        let names: Vec<String> = serde_json::from_value(names)?;
        if names == inner.names {
            return Ok(true);
        }
        inner.blocks.clear();
        inner.names.clear();
        let size = (8 * shape.total).max(1);
        let blocks: Result<_> = names.iter().map(|name| Block::open(name, size)).collect();
        inner.blocks = match blocks {
            Err(_) if self.is_broken() => return no(format!("{}: its process ended (it was stopped)", self.name)),
            blocks => blocks?,
        };
        inner.names = names;
        Ok(false)
    }

    pub(crate) fn shape(&self, shape: &Shape, most: usize) -> Result<()> {
        let mut inner = locked(&self.inner);
        self.open(&mut inner)?;
        self.attach(&mut inner, shape, most)?;
        Ok(())
    }

    /// What it holds of the song: what goes into the plug-in, and its sound.
    pub(crate) fn rows(&self, total: usize) -> [Rows; 2] {
        let inner = locked(&self.inner);
        [0, 1].map(|k| inner.blocks.get(k).map_or(Rows::NONE, |block| block.rows(0, total)))
    }

    pub fn run(&self, audio: Option<&Sound>, play: &Play, way: Way) -> Result<Sound> {
        let mut held = locked(&self.inner);
        let inner = &mut *held;
        self.open(inner)?;
        let began = Instant::now();
        let delay = self.delay_known();
        let pad = if way.moves.is_empty() { 0 } else { way.lag % BLOCK };
        let total = play.frames + delay + pad;
        self.holds.store(16 * total, Relaxed);
        let shape = Shape { total, tempo: play.tempo, start: play.start_beat, fed: audio.is_some(), pad };
        let known = self.attach(inner, &shape, way.most)?;
        let [into, made] = [0, 1].map(|k| inner.blocks[k].rows(0, total).window(pad, total));
        let fed = audio.map(piece);
        let events: Vec<Event> = steps::events(play.notes, play.tempo, self.rate)
            .into_iter()
            .map(|(at, data)| (at + pad as i64, data))
            .collect();
        let heard = match way.afresh {
            Some(enough) => self.hear(inner, &events, way, audio, (total, pad), enough)?,
            None => false,
        };
        let least = if way.exacting { 0.0 } else { HEARD_AS_ONE };
        let changed = fed.and_then(|fed| put(into, fed, known && !heard, least));
        let asked = Asked {
            events,
            moves: way.moves.to_vec(),
            lag: way.lag,
            changed: changed.map(|(first, last)| (first + pad, last + pad)),
            afresh: heard,
            exacting: way.exacting,
        };
        let (answer, _) = self.ask(inner, "run", serde_json::to_value(asked)?, None)?;
        let (mut from, mut to) = (number(&answer, "from") as usize, number(&answer, "to") as usize);
        self.took(&answer, from == 0 && to == total);
        let mut out = silence(0);
        if audio.is_none() {
            out = made.part(delay, total).map(<[f32]>::to_vec);
        } else {
            let blocks = made.len().div_ceil(SILENCE_BLOCK);
            if !known || inner.quiet.len() != blocks {
                inner.quiet = vec![false; blocks];
                (from, to) = (0, total);
            }
            pass_on(made, &mut inner.quiet, from.saturating_sub(pad), to.saturating_sub(pad), delay, &mut out);
        }
        inner.last = record(answer, began.elapsed().as_secs_f64());
        Ok(out)
    }

    fn delay_known(&self) -> usize {
        self.known.get().map_or(0, |known| known.delay)
    }

    /// What an answer says of how the song is held now.
    fn took(&self, answer: &Value, whole: bool) {
        if let Some(sure) = answer["sure"].as_bool() {
            self.sure.store(sure, Relaxed);
        }
        let exact = number(answer, "stretches") <= 1.0 && (self.is_exact() || whole);
        self.exact.store(exact, Relaxed);
    }

    /// Nobody waits for this render: play the song in one piece from its start. What is held already stays as it is
    /// until that is done, and also where it is `enough` before.
    fn hear(
        &self,
        inner: &mut Inner,
        events: &[Event],
        way: Way,
        fed: Option<&Sound>,
        (total, pad): (usize, usize),
        enough: &AtomicBool,
    ) -> Result<bool> {
        let step = seconds(HEAR_S, self.rate) / BLOCK * BLOCK;
        let mut asked = Listen {
            begin: Some(0),
            events: events.to_vec(),
            moves: way.moves.to_vec(),
            lag: way.lag,
            exacting: way.exacting,
            afresh: true,
            ..Listen::default()
        };
        for at in (0..total).step_by(step) {
            asked.until = (at + step).min(total);
            if enough.load(Relaxed) {
                self.ask(inner, "hush", Value::Null, None)?;
                return no(format!("{}: somebody waits for another render", self.name));
            }
            let before = pad.saturating_sub(at);
            let mut piece = silence(before);
            for (k, side) in piece.iter_mut().enumerate() {
                let fed = fed.map_or(&[][..], |fed| &fed[k]);
                let (from, to) = (at.saturating_sub(pad), asked.until - pad);
                side.extend(&fed[from.min(fed.len())..to.min(fed.len())]);
                side.resize(asked.until - at, 0.0);
            }
            if self.ask(inner, "listen", serde_json::to_value(&asked)?, Some(&piece))?.1.is_none() {
                return Ok(false);
            }
            asked = Listen::default();
        }
        Ok(true)
    }

    pub(crate) fn listen(&self, asked: &Listen, piece: Option<&Sound>) -> Result<Option<Sound>> {
        Ok(self.ask(&mut locked(&self.inner), "listen", serde_json::to_value(asked)?, piece)?.1)
    }

    /// What was listened to last is the song now. Answers whether the seat holds it.
    pub(crate) fn accept(&self, total: usize, pad: usize) -> Result<bool> {
        let mut held = locked(&self.inner);
        let inner = &mut *held;
        let (answer, _) = self.ask(inner, "accept", Value::Null, None)?;
        if answer.is_null() {
            return Ok(false);
        }
        self.took(&answer, false);
        let (from, to) = (number(&answer, "from") as usize, number(&answer, "to") as usize);
        if let Some(made) = inner.blocks.get(1) {
            let made = made.rows(0, total).window(pad, total);
            listen_for_quiet(made, &mut inner.quiet, from.saturating_sub(pad), to.saturating_sub(pad));
        }
        inner.last = record(answer, 0.0);
        Ok(true)
    }

    /// Why a first listen is only close, if it is (`Seat::cold`).
    pub(crate) fn cold(&self) -> Result<Option<String>> {
        Ok(self.ask(&mut locked(&self.inner), "cold", Value::Null, None)?.0.as_str().map(str::to_owned))
    }

    /// End a first listen.
    pub fn hush(&self) -> Result<()> {
        self.ask(&mut locked(&self.inner), "hush", Value::Null, None).map(|_| ())
    }

    /// Let go of every second mark, but not of the last `least`. Answers how many it has.
    pub fn thin(&self, least: usize) -> Result<usize> {
        let mut inner = locked(&self.inner);
        self.open(&mut inner)?;
        Ok(self.ask(&mut inner, "thin", least.into(), None)?.0.as_u64().unwrap_or(0) as usize)
    }

    /// Keep no more marks than this, those where an edit began first. Answers how many it has.
    pub fn keep(&self, most: usize) -> Result<usize> {
        let mut inner = locked(&self.inner);
        self.open(&mut inner)?;
        Ok(self.ask(&mut inner, "keep", most.into(), None)?.0.as_u64().unwrap_or(0) as usize)
    }

    /// How far what it holds of its song is from a render in one piece (`seat::Seat::check`).
    pub fn check(&self, who: bool) -> Result<Value> {
        let mut inner = locked(&self.inner);
        self.open(&mut inner)?;
        Ok(self.ask(&mut inner, "check", who.into(), None)?.0)
    }

    /// How the last render was made.
    pub fn last(&self) -> Map<String, Value> {
        locked(&self.inner).last.clone()
    }

    /// End its process, whatever it is doing: who waits for it gets an error.
    pub fn stop(&self) {
        self.broken.store(true, Relaxed);
        let mut process = locked(&self.process);
        if matches!(process.try_wait(), Ok(None)) {
            // SAFETY: it has not been waited for, so the number is still its own.
            unsafe { libc::kill(process.id() as i32, libc::SIGTERM) };
        }
    }
}

impl Drop for KeptPlugin {
    fn drop(&mut self) {
        let inner = self.inner.get_mut().unwrap_or_else(std::sync::PoisonError::into_inner);
        inner.blocks.clear();
        inner.line.over();
        let process = self.process.get_mut().unwrap_or_else(std::sync::PoisonError::into_inner);
        end(process, Duration::from_secs(5));
        // It has done so itself, but where it was killed.
        if let Some(input) = inner.names.first() {
            unlink(&slate_of(input));
            inner.names.iter().for_each(|name| unlink(name));
        }
    }
}

fn record(answer: Value, seconds: f64) -> Map<String, Value> {
    let mut row = if let Value::Object(row) = answer { row } else { Map::new() };
    row.shift_remove("sure");
    row.insert("seconds".into(), ((seconds * 1e4).round() / 1e4).into());
    row
}

/// Which blocks of these frames of a plug-in's raw output are quiet?
fn listen_for_quiet(made: Rows, quiet: &mut [bool], first: usize, last: usize) {
    let end = last.div_ceil(SILENCE_BLOCK).min(quiet.len());
    for (k, quiet) in quiet.iter_mut().enumerate().take(end).skip(first / SILENCE_BLOCK) {
        *quiet = is_silent(made.part(k * SILENCE_BLOCK, (k + 1) * SILENCE_BLOCK));
    }
}

/// A plug-in's raw output as the next device gets it: Live's silence in it (`steps::live_silence`), its delay taken
/// out. Only frames `first` to `last` are new, and `quiet` knows of each block of the others that it is quiet.
fn pass_on(made: Rows, quiet: &mut [bool], first: usize, last: usize, delay: usize, out: &mut Sound) {
    listen_for_quiet(made, quiet, first, last);
    *out = made.part(delay, made.len()).map(<[f32]>::to_vec);
    let frames = out[0].len();
    for k in 0..quiet.len() {
        if quiet[k] && (k < 1 || quiet[k - 1]) && (k < 2 || quiet[k - 2]) {
            let begin = (k * SILENCE_BLOCK).saturating_sub(delay).min(frames);
            let end = ((k + 1) * SILENCE_BLOCK).saturating_sub(delay).min(frames);
            out.iter_mut().for_each(|side| side[begin..end].fill(0.0));
        }
    }
}

/// A kept plug-in as a device of a chain: with this chain's envelopes, and its place in it.
pub struct Lent {
    pub fx: Arc<KeptPlugin>,
    pub moves: Vec<Move>,
    pub lag: usize,
    pub most: usize,
    pub exacting: bool,
    /// Nobody waits for what it plays, until this says that it is enough.
    pub afresh: Option<Arc<AtomicBool>>,
}

impl Lent {
    pub fn new(fx: Arc<KeptPlugin>, device: &Value) -> Result<Lent> {
        Ok(Lent { fx, moves: moves(device)?, lag: 0, most: 64, exacting: false, afresh: None })
    }
}

impl Hosted for Lent {
    fn name(&self) -> &str {
        &self.fx.name
    }

    fn is_instrument(&self) -> bool {
        self.fx.is_instrument()
    }

    /// Waits until it is open. One that failed says so when it is run.
    fn delay(&self) -> usize {
        self.fx.delay().unwrap_or(0)
    }

    fn set_lag(&mut self, lag: usize) {
        self.lag = lag;
    }

    fn run(&mut self, audio: Option<&Sound>, play: &Play) -> Result<Sound> {
        let way = Way {
            moves: &self.moves,
            lag: self.lag,
            most: self.most,
            exacting: self.exacting,
            afresh: self.afresh.as_deref(),
        };
        self.fx.run(audio, play, way)
    }

    fn did(&mut self) -> Map<String, Value> {
        Map::from_iter([("kept".to_owned(), Value::Object(self.fx.last()))])
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_piece_of_the_output_is_silenced_as_the_whole_is() {
        let (size, delay, count) = (SILENCE_BLOCK, 700, 43);
        let made = |seed: u32| -> Vec<f32> {
            let mut x = seed;
            let mut next = || {
                x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                (x >> 8) as f32 / (1 << 24) as f32
            };
            let loud: Vec<bool> = (0..count).map(|k| (k * 7 + 3) % 5 < 2).collect();
            (0..2 * count * size).map(|i| (next() - 0.5) * if loud[i / size % count] { 0.5 } else { 1e-6 }).collect()
        };
        let (mut before, after) = (made(1), made(2));
        let right = |sound: &[f32]| {
            let mut whole = [sound[..count * size].to_vec(), sound[count * size..].to_vec()];
            steps::live_silence(&mut whole);
            whole.map(|side| side[delay..].to_vec())
        };
        for (first, last) in [(0, 5000), (9000, 9001), (12345, 16000), (20000, count * size)] {
            let mut quiet = vec![false; count];
            let mut out = silence(0);
            pass_on(Rows::of(&mut before), &mut quiet, 0, count * size, delay, &mut out);
            assert!(out == right(&before));
            let mut now = before.clone();
            for side in [0, count * size] {
                now[side + first..side + last].copy_from_slice(&after[side + first..side + last]);
            }
            pass_on(Rows::of(&mut now), &mut quiet, first, last, delay, &mut out);
            assert!(out == right(&now), "{first} to {last}");
        }
    }
}
