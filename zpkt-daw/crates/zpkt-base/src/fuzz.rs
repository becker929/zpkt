//! Deterministic in-process fuzzer helpers for unit tests (zero external dependencies).

/// Fast, deterministic SplitMix64 PRNG for reproducible fuzz runs.
pub(crate) struct Rng(u64);

impl Rng {
    pub(crate) fn new(seed: u64) -> Self {
        Self(seed)
    }

    pub(crate) fn next_u64(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ (z >> 31)
    }

    pub(crate) fn usize(&mut self, bound: usize) -> usize {
        if bound == 0 { 0 } else { (self.next_u64() as usize) % bound }
    }

    pub(crate) fn bool(&mut self) -> bool {
        self.next_u64() & 1 == 1
    }

    pub(crate) fn choose<'a, T>(&mut self, items: &'a [T]) -> &'a T {
        &items[self.usize(items.len())]
    }

    pub(crate) fn bytes(&mut self, max_len: usize) -> Vec<u8> {
        let len = self.usize(max_len + 1);
        let mut out = Vec::with_capacity(len);
        for _ in 0..len {
            out.push(self.next_u64() as u8);
        }
        out
    }

    /// Generates an `f64` biased toward nasty boundary values (NaN, ±Inf, ±0, subnormals, extremes).
    pub(crate) fn f64(&mut self) -> f64 {
        const EDGES: [f64; 18] = [
            0.0,
            -0.0,
            1.0,
            -1.0,
            0.5,
            -0.5,
            1e-12,
            -1e-12,
            1e-308,
            f64::MIN_POSITIVE,
            f64::MAX,
            f64::MIN,
            f64::INFINITY,
            f64::NEG_INFINITY,
            f64::NAN,
            1000.0,
            -1000.0,
            20000.0,
        ];
        match self.usize(4) {
            0 => *self.choose(&EDGES),
            1 => f64::from_bits(self.next_u64()),
            2 => {
                // Finite value in [-1e6, 1e6]
                let u = (self.next_u64() >> 11) as f64 / ((1u64 << 53) as f64);
                (u * 2.0 - 1.0) * 1e6
            }
            _ => {
                // Small value in [-1.5, 1.5]
                let u = (self.next_u64() >> 11) as f64 / ((1u64 << 53) as f64);
                u * 3.0 - 1.5
            }
        }
    }

    /// Generates an `f32` biased toward boundary values (NaN, ±Inf, ±0, subnormals, audio range).
    pub(crate) fn f32(&mut self) -> f32 {
        const EDGES: [f32; 12] = [
            0.0,
            -0.0,
            1.0,
            -1.0,
            f32::MIN_POSITIVE,
            f32::MAX,
            f32::MIN,
            f32::INFINITY,
            f32::NEG_INFINITY,
            f32::NAN,
            0.5,
            -0.5,
        ];
        match self.usize(3) {
            0 => *self.choose(&EDGES),
            1 => f32::from_bits(self.next_u64() as u32),
            _ => {
                let u = (self.next_u64() >> 40) as f32 / ((1u32 << 24) as f32);
                u * 2.0 - 1.0
            }
        }
    }

    /// Generates a UTF-8 string mixing ASCII, numeric/unit tokens, punctuation, and multi-byte unicode.
    pub(crate) fn string(&mut self, max_chunks: usize) -> String {
        const TOKENS: [&str; 36] = [
            "", " ", "\t", "\n", "-", "+", "\u{2212}", "\u{2013}", ".", ",", ":", "/", "~", "0", "1", "9", "42",
            "1200", "0.5", ".25", "inf", "-inf", "Infinity", "∞", "oo", "NaN", "Hz", "kHz", "k", "ms", "s", "dB", "%",
            "L", "R", "İ",
        ];
        let count = self.usize(max_chunks + 1);
        let mut out = String::new();
        for _ in 0..count {
            match self.usize(4) {
                0 | 1 => out.push_str(self.choose(&TOKENS)),
                2 => {
                    // Arbitrary ASCII printable
                    let ch = (0x20 + self.usize(0x5f)) as u8 as char;
                    out.push(ch);
                }
                _ => {
                    // Arbitrary valid Unicode scalar
                    let code = match self.usize(3) {
                        0 => self.usize(0x0300) as u32,
                        1 => 0x2000 + self.usize(0x0400) as u32,
                        _ => 0x1_f300 + self.usize(0x0200) as u32,
                    };
                    if let Some(ch) = char::from_u32(code) {
                        out.push(ch);
                    }
                }
            }
        }
        out
    }
}
