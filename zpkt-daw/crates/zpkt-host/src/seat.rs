//! The process that holds one open plug-in, and what it knows of the song.
//!
//! The plug-in is opened, warm and never run here. What runs is a copy of this process (`fork`), made in milliseconds.
//! While a copy renders the song it leaves marks along it: copies that wait there. The next render starts from the last
//! mark before the first change, and goes on until the sound is the old one again. `zpkt.daw.kept` says at length how
//! that works, and what each number below was found from.

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use zpkt_base::json::{Map, Value, json};
use zpkt_base::{Error, Result};

use crate::book::{self, SAME_DB};
use crate::compare::{
    HEARD, HEARD_AS_ONE, JOIN_DB, Piece, QUIET_S, SEAM_S, alike_for, apart_db, compared, differ, gone_quiet, is_silent,
    part, piece, seconds, tenth,
};
use crate::model::{Change, Event, Move, Sound, known_as};
use crate::plugin::{Loaded, Plugin, settle};
use crate::score::{Saved, changed, come_in_with, moved};
use crate::shared::Rows;
use crate::song::{Fork, LOOK, STEP, STOP, Shape, Song, Task, Word, come_in, go_home, span, tell};
use crate::steps::{self, BLOCK};

/// A mark every so many seconds of song. Half of it for a slow plug-in, twice for a fast one.
const MARK_S: f64 = 8.0;
const SLOW: f64 = 60.0;
const FAST: f64 = 400.0;
/// So much has to be the same before one takes over from the other.
pub const JOIN_S: f64 = 1.0;
/// And for an instrument.
pub const SURE_S: f64 = 8.0;
/// A first listen without a mark near it: the plug-in as it was opened hears so much of the song first.
const RUN_IN_S: f64 = 4.0;
/// So many marks are kept where edits began.
const HOT: usize = 6;
/// A mark further back than this is not near, unless the plug-in plays that in no longer than `WAIT_S`.
const FAR_S: f64 = 20.0;
const WAIT_S: f64 = 0.35;
/// While a join is not even that good, it is given a little longer to get there.
const WELL_DB: f64 = -130.0;
const MORE_S: f64 = 2.0;
/// An output that is the old one again to within this keeps the old samples.
const TRIM_DB: f64 = -120.0;
/// No stretch is ever made longer than this for a plug-in that forgets slowly, nor shorter than that.
const LONGEST_S: f64 = 8.0;
const SHORTEST_S: f64 = 2.0;
/// So many stretches that never met, and none that did: starting there is of no use.
const TRIES: usize = 3;
/// Seconds: a silence that spares no more than this is played.
const SPARED_S: f64 = 2.0;
pub const PROOFS: i64 = 3;
/// So much of its first render is played once more, by the plug-in itself and not a copy.
const PROOF_S: f64 = 10.0;
/// A copy that gets nowhere for so long is given up, and copies with it.
const STALL: Duration = Duration::from_secs(15);

/// What counts as the same before a plug-in that makes much of the last bit.
pub fn exact_join_db() -> f64 {
    std::env::var("ZPKT_JOIN_DB").ok().and_then(|text| text.trim().parse().ok()).unwrap_or(-200.0)
}

/// Somebody has ended this process, whatever it is doing.
pub static ENDED: AtomicBool = AtomicBool::new(false);

/// Why something was not done.
#[derive(Debug)]
pub enum Trouble {
    /// A copy of the plug-in died or hangs.
    Stuck(String),
    /// The plug-in itself failed.
    Failed(Error),
    /// Nobody wants it any more.
    Ended,
}

impl From<Error> for Trouble {
    fn from(why: Error) -> Self {
        Trouble::Failed(why)
    }
}

type Tried<T> = std::result::Result<T, Trouble>;
type Did = Map<String, Value>;

fn did(what: Value) -> Did {
    if let Value::Object(row) = what { row } else { Map::new() }
}

fn nothing() -> Did {
    did(json!({"how": "nothing changed", "from": 0, "to": 0, "stretches": 0}))
}

/// Of a new sound: the copy that made it, the array it is in, from where, to where.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Taken {
    pub by: usize,
    pub into: usize,
    pub begin: usize,
    pub end: usize,
}

/// What a render is asked with.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct Asked {
    pub events: Vec<Event>,
    pub moves: Vec<Move>,
    pub lag: usize,
    /// The first and last frame at which the input is another one.
    pub changed: Option<(usize, usize)>,
    pub afresh: bool,
    pub exacting: bool,
}

/// What a stretch is listened to with. A first call says where it begins and what is played there.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct Listen {
    pub until: usize,
    pub settle: bool,
    pub exacting: bool,
    pub begin: Option<usize>,
    pub heed: usize,
    pub events: Vec<Event>,
    pub moves: Vec<Move>,
    pub lag: usize,
    pub afresh: bool,
}

/// A first listen that goes on, or the last one.
struct Trying {
    events: Vec<Event>,
    changes: Vec<Change>,
    from: Option<usize>,
    at: usize,
    begin: usize,
    heed: usize,
    afresh: bool,
    right: bool,
}

/// A mark of the song: its line, and whether its sound is that of `old`.
struct Mark {
    line: PathBuf,
    take: usize,
    exact: bool,
}

/// A silence that was not played: from where on the plug-in rests in it, from where on every mark in it is good
/// (`come_to_rest`), and its end.
struct Gap {
    rests: usize,
    good: usize,
    end: usize,
}

pub struct Seat {
    device: Value,
    blobs: PathBuf,
    rate: u32,
    cores: usize,
    book: Option<PathBuf>,
    name: String,
    pub fx: Plugin,
    song: Option<Song>,
    marks: BTreeMap<usize, Mark>,
    take: usize,
    /// The join that held least well, in dB.
    worst: f64,
    pids: HashMap<usize, i32>,
    /// Is there a plug-in after it that makes much of the last bit? Then nothing is rounded.
    exacting: bool,
    exact_db: f64,
    /// `fx` has played and is not fresh any more.
    used: bool,
    /// The first listen that goes on (`listen`).
    trying: Option<Trying>,
    /// That one was the song that is held all along.
    unmoved: bool,
    /// The last one, until something else is played (`adopt`).
    tried: Option<Trying>,
    /// The marks that first listens left where an edit began, the latest last.
    hot: Vec<usize>,
    /// Each parameter that was ever moved, as the saved state has it.
    saved: Saved,
    forks: bool,
    proven: bool,
    /// After so many seconds a stretch sounded like the one before.
    meets: f64,
    /// Does it ever, when it starts far into the song as it was opened?
    jumps: bool,
    /// How often an instrument has shown that it might have stopped (`look_back`).
    proofs: i64,
    /// Times real time.
    pace: f64,
    /// Renders in a row in which no stretch from a mark met the one before.
    lost: i64,
    /// Since when it is open, and why it has let go of its song or its marks (`cold`).
    since: Instant,
    let_go: &'static str,
    /// Called in a copy of this process, which has no use for the line to who asks.
    pub in_copy: Box<dyn Fn()>,
}

fn block_of(frame: usize) -> usize {
    frame / BLOCK * BLOCK
}

fn next_block(frame: usize) -> usize {
    frame.div_ceil(BLOCK) * BLOCK
}

/// The frames where `apart` is true, the first and the last.
fn first_and_last(
    frames: impl DoubleEndedIterator<Item = usize> + Clone,
    apart: impl Fn(usize) -> bool,
) -> Option<(usize, usize)> {
    let first = frames.clone().find(|at| apart(*at))?;
    Some((first, frames.rev().find(|at| apart(*at)).unwrap_or(first)))
}

/// Write `fed` over `held` and answer the first and last frame where they differed (None: nowhere).
/// `fed` may be shorter: silence follows.
pub fn put(held: Rows, fed: Piece, known: bool, least: f32) -> Option<(usize, usize)> {
    let long = held.len();
    let over = fed[0].len().min(long);
    let write = |from: usize, to: usize| {
        held.put(from, part(fed, from, to));
        held.part_mut(over.max(from), to).into_iter().for_each(|side| side.fill(0.0));
    };
    if !known {
        write(0, long);
        return Some((0, long));
    }
    let old = held.whole();
    let other = |k: usize| {
        let (a, b) = (k * BLOCK, ((k + 1) * BLOCK).min(long));
        let c = over.clamp(a, b); // a plug-in that answers late has room past the song's end: whole blocks of it, sometimes
        let new = part(fed, a, c);
        old.iter()
            .zip(new)
            .any(|(old, new)| differ(&old[a..a + new.len()], new, least) || old[c..b].iter().any(|x| x.abs() > least))
    };
    let (first, last) = first_and_last(0..long.div_ceil(BLOCK), other)?;
    let (first, last) = (first * BLOCK, ((last + 1) * BLOCK).min(long));
    write(first, last);
    Some((first, last))
}

impl Seat {
    pub fn new(
        device: Value,
        blobs: PathBuf,
        rate: u32,
        cores: usize,
        book: Option<PathBuf>,
        loaded: Option<Loaded>,
    ) -> Result<Seat> {
        let fx = opened(&device, &blobs, rate, loaded)?;
        let name = known_as(&device);
        let all = book::noted(book.as_deref());
        let mut known = book::alike(&all, &name);
        known.extend(all.get(&name).cloned().unwrap_or_default());
        let number = |what: &str| known.get(what).and_then(Value::as_f64);
        let yes = |what: &str| known.get(what).and_then(Value::as_bool);
        Ok(Seat {
            device,
            blobs,
            rate,
            cores: cores.max(1),
            book,
            name,
            song: None,
            marks: BTreeMap::new(),
            take: 0,
            worst: 0.0,
            pids: HashMap::new(),
            exacting: false,
            exact_db: exact_join_db(),
            used: false,
            trying: None,
            unmoved: false,
            tried: None,
            hot: Vec::new(),
            saved: Saved::new(),
            forks: yes("copies") != Some(false),
            proven: yes("copies") == Some(true),
            meets: number("meets").unwrap_or(0.0),
            jumps: yes("jumps").unwrap_or(true),
            proofs: number("proofs").map_or(if fx.is_instrument { 0 } else { PROOFS }, |proofs| proofs as i64),
            pace: number("pace").unwrap_or(0.0),
            lost: number("lost").map_or(0, |lost| lost as i64),
            since: Instant::now(),
            let_go: "",
            fx,
            in_copy: Box::new(|| {}),
        })
    }

    /// A change of the input that is no larger is none.
    fn least(&self) -> f32 {
        if self.exacting { 0.0 } else { HEARD_AS_ONE }
    }

    fn join_db(&self) -> f64 {
        if self.exacting { self.exact_db } else { JOIN_DB }
    }

    fn learned(&self, what: Value) {
        if let Some(book) = &self.book {
            let _ = book::note(book, &self.name, did(what)); // a disk that is full is no reason to play nothing
        }
    }

    fn write_book(&self) {
        self.learned(json!({
            "meets": self.meets, "jumps": self.jumps, "lost": self.lost, "proofs": self.proofs, "pace": self.pace,
        }));
    }

    /// Make room for a song of this shape, with so many marks at most. Answers the names of the two arrays that who
    /// asks uses.
    pub fn shape(&mut self, shape: Shape, most: usize) -> Tried<[String; 2]> {
        self.hush()?;
        if self.song.as_ref().is_none_or(|song| song.shape != shape) {
            if self.song.is_some() {
                self.let_go = "the song has another length or tempo";
            }
            self.forget();
            let often = match self.pace {
                pace if 0.0 < pace && pace < SLOW => 0.5,
                pace if pace > FAST => 2.0,
                _ => 1.0,
            };
            let apart = (MARK_S * often).max(shape.total as f64 / f64::from(self.rate) / most.max(1) as f64);
            self.song = Some(Song::new(shape, self.rate, self.cores, apart)?);
        }
        Ok(self.song.as_ref().map(|song| [0, 1].map(|k| song.blocks[k].name.clone())).unwrap_or_default())
    }

    /// Send every copy home, and let go of the song.
    pub fn close(&mut self) {
        self.with(|seat, song| seat.send_home(song));
        self.forget();
    }

    fn forget(&mut self) {
        self.let_go();
        self.dismiss_all();
        self.song = None;
    }

    fn dismiss(&mut self, at: usize) {
        if let Some(mark) = self.marks.remove(&at) {
            let _ = tell(&mark.line, None);
        }
    }

    fn dismiss_all(&mut self) {
        self.marks.keys().copied().collect::<Vec<_>>().into_iter().for_each(|at| self.dismiss(at));
    }

    /// Do something with the song in hand.
    fn with<T>(&mut self, work: impl FnOnce(&mut Seat, &mut Song) -> T) -> Option<T> {
        let mut song = self.song.take()?;
        let made = work(self, &mut song);
        self.song = Some(song);
        Some(made)
    }

    /// Render the song whose input is in the shared array, given where that input changed.
    pub fn run(&mut self, asked: &Asked) -> Tried<Did> {
        self.hush()?;
        self.exacting = asked.exacting;
        self.with(|seat, song| seat.run_song(song, asked)).unwrap_or_else(|| Ok(nothing()))
    }

    fn run_song(&mut self, song: &mut Song, asked: &Asked) -> Tried<Did> {
        let total = song.total();
        let changes = self.changes(song, &asked.moves, asked.lag)?;
        let mut spans: Vec<(usize, usize)> = asked.changed.into_iter().collect();
        if song.done {
            let notes = changed(&asked.events, &song.events);
            let knobs = moved(&changes, &song.changes, total as i64);
            spans.extend([notes, knobs].into_iter().flatten().map(frames));
        }
        song.events.clone_from(&asked.events);
        song.changes = changes;
        if asked.afresh
            && let Some(found) = self.adopt(song, 0, total)
        {
            return Ok(found);
        }
        let (mut low, mut high) = (0, total);
        if song.done {
            let Some(first) = spans.iter().map(|span| span.0).min() else { return Ok(nothing()) };
            low = block_of(first);
            high = spans.iter().map(|span| span.1).max().unwrap_or(total);
        }
        if low >= total {
            return Ok(nothing());
        }
        if let Some(found) = self.adopt(song, low, high) {
            return Ok(found);
        }
        self.let_go_of(song);
        if self.forks {
            let made = match self.render(song, low, high.min(total)) {
                Ok(answer) if self.forks => return Ok(answer),
                Ok(_) => format!("a copy of {} sounds different", self.name),
                Err(Trouble::Stuck(why)) => why,
                Err(other) => return Err(other),
            };
            self.forks = false;
            self.send_home(song);
            self.dismiss_all();
            self.let_go = "it cannot be copied";
            let mut answer = self.whole(song)?;
            answer.insert("forks".into(), made.into());
            return Ok(answer);
        }
        self.whole(song)
    }

    /// The song's parameter envelopes as what the plug-in is told, in the frames of the song's arrays.
    fn changes(&mut self, song: &Song, moves: &[Move], lag: usize) -> Result<Vec<Change>> {
        let (shape, pad) = (&song.shape, song.shape.pad);
        let drawn = self.fx.played(moves)?;
        let made = steps::param_changes(&drawn, song.total() - pad, song.rate, shape.tempo, shape.start, lag);
        let told = |param: &i64| made.iter().any(|change| change.1 == *param);
        let gone: Vec<i64> =
            self.saved.iter().filter(|(param, value)| value.is_none() && !told(param)).map(|row| *row.0).collect();
        if !gone.is_empty() {
            // Nobody can say what it was, so no copy that has heard it moved is of use.
            self.dismiss_all();
            self.let_go = "an envelope is gone";
            gone.iter().for_each(|param| {
                self.saved.remove(param);
            });
        }
        for change in &made {
            if !self.saved.contains_key(&change.1) {
                self.saved.insert(change.1, self.fx.saved(change.1));
            }
        }
        Ok(made.into_iter().map(|(at, p, v)| (if at > 0 { at + pad as i64 } else { 0 }, p, v)).collect())
    }

    /// The song in one piece by the plug-in itself, which is then opened anew: it is not fresh any more.
    fn whole(&mut self, song: &mut Song) -> Tried<Did> {
        self.play(song, song.old, song.total())?;
        song.done = true;
        self.let_go = "";
        Ok(did(json!({"how": "in one piece", "from": 0, "to": song.total(), "stretches": 1})))
    }

    fn play(&mut self, song: &Song, out: Rows, end: usize) -> Tried<()> {
        self.renew()?;
        self.used = true;
        come_in(&mut self.fx, song, 0, &song.changes)?;
        let changes = come_in_with(&song.changes, 0);
        for at in (0..end).step_by(STEP) {
            if ENDED.load(Relaxed) {
                return Err(Trouble::Ended);
            }
            span(&mut self.fx, song, out, at, (at + STEP).min(end), &song.events, &changes)?;
        }
        Ok(())
    }

    /// The same into a sound of its own.
    fn play_own(&mut self, song: &Song, end: usize) -> Tried<Sound> {
        let mut own = vec![0f32; 2 * song.total()];
        self.play(song, Rows::of(&mut own), end)?;
        let mut left = own;
        let mut right = left.split_off(song.total());
        left.truncate(end);
        right.truncate(end);
        Ok([left, right])
    }

    /// What was played is the song's now, or nobody's.
    pub fn tidy(&mut self) -> Result<()> {
        self.renew()?;
        if self.trying.is_none()
            && self.tried.is_none()
            && let Some(song) = &mut self.song
        {
            song.clear();
        }
        Ok(())
    }

    /// Open the plug-in anew if it has played.
    pub fn renew(&mut self) -> Result<()> {
        if self.used {
            self.fx.close();
            self.fx = opened(&self.device, &self.blobs, self.rate, None)?;
            self.used = false;
        }
        Ok(())
    }

    /// What the plug-in itself, and not a copy, plays as far as `PROOF_S` past the first sound that goes into it. The
    /// copies are at work meanwhile, so nobody waits for this.
    fn own_take(&mut self, song: &Song) -> Tried<Sound> {
        let mut first = song.events.first().map_or(0, |event| event.0.max(0) as usize);
        if song.shape.fed {
            let loud = |side: &[f32]| side.iter().position(|x| x.abs() > (100.0 * HEARD) as f32);
            first = song.input.whole().iter().filter_map(|side| loud(side)).min().unwrap_or(0);
        }
        let end = block_of(first + seconds(PROOF_S, song.rate)).min(song.total());
        self.play_own(song, end)
    }

    /// Does a copy of the plug-in sound like the plug-in (`own`)? Asked once for a plug-in as it is set, of its first
    /// render that sounds. A copy has no threads but its own, and no plug-in was made with that in mind.
    fn prove(&mut self, song: &Song, own: &Sound) {
        let Some(apart) = apart_db(piece(own), song.old.part(0, own[0].len())) else { return };
        self.proven = apart < SAME_DB;
        self.forks = self.proven;
        self.learned(json!({"copies": self.proven}));
    }

    /// The song once more, by the plug-in itself and in one piece: how far what is held of it lies from that. A plug-in
    /// that turns out to be wrong is never cut or joined again. `rounding_db` is how far two whole renders of it are
    /// apart when their inputs differ in the last bit or two. What is no further off than that is not `at_fault`.
    /// `who`: with what is off by itself (`who_differs`).
    pub fn check(&mut self, who: bool) -> Tried<Did> {
        self.hush()?;
        if self.song.as_ref().is_none_or(|song| !song.done) {
            return Ok(Map::new());
        }
        let found = self.with(|seat, song| seat.check_song(song, who)).unwrap_or_else(|| Ok(Map::new()))?;
        if found.get("at_fault") == Some(&true.into()) {
            // A join held where it was made, and what the plug-in kept to itself came out later.
            self.proofs = -1;
            self.write_book();
            self.forget();
            self.let_go = "a check found it at fault";
        }
        Ok(found)
    }

    fn check_song(&mut self, song: &mut Song, who: bool) -> Tried<Did> {
        let own = self.play_own(song, song.total())?;
        let Some(apart) = apart_db(piece(&own), song.old.whole()) else { return Ok(Map::new()) };
        let how = compared(piece(&own), song.old.whole(), song.rate);
        let mut found = did(json!({"apart_db": how.apart_db, "worst_s": how.worst_s, "worst_db": how.worst_db}));
        let mut rounding = -400.0;
        if song.shape.fed {
            let (by, at) = self.of_nothing(song, &own)?;
            rounding = by;
            found.extend(did(json!({"rounding_db": by, "rounding_s": at})));
            self.learned(json!({"rounding": by}));
        }
        if apart >= JOIN_DB && who {
            found.extend(self.who_differs(song, &own)?);
        }
        found.insert("at_fault".into(), (apart >= SAME_DB && apart > rounding).into());
        Ok(found)
    }

    /// How far the plug-in's sound is from `own` when its input changes in the last bit or two, and where most.
    fn of_nothing(&mut self, song: &mut Song, own: &Sound) -> Tried<(f64, f64)> {
        let total = song.total();
        let mut state = 1u64;
        let mut bit = || {
            // Numbers that look like chance and are the same each time (splitmix64), from -1 to 1.
            state = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut z = state;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            ((z ^ (z >> 31)) >> 11) as f64 / (1u64 << 52) as f64 - 1.0
        };
        let mut other: Vec<f32> = song.input.whole().concat();
        for sample in &mut other {
            let by = bit() * f64::from(HEARD_AS_ONE);
            if *sample != 0.0 {
                *sample = (f64::from(*sample) + by) as f32;
            }
        }
        let fed = std::mem::replace(&mut song.input, Rows::of(&mut other));
        let made = self.play_own(song, total);
        song.input = fed;
        let found = compared(piece(own), piece(&made?), song.rate);
        Ok((found.apart_db.unwrap_or(0.0), found.worst_s))
    }

    /// What is held of the song is not what the plug-in itself plays (`own`). Is that the plug-in, the copies or the
    /// joins? `repeat_db`: how far a second render of its own is from the first one. `copy_db`: how far one copy is
    /// that plays the song from its start in one piece, most at `copy_s`.
    fn who_differs(&mut self, song: &mut Song, own: &Sound) -> Tried<Did> {
        let again = self.play_own(song, song.total())?;
        let repeat = apart_db(piece(own), piece(&again)).map_or(0.0, tenth);
        let mut found = did(json!({"repeat_db": repeat}));
        if !self.forks {
            return Ok(found);
        }
        self.renew()?;
        song.room()?;
        song.trial.put(0, song.input.whole());
        self.take += 1;
        let made = self
            .start(song, 0, 0, false, Some(None), song.total(), None)
            .and_then(|()| self.wait_for(song, 0, song.total()))
            .and_then(|()| self.stop(song, &[0]));
        match made {
            Ok(()) => {}
            Err(Trouble::Stuck(_)) => {
                self.send_home(song);
                return Ok(found);
            }
            Err(other) => return Err(other),
        }
        let copied = compared(piece(own), song.new[0].whole(), song.rate);
        found.extend(did(json!({"copy_db": copied.apart_db, "copy_s": copied.worst_s})));
        Ok(found)
    }

    // ---- the edited place first --------------------------------------------------------------------------------------

    /// The next frames of a stretch of the song as an edit has it, before the song itself is rendered again. `fed` is
    /// what goes into the plug-in from where the last call ended (at first: `begin`) to `until`. A copy of the plug-in
    /// plays it, from the last mark before the first change. None of what is held of the song is touched. Before frame
    /// `heed` a change of the input is none: a device before this one was still running in. To `settle`, what is the
    /// same as before but for its last bits counts as the same. `afresh`: from the song's start in one piece, whatever
    /// is held of it. Answers None where the plug-in cannot be copied.
    pub fn listen(&mut self, asked: &Listen, fed: Option<&Sound>) -> Tried<Option<Sound>> {
        if let Some(begin) = asked.begin {
            self.hush()?;
            self.let_go();
            self.exacting = asked.exacting;
            let (changes, done) = match self.with(|seat, song| (seat.changes(song, &asked.moves, asked.lag), song.done))
            {
                Some((changes, done)) => (changes?, done),
                None => return Ok(None),
            };
            self.trying = Some(Trying {
                events: asked.events.clone(),
                changes,
                from: None,
                at: begin,
                begin,
                heed: if done { begin.max(asked.heed) } else { begin },
                afresh: asked.afresh,
                right: false,
            });
        }
        let Some(mut new) = self.trying.take() else { return Ok(None) };
        if !self.forks || (new.afresh && !self.proven) {
            self.trying = Some(new);
            return Ok(None);
        }
        let made = self.with(|seat, song| seat.listen_on(song, &mut new, asked, fed)).unwrap_or(Ok(None));
        match made {
            Ok(made) => {
                self.trying = Some(new);
                Ok(made)
            }
            Err(Trouble::Stuck(_)) => {
                self.with(|seat, song| seat.send_home(song));
                Ok(None)
            }
            Err(other) => Err(other),
        }
    }

    fn listen_on(
        &mut self,
        song: &mut Song,
        new: &mut Trying,
        asked: &Listen,
        fed: Option<&Sound>,
    ) -> Tried<Option<Sound>> {
        let until = asked.until.min(song.total());
        let at = std::mem::replace(&mut new.at, until);
        let owned = |of: Piece| of.map(<[f32]>::to_vec);
        song.room()?;
        if let (true, Some(fed)) = (song.shape.fed, fed) {
            song.trial.put(at, song.input.part(at, until));
            put(song.trial.window(at, until), piece(fed), asked.settle && song.done, self.least());
        }
        let from = match new.from {
            Some(from) => from,
            None => {
                let first = if new.afresh { Some(at) } else { self.first_change(song, new, at, until) };
                let Some(first) = first else { return Ok(Some(owned(song.old.part(at, until)))) };
                new.from = Some(first);
                first
            }
        };
        if from >= at {
            self.go_from(song, new, from, until)?;
        }
        song.let_go_to(0, until as i64);
        self.wait_for(song, 0, until)?;
        let mut out = owned(song.new[0].part(at, until));
        if from > at {
            for (side, old) in out.iter_mut().zip(song.old.part(at, from)) {
                side[..from - at].copy_from_slice(old);
            }
        }
        Ok(Some(out))
    }

    /// Is what is listened to what a render makes, and not only close (a plug-in that had to run in)? None: it is. Else
    /// why it is not.
    pub fn cold(&self) -> Option<String> {
        let (Some(song), Some(new)) = (&self.song, &self.trying) else { return Some("it has no song".into()) };
        if song.done && (new.from.is_none() || new.right) {
            return None;
        }
        let of = |frames: usize| frames as f64 / f64::from(song.rate);
        let because = if self.let_go.is_empty() { String::new() } else { format!(", {}", self.let_go) };
        let open = format!("open for {:.0} s{because}", self.since.elapsed().as_secs_f64());
        if !song.done {
            return Some(format!("it had not heard the song yet, {open}"));
        }
        let first = new.from.unwrap_or(new.begin);
        let before = |exact: bool| self.marks.iter().filter(move |(at, mark)| mark.exact == exact && **at <= first);
        let near = before(true).next_back().map_or("none".into(), |(at, _)| format!("{:.0} s", of(first - at)));
        Some(format!(
            "edit at {:.0} s, last snapshot before it: {near}, {} more before it are of an older song, {} in all, {open}",
            of(first),
            before(false).count(),
            self.marks.len(),
        ))
    }

    /// The first frame in these at which a first listen can be another sound than what is held of the song: the start
    /// of the plug-in's block, since it is given a block at once.
    fn first_change(&self, song: &Song, new: &Trying, at: usize, until: usize) -> Option<usize> {
        if !song.done {
            return Some(at);
        }
        let least = self.least();
        let apart = |begin: usize, end: usize| -> Option<usize> {
            let (tried, held) = (song.trial.part(begin, end), song.input.part(begin, end));
            let sides = tried.iter().zip(&held);
            sides
                .filter_map(|(a, b)| a.iter().zip(*b).position(|(a, b)| (a - b).abs() > least))
                .min()
                .map(|k| begin + k)
        };
        let mut found = Vec::new();
        if song.shape.fed {
            let (run_in, heed) = (at.max(new.heed.saturating_sub(song.seam)), at.max(new.heed));
            // The devices have run in by then, so this is no edit: it is another song than the one that is held.
            let other = run_in < heed && apart(run_in, heed).is_some();
            found.extend(if other { Some(at) } else { apart(heed, until) });
        }
        let total = song.total() as i64;
        found.extend(changed(&new.events, &song.events).map(|span| frames(span).0));
        found.extend(moved(&new.changes, &song.changes, total).map(|span| frames(span).0));
        let first = at.max(block_of(found.into_iter().min().unwrap_or(until)));
        (first < until).then_some(first)
    }

    /// Send off the copy that plays a first listen: from a mark, or as it was opened and a little earlier.
    fn go_from(&mut self, song: &mut Song, new: &mut Trying, first: usize, until: usize) -> Tried<()> {
        let mark = self.marks.iter().filter(|(at, mark)| mark.exact && **at <= first).map(|row| *row.0).max();
        let mut start = mark.unwrap_or(0);
        let near = (first - start) as f64 <= FAR_S.max(WAIT_S * self.pace) * f64::from(song.rate);
        let marked = mark.is_some() && near;
        if !marked {
            start = if song.done { block_of(first.saturating_sub(seconds(RUN_IN_S, song.rate))) } else { new.begin };
            if song.done && near && mark.is_none() {
                start = 0; // before the song's first mark: it hears all there is
            }
        }
        if song.done {
            song.trial.put(start, song.input.part(start, first));
        }
        self.take += 1;
        song.wipe_all();
        // Where the edit begins it leaves a mark: whoever tries something there tries the next thing there too. Not if
        // it has only run in: a render goes on from a mark as if the plug-in had heard the whole song.
        new.right = (marked || start == 0) && (song.done || new.afresh);
        song.left.set(0, -1);
        let leave = new.right.then_some(first);
        self.start(song, 0, start, marked, Some(leave), until, Some((&new.events, &new.changes)))
    }

    /// End a first listen.
    pub fn hush(&mut self) -> Tried<()> {
        let Some(new) = self.trying.take() else { return Ok(()) };
        self.unmoved = new.from.is_none();
        if new.from.is_none() {
            return Ok(());
        }
        self.with(|seat, song| {
            match seat.stop(song, &[0]) {
                Ok(()) => {}
                Err(Trouble::Stuck(_)) => {
                    seat.send_home(song);
                    return Ok(());
                }
                Err(other) => return Err(other),
            }
            seat.tried = Some(new);
            let Ok(at) = usize::try_from(song.left.get(0)) else { return Ok(()) };
            seat.dismiss(at);
            seat.marks.insert(at, Mark { line: song.line(seat.take, 0, at), take: seat.take, exact: true });
            seat.hot.retain(|mark| seat.marks.contains_key(mark) && *mark != at);
            seat.hot.push(at);
            if seat.hot.len() > HOT {
                let oldest = seat.hot.remove(0);
                seat.dismiss(oldest);
            }
            Ok(())
        })
        .unwrap_or(Ok(()))
    }

    /// What was listened to last is the song now, and what comes after it is as before, also where another change waits
    /// there. Answers what `run` would have for that song, or None where it has to be asked: then nothing has changed
    /// here.
    pub fn accept(&mut self) -> Option<Did> {
        if self.song.as_ref().is_none_or(|song| !song.done) {
            return None;
        }
        self.with(Seat::accept_song).flatten()
    }

    fn accept_song(&mut self, song: &mut Song) -> Option<Did> {
        let Some(new) = &mut self.tried else { return self.unmoved.then(nothing) };
        let (first, last) = (new.from.unwrap_or(0), new.at);
        let (total, over) = (song.total() as i64, last as i64);
        fn on<T: Copy>(new: &mut Vec<T>, old: &[T], at: impl Fn(&T) -> i64, over: i64) {
            new.truncate(new.partition_point(|row| at(row) < over));
            new.extend(&old[old.partition_point(|row| at(row) < over)..]);
        }
        on(&mut new.events, &song.events, |event| event.0, over);
        on(&mut new.changes, &song.changes, |change| change.0, over);
        let mut spans: Vec<(usize, usize)> =
            [changed(&new.events, &song.events), moved(&new.changes, &song.changes, total)]
                .into_iter()
                .flatten()
                .map(frames)
                .collect();
        if song.shape.fed {
            let (tried, held) = (song.trial.part(first, last), song.input.part(first, last));
            let other = |k: usize| tried.iter().zip(&held).any(|(a, b)| a[k] != b[k]);
            spans.extend(first_and_last(0..last - first, other).map(|(a, b)| (first + a, first + b + 1)));
        }
        let Some(low) = spans.iter().map(|span| span.0).min() else {
            self.let_go_of(song);
            return Some(nothing());
        };
        let high = spans.iter().map(|span| span.1).max().unwrap_or(last);
        let held = song.input.part(first, last).map(<[f32]>::to_vec);
        song.input.put(first, song.trial.part(first, last));
        let events = std::mem::replace(&mut song.events, new.events.clone());
        let changes = std::mem::replace(&mut song.changes, new.changes.clone());
        let done = self.adopt(song, block_of(low), high);
        if done.is_none() {
            song.input.put(first, piece(&held));
            (song.events, song.changes) = (events, changes);
        }
        done
    }

    /// The song has changed between these frames. Is that what was listened to last? Then it has been played.
    fn adopt(&mut self, song: &mut Song, low: usize, high: usize) -> Option<Did> {
        // It stays where it is until it is known to be of use: its marks are let go of otherwise.
        let new = self.tried.as_ref()?;
        let (first, last, afresh) = (new.from?, new.at, new.afresh);
        if !new.right || first > low || last < high || new.events != song.events || new.changes != song.changes {
            return None;
        }
        let (tried, fed) = (song.trial.part(first, last), song.input.part(first, last));
        if song.shape.fed && tried.iter().zip(&fed).any(|(a, b)| differ(a, b, self.least())) {
            return None;
        }
        if last < song.total() {
            // It has to have come back to the song of before.
            if self.fx.is_instrument && self.proofs < PROOFS {
                return None;
            }
            let long = seconds(if self.fx.is_instrument { SURE_S } else { JOIN_S }, self.rate);
            let (old, now) = (song.old.part(high, last), song.new[0].part(high, last));
            let alike = last >= high + long && {
                let (old, now) = (song.old.part(last - long, last), song.new[0].part(last - long, last));
                alike_for(old, now, self.rate, self.join_db(), false)
            };
            if !alike && !gone_quiet(old, now, self.rate, self.exacting) {
                return None;
            }
        }
        self.tried = None;
        if last == song.total() && self.fx.is_instrument && !afresh {
            self.look_back(song, song.new[0], high);
            self.write_book();
        }
        self.settle(song, &[Taken { by: 0, into: 0, begin: first, end: last }], first, last, afresh, &[]);
        let sure = self.proofs >= PROOFS;
        Some(did(json!({"sure": sure, "how": "listened to", "from": first, "to": last, "stretches": 1})))
    }

    /// What was listened to last is not the song: nobody goes on from the marks that it left on the way.
    fn let_go(&mut self) {
        self.with(|seat, song| seat.let_go_of(song));
    }

    fn let_go_of(&mut self, song: &mut Song) {
        if self.tried.take().is_none() {
            return;
        }
        for place in song.left_by(0) {
            let _ = tell(&song.line(self.take, 0, place * song.grid), None);
        }
        song.wipe(0);
    }

    /// Let go of every second mark, for want of memory, but not of the last `least`, nor of those where an edit began.
    /// Answers how many it has.
    pub fn thin(&mut self, least: usize) -> usize {
        let plain: Vec<usize> = self.marks.keys().filter(|at| !self.hot.contains(at)).copied().collect();
        let most = plain.len().saturating_sub(least);
        plain.iter().skip(1).step_by(2).take(most).for_each(|at| self.dismiss(*at));
        self.marks.len()
    }

    /// Keep no more marks than this: those where an edit began, the latest first, and of the others some all along the song.
    pub fn keep(&mut self, most: usize) -> usize {
        let hot: Vec<usize> =
            self.hot.iter().rev().filter(|at| self.marks.contains_key(at)).copied().take(most).collect();
        let plain: Vec<usize> = self.marks.keys().filter(|at| !hot.contains(at)).copied().collect();
        let room = most - hot.len();
        let stays = |k: usize| (k + 1) * room / plain.len() > k * room / plain.len();
        let goes: Vec<usize> =
            (0..plain.len()).filter(|k| room < plain.len() && !stays(*k)).map(|k| plain[k]).collect();
        goes.into_iter().for_each(|at| self.dismiss(at));
        self.marks.len()
    }

    // ---- with copies -------------------------------------------------------------------------------------------------

    /// Send a copy off: from a mark, or from the plug-in as it was opened. It plays the song's notes and knobs, or
    /// `other` ones. `trial`: it plays a first listen's input, and where it leaves a mark then, if anywhere.
    #[allow(clippy::too_many_arguments)]
    fn start(
        &mut self,
        song: &mut Song,
        k: usize,
        first: usize,
        from_mark: bool,
        trial: Option<Option<usize>>,
        until: usize,
        other: Option<(&Vec<Event>, &Vec<Change>)>,
    ) -> Tried<()> {
        let stuck = |why: Error| Trouble::Stuck(why.0);
        let (events, changes) = other.unwrap_or((&song.events, &song.changes));
        let (events, changes) = (events.clone(), changes.clone());
        song.at.set(k, first as i64);
        song.until.set(k, until as i64);
        song.gone.set(k, 0);
        song.into.set(k, (k % 2) as i64);
        let room = song.room().map_err(stuck)?;
        let task = Task { k, take: self.take, first, trial: trial.is_some(), leave: trial.flatten(), room };
        if from_mark && let Some(mark) = self.marks.get(&first) {
            let word = Word { task, events, changes, saved: self.saved.clone() };
            return tell(&mark.line, Some(&word)).map_err(stuck);
        }
        // SAFETY: this process has one thread, so its copy is whole.
        match unsafe { libc::fork() } {
            -1 => return Err(Trouble::Stuck(std::io::Error::last_os_error().to_string())),
            0 => {}
            pid => {
                self.pids.insert(k, pid);
                return Ok(());
            }
        }
        // SAFETY: a signal that ends a process ends this one again.
        unsafe { libc::signal(libc::SIGTERM, libc::SIG_DFL) };
        (self.in_copy)();
        let mut fork = Fork::new(task, events, come_in_with(&changes, first as i64));
        let fx = &mut self.fx;
        let played = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            come_in(fx, song, first, &changes)?;
            fork.run(fx, song)
        }));
        if let Ok(Err(why)) = played {
            eprintln!("{}: a copy failed: {why}", self.name);
        }
        // Whoever comes here is this copy, or one of a mark it left: its task says which.
        song.has_gone(fork.task.k);
        go_home()
    }

    /// Wait until copy `k` has come to `frame`.
    fn wait_for(&mut self, song: &Song, k: usize, frame: usize) -> Tried<()> {
        let (mut seen, mut since) = (-1, Instant::now());
        let stuck =
            |how: &str, seen: i64| Err(Trouble::Stuck(format!("a copy of {} {how} at frame {seen}", self.name)));
        loop {
            let at = song.at.get(k);
            if at >= frame as i64 {
                return Ok(());
            }
            if ENDED.load(Relaxed) {
                return Err(Trouble::Ended);
            }
            if at != seen {
                (seen, since) = (at, Instant::now());
            }
            if song.gone.get(k) != 0 {
                return stuck("ended", seen);
            }
            if since.elapsed() > STALL {
                return stuck("hangs", seen);
            }
            if let Some(pid) = self.pids.get(&k).copied()
                && has_ended(pid)
            {
                self.pids.remove(&k);
                return stuck("ended", seen);
            }
            song.news.wait(LOOK);
        }
    }

    fn stop(&mut self, song: &Song, ks: &[usize]) -> Tried<()> {
        ks.iter().for_each(|k| song.let_go_to(*k, STOP));
        let began = Instant::now();
        while ks.iter().any(|k| song.gone.get(*k) == 0) {
            if ENDED.load(Relaxed) {
                return Err(Trouble::Ended);
            }
            if began.elapsed() > STALL {
                return Err(Trouble::Stuck(format!("a copy of {} does not stop", self.name)));
            }
            song.news.wait(LOOK);
        }
        for k in ks {
            if let Some(pid) = self.pids.remove(k) {
                wait_end(pid);
            }
        }
        Ok(())
    }

    fn send_home(&mut self, song: &Song) {
        (0..song.cores).for_each(|k| song.let_go_to(k, STOP));
        for (_k, pid) in self.pids.drain() {
            // SAFETY: a copy of this process that has not been waited for: the number is still its own.
            unsafe { libc::kill(pid, libc::SIGKILL) };
            wait_end(pid);
        }
        // Nobody goes on from what they left.
        for k in 0..song.cores {
            for place in song.left_by(k) {
                let _ = tell(&song.line(self.take, k, place * song.grid), None);
            }
        }
        if let Ok(at) = usize::try_from(song.left.get(0)) {
            let _ = tell(&song.line(self.take, 0, at), None);
        }
        song.wipe_all();
    }

    fn render(&mut self, song: &mut Song, low: usize, high: usize) -> Tried<Did> {
        let (total, rate) = (song.total(), f64::from(song.rate));
        self.take += 1;
        self.worst = -400.0;
        song.wipe_all();
        let exact = self.marks.iter().filter(|(at, mark)| mark.exact && **at <= low).map(|row| *row.0).max();
        let (begin, sure) = (exact.unwrap_or(0), self.proofs >= PROOFS);
        let place = if song.done && sure { next_block(high).min(total) } else { total };
        let free = sure && !self.fx.is_instrument;
        // A stretch after a silence, and where that begins.
        let mut falls = if free && song.done { self.rests(song, low, place) } else { BTreeMap::new() };
        let tail = falls.remove(&total); // it need not play the silence at the song's end either
        let parts: Vec<usize> = std::iter::once(low).chain(falls.keys().copied()).collect();
        let mut cuts = Vec::<(usize, bool)>::new();
        for (n, first) in parts.iter().enumerate() {
            let last = parts.get(n + 1).map_or(tail.filter(|at| *at > 0).unwrap_or(place), |next| falls[next]);
            let share =
                song.cores.saturating_sub(parts.len()) * last.saturating_sub(*first) / place.saturating_sub(low).max(1);
            cuts.extend(falls.contains_key(first).then_some((*first, true)));
            cuts.extend(if free { self.cuts(song, *first, last, 1 + share) } else { Vec::new() });
        }
        let mut tasks = vec![(begin, exact.is_some())];
        tasks.extend(&cuts);
        // Where each one's own place ends.
        let ends: Vec<usize> = tasks[1..].iter().map(|task| task.0).chain([place]).collect();
        let soon = seconds(QUIET_S + 1.0, song.rate); // by then it is mostly known that it rests
        let began = Instant::now();
        for (k, (first, from_mark)) in tasks.iter().enumerate() {
            let until = match tasks.get(k + 1).map(|next| (next.0, falls.get(&next.0))) {
                None => tail.map_or(total, |tail| total.min(tail + soon)),
                Some((next, Some(pause))) => next.min(pause + soon),
                Some((next, None)) => ends[k + 1].min(next + self.ahead(song)),
            };
            self.start(song, k, *first, *from_mark, None, until, None)?;
        }
        let own = if self.proven { None } else { Some(self.own_take(song)?) };
        // The first is right: it goes on from what was right. Each next one takes over where it sounds the same.
        let (mut on, mut since) = (0, low);
        let mut pieces = Vec::<Taken>::new();
        let into = |song: &Song, k: usize| song.into.get(k) as usize;
        let (mut gaps, mut joins, mut rested) = (Vec::<Gap>::new(), 0, 0);
        for k in 1..tasks.len() {
            let start = tasks[k].0;
            if let Some(pause) = falls.get(&start)
                && let Some(rest) = self.come_to_rest(song, on, *pause, start)?
            {
                self.stop(song, &[on])?;
                let end = since.max(hush(song, on, rest, start));
                pieces.push(Taken { by: on, into: into(song, on), begin: since, end });
                gaps.push(Gap { rests: rest.0, good: rest.1, end: start });
                rested += start - rest.0;
                (on, since) = (k, start);
                continue;
            }
            if let Some(met) = self.meet(song, on, song.new[k % 2], start, ends[k], JOIN_S, Some(k))? {
                self.stop(song, &[on])?;
                self.meets = self.meets.max((met - start) as f64 / rate);
                pieces.push(Taken { by: on, into: into(song, on), begin: since, end: met });
                (on, since) = (k, met);
                joins += 1;
                continue;
            }
            // It has played through all of the other's place, and goes on into the next one's: in the array that the
            // other has left, since the next one writes into its own.
            song.let_go_to(on, ends[k] as i64);
            self.wait_for(song, on, ends[k])?;
            self.stop(song, &[k])?;
            pieces.push(Taken { by: on, into: into(song, on), begin: since, end: ends[k] });
            since = ends[k];
            song.into.set(on, (k % 2) as i64);
            if pieces.last().is_some_and(|piece| piece.by == 0) && k == TRIES && falls.is_empty() {
                self.stop(song, &(k + 1..tasks.len()).collect::<Vec<_>>())?;
                break;
            }
        }
        let tried: Vec<_> = tasks[1..].iter().filter(|task| !falls.contains_key(&task.0)).copied().collect();
        self.learn(&tried, joins > 0);
        let mut stop = None;
        if let Some(tail) = tail
            && let Some(rest) = self.come_to_rest(song, on, tail.max(since), total)?
        {
            self.stop(song, &[on])?;
            let end = hush(song, on, rest, total);
            gaps.push(Gap { rests: rest.0, good: rest.1, end: total });
            rested += end - rest.0;
            stop = Some(end);
        }
        if stop.is_none() && song.done && sure {
            let long = if self.fx.is_instrument { SURE_S } else { JOIN_S };
            stop = self.meet(song, on, song.old, place.max(since), total, long, None)?;
        }
        let stop = match stop {
            Some(stop) => stop,
            None => {
                song.let_go_to(on, total as i64);
                self.wait_for(song, on, total)?;
                if total - begin > 10 * song.rate as usize && cuts.is_empty() && tail.is_none() {
                    self.pace = tenth((total - begin) as f64 / rate / began.elapsed().as_secs_f64());
                }
                total
            }
        };
        self.stop(song, &[on])?;
        pieces.push(Taken { by: on, into: into(song, on), begin: since, end: stop });
        let back =
            if song.done && self.fx.is_instrument { self.look_back(song, song.new[0], high) } else { Map::new() };
        self.settle(song, &pieces, low, stop, false, &gaps);
        if let Some(own) = own {
            self.prove(song, &own);
        }
        self.write_book();
        let stretches = pieces.iter().map(|piece| piece.by).collect::<std::collections::BTreeSet<_>>().len();
        let mut answer = did(json!({
            "sure": self.proofs >= PROOFS, "how": if exact.is_some() { "from marks" } else { "from the start" },
            "from": begin, "to": stop, "stretches": stretches, "cut": cuts.len(), "seam_db": tenth(self.worst),
            "rested": rested,
        }));
        answer.extend(back);
        Ok(answer)
    }

    /// The long silences of the song that need not be played between these frames: the mark near the end of each, and
    /// where nothing goes into the plug-in any more. A silence that lasts until the song's end ends there and has no
    /// mark. The mark has heard the song as it was before, but nothing for a while (`come_to_rest`).
    fn rests(&self, song: &Song, low: usize, place: usize) -> BTreeMap<usize, usize> {
        let (least, long, total) = (self.rest(), seconds(QUIET_S, song.rate), song.total());
        let count = if song.shape.fed { total / song.seam } else { 0 };
        let fed = |n: usize| song.input.part(n * song.seam, (n + 1) * song.seam);
        let mut quiet: Vec<bool> = (0..count).map(|n| fed(n).iter().all(|side| still(side, least))).collect();
        quiet.push(false);
        let mut found = BTreeMap::new();
        let mut from = None;
        for (n, rests) in quiet.iter().enumerate() {
            if *rests {
                from.get_or_insert(n);
                continue;
            }
            let Some(from) = from.take() else { continue };
            let (begin, end) = (low.max(from * song.seam), n * song.seam);
            if end + song.seam > total {
                if place > begin + long {
                    found.insert(total, begin);
                }
                continue;
            }
            let first = begin + long + seconds(SPARED_S, song.rate);
            let marks = self.marks.iter().filter(|(at, mark)| mark.exact && first < **at && **at <= end);
            if let Some(mark) = marks.map(|row| *row.0).max()
                && end < place
                && song.old.part(mark - long, mark).iter().all(|side| still(side, HEARD as f32))
            {
                found.insert(mark, begin);
            }
        }
        let mut longest: Vec<usize> = found.keys().filter(|at| **at < total).copied().collect();
        longest.sort_by_key(|at| std::cmp::Reverse(at - found[at]));
        for at in longest.iter().skip(song.cores.saturating_sub(1)) {
            found.remove(at);
        }
        found
    }

    /// What counts as nothing at all, for this plug-in.
    fn rest(&self) -> f32 {
        if self.exacting { 1e-9 } else { HEARD as f32 }
    }

    /// Let copy `on` play from where the song pauses until nothing sounds any more. All that follows until `end`, where
    /// the pause is over or a mark waits, is silence then and need not be played. Answers where that was, and from where
    /// on the marks there are good: the song as it was before may have had more sound there, which is taken out. None:
    /// not before `end`.
    fn come_to_rest(&mut self, song: &Song, on: usize, pause: usize, end: usize) -> Tried<Option<(usize, usize)>> {
        let was = song.old.part(pause, end);
        let loud = was.iter().filter_map(|side| side.iter().rposition(|x| x.abs() > HEARD as f32)).max();
        let after = loud.map_or(0, |last| pause + last + 1);
        let (long, mine) = (seconds(QUIET_S, song.rate), song.new[song.into.get(on) as usize]);
        let mut at = pause + long;
        while at < end {
            if at as i64 > song.until.get(on) {
                song.let_go_to(on, end.min(at + self.ahead(song)) as i64);
            }
            self.wait_for(song, on, at)?;
            if at >= after && gone_quiet(song.old.part(pause, at), mine.part(pause, at), song.rate, self.exacting) {
                return Ok(Some((at, at)));
            }
            if mine.part(at - long, at).iter().all(|side| still(side, self.rest())) {
                return Ok(Some((at, at.max(after + long))));
            }
            at += song.seam;
        }
        Ok(None)
    }

    /// What the stretches of a render say of the plug-in, whether any of them met the one before or none.
    fn learn(&mut self, tried: &[(usize, bool)], met: bool) {
        if met {
            self.lost = 0;
        } else if !tried.is_empty() && tried.len() >= TRIES.min(self.cores - 1) {
            if tried.iter().all(|task| task.1) {
                self.lost += 1;
            } else {
                self.jumps = false; // perhaps a motion that runs from when it was opened: now only from marks
            }
        }
    }

    /// How far a stretch is sent into the next one's place without being asked.
    fn ahead(&self, song: &Song) -> usize {
        block_of(seconds((2.0 * JOIN_S).max(self.meets).min(LONGEST_S), song.rate))
    }

    /// Where the stretches after the first one start, and whether from a mark: evenly, one for each of so many
    /// cores, but rather in a pause of the music or shortly before one.
    fn cuts(&self, song: &Song, first: usize, last: usize, cores: usize) -> Vec<(usize, bool)> {
        if self.lost >= 2 || last <= first {
            return Vec::new();
        }
        let shortest = seconds(SHORTEST_S.max(1.25 * self.meets).min(LONGEST_S), song.rate);
        let count = cores.min((last - first) / shortest);
        let near = (last - first) / count.max(1) / 2;
        let (pauses, wakes) = pauses(song);
        let mut found = Vec::<(usize, bool)>::new();
        for k in 1..count {
            let even = first + k * (last - first) / count;
            // How little a mark is worth here: how long until the music has paused, and how far off it is.
            let far = |mark: usize| {
                let after = wakes.get(wakes.partition_point(|wake| *wake < mark)).map_or(2 * near, |wake| wake - mark);
                after.min(2 * near) as f64 + mark.abs_diff(even) as f64 / 4.0
            };
            let reach = near.max(song.grid / 2);
            let marks = self.marks.keys().filter(|mark| mark.abs_diff(even) <= reach);
            let mark = marks.min_by(|a, b| far(**a).total_cmp(&far(**b)));
            let at = match mark {
                Some(mark) => *mark,
                None if !self.jumps => continue,
                None => {
                    let quiet = pauses.iter().filter(|pause| pause.abs_diff(even) <= near);
                    quiet.min_by_key(|pause| pause.abs_diff(even)).copied().unwrap_or(block_of(even))
                }
            };
            let before = found.last().map_or(first, |cut| cut.0);
            if at >= before + shortest / 2 && at + shortest / 2 <= last {
                found.push((at, mark.is_some()));
            }
        }
        found
    }

    /// Let copy `on` play from `start` until it has been the same as `other` (which copy `by` is writing) for `long_s`
    /// seconds that sound. Answers where that was, or None: not before `end`.
    #[allow(clippy::too_many_arguments)]
    fn meet(
        &mut self,
        song: &Song,
        on: usize,
        other: Rows,
        start: usize,
        end: usize,
        long_s: f64,
        by: Option<usize>,
    ) -> Tried<Option<usize>> {
        let (mut at, mut held, mut quiet) = (start, 0, 0);
        let mine = song.new[song.into.get(on) as usize];
        while at + song.seam <= end {
            let stop = at + song.seam;
            if stop as i64 > song.until.get(on) {
                song.let_go_to(on, end.min(at + self.ahead(song)).max(stop) as i64);
            }
            for k in [Some(on), by].into_iter().flatten() {
                self.wait_for(song, k, stop)?;
            }
            let apart = apart_db(other.part(at, stop), mine.part(at, stop));
            at = stop;
            let Some(apart) = apart else {
                quiet += 1;
                let rests = || gone_quiet(other.part(start, at), mine.part(start, at), song.rate, self.exacting);
                if by.is_none() && f64::from(quiet) * SEAM_S >= QUIET_S && rests() {
                    return Ok(Some(at));
                }
                continue;
            };
            quiet = 0;
            held = if apart < self.join_db() { held + 1 } else { 0 };
            let long = f64::from(held) * SEAM_S;
            if long >= long_s && (apart < WELL_DB || long >= long_s + MORE_S || at + song.seam > end) {
                self.worst = self.worst.max(apart);
                return Ok(Some(at));
            }
        }
        Ok(None)
    }

    /// An instrument has played to the song's end: would it have been right to stop where it sounded as before for
    /// `SURE_S`? Counts the proofs, and answers after how many seconds that was.
    fn look_back(&mut self, song: &Song, new: Rows, high: usize) -> Did {
        if self.proofs < 0 || self.proofs >= PROOFS {
            return Map::new();
        }
        let (mut met, mut held, mut after) = (None, 0, 0);
        let late = |met: usize| tenth((met as f64 - high as f64) / f64::from(song.rate));
        for at in (next_block(high)..(song.total() + 1).saturating_sub(song.seam)).step_by(song.seam) {
            let Some(apart) = apart_db(song.old.part(at, at + song.seam), new.part(at, at + song.seam)) else {
                continue;
            };
            let same = apart < JOIN_DB;
            match met {
                None => {
                    held = if same { held + 1 } else { 0 };
                    met = (f64::from(held) * SEAM_S >= SURE_S).then_some(at + song.seam);
                }
                Some(_) if same => after += 1,
                Some(met) => {
                    self.proofs = -1; // never: something was asleep
                    return did(json!({"met_s": late(met), "kept_to_it": false}));
                }
            }
        }
        if f64::from(after) * SEAM_S >= SURE_S {
            self.proofs += 1;
        }
        did(met.map_or_else(|| json!({"met_s": null}), |met| json!({"met_s": late(met), "kept_to_it": true})))
    }

    /// The new sound becomes the song's, and the marks left on the way take the place of the old ones there. `anew`: to
    /// its last bit. `gaps`: what was not played, since it is silence. The marks there are still good where the song as it
    /// was before had been silent too for `QUIET_S`: an edit may have put a sound in there after them.
    fn settle(&mut self, song: &mut Song, pieces: &[Taken], low: usize, stop: usize, anew: bool, gaps: &[Gap]) {
        let limit = TRIM_DB.min(self.join_db());
        let (old, long, least) = (song.old, seconds(QUIET_S, song.rate), self.rest());
        let quiet = |at: usize| old.part(at.saturating_sub(long), at).iter().all(|side| still(side, least));
        let rested = |gap: &Gap, at: usize| gap.rests < at && at <= gap.end && (gap.good < at || quiet(at));
        let still_good: Vec<usize> =
            self.marks.keys().filter(|at| gaps.iter().any(|gap| rested(gap, **at))).copied().collect();
        let (begin, end) = if song.done && !anew {
            news(song.old, song.new, song.seam, pieces, low, stop, limit)
        } else {
            (low, stop)
        };
        for taken in pieces {
            let (a, b) = (taken.begin.max(begin), taken.end.min(end));
            if a < b {
                song.old.put(a, song.new[taken.into].part(a, b));
            }
        }
        song.done = true;
        if low == 0 {
            self.let_go = "";
        }
        for k in 0..song.cores {
            for place in song.left_by(k) {
                let at = place * song.grid;
                let line = song.line(self.take, k, at);
                if pieces.iter().any(|taken| taken.by == k && taken.begin <= at && at <= taken.end) {
                    self.dismiss(at);
                    self.marks.insert(at, Mark { line, take: self.take, exact: true });
                } else {
                    let _ = tell(&line, None);
                }
            }
        }
        for (at, mark) in &mut self.marks {
            if low < *at && *at < stop && mark.take != self.take && !still_good.contains(at) {
                mark.exact = false; // it has heard the song as it was before
            }
        }
    }
}

/// From where to where the new sound is another than the old: what lies around that keeps its old samples.
pub(crate) fn news(
    old: Rows,
    new: [Rows; 2],
    seam: usize,
    pieces: &[Taken],
    low: usize,
    stop: usize,
    limit: f64,
) -> (usize, usize) {
    let seam = seam as i64;
    let same = |at: i64| {
        pieces.iter().all(|taken| {
            let (a, b) = ((taken.begin as i64).max(at), (taken.end.min(stop) as i64).min(at + seam));
            if a >= b {
                return true;
            }
            let (a, b) = (a as usize, b as usize);
            let (old, now) = (old.part(a, b), new[taken.into].part(a, b));
            match apart_db(old, now) {
                Some(apart) => apart < limit,
                // As good as silent, but a distortion after it can make much of that.
                None => !old.iter().zip(&now).any(|(old, now)| differ(old, now, HEARD_AS_ONE)),
            }
        })
    };
    let (mut begin, mut end) = (low as i64, stop as i64);
    while begin < stop as i64 && same(begin) {
        begin += seam;
    }
    while end > begin && same(end - seam) {
        end -= seam;
    }
    (begin.min(stop as i64) as usize, end.max(0) as usize)
}

/// The pieces of the song in which nothing goes into the plug-in, and where sound comes back after them.
fn pauses(song: &Song) -> (Vec<usize>, Vec<usize>) {
    let (count, seam) = (song.total() / song.seam, song.seam);
    if !song.shape.fed {
        return (Vec::new(), Vec::new());
    }
    let quiet: Vec<bool> = (0..count).map(|k| is_silent(song.input.part(k * seam, (k + 1) * seam))).collect();
    let pauses = (0..count).filter(|k| quiet[*k]).map(|k| k * seam).collect();
    let wakes = (1..count).filter(|k| quiet[k - 1] && !quiet[*k]).map(|k| k * seam).collect();
    (pauses, wakes)
}

fn frames((first, last): (i64, i64)) -> (usize, usize) {
    (first.max(0) as usize, last.max(0) as usize)
}

/// The device's plug-in, open and warm.
fn opened(device: &Value, blobs: &Path, rate: u32, loaded: Option<Loaded>) -> Result<Plugin> {
    let mut fx = Plugin::load(device, blobs, rate, loaded)?;
    settle(vec![&mut fx])?;
    if fx.is_vst3() {
        fx.delay = fx.latency(); // some know it only once they have been run
    }
    Ok(fx)
}

fn has_ended(pid: i32) -> bool {
    // SAFETY: a copy of this process. It only takes note of its end.
    unsafe { libc::waitpid(pid, std::ptr::null_mut(), libc::WNOHANG) != 0 }
}

fn wait_end(pid: i32) {
    // SAFETY: as above.
    unsafe { libc::waitpid(pid, std::ptr::null_mut(), 0) };
}

fn still(side: &[f32], least: f32) -> bool {
    side.iter().all(|x| x.abs() <= least)
}

/// Copy `on` has come to rest and is stopped. Answers how far its sound counts: where the song had more sound before, its
/// silence takes the place of that.
fn hush(song: &Song, on: usize, (at, good): (usize, usize), end: usize) -> usize {
    if good == at {
        return at;
    }
    for side in song.new[song.into.get(on) as usize].part_mut(at, end) {
        side.fill(0.0);
    }
    end
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::compare::piece;

    #[test]
    fn a_song_that_ends_blocks_before_its_room_is_compared() {
        // A plug-in that answers late has room past the song's end (December 29, 2026: nothing of a song of 100 bars was heard).
        for (over, long) in [(1000, 1000), (1000, 1100), (1000, 1600), (1024, 2000), (3, 5000)] {
            let mut held = vec![0f32; 2 * long];
            let rows = Rows::of(&mut held);
            let mut fed = [vec![0.5f32; over], vec![0.25f32; over]];
            assert_eq!(put(rows, piece(&fed), false, 0.0), Some((0, long)));
            assert_eq!(put(rows, piece(&fed), true, 0.0), None, "{over} of {long}");
            fed[1][over - 1] = 0.75;
            let first = (over - 1) / BLOCK * BLOCK;
            assert_eq!(put(rows, piece(&fed), true, 0.0), Some((first, (first + BLOCK).min(long))));
            assert_eq!(rows.part(over - 1, over)[1], [0.75]);
        }
    }
}
