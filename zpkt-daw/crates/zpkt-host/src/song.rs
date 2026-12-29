//! What a plug-in's process and its copies share about the song at hand, and the work of one copy.

use std::fs::{DirBuilder, File, OpenOptions, remove_dir_all};
use std::io::{Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::PathBuf;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use zpkt_base::{Error, Result};

use crate::compare::SEAM_S;
use crate::hosted::lead_in;
use crate::model::{Change, Event};
use crate::plugin::{Clock, Plugin};
use crate::score::{Saved, joined, told, turned};
use crate::shared::{Bell, Block, Cells, Rows};
use crate::steps::{BLOCK, LEAD_FRAMES, PARAM_AHEAD, changes_within, short_first, within};

/// A copy looks up from its work this often.
pub const STEP: usize = 32 * BLOCK;
/// On the board: go home.
pub const STOP: i64 = -1;
/// Who waits for another process looks at the board this often in any case: one that was killed rings no bell.
pub const LOOK: Duration = Duration::from_millis(50);

/// A song's shape: how long its arrays are, the tempo, the beat it starts at, whether sound goes into the plug-in, and
/// how many frames of the arrays come before the song's own first.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Shape {
    pub total: usize,
    pub tempo: f64,
    pub start: f64,
    pub fed: bool,
    pub pad: usize,
}

/// It is made once for a shape and stays while the song keeps it.
pub struct Song {
    pub shape: Shape,
    pub rate: u32,
    pub cores: usize,
    /// A mark every so many frames.
    pub grid: usize,
    pub seam: usize,
    /// Who asks sees these two: what goes into the plug-in, and what is held of its sound.
    pub blocks: [Block; 2],
    pub input: Rows,
    pub old: Rows,
    /// Only while something is played (`room`).
    slate: Option<Block>,
    pub new: [Rows; 2],
    pub trial: Rows,
    pub fed_by: Rows,
    /// Where a first listen has left a mark.
    pub left: Cells,
    /// The frame each copy has come to, the frame each may go to, whether it has ended, and which of `new` it writes to.
    pub at: Cells,
    pub until: Cells,
    pub gone: Cells,
    pub into: Cells,
    /// Rung when a copy has come further, and for each copy when it may go further.
    pub news: Bell,
    pub go: Vec<Bell>,
    /// A row for each copy: 1 where it left a mark.
    board: Cells,
    pub places: usize,
    pub folder: PathBuf,
    home: i32,
    /// `old` holds a finished render.
    pub done: bool,
    pub events: Vec<Event>,
    pub changes: Vec<Change>,
}

pub fn this_process() -> i32 {
    // SAFETY: it only answers a number.
    unsafe { libc::getpid() }
}

impl Song {
    pub fn new(shape: Shape, rate: u32, cores: usize, mark_s: f64) -> Result<Song> {
        let whole = |seconds: f64| (seconds * f64::from(rate)) as usize / BLOCK * BLOCK;
        let (total, grid) = (shape.total, whole(mark_s).max(BLOCK));
        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_nanos();
        // macOS takes a name of 30 letters at most.
        let name = format!("zpkt-{:x}-{:x}", std::process::id(), now as u64 & 0xFF_FFFF_FFFF);
        let block = |of: &str| Block::new(format!("{name}{of}"), (8 * total).max(1));
        let blocks = [block("i")?, block("o")?];
        let folder = std::env::temp_dir().join(format!("zpkt-kept-{name}"));
        DirBuilder::new().mode(0o700).create(&folder)?;
        let places = total / grid + 2;
        Ok(Song {
            input: blocks[0].rows(0, total),
            fed_by: blocks[0].rows(0, total),
            old: blocks[1].rows(0, total),
            shape,
            rate,
            cores,
            grid,
            seam: whole(SEAM_S).max(BLOCK),
            blocks,
            slate: None,
            new: [Rows::NONE; 2],
            trial: Rows::NONE,
            left: Cells::new(1)?,
            at: Cells::new(cores)?,
            until: Cells::new(cores)?,
            gone: Cells::new(cores)?,
            into: Cells::new(cores)?,
            news: Bell::new()?,
            go: (0..cores).map(|_| Bell::new()).collect::<Result<_>>()?,
            board: Cells::new(cores * places)?,
            places,
            folder,
            home: this_process(),
            done: false,
            events: Vec::new(),
            changes: Vec::new(),
        })
    }

    pub fn total(&self) -> usize {
        self.shape.total
    }

    /// Room to play into, unless there is some: three times the song's own sound, so it is let go of again (`clear`).
    pub fn room(&mut self) -> Result<String> {
        if self.slate.is_none() {
            let name = slate_of(&self.blocks[0].name);
            self.write_to(Block::new(name, (24 * self.total()).max(1))?);
        }
        Ok(self.slate.as_ref().map(|slate| slate.name.clone()).unwrap_or_default())
    }

    /// The same in a copy of a mark that was left before there was this room.
    fn enter(&mut self, name: &str) -> Result<()> {
        self.write_to(Block::open(name, (24 * self.total()).max(1))?);
        Ok(())
    }

    fn write_to(&mut self, slate: Block) {
        let total = self.total();
        // Stretches write by turns into one or the other. The third is the input of a first listen.
        self.new = [slate.rows(0, total), slate.rows(2 * total, total)];
        self.trial = slate.rows(4 * total, total);
        self.slate = Some(slate);
    }

    /// Let go of that room, and in the seat for good. A mark that kept it would hold all of it.
    pub fn clear(&mut self) {
        (self.new, self.trial, self.input) = ([Rows::NONE; 2], Rows::NONE, self.fed_by);
        self.slate = None;
    }

    pub fn has_room(&self) -> bool {
        self.slate.is_some()
    }

    /// The marks that copy `k` has left, by their place.
    pub fn left_by(&self, k: usize) -> Vec<usize> {
        self.board.marked(k * self.places, self.places)
    }

    /// Copy `k` may go to this frame, or home (`STOP`).
    pub fn let_go_to(&self, k: usize, frame: i64) {
        self.until.set(k, frame);
        self.go[k].ring();
    }

    /// Copy `k` has ended.
    pub fn has_gone(&self, k: usize) {
        self.gone.set(k, 1);
        self.news.ring();
    }

    pub fn wipe(&self, k: usize) {
        (0..self.places).for_each(|place| self.board.set(k * self.places + place, 0));
    }

    pub fn wipe_all(&self) {
        self.board.fill(0);
    }

    /// The line to the mark that copy `k` of this take left at a frame.
    pub fn line(&self, take: usize, k: usize, at: usize) -> PathBuf {
        self.folder.join(format!("{take}-{k}-{at}"))
    }
}

impl Drop for Song {
    fn drop(&mut self) {
        if self.home == this_process() {
            let _ = remove_dir_all(&self.folder);
        }
    }
}

/// The name of the room to play into, by that of a song's input.
pub fn slate_of(input: &str) -> String {
    format!("{}s", &input[..input.len().saturating_sub(1)])
}

fn alive(pid: i32) -> bool {
    // SAFETY: no signal is sent. It only asks.
    unsafe { libc::kill(pid, 0) == 0 }
}

/// The silence Live runs a plug-in on before frame `first`. In it the plug-in is told what its parameters are there.
pub fn come_in(fx: &mut Plugin, song: &Song, first: usize, changes: &[Change]) -> Result<()> {
    let shape = &song.shape;
    let before = first.saturating_sub(shape.pad) as f64;
    let beat = shape.start + before * shape.tempo / 60.0 / f64::from(song.rate);
    let values: Vec<Change> = told(changes, first as i64 + 1)
        .into_iter()
        .map(|(param, value)| ((LEAD_FRAMES - PARAM_AHEAD) as i64, param, value))
        .collect();
    lead_in(fx, shape.tempo, beat, &values)
}

/// The plug-in over frames `begin` to `end` of the song's arrays. Their first `pad` frames are none of the song's: they
/// make a block of the arrays one of the plug-in's, whose first can be a short one (`steps::param_steps`).
pub fn span(
    fx: &mut Plugin,
    song: &Song,
    out: Rows,
    begin: usize,
    end: usize,
    events: &[Event],
    changes: &[Change],
) -> Result<()> {
    let pad = song.shape.pad;
    let begin = begin.max(pad);
    if begin >= end {
        return Ok(());
    }
    assert!(end <= out.len());
    let back = pad as i64;
    let notes: Vec<Event> =
        within(events, begin as i64, end as i64).iter().map(|(at, data)| (at - back, *data)).collect();
    let knobs: Vec<Change> =
        changes_within(changes, begin as i64, end as i64).iter().map(|(at, p, v)| (at - back, *p, *v)).collect();
    let fed = song.shape.fed.then(|| song.input.from(pad).map(<*mut f32>::cast_const));
    let clock = Clock::new(song.shape.tempo, song.shape.start);
    // SAFETY: both arrays are as long as the song, and `end` lies in it.
    unsafe { fx.span(fed, out.from(pad), (begin - pad, end - pad), &notes, &knobs, short_first(begin), clock) }
}

/// What a copy is to do.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Task {
    pub k: usize,
    pub take: usize,
    pub first: usize,
    /// It plays a first listen's input, and leaves a mark at `leave`, if anywhere.
    pub trial: bool,
    pub leave: Option<usize>,
    pub room: String,
}

/// What wakes a mark. Nothing: it is not needed any more.
#[derive(Serialize, Deserialize)]
pub struct Word {
    pub task: Task,
    pub events: Vec<Event>,
    pub changes: Vec<Change>,
    pub saved: Saved,
}

fn open_line(line: &PathBuf) -> Result<File> {
    // Opened to read and write, it has no end to run into.
    Ok(OpenOptions::new().read(true).write(true).custom_flags(libc::O_CLOEXEC).open(line)?)
}

/// Say something to a mark.
pub fn tell(line: &PathBuf, word: Option<&Word>) -> Result<()> {
    let text = serde_json::to_vec(&word)?;
    let mut all = (text.len() as u64).to_le_bytes().to_vec();
    all.extend(text);
    Ok(open_line(line)?.write_all(&all)?)
}

fn hear(ear: &mut File) -> Result<Option<Word>> {
    let mut long = [0; 8];
    ear.read_exact(&mut long)?;
    let mut text = vec![0; u64::from_le_bytes(long) as usize];
    ear.read_exact(&mut text)?;
    Ok(serde_json::from_slice(&text)?)
}

/// The work of one copy: the plug-in, from `task.first` on, as far as the board lets it.
pub struct Fork {
    pub task: Task,
    /// The song's notes as this copy has heard them, and what it still has to be told of them.
    heard: Vec<Event>,
    events: Vec<Event>,
    changes: Vec<Change>,
}

impl Fork {
    /// Of a plug-in that has just been opened, or has just come in at `task.first`.
    pub fn new(task: Task, heard: Vec<Event>, changes: Vec<Change>) -> Fork {
        let events = joined(&heard, &[], task.first as i64);
        Fork { task, heard, events, changes }
    }

    /// Answers when it is sent home. By then it may be another copy, one of a mark that it left: `task.k` says which.
    pub fn run(&mut self, fx: &mut Plugin, song: &mut Song) -> Result<()> {
        while !self.play(fx, song)? {}
        Ok(())
    }

    /// True: it is sent home. False: this is a copy of a mark now, with a task of its own.
    fn play(&mut self, fx: &mut Plugin, song: &mut Song) -> Result<bool> {
        let (k, trial, leave) = (self.task.k, self.task.trial, self.task.leave);
        song.input = if trial { song.trial } else { song.fed_by };
        let mut at = self.task.first;
        let mut looked = Instant::now();
        loop {
            let until = song.until.get(k);
            if until == STOP {
                return Ok(true);
            }
            let until = until as usize;
            if at >= until {
                song.go[k].wait(LOOK);
                if looked.elapsed() > Duration::from_secs(2) {
                    looked = Instant::now();
                    if !alive(song.home) {
                        return Ok(true);
                    }
                }
                continue;
            }
            let next = (at / song.grid + 1) * song.grid;
            let here = leave.filter(|leave| *leave > at).unwrap_or(until);
            let stop = until.min(at + STEP).min(next).min(here);
            let out = song.new[song.into.get(k) as usize];
            span(fx, song, out, at, stop, &self.events, &self.changes)?;
            at = stop;
            song.at.set(k, at as i64);
            song.news.ring();
            let marked = at.is_multiple_of(song.grid) && at < song.total() && !(trial && leave.is_none());
            if (leave == Some(at) || marked) && self.leave_mark(song, at)? {
                return Ok(false);
            }
        }
    }

    /// Leave a copy waiting here. Answers false at once to who goes on, and true, whenever the copy is wanted, to a copy
    /// of it with a task of its own.
    fn leave_mark(&mut self, song: &mut Song, at: usize) -> Result<bool> {
        let line = song.line(self.task.take, self.task.k, at);
        // Its line is there before the mark is announced, and open before there are two of them: a word that comes while
        // nobody has it open is lost.
        let name = std::ffi::CString::new(line.to_string_lossy().as_bytes()).map_err(|why| Error(why.to_string()))?;
        // SAFETY: a path that ends.
        if unsafe { libc::mkfifo(name.as_ptr(), 0o600) } != 0 {
            return Err(std::io::Error::last_os_error().into());
        }
        let mut ear = open_line(&line)?;
        // SAFETY: this process has one thread, so its copy is whole.
        match unsafe { libc::fork() } {
            0 => {}
            -1 => return Ok(false), // so many processes are not allowed: the song goes on without this mark
            _ => {
                if self.task.leave == Some(at) {
                    song.left.set(0, at as i64);
                } else {
                    song.board.set(self.task.k * song.places + at / song.grid, 1);
                }
                return Ok(false);
            }
        }
        song.clear();
        loop {
            let mut asked = libc::pollfd { fd: ear.as_raw_fd(), events: libc::POLLIN, revents: 0 };
            // SAFETY: one of them, and it is there for the call.
            if unsafe { libc::poll(&raw mut asked, 1, 5000) } <= 0 {
                reap();
                if !alive(song.home) {
                    left_behind(song);
                }
                continue;
            }
            let Ok(Some(word)) = hear(&mut ear) else { go_home() };
            // SAFETY: as above.
            if unsafe { libc::fork() } == 0 {
                self.task = word.task;
                song.enter(&self.task.room)?;
                self.events = joined(&word.events, &self.heard, at as i64);
                self.heard = word.events;
                self.changes = turned(&word.changes, &self.changes, at as i64, &word.saved);
                return Ok(true);
            }
            reap();
        }
    }
}

/// The seat was ended before it could tidy up: a mark that it left does it.
fn left_behind(song: &Song) -> ! {
    let input = &song.blocks[0].name;
    [input, &song.blocks[1].name, &slate_of(input)].into_iter().for_each(|name| crate::shared::unlink(name));
    let _ = remove_dir_all(&song.folder);
    go_home()
}

/// End this copy, and take nothing down: some plug-ins crash then.
pub fn go_home() -> ! {
    // SAFETY: nothing is left to do.
    unsafe { libc::_exit(0) }
}

fn reap() {
    // SAFETY: it only takes note of copies that have ended.
    while unsafe { libc::waitpid(-1, std::ptr::null_mut(), libc::WNOHANG) } > 0 {}
}
