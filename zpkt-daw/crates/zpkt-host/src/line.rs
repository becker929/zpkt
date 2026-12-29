//! The line between a plug-in's process and who asks it: a pair of sockets. The process has its end as its standard
//! input.
//!
//! A message is the length of a JSON text (4 bytes, the lowest first), the text, and then what it says of sound:
//! `"sound": N` for a number of frames of two sides, one after the other, in single precision.

use std::io::{ErrorKind, Read, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::OnceLock;
use std::time::Duration;

use zpkt_base::json::{Value, json};
use zpkt_base::{Error, Result};

use crate::model::Sound;

/// Room for this many bytes on their way: two seconds of sound and more. A Mac gives 8 KB unless asked, and then the two
/// ends wake each other for every 8 KB.
static ROOM: libc::c_int = 1 << 20;

#[cfg(target_endian = "big")]
compile_error!("the sound on the line has the lowest byte first");

/// A sound's samples as they are on the line.
fn raw(side: &[f32]) -> &[u8] {
    // SAFETY: the same memory. Every byte of it is a number.
    unsafe { std::slice::from_raw_parts(side.as_ptr().cast(), size_of_val(side)) }
}

fn raw_mut(side: &mut [f32]) -> &mut [u8] {
    // SAFETY: as above, and any four bytes are a sample.
    unsafe { std::slice::from_raw_parts_mut(side.as_mut_ptr().cast(), size_of_val(side)) }
}

/// Who waits for a message sees at least this often whether it is still wanted.
const LOOK_UP: Duration = Duration::from_millis(250);

/// One end of the line.
pub struct Line(UnixStream);

/// Why nothing came.
#[derive(Debug, PartialEq, Eq)]
pub enum Silent {
    /// The other end is gone.
    Over,
    /// A signal came meanwhile.
    Woken,
}

impl Line {
    pub fn say(&mut self, mut what: Value, sound: Option<&Sound>) -> std::io::Result<()> {
        if let (Some(sound), Some(row)) = (sound, what.as_object_mut()) {
            row.insert("sound".into(), sound[0].len().into());
        }
        let text = serde_json::to_vec(&what)?;
        let mut all = Vec::with_capacity(4 + text.len());
        all.extend((text.len() as u32).to_le_bytes());
        all.extend(text);
        self.0.write_all(&all)?;
        sound.into_iter().flatten().try_for_each(|side| self.0.write_all(raw(side)))
    }

    /// The next message. `woken`: did a signal come that ends the wait?
    pub fn hear(&mut self, woken: impl Fn() -> bool) -> std::result::Result<(Value, Option<Sound>), Silent> {
        let long = self.read(4, &woken)?;
        let text = self.read(u32::from_le_bytes(long.try_into().unwrap_or_default()) as usize, &woken)?;
        let what: Value = serde_json::from_slice(&text).map_err(|_| Silent::Over)?;
        let Some(frames) = what["sound"].as_u64() else { return Ok((what, None)) };
        let mut side = || -> std::result::Result<Vec<f32>, Silent> {
            let mut side = vec![0f32; frames as usize];
            self.fill(raw_mut(&mut side), &woken)?;
            Ok(side)
        };
        let sound = [side()?, side()?];
        Ok((what, Some(sound)))
    }

    fn read(&mut self, count: usize, woken: &impl Fn() -> bool) -> std::result::Result<Vec<u8>, Silent> {
        let mut all = vec![0; count];
        self.fill(&mut all, woken)?;
        Ok(all)
    }

    fn fill(&mut self, all: &mut [u8], woken: &impl Fn() -> bool) -> std::result::Result<(), Silent> {
        let mut at = 0;
        while at < all.len() {
            // A signal may come just before a read, which would then never end. So it looks up now and then.
            if woken() {
                return Err(Silent::Woken);
            }
            if !self.waits(LOOK_UP) {
                continue;
            }
            match self.0.read(&mut all[at..]) {
                Ok(0) => return Err(Silent::Over),
                Ok(n) => at += n,
                Err(why) if why.kind() == ErrorKind::Interrupted => {}
                Err(_) => return Err(Silent::Over),
            }
        }
        Ok(())
    }

    /// Is there something to hear (or is the line over) within this time?
    pub fn waits(&self, long: Duration) -> bool {
        let mut asked = libc::pollfd { fd: self.0.as_raw_fd(), events: libc::POLLIN, revents: 0 };
        // SAFETY: one of them, and it is there for the call.
        unsafe { libc::poll(&raw mut asked, 1, long.as_millis() as i32) > 0 }
    }

    /// The end that this process was started with. Its standard input is nothing from then on.
    pub fn of_this_process() -> Result<Line> {
        // SAFETY: both numbers are this process's own files, and nobody reads the first one as input.
        unsafe {
            let line = libc::fcntl(0, libc::F_DUPFD_CLOEXEC, 3);
            let nothing = libc::open(c"/dev/null".as_ptr(), libc::O_RDONLY);
            if line < 0 || nothing < 0 || libc::dup2(nothing, 0) < 0 {
                return Err(std::io::Error::last_os_error().into());
            }
            libc::close(nothing);
            Ok(Line(OwnedFd::from_raw_fd(line).into()))
        }
    }

    /// Nothing more is said or heard here: the other end takes note of that.
    pub fn over(&mut self) {
        let _ = self.0.shutdown(std::net::Shutdown::Both);
    }

    /// The number of its file, for a copy of the process to let go of: then the line ends when the process does.
    pub fn end(&self) -> i32 {
        self.0.as_raw_fd()
    }
}

/// The program that is a plug-in's process, and what it is told first.
static PROGRAM: OnceLock<(PathBuf, Vec<String>)> = OnceLock::new();

/// Say which program that is. Without this it is the one that runs here.
pub fn use_program(file: PathBuf, args: Vec<String>) {
    let _ = PROGRAM.set((file, args));
}

/// Start a process, `how` being `--seat` or `--chain`, and answer its end of the line.
pub fn start(how: &str) -> Result<(Child, Line)> {
    let (ours, theirs) = UnixStream::pair()?;
    for end in [&ours, &theirs] {
        for what in [libc::SO_SNDBUF, libc::SO_RCVBUF] {
            // SAFETY: a number of that size. Where it is refused, the line is only slower.
            unsafe {
                let room = (&raw const ROOM).cast();
                libc::setsockopt(end.as_raw_fd(), libc::SOL_SOCKET, what, room, size_of_val(&ROOM) as libc::socklen_t);
            }
        }
    }
    let itself = std::env::current_exe()?;
    let (file, args) = PROGRAM.get().map_or((&itself, [].as_slice()), |(file, args)| (file, args.as_slice()));
    let started = Command::new(file).args(args).arg(how).stdin(Stdio::from(OwnedFd::from(theirs))).spawn();
    let child = started.map_err(|why| Error(format!("{} does not start: {why}", file.display())))?;
    Ok((child, Line(ours)))
}

pub fn done(what: impl Into<Value>) -> Value {
    json!({"done": what.into()})
}

pub fn failed(why: impl Into<String>) -> Value {
    json!({"failed": why.into()})
}
