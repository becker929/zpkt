//! A small FLAC writer: 16 bits a sample, the plain predictors, and nothing to choose. A page plays such a file on a phone,
//! and it is a third to a half smaller than the WAV. What it packs comes out again to the bit.

const BLOCK: usize = 4096;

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
    let mut bits = Bits { out: b"fLaC".to_vec(), ..Bits::default() };
    bits.put(0x80, 8); // the only block of its kind before the sound
    bits.put(34, 24);
    bits.put(BLOCK as u64, 16);
    bits.put(BLOCK as u64, 16);
    bits.zeros(48); // how large the frames are: not said
    bits.put(rate.into(), 20);
    bits.put(sides.len() as u64 - 1, 3);
    bits.put(15, 5);
    bits.put((frames as u64) >> 32, 4);
    bits.put(frames as u64 & 0xffff_ffff, 32);
    bits.zeros(128); // no sum of all samples
    let mut out = bits.out;
    for (n, begin) in (0..frames).step_by(BLOCK).enumerate() {
        let end = frames.min(begin + BLOCK);
        let block: Vec<Vec<i32>> =
            sides.iter().map(|side| side[begin..end].iter().map(|x| i32::from(*x)).collect()).collect();
        out.extend(frame(n as u64, block));
    }
    out
}

fn frame(n: u64, mut block: Vec<Vec<i32>>) -> Vec<u8> {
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
    bits.put(0b0111, 4); // the length of the block stands at the end of this head
    bits.put(0, 4); // the rate is the one of the file
    bits.put(kind, 4);
    bits.put(0b1000, 4); // 16 bits
    counted(&mut bits, n);
    bits.put(long as u64 - 1, 16);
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
