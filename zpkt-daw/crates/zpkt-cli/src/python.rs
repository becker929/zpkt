//! The Python beside this program, for what is not in Rust. Nothing else starts it.

use std::ffi::OsStr;
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::Command;

/// The folder this program is in: the `bin` of the environment whose Python has zpkt.
pub fn beside() -> Option<PathBuf> {
    let me = std::env::current_exe().ok()?.canonicalize().ok()?;
    Some(me.parent()?.to_path_buf())
}

fn off() -> bool {
    std::env::var("ZPKT_PYTHON").is_ok_and(|said| said.to_lowercase() == "off")
}

/// Is there a Python beside this program that may be started?
pub fn there() -> bool {
    !off() && beside().is_some_and(|bin| bin.join("python").exists())
}

/// Python takes the place of this process. Answers only where it cannot: the code to end with.
pub fn run(args: impl IntoIterator<Item = impl AsRef<OsStr>>) -> i32 {
    if off() {
        eprintln!("zpkt: this is still done in Python, which ZPKT_PYTHON=off keeps from starting");
        return 1;
    }
    let python = beside().map_or_else(|| PathBuf::from("python3"), |bin| bin.join("python"));
    // -P: a file of the folder it is started in is never taken for a module.
    let failed = Command::new(&python).args(["-P", "-m", "zpkt.cli"]).args(args).exec();
    eprintln!("zpkt: {} does not start: {failed}", python.display());
    1
}
