//! macOS: plug-ins are bundles. They are loaded as a `CFBundle`, so that each finds its own resources.

use std::ffi::{CStr, c_char, c_void};
use std::os::unix::ffi::OsStrExt;
use std::path::Path;

use super::VST2_ENTRIES;
use zpkt_base::{Error, Result};

use crate::model::no;

const UTF8: u32 = 0x0800_0100;
type Ref = *const c_void;

#[link(name = "CoreFoundation", kind = "framework")]
unsafe extern "C" {
    static kCFRunLoopDefaultMode: Ref;
    fn CFURLCreateFromFileSystemRepresentation(of: Ref, path: *const u8, length: isize, is_folder: u8) -> Ref;
    fn CFBundleCreate(of: Ref, url: Ref) -> Ref;
    fn CFBundleLoadExecutable(bundle: Ref) -> u8;
    fn CFBundleGetFunctionPointerForName(bundle: Ref, name: Ref) -> Ref;
    fn CFStringCreateWithCString(of: Ref, text: *const c_char, encoding: u32) -> Ref;
    fn CFRunLoopRunInMode(mode: Ref, seconds: f64, return_after_one: u8) -> i32;
}

fn bundle(file: &Path) -> Result<Ref> {
    let raw = file.as_os_str().as_bytes();
    // SAFETY: the path is there for the call. A plug-in's own code runs as it is loaded.
    unsafe {
        let url = CFURLCreateFromFileSystemRepresentation(std::ptr::null(), raw.as_ptr(), raw.len() as isize, 1);
        let found = if url.is_null() { url } else { CFBundleCreate(std::ptr::null(), url) };
        if found.is_null() || CFBundleLoadExecutable(found) == 0 {
            return no(format!("{} did not load (missing, or not built for this processor)", file.display()));
        }
        Ok(found)
    }
}

fn symbol(bundle: Ref, name: &CStr) -> Option<Ref> {
    // SAFETY: the bundle stays loaded, and the name is a text that ends.
    let found = unsafe {
        let name = CFStringCreateWithCString(std::ptr::null(), name.as_ptr(), UTF8);
        CFBundleGetFunctionPointerForName(bundle, name)
    };
    (!found.is_null()).then_some(found)
}

pub fn vst2_entry(file: &Path) -> Result<*const c_void> {
    let bundle = bundle(file)?;
    let found = VST2_ENTRIES.iter().find_map(|name| symbol(bundle, name));
    found.ok_or_else(|| Error(format!("{} has no VST2 entry point", file.display())))
}

pub fn vst3_factory(file: &Path) -> Result<*mut c_void> {
    let bundle = bundle(file)?;
    if let Some(entry) = symbol(bundle, c"bundleEntry") {
        // SAFETY: by the interface it takes the bundle and answers whether it could start.
        let entry: extern "C" fn(Ref) -> bool = unsafe { std::mem::transmute(entry) };
        if !entry(bundle) {
            return no(format!("{} refused to start (bundleEntry)", file.display()));
        }
    }
    let Some(get) = symbol(bundle, c"GetPluginFactory") else {
        return no(format!("{} has no VST3 factory", file.display()));
    };
    // SAFETY: by the interface it takes nothing and answers the factory.
    let get: extern "C" fn() -> *mut c_void = unsafe { std::mem::transmute(get) };
    let factory = get();
    if factory.is_null() { no(format!("{} gave no VST3 factory", file.display())) } else { Ok(factory) }
}

pub fn turn_run_loop(seconds: f64) {
    for _ in 0..((seconds / 0.05).round() as usize).max(1) {
        // SAFETY: the mode is the system's own.
        unsafe { CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.05, 0) };
    }
}
