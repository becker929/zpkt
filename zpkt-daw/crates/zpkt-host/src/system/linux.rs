//! Linux: plug-ins are shared libraries. Tests and timings run there.

use std::ffi::{CStr, CString, c_void};
use std::os::unix::ffi::OsStrExt;
use std::path::Path;
use std::time::Duration;

use super::VST2_ENTRIES;
use zpkt_base::{Error, Result};

use crate::model::no;

fn library(file: &Path) -> Result<*mut c_void> {
    let name = CString::new(file.as_os_str().as_bytes()).map_err(|why| Error(why.to_string()))?;
    // SAFETY: a plug-in's own code runs as it is loaded. That is what a host is for.
    let found = unsafe { libc::dlopen(name.as_ptr(), libc::RTLD_NOW) };
    if found.is_null() {
        // SAFETY: after a failure it answers a text, or null.
        let why = unsafe { libc::dlerror() };
        let why = if why.is_null() { "".into() } else { unsafe { CStr::from_ptr(why) }.to_string_lossy() };
        return no(format!("{} did not load ({why})", file.display()));
    }
    Ok(found)
}

fn symbol(library: *mut c_void, name: &CStr) -> Option<*const c_void> {
    // SAFETY: the library stays loaded.
    let found = unsafe { libc::dlsym(library, name.as_ptr()) };
    (!found.is_null()).then_some(found.cast_const())
}

pub fn vst2_entry(file: &Path) -> Result<*const c_void> {
    let library = library(file)?;
    let found = VST2_ENTRIES.iter().find_map(|name| symbol(library, name));
    found.ok_or_else(|| Error(format!("{} has no VST2 entry point", file.display())))
}

pub fn vst3_factory(bundle: &Path) -> Result<*mut c_void> {
    let stem = bundle.file_stem().unwrap_or_default().to_string_lossy();
    let folder = format!("{}-linux", std::env::consts::ARCH);
    let library = library(&bundle.join("Contents").join(folder).join(format!("{stem}.so")))?;
    if let Some(entry) = symbol(library, c"ModuleEntry") {
        // SAFETY: by the interface it takes the library's handle and answers whether it could start.
        let entry: extern "C" fn(*mut c_void) -> bool = unsafe { std::mem::transmute(entry) };
        if !entry(library) {
            return no(format!("{} refused to start (ModuleEntry)", bundle.display()));
        }
    }
    let Some(get) = symbol(library, c"GetPluginFactory") else {
        return no(format!("{} has no VST3 factory", bundle.display()));
    };
    // SAFETY: by the interface it takes nothing and answers the factory.
    let get: extern "C" fn() -> *mut c_void = unsafe { std::mem::transmute(get) };
    let factory = get();
    if factory.is_null() { no(format!("{} gave no VST3 factory", bundle.display())) } else { Ok(factory) }
}

/// There is no main run loop here.
pub fn turn_run_loop(seconds: f64) {
    std::thread::sleep(Duration::from_secs_f64(seconds));
}
