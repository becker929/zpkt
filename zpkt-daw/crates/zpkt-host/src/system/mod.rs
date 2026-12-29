//! All that differs from one system to the other: how a plug-in's file is opened, its main run loop, and how the
//! processor treats numbers too small to matter. The rest of this crate is the same on a Mac and on Linux.

use std::ffi::c_void;
use std::path::Path;

use zpkt_base::Result;

#[cfg(target_os = "macos")]
mod macos;
#[cfg(target_os = "macos")]
use macos as here;

#[cfg(not(target_os = "macos"))]
mod linux;
#[cfg(not(target_os = "macos"))]
use linux as here;

/// The names a VST2's entry point has, the newest first. Some plug-ins have only `main`.
const VST2_ENTRIES: [&std::ffi::CStr; 3] = [c"VSTPluginMain", c"main_macho", c"main"];

/// The address of a VST2's entry point. The file stays loaded until the process ends.
pub fn vst2_entry(file: &Path) -> Result<*const c_void> {
    here::vst2_entry(file)
}

/// The factory of a VST3 bundle, started as its system wants it. It stays loaded until the process ends.
pub fn vst3_factory(bundle: &Path) -> Result<*mut c_void> {
    here::vst3_factory(bundle)
}

/// Let the plug-ins' own main-thread work run. Some take a new state in only there, so call this after they were given
/// it and before they play, on the process's main thread.
pub fn turn_run_loop(seconds: f64) {
    here::turn_run_loop(seconds);
}

/// While one of these lives, this thread rounds numbers too small to matter (below 1e-38) to zero, as a DAW sets it
/// for its plug-ins. Many processors work such numbers out in a slow way of their own.
pub struct Flushing(Register);

impl Flushing {
    #[must_use]
    pub fn new() -> Flushing {
        let before = register();
        set_register(before | FLUSH);
        Flushing(before)
    }
}

impl Default for Flushing {
    fn default() -> Self {
        Self::new()
    }
}

impl Drop for Flushing {
    fn drop(&mut self) {
        set_register(self.0);
    }
}

#[cfg(target_arch = "x86_64")]
use x86::{FLUSH, Register, register, set_register};

#[cfg(target_arch = "x86_64")]
mod x86 {
    use std::arch::asm;

    pub type Register = u32;
    /// Results (bit 15) and inputs (bit 6), in MXCSR.
    pub const FLUSH: Register = 0x8040;

    pub fn register() -> Register {
        let mut found = 0;
        // SAFETY: writes the four bytes it is given, and nothing else.
        unsafe { asm!("stmxcsr [{}]", in(reg) &raw mut found, options(nostack, preserves_flags)) };
        found
    }

    pub fn set_register(to: Register) {
        // SAFETY: only bits that say how small numbers are treated differ from what was there.
        unsafe { asm!("ldmxcsr [{}]", in(reg) &raw const to, options(nostack, preserves_flags, readonly)) };
    }
}

#[cfg(target_arch = "aarch64")]
use arm::{FLUSH, Register, register, set_register};

#[cfg(target_arch = "aarch64")]
mod arm {
    use std::arch::asm;

    pub type Register = u64;
    /// FZ, in FPCR.
    pub const FLUSH: Register = 1 << 24;

    pub fn register() -> Register {
        let found;
        // SAFETY: reads a register of this thread.
        unsafe { asm!("mrs {}, fpcr", out(reg) found, options(nomem, nostack, preserves_flags)) };
        found
    }

    pub fn set_register(to: Register) {
        // SAFETY: only the bit that says how small numbers are treated differs from what was there.
        unsafe { asm!("msr fpcr, {}", in(reg) to, options(nostack, preserves_flags)) };
    }
}

#[cfg(test)]
mod tests {
    use super::Flushing;
    use std::hint::black_box;

    #[test]
    fn small_numbers_are_zero_only_while_it_lives() {
        let tiny = || black_box(1e-38f32) * black_box(0.01) != 0.0;
        assert!(tiny());
        {
            let _flushing = Flushing::new();
            assert!(!tiny());
        }
        assert!(tiny());
    }
}
