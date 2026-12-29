//! Memory that several processes see: a song's sound, and the board on which each copy of a plug-in writes where it is.

use std::ffi::CString;
use std::io::Error as Io;
use std::ptr;
use std::sync::atomic::{AtomicI64, Ordering};
use std::time::Duration;

use zpkt_base::{Error, Result};

use crate::compare::Piece;

/// Memory of its own that is mapped here.
struct Map {
    at: *mut u8,
    size: usize,
}

impl Map {
    /// `file`: which, or -1 for memory that only this process and its copies see.
    fn new(size: usize, file: i32) -> Result<Map> {
        let how = libc::MAP_SHARED | if file < 0 { libc::MAP_ANON } else { 0 };
        // SAFETY: a new mapping, wherever there is room.
        let at = unsafe { libc::mmap(ptr::null_mut(), size, libc::PROT_READ | libc::PROT_WRITE, how, file, 0) };
        if at == libc::MAP_FAILED {
            return Err(Error(format!("no memory for {size} bytes: {}", Io::last_os_error())));
        }
        Ok(Map { at: at.cast(), size })
    }
}

// SAFETY: it is only an address, good in every thread of this process. Who reads and writes there takes turns by the
// board (`Cells`) or by the answers of a plug-in's process.
unsafe impl Send for Map {}

impl Drop for Map {
    fn drop(&mut self) {
        // SAFETY: it was mapped by `new`, and who looked at it is gone (`Rows`).
        unsafe { libc::munmap(self.at.cast(), self.size) };
    }
}

/// A block of memory with a name, that other processes can open.
pub struct Block {
    pub name: String,
    map: Map,
    made_by: u32,
}

fn opened(name: &str, how: i32) -> Result<i32> {
    let path = CString::new(format!("/{name}")).map_err(|why| Error(why.to_string()))?;
    // SAFETY: a name that ends, and who may read and write it: this user.
    let file = unsafe { libc::shm_open(path.as_ptr(), how, 0o600 as libc::c_uint) };
    if file < 0 { Err(Error(format!("shared memory {name}: {}", Io::last_os_error()))) } else { Ok(file) }
}

pub fn unlink(name: &str) {
    if let Ok(path) = CString::new(format!("/{name}")) {
        // SAFETY: a name that ends. Where there is none any more, nothing happens.
        unsafe { libc::shm_unlink(path.as_ptr()) };
    }
}

impl Block {
    /// A new one. Whoever makes it unlinks it (`Drop`).
    pub fn new(name: String, size: usize) -> Result<Block> {
        let file = opened(&name, libc::O_CREAT | libc::O_EXCL | libc::O_RDWR)?;
        // SAFETY: the file is ours until it is closed here. The mapping stays.
        let map = unsafe {
            let long = libc::ftruncate(file, size as libc::off_t);
            let map = if long < 0 { Err(Error(Io::last_os_error().to_string())) } else { Map::new(size, file) };
            libc::close(file);
            map
        };
        if map.is_err() {
            unlink(&name);
        }
        Ok(Block { name, map: map?, made_by: std::process::id() })
    }

    /// One that another process made.
    pub fn open(name: &str, size: usize) -> Result<Block> {
        let file = opened(name, libc::O_RDWR)?;
        let map = Map::new(size, file);
        // SAFETY: the file is ours, and the mapping stays.
        unsafe { libc::close(file) };
        Ok(Block { name: name.to_owned(), map: map?, made_by: 0 })
    }

    /// The sound that begins with its sample `from`: two sides of `frames`, one after the other.
    pub fn rows(&self, from: usize, frames: usize) -> Rows {
        assert!(4 * (from + 2 * frames) <= self.map.size);
        // SAFETY: that is inside.
        Rows { at: unsafe { self.map.at.cast::<f32>().add(from) }, frames, apart: frames }
    }
}

impl Drop for Block {
    fn drop(&mut self) {
        if self.made_by == std::process::id() {
            unlink(&self.name);
        }
    }
}

/// Where a sound lies in shared memory: two sides of so many frames. It is only good for as long as its block is there,
/// and says nothing of who writes to it meanwhile: the board does that (`Cells`).
#[derive(Clone, Copy, Debug)]
pub struct Rows {
    at: *mut f32,
    frames: usize,
    /// The other side begins so many samples later.
    apart: usize,
}

impl Rows {
    pub const NONE: Rows = Rows { at: ptr::null_mut(), frames: 0, apart: 0 };

    /// A sound of this process's own: both sides, one after the other. It has to be there for as long as this is used.
    pub fn of(own: &mut [f32]) -> Rows {
        Rows { at: own.as_mut_ptr(), frames: own.len() / 2, apart: own.len() / 2 }
    }

    /// Frames `begin` to `end` of it, as a sound.
    pub fn window(self, begin: usize, end: usize) -> Rows {
        let end = end.min(self.frames);
        let begin = begin.min(end);
        Rows { at: self.from(begin)[0], frames: end - begin, apart: self.apart }
    }

    pub fn len(self) -> usize {
        self.frames
    }

    /// Where both sides begin, `pad` frames in.
    pub fn from(self, pad: usize) -> [*mut f32; 2] {
        // SAFETY: both are inside, or just at the end.
        unsafe { [self.at.add(pad), self.at.add(self.apart + pad)] }
    }

    /// Frames `begin` to `end`, as far as they go. Nobody may write there while this is looked at.
    pub fn part<'a>(self, begin: usize, end: usize) -> Piece<'a> {
        let end = end.min(self.frames);
        let begin = begin.min(end);
        if self.at.is_null() {
            return [&[], &[]];
        }
        // SAFETY: inside, and by the board's word no copy writes there now.
        self.from(begin).map(|side| unsafe { std::slice::from_raw_parts(side, end - begin) })
    }

    pub fn whole<'a>(self) -> Piece<'a> {
        self.part(0, self.frames)
    }

    /// The same to write to: nobody else may look at these frames.
    pub fn part_mut<'a>(self, begin: usize, end: usize) -> [&'a mut [f32]; 2] {
        let end = end.min(self.frames);
        let begin = begin.min(end);
        if self.at.is_null() {
            return [&mut [], &mut []];
        }
        // SAFETY: as above, and the two sides do not touch.
        self.from(begin).map(|side| unsafe { std::slice::from_raw_parts_mut(side, end - begin) })
    }

    /// Write a piece here, from frame `begin` on.
    pub fn put(self, begin: usize, what: Piece) {
        for (side, new) in self.part_mut(begin, begin + what[0].len()).into_iter().zip(what) {
            side.copy_from_slice(&new[..side.len()]);
        }
    }
}

/// Numbers that a process and its copies all see.
pub struct Cells(Map);

impl Cells {
    pub fn new(count: usize) -> Result<Cells> {
        Ok(Cells(Map::new(8 * count.max(1), -1)?))
    }

    fn all(&self) -> &[AtomicI64] {
        // SAFETY: that much is mapped, it starts as zeros, and all of it is only ever used as such numbers.
        unsafe { std::slice::from_raw_parts(self.0.at.cast(), self.0.size / 8) }
    }

    pub fn get(&self, k: usize) -> i64 {
        self.all()[k].load(Ordering::Acquire)
    }

    pub fn set(&self, k: usize, value: i64) {
        self.all()[k].store(value, Ordering::Release);
    }

    pub fn fill(&self, value: i64) {
        self.all().iter().for_each(|cell| cell.store(value, Ordering::Release));
    }

    /// Which of these cells are not zero, counted from `from`.
    pub fn marked(&self, from: usize, count: usize) -> Vec<usize> {
        (0..count).filter(|k| self.get(from + k) != 0).collect()
    }
}

/// Wakes who waits in another process: a pipe that both have since before one was copied from the other.
pub struct Bell {
    ends: [i32; 2],
}

impl Bell {
    pub fn new() -> Result<Bell> {
        let mut ends = [0; 2];
        // SAFETY: room for two numbers. Neither end ever waits by itself, nor goes on into another program.
        let made = unsafe {
            libc::pipe(ends.as_mut_ptr()) == 0
                && ends.iter().all(|end| {
                    libc::fcntl(*end, libc::F_SETFL, libc::O_NONBLOCK) == 0
                        && libc::fcntl(*end, libc::F_SETFD, libc::FD_CLOEXEC) == 0
                })
        };
        if made { Ok(Bell { ends }) } else { Err(Io::last_os_error().into()) }
    }

    pub fn ring(&self) {
        // SAFETY: one byte. A pipe that is full has rung.
        unsafe { libc::write(self.ends[1], [1u8].as_ptr().cast(), 1) };
    }

    /// Until it rings, or this long. Who waits looks at the board then: it may have rung for something else.
    pub fn wait(&self, long: Duration) {
        let mut asked = libc::pollfd { fd: self.ends[0], events: libc::POLLIN, revents: 0 };
        let mut heard = [0u8; 256];
        // SAFETY: one of them and room for so many bytes, there for the calls.
        unsafe {
            if libc::poll(&raw mut asked, 1, long.as_millis() as i32) > 0 {
                libc::read(self.ends[0], heard.as_mut_ptr().cast(), heard.len());
            }
        }
    }
}

impl Drop for Bell {
    fn drop(&mut self) {
        // SAFETY: both are ours.
        self.ends.iter().for_each(|end| unsafe {
            libc::close(*end);
        });
    }
}
