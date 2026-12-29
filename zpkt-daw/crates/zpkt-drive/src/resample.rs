//! To four times the rate and back, with linear phase. The steps between 44.1 and 88.2 kHz have a steep filter that lets
//! nothing fold back. Those above have a half-band filter, of which every second tap is zero. The sound goes on from
//! block to block, so a block may be cut anywhere.

/// The step between 44.1 and 88.2 kHz has 112 taps, the same from both ends: flat to 19 kHz, -6 dB at 21 kHz, -24 dB at
/// 22.05 kHz and all but nothing from 23 kHz on. These are the sums of its first and second tap from the middle, of its
/// third and fourth, and so on. `APART` has the second less the first, the fourth less the third, and so on.
#[allow(clippy::excessive_precision)]
const TOGETHER: [f32; 28] = [
    0.598293957,
    -0.148651751,
    0.081665192,
    -0.052069749,
    0.034699942,
    -0.023093519,
    0.014831639,
    -0.008795885,
    0.004381305,
    -0.001213400,
    -0.000969963,
    0.002370900,
    -0.003158334,
    0.003477876,
    -0.003454977,
    0.003199096,
    -0.002801559,
    0.002335613,
    -0.001860013,
    0.001410949,
    -0.001023035,
    0.000692853,
    -0.000453475,
    0.000247868,
    -0.000163400,
    0.000042417,
    0.000004381,
    0.000003033,
];

#[allow(clippy::excessive_precision)]
const APART: [f32; 28] = [
    -0.266942822,
    -0.006881859,
    0.022421083,
    -0.025323961,
    0.025163459,
    -0.023764583,
    0.021734925,
    -0.019368679,
    0.016851006,
    -0.014316730,
    0.011869454,
    -0.009588409,
    0.007530738,
    -0.005732401,
    0.004210478,
    -0.002965321,
    0.001983051,
    -0.001239529,
    0.000702767,
    -0.000338181,
    0.000108178,
    0.000019005,
    -0.000078085,
    0.000086888,
    -0.000079372,
    0.000062140,
    -0.000023554,
    -0.000001940,
];

/// The step between 88.2 and 176.4 kHz: flat to 20.5 kHz within -113 dB, and that far down above 67.7 kHz.
#[allow(clippy::excessive_precision)]
const SHORT: [f32; 6] = [0.617776095, -0.161427690, 0.058471320, -0.018590777, 0.004312040, -0.000543200];

/// Samples made at a time: a few of the processor's registers full.
const AT_ONCE: usize = 16;

/// The sound half way between two samples: `out[i]` lies between `held[i + N - 1]` and `held[i + N]`.
fn between<const N: usize>(taps: &[f32; N], held: &[f32], out: &mut [f32]) {
    around::<N, false>(taps, held, out);
}

/// Taps around the middle between two samples, times what comes after it, plus or less what comes before it.
fn around<const N: usize, const LESS: bool>(taps: &[f32; N], held: &[f32], out: &mut [f32]) {
    let held = &held[..out.len() + 2 * N - 1];
    let (whole, rest) = out.as_chunks_mut::<AT_ONCE>();
    for (i, out) in whole.iter_mut().enumerate() {
        some::<N, LESS, _>(taps, &held[i * AT_ONCE..], out);
    }
    let from = AT_ONCE * whole.len();
    for (i, out) in rest.iter_mut().enumerate() {
        let mut one = [0.0; 1];
        some::<N, LESS, _>(taps, &held[from + i..], &mut one);
        *out = one[0];
    }
}

#[inline(always)]
fn some<const N: usize, const LESS: bool, const M: usize>(taps: &[f32; N], held: &[f32], out: &mut [f32; M]) {
    let held = &held[..M + 2 * N - 1];
    let mut sums = [0.0f32; M];
    for (j, tap) in taps.iter().enumerate() {
        let before: &[f32; M] = held[N - 1 - j..].first_chunk().unwrap_or(&[0.0; M]);
        let after: &[f32; M] = held[N + j..].first_chunk().unwrap_or(&[0.0; M]);
        for i in 0..M {
            sums[i] += tap * if LESS { after[i] - before[i] } else { after[i] + before[i] };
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

const N: usize = TOGETHER.len();

/// Twice the rate, by the steep filter. Its two halves mirror each other, so their sum and difference take half the work.
#[derive(Clone, Debug)]
struct SteepDouble {
    held: Held,
    sum: Vec<f32>,
    difference: Vec<f32>,
}

impl SteepDouble {
    fn run(&mut self, block: &[f32], out: &mut Vec<f32>) {
        self.held.take(block.iter().copied());
        self.sum.resize(block.len(), 0.0);
        self.difference.resize(block.len(), 0.0);
        around::<N, false>(&TOGETHER, &self.held.sound, &mut self.sum);
        around::<N, true>(&APART, &self.held.sound, &mut self.difference);
        out.resize(2 * block.len(), 0.0);
        for ((pair, a), b) in out.as_chunks_mut::<2>().0.iter_mut().zip(&self.sum).zip(&self.difference) {
            *pair = [a + b, a - b];
        }
        self.held.done();
    }
}

/// Half the rate, by the same filter.
#[derive(Clone, Debug)]
struct SteepHalf {
    sums: Held,
    differences: Held,
    more: Vec<f32>,
}

impl SteepHalf {
    fn run(&mut self, block: &[f32], out: &mut Vec<f32>) {
        let pairs = block.as_chunks::<2>().0;
        self.sums.take(pairs.iter().map(|[a, b]| b + a));
        self.differences.take(pairs.iter().map(|[a, b]| b - a));
        out.resize(pairs.len(), 0.0);
        self.more.resize(pairs.len(), 0.0);
        around::<N, false>(&TOGETHER, &self.sums.sound, out);
        around::<N, true>(&APART, &self.differences.sound, &mut self.more);
        for (sample, more) in out.iter_mut().zip(&self.more) {
            *sample = 0.5 * (*sample + more);
        }
        self.sums.done();
        self.differences.done();
    }
}

/// How late the sound comes back, in samples of the slow rate, less the half sample that is on top. The steep filter takes
/// 55 there and back, and the other 5 and a half.
pub const LATE: usize = 60;

#[derive(Clone, Debug)]
pub struct Faster {
    steep: SteepDouble,
    short: Double<6>,
    two: Vec<f32>,
}

impl Default for Faster {
    fn default() -> Self {
        let steep = SteepDouble { held: Held::new(2 * N - 1), sum: Vec::new(), difference: Vec::new() };
        Faster { steep, short: Double::new(), two: Vec::new() }
    }
}

impl Faster {
    /// All that it remembers.
    pub fn memory(&mut self) -> impl Iterator<Item = &mut f32> {
        self.steep.held.sound.iter_mut().chain(&mut self.short.held.sound)
    }

    pub fn run(&mut self, block: &[f32], four: &mut Vec<f32>) {
        self.steep.run(block, &mut self.two);
        self.short.run(&SHORT, &self.two, four);
    }
}

/// Back from four times the rate. The sound comes out half way between the samples that went in.
#[derive(Clone, Debug)]
pub struct Slower {
    short: Half<6>,
    steep: SteepHalf,
    two: Vec<f32>,
}

impl Default for Slower {
    fn default() -> Self {
        let past = 2 * N - 1;
        let steep = SteepHalf { sums: Held::new(past), differences: Held::new(past), more: Vec::new() };
        Slower { short: Half::new(), steep, two: Vec::new() }
    }
}

impl Slower {
    pub fn memory(&mut self) -> impl Iterator<Item = &mut f32> {
        let short = self.short.kept.sound.iter_mut().chain(&mut self.short.dropped.sound);
        short.chain(&mut self.steep.sums.sound).chain(&mut self.steep.differences.sound)
    }

    pub fn run(&mut self, four: &[f32], block: &mut Vec<f32>) {
        self.short.run(&SHORT, four, &mut self.two);
        self.steep.run(&self.two, block);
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
        assert!((a - 0.6327).abs() < 1e-3 && (b - 0.6327).abs() < 1e-3, "{a} {b}");
        assert!((out[99 + LATE] + 0.2005).abs() < 1e-3);
    }

    #[test]
    fn nothing_folds_back() {
        // A tone at 24 kHz, put in at 88.2 kHz, would come back at 20.1 kHz.
        let tone = |i: usize, hz: f64| (2.0 * std::f64::consts::PI * hz * i as f64 / 88_200.0).sin() as f32;
        let loudest = |hz: f64| {
            let mut out = Vec::new();
            let sound: Vec<f32> = (0..4000).map(|i| tone(i, hz)).collect();
            let past = Held::new(2 * N - 1);
            SteepHalf { sums: past.clone(), differences: past, more: Vec::new() }.run(&sound, &mut out);
            out[200..].iter().fold(0.0f32, |most, x| most.max(x.abs()))
        };
        let (kept, folded) = (loudest(1000.0), loudest(24_000.0));
        assert!(kept > 0.99 && folded < 2e-4, "{kept} {folded}");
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
