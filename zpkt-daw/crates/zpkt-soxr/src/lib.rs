//! A sound at another rate, by libsoxr at its "very high quality": what Python's `soxr.resample(..., quality="VHQ")`
//! gives. The library's own code is in `libsoxr/`, with its licence.

use std::ffi::{CStr, c_char, c_double, c_uint, c_ulong, c_void};
use std::ptr;

const VERY_HIGH: c_ulong = 6; // SOXR_VHQ: 28 bits
const ONE_AFTER_THE_OTHER: c_uint = 4; // SOXR_FLOAT32_S: a list of samples for each side

#[repr(C)]
struct IoSpec {
    input: c_uint,
    output: c_uint,
    scale: c_double,
    e: *mut c_void,
    flags: c_ulong,
}

#[repr(C)]
struct QualitySpec {
    precision: c_double,
    phase_response: c_double,
    passband_end: c_double,
    stopband_begin: c_double,
    e: *mut c_void,
    flags: c_ulong,
}

unsafe extern "C" {
    fn soxr_quality_spec(recipe: c_ulong, flags: c_ulong) -> QualitySpec;
    fn soxr_oneshot(
        input_rate: c_double,
        output_rate: c_double,
        channels: c_uint,
        input: *const c_void,
        input_long: usize,
        input_done: *mut usize,
        output: *mut c_void,
        output_long: usize,
        output_done: *mut usize,
        io: *const IoSpec,
        quality: *const QualitySpec,
        runtime: *const c_void,
    ) -> *const c_char;
}

/// The sides of a sound at `from`, at the rate `to`. The two need not be whole numbers.
pub fn resample(sides: &[Vec<f32>], from: f64, to: f64) -> Result<Vec<Vec<f32>>, String> {
    let frames = sides.first().map_or(0, Vec::len);
    if frames == 0 || sides.iter().any(|side| side.len() != frames) {
        return Ok(vec![Vec::new(); sides.len()]);
    }
    let room = (frames as f64 * to / from + 1.0) as usize;
    let mut out = vec![vec![0f32; room]; sides.len()];
    let given: Vec<*const f32> = sides.iter().map(|side| side.as_ptr()).collect();
    let mut taken: Vec<*mut f32> = out.iter_mut().map(|side| side.as_mut_ptr()).collect();
    let io =
        IoSpec { input: ONE_AFTER_THE_OTHER, output: ONE_AFTER_THE_OTHER, scale: 1.0, e: ptr::null_mut(), flags: 0 };
    let mut done = 0;
    // SAFETY: every side has `frames` samples and every side of `out` has `room`, and the library keeps to them. The
    // structs are laid out as in soxr.h.
    let failed = unsafe {
        let quality = soxr_quality_spec(VERY_HIGH, 0);
        soxr_oneshot(
            from,
            to,
            sides.len() as c_uint,
            given.as_ptr().cast(),
            frames,
            ptr::null_mut(),
            taken.as_mut_ptr().cast(),
            room,
            &raw mut done,
            &raw const io,
            &raw const quality,
            ptr::null(),
        )
    };
    if !failed.is_null() {
        // SAFETY: the library answers a text of its own, which it never takes back.
        return Err(unsafe { CStr::from_ptr(failed) }.to_string_lossy().into_owned());
    }
    out.iter_mut().for_each(|side| side.truncate(done));
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::resample;

    #[test]
    fn several_threads_do_not_disturb_each_other() {
        let sound = |n: usize| -> Vec<f32> { (0..20_000 + n * 7_000).map(|at| (at as f32 * 0.05).sin()).collect() };
        let make = |n: usize| resample(&[sound(n)], 22_050.0 + 1_000.0 * n as f64, 44_100.0).unwrap();
        let alone: Vec<_> = (0..6).map(make).collect();
        for _ in 0..20 {
            std::thread::scope(|threads| {
                let made: Vec<_> = (0..6).map(|n| threads.spawn(move || make(n))).collect();
                made.into_iter().zip(&alone).for_each(|(made, alone)| assert!(made.join().unwrap() == *alone));
            });
        }
    }
}
