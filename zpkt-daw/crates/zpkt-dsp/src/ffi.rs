//! The C functions that Python calls (`zpkt.daw.dsp`). A sound is two sides one after the other, `frames` each.
//!
//! Every function answers a number: at least 0 when it worked, and -1 when it did not. `zpkt_dsp_error` then says why.

use std::cell::RefCell;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::slice;

use crate::device::{Device, Settings};
use crate::envelope::{Clock, MixerMoves, Scale, glide, mixer_gains};
use crate::measure;
use crate::simpler::{Hit, Simpler};
use crate::{Memory, Stereo};

/// Raised when a function here changes: Python then does without a library of another version.
pub const VERSION: u32 = 2;

thread_local! {
    static WHY: RefCell<String> = const { RefCell::new(String::new()) };
}

fn told(work: impl FnOnce() -> Result<usize, String>) -> i64 {
    let done = catch_unwind(AssertUnwindSafe(work)).unwrap_or_else(|panic| {
        let text = panic.downcast_ref::<String>().cloned();
        Err(text.or_else(|| panic.downcast_ref::<&str>().map(|text| (*text).to_owned())).unwrap_or_default())
    });
    done.map_or_else(
        |why| {
            WHY.with(|held| *held.borrow_mut() = why);
            -1
        },
        |made| made as i64,
    )
}

/// SAFETY: `at` has `frames` samples for each of two sides, or is null (nothing).
unsafe fn stereo(at: *const f64, frames: usize) -> Option<Stereo> {
    (!at.is_null()).then(|| {
        let all = unsafe { slice::from_raw_parts(at, 2 * frames) };
        [all[..frames].to_vec(), all[frames..].to_vec()]
    })
}

/// SAFETY: `at` has `long` bytes, or is null.
unsafe fn text<'a>(at: *const u8, long: usize) -> Result<Option<&'a str>, String> {
    if at.is_null() {
        return Ok(None);
    }
    std::str::from_utf8(unsafe { slice::from_raw_parts(at, long) }).map(Some).map_err(|why| why.to_string())
}

/// SAFETY: as `text`.
unsafe fn json<T: serde::de::DeserializeOwned>(at: *const u8, long: usize) -> Result<T, String> {
    let said = unsafe { text(at, long) }?.unwrap_or("null");
    serde_json::from_str(said).map_err(|why| why.to_string())
}

/// SAFETY: `out` has `room` samples for each of two sides.
unsafe fn put(sound: &Stereo, out: *mut f32, room: usize) -> Result<usize, String> {
    let frames = sound[0].len();
    if frames > room {
        return Err(format!("{frames} frames do not fit in {room}"));
    }
    let out = unsafe { slice::from_raw_parts_mut(out, 2 * room) };
    for (side, out) in sound.iter().zip(out.chunks_exact_mut(room.max(1))) {
        side.iter().zip(out).for_each(|(sample, out)| *out = *sample as f32);
    }
    Ok(frames)
}

/// SAFETY: `out` has `frames` samples for each of two sides.
unsafe fn put_whole(sound: &Stereo, out: *mut f64, frames: usize) {
    let out = unsafe { slice::from_raw_parts_mut(out, 2 * frames) };
    out[..frames].copy_from_slice(&sound[0]);
    out[frames..].copy_from_slice(&sound[1]);
}

#[unsafe(no_mangle)]
pub extern "C" fn zpkt_dsp_version() -> u32 {
    VERSION
}

/// Why the last call of this thread did not work, as far as it fits. Answers its length.
///
/// # Safety
/// `out` has `room` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zpkt_dsp_error(out: *mut u8, room: usize) -> usize {
    WHY.with(|held| {
        let held = held.borrow();
        let long = held.len().min(room);
        unsafe { slice::from_raw_parts_mut(out, long) }.copy_from_slice(&held.as_bytes()[..long]);
        long
    })
}

/// What a device keeps between two pieces of a sound: a new one, or a copy of `of`. `zpkt_memory_free` ends it.
///
/// # Safety
/// `of` is null or came from here and has not ended.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zpkt_memory_new(of: *const Memory) -> *mut Memory {
    Box::into_raw(Box::new(unsafe { of.as_ref() }.cloned().unwrap_or_default()))
}

/// # Safety
/// `memory` came from `zpkt_memory_new`, and is not used again.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zpkt_memory_free(memory: *mut Memory) {
    if !memory.is_null() {
        drop(unsafe { Box::from_raw(memory) });
    }
}

/// `native.run`: a device as it is set, without envelopes. Answers how many frames came out.
///
/// # Safety
/// The lengths are those of what is pointed to. `key` and `memory` may be null. `out` has room for `room` frames.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zpkt_run(
    settings: *const u8,
    long: usize,
    sound: *const f64,
    frames: usize,
    key: *const f64,
    rate: f64,
    memory: *mut Memory,
    last: bool,
    out: *mut f32,
    room: usize,
) -> i64 {
    told(|| unsafe {
        let settings: Settings = json(settings, long)?;
        let sound = stereo(sound, frames).ok_or("no sound")?;
        let mut fresh = Memory::default();
        let memory = memory.as_mut().unwrap_or(&mut fresh);
        put(&settings.run(sound, stereo(key, frames), rate, memory, last), out, room)
    })
}

/// `native.run_device`: a project's device with its envelopes.
///
/// # Safety
/// As `zpkt_run`. `xml` may be null.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zpkt_run_device(
    device: *const u8,
    long: usize,
    xml: *const u8,
    xml_long: usize,
    sound: *const f64,
    frames: usize,
    key: *const f64,
    rate: f64,
    tempo: f64,
    start_beat: f64,
    out: *mut f32,
) -> i64 {
    told(|| unsafe {
        let device: Device = json(device, long)?;
        let sound = stereo(sound, frames).ok_or("no sound")?;
        let clock = Clock { rate, tempo, start_beat };
        put(&device.run(text(xml, xml_long)?, sound, stereo(key, frames), clock)?, out, frames)
    })
}

/// `native.mixer_gains`.
///
/// # Safety
/// `out` has `frames` samples for each of two sides.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zpkt_mixer_gains(
    moves: *const u8,
    long: usize,
    volume: f64,
    pan: f64,
    frames: usize,
    rate: f64,
    tempo: f64,
    start_beat: f64,
    out: *mut f64,
) -> i64 {
    told(|| unsafe {
        let moves: MixerMoves = json(moves, long)?;
        put_whole(&mixer_gains(&moves, volume, pan, frames, Clock { rate, tempo, start_beat }), out, frames);
        Ok(frames)
    })
}

/// `native.send_gains`.
///
/// # Safety
/// `out` has `frames` samples.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zpkt_send_gains(
    events: *const u8,
    long: usize,
    frames: usize,
    rate: f64,
    tempo: f64,
    start_beat: f64,
    out: *mut f64,
) -> i64 {
    told(|| unsafe {
        let events: Vec<(f64, serde_json::Value)> = json(events, long)?;
        if events.is_empty() {
            return Err("an envelope without points".into());
        }
        let made = glide(&events, frames, Clock { rate, tempo, start_beat }, Scale::Send, 0.0);
        slice::from_raw_parts_mut(out, frames).copy_from_slice(&made);
        Ok(frames)
    })
}

/// `drumrack.simpler`: a pad's sample (`long` frames at `its_rate`) at every note. A note is three numbers: when it
/// begins, in samples of the render; its pitch; its velocity.
///
/// # Safety
/// The lengths are those of what is pointed to. `out` has `frames` samples for each of two sides.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zpkt_simpler(
    settings: *const u8,
    settings_long: usize,
    sample: *const f64,
    long: usize,
    its_rate: f64,
    notes: *const f64,
    count: usize,
    frames: usize,
    rate: f64,
    out: *mut f64,
) -> i64 {
    told(|| unsafe {
        let settings: Simpler = json(settings, settings_long)?;
        let sample = slice::from_raw_parts(sample, 2 * long);
        let notes = if count == 0 { &[] } else { slice::from_raw_parts(notes, 3 * count) };
        let mut hits: Vec<Hit> =
            notes.as_chunks().0.iter().map(|&[at, pitch, velocity]| Hit { at, pitch, velocity }).collect();
        let made = settings.play([&sample[..long], &sample[long..]], its_rate, &mut hits, frames, rate);
        put_whole(&made, out, frames);
        Ok(frames)
    })
}

/// `brief.short_sheet` and, where `bar_s` is not 0, `audiolog.bar_blocks`: a text in JSON, `{"sheet": ..., "bars": [...]}`,
/// or the length that it needs where that is more than `room`. The sound is a sample of each side after the other.
///
/// # Safety
/// `sound` has `frames` samples for each of `sides` sides. `out` has `room` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zpkt_measure(
    sound: *const f64,
    frames: usize,
    sides: usize,
    rate: f64,
    first_bar: i64,
    bar_s: f64,
    out: *mut u8,
    room: usize,
) -> i64 {
    told(|| unsafe {
        if frames == 0 || sides == 0 {
            return Err("no sound".into());
        }
        let all = slice::from_raw_parts(sound, frames * sides);
        let sound: Vec<Vec<f64>> =
            (0..sides).map(|side| all.iter().skip(side).step_by(sides).copied().collect()).collect();
        let (sheet, bars) = std::thread::scope(|work| {
            let bars =
                work.spawn(|| if bar_s > 0.0 { measure::bars(&sound, rate, first_bar, bar_s) } else { Vec::new() });
            (measure::sheet(&sound, rate), bars.join())
        });
        let bars = bars.map_err(|_| "a bar could not be measured")?;
        let made = serde_json::json!({"sheet": sheet, "bars": bars}).to_string();
        if made.len() <= room {
            slice::from_raw_parts_mut(out, made.len()).copy_from_slice(made.as_bytes());
        }
        Ok(made.len())
    })
}
