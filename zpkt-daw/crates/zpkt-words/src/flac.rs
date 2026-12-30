//! A small FLAC writer: 16 bits a sample, the plain predictors, and nothing to choose. A page plays such a file on a phone,
//! and it is a third to a half smaller than the WAV. What it packs comes out again to the bit.
//!
//! Its heads say all that libFLAC's say. The format allows a file to leave out how large its frames are, and a frame to leave out
//! its rate. Apple's decoder, the one of every iPhone, read no sample from such a file and called that a success (December 29,
//! 2026). `afconvert -f WAVE -d LEI16 IN.flac OUT.wav` on a Mac shows whether it reads one.

const BLOCK: usize = 4096;

/// The page gets a WAV instead, of three times the size: for a decoder that reads no FLAC of this file.
const PLAIN: bool = false;
/// It is part of a sound's address on the page, since a phone keeps what it got there for a day. So raise a number here whenever
/// the bytes change that come out of the same samples.
pub const MARK: &str = if PLAIN { "wav 1" } else { "flac 2" };

/// The sound for a page, whichever way.
pub fn sent(sides: &[Vec<i16>], rate: u32) -> Vec<u8> {
    if PLAIN { plain(sides, rate) } else { packed(sides, rate) }
}

/// Bits, the highest first.
#[derive(Default)]
struct Bits {
    out: Vec<u8>,
    held: u64,
    count: u32,
}

impl Bits {
    /// The `count` lowest bits of a value, 32 at most.
    fn put(&mut self, value: u64, count: u32) {
        self.held = self.held << count | (value & ((1 << count) - 1));
        self.count += count;
        while self.count >= 8 {
            self.count -= 8;
            self.out.push((self.held >> self.count) as u8);
        }
    }

    fn signed(&mut self, value: i32, count: u32) {
        self.put(value as i64 as u64, count);
    }

    fn zeros(&mut self, mut count: u32) {
        while count > 0 {
            let some = count.min(32);
            self.put(0, some);
            count -= some;
        }
    }

    fn end(&mut self) {
        let rest = (8 - self.count % 8) % 8;
        self.put(0, rest);
    }
}

/// `sides`: left and right, or up to eight of the same length.
pub fn packed(sides: &[Vec<i16>], rate: u32) -> Vec<u8> {
    let frames = sides.first().map_or(0, Vec::len);
    let blocks = (0..frames).step_by(BLOCK).enumerate().map(|(n, begin)| {
        let end = frames.min(begin + BLOCK);
        let block = sides.iter().map(|side| side[begin..end].iter().map(|x| i32::from(*x)).collect()).collect();
        frame(n as u64, block, rate)
    });
    let blocks: Vec<Vec<u8>> = blocks.collect();
    let mut bits = Bits { out: b"fLaC".to_vec(), ..Bits::default() };
    bits.put(0x80, 8); // the only block of its kind before the sound
    bits.put(34, 24);
    bits.put(BLOCK as u64, 16);
    bits.put(BLOCK as u64, 16);
    bits.put(blocks.iter().map(Vec::len).min().unwrap_or(0) as u64, 24);
    bits.put(blocks.iter().map(Vec::len).max().unwrap_or(0) as u64, 24);
    bits.put(rate.into(), 20);
    bits.put(sides.len() as u64 - 1, 3);
    bits.put(15, 5);
    bits.put((frames as u64) >> 32, 4);
    bits.put(frames as u64 & 0xffff_ffff, 32);
    bits.zeros(128); // no sum of all samples
    let mut out = bits.out;
    blocks.iter().for_each(|block| out.extend(block));
    out
}

/// The same samples as a WAV, for whoever can't read the other.
pub fn plain(sides: &[Vec<i16>], rate: u32) -> Vec<u8> {
    let (channels, frames) = (sides.len() as u32, sides.first().map_or(0, Vec::len));
    let data = channels * frames as u32 * 2;
    let mut wav = Vec::with_capacity(44 + data as usize);
    wav.extend(b"RIFF");
    wav.extend((36 + data).to_le_bytes());
    wav.extend(b"WAVEfmt ");
    for word in [16, 1 | (channels << 16), rate, rate * channels * 2, (channels * 2) | (16 << 16)] {
        wav.extend(word.to_le_bytes());
    }
    wav.extend(b"data");
    wav.extend(data.to_le_bytes());
    for frame in 0..frames {
        sides.iter().for_each(|side| wav.extend(side[frame].to_le_bytes()));
    }
    wav
}

/// Written here before December 30, 2026: how large its frames are is not said.
pub fn is_silent_to_apple(sound: &[u8]) -> bool {
    sound.starts_with(b"fLaC") && sound.get(12..18).is_some_and(|sizes| sizes.iter().all(|byte| *byte == 0))
}

/// What a browser is told that these bytes are.
pub fn kind(sound: &[u8]) -> &'static str {
    if sound.starts_with(b"RIFF") { "audio/wav" } else { "audio/flac" }
}

/// How a frame's head names a rate (RFC 9639, 9.1.2). 0: it is the one of the file.
fn named(rate: u32) -> u64 {
    let known = [88_200, 176_400, 192_000, 8_000, 16_000, 22_050, 24_000, 32_000, 44_100, 48_000, 96_000];
    (1..).zip(known).find(|(_, one)| *one == rate).map_or(0, |(code, _)| code)
}

fn frame(n: u64, mut block: Vec<Vec<i32>>, rate: u32) -> Vec<u8> {
    let long = block[0].len();
    let mut kind = block.len() as u64 - 1;
    let mut plans: Vec<(Plan, u32)> = block.iter().map(|side| (Plan::of(side, 16), 16)).collect();
    if let [left, right] = block.as_slice() {
        // the middle and the difference, where that is shorter
        let middle: Vec<i32> = left.iter().zip(right).map(|(l, r)| (l + r) >> 1).collect();
        let apart: Vec<i32> = left.iter().zip(right).map(|(l, r)| l - r).collect();
        let other = vec![(Plan::of(&middle, 16), 16), (Plan::of(&apart, 17), 17)];
        let size = |plans: &[(Plan, u32)]| plans.iter().map(|(plan, _)| plan.bits).sum::<u64>();
        if size(&other) < size(&plans) {
            (kind, plans, block) = (10, other, vec![middle, apart]);
        }
    }
    let mut bits = Bits::default();
    bits.put(0xfff8, 16);
    bits.put(if long == BLOCK { 0b1100 } else { 0b0111 }, 4); // 4096, or it stands at the end of this head
    bits.put(named(rate), 4);
    bits.put(kind, 4);
    bits.put(0b1000, 4); // 16 bits
    counted(&mut bits, n);
    if long != BLOCK {
        bits.put(long as u64 - 1, 16);
    }
    let sum = check(&bits.out, 8, 0x07) as u64;
    bits.put(sum, 8);
    for (side, (plan, wide)) in block.iter().zip(&plans) {
        plan.write(&mut bits, side, *wide);
    }
    bits.end();
    let sum = check(&bits.out, 16, 0x8005) as u64;
    bits.put(sum, 16);
    bits.out
}

/// A number as UTF-8 writes a letter.
fn counted(bits: &mut Bits, n: u64) {
    if n < 0x80 {
        return bits.put(n, 8);
    }
    let more = (1..6).find(|more| n < 1 << (6 * more + 6 - more)).unwrap_or(6); // bytes behind the first
    let first = (0xff << (7 - more)) & 0xff;
    bits.put(first | n >> (6 * more), 8);
    for k in (0..more).rev() {
        bits.put(0x80 | (n >> (6 * k)) & 0x3f, 8);
    }
}

/// A sum that tells whether the bytes came through.
fn check(bytes: &[u8], wide: u32, with: u32) -> u32 {
    let (top, all) = (1 << (wide - 1), (1u32 << wide) - 1);
    bytes.iter().fold(0, |sum, byte| {
        (0..8).fold(sum ^ u32::from(*byte) << (wide - 8), |sum, _| {
            (if sum & top != 0 { sum << 1 ^ with } else { sum << 1 }) & all
        })
    })
}

/// How a side of a block is written: how many samples each one is told from, and what is left over.
struct Plan {
    order: usize,
    left: Vec<i32>,
    parts: u32,
    rice: Vec<u32>,
    bits: u64,
}

fn folded(x: i32) -> u64 {
    ((i64::from(x) << 1) ^ (i64::from(x) >> 63)) as u64
}

impl Plan {
    fn of(side: &[i32], wide: u32) -> Plan {
        let mut left = side.to_vec();
        let (mut best, mut least) = ((0, left.clone()), u64::MAX);
        for order in 0..=4.min(side.len() - 1) {
            if order > 0 {
                for k in (order..left.len()).rev() {
                    left[k] -= left[k - 1]; // the difference of the differences
                }
            }
            let size: u64 = left[4.min(side.len() - 1)..].iter().map(|x| x.unsigned_abs() as u64).sum();
            if size < least {
                (best, least) = ((order, left.clone()), size);
            }
        }
        let (order, left) = best;
        let mut plan = Plan { order, left, parts: 0, rice: vec![], bits: u64::MAX };
        for parts in (0..=4).filter(|p| side.len().is_multiple_of(1 << p) && side.len() >> p > order) {
            let long = side.len() >> parts;
            let (mut rice, mut bits) = (vec![], (order as u64) * u64::from(wide) + 14);
            for k in 0..1 << parts {
                let part = &plan.left[if k == 0 { order } else { k * long }..(k + 1) * long];
                let cost = |rice: u32| part.iter().map(|x| (folded(*x) >> rice) + 1 + u64::from(rice)).sum::<u64>();
                let (one, cost) =
                    (0..15).map(|rice| (rice, cost(rice))).min_by_key(|(_, cost)| *cost).unwrap_or((0, 0));
                rice.push(one);
                bits += cost + 4;
            }
            if bits < plan.bits {
                (plan.parts, plan.rice, plan.bits) = (parts, rice, bits);
            }
        }
        plan
    }

    fn write(&self, bits: &mut Bits, side: &[i32], wide: u32) {
        bits.put(0b001000 << 1 | (self.order as u64) << 1, 8);
        for x in &side[..self.order] {
            bits.signed(*x, wide);
        }
        bits.put(0, 2);
        bits.put(self.parts.into(), 4);
        let long = side.len() >> self.parts;
        for (k, rice) in self.rice.iter().enumerate() {
            bits.put((*rice).into(), 4);
            for x in &self.left[if k == 0 { self.order } else { k * long }..(k + 1) * long] {
                let x = folded(*x);
                bits.zeros((x >> rice) as u32);
                bits.put(1, 1);
                bits.put(x, *rice);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tone(frames: usize) -> Vec<Vec<i16>> {
        let side = |by: f64| (0..frames).map(|n| ((n as f64 * by).sin() * 9000.0) as i16).collect();
        vec![side(0.05), side(0.051)]
    }

    /// What Apple's decoder goes by, as libFLAC writes it.
    #[test]
    fn the_heads_say_all_that_there_is_to_say() {
        for (rate, code) in [(44_100, 0xc9), (48_000, 0xca), (88_200, 0xc1), (96_000, 0xcb), (12_345, 0xc0)] {
            let made = packed(&tone(BLOCK), rate);
            assert_eq!((&made[..4], &made[42..45]), (&b"fLaC"[..], &[0xff, 0xf8, code][..]), "{rate}");
            assert_eq!(u32::from_be_bytes([0, made[18], made[19], made[20]]) >> 4, rate);
        }
        let made = packed(&tone(3 * BLOCK + 1000), 44_100);
        let size = |at: usize| u32::from_be_bytes([0, made[at], made[at + 1], made[at + 2]]) as usize;
        let begins = |at: &usize| made[*at..].starts_with(&[0xff, 0xf8]) && [0xc9, 0x79].contains(&made[*at + 2]);
        let begins: Vec<usize> = (42..made.len() - 3).filter(begins).chain([made.len()]).collect();
        let sizes: Vec<usize> = begins.windows(2).map(|two| two[1] - two[0]).collect();
        assert_eq!((sizes.len(), made[begins[3] + 2]), (4, 0x79)); // the last one is shorter, and says so
        assert_eq!((size(12), size(15)), (sizes[3], *sizes.iter().max().unwrap()));
        assert!(size(12) > 0 && packed(&[vec![], vec![]], 44_100).len() == 42);
    }

    #[test]
    fn a_plain_one_is_a_wav() {
        let made = plain(&tone(100), 48_000);
        assert_eq!((kind(&made), made.len()), ("audio/wav", 444));
        let mut made = packed(&tone(100), 48_000);
        assert!(kind(&made) == "audio/flac" && !is_silent_to_apple(&made));
        made[12..18].fill(0);
        assert!(is_silent_to_apple(&made));
    }
}
