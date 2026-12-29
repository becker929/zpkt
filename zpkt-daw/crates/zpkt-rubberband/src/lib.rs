//! A sound faster or slower at a pitch of its own, by Rubber Band 3.3.0: what Python's
//! `pedalboard.time_stretch(..., preserve_formants=False)` gives. The library's own code is not in this repository:
//! `build.rs` fetches it. A program with it inside is under the GPL when it is passed on.

use std::ffi::{c_double, c_int, c_uint, c_void};
use std::ptr::NonNull;

/// The finer engine, high quality at another pitch, both sides kept together, and a short window off: pedalboard's own
/// choice.
const OPTIONS: c_int = 0x2000_0000 | 0x0200_0000 | 0x1000_0000 | 0x0001_0000;
const STUDIED: usize = 2048; // frames that it looks at in one go

type State = c_void;

unsafe extern "C" {
    fn rubberband_new(rate: c_uint, channels: c_uint, options: c_int, time: c_double, pitch: c_double) -> *mut State;
    fn rubberband_delete(state: *mut State);
    fn rubberband_set_expected_input_duration(state: *mut State, samples: c_uint);
    fn rubberband_set_max_process_size(state: *mut State, samples: c_uint);
    fn rubberband_get_process_size_limit(state: *mut State) -> c_uint;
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
        // SAFETY: the state is alive.
        while let Some(ready) = usize::try_from(unsafe { rubberband_available(state) }).ok().filter(|ready| *ready > 0)
        {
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
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_lower_and_slower_sound_is_whole() {
        // A tone that goes on: with a buffer too small for it, the sound lost 49 samples here, 65536 samples in.
        let side: Vec<f32> = (0..71_500).map(|n| (n as f32 * 0.05).sin() * 0.5).collect();
        let faster = 0.853_572;
        let made = stretch(&[side.clone(), side], 44100, faster, -5.0);
        assert_eq!(made[0].len(), (71_500.0 / faster).round() as usize);
    }
}
