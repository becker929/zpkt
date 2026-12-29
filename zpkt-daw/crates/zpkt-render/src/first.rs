//! The edited place first: what an edit sounds like there, before the song is rendered (`zpkt.daw.first`, which says
//! more). The stretch around the edit is made in rounds, each a bit longer than the last, and every device goes on in
//! each where it stopped. Where the song goes on as before after the edit, the song is there with it: that of before
//! with the stretch in it.

use std::any::Any;
use std::collections::{HashMap, HashSet, VecDeque};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, Condvar, LazyLock, Mutex, PoisonError};
use std::time::Instant;

use zpkt_base::project::{get, list, text};
use zpkt_base::{Error, Project, Result, Value};
use zpkt_dsp::device::Settings;
use zpkt_dsp::{Memory, Stereo};
use zpkt_host::compare::{JOIN_DB, Piece, alike_for, apart_db, gone_quiet, part, piece};
use zpkt_host::hosted::{self, Hosted, Native, Parallel, Play};
use zpkt_host::listening::{Listening, Stretch};
use zpkt_host::model::{Note, no, seen};
use zpkt_host::steps::BLOCK;

use crate::house::{Borrowed, Chain, House, keepable};
use crate::place::{Place, place, stretch};
use crate::pool::{each, lock};
use crate::rack::{self, Pad};
use crate::render::{Job, Kind, Render};
use crate::store::cut;
use crate::{Sound, round, silence};

/// A filter has run in after so long, where listening starts.
const LEAD_S: f64 = 2.0;
/// Of the first round, after the edit begins; each next one is twice as long.
const PIECE_S: f64 = 0.5;
/// Frames: more than any device of Live's looks ahead (its Compressor: 10 ms).
const AHEAD: usize = 512;
/// The stretch is the song of before again once it has been that for so long: longer than an echo takes.
const HOLD_S: f64 = 2.0;
/// So many are under way at once while it goes on, a plug-in in one and the next plug-in in the one before.
const ROUNDS: usize = 3;
/// Of a round.
const LONGEST_S: f64 = 16.0;
/// An edit in two places so far from each other: what lies between them is not played.
const APART_S: f64 = 15.0;
const THREADS: usize = 64;

/// Jobs that remember nothing: a round works out only what is new, from so many seconds before it (an edge or a glide
/// can begin there).
fn piecewise(kind: Kind) -> Option<f64> {
    match kind {
        Kind::Mix | Kind::Refader => Some(0.0),
        Kind::Clips | Kind::Fader | Kind::Send => Some(1.0),
        Kind::Late | Kind::Ours | Kind::Live => None,
    }
}

fn frames_of(long_s: f64, rate: u32) -> usize {
    (long_s * f64::from(rate)) as usize
}

/// A sound that gets longer.
#[derive(Default)]
struct Grown(Sound);

impl Grown {
    fn put(&mut self, at: usize, piece: &Sound) {
        for (side, piece) in self.0.iter_mut().zip(piece) {
            if side.len() < at + piece.len() {
                side.resize(at + piece.len(), 0.0);
            }
            side[at..at + piece.len()].copy_from_slice(piece);
        }
    }
}

/// A device of Live's in our version, given the same stretch of a sound again and again, a little longer each time: it
/// works out only what is new. The last `late` frames of what it is given are not the song's yet.
struct Onward {
    name: String,
    settings: Settings,
    rate: u32,
    late: usize,
    key: Option<Arc<Sound>>,
    memory: Memory,
    /// So far what it was given is the song's, and so far its sound is.
    heard: usize,
    at: usize,
    made: Grown,
}

impl Hosted for Onward {
    fn name(&self) -> &str {
        &self.name
    }

    fn run(&mut self, audio: Option<&Sound>, play: &Play) -> Result<Sound> {
        let frames = play.frames;
        let wide = |sound: &Sound, begin: usize, end: usize| -> Stereo {
            seen(sound, begin, end).map(|side| side.into_iter().map(f64::from).collect())
        };
        let part = |begin: usize, end: usize, memory: &mut Memory, last: bool| -> Sound {
            let fed =
                audio.map_or_else(|| [vec![0.0; end - begin], vec![0.0; end - begin]], |fed| wide(fed, begin, end));
            let key = self.key.as_ref().map(|key| wide(key, begin, end));
            let made = self.settings.run(fed, key, f64::from(self.rate), memory, last);
            made.map(|side| side.into_iter().map(|sample| sample as f32).collect())
        };
        let sure = self.heard.max(frames.saturating_sub(self.late));
        if sure > self.heard {
            let made = part(self.heard, sure, &mut self.memory, false);
            self.made.put(self.at, &made);
            (self.heard, self.at) = (sure, self.at + made[0].len());
        }
        if frames > sure {
            let made = part(sure, frames, &mut self.memory.clone(), true);
            self.made.put(self.at, &made);
        }
        Ok(seen(&self.made.0, 0, frames))
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }
}

/// Chains side by side, or the pads of a Drum Rack, in the same way: only what is new is summed.
struct Beside {
    fx: Box<dyn Hosted>,
    late: usize,
    made: Grown,
    done: usize,
    held: Vec<rack::Held>,
}

impl Beside {
    fn new(fx: Box<dyn Hosted>, late: usize) -> Beside {
        Beside { fx, late, made: Grown::default(), done: 0, held: Vec::new() }
    }
}

/// Every chain over the same sound, and their sum from frame `since` on.
fn beside(chains: &mut [Chain], audio: Option<&Sound>, play: &Play, since: usize) -> Result<Sound> {
    let play = Play { notes: &[], ..*play };
    let empty;
    let audio = match audio {
        Some(audio) => audio,
        None => {
            empty = silence(play.frames);
            &empty
        }
    };
    let one = |chain: &mut Chain| -> Result<Sound> {
        let mut sound: Option<Sound> = None;
        for fx in chain {
            sound = Some(fx.run(Some(sound.as_ref().unwrap_or(audio)), &play)?);
        }
        Ok(seen(sound.as_ref().unwrap_or(audio), since, play.frames))
    };
    let mut out = silence(play.frames - since);
    for sound in each(chains.len(), chains.iter_mut().collect(), one) {
        // Summed in the chains' own order, whichever was done first.
        for (out, side) in out.iter_mut().zip(sound?) {
            out.iter_mut().zip(side).for_each(|(out, sample)| *out += sample);
        }
    }
    Ok(out)
}

impl Hosted for Beside {
    fn name(&self) -> &str {
        self.fx.name()
    }

    fn is_instrument(&self) -> bool {
        self.fx.is_instrument()
    }

    fn run(&mut self, audio: Option<&Sound>, play: &Play) -> Result<Sound> {
        let at = self.done.min(play.frames);
        let new = if let Some(rack) = self.fx.as_any().downcast_mut::<rack::Rack>() {
            rack.onward(at, &mut self.held, play)?
        } else if let Some(row) = self.fx.as_any().downcast_mut::<Parallel>() {
            beside(&mut row.chains, audio, play, at)?
        } else {
            return no(format!("{} is no rack", self.fx.name()));
        };
        self.made.put(at, &new);
        self.done = self.done.max(play.frames.saturating_sub(self.late));
        Ok(seen(&self.made.0, 0, play.frames))
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }
}

// ---- the rounds -------------------------------------------------------------------------------------------------------

/// One job of one round.
struct Task {
    job: usize,
    frames: usize,
    /// So many that it needs are not done.
    waits: usize,
    then: Vec<usize>,
    /// The tasks of this round that make what it is made of, by their sound's name.
    from: Vec<(String, usize)>,
    made: Option<Result<Arc<Sound>>>,
}

#[derive(Default)]
struct Tasks {
    all: Vec<Task>,
    ready: VecDeque<usize>,
    over: bool,
}

#[derive(Default)]
struct Board {
    tasks: Mutex<Tasks>,
    /// There is work, or it is over.
    work: Condvar,
    done: Condvar,
}

/// Where each job of a round is on the board.
type Round = Vec<usize>;

impl Board {
    fn wait(&self, task: usize) -> Result<Arc<Sound>> {
        let mut tasks = lock(&self.tasks);
        loop {
            if let Some(made) = &tasks.all[task].made {
                return made.clone();
            }
            tasks = self.done.wait(tasks).unwrap_or_else(PoisonError::into_inner);
        }
    }

    /// Nobody waits for these sounds any more.
    fn forget(&self, round: &Round) {
        let mut tasks = lock(&self.tasks);
        for task in round {
            tasks.all[*task].made = Some(no("this round is over"));
        }
    }

    fn end(&self) {
        lock(&self.tasks).over = true;
        self.work.notify_all();
    }
}

/// What a job of `piecewise` has made, and how much of it is the song's.
#[derive(Default)]
struct Sums {
    made: Grown,
    done: usize,
}

/// The song's jobs over a stretch of it, open and ready to go on. The threads that do the rounds share it.
struct Stage<'a> {
    render: &'a Render,
    jobs: Vec<Arc<Job>>,
    /// Where making the stretch begins: its first frame, and beat.
    begin: usize,
    beat: f64,
    /// So far the sounds of the cache are looked at.
    until: AtomicUsize,
    chains: HashMap<String, Mutex<Chain>>,
    /// So many frames at the end of a job's sound are not made yet.
    late: HashMap<String, usize>,
    listening: Vec<Arc<Listening>>,
    sums: Mutex<HashMap<String, Arc<Mutex<Sums>>>>,
    cached: Mutex<HashMap<String, (usize, Arc<Sound>)>>,
    board: Board,
    /// They go back once the stretch is over.
    _opened: Mutex<Vec<Box<dyn Hosted>>>,
}

impl Stage<'_> {
    /// The stretch of a sound that is in the cache.
    fn slice(&self, fp: &str) -> Result<Arc<Sound>> {
        let until = self.until.load(Relaxed);
        if let Some((end, sound)) = lock(&self.cached).get(fp)
            && *end >= until
        {
            return Ok(sound.clone());
        }
        let sound = Arc::new(self.render.store().piece(fp, self.begin, until)?);
        lock(&self.cached).insert(fp.to_owned(), (until, sound.clone()));
        Ok(sound)
    }

    /// Have every job go on until it has made so many frames. `before` is the round that it goes on from.
    fn begin(&self, frames: usize, before: Option<&Round>) -> Round {
        let mut held = lock(&self.board.tasks);
        let tasks = &mut *held;
        let mut round = Round::new();
        let mut there: HashMap<&str, usize> = HashMap::new();
        for (k, job) in self.jobs.iter().enumerate() {
            let me = tasks.all.len();
            // What it waits for has been put on the board before it.
            let from: Vec<(String, usize)> = {
                let mut seen = HashSet::new();
                let deps = job.deps.iter().filter(|dep| seen.insert(*dep));
                deps.filter_map(|dep| Some((dep.clone(), *there.get(dep.as_str())?))).collect()
            };
            let mut waits = 0;
            for task in from.iter().map(|(_, task)| *task).chain(before.map(|before| before[k])) {
                if tasks.all[task].made.is_none() {
                    tasks.all[task].then.push(me);
                    waits += 1;
                }
            }
            tasks.all.push(Task { job: k, frames, waits, then: Vec::new(), from, made: None });
            if waits == 0 {
                tasks.ready.push_back(me);
            }
            there.insert(&job.fp, me);
            round.push(me);
        }
        drop(held);
        self.board.work.notify_all();
        round
    }

    /// A thread that does what is ready.
    fn work(&self) {
        let mut tasks = lock(&self.board.tasks);
        loop {
            if tasks.over {
                return;
            }
            let Some(me) = tasks.ready.pop_front() else {
                tasks = self.board.work.wait(tasks).unwrap_or_else(PoisonError::into_inner);
                continue;
            };
            let (job, frames) = (self.jobs[tasks.all[me].job].clone(), tasks.all[me].frames);
            let from: HashMap<String, Result<Arc<Sound>>> = tasks.all[me]
                .from
                .iter()
                .filter_map(|(fp, task)| Some((fp.clone(), tasks.all[*task].made.clone()?)))
                .collect();
            drop(tasks);
            let made = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| self.make(&job, frames, &from)))
                .unwrap_or_else(|_| no(format!("{}: a device failed", job.track_name)));
            drop(from);
            tasks = lock(&self.board.tasks);
            tasks.all[me].made = Some(made);
            for next in std::mem::take(&mut tasks.all[me].then) {
                tasks.all[next].waits -= 1;
                if tasks.all[next].waits == 0 {
                    tasks.ready.push_back(next);
                    self.board.work.notify_one();
                }
            }
            self.board.done.notify_all();
        }
    }

    /// One job's sound, `frames` long from where making it begins.
    fn make(&self, job: &Job, frames: usize, from: &HashMap<String, Result<Arc<Sound>>>) -> Result<Arc<Sound>> {
        let load = |fp: &str| from.get(fp).cloned().unwrap_or_else(|| self.slice(fp));
        let Some(chain) = self.chains.get(&job.fp) else {
            if let Some(back_s) = piecewise(job.kind) {
                return self.add(job, &load, frames, back_s);
            }
            let short = |fp: &str| -> Result<Arc<Sound>> {
                let sound = load(fp)?;
                Ok(if sound[0].len() == frames { sound } else { Arc::new(cut(&sound, 0, frames)) })
            };
            return self.render.worked_out(job, &short, self.beat, frames);
        };
        let mut chain = lock(chain);
        let mut sound = job.input().map(&load).transpose()?;
        let gone = self.beat - self.render.start;
        let notes: Vec<Note> = match get(&job.more, "notes") {
            Value::Null => Vec::new(),
            notes => serde_json::from_value(notes.clone())?,
        };
        let notes: Vec<Note> =
            notes.into_iter().map(|[pitch, at, long, velocity]| [pitch, at - gone, long, velocity]).collect();
        for (k, (device, fx)) in list(&job.more, "devices").iter().zip(chain.iter_mut()).enumerate() {
            if let Some(key) = get(get(&job.more, "keys"), &k.to_string()).as_str() {
                if let Some(fx) = fx.as_any().downcast_mut::<Onward>() {
                    fx.key = Some(load(key)?);
                } else if let Some(fx) = fx.as_any().downcast_mut::<Native>() {
                    fx.key = Some(seen(&*load(key)?, 0, frames));
                }
            }
            let notes = if k == 0 { notes.as_slice() } else { &[] };
            let play = Play::new(frames, self.render.tempo, self.beat, notes);
            sound = Some(Arc::new(hosted::play(fx, device, sound.as_deref(), self.render.options.rate, &play)?));
        }
        sound.ok_or_else(|| Error(format!("{}: a stage with no device", job.track_name)))
    }

    /// What a job that remembers nothing makes, as far as it has not made it in an earlier round.
    fn add(
        &self,
        job: &Job,
        load: &dyn Fn(&str) -> Result<Arc<Sound>>,
        frames: usize,
        back_s: f64,
    ) -> Result<Arc<Sound>> {
        let rate = self.render.options.rate;
        let sums = lock(&self.sums).entry(job.fp.clone()).or_default().clone();
        let mut sums = lock(&sums);
        let at = sums.done.saturating_sub(frames_of(back_s, rate));
        let beat = self.beat + at as f64 / f64::from(rate) * self.render.tempo / 60.0;
        let new = |fp: &str| -> Result<Arc<Sound>> { Ok(Arc::new(cut(&*load(fp)?, at, frames))) };
        let made = self.render.worked_out(job, &new, beat, frames - at)?;
        let done = sums.done;
        sums.made.put(done, &cut(&made, done - at, frames - at));
        sums.done = done.max(frames.saturating_sub(self.late.get(&job.fp).copied().unwrap_or(0)));
        Ok(Arc::new(seen(&sums.made.0, 0, frames)))
    }

    fn made(&self, goals: &[String], round: &Round) -> Result<Vec<Arc<Sound>>> {
        let here = |fp: &String| self.jobs.iter().position(|job| job.fp == *fp);
        goals.iter().map(|fp| here(fp).map_or_else(|| self.slice(fp), |k| self.board.wait(round[k]))).collect()
    }
}

// ---- one stretch ------------------------------------------------------------------------------------------------------

/// Some beats of the song as a render would make it, ahead of the render.
pub struct First<'a> {
    render: &'a Render,
    house: &'a Arc<House>,
    goals: Vec<String>,
    /// The edit is heard before it too.
    everywhere: bool,
    first: usize,
    edit: usize,
    end: usize,
    begin: usize,
    beat: f64,
    /// Each goal's sound in the song before the edit, to come to `joined`, and where the edit ends.
    was: Vec<Arc<Sound>>,
    over: usize,
    /// Other places that the edit changes, further on. Where the song is as before until the next of them, it is `joined`
    /// without them, and they are left here.
    rest: VecDeque<Place>,
    jobs: Vec<Arc<Job>>,
    /// Each goal's sound in the whole song, once `pieces` has ended (or none).
    pub joined: Vec<Arc<Sound>>,
    /// The plug-ins hold the joined song.
    pub taken: bool,
    /// What kept it from being joined to the song of before, where something did.
    pub why: String,
}

struct Build<'a> {
    of: &'a First<'a>,
    exacting: HashSet<String>,
    listening: Vec<Arc<Listening>>,
    opened: Vec<Box<dyn Hosted>>,
}

impl<'a> First<'a> {
    pub fn new(
        render: &'a Render,
        house: &'a Arc<House>,
        goals: Vec<String>,
        (begin, edit, end): (f64, f64, f64),
        everywhere: bool,
    ) -> Result<First<'a>> {
        let frame = |beat: f64| {
            round((beat - render.start) * (60.0 / render.tempo) * f64::from(render.options.rate)).max(0) as usize
        };
        let first = frame(begin);
        let end = frame(end).min(render.frames);
        if first >= end {
            return no("the song ends before that place");
        }
        let lead = first.saturating_sub(frames_of(LEAD_S, render.options.rate)) / BLOCK * BLOCK;
        let beat = render.start + lead as f64 / f64::from(render.options.rate) / (60.0 / render.tempo);
        let mut out = First {
            render,
            house,
            goals,
            everywhere,
            first,
            edit: first.max(frame(edit)),
            end,
            begin: lead,
            beat,
            was: Vec::new(),
            over: end,
            rest: VecDeque::new(),
            jobs: Vec::new(),
            joined: Vec::new(),
            taken: false,
            why: String::new(),
        };
        out.jobs = out.needed()?;
        Ok(out)
    }

    /// Come to the whole song: `was` is each goal's sound in the song before the edit, which ends at beat `over`.
    pub fn after(mut self, was: Vec<Arc<Sound>>, over: f64, rest: impl IntoIterator<Item = Place>) -> First<'a> {
        self.over = self.end.max(self.frame(over));
        self.was = was;
        self.rest = rest.into_iter().collect();
        self
    }

    fn frame(&self, beat: f64) -> usize {
        let of = self.render;
        round((beat - of.start) * 60.0 / of.tempo * f64::from(of.options.rate)).max(0) as usize
    }

    fn rate(&self) -> u32 {
        self.render.options.rate
    }

    /// What has to be worked out, inputs before what hears them.
    fn needed(&self) -> Result<Vec<Arc<Job>>> {
        let (mut must, mut stack) = (HashSet::new(), self.goals.clone());
        while let Some(fp) = stack.pop() {
            if !must.contains(&fp) && !self.render.store().have(&fp) {
                stack.extend(self.render.job(&fp).map(|job| job.deps.clone()).unwrap_or_default());
                must.insert(fp);
            }
        }
        let all = self.render.needed(&self.goals).into_iter().filter(|fp| must.contains(fp));
        let jobs: Vec<Arc<Job>> = all.filter_map(|fp| self.render.job(&fp)).collect();
        for job in &jobs {
            if job.kind == Kind::Live {
                return no(format!("{} has a stage that only Live can make", job.track_name));
            }
            if job.heavy() && !keepable(list(&job.more, "devices")) {
                return no(format!("{} has a plug-in that cannot be kept open", job.track_name));
            }
        }
        Ok(jobs)
    }

    fn open(&self) -> Result<Stage<'a>> {
        let blobs = self.render.project().dir.join("blobs");
        let mut chains = HashMap::new();
        for job in self.jobs.iter().filter(|job| job.kind == Kind::Ours) {
            let chain = self.house.open_chain(list(&job.more, "devices"), &blobs, self.rate())?;
            chains.insert(job.fp.clone(), chain);
        }
        let exacting = self.house.exacting(&self.render.jobs());
        let mut build = Build { of: self, exacting, listening: Vec::new(), opened: Vec::new() };
        let mut late: HashMap<String, usize> = HashMap::new();
        let mut open = HashMap::new();
        for job in &self.jobs {
            let mut behind = job.deps.iter().filter_map(|dep| late.get(dep)).copied().max().unwrap_or(0);
            if let Some(chain) = chains.remove(&job.fp) {
                let (chain, after) = build.ahead(chain, behind, job, false)?;
                open.insert(job.fp.clone(), Mutex::new(chain));
                behind = after + AHEAD;
            }
            late.insert(job.fp.clone(), behind);
        }
        Ok(Stage {
            render: self.render,
            jobs: self.jobs.clone(),
            begin: self.begin,
            beat: self.beat,
            until: AtomicUsize::new(0),
            chains: open,
            late,
            listening: build.listening,
            sums: Mutex::default(),
            cached: Mutex::default(),
            board: Board::default(),
            _opened: Mutex::new(build.opened),
        })
    }

    /// Make the stretch in pieces, one after another: `tell` gets each, a sound for every goal. Then the whole song,
    /// where it comes to that.
    pub fn pieces(&mut self, tell: &mut dyn FnMut(Vec<Sound>)) -> Result<()> {
        let stage = self.open()?;
        let done = std::thread::scope(|threads| {
            for _ in 0..THREADS.min(4 * stage.jobs.len()).max(1) {
                threads.spawn(|| stage.work());
            }
            let done = self.rounds(&stage, tell);
            stage.listening.iter().for_each(|one| one.stop()); // rounds that nobody waits for any more
            stage.board.end();
            done
        });
        each(THREADS, stage.listening.iter().collect(), |one: &Arc<Listening>| one.close());
        done
    }

    fn rounds(&mut self, stage: &Stage, tell: &mut dyn FnMut(Vec<Sound>)) -> Result<()> {
        let rate = self.rate();
        let late = self.goals.iter().filter_map(|fp| stage.late.get(fp)).copied().max().unwrap_or(0);
        let mut step = frames_of(PIECE_S, rate);
        let mut ends = vec![(self.edit + step).min(self.end)];
        while let Some(last) = ends.last().copied().filter(|last| *last < self.end) {
            step *= 2;
            ends.push((last + step).min(self.end));
        }
        let until = (self.end + late).min(self.render.frames);
        stage.until.store(until, Relaxed);
        let mut rounds: Vec<(usize, Round)> = Vec::new();
        for end in ends {
            let before = rounds.last().map(|(_, round)| round);
            let round = stage.begin((end + late).min(until) - self.begin, before);
            rounds.push((end, round));
        }
        let mut at = self.first;
        for (k, (end, round)) in rounds.iter().enumerate() {
            let made = stage.made(&self.goals, round)?;
            tell(made.iter().map(|sound| cut(sound, at - self.begin, end - self.begin)).collect());
            at = *end;
            if k > 0 {
                stage.board.forget(&rounds[k - 1].1);
            }
        }
        let (mut new, mut whys) = (Vec::new(), Vec::new());
        for one in &stage.listening {
            if let Some(why) = one.cold()? {
                new.push(one.fx.name.as_str());
                whys.push(format!("{}: {why}", one.fx.name));
            }
        }
        if self.was.is_empty() {
            return Ok(());
        }
        if !new.is_empty() {
            self.why = format!("{} had to run in ({})", new.join(", "), whys.join("; "));
            return Ok(());
        }
        if let Some((_, last)) = rounds.pop() {
            self.go_on(stage, last, late)?;
        }
        if !self.joined.is_empty() {
            stage.listening.iter().for_each(|one| one.stop());
            stage.board.end();
            let took = each(THREADS, stage.listening.iter().collect(), |one: &Arc<Listening>| one.accept());
            self.taken = took.into_iter().collect::<Result<Vec<bool>>>()?.into_iter().all(|took| took);
        }
        Ok(())
    }

    /// From the end of the stretch on, until each goal is the song of before again, or else to the song's end. Both give
    /// the whole song (`joined`), but for what the `rest` changes in it.
    fn go_on(&mut self, stage: &Stage, last: Round, late: usize) -> Result<()> {
        let (rate, song) = (self.rate(), self.render.frames);
        stage.until.store(song, Relaxed);
        lock(&stage.cached).clear();
        for one in &stage.listening {
            one.over.store(self.over, Relaxed);
            one.settles.store(true, Relaxed);
        }
        let (mut last, mut gone) = (last, None::<Round>);
        let mut waiting: VecDeque<(usize, Round)> = VecDeque::new();
        let mut ends = self.later(late, self.end);
        let (mut first, mut furthest) = (true, self.end);
        loop {
            while waiting.len() < ROUNDS
                && let Some(end) = ends.pop_front()
            {
                furthest = end;
                let round = stage.begin((end + late).min(song) - self.begin, Some(&last));
                last.clone_from(&round);
                waiting.push_back((end, round));
            }
            let Some((end, round)) = waiting.pop_front() else {
                // The next place comes before it is as before: they are one.
                let Some(next) = self.rest.pop_front() else { return no("the song has no end") };
                self.over = self.over.max(self.frame(next.end));
                stage.listening.iter().for_each(|one| one.over.store(self.over, Relaxed));
                ends = self.later(late, furthest.max(self.end));
                continue;
            };
            let made = stage.made(&self.goals, &round)?;
            let made: Vec<Piece> =
                made.iter().map(|sound| part(piece(sound), self.first - self.begin, end - self.begin)).collect();
            if first && !self.began_alike(&made) {
                return Ok(());
            }
            first = false;
            if end == song || (end >= self.over + frames_of(HOLD_S, rate) && self.goes_on(stage, &made)) {
                for (was, now) in self.was.iter().zip(&made) {
                    let mut whole = Sound::clone(was);
                    for (side, now) in whole.iter_mut().zip(now) {
                        side[self.first..self.first + now.len()].copy_from_slice(now);
                    }
                    self.joined.push(Arc::new(whole));
                }
                return Ok(());
            }
            if let Some(gone) = gone.replace(round) {
                stage.board.forget(&gone);
            }
        }
    }

    /// Where the rounds after the stretch end: close together at first, since most edits are over soon. None goes into
    /// the next place of the `rest`.
    fn later(&self, late: usize, mut at: usize) -> VecDeque<usize> {
        let rate = self.rate() as usize;
        let (mut step, mut out) = (rate, VecDeque::new());
        let until = self.rest.front().map_or(self.render.frames, |next| self.frame(next.begin));
        while at + step + late + rate < until {
            at += step;
            out.push_back(at);
            if at - self.end >= 8 * rate {
                step = (2 * step).min(frames_of(LONGEST_S, self.rate()));
            }
        }
        if self.rest.is_empty() {
            out.push_back(self.render.frames);
        }
        out
    }

    /// Is the stretch the song of before until shortly before the edit? If not, some device had not run in. (A device
    /// that looks ahead, and a plug-in with a delay, answer an edit before it comes.) Silence will do: nothing is left
    /// there of what a device would have to remember.
    fn began_alike(&mut self, made: &[Piece]) -> bool {
        let rate = self.rate();
        let long = (self.edit - self.first).saturating_sub(rate as usize / 4).min(frames_of(HOLD_S, rate));
        for (was, now) in self.was.iter().zip(made) {
            let (before, now) = (part(piece(was), self.first, self.first + long), part(*now, 0, long));
            if long > BLOCK && !alike_for(before, now, rate, JOIN_DB, true) {
                self.why = format!("what comes before the edit is {}", far(before, now));
                return false;
            }
        }
        true
    }

    /// Is this stretch of each goal the song of before again at its end, and every plug-in back where it was?
    fn goes_on(&mut self, stage: &Stage, made: &[Piece]) -> bool {
        let (rate, long) = (self.rate(), frames_of(HOLD_S, self.rate()));
        for (was, now) in self.was.iter().zip(made) {
            let frames = now[0].len();
            let before = part(piece(was), self.first, self.first + frames);
            let (then, last) =
                (part(before, frames - long.min(frames), frames), part(*now, frames - long.min(frames), frames));
            if !alike_for(then, last, rate, JOIN_DB, false) && !gone_quiet(before, *now, rate, false) {
                self.why = format!("the song itself is {}", far(then, last));
                return false;
            }
        }
        if let Some(other) = stage.listening.iter().find(|one| !one.goes_on(HOLD_S)) {
            self.why = format!("{} is not as before", other.fx.name);
            return false;
        }
        self.why.clear();
        true
    }
}

fn far(was: Piece, now: Piece) -> String {
    apart_db(was, now).map_or_else(|| "silent, as before".into(), |far| format!("{far:.0} dB from the one before"))
}

impl Build<'_> {
    /// A chain that is open, each plug-in in it as one that is listened to, and how late its sound is.
    fn ahead(&mut self, chain: Chain, mut late: usize, job: &Job, inside: bool) -> Result<(Chain, usize)> {
        let (mut out, mut lag) = (Chain::new(), 0);
        for mut fx in chain {
            if fx.as_any().is::<Borrowed>() {
                let one = self.listens(&mut fx, late, if inside { 0 } else { lag }, job, out.is_empty() && !inside)?;
                self.opened.push(fx);
                lag += one.delay();
                late += one.delay() + BLOCK;
                self.listening.push(one.clone());
                out.push(Box::new(one));
                continue;
            }
            if let Some(row) = fx.as_any().downcast_mut::<Parallel>() {
                let mut latest = 0;
                for chain in &mut row.chains {
                    let (made, after) = self.ahead(std::mem::take(chain), late, job, true)?;
                    *chain = made;
                    latest = latest.max(after);
                }
                late = latest;
                out.push(Box::new(Beside::new(fx, late)));
                continue;
            }
            if let Some(rack) = fx.as_any().downcast_mut::<rack::Rack>() {
                late = self.pads(&mut rack.pads, late, job)?;
                out.push(Box::new(Beside::new(fx, late)));
                continue;
            }
            let still = |native: &&mut Native| {
                native.settings.moves.as_ref().is_none_or(Vec::is_empty)
                    && native.settings.switch.as_ref().is_none_or(Vec::is_empty)
            };
            if let Some(native) = fx.as_any().downcast_mut::<Native>().filter(still) {
                let (settings, rate) = (native.settings.native.clone(), native.rate);
                let (tempo, start_beat) = (self.of.render.tempo, self.of.beat);
                let clock = zpkt_dsp::envelope::Clock { rate: f64::from(rate), tempo, start_beat };
                fx = Box::new(Onward {
                    name: fx.name().to_owned(),
                    settings,
                    rate,
                    late: late.max(AHEAD),
                    key: None,
                    memory: Memory::from(clock.song_frame()),
                    heard: 0,
                    at: 0,
                    made: Grown::default(),
                });
            }
            late += AHEAD;
            out.push(fx);
        }
        Ok((out, late))
    }

    fn listens(
        &self,
        fx: &mut Box<dyn Hosted>,
        late: usize,
        lag: usize,
        job: &Job,
        plays: bool,
    ) -> Result<Arc<Listening>> {
        let Some(fx) = fx.as_any().downcast_mut::<Borrowed>() else { return no("no plug-in that is kept open") };
        let of = self.of;
        let notes = if plays && !get(&job.more, "notes").is_null() {
            serde_json::from_value(get(&job.more, "notes").clone())?
        } else {
            Vec::new()
        };
        let stretch = Stretch {
            moves: fx.lent.moves.clone(),
            lag,
            notes,
            begin: of.begin,
            heed: if of.everywhere { of.begin } else { of.first },
            frames: of.render.frames,
            start_beat: of.render.start,
            late,
            most: fx.lent.most,
            exacting: self.exacting.contains(&job.fp),
            song: job.fp.clone(),
        };
        Ok(Arc::new(Listening::new(fx.loan.fx.clone(), stretch)?))
    }

    fn pads(&mut self, pads: &mut [Pad], late: usize, job: &Job) -> Result<usize> {
        let mut latest = late;
        for pad in pads {
            // A return chain comes after the pads that it hears.
            let late = if pad.returns { latest } else { late };
            let after = match &mut pad.rack {
                Some(rack) => self.pads(rack, late, job)?,
                None => late,
            };
            let (devices, after) = self.ahead(std::mem::take(&mut pad.devices), after, job, true)?;
            pad.devices = devices;
            latest = latest.max(after);
        }
        Ok(latest)
    }
}

// ---- an edit ----------------------------------------------------------------------------------------------------------

/// What this process remembers of the edits before.
#[derive(Default)]
struct Past {
    /// Each project's state as it was rendered last, by its folder, and the beat that was listened to.
    last: HashMap<PathBuf, Arc<Project>>,
    spot: HashMap<PathBuf, f64>,
    /// The fingerprints of songs that were joined to the one of before.
    joined: HashSet<String>,
    /// The projects in which one of them turned out to be another.
    off: HashSet<PathBuf>,
}

static PAST: LazyLock<Mutex<Past>> = LazyLock::new(Mutex::default);

/// Was this song joined to the one of before?
pub fn was_joined(fp: &str) -> bool {
    lock(&PAST).joined.contains(fp)
}

/// A joined song of this project was another: from now on they are rendered.
pub fn no_more_joins(folder: &Path) {
    lock(&PAST).off.insert(folder.to_owned());
}

/// The edited place of one track, as a file.
#[derive(Clone, Debug)]
pub struct Heard {
    pub name: String,
    pub file: PathBuf,
    /// The beats it plays.
    pub begin: f64,
    pub end: f64,
    /// That making it took, and its first piece.
    pub seconds: f64,
    pub soon: f64,
}

/// How an edit is listened to.
#[derive(Default)]
pub struct Ask<'a> {
    /// Another beat to listen to.
    pub at: Option<f64>,
    /// And until which beat at least.
    pub until: Option<f64>,
    pub play: bool,
    /// The project without its edits.
    pub saved: Option<Arc<Project>>,
    /// The edit is what is new since this one; without it, since the last time here, and the first time since `saved`.
    pub before: Option<Arc<Project>>,
    /// Each edit has a file of its own, for who shows more than the last one.
    pub apart: bool,
    /// Gets each file as soon as it is there.
    pub tell: Option<&'a mut dyn FnMut(&Heard)>,
}

/// Before `render` makes the song: a file with the edited place for each of these tracks, in the beats that were asked
/// for. None where nobody knows of an edit there, or where it cannot be made; that is said. After that the song may still
/// be made from it (`First::joined`): `render` then has it.
pub fn hear(render: &mut Render, house: &Arc<House>, names: &[&str], say: &dyn Fn(&str), ask: Ask) -> Vec<Heard> {
    let began = Instant::now();
    let mut out = Vec::new();
    match listen(render, house, names, began, ask, &mut out) {
        Ok(said) if said.is_empty() => {}
        Ok(said) => say(&said),
        Err(why) => {
            // Whatever it is, the song is still to be made.
            say(&format!("the edited place does not come before the song: {why}"));
            out.clear();
        }
    }
    out
}

fn listen(
    render: &mut Render,
    house: &Arc<House>,
    names: &[&str],
    began: Instant,
    mut ask: Ask,
    out: &mut Vec<Heard>,
) -> Result<String> {
    let project = render.project_arc();
    let folder = project.dir.clone();
    let (before, spot, off) = {
        let mut past = lock(&PAST);
        let last = past.last.insert(folder.clone(), project.clone());
        (ask.before.take().or(last).or(ask.saved.take()), past.spot.get(&folder).copied(), past.off.contains(&folder))
    };
    let where_ = before.as_ref().map(|before| place(before, &project)).transpose()?.flatten();
    let within = |at: f64| render.asked_start <= at && at < render.asked_end;
    let mut at = ask.at;
    if at.is_none()
        && let Some(found) = &where_
    {
        let mut beat = if found.everywhere { spot.unwrap_or(found.begin) } else { found.begin };
        if found.everywhere && !within(beat) {
            beat = render.asked_start;
        }
        at = Some(beat);
    }
    let Some(at) = at.filter(|at| within(*at)) else { return Ok(String::new()) };
    lock(&PAST).spot.insert(folder, at);
    let (mut goals, mut called) = (Vec::new(), Vec::new());
    for name in names {
        let track = project.track(name)?;
        if let Some(fp) = render.post(track)? {
            called.push(text(track, "name").to_owned());
            goals.push(fp);
        }
    }
    let everywhere = where_.as_ref().is_none_or(|found| found.everywhere);
    let whole = where_.clone().unwrap_or(Place { begin: at, end: at, everywhere: true, spans: Vec::new() });
    let mut parts = VecDeque::from([whole]);
    if !parts[0].everywhere && at == parts[0].begin {
        parts = parts[0].parts(APART_S * project.tempo() / 60.0).into();
    }
    let Some(one) = parts.pop_front() else { return Ok(String::new()) };
    let (begin, at, end) = stretch(&one, Some(at), ask.until);
    let (begin, end) = (begin.max(render.asked_start), end.min(render.asked_end));
    let was = match &before {
        Some(before) if !everywhere && !off => song_before(render, before, &called)?,
        _ => Vec::new(),
    };
    let over = if was.is_empty() { end } else { one.end };
    let mut made = First::new(render, house, goals.clone(), (begin, at, end), everywhere)?.after(was, over, parts);
    if made.jobs.is_empty() && !ask.play {
        return Ok(String::new()); // the song itself is there as soon
    }
    let (mut pieces, mut soon, mut failed) = (vec![silence(0); goals.len()], None, Ok(()));
    let long = made.end - made.first;
    made.pieces(&mut |piece| {
        let took = began.elapsed().as_secs_f64();
        let soon = *soon.get_or_insert(took);
        for (all, piece) in pieces.iter_mut().zip(piece) {
            all.iter_mut().zip(piece).for_each(|(all, piece)| all.extend(piece));
        }
        if pieces.first().is_none_or(|all| all[0].len() < long) {
            return;
        }
        for (k, sound) in std::mem::take(&mut pieces).into_iter().enumerate() {
            match render.write_first(&called[k], sound, if ask.apart { &goals[k] } else { "" }) {
                Err(why) => failed = Err(why),
                Ok(file) => {
                    let heard = Heard { name: called[k].clone(), file, begin, end, seconds: took, soon };
                    if let Some(tell) = &mut ask.tell {
                        tell(&heard);
                    }
                    if ask.play && k == 0 {
                        play(&heard.file);
                    }
                    out.push(heard);
                }
            }
        }
    })?;
    failed?;
    while !made.joined.is_empty()
        && let Some(following) = made.rest.pop_front()
    {
        // The song has the edit in its first place now, and so have the plug-ins.
        let held = made.taken;
        let (over, rest, was) = (following.end, std::mem::take(&mut made.rest), std::mem::take(&mut made.joined));
        made = First::new(render, house, goals.clone(), stretch(&following, None, None), false)?.after(was, over, rest);
        made.pieces(&mut |_| ())?;
        made.taken &= held;
    }
    for (fp, song) in goals.iter().zip(&made.joined) {
        render.join(fp, song.clone());
        lock(&PAST).joined.insert(fp.clone());
        if made.taken {
            lock(&render.shared.taken).insert(fp.clone());
        }
    }
    let there = format!("{:.2} s in", began.elapsed().as_secs_f64());
    Ok(match (made.joined.is_empty(), made.why.is_empty()) {
        (false, true) => format!("the song goes on as before after that: it is there too, {there}"),
        (false, false) => format!("the song was played to its end, and is there too, {there}: {}", made.why),
        (true, false) => format!("the song is rendered after that: {}", made.why),
        (true, true) => String::new(),
    })
}

/// The sound of these tracks before the edit, where the cache has all of them.
fn song_before(render: &Render, project: &Project, names: &[String]) -> Result<Vec<Arc<Sound>>> {
    let mut state = render.fork(project.clone());
    let project = state.project_arc();
    let mut fps = Vec::new();
    for name in names {
        match state.post(project.track(name)?)?.filter(|fp| render.store().have(fp)) {
            Some(fp) => fps.push(fp),
            None => return Ok(Vec::new()),
        }
    }
    fps.iter().map(|fp| render.store().load(fp)).collect()
}

/// Play a file, on a Mac.
fn play(file: &Path) {
    if let Ok(mut player) = std::process::Command::new("afplay").arg(file).spawn() {
        std::thread::spawn(move || player.wait());
    }
}
