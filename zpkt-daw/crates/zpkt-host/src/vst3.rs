//! A VST3 host: load a bundle, give its processor the state a Live set holds, run audio and notes.
//!
//! Only the processor half of a plug-in is used (its sound). The controller half (its window and parameter names) is
//! made only when a value has to be put on its scale. Every block says the tempo and the beat, so tempo-synced
//! settings run on the song's grid. No SDK is used: the interfaces are written from their public description.
//! `zpkt.daw.vst3` is the same in Python.

use std::ffi::c_void;
use std::path::Path;
use std::ptr;

use crate::com::{self, Held, Iid, NoteBody, NoteEvent, NoteOff, NoteOn, OK, call};
use zpkt_base::Result;

use crate::model::{Change, Event, no};
use crate::plugin::{Clock, Fed, Made};
use crate::steps::blocks;
use crate::system::{self, Flushing};

const AUDIO: i32 = 0;
const NOTES: i32 = 1;
const INPUT: i32 = 0;
const OUTPUT: i32 = 1;
const STEREO: u64 = 3;
const OFFLINE: i32 = 2;
const PLAYING: u32 = 1 << 1;
/// The beat, the tempo, the bar, the signature, the time that never jumps.
const KNOWN: u32 = 1 << 9 | 1 << 10 | 1 << 11 | 1 << 13 | 1 << 17;

#[repr(C)]
struct ClassInfo {
    cid: Iid,
    cardinality: i32,
    category: [u8; 32],
    name: [u8; 64],
}

#[repr(C)]
struct BusInfo {
    media: i32,
    direction: i32,
    channels: i32,
    name: [u16; 128],
    kind: i32,
    flags: u32,
}

#[repr(C)]
struct ProcessSetup {
    mode: i32,
    sample_size: i32,
    max_block: i32,
    rate: f64,
}

#[repr(C)]
struct BusBuffers {
    channels: i32,
    silence: u64,
    at: *const *mut f32,
}

#[repr(C)]
#[derive(Default)]
struct ProcessContext {
    state: u32,
    rate: f64,
    project_samples: i64,
    system_time: i64,
    continuous_samples: i64,
    project_beat: f64,
    bar_beat: f64,
    cycle_start: f64,
    cycle_end: f64,
    tempo: f64,
    numerator: i32,
    denominator: i32,
    chord_key: u8,
    chord_root: u8,
    chord_mask: i16,
    smpte_offset: i32,
    frames_per_second: u32,
    frame_flags: u32,
    samples_to_next_clock: i32,
}

#[repr(C)]
struct ProcessData {
    mode: i32,
    sample_size: i32,
    samples: i32,
    inputs: i32,
    outputs: i32,
    given: *mut BusBuffers,
    made: *mut BusBuffers,
    changes: *mut c_void,
    changes_out: *mut c_void,
    events: *mut c_void,
    events_out: *mut c_void,
    context: *mut ProcessContext,
}

/// Room for the sound of a direction's buses, laid out as the plug-in is told of it.
struct Buses {
    sides: Vec<Vec<Vec<f32>>>,
    _places: Vec<Vec<*mut f32>>,
    told: Vec<BusBuffers>,
}

impl Buses {
    fn new(buses: &[usize], block: usize) -> Buses {
        let mut sides: Vec<Vec<Vec<f32>>> = buses.iter().map(|n| vec![vec![0.0; block]; (*n).max(1)]).collect();
        let places: Vec<Vec<*mut f32>> =
            sides.iter_mut().map(|bus| bus.iter_mut().map(|side| side.as_mut_ptr()).collect()).collect();
        let told = buses
            .iter()
            .zip(&places)
            .map(|(n, places)| BusBuffers { channels: *n as i32, silence: 0, at: places.as_ptr() })
            .collect();
        Buses { sides, _places: places, told }
    }

    fn told(&mut self) -> *mut BusBuffers {
        if self.told.is_empty() { ptr::null_mut() } else { self.told.as_mut_ptr() }
    }
}

/// A plug-in's audio classes: each one's name and id.
fn classes(factory: *mut c_void) -> Vec<(String, Iid)> {
    let count = call!(factory, 4, () -> i32);
    (0..count)
        .filter_map(|i| {
            let mut info = ClassInfo { cid: [0; 16], cardinality: 0, category: [0; 32], name: [0; 64] };
            let got = call!(factory, 5, (i32, *mut ClassInfo) -> i32, i, &raw mut info);
            (got == OK && text(&info.category) == "Audio Module Class").then(|| (text(&info.name), info.cid))
        })
        .collect()
}

fn text(raw: &[u8]) -> String {
    String::from_utf8_lossy(raw.split(|byte| *byte == 0).next().unwrap_or_default()).into_owned()
}

/// One VST3 plug-in's processor, set up for stereo at a rate and block size and switched on.
pub struct Vst3 {
    pub name: String,
    pub rate: u32,
    pub is_instrument: bool,
    block: usize,
    factory: *mut c_void,
    component: *mut c_void,
    processor: *mut c_void,
    controller: *mut c_void,
    own_controller: bool,
    host: Held<()>,
    given: Buses,
    made: Buses,
    events: Held<Vec<NoteEvent>>,
    changes: Held<com::Changes>,
    context: Box<ProcessContext>,
    on: bool,
}

// SAFETY: all it points to is its own, and it is used by one thread at a time.
unsafe impl Send for Vst3 {}

impl Vst3 {
    /// The plug-in called `name` in a bundle, or its first.
    pub fn open(bundle: &Path, rate: u32, block: usize, name: &str) -> Result<Vst3> {
        Vst3::open_for(com::host(), bundle, rate, block, name)
    }

    /// The same, with another host object to talk to.
    pub(crate) fn open_for(host: Held<()>, bundle: &Path, rate: u32, block: usize, name: &str) -> Result<Vst3> {
        let factory = system::vst3_factory(bundle)?;
        let found = classes(factory);
        let Some((name, cid)) = found.iter().find(|class| class.0 == name).or(found.first()).cloned() else {
            return no(format!("{} holds no audio plug-in", bundle.display()));
        };
        let mut component: *mut c_void = ptr::null_mut();
        let got = call!(
            factory, 6, (*const Iid, *const Iid, *mut *mut c_void) -> i32,
            &raw const cid, &com::COMPONENT, &raw mut component
        );
        if got != OK || component.is_null() {
            return no(format!("{name}: the plug-in made no component"));
        }
        if call!(component, 3, (*mut c_void) -> i32, host.at()) != OK {
            return no(format!("{name}: initialize failed"));
        }
        let processor = asked(component, &com::PROCESSOR);
        if processor.is_null() {
            return no(format!("{name}: the component is not an audio processor"));
        }
        let (ins, outs) = (channels(component, INPUT), channels(component, OUTPUT));
        let notes = call!(component, 7, (i32, i32) -> i32, NOTES, INPUT);
        let wants = |buses: &[usize]| -> Vec<u64> {
            let mut sides: Vec<u64> = buses.iter().map(|n| if *n >= 2 { STEREO } else { 1 }).collect();
            sides.resize(sides.len().max(1), 0);
            sides
        };
        let (mut wants_in, mut wants_out) = (wants(&ins), wants(&outs));
        call!(
            processor, 3, (*mut u64, i32, *mut u64, i32) -> i32,
            wants_in.as_mut_ptr(), ins.len() as i32, wants_out.as_mut_ptr(), outs.len() as i32
        );
        let is_instrument = ins.is_empty() && notes > 0;
        let (ins, outs) = (channels(component, INPUT), channels(component, OUTPUT));
        let mut setup = ProcessSetup { mode: OFFLINE, sample_size: 0, max_block: block as i32, rate: f64::from(rate) };
        if call!(processor, 7, (*mut ProcessSetup) -> i32, &raw mut setup) != OK {
            return no(format!("{name}: refused {rate} Hz in blocks of {block}"));
        }
        for (direction, buses) in [(INPUT, &ins), (OUTPUT, &outs)] {
            for i in 0..buses.len() as i32 {
                call!(component, 10, (i32, i32, i32, u8) -> i32, AUDIO, direction, i, u8::from(i == 0));
            }
        }
        for i in 0..notes {
            call!(component, 10, (i32, i32, i32, u8) -> i32, NOTES, INPUT, i, 1);
        }
        if outs.is_empty() {
            return no(format!("{name}: it has no output"));
        }
        let context = ProcessContext {
            rate: f64::from(rate),
            tempo: 120.0,
            numerator: 4,
            denominator: 4,
            ..ProcessContext::default()
        };
        let mut made = Vst3 {
            name,
            rate,
            is_instrument,
            block,
            factory,
            component,
            processor,
            controller: ptr::null_mut(),
            own_controller: false,
            host,
            given: Buses::new(&ins, block),
            made: Buses::new(&outs, block),
            events: com::events(),
            changes: com::changes(),
            context: Box::new(context),
            on: false,
        };
        made.resume();
        Ok(made)
    }

    /// Give the processor the state a set saved for it (Live's ProcessorState).
    pub fn set_state(&mut self, state: &[u8]) -> Result<()> {
        let was = self.on;
        self.suspend();
        let stream = com::stream(state.to_vec());
        if call!(self.component, 12, (*mut c_void) -> i32, stream.at()) != OK {
            return no(format!("{}: refused its saved state", self.name));
        }
        if was {
            self.resume();
        }
        Ok(())
    }

    pub fn state(&mut self) -> Vec<u8> {
        let mut stream = com::stream(Vec::new());
        call!(self.component, 13, (*mut c_void) -> i32, stream.at());
        std::mem::take(&mut stream.body().data)
    }

    /// Its controller, for its knobs (`knobs`): the component itself where that is both halves, else one that is made now.
    /// Answers whether it was made, and has to be connected and told the state.
    pub(crate) fn controls(&mut self) -> Result<(*mut c_void, *mut c_void, bool)> {
        self.normalized(0, 0.0)?;
        Ok((self.controller, self.component, self.own_controller))
    }

    pub fn latency(&self) -> usize {
        call!(self.processor, 6, () -> u32) as usize
    }

    /// A parameter's value on the plug-in's own scale (what a set keeps) as the 0 to 1 a processor is told. Only the
    /// plug-in's controller knows the scale: the component itself where it is both halves, else the class it names.
    pub fn normalized(&mut self, param: i64, plain: f64) -> Result<f64> {
        if self.controller.is_null() {
            self.controller = asked(self.component, &com::CONTROLLER);
        }
        if self.controller.is_null() {
            let mut cid: Iid = [0; 16];
            let mut made: *mut c_void = ptr::null_mut();
            let named = call!(self.component, 5, (*mut Iid) -> i32, &raw mut cid) == OK
                && call!(
                    self.factory, 6, (*const Iid, *const Iid, *mut *mut c_void) -> i32,
                    &raw const cid, &com::CONTROLLER, &raw mut made
                ) == OK;
            if !named || made.is_null() {
                return no(format!("{}: no controller to put a parameter's value on its scale", self.name));
            }
            (self.controller, self.own_controller) = (made, true);
            call!(made, 3, (*mut c_void) -> i32, self.host.at());
        }
        Ok(call!(self.controller, 13, (u32, f64) -> f64, param as u32, plain))
    }

    pub fn resume(&mut self) {
        if !self.on {
            call!(self.component, 11, (u8) -> i32, 1);
            call!(self.processor, 8, (u8) -> i32, 1);
            self.on = true;
        }
    }

    pub fn suspend(&mut self) {
        if self.on {
            call!(self.processor, 8, (u8) -> i32, 0);
            call!(self.component, 11, (u8) -> i32, 0);
            self.on = false;
        }
    }

    pub fn reset(&mut self) {
        self.suspend();
        self.resume();
    }

    /// Run frames `begin` to `end` of `fed` (or of silence) through the plug-in, into the same frames of `out`. The
    /// first block is `first` frames long, if that is not 0. A change is told in the block that holds its frame.
    ///
    /// # Safety
    /// Both sides of `fed` and `out` have to reach as far as `end`.
    #[allow(clippy::too_many_arguments)]
    pub unsafe fn process(
        &mut self,
        fed: Option<Fed>,
        out: Made,
        (begin, end): (usize, usize),
        events: &[Event],
        changes: &[Change],
        first: usize,
        clock: Clock,
    ) -> Result<()> {
        let _flushing = Flushing::new();
        self.context.tempo = clock.tempo;
        self.context.state = KNOWN | if clock.playing { PLAYING } else { 0 };
        let per_frame = clock.tempo / 60.0 / f64::from(self.rate);
        let mut at = events.partition_point(|event| event.0 < begin as i64);
        let mut turned = changes.partition_point(|change| change.0 < begin as i64);
        let mut data = ProcessData {
            mode: OFFLINE,
            sample_size: 0,
            samples: 0,
            inputs: self.given.sides.len() as i32,
            outputs: self.made.sides.len() as i32,
            given: self.given.told(),
            made: self.made.told(),
            changes: ptr::null_mut(),
            changes_out: ptr::null_mut(),
            events: self.events.at(),
            events_out: ptr::null_mut(),
            context: &raw mut *self.context,
        };
        for (ahead, n) in blocks(end.saturating_sub(begin), self.block, first) {
            let start = begin + ahead;
            let over = (start + n) as i64;
            if let Some(main) = self.given.sides.first_mut() {
                main.iter_mut().for_each(|side| side.fill(0.0));
                if let Some(fed) = fed {
                    for (side, from) in main.iter_mut().zip(fed) {
                        // SAFETY: `n` frames from `start` are there, as asked for.
                        unsafe { ptr::copy_nonoverlapping(from.add(start), side.as_mut_ptr(), n) };
                    }
                }
            }
            let time = &mut self.context;
            time.project_samples = clock.first_frame + start as i64;
            time.continuous_samples = time.project_samples;
            time.project_beat = clock.start_beat + start as f64 * per_frame;
            time.bar_beat = 4.0 * (time.project_beat / 4.0).floor();
            let notes = self.events.body();
            notes.clear();
            while at < events.len() && events[at].0 < over {
                notes.push(note(events[at], start as i64, clock.start_beat, per_frame));
                at += 1;
            }
            let told = self.changes.body();
            told.clear();
            while turned < changes.len() && changes[turned].0 < over {
                let (frame, param, value) = changes[turned];
                told.add(param as u32, (frame - start as i64).max(0) as i32, value);
                turned += 1;
            }
            data.changes = if told.is_empty() { ptr::null_mut() } else { self.changes.at() };
            data.samples = n as i32;
            if call!(self.processor, 9, (*mut ProcessData) -> i32, &raw mut data) != OK {
                return no(format!("{}: process failed at frame {start}", self.name));
            }
            let main = &self.made.sides[0];
            for (ch, into) in out.iter().enumerate() {
                // SAFETY: as for `fed`.
                unsafe { ptr::copy_nonoverlapping(main[ch.min(main.len() - 1)].as_ptr(), into.add(start), n) };
            }
        }
        Ok(())
    }
}

/// A plug-in's object as another interface, or null.
pub(crate) fn asked(of: *mut c_void, wants: &Iid) -> *mut c_void {
    let mut found: *mut c_void = ptr::null_mut();
    let got = call!(of, 0, (*const Iid, *mut *mut c_void) -> i32, ptr::from_ref(wants), &raw mut found);
    if got == OK { found } else { ptr::null_mut() }
}

/// How many sides each audio bus of a direction has.
fn channels(component: *mut c_void, direction: i32) -> Vec<usize> {
    let count = call!(component, 7, (i32, i32) -> i32, AUDIO, direction);
    (0..count)
        .map(|i| {
            let mut info = BusInfo { media: 0, direction: 0, channels: 0, name: [0; 128], kind: 0, flags: 0 };
            call!(component, 8, (i32, i32, i32, *mut BusInfo) -> i32, AUDIO, direction, i, &raw mut info);
            info.channels.max(0) as usize
        })
        .collect()
}

fn note((frame, [status, pitch, velocity]): Event, start: i64, start_beat: f64, per_frame: f64) -> NoteEvent {
    let (pitch, velocity) = (i16::from(pitch), (f64::from(velocity) / 127.0) as f32);
    let mut body = NoteBody { room: [ptr::null(); 3] };
    let on = status == 0x90;
    if on {
        body.on = NoteOn { channel: 0, pitch, tuning: 0.0, velocity, length: 0, id: -1 };
    } else {
        body.off = NoteOff { channel: 0, pitch, velocity, id: -1, tuning: 0.0 };
    }
    let beat = start_beat + frame as f64 * per_frame;
    NoteEvent { bus: 0, offset: (frame - start).max(0) as i32, beat, flags: 0, kind: u16::from(!on), body }
}

impl Drop for Vst3 {
    fn drop(&mut self) {
        self.suspend();
        if !self.controller.is_null() {
            if self.own_controller {
                call!(self.controller, 4, () -> i32); // terminate
            }
            call!(self.controller, 2, () -> u32);
        }
        call!(self.component, 4, () -> i32);
        call!(self.processor, 2, () -> u32);
        call!(self.component, 2, () -> u32);
    }
}
