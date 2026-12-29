//! To four times the rate and back, with linear phase. Each step doubles or halves it with a half-band filter, of which
//! every second tap is zero. The sound goes on from block to block, so a block may be cut anywhere.

/// The odd taps of the step between 44.1 and 88.2 kHz: flat to 19 kHz, half at 20.5 kHz.
#[allow(clippy::excessive_precision)]
const LONG: [f32; 28] = [
    0.632638764,
    -0.200407010,
    0.108127171,
    -0.065029191,
    0.038991091,
    -0.021361112,
    0.008852416,
    0.000076396,
    -0.006286904,
    0.010345640,
    -0.012681723,
    0.013652286,
    -0.013574073,
    0.012730225,
    -0.011369088,
    0.009709114,
    -0.007932764,
    0.006185915,
    -0.004583804,
    0.003193768,
    -0.002074860,
    0.001204589,
    -0.000626307,
    0.000200245,
    -0.000070872,
    -0.000109532,
    0.000134377,
    -0.000051838,
];

/// The step between 88.2 and 176.4 kHz: flat to 20.5 kHz within -113 dB, and that far down above 67.7 kHz.
#[allow(clippy::excessive_precision)]
const SHORT: [f32; 6] = [0.617776095, -0.161427690, 0.058471320, -0.018590777, 0.004312040, -0.000543200];

/// Samples made at a time: a few of the processor's registers full.
const AT_ONCE: usize = 16;

/// The sound half way between two samples: `out[i]` lies between `held[i + N - 1]` and `held[i + N]`.
fn between<const N: usize>(taps: &[f32; N], held: &[f32], out: &mut [f32]) {
    let held = &held[..out.len() + 2 * N - 1];
    let (whole, rest) = out.as_chunks_mut::<AT_ONCE>();
    for (i, out) in whole.iter_mut().enumerate() {
        some(taps, &held[i * AT_ONCE..], out);
    }
    let from = AT_ONCE * whole.len();
    for (i, out) in rest.iter_mut().enumerate() {
        let mut one = [0.0; 1];
        some(taps, &held[from + i..], &mut one);
        *out = one[0];
    }
}

#[inline(always)]
fn some<const N: usize, const M: usize>(taps: &[f32; N], held: &[f32], out: &mut [f32; M]) {
    let held = &held[..M + 2 * N - 1];
    let mut sums = [0.0f32; M];
    for (j, tap) in taps.iter().enumerate() {
        let before: &[f32; M] = held[N - 1 - j..].first_chunk().unwrap_or(&[0.0; M]);
        let after: &[f32; M] = held[N + j..].first_chunk().unwrap_or(&[0.0; M]);
        for i in 0..M {
            sums[i] += tap * (before[i] + after[i]);
        }
    }
    *out = sums;
}

/// What the last block left, and then this one.
#[derive(Clone, Debug)]
struct Held {
    past: usize,
    sound: Vec<f32>,
}

impl Held {
    fn new(past: usize) -> Held {
        Held { past, sound: vec![0.0; past] }
    }

    fn take(&mut self, block: impl Iterator<Item = f32>) {
        self.sound.extend(block);
    }

    fn done(&mut self) {
        let from = self.sound.len() - self.past;
        self.sound.copy_within(from.., 0);
        self.sound.truncate(self.past);
    }
}

/// Twice the rate: the samples themselves, and one between each two.
#[derive(Clone, Debug)]
struct Double<const N: usize> {
    held: Held,
    between: Vec<f32>,
}

impl<const N: usize> Double<N> {
    fn new() -> Self {
        Double { held: Held::new(2 * N - 1), between: Vec::new() }
    }

    /// `N` of the slow samples late.
    fn run(&mut self, taps: &[f32; N], block: &[f32], out: &mut Vec<f32>) {
        self.held.take(block.iter().copied());
        self.between.resize(block.len(), 0.0);
        between(taps, &self.held.sound, &mut self.between);
        out.resize(2 * block.len(), 0.0);
        let pairs = out.as_chunks_mut::<2>().0;
        for ((pair, itself), next) in pairs.iter_mut().zip(&self.held.sound[N - 1..]).zip(&self.between) {
            *pair = [*itself, *next];
        }
        self.held.done();
    }
}

/// Half the rate: it keeps the first of each two samples.
#[derive(Clone, Debug)]
struct Half<const N: usize> {
    kept: Held,
    dropped: Held,
    between: Vec<f32>,
}

impl<const N: usize> Half<N> {
    fn new() -> Self {
        Half { kept: Held::new(N), dropped: Held::new(2 * N - 1), between: Vec::new() }
    }

    /// `N - 1` of the slow samples late.
    fn run(&mut self, taps: &[f32; N], block: &[f32], out: &mut Vec<f32>) {
        let pairs = block.as_chunks::<2>().0;
        self.kept.take(pairs.iter().map(|pair| pair[0]));
        self.dropped.take(pairs.iter().map(|pair| pair[1]));
        self.between.resize(block.len() / 2, 0.0);
        between(taps, &self.dropped.sound, &mut self.between);
        out.clear();
        out.extend(self.kept.sound[1..].iter().zip(&self.between).map(|(a, b)| 0.5 * (a + b)));
        self.kept.done();
        self.dropped.done();
    }
}

/// How late the sound comes back, in samples of the slow rate, less the half sample that `Slower` adds to it. The way
/// there takes 28 and 6 / 2, the way back 5 / 2 and 27.
pub const LATE: usize = 60;

#[derive(Clone, Debug)]
pub struct Faster {
    long: Double<28>,
    short: Double<6>,
    two: Vec<f32>,
}

impl Default for Faster {
    fn default() -> Self {
        Faster { long: Double::new(), short: Double::new(), two: Vec::new() }
    }
}

impl Faster {
    /// All that it remembers.
    pub fn memory(&mut self) -> impl Iterator<Item = &mut f32> {
        self.long.held.sound.iter_mut().chain(&mut self.short.held.sound)
    }

    pub fn run(&mut self, block: &[f32], four: &mut Vec<f32>) {
        self.long.run(&LONG, block, &mut self.two);
        self.short.run(&SHORT, &self.two, four);
    }
}

/// Back from four times the rate. The sound comes out half way between the samples that went in, because the pair of steps
/// at 176.4 kHz takes an odd number of samples of 88.2 kHz.
#[derive(Clone, Debug)]
pub struct Slower {
    short: Half<6>,
    long: Half<28>,
    two: Vec<f32>,
}

impl Default for Slower {
    fn default() -> Self {
        Slower { short: Half::new(), long: Half::new(), two: Vec::new() }
    }
}

impl Slower {
    pub fn memory(&mut self) -> impl Iterator<Item = &mut f32> {
        let short = self.short.kept.sound.iter_mut().chain(&mut self.short.dropped.sound);
        short.chain(&mut self.long.kept.sound).chain(&mut self.long.dropped.sound)
    }

    pub fn run(&mut self, four: &[f32], block: &mut Vec<f32>) {
        self.short.run(&SHORT, four, &mut self.two);
        self.long.run(&LONG, &self.two, block);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn whole(sound: &[f32], cut: usize) -> Vec<f32> {
        let (mut up, mut down) = (Faster::default(), Slower::default());
        let (mut four, mut back, mut out) = (Vec::new(), Vec::new(), Vec::new());
        for block in sound.chunks(cut) {
            up.run(block, &mut four);
            assert_eq!(four.len(), 4 * block.len());
            down.run(&four, &mut back);
            out.extend_from_slice(&back);
        }
        out
    }

    #[test]
    fn a_click_comes_back_between_two_samples() {
        let mut click = vec![0.0; 400];
        click[100] = 1.0;
        let out = whole(&click, 400);
        let (a, b) = (out[100 + LATE], out[101 + LATE]);
        assert!((a - LONG[0]).abs() < 1e-3 && (b - LONG[0]).abs() < 1e-3, "{a} {b}");
        assert!((out[99 + LATE] - LONG[1]).abs() < 1e-3);
    }

    #[test]
    fn it_does_not_matter_where_blocks_are_cut() {
        let sound: Vec<f32> = (0..3000).map(|i| ((i * i) % 977) as f32 / 977.0 - 0.5).collect();
        let once = whole(&sound, 3000);
        for cut in [1, 7, 64, 511] {
            assert_eq!(once, whole(&sound, cut));
        }
    }
}
