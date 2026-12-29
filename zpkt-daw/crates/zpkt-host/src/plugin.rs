//! One plug-in, whichever its kind, opened with the state that the project holds for it.

use std::path::Path;

use zpkt_base::json::Value;
use zpkt_base::project::{get, text};
use zpkt_base::{Error, Result};

use crate::model::{self, Change, Event, Move, no};
use crate::steps::{BLOCK, LIVE_DEVICE_RATE, SETTLE_S, WARM_S};
use crate::system;
use crate::vst2::Vst2;
use crate::vst3::Vst3;

/// The two sides of a sound that a plug-in hears, from its first frame.
pub type Fed = [*const f32; 2];
/// And of one that it writes.
pub type Made = [*mut f32; 2];

/// What a plug-in is told of the time: the tempo, the song's beat at frame 0 of what it is given, whether the song
/// plays, and the song's sample position of that frame.
#[derive(Clone, Copy, Debug)]
pub struct Clock {
    pub tempo: f64,
    pub start_beat: f64,
    pub playing: bool,
    pub first_frame: i64,
}

impl Clock {
    pub fn new(tempo: f64, start_beat: f64) -> Clock {
        Clock { tempo, start_beat, playing: true, first_frame: 0 }
    }
}

/// A name's bytes in the parameter-style state that a set keeps for a VST2 without chunks.
const NAME_BYTES: usize = 28;

/// A plug-in that is loaded, and may not have its settings yet.
pub enum Loaded {
    Vst2(Vst2),
    Vst3(Vst3),
    /// Not any more (`Plugin::close`).
    Closed,
}

impl Loaded {
    pub fn new(device: &Value, rate: u32) -> Result<Loaded> {
        let (path, name) = (text(device, "path"), text(device, "name"));
        if !Path::new(path).exists() {
            let said = if path.is_empty() { "(no path)" } else { path };
            return no(format!("{name}: no plug-in at {said}"));
        }
        match text(device, "kind") {
            "vst2" => Ok(Loaded::Vst2(Vst2::open(Path::new(path), rate, BLOCK)?)),
            "vst3" => Ok(Loaded::Vst3(Vst3::open(Path::new(path), rate, BLOCK, name)?)),
            "au" => no(format!(
                "{name} is an Audio Unit, which zpkt's own host does not open yet. Use its VST3 or VST2 in the project."
            )),
            other => no(format!("{name} is a {other} device: the renderer does not host it")),
        }
    }
}

/// A plug-in with its settings.
pub struct Plugin {
    pub name: String,
    pub rate: u32,
    pub is_instrument: bool,
    /// What it holds the sound back by, in samples. Known once it is `ready`.
    pub delay: usize,
    /// Its parameters' envelopes: those of parameters it has, from 0 to 1.
    pub moves: Vec<Move>,
    /// Its knobs that are turned since its state was saved: the parameter, and its place from 0 to 1.
    knobs: Vec<(i64, f64)>,
    /// It takes them only out of a whole state: its own, as it is after it was told.
    by_state: bool,
    pdc_rate: u32,
    fx: Loaded,
}

impl Plugin {
    /// Load a project's device with its state. It is not ready to run (`settle`). `loaded`: it is there already.
    pub fn load(device: &Value, blobs: &Path, rate: u32, loaded: Option<Loaded>) -> Result<Plugin> {
        let name = text(device, "name");
        if !matches!(get(device, "state"), Value::Null | Value::String(_)) {
            return no(format!("{}: the name of its saved state is no text", text(device, "name")));
        }
        let state = match text(device, "state") {
            "" => Vec::new(),
            file => std::fs::read(blobs.join(file))
                .map_err(|why| Error(format!("{name}: its saved state {file}: {why}")))?,
        };
        let mut fx = match loaded {
            Some(loaded) => loaded,
            None => Loaded::new(device, rate)?,
        };
        let is_instrument = match &mut fx {
            Loaded::Vst2(fx) => {
                give_vst2(fx, device, &state)?;
                fx.is_synth
            }
            Loaded::Vst3(fx) => {
                if !state.is_empty() {
                    fx.set_state(&state)?;
                }
                fx.is_instrument
            }
            Loaded::Closed => return no(format!("{name} is closed")),
        };
        let mut made = Plugin {
            name: name.to_owned(),
            rate,
            is_instrument,
            delay: 0,
            moves: Vec::new(),
            knobs: model::knobs(device),
            by_state: model::by_state(device),
            pdc_rate: get(device, "pdc_rate")
                .as_u64()
                .filter(|rate| *rate > 0)
                .map_or(LIVE_DEVICE_RATE, |rate| rate as u32),
            fx,
        };
        made.moves = made.played(&model::moves(device)?)?;
        Ok(made)
    }

    /// These envelopes as the plug-in takes them: those of parameters it has, from 0 to 1.
    pub fn played(&mut self, moves: &[Move]) -> Result<Vec<Move>> {
        let mut found = Vec::new();
        for drawn in moves {
            let param = drawn.param.unwrap_or(-1);
            match &mut self.fx {
                Loaded::Vst2(fx) if (0..fx.params as i64).contains(&param) => found.push(drawn.clone()),
                Loaded::Vst3(fx) if param >= 0 => {
                    let mut drawn = drawn.clone();
                    // Live draws its line between two points from 0 to 1, not on the plug-in's own scale.
                    if !drawn.is_plain() {
                        for point in &mut drawn.events {
                            point.1 = fx.normalized(param, point.1)?;
                        }
                    }
                    found.push(drawn);
                }
                _ => {}
            }
        }
        Ok(found)
    }

    /// What a parameter is by the saved state, from 0 to 1, where the plug-in can say it.
    pub fn saved(&self, param: i64) -> Option<f64> {
        match &self.fx {
            Loaded::Vst2(fx) => Some(f64::from(fx.get(param as usize))),
            Loaded::Vst3(_) | Loaded::Closed => None,
        }
    }

    pub fn is_vst3(&self) -> bool {
        matches!(self.fx, Loaded::Vst3(_))
    }

    /// The delay that it reports now, at its own rate.
    pub fn latency(&self) -> usize {
        match &self.fx {
            Loaded::Vst2(fx) => fx.latency(),
            Loaded::Vst3(fx) => fx.latency(),
            Loaded::Closed => 0,
        }
    }

    /// Clear tails and envelopes, as when a transport stops and starts.
    pub fn reset(&mut self) {
        match &mut self.fx {
            Loaded::Vst2(fx) => fx.reset(),
            Loaded::Vst3(fx) => fx.reset(),
            Loaded::Closed => {}
        }
    }

    /// Take the plug-in down.
    pub fn close(&mut self) {
        self.fx = Loaded::Closed;
    }

    /// Tell it the knobs that are turned. It has taken in its saved state by now.
    fn turn(&mut self) -> Result<()> {
        match &mut self.fx {
            Loaded::Vst2(fx) => {
                for (param, at) in &self.knobs {
                    if (0..fx.params as i64).contains(param) {
                        fx.set(*param as usize, *at as f32);
                    }
                }
                return Ok(());
            }
            Loaded::Vst3(_) => {}
            Loaded::Closed => return no(format!("{} is closed", self.name)),
        }
        // A VST3 hears of a knob only with sound: a block of silence, the transport stopped.
        let mut out = model::silence(BLOCK);
        let told: Vec<Change> = self.knobs.iter().map(|(param, at)| (0, *param, *at)).collect();
        let clock = Clock { playing: false, ..Clock::new(120.0, 0.0) };
        // SAFETY: `out` is that long.
        unsafe { self.span(None, sides(&mut out), (0, BLOCK), &[], &told, 0, clock) }
    }

    /// Its whole state as it is now, and back into it.
    fn renew(&mut self) -> Result<()> {
        match &mut self.fx {
            Loaded::Vst2(fx) => fx.renew(),
            Loaded::Vst3(fx) => {
                let state = fx.state();
                if state.is_empty() { no(format!("{} says no state", self.name)) } else { fx.set_state(&state) }
            }
            Loaded::Closed => no(format!("{} is closed", self.name)),
        }
    }

    /// It has its settings now: how late does it answer?
    fn ask_delay(&mut self) {
        self.delay = match &mut self.fx {
            Loaded::Vst2(fx) => fx.latency_at(self.pdc_rate),
            Loaded::Vst3(fx) => fx.latency(),
            Loaded::Closed => 0,
        };
    }

    /// Run it on silence, the transport stopped, until its smoothed settings have arrived.
    fn warm(&mut self) -> Result<()> {
        let frames = (WARM_S * f64::from(self.rate)) as usize;
        let mut out = crate::model::silence(frames);
        let clock = Clock { playing: false, ..Clock::new(120.0, 0.0) };
        // SAFETY: `out` is that long.
        unsafe { self.span(None, sides(&mut out), (0, frames), &[], &[], 0, clock) }
    }

    /// Frames `begin` to `end` of `fed` through the plug-in, raw, into the same frames of `out`. Of `events` and
    /// `changes`, both in order, it is given those in there. The first block is `first` frames long, if not 0.
    ///
    /// # Safety
    /// Both sides of `fed` and `out` have to reach as far as `end`.
    #[allow(clippy::too_many_arguments)]
    pub unsafe fn span(
        &mut self,
        fed: Option<Fed>,
        out: Made,
        frames: (usize, usize),
        events: &[Event],
        changes: &[Change],
        first: usize,
        clock: Clock,
    ) -> Result<()> {
        // SAFETY: as asked for above.
        unsafe {
            match &mut self.fx {
                Loaded::Vst2(fx) => fx.process(fed, out, frames, events, changes, first, clock),
                Loaded::Vst3(fx) => fx.process(fed, out, frames, events, changes, first, clock)?,
                Loaded::Closed => return no(format!("{} is closed", self.name)),
            }
        }
        Ok(())
    }
}

/// The state that a set holds for a VST2.
pub(crate) fn give_vst2(fx: &mut Vst2, device: &Value, state: &[u8]) -> Result<()> {
    let kind = get(device, "state_kind").as_str().unwrap_or("FBCh");
    if !state.is_empty() && fx.has_chunks && (kind == "FBCh" || kind == "FPCh") {
        // Twice. One plug-in starts out from memory it never wrote, and only then starts the same way every time
        // (Supermassive: `zpkt.daw.host.HostedVst2`).
        for _ in 0..2 {
            fx.set_chunk(state, kind == "FPCh")?;
        }
    } else if !state.is_empty() && fx.params > 0 {
        let size = NAME_BYTES + 4 * fx.params;
        let at = get(device, "program").as_u64().unwrap_or(0) as usize * size + NAME_BYTES;
        let Some(held) = state.get(at..at + 4 * fx.params) else {
            return no(format!("{}: its saved parameters are not laid out as expected", text(device, "name")));
        };
        for (i, raw) in held.as_chunks::<4>().0.iter().enumerate() {
            fx.set(i, f32::from_le_bytes(*raw));
        }
    }
    Ok(())
}

/// Plug-ins that are loaded made ready to run: the main run loop turns once for all (each takes its state in there),
/// then each is run warm. On the process's main thread. Only the sound is made side by side, a thread each, as a DAW
/// makes it: switching a plug-in on and off stays on the main thread.
pub fn settle(mut plugs: Vec<&mut Plugin>) -> Result<()> {
    if !plugs.is_empty() {
        system::turn_run_loop(SETTLE_S);
    }
    // Knobs that are turned since: after the state, which some plug-ins take in only now, and before anything is heard.
    if plugs.iter().any(|plug| !plug.knobs.is_empty()) {
        for plug in plugs.iter_mut().filter(|plug| !plug.knobs.is_empty()) {
            plug.turn()?;
        }
        system::turn_run_loop(SETTLE_S);
        if plugs.iter().any(|plug| plug.by_state && !plug.knobs.is_empty()) {
            for plug in plugs.iter_mut().filter(|plug| plug.by_state && !plug.knobs.is_empty()) {
                plug.renew()?;
            }
            system::turn_run_loop(SETTLE_S);
        }
    }
    plugs.iter_mut().for_each(|plug| plug.ask_delay());
    if let [plug] = plugs.as_mut_slice() {
        plug.warm()?;
    } else {
        std::thread::scope(|scope| {
            let all: Vec<_> = plugs.iter_mut().map(|plug| scope.spawn(|| plug.warm())).collect();
            all.into_iter().try_for_each(|warm| warm.join().unwrap_or_else(|_| no("a plug-in could not be run warm")))
        })?;
    }
    plugs.into_iter().for_each(Plugin::reset);
    Ok(())
}

/// The two sides of a sound, to write to.
pub fn sides(sound: &mut crate::model::Sound) -> Made {
    let [left, right] = sound;
    [left.as_mut_ptr(), right.as_mut_ptr()]
}

/// And to read from.
pub fn heard(sound: &crate::model::Sound) -> Fed {
    [sound[0].as_ptr(), sound[1].as_ptr()]
}
