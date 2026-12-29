//! The objects that a VST3 plug-in is handed: each starts with a table of our functions, as the interface wants it.

use std::cell::UnsafeCell;
use std::ffi::c_void;
use std::ptr;

pub const OK: i32 = 0;
pub const NO_INTERFACE: i32 = -1;

pub type Iid = [u8; 16];

pub const fn iid(of: u128) -> Iid {
    of.to_be_bytes()
}

pub const UNKNOWN: Iid = iid(0x00000000_0000_0000_C000_000000000046);
pub const COMPONENT: Iid = iid(0xE831FF31_F2D5_4301_928E_BBEE25697802);
pub const PROCESSOR: Iid = iid(0x42043F99_B7DA_453C_A569_E79D9AAEC33D);
pub const CONTROLLER: Iid = iid(0xDCD7BBE3_7742_448D_A874_AACC979C759E);
const STREAM: Iid = iid(0xC3BF6EA2_3099_4752_9B6B_F9901EE33E9B);
const EVENTS: Iid = iid(0x3A2C4214_3463_49FE_B2C4_F397B9695A44);
const HOST: Iid = iid(0x58E595CC_DB2D_4969_8B6A_AF8C36A664E5);
const CHANGES: Iid = iid(0xA4779663_0BB6_4A56_B443_84A8466FEB9D);
const QUEUE: Iid = iid(0x01263A18_ED07_4F6F_98C9_D3564686F9BA);

type This = *mut c_void;
type Method = *const c_void;

/// The method of a plug-in's object at this place of its table.
///
/// # Safety
/// `of` has to be an object of the plug-in's whose table is that long.
pub unsafe fn method(of: This, place: usize) -> Method {
    // SAFETY: an object starts with the address of its table.
    unsafe { *(*of.cast::<*const Method>()).add(place) }
}

/// Call a method of a plug-in's object: `call!(object, place, (what it takes) -> what it answers, what it is given)`.
macro_rules! call {
    ($of:expr, $place:expr, ($($takes:ty),*) -> $gives:ty $(, $given:expr)*) => {{
        let of: *mut std::ffi::c_void = $of;
        let made: unsafe extern "C" fn(*mut std::ffi::c_void $(, $takes)*) -> $gives =
            unsafe { std::mem::transmute($crate::com::method(of, $place)) };
        unsafe { made(of $(, $given)*) }
    }};
}
pub(crate) use call;

/// An object of ours. The plug-in never owns it: counting who uses it says 1 each time.
#[repr(C)]
struct Object<T> {
    table: *const Method,
    knows: Iid,
    body: UnsafeCell<T>,
}

/// Where such an object is. It stays there until this is dropped.
pub struct Held<T> {
    at: *mut Object<T>,
    table: *mut [Method],
}

impl<T> Held<T> {
    fn new(knows: Iid, methods: &[Method], body: T) -> Held<T> {
        let mut table: Vec<Method> = vec![query as Method, count as Method, count as Method];
        table.extend(methods);
        let table = Box::into_raw(table.into_boxed_slice());
        let made = Object { table: table.cast::<Method>().cast_const(), knows, body: UnsafeCell::new(body) };
        Held { at: Box::into_raw(Box::new(made)), table }
    }

    /// As the plug-in is given it.
    pub fn at(&self) -> This {
        self.at.cast()
    }

    /// What it holds. Not while the plug-in runs, which reads it.
    pub fn body(&mut self) -> &mut T {
        // SAFETY: it lives as long as this, and nobody else looks at it now.
        unsafe { &mut *(*self.at).body.get() }
    }
}

impl<T> Drop for Held<T> {
    fn drop(&mut self) {
        // SAFETY: both were made by `new`, and the plug-in is gone or done with it.
        unsafe {
            drop(Box::from_raw(self.at));
            drop(Box::from_raw(self.table));
        }
    }
}

/// SAFETY: `this` has to be an `Object<T>` of ours that nobody else reads meanwhile.
unsafe fn body<'a, T>(this: This) -> &'a mut T {
    unsafe { &mut *(*this.cast::<Object<T>>()).body.get() }
}

/// SAFETY for this and all that follow: the plug-in calls them by the interface, on objects of ours.
unsafe extern "C" fn query(this: This, wants: *const Iid, out: *mut This) -> i32 {
    unsafe {
        let known = !wants.is_null() && {
            let wants = ptr::read_unaligned(wants);
            wants == UNKNOWN || wants == (*this.cast::<Object<()>>()).knows
        };
        if !out.is_null() {
            *out = if known { this } else { ptr::null_mut() };
        }
        if known { OK } else { NO_INTERFACE }
    }
}

extern "C" fn count(_this: This) -> u32 {
    1
}

/// A stream over bytes in memory: how a plug-in reads the state it is given and writes the state it has.
#[derive(Default)]
pub struct Stream {
    pub data: Vec<u8>,
    at: usize,
}

pub fn stream(data: Vec<u8>) -> Held<Stream> {
    unsafe extern "C" fn read(this: This, into: *mut u8, count: i32, done: *mut i32) -> i32 {
        unsafe {
            let stream = body::<Stream>(this);
            let n = (count.max(0) as usize).min(stream.data.len() - stream.at);
            if n > 0 {
                ptr::copy_nonoverlapping(stream.data[stream.at..].as_ptr(), into, n);
            }
            stream.at += n;
            if !done.is_null() {
                *done = n as i32;
            }
        }
        OK
    }
    unsafe extern "C" fn write(this: This, from: *const u8, count: i32, done: *mut i32) -> i32 {
        unsafe {
            let stream = body::<Stream>(this);
            let n = count.max(0) as usize;
            if n > 0 {
                let end = (stream.at + n).min(stream.data.len());
                stream.data.splice(stream.at..end, std::slice::from_raw_parts(from, n).iter().copied());
            }
            stream.at += n;
            if !done.is_null() {
                *done = n as i32;
            }
        }
        OK
    }
    unsafe extern "C" fn seek(this: This, to: i64, mode: i32, found: *mut i64) -> i32 {
        unsafe {
            let stream = body::<Stream>(this);
            let long = stream.data.len() as i64;
            let to = match mode {
                0 => to,
                1 => stream.at as i64 + to,
                _ => long + to,
            };
            stream.at = to.clamp(0, long) as usize;
            if !found.is_null() {
                *found = stream.at as i64;
            }
        }
        OK
    }
    unsafe extern "C" fn tell(this: This, found: *mut i64) -> i32 {
        unsafe {
            if !found.is_null() {
                *found = body::<Stream>(this).at as i64;
            }
        }
        OK
    }
    let methods = [read as Method, write as Method, seek as Method, tell as Method];
    Held::new(STREAM, &methods, Stream { data, at: 0 })
}

/// A note that begins or ends.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct NoteEvent {
    pub bus: i32,
    pub offset: i32,
    pub beat: f64,
    pub flags: u16,
    /// 0: a note begins, 1: it ends.
    pub kind: u16,
    pub body: NoteBody,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub union NoteBody {
    pub on: NoteOn,
    pub off: NoteOff,
    /// Other kinds of event have so much in them.
    pub room: [*const c_void; 3],
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct NoteOn {
    pub channel: i16,
    pub pitch: i16,
    pub tuning: f32,
    pub velocity: f32,
    pub length: i32,
    pub id: i32,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct NoteOff {
    pub channel: i16,
    pub pitch: i16,
    pub velocity: f32,
    pub id: i32,
    pub tuning: f32,
}

/// The notes of one block.
pub fn events() -> Held<Vec<NoteEvent>> {
    unsafe extern "C" fn many(this: This) -> i32 {
        unsafe { body::<Vec<NoteEvent>>(this) }.len() as i32
    }
    unsafe extern "C" fn get(this: This, index: i32, out: *mut NoteEvent) -> i32 {
        unsafe {
            let Some(event) = usize::try_from(index).ok().and_then(|k| body::<Vec<NoteEvent>>(this).get(k)) else {
                return 1;
            };
            *out = *event;
        }
        OK
    }
    extern "C" fn add(_this: This, _event: *const NoteEvent) -> i32 {
        OK
    }
    Held::new(EVENTS, &[many as Method, get as Method, add as Method], Vec::new())
}

/// One parameter's new values in a block: where in the block, and the value from 0 to 1.
#[derive(Default)]
struct Queue {
    param: u32,
    points: Vec<(i32, f64)>,
}

fn queue() -> Held<Queue> {
    unsafe extern "C" fn param(this: This) -> u32 {
        unsafe { body::<Queue>(this) }.param
    }
    unsafe extern "C" fn many(this: This) -> i32 {
        unsafe { body::<Queue>(this) }.points.len() as i32
    }
    unsafe extern "C" fn point(this: This, index: i32, offset: *mut i32, value: *mut f64) -> i32 {
        unsafe {
            let Some(point) = usize::try_from(index).ok().and_then(|k| body::<Queue>(this).points.get(k)) else {
                return 1;
            };
            (*offset, *value) = *point;
        }
        OK
    }
    extern "C" fn add(_this: This, _offset: i32, _value: f64, _index: *mut i32) -> i32 {
        1
    }
    Held::new(QUEUE, &[param as Method, many as Method, point as Method, add as Method], Queue::default())
}

/// The parameters that change in one block, a queue each. The queues are kept and filled again block by block.
#[derive(Default)]
pub struct Changes {
    queues: Vec<Held<Queue>>,
    used: usize,
}

pub fn changes() -> Held<Changes> {
    unsafe extern "C" fn many(this: This) -> i32 {
        unsafe { body::<Changes>(this) }.used as i32
    }
    unsafe extern "C" fn get(this: This, index: i32) -> This {
        let held = unsafe { body::<Changes>(this) };
        let there = usize::try_from(index).ok().filter(|k| *k < held.used);
        there.map_or(ptr::null_mut(), |k| held.queues[k].at())
    }
    extern "C" fn add(_this: This, _id: *const u32, _index: *mut i32) -> This {
        ptr::null_mut()
    }
    Held::new(CHANGES, &[many as Method, get as Method, add as Method], Changes::default())
}

impl Changes {
    pub fn clear(&mut self) {
        self.used = 0;
    }

    pub fn is_empty(&self) -> bool {
        self.used == 0
    }

    pub fn add(&mut self, param: u32, offset: i32, value: f64) {
        let known = (0..self.used).find(|k| self.queues[*k].body().param == param);
        let k = known.unwrap_or_else(|| {
            if self.used == self.queues.len() {
                self.queues.push(queue());
            }
            let fresh = self.queues[self.used].body();
            fresh.param = param;
            fresh.points.clear();
            self.used += 1;
            self.used - 1
        });
        self.queues[k].body().points.push((offset, value));
    }
}

/// What the plug-in is told about its host: a name, and that it makes no objects for it.
pub fn host() -> Held<()> {
    unsafe extern "C" fn name(_this: This, out: *mut u16) -> i32 {
        for (i, ch) in "zpkt\0".encode_utf16().enumerate() {
            unsafe { *out.add(i) = ch };
        }
        OK
    }
    unsafe extern "C" fn create(_this: This, _cid: *const Iid, _iid: *const Iid, out: *mut This) -> i32 {
        if !out.is_null() {
            unsafe { *out = ptr::null_mut() };
        }
        NO_INTERFACE
    }
    Held::new(HOST, &[name as Method, create as Method], ())
}
