//! A VST2 host: load a plug-in, give it the state a Live set holds, and run audio and MIDI through it.
//!
//! No SDK is used: the structures below are the binary interface every VST2 plug-in exports, written out from its
//! public description. The host answers the plug-in's questions about time, so tempo-synced plug-ins run on the song's
//! grid. One plug-in is used by one thread at a time. `zpkt.daw.vst2` is the same in Python.

use std::ffi::{CStr, c_char, c_void};
use std::path::Path;
use std::ptr;
use std::sync::atomic::{AtomicPtr, Ordering::SeqCst};

use zpkt_base::Result;

use crate::model::{Change, Event, no};
use crate::plugin::{Clock, Fed, Made};
use crate::steps::blocks;
use crate::system::{self, Flushing};

const MAGIC: i32 = 0x5673_7450; // 'VstP'

// What a plug-in is told.
const OPEN: i32 = 0;
const CLOSE: i32 = 1;
const PARAM_LABEL: i32 = 6;
const PARAM_SHOWN: i32 = 7;
const PARAM_NAME: i32 = 8;
const SET_RATE: i32 = 10;
const SET_BLOCK: i32 = 11;
const MAINS: i32 = 12;
const GET_CHUNK: i32 = 23;
const SET_CHUNK: i32 = 24;
const PROCESS_EVENTS: i32 = 25;
const START_PROCESS: i32 = 71;
const STOP_PROCESS: i32 = 72;
const SET_PRECISION: i32 = 77;

const FLAG_CHUNKS: i32 = 1 << 5;
const FLAG_SYNTH: i32 = 1 << 8;
const TIME_PLAYING: i32 = 1 << 1;
const TIME_KNOWN: i32 = 1 << 9 | 1 << 10 | 1 << 11 | 1 << 13; // the beat, the tempo, the bar, the signature
const LEVEL_REALTIME: isize = 2;
const LEVEL_OFFLINE: isize = 4;
const HOST_CAN: [&[u8]; 7] = [
    b"sendVstEvents",
    b"sendVstMidiEvent",
    b"sendVstTimeInfo",
    b"receiveVstEvents",
    b"receiveVstMidiEvent",
    b"supplyIdle",
    b"startStopProcess",
];

type Main = unsafe extern "C" fn(Dispatch) -> *mut AEffect;
type Dispatch = unsafe extern "C" fn(*mut AEffect, i32, i32, isize, *mut c_void, f32) -> isize;
type Process = unsafe extern "C" fn(*mut AEffect, *const *mut f32, *const *mut f32, i32);
type SetParam = unsafe extern "C" fn(*mut AEffect, i32, f32);
type GetParam = unsafe extern "C" fn(*mut AEffect, i32) -> f32;

#[repr(C)]
struct AEffect {
    magic: i32,
    dispatcher: Dispatch,
    process: *mut c_void,
    set_parameter: SetParam,
    get_parameter: GetParam,
    programs: i32,
    params: i32,
    inputs: i32,
    outputs: i32,
    flags: i32,
    /// These two are the host's.
    reserved: *mut c_void,
    host: *mut Host,
    initial_delay: i32,
    real_qualities: i32,
    off_qualities: i32,
    io_ratio: f32,
    object: *mut c_void,
    user: *mut c_void,
    unique_id: i32,
    version: i32,
    process_replacing: Process,
    process_double: *mut c_void,
    future: [u8; 56],
}

#[repr(C)]
#[derive(Default)]
struct TimeInfo {
    sample_pos: f64,
    sample_rate: f64,
    nano_seconds: f64,
    ppq_pos: f64,
    tempo: f64,
    bar_start_pos: f64,
    cycle_start_pos: f64,
    cycle_end_pos: f64,
    numerator: i32,
    denominator: i32,
    smpte_offset: i32,
    smpte_rate: i32,
    samples_to_next_clock: i32,
    flags: i32,
}

#[repr(C)]
struct MidiEvent {
    kind: i32,
    bytes: i32,
    delta_frames: i32,
    flags: i32,
    note_length: i32,
    note_offset: i32,
    midi: [u8; 4],
    rest: [u8; 4],
}

/// What a plug-in may ask its host.
struct Host {
    time: TimeInfo,
    rate: u32,
    block: usize,
    offline: bool,
}

/// Where that is: the plug-in has the address, so it stays there until this is dropped. Whoever is not told of a plug-in
/// asks the one that was loaded last, and is told nothing of it once it is gone.
struct Home(*mut Host);

impl Home {
    fn new(host: Host) -> Home {
        let at = Box::into_raw(Box::new(host));
        LOADING.store(at, SeqCst);
        Home(at)
    }
}

impl Drop for Home {
    fn drop(&mut self) {
        let _ = LOADING.compare_exchange(self.0, ptr::null_mut(), SeqCst, SeqCst);
        // SAFETY: `new` made it, and the plug-in is closed.
        drop(unsafe { Box::from_raw(self.0) });
    }
}

/// Of the plug-in that is being loaded: it may ask before there is an effect to know it by.
static LOADING: AtomicPtr<Host> = AtomicPtr::new(ptr::null_mut());

/// The plug-in's questions.
unsafe extern "C" fn answer(
    fx: *mut AEffect,
    op: i32,
    _index: i32,
    _value: isize,
    at: *mut c_void,
    _opt: f32,
) -> isize {
    // SAFETY: an effect that a plug-in hands over is its own, and its `host` is null until `Vst2::open` sets it.
    let known = unsafe { fx.as_ref() }.filter(|fx| fx.magic == MAGIC).map_or(ptr::null_mut(), |fx| fx.host);
    let host = if known.is_null() { LOADING.load(SeqCst) } else { known };
    if host.is_null() {
        return isize::from(op == 1) * 2400;
    }
    // SAFETY: it lives as long as its plug-in. Only `at` is written to, which has room for the name.
    unsafe {
        match op {
            1 => 2400,
            7 => &raw mut (*host).time as isize,
            16 => (*host).rate as isize,
            17 => (*host).block as isize,
            23 => {
                if (*host).offline {
                    LEVEL_OFFLINE
                } else {
                    LEVEL_REALTIME
                }
            }
            37 if !at.is_null() => {
                isize::from(HOST_CAN.contains(&CStr::from_ptr(at.cast::<c_char>().cast_const()).to_bytes()))
            }
            32 | 33 if !at.is_null() => {
                ptr::copy_nonoverlapping(c"zpkt".as_ptr(), at.cast::<c_char>(), 5);
                1
            }
            34 => 1000,
            38 | 13 | 42..=44 => 1, // its language, and what it tells of its window and its knobs
            _ => 0,
        }
    }
}

/// One loaded VST2 plug-in, opened at a sample rate and block size and switched on.
pub struct Vst2 {
    fx: *mut AEffect,
    host: Home,
    pub rate: u32,
    block: usize,
    pub inputs: usize,
    pub outputs: usize,
    pub params: usize,
    pub is_synth: bool,
    pub has_chunks: bool,
    name: String,
    given: Vec<Vec<f32>>,
    made: Vec<Vec<f32>>,
    on: bool,
}

// SAFETY: all it points to is its own, and it is used by one thread at a time.
unsafe impl Send for Vst2 {}

impl Vst2 {
    pub fn open(bundle: &Path, rate: u32, block: usize) -> Result<Vst2> {
        let entry = system::vst2_entry(bundle)?;
        // SAFETY: that is what a VST2's entry point is, by the interface.
        let main: Main = unsafe { std::mem::transmute(entry) };
        Vst2::made_by(main, bundle, rate, block)
    }

    /// The plug-in that its entry point makes. What that answers is checked.
    fn made_by(main: Main, bundle: &Path, rate: u32, block: usize) -> Result<Vst2> {
        let time = TimeInfo {
            sample_rate: f64::from(rate),
            tempo: 120.0,
            numerator: 4,
            denominator: 4,
            flags: TIME_KNOWN,
            ..TimeInfo::default()
        };
        let host = Home::new(Host { time, rate, block, offline: true });
        // SAFETY: by the interface it takes the host's answers and gives an effect, or null.
        let fx = unsafe { main(answer) };
        // SAFETY: not null, and the first field is there in every effect.
        if fx.is_null() || unsafe { (*fx).magic } != MAGIC {
            return no(format!("{} is not a VST2 plug-in", bundle.display()));
        }
        // SAFETY: it is one.
        let effect = unsafe { &mut *fx };
        effect.host = host.0;
        let (inputs, outputs) = (effect.inputs.max(0) as usize, effect.outputs.max(0) as usize);
        let room = |sides: usize| vec![vec![0.0; block]; sides.max(1)];
        let mut made = Vst2 {
            fx,
            host,
            rate,
            block,
            inputs,
            outputs,
            params: effect.params.max(0) as usize,
            is_synth: effect.flags & FLAG_SYNTH != 0,
            has_chunks: effect.flags & FLAG_CHUNKS != 0,
            name: bundle.file_stem().unwrap_or_default().to_string_lossy().into_owned(),
            given: room(inputs),
            made: room(outputs),
            on: false,
        };
        made.call(OPEN, 0, 0, ptr::null_mut(), 0.0);
        made.call(SET_RATE, 0, 0, ptr::null_mut(), rate as f32);
        made.call(SET_BLOCK, 0, block as isize, ptr::null_mut(), 0.0);
        made.call(SET_PRECISION, 0, 0, ptr::null_mut(), 0.0);
        made.resume();
        Ok(made)
    }

    fn call(&mut self, op: i32, index: i32, value: isize, at: *mut c_void, opt: f32) -> isize {
        // SAFETY: the plug-in is open, and who calls this gives what the interface asks for with `op`.
        unsafe { ((*self.fx).dispatcher)(self.fx, op, index, value, at, opt) }
    }

    /// The delay in samples that the plug-in says it adds, at its present settings.
    pub fn latency(&self) -> usize {
        // SAFETY: the plug-in is open.
        unsafe { (*self.fx).initial_delay }.max(0) as usize
    }

    pub fn get(&self, index: usize) -> f32 {
        // SAFETY: as above.
        unsafe { ((*self.fx).get_parameter)(self.fx, index as i32) }
    }

    pub fn set(&mut self, index: usize, value: f32) {
        // SAFETY: as above.
        unsafe { ((*self.fx).set_parameter)(self.fx, index as i32, value) }
    }

    fn param_text(&mut self, op: i32, index: usize) -> String {
        // The interface has room for 8 letters. Most plug-ins write more, and some a lot more.
        let mut room = [0u8; 1024];
        self.call(op, index as i32, 0, room.as_mut_ptr().cast(), 0.0);
        room[1023] = 0;
        let end = room.iter().position(|byte| *byte == 0).unwrap_or(0);
        let text = std::str::from_utf8(&room[..end]).map(str::to_owned);
        // Older ones write a letter as one byte.
        text.unwrap_or_else(|_| room[..end].iter().map(|byte| char::from(*byte)).collect()).trim().to_owned()
    }

    /// What a parameter is called, and its unit.
    pub fn param_name(&mut self, index: usize) -> (String, String) {
        (self.param_text(PARAM_NAME, index), self.param_text(PARAM_LABEL, index))
    }

    /// What it shows where it stands now.
    pub fn param_shown(&mut self, index: usize) -> String {
        self.param_text(PARAM_SHOWN, index)
    }

    /// The plug-in's whole state (a bank's, or the present program's), as a set stores it.
    pub fn chunk(&mut self, program: bool) -> Result<Vec<u8>> {
        if !self.has_chunks {
            return no(format!("{} keeps its state in its parameters, not a chunk", self.name));
        }
        let mut data: *mut c_void = ptr::null_mut();
        let size = self.call(GET_CHUNK, i32::from(program), 0, (&raw mut data).cast(), 0.0);
        if size <= 0 || data.is_null() {
            return Ok(Vec::new());
        }
        // SAFETY: the plug-in has just said that so many bytes are there. They are copied at once.
        Ok(unsafe { std::slice::from_raw_parts(data.cast::<u8>(), size as usize) }.to_vec())
    }

    pub fn set_chunk(&mut self, state: &[u8], program: bool) -> Result<()> {
        if !self.has_chunks {
            return no(format!("{} keeps its state in its parameters, not a chunk", self.name));
        }
        let mut held = state.to_vec(); // some write to what they are given
        self.call(SET_CHUNK, i32::from(program), held.len() as isize, held.as_mut_ptr().cast(), 0.0);
        Ok(())
    }

    /// Its whole state as it is now, given back to it.
    pub fn renew(&mut self) -> Result<()> {
        if self.has_chunks {
            let state = self.chunk(false)?;
            if state.is_empty() {
                return no(format!("{} says no state", self.name));
            }
            self.set_chunk(&state, false)?;
        }
        Ok(())
    }

    /// The delay the plug-in reports when it runs at `rate`. It is left at its own rate afterwards.
    pub fn latency_at(&mut self, rate: u32) -> usize {
        if rate == self.rate {
            return self.latency();
        }
        self.suspend();
        self.call(SET_RATE, 0, 0, ptr::null_mut(), rate as f32);
        self.resume();
        let found = self.latency();
        self.suspend();
        self.call(SET_RATE, 0, 0, ptr::null_mut(), self.rate as f32);
        self.resume();
        found
    }

    pub fn resume(&mut self) {
        if !self.on {
            self.call(MAINS, 0, 1, ptr::null_mut(), 0.0);
            self.call(START_PROCESS, 0, 0, ptr::null_mut(), 0.0);
            self.on = true;
        }
    }

    pub fn suspend(&mut self) {
        if self.on {
            self.call(STOP_PROCESS, 0, 0, ptr::null_mut(), 0.0);
            self.call(MAINS, 0, 0, ptr::null_mut(), 0.0);
            self.on = false;
        }
    }

    /// Clear tails and envelopes, as when a transport stops and starts.
    pub fn reset(&mut self) {
        self.suspend();
        self.resume();
    }

    /// Hand a block's MIDI to the plug-in.
    fn send(&mut self, events: &[Event], start: i64) {
        let mut held: Vec<MidiEvent> = events
            .iter()
            .map(|(frame, [a, b, c])| MidiEvent {
                kind: 1,
                bytes: size_of::<MidiEvent>() as i32,
                delta_frames: (frame - start).max(0) as i32,
                flags: 0,
                note_length: 0,
                note_offset: 0,
                midi: [*a, *b, *c, 0],
                rest: [0; 4],
            })
            .collect();
        // How many (the lower half of the first word), nothing, and where each is.
        let at = held.as_mut_ptr();
        let mut list = vec![held.len(), 0];
        list.extend((0..held.len()).map(|k| at.wrapping_add(k) as usize));
        self.call(PROCESS_EVENTS, 0, 0, list.as_mut_ptr().cast(), 0.0);
    }

    /// Run frames `begin` to `end` of `fed` (or of silence) through the plug-in, into the same frames of `out`. The
    /// first block is `first` frames long, if that is not 0. Every block is told its own place in the song. A change
    /// is made before the block that holds its frame, since a VST2 parameter has no place inside a block.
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
    ) {
        let _flushing = Flushing::new();
        // SAFETY: it is there, and the plug-in only looks at it while it is called.
        let time = unsafe { &raw mut (*self.host.0).time };
        let per_frame = clock.tempo / 60.0 / f64::from(self.rate);
        let given: Vec<*mut f32> = self.given.iter_mut().map(|side| side.as_mut_ptr()).collect();
        let made: Vec<*mut f32> = self.made.iter_mut().map(|side| side.as_mut_ptr()).collect();
        let mut at = events.partition_point(|event| event.0 < begin as i64);
        let mut turned = changes.partition_point(|change| change.0 < begin as i64);
        for (ahead, n) in blocks(end.saturating_sub(begin), self.block, first) {
            let start = begin + ahead;
            let over = (start + n) as i64;
            // SAFETY: each side is a block long, and `n` frames from `start` are there, as asked for.
            unsafe {
                given.iter().for_each(|side| side.write_bytes(0, self.block));
                for (side, from) in given.iter().take(self.inputs.min(2)).zip(fed.into_iter().flatten()) {
                    ptr::copy_nonoverlapping(from.add(start), *side, n);
                }
            }
            let ppq_pos = clock.start_beat + start as f64 * per_frame;
            // SAFETY: as above.
            unsafe {
                (*time).tempo = clock.tempo;
                (*time).flags = TIME_KNOWN | if clock.playing { TIME_PLAYING } else { 0 };
                (*time).sample_pos = (clock.first_frame + start as i64) as f64;
                (*time).ppq_pos = ppq_pos;
                (*time).bar_start_pos = 4.0 * (ppq_pos / 4.0).floor();
            }
            let from = at;
            while at < events.len() && events[at].0 < over {
                at += 1;
            }
            if at > from {
                self.send(&events[from..at], start as i64);
            }
            while turned < changes.len() && changes[turned].0 < over {
                let (_frame, param, value) = changes[turned];
                self.set(param as usize, value as f32);
                turned += 1;
            }
            // SAFETY: as many sides as it said, of a whole block each.
            unsafe { ((*self.fx).process_replacing)(self.fx, given.as_ptr(), made.as_ptr(), n as i32) };
            for (ch, into) in out.iter().enumerate() {
                // SAFETY: as for `fed`.
                unsafe { ptr::copy_nonoverlapping(made[ch.min(made.len() - 1)], into.add(start), n) };
            }
        }
    }
}

impl Drop for Vst2 {
    fn drop(&mut self) {
        self.suspend();
        // What it asks while it closes is still answered. Nothing of it is touched afterwards.
        self.call(CLOSE, 0, 0, ptr::null_mut(), 0.0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// It doubles what it hears, and adds the beat that its host tells it.
    struct Toy {
        host: Dispatch,
    }

    unsafe extern "C" fn dispatch(fx: *mut AEffect, op: i32, _: i32, _: isize, _: *mut c_void, _: f32) -> isize {
        if op == CLOSE {
            // SAFETY: `toy` made both, and nobody asks it for anything after this.
            unsafe {
                drop(Box::from_raw((*fx).object.cast::<Toy>()));
                drop(Box::from_raw(fx));
            }
        }
        0
    }

    unsafe extern "C" fn run(fx: *mut AEffect, fed: *const *mut f32, made: *const *mut f32, n: i32) {
        // SAFETY: two sides of a block, by the interface.
        unsafe {
            let toy = (*fx).object.cast::<Toy>();
            let time = ((*toy).host)(fx, 7, 0, 0, ptr::null_mut(), 0.0) as *const TimeInfo;
            let beat = (*time).ppq_pos as f32;
            for side in 0..2 {
                let (from, to) = (*fed.add(side), *made.add(side));
                (0..n as usize).for_each(|k| *to.add(k) = 2.0 * *from.add(k) + beat);
            }
        }
    }

    unsafe extern "C" fn set(_: *mut AEffect, _: i32, _: f32) {}

    unsafe extern "C" fn get(_: *mut AEffect, _: i32) -> f32 {
        0.0
    }

    unsafe extern "C" fn toy(host: Dispatch) -> *mut AEffect {
        // SAFETY: a host answers a plug-in that has no effect yet.
        assert_eq!(unsafe { host(ptr::null_mut(), 16, 0, 0, ptr::null_mut(), 0.0) }, 44100);
        let nothing = ptr::null_mut();
        Box::into_raw(Box::new(AEffect {
            magic: MAGIC,
            dispatcher: dispatch,
            process: nothing,
            set_parameter: set,
            get_parameter: get,
            programs: 0,
            params: 0,
            inputs: 2,
            outputs: 2,
            flags: 0,
            reserved: nothing,
            host: ptr::null_mut(),
            initial_delay: 0,
            real_qualities: 0,
            off_qualities: 0,
            io_ratio: 0.0,
            object: Box::into_raw(Box::new(Toy { host })).cast(),
            user: nothing,
            unique_id: 0,
            version: 0,
            process_replacing: run,
            process_double: nothing,
            future: [0; 56],
        }))
    }

    unsafe extern "C" fn nothing(_host: Dispatch) -> *mut AEffect {
        ptr::null_mut()
    }

    fn rate_with_no_effect() -> isize {
        // SAFETY: as in `toy`.
        unsafe { answer(ptr::null_mut(), 16, 0, 0, ptr::null_mut(), 0.0) }
    }

    /// One test, since both look at `LOADING`.
    #[test]
    fn a_plug_in_plays_and_its_host_is_there_for_as_long_as_it_is() {
        let file = Path::new("toy.vst");
        let mut fx = Vst2::made_by(toy, file, 44100, 4).unwrap();
        let mut fed = [vec![1.0f32; 10], vec![3.0f32; 10]];
        let mut out = [vec![0.0f32; 10], vec![0.0f32; 10]];
        let given: Fed = fed.each_mut().map(|side| side.as_mut_ptr().cast_const());
        let made: Made = out.each_mut().map(|side| side.as_mut_ptr());
        let clock = Clock::new(120.0, 5.0);
        // SAFETY: both are ten frames long.
        unsafe { fx.process(Some(given), made, (0, 10), &[(1, [0x90, 60, 100])], &[], 0, clock) };
        assert!(out[0][0] == 7.0 && out[1][0] == 11.0 && out[0][9] > 7.0);
        assert_eq!(rate_with_no_effect(), 44100); // some ask without saying who they are
        drop(fx);
        assert_eq!(rate_with_no_effect(), 0);
        assert!(Vst2::made_by(nothing, file, 44100, 4).is_err());
        assert_eq!(rate_with_no_effect(), 0, "a host that is gone was asked");
    }
}
