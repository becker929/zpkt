//! A sound faster or slower at a pitch of its own, by Rubber Band 3.3.0: what Python's
//! `pedalboard.time_stretch(..., preserve_formants=False)` gives. The library's own code is not in this repository:
//! `build.rs` fetches it. A program with it inside is under the GPL when it is passed on.

use std::ffi::{c_double, c_int, c_uint, c_void};
use std::ptr::NonNull;

/// The finer engine, high quality at another pitch, both sides kept together, and a short window off: pedalboard's own
/// choice.
const OPTIONS: c_int = 0x2000_0000 | 0x0200_0000 | 0x1000_0000 | 0x0001_0000;
const REAL_TIME: c_int = 1; // the speed may change on the way
const AHEAD: f64 = 1024.0; // frames of the sound in which it gets back to its place
const SLOWEST: f64 = 1.0 / 32.0;
const FASTEST: f64 = 32.0; // times as long
const STUDIED: usize = 2048; // frames that it looks at in one go

type State = c_void;

unsafe extern "C" {
    fn rubberband_new(rate: c_uint, channels: c_uint, options: c_int, time: c_double, pitch: c_double) -> *mut State;
    fn rubberband_delete(state: *mut State);
    fn rubberband_set_expected_input_duration(state: *mut State, samples: c_uint);
    fn rubberband_set_max_process_size(state: *mut State, samples: c_uint);
    fn rubberband_get_process_size_limit(state: *mut State) -> c_uint;
    fn rubberband_set_time_ratio(state: *mut State, ratio: c_double);
    fn rubberband_get_samples_required(state: *const State) -> c_uint;
    fn rubberband_get_preferred_start_pad(state: *const State) -> c_uint;
    fn rubberband_get_start_delay(state: *const State) -> c_uint;
    fn rubberband_study(state: *mut State, input: *const *const f32, samples: c_uint, last: c_int);
    fn rubberband_process(state: *mut State, input: *const *const f32, samples: c_uint, last: c_int);
    fn rubberband_available(state: *const State) -> c_int;
    fn rubberband_retrieve(state: *const State, output: *const *mut f32, samples: c_uint) -> c_uint;
}

struct Stretcher(NonNull<State>);

impl Drop for Stretcher {
    fn drop(&mut self) {
        // SAFETY: it was made by `rubberband_new`, and this is the one place that lets go of it.
        unsafe { rubberband_delete(self.0.as_ptr()) }
    }
}

/// `sound` run through `faster` times as fast, `semitones` higher. Its two sides are of the same length.
pub fn stretch(sound: &[Vec<f32>; 2], rate: u32, faster: f64, semitones: f64) -> [Vec<f32>; 2] {
    let frames = sound[0].len().min(sound[1].len());
    let mut out = [Vec::new(), Vec::new()];
    // SAFETY: it only makes a new one.
    let made =
        unsafe { rubberband_new(rate, 2, OPTIONS, 1.0 / faster, std::hint::black_box(2f64).powf(semitones / 12.0)) };
    let Some(held) = NonNull::new(made).filter(|_| frames > 0).map(Stretcher) else { return out };
    let state = held.0.as_ptr();
    // SAFETY: the state is alive. With no word on how much comes at once, its buffer for a lower and slower sound ends at
    // 65536 samples, and what is made past that is lost.
    unsafe {
        rubberband_set_max_process_size(state, frames as c_uint);
        rubberband_set_expected_input_duration(state, frames as c_uint);
    }
    let at = |begin: usize| [sound[0][begin..].as_ptr(), sound[1][begin..].as_ptr()];
    for begin in (0..frames).step_by(STUDIED) {
        let count = STUDIED.min(frames - begin);
        // SAFETY: both sides have `count` samples from `begin` on.
        unsafe { rubberband_study(state, at(begin).as_ptr(), count as c_uint, c_int::from(begin + count == frames)) };
    }
    // SAFETY: the state is alive.
    let most = (unsafe { rubberband_get_process_size_limit(state) } as usize).max(1);
    for begin in (0..frames).step_by(most) {
        let count = most.min(frames - begin);
        // SAFETY: as above.
        unsafe { rubberband_process(state, at(begin).as_ptr(), count as c_uint, c_int::from(begin + count == frames)) };
        retrieve(state, &mut out);
    }
    out
}

/// Take what is ready.
fn retrieve(state: *mut State, out: &mut [Vec<f32>; 2]) {
    // SAFETY: the state is alive.
    while let Some(ready) = usize::try_from(unsafe { rubberband_available(state) }).ok().filter(|ready| *ready > 0) {
        let long = out[0].len();
        out.iter_mut().for_each(|side| side.resize(long + ready, 0.0));
        let to = out.each_mut().map(|side| side[long..].as_mut_ptr());
        // SAFETY: both sides have room for `ready` samples from `long` on.
        let got = unsafe { rubberband_retrieve(state, to.as_ptr(), ready as c_uint) } as usize;
        out.iter_mut().for_each(|side| side.truncate(long + got));
        if got == 0 {
            break;
        }
    }
}

/// The same with a speed that changes: `along` has frames of `sound` and the frame of the answer that each falls on, both
/// always later than the one before, and the first at the answer's beginning or before it. The answer has `long` frames.
///
/// The library has a map for this, but what comes after a change of speed is then up to 0.1 s off. So it is led here
/// step by step, as one plays live: before each step it is told the speed that brings it to its place.
pub fn stretch_along(
    sound: &[Vec<f32>; 2],
    rate: u32,
    semitones: f64,
    along: &[(f64, f64)],
    long: usize,
) -> [Vec<f32>; 2] {
    let frames = sound[0].len().min(sound[1].len());
    let mut out = [Vec::new(), Vec::new()];
    if along.len() < 2 || frames == 0 {
        out.iter_mut().for_each(|side| side.resize(long, 0.0));
        return out;
    }
    let place = |frame: f64| {
        let after = along.partition_point(|part| part.0 <= frame).clamp(1, along.len() - 1);
        let ((f0, t0), (f1, t1)) = (along[after - 1], along[after]);
        t0 + (frame - f0) * (t1 - t0) / (f1 - f0)
    };
    let first = (place(1.0) - place(0.0)).clamp(SLOWEST, FASTEST);
    // SAFETY: it only makes a new one.
    let made = unsafe {
        rubberband_new(rate, 2, OPTIONS | REAL_TIME, first, std::hint::black_box(2f64).powf(semitones / 12.0))
    };
    let Some(held) = NonNull::new(made).map(Stretcher) else { return out };
    let state = held.0.as_ptr();
    // SAFETY: the state is alive.
    let (pad, late) = unsafe { (rubberband_get_preferred_start_pad(state), rubberband_get_start_delay(state)) };
    let (pad, late) = (pad as usize, late as usize);
    let begin = place(0.0).round() as i64; // where the first frame goes
    let skip = (late as i64 - begin).max(0) as usize;
    let mut fed = 0; // with the pad before the first frame
    let mut piece = [Vec::new(), Vec::new()];
    while out[0].len() < skip + long {
        // SAFETY: the state is alive.
        let need = (unsafe { rubberband_get_samples_required(state) } as usize).clamp(1, 4096);
        for (piece, sound) in piece.iter_mut().zip(sound) {
            piece.clear();
            piece.extend(
                (fed..fed + need)
                    .map(|at| at.checked_sub(pad).and_then(|at| sound[..frames].get(at)).copied().unwrap_or_default()),
            );
        }
        let middle = (fed + need) as f64 - 2.0 * pad as f64; // the frame that this step is about
        if middle > 0.0 {
            // What is ready ends half a window before the middle of the next step: as much as the start is late.
            let here = out[0].len() as f64 + begin as f64;
            let ratio = (place(middle + AHEAD) - here) / AHEAD;
            // SAFETY: the state is alive.
            unsafe { rubberband_set_time_ratio(state, ratio.clamp(SLOWEST, FASTEST)) };
        }
        let sides = [piece[0].as_ptr(), piece[1].as_ptr()];
        // SAFETY: both sides have `need` samples.
        unsafe { rubberband_process(state, sides.as_ptr(), need as c_uint, 0) };
        fed += need;
        retrieve(state, &mut out);
        if fed > 2 * pad + frames + 65536 && place(fed as f64 - 2.0 * pad as f64) > (long + 65536) as f64 {
            break; // nothing more comes
        }
    }
    for side in &mut out {
        side.drain(..skip.min(side.len()));
        side.resize(long, 0.0);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_speed_that_changes_puts_each_sound_where_it_belongs() {
        // Clicks every 10000 frames; the first half twice as long, the second half as it is.
        let mut side = vec![0.0f32; 80_000];
        for click in (5_000..80_000).step_by(10_000) {
            (0..400).for_each(|n| side[click + n] = 0.8 * (1.0 - n as f32 / 400.0) * (n as f32 * 0.4).sin());
        }
        let along = [(0.0, 0.0), (40_000.0, 80_000.0), (80_000.0, 120_000.0)];
        let made = stretch_along(&[side.clone(), side], 44100, 0.0, &along, 120_000);
        assert_eq!(made[0].len(), 120_000);
        let loud =
            |from: usize, to: usize| (from..to).max_by(|a, b| made[0][*a].abs().total_cmp(&made[0][*b].abs())).unwrap();
        for (click, want) in [(5_000, 10_000), (35_000, 70_000), (45_000, 85_000), (75_000, 115_000)] {
            let at = loud(want - 3_000, want + 3_000);
            assert!(at.abs_diff(want) < 700, "{click} came at {at}, not at {want}");
        }
    }

    #[test]
    fn a_lower_and_slower_sound_is_whole() {
        // A tone that goes on: with a buffer too small for it, the sound lost 49 samples here, 65536 samples in.
        let side: Vec<f32> = (0..71_500).map(|n| (n as f32 * 0.05).sin() * 0.5).collect();
        let faster = 0.853_572;
        let made = stretch(&[side.clone(), side], 44100, faster, -5.0);
        assert_eq!(made[0].len(), (71_500.0 / faster).round() as usize);
    }
}
