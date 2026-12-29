//! A distortion of zpkt's own. Two stages side by side, or on two bands of the sound, each with filters around a curve.
//! It works at four times the rate, so what the curves make above hearing does not fold back into it. Then a tilt of
//! the whole spectrum, a mix with the dry sound, and a soft limit.
//!
//! The same sound gives the same samples each time, wherever its blocks are cut. A clone goes on from where it is.

pub mod curve;
pub mod filter;
pub mod resample;

use curve::{Bender, Shape};
use filter::{Both, Filter, Row, Split};
use resample::{Faster, LATE, Slower};

/// How many times the rate it works at.
pub const TIMES: usize = 4;
/// Frames that it works on at a time.
const PIECE: usize = 64;

#[derive(Clone, Debug, PartialEq)]
pub struct Stage {
    pub before: Vec<Filter>,
    pub shape: Shape,
    /// How much of the sound that the stage is given goes past `before` and the shape, and joins again before `after`.
    pub past: f64,
    pub after: Vec<Filter>,
    /// How many times louder, after all of that.
    pub level: f64,
    /// How many samples of the fast rate later its sound comes. It may lie between two.
    pub wait: f64,
}

impl Default for Stage {
    fn default() -> Self {
        Stage { before: Vec::new(), shape: Shape::Straight, past: 0.0, after: Vec::new(), level: 1.0, wait: 0.0 }
    }
}

/// What each stage is given.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Path {
    /// Both the whole sound.
    Beside,
    /// The second what the first made.
    Row,
    /// The first of the two the sound below this frequency and the second the sound above, at 24 dB an octave.
    Bands(f64),
}

#[derive(Clone, Debug, PartialEq)]
pub struct Settings {
    pub gain_in: f64,
    pub path: Path,
    pub stages: Vec<Stage>,
    /// Turns the spectrum round 640 Hz: at 1 the lowest lows are 6 dB down and the highest highs 6 dB up, at -1 the
    /// other way round.
    pub tilt: f64,
    pub gain_out: f64,
    /// 0 is dry, 1 is wet.
    pub mix: f64,
    /// The soft limit at the end, or none.
    pub limit: Option<Limit>,
}

impl Default for Settings {
    /// It hands the sound on, but for the soft limit.
    fn default() -> Self {
        let limit = Some(Limit::default());
        Settings { gain_in: 1.0, path: Path::Beside, stages: Vec::new(), tilt: 0.0, gain_out: 1.0, mix: 1.0, limit }
    }
}

/// Straight up to `from`, then a bend as a square, and flat from `from + 1 / (2 * bend)`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Limit {
    pub from: f64,
    pub bend: f64,
}

impl Default for Limit {
    /// It ends flat at 1.5 dB above full scale, for all that is 3 dB above it or more.
    fn default() -> Self {
        Limit { from: 0.964_465, bend: 1.115_88 }
    }
}

impl Limit {
    #[inline(always)]
    fn at(self, x: f64) -> f64 {
        let over = (x.abs() - self.from).clamp(0.0, 0.5 / self.bend);
        let most = self.from + 0.5 / self.bend;
        (x.abs().min(most) - self.bend * over * over).copysign(x)
    }
}

/// How loud a tilt of 1 makes the highest highs, in dB.
const TILT_HIGHS: f64 = 5.9995;

/// The zeros and poles, in Hz, of the filters that make up a tilt of 1.
const TILT: [[f64; 2]; 6] =
    [[32.04, 40.36], [99.39, 125.33], [325.13, 409.69], [991.39, 1241.56], [3352.99, 4178.57], [9056.83, 10647.57]];

/// The filters of a tilt, and how much louder the sound has to be with them.
fn tilt(amount: f64) -> (Vec<Filter>, f64) {
    if amount == 0.0 {
        return (Vec::new(), 1.0);
    }
    let steps: f64 = TILT.iter().map(|[zero, pole]| 10.0 * (pole / zero).log10()).sum();
    let filters = TILT.map(|[zero, pole]| {
        // Half the tilt is half of each step in dB, round the same middle.
        let high = (pole / zero).powf(0.5 * amount);
        Filter::Shelf { low: 1.0 / high, high, hz: (zero * pole).sqrt() }
    });
    (filters.to_vec(), 10f64.powf(amount * (TILT_HIGHS - steps) / 20.0))
}

#[derive(Clone, Debug)]
struct Working {
    before: Row,
    bender: Bender,
    past: f64,
    after: Row,
    level: f64,
    sound: Vec<Both>,
    given: Vec<Both>,
    /// What is still to come out, where it has to wait, and how much of each of the oldest is in what comes out.
    waiting: Vec<Both>,
    shares: Vec<f64>,
}

impl Working {
    fn new(stage: &Stage, rate: f64) -> Working {
        let (waiting, shares) = between(stage.wait);
        Working {
            before: Row::new(&stage.before, rate),
            bender: Bender::new(&stage.shape, rate),
            past: stage.past,
            after: Row::new(&stage.after, rate),
            level: stage.level,
            sound: Vec::new(),
            given: Vec::new(),
            waiting: vec![[0.0; 2]; waiting],
            shares,
        }
    }

    fn run(&mut self) {
        if self.past != 0.0 {
            self.given.clone_from(&self.sound);
        }
        self.before.run(&mut self.sound);
        self.bender.run(&mut self.sound);
        if self.past != 0.0 {
            for (sample, given) in self.sound.iter_mut().zip(&self.given) {
                *sample = [sample[0] + self.past * given[0], sample[1] + self.past * given[1]];
            }
        }
        self.after.run(&mut self.sound);
        if !self.waiting.is_empty() {
            let frames = self.sound.len();
            self.waiting.extend_from_slice(&self.sound);
            for (sample, held) in self.sound.iter_mut().zip(self.waiting.windows(self.shares.len())) {
                *sample = [0.0; 2];
                for (share, held) in self.shares.iter().zip(held) {
                    *sample = [sample[0] + share * held[0], sample[1] + share * held[1]];
                }
            }
            self.waiting.drain(..frames);
        }
    }

    fn memory(&mut self) -> impl Iterator<Item = &mut f64> {
        let waiting = self.waiting.iter_mut().flatten();
        self.before.memory().chain(self.bender.memory()).chain(self.after.memory()).chain(waiting)
    }
}

/// For a sound that comes `wait` samples later: how many samples to hold, and how much to take of the oldest ones. It
/// draws a curve of the fifth order through the six samples around that place.
fn between(wait: f64) -> (usize, Vec<f64>) {
    let whole = wait.round();
    if (wait - whole).abs() < 0.01 {
        return (whole as usize, vec![1.0]);
    }
    let first = (wait.floor() - 2.0).max(0.0);
    let places: Vec<f64> = (0..6).rev().map(|i| first + f64::from(i)).collect();
    let share = |place: f64| {
        let others = places.iter().filter(|other| **other != place);
        others.map(|other| (wait - other) / (place - other)).product()
    };
    (first as usize + 5, places.iter().map(|place| share(*place)).collect())
}

/// The distortion at work on a stereo sound.
#[derive(Clone, Debug)]
pub struct Drive {
    gain_in: f64,
    gain_out: f64,
    mix: f64,
    limit: Option<Limit>,
    in_row: bool,
    split: Option<Split>,
    stages: Vec<Working>,
    tilt: Row,
    faster: [Faster; 2],
    slower: [Slower; 2],
    dry: [Vec<f32>; 2],
    /// Frames so far of this piece, and whether they were all silent.
    turn: usize,
    silent: bool,
    /// Nothing sounds, and it remembers nothing.
    resting: bool,
    fast: [Vec<f32>; 2],
    louder: Vec<f32>,
    sum: Vec<Both>,
    slow: [Vec<f32>; 2],
}

impl Drive {
    /// Its sound comes out this many samples after it went in, and what it distorts half a sample after that.
    pub const LATE: usize = LATE;

    pub fn new(settings: &Settings, rate: f64) -> Drive {
        let fast = rate * TIMES as f64;
        let (tilt, louder) = tilt(settings.tilt);
        Drive {
            gain_in: settings.gain_in,
            gain_out: settings.gain_out * louder,
            mix: settings.mix,
            limit: settings.limit,
            in_row: settings.path == Path::Row,
            split: if let Path::Bands(hz) = settings.path { Some(Split::new(hz, fast)) } else { None },
            stages: settings.stages.iter().map(|stage| Working::new(stage, fast)).collect(),
            tilt: Row::new(&tilt, rate),
            faster: Default::default(),
            slower: Default::default(),
            dry: [vec![0.0; LATE], vec![0.0; LATE]],
            turn: 0,
            silent: true,
            resting: false,
            fast: Default::default(),
            louder: Vec::new(),
            sum: Vec::new(),
            slow: Default::default(),
        }
    }

    /// Puts the sound of the next frames in place of what went in.
    pub fn run(&mut self, left: &mut [f32], right: &mut [f32]) {
        assert_eq!(left.len(), right.len());
        let mut at = 0;
        while at < left.len() {
            let to = left.len().min(at + PIECE - self.turn);
            let silent = left[at..to].iter().chain(&right[at..to]).all(|x| *x == 0.0);
            self.resting &= silent;
            self.silent = silent && (self.silent || self.turn == 0);
            if !self.resting {
                self.piece([&mut left[at..to], &mut right[at..to]]);
            }
            self.turn = (self.turn + to - at) % PIECE;
            if self.turn == 0 && self.silent && !self.resting {
                self.rest();
            }
            at = to;
        }
    }

    fn piece(&mut self, sides: [&mut [f32]; 2]) {
        for ((side, faster), fast) in sides.iter().zip(&mut self.faster).zip(&mut self.fast) {
            self.louder.clear();
            self.louder.extend(side.iter().map(|x| (self.gain_in * f64::from(*x)) as f32));
            faster.run(&self.louder, fast);
        }
        self.sum.clear();
        self.sum.extend(self.fast[0].iter().zip(&self.fast[1]).map(|(l, r)| [f64::from(*l), f64::from(*r)]));
        self.distort();
        for (side, (fast, slower)) in self.fast.iter_mut().zip(&mut self.slower).enumerate() {
            for (fast, both) in fast.iter_mut().zip(&self.sum) {
                *fast = both[side] as f32;
            }
            slower.run(fast, &mut self.slow[side]);
        }
        self.sum.clear();
        self.sum.extend(self.slow[0].iter().zip(&self.slow[1]).map(|(l, r)| [f64::from(*l), f64::from(*r)]));
        self.tilt.run(&mut self.sum);
        let (wet, dry) = (self.mix * self.gain_out, 1.0 - self.mix);
        for (i, (side, held)) in sides.into_iter().zip(&mut self.dry).enumerate() {
            held.extend_from_slice(side);
            for ((out, both), dried) in side.iter_mut().zip(&self.sum).zip(&*held) {
                let mixed = wet * both[i] + dry * f64::from(*dried);
                *out = self.limit.map_or(mixed, |limit| limit.at(mixed)) as f32;
            }
            held.drain(..side.len());
        }
    }

    /// All stages, on `sum`, at the fast rate.
    fn distort(&mut self) {
        if self.in_row {
            for stage in &mut self.stages {
                std::mem::swap(&mut stage.sound, &mut self.sum);
                stage.run();
                let level = stage.level;
                stage.sound.iter_mut().flatten().for_each(|x| *x *= level);
                std::mem::swap(&mut stage.sound, &mut self.sum);
            }
            return;
        }
        if let (Some(split), [lows, highs]) = (&mut self.split, &mut self.stages[..]) {
            split.run(&self.sum, &mut lows.sound, &mut highs.sound);
        } else {
            for stage in &mut self.stages {
                stage.sound.clone_from(&self.sum);
            }
        }
        self.stages.iter_mut().for_each(Working::run);
        let Some((first, others)) = self.stages.split_first() else { return };
        for (sum, made) in self.sum.iter_mut().zip(&first.sound) {
            *sum = [first.level * made[0], first.level * made[1]];
        }
        for stage in others {
            for (sum, made) in self.sum.iter_mut().zip(&stage.sound) {
                *sum = [sum[0] + stage.level * made[0], sum[1] + stage.level * made[1]];
            }
        }
    }

    /// At the end of a whole piece of silence: once nothing that it remembers can be heard any more, it forgets it, and
    /// has no work to do until there is sound again.
    fn rest(&mut self) {
        let split = self.split.iter_mut().flat_map(Split::memory);
        let filters = split.chain(self.stages.iter_mut().flat_map(Working::memory)).chain(self.tilt.memory());
        let mut filters: Vec<&mut f64> = filters.collect();
        let sound = self.faster.iter_mut().flat_map(Faster::memory);
        let sound = sound.chain(self.slower.iter_mut().flat_map(Slower::memory)).chain(self.dry.iter_mut().flatten());
        let mut sound: Vec<&mut f32> = sound.collect();
        if filters.iter().all(|x| x.abs() < 1e-10) && sound.iter().all(|x| x.abs() < 1e-10) {
            filters.iter_mut().for_each(|x| **x = 0.0);
            sound.iter_mut().for_each(|x| **x = 0.0);
            self.resting = true;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn noise(frames: usize, loud: f32) -> [Vec<f32>; 2] {
        let mut seed = 1u32;
        let mut next = || {
            seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            loud * (seed as f32 / u32::MAX as f32 * 2.0 - 1.0)
        };
        [(0..frames).map(|_| next()).collect(), (0..frames).map(|_| next()).collect()]
    }

    fn all_of_it() -> Settings {
        let bend = curve::Curve::new(0.01, 8, |x| [x.tanh(), 1.0 - x.tanh().powi(2)]);
        let lows = Stage { shape: Shape::Bend(bend), after: vec![Filter::HighCut(9000.0)], ..Stage::default() };
        let highs = Stage { shape: Shape::Sine { size: 0.2, speed: 27.0 }, level: 2.0, wait: 3.4, ..Stage::default() };
        Settings { path: Path::Bands(300.0), stages: vec![lows, highs], tilt: -0.4, mix: 0.7, ..Settings::default() }
    }

    fn play(drive: &mut Drive, [left, right]: &[Vec<f32>; 2], cut: usize) -> [Vec<f32>; 2] {
        let (mut left, mut right) = (left.clone(), right.clone());
        for (left, right) in left.chunks_mut(cut).zip(right.chunks_mut(cut)) {
            drive.run(left, right);
        }
        [left, right]
    }

    #[test]
    fn it_does_not_matter_where_blocks_are_cut() {
        let sound = noise(5000, 0.8);
        let once = play(&mut Drive::new(&all_of_it(), 44_100.0), &sound, 5000);
        for cut in [1, 63, 512, 777] {
            assert_eq!(once, play(&mut Drive::new(&all_of_it(), 44_100.0), &sound, cut));
        }
    }

    #[test]
    fn a_stage_can_wait_for_part_of_a_sample() {
        for wait in [0.0, 0.3, 2.0, 3.6, 7.5] {
            let stage = Stage { wait, ..Stage::default() };
            let turn = |i: usize, late: f64| (0.7 * (i as f64 - late)).sin();
            let mut working = Working::new(&stage, 176_400.0);
            working.sound = (0..200).map(|i| [turn(i, 0.0); 2]).collect();
            working.run();
            for (i, sample) in working.sound.iter().enumerate().skip(50) {
                assert!((sample[0] - turn(i, wait)).abs() < 0.003, "{wait}");
            }
        }
    }

    #[test]
    fn a_clone_goes_on_from_where_it_is() {
        let (first, second) = (noise(1000, 0.8), noise(3000, 0.5));
        let mut drive = Drive::new(&all_of_it(), 44_100.0);
        play(&mut drive, &first, 512);
        let mut other = drive.clone();
        assert_eq!(play(&mut drive, &second, 512), play(&mut other, &second, 100));
    }

    #[test]
    fn dry_is_the_sound_itself_some_samples_later() {
        let sound = noise(2000, 0.9);
        let settings = Settings { mix: 0.0, ..all_of_it() };
        let made = play(&mut Drive::new(&settings, 44_100.0), &sound, 512);
        assert_eq!(made[1][Drive::LATE..], sound[1][..2000 - Drive::LATE]);
    }

    #[test]
    fn a_tilt_turns_the_spectrum_round_its_middle() {
        let loud = |hz: f64, tilt: f64| {
            let settings = Settings { tilt, stages: vec![Stage::default()], ..Settings::default() };
            let tone: Vec<f32> = (0..44_100)
                .map(|i| (0.2 * (std::f64::consts::TAU * hz * f64::from(i) / 44_100.0).sin()) as f32)
                .collect();
            let made = play(&mut Drive::new(&settings, 44_100.0), &[tone.clone(), tone], 512);
            20.0 * (made[0][22_050..].iter().fold(0.0f32, |most, x| most.max(x.abs())) / 0.2).log10()
        };
        for (hz, tilt, want) in [(640.0, 1.0, 0.02), (40.0, 1.0, -4.63), (2560.0, 1.0, 2.36), (160.0, -0.5, 1.18)] {
            assert!((f64::from(loud(hz, tilt)) - want).abs() < 0.03, "{hz} {tilt}: {}", loud(hz, tilt));
        }
    }

    #[test]
    fn it_falls_silent_and_wakes_up() {
        let mut drive = Drive::new(&all_of_it(), 44_100.0);
        play(&mut drive, &noise(1000, 0.8), 512);
        let rest = play(&mut drive, &[vec![0.0; 100_000], vec![0.0; 100_000]], 512);
        assert!(rest[0][90_000..].iter().all(|x| *x == 0.0) && drive.resting);
        let sound = noise(3000, 0.8);
        assert_eq!(play(&mut drive, &sound, 100), play(&mut Drive::new(&all_of_it(), 44_100.0), &sound, 100));
    }

    #[test]
    fn the_limit_is_smooth_and_flat_at_its_end() {
        let limit = Limit::default();
        assert_eq!(limit.at(-0.5), -0.5);
        assert!((limit.at(5.0) - 1.1885).abs() < 1e-3);
        assert!((limit.at(1.4125) - limit.at(1.4124)).abs() < 1e-7);
    }

    #[test]
    fn what_a_curve_adds_above_hearing_does_not_fold_back() {
        // 5 kHz, bent hard: its odd harmonics above 22.05 kHz would fold to 9.1, 0.9 and 10.9 kHz.
        let bend = curve::Curve::new(0.01, 8, |x| [(3.0 * x).tanh(), 3.0 * (1.0 - (3.0 * x).tanh().powi(2))]);
        let stage = Stage { shape: Shape::Bend(bend), ..Stage::default() };
        let settings = Settings { stages: vec![stage], limit: None, ..Settings::default() };
        let turn = |i: usize, hz: f64| std::f64::consts::TAU * hz * i as f64 / 44_100.0;
        let tone: Vec<f32> = (0..88_200).map(|i| turn(i, 5000.0).sin() as f32).collect();
        let made = play(&mut Drive::new(&settings, 44_100.0), &[tone.clone(), tone], 512);
        let loud = |hz: f64| {
            let (mut a, mut b) = (0.0, 0.0);
            for (i, x) in made[0][44_100..].iter().enumerate() {
                a += f64::from(*x) * turn(i, hz).cos();
                b += f64::from(*x) * turn(i, hz).sin();
            }
            20.0 * (a.hypot(b) / 22_050.0).log10()
        };
        assert!(loud(5000.0) > 0.0 && loud(15_000.0) > -15.0);
        for hz in [9100.0, 900.0, 10_900.0] {
            assert!(loud(hz) < -75.0, "{hz}: {}", loud(hz));
        }
    }
}
