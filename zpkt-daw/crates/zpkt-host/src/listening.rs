//! A kept plug-in while a stretch of the song is listened to before the song is rendered: each `run` is given that
//! stretch from its first frame, a little longer each time, and only the new end of it is played.

use std::any::Any;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, Mutex, MutexGuard};

use zpkt_base::Result;

use crate::compare::{HEARD_AS_ONE, JOIN_DB, Piece, alike_for, gone_quiet, part, piece, seconds};
use crate::hosted::{Hosted, Play};
use crate::kept::KeptPlugin;
use crate::model::{Event, Move, Note, Sound, no, seen, silence};
use crate::seat::{JOIN_S, Listen, SURE_S, exact_join_db};
use crate::shared::Rows;
use crate::song::Shape;
use crate::steps::{self, BLOCK, SILENCE_BLOCK, SILENCE_PEAK, all_under};

/// Who listens to an edit looks up from it this often: perhaps nobody wants more of it (`stop`).
const LISTEN_S: f64 = 2.0;
/// A plug-in that is listened to is as before again after so long: longer than an echo takes.
const REST_S: f64 = 2.0;

/// What of the song is listened to, and what the plug-in is told in it.
#[derive(Clone, Debug, Default)]
pub struct Stretch {
    pub moves: Vec<Move>,
    pub lag: usize,
    pub notes: Vec<Note>,
    /// The stretch's first frame in the song, whose render is `frames` long and starts at `start_beat`.
    pub begin: usize,
    /// Before this frame a change of the input is none.
    pub heed: usize,
    pub frames: usize,
    pub start_beat: f64,
    /// The last frames of what it is given are not the song's yet: the plug-ins before it still hold them back.
    pub late: usize,
    pub most: usize,
    pub exacting: bool,
    /// The fingerprint of the job that the stretch is of.
    pub song: String,
}

pub struct Listening {
    pub fx: Arc<KeptPlugin>,
    of: Stretch,
    delay: usize,
    pad: usize,
    /// Where in the song the edit has ended, for `goes_on`.
    pub over: AtomicUsize,
    /// What comes now is no more for listening, but to come back to the song of before.
    pub settles: AtomicBool,
    /// Nobody wants any more of it (`stop`).
    enough: AtomicBool,
    state: Mutex<State>,
}

struct State {
    /// In the frames of the seat's arrays. None: nothing was played yet.
    at: Option<usize>,
    /// Its sound as it makes it, and as the next device gets it.
    raw: Sound,
    out: Sound,
    /// So far that is what the seat holds of the song, to the last bit.
    same: bool,
    /// What the seat has played. The rest is known without it (`rests`).
    fed: usize,
    /// So far what goes into it is not what the seat holds of the song.
    other: usize,
    /// It is as before since then, and rests.
    back: bool,
}

fn grow(sound: &mut Sound, frames: usize) {
    for side in sound.iter_mut().filter(|side| side.len() < frames) {
        side.resize(frames, 0.0);
    }
}

impl Listening {
    pub fn new(fx: Arc<KeptPlugin>, of: Stretch) -> Result<Listening> {
        let delay = fx.delay()?;
        let pad = if of.moves.is_empty() { 0 } else { of.lag % BLOCK };
        let state = State { at: None, raw: silence(0), out: silence(0), same: true, fed: 0, other: 0, back: false };
        Ok(Listening {
            fx,
            delay,
            pad,
            over: AtomicUsize::new(of.frames),
            settles: AtomicBool::new(false),
            enough: AtomicBool::new(false),
            state: Mutex::new(state),
            of,
        })
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
    }

    fn total(&self) -> usize {
        self.of.frames + self.delay + self.pad
    }

    /// What the seat holds of the song.
    fn old(&self) -> Rows {
        self.fx.rows(self.total())[1]
    }

    /// The stretch so far, `frames` long.
    pub fn onward(&self, audio: Option<&Sound>, frames: usize, tempo: f64) -> Result<Sound> {
        let mut held = self.state();
        let state = &mut *held;
        let (shift, total) = (self.of.begin + self.pad, self.total());
        let whole = self.of.begin + frames >= self.of.frames; // the song's end: nobody holds anything back any more
        let until =
            if whole { total } else { ((shift + frames).saturating_sub(self.of.late) / BLOCK * BLOCK).min(total) };
        let mut asked = self.goes();
        if state.at.is_none() {
            let shape = Shape { total, tempo, start: self.of.start_beat, fed: audio.is_some(), pad: self.pad };
            self.fx.shape(&shape, self.of.most)?;
            let at = shift.div_ceil(BLOCK) * BLOCK;
            (state.at, state.fed) = (Some(at), at);
            asked.begin = Some(at);
            asked.heed = self.of.heed + self.pad;
            asked.events = self.events(tempo);
            asked.moves.clone_from(&self.of.moves);
            asked.lag = self.of.lag;
        }
        while let Some(at) = state.at
            && at < until
        {
            if self.enough.load(Relaxed) {
                return no(format!("{} is not listened to any more", self.fx.name));
            }
            let to = until.min(at + self.look_up());
            let made = if self.rests(state, audio, at, to) {
                self.old().part(at, to).map(<[f32]>::to_vec)
            } else {
                let made = self.listen(state, audio, std::mem::take(&mut asked), at, to)?;
                asked = self.goes();
                let old = self.old().part(at, to);
                state.same = state.same && old[0] == made[0] && old[1] == made[1];
                made
            };
            grow(&mut state.raw, to - shift);
            for (side, made) in state.raw.iter_mut().zip(&made) {
                side[at - shift..to - shift].copy_from_slice(made);
            }
            self.pass_on(state, at - shift, to - shift);
            state.at = Some(to);
        }
        grow(&mut state.out, frames);
        Ok(part(piece(&state.out), 0, frames).map(<[f32]>::to_vec))
    }

    fn look_up(&self) -> usize {
        seconds(LISTEN_S, self.fx.rate) / BLOCK * BLOCK
    }

    fn goes(&self) -> Listen {
        Listen { settle: self.settles.load(Relaxed), exacting: self.of.exacting, ..Listen::default() }
    }

    fn events(&self, tempo: f64) -> Vec<Event> {
        let made = steps::events(&self.of.notes, tempo, self.fx.rate);
        made.into_iter().map(|(at, data)| (at + self.pad as i64, data)).collect()
    }

    /// What the seat plays from `at` to `to`, and what it was spared before that if it has to go on after all.
    fn listen(
        &self,
        state: &mut State,
        audio: Option<&Sound>,
        mut asked: Listen,
        at: usize,
        to: usize,
    ) -> Result<Sound> {
        let shift = self.of.begin + self.pad;
        loop {
            asked.until = if state.fed < at { at.min(state.fed + self.look_up()) } else { to };
            let piece = audio.map(|audio| seen(audio, state.fed - shift, asked.until - shift));
            let Some(made) = self.fx.listen(&asked, piece.as_ref())? else {
                return no(format!("{} cannot be copied", self.fx.name));
            };
            state.fed = asked.until;
            if asked.until == to {
                return Ok(made);
            }
            asked = self.goes();
        }
    }

    /// Is what comes until `to` known, since the plug-in is back at what it holds of the song and so is what goes into
    /// it? Then it is not played: the next plug-in need not wait for it, and rests sooner itself.
    fn rests(&self, state: &mut State, audio: Option<&Sound>, at: usize, to: usize) -> bool {
        let (Some(audio), false) = (audio, self.fx.is_instrument()) else { return false };
        let shift = self.of.begin + self.pad;
        let fed = seen(audio, at - shift, to - shift);
        let held = self.fx.rows(self.total())[0].part(at, to);
        let least = if self.of.exacting { 0.0 } else { HEARD_AS_ONE };
        let other = |(new, held): (&Vec<f32>, &[f32])| new.iter().zip(held).rposition(|(a, b)| (a - b).abs() > least);
        let last = fed.iter().zip(held).filter_map(other).max();
        if let Some(last) = last {
            (state.other, state.back) = (at + last + 1, false);
        } else if self.settles.load(Relaxed) && !state.back {
            let since = at.saturating_sub(state.other.max(self.over.load(Relaxed) + self.pad));
            // Also in the last `JOIN_S` alone, which may be silent: only then does the seat take the song as it is now.
            state.back =
                since >= seconds(REST_S, self.fx.rate) && self.is_back(state, REST_S) && self.is_back(state, JOIN_S);
        }
        state.back
    }

    /// These frames are new: what is Live's silence in them (it looks two blocks back) and the delay taken out.
    fn pass_on(&self, state: &mut State, begin: usize, end: usize) {
        if end > self.delay {
            grow(&mut state.out, end - self.delay);
        }
        let quiet = |k: usize| {
            let (a, b) = (k * SILENCE_BLOCK, ((k + 1) * SILENCE_BLOCK).min(end));
            state.raw.iter().all(|side| all_under(&side[a..b], SILENCE_PEAK))
        };
        for k in begin / SILENCE_BLOCK..end.div_ceil(SILENCE_BLOCK) {
            let silent = quiet(k) && (k < 1 || quiet(k - 1)) && (k < 2 || quiet(k - 2));
            let (a, b) = ((k * SILENCE_BLOCK).max(self.delay), ((k + 1) * SILENCE_BLOCK).min(end));
            if a < b {
                for (out, raw) in state.out.iter_mut().zip(&state.raw) {
                    let out = &mut out[a - self.delay..b - self.delay];
                    if silent { out.fill(0.0) } else { out.copy_from_slice(&raw[a..b]) }
                }
            }
        }
    }

    /// Whoever is still at a later round of it need not finish.
    pub fn stop(&self) {
        self.enough.store(true, Relaxed);
    }

    /// The song goes on as before after this: have the plug-in hold it as it is now.
    pub fn accept(&self) -> Result<bool> {
        self.stop();
        self.close();
        let took = self.state().at.is_none() || self.fx.accept(self.total(), self.pad)?;
        if took {
            self.fx.plays(&self.of.song);
        }
        Ok(took)
    }

    /// Why it is not what a render makes, but only close: the plug-in had to run in. None: it is right.
    pub fn cold(&self) -> Result<Option<String>> {
        if self.state().at.is_none() { Ok(None) } else { self.fx.cold() }
    }

    /// Is the plug-in back at what it holds of the song: the same all the time, or again for `long_s`? An instrument
    /// takes longer to show it, and is only believed once it has kept to that.
    pub fn goes_on(&self, long_s: f64) -> bool {
        let state = self.state();
        // At first: a drum pad that is not hit is not played either.
        state.at.is_none() || state.back || self.is_back(&state, long_s)
    }

    fn is_back(&self, state: &State, long_s: f64) -> bool {
        let (true, false, Some(at)) = (true, state.same, state.at) else { return state.same };
        let shift = self.of.begin + self.pad;
        let (old, made): (Piece, Piece) = (self.old().part(shift, at), part(piece(&state.raw), 0, at - shift));
        let instrument = self.fx.is_instrument();
        if instrument && !self.fx.is_sure() {
            return false;
        }
        let frames = made[0].len();
        let long = seconds(if instrument { SURE_S } else { long_s }, self.fx.rate);
        let after = self.over.load(Relaxed).saturating_sub(self.of.begin);
        let exacting = self.of.exacting;
        if gone_quiet(part(old, after, frames), part(made, after, frames), self.fx.rate, exacting) {
            return true;
        }
        let limit = if exacting { exact_join_db() } else { JOIN_DB };
        frames >= long
            && alike_for(
                part(old, frames - long, frames),
                part(made, frames - long, frames),
                self.fx.rate,
                limit,
                false,
            )
    }

    /// End the listen. Its process may have ended, and `onward` has said so.
    pub fn close(&self) {
        let _ = self.fx.hush();
    }
}

impl Hosted for Arc<Listening> {
    fn name(&self) -> &str {
        &self.fx.name
    }

    fn is_instrument(&self) -> bool {
        self.fx.is_instrument()
    }

    fn delay(&self) -> usize {
        self.delay
    }

    fn run(&mut self, audio: Option<&Sound>, play: &Play) -> Result<Sound> {
        self.onward(audio, play.frames, play.tempo)
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }
}
