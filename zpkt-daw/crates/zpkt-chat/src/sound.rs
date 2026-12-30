//! The few things that the chat does with sound files: it cuts bars out of a song, so that two of them can be switched between.

use std::path::Path;

use zpkt_base::audio::{self, Sides};
use zpkt_words::words::BAR;
use zpkt_words::{flac, py};

use crate::ears;

/// A bar whose loudest sample is lower than this (-60 dB) is silent to a listener.
const QUIET: f32 = 1e-3;

#[derive(Clone)]
pub struct Sound {
    pub sides: Sides,
    pub rate: u32,
}

/// Applies a 20 ms linear fade-out to the end of each channel, safely handling ragged channel lengths.
fn apply_fade_out(sides: &mut Sides, rate: u32) {
    let target = (0.02 * f64::from(rate)) as usize;
    for side in sides {
        let n = side.len().min(target);
        let begin = side.len() - n;
        for (k, x) in side[begin..].iter_mut().enumerate() {
            *x *= if n > 1 { (1.0 - k as f64 / (n - 1) as f64) as f32 } else { 1.0 };
        }
    }
}

/// Quantizes floating-point channels in `[-1.0, 1.0]` to 16-bit signed PCM.
fn quantize_pcm16(sides: &[Vec<f32>]) -> Vec<Vec<i16>> {
    let whole = |x: &f32| {
        if x.is_nan() { 0 } else { (x.clamp(-1.0, 1.0) * 32767.0).round_ties_even() as i16 }
    };
    sides.iter().map(|side| side.iter().map(whole).collect()).collect()
}

/// Converts a beat position into a sample frame index for a given tempo and sample rate.
fn beat_to_frame(beat: f64, tempo: f64, rate: u32) -> Option<usize> {
    if !beat.is_finite() || !tempo.is_finite() || tempo <= 0.0 {
        return None;
    }
    let frames = (beat * 60.0 / tempo * f64::from(rate)).round_ties_even();
    frames.is_finite().then(|| frames.max(0.0) as usize)
}

/// Converts an optional 1-indexed inclusive bar range into `(begin_beat, end_beat)`.
fn bars_to_beats(bars: Option<(i64, i64)>) -> (f64, Option<f64>) {
    bars.map_or((0.0, None), |(a, b)| ((a.saturating_sub(1)) as f64 * BAR, Some(b as f64 * BAR)))
}

/// Finds contiguous 1-indexed bar spans whose peak amplitude is at least `QUIET`.
pub fn loud_bar_spans(song: &Sound, tempo: f64) -> Option<Vec<[i64; 2]>> {
    if !tempo.is_finite() || tempo <= 0.0 || song.rate == 0 {
        return None;
    }
    let long = BAR * 60.0 / tempo * f64::from(song.rate);
    if !long.is_finite() || long < 1.0 {
        return None;
    }
    let at = |bar: i64| ((bar as f64 * long).round_ties_even().max(0.0) as usize).min(song.long());
    let loud = |bar: &i64| {
        let (begin, end) = (at(bar - 1), at(*bar));
        song.sides.iter().any(|side| {
            let end = end.min(side.len());
            let begin = begin.min(end);
            side[begin..end].iter().any(|x| x.abs() >= QUIET)
        })
    };
    let bars = (song.long() as f64 / long).ceil() as i64;
    Some(ears::spans(&(1..=bars).filter(loud).collect()))
}

impl Sound {
    fn long(&self) -> usize {
        self.sides.first().map_or(0, Vec::len)
    }

    pub fn as_long_as(&self, other: &Sound) -> bool {
        self.sides.len() == other.sides.len() && self.long() == other.long()
    }

    /// The two are to be switched between, so they have the same length: a sample more or less comes from rounding.
    pub fn fitted(mut self, old: Option<&Sound>) -> Sound {
        let n = old.map_or(0, Sound::long);
        if n > 0 && (1..=2).contains(&self.long().abs_diff(n)) {
            self.sides.iter_mut().for_each(|side| side.resize(n, 0.0));
        }
        self
    }

    /// The loudest sample.
    pub fn peak(&self) -> f32 {
        self.sides.iter().flatten().fold(0.0, |most, x| x.abs().max(most))
    }

    /// Divided by this.
    pub fn quieter(mut self, by: f32) -> Sound {
        self.sides.iter_mut().flatten().for_each(|x| *x /= by);
        self
    }

    /// Written under another name first, so that nobody ever plays half of it.
    pub fn write(mut self, file: &Path) -> zpkt_base::Result<()> {
        apply_fade_out(&mut self.sides, self.rate);
        let name = file.file_name().unwrap_or_default().to_string_lossy();
        let beside = file.with_file_name(format!(".{name}.{}.wav", std::process::id()));
        let sides: Vec<&[f32]> = self.sides.iter().map(Vec::as_slice).collect();
        audio::write_wav(&beside, &sides, self.rate)?;
        Ok(std::fs::rename(beside, file)?)
    }

    /// The sound as FLAC, a quarter of the file's size, so that a phone has it soon.
    pub fn packed(&self) -> Vec<u8> {
        let sides = quantize_pcm16(&self.sides);
        flac::sent(&sides, self.rate)
    }

    fn power(&self) -> f64 {
        let all = self.sides.iter().flatten();
        let sum: f64 = all.map(|x| f64::from(*x).powi(2)).sum();
        (sum / (self.long() * self.sides.len()).max(1) as f64).sqrt()
    }

    /// How many dB `new` is louder. None: one of them is silent.
    pub fn louder(&self, new: &Sound) -> Option<f64> {
        let (one, other) = (self.power(), new.power());
        (one > 1e-6 && other > 1e-6).then(|| py::round(20.0 * (other / one).log10(), 2))
    }
}

/// These beats of a sound file, which begins at the song's start. None where there is no such file.
pub fn cut(file: &str, begin: f64, end: Option<f64>, tempo: f64) -> Option<Sound> {
    if file.is_empty() {
        return None;
    }
    let file = Path::new(file);
    let rate = audio::info(file).ok()?.rate;
    let start = beat_to_frame(begin, tempo, rate)?;
    let stop = match end {
        Some(beat) => beat_to_frame(beat, tempo, rate)?,
        None => usize::MAX,
    };
    let (sides, info) = audio::read(file, start, stop).ok()?;
    Some(Sound { sides, rate: info.rate })
}

/// These bars of a whole song's file, or all of a shorter one, as FLAC.
pub fn packed(file: &Path, bars: Option<(i64, i64)>, tempo: f64) -> Option<Vec<u8>> {
    let (begin, end) = bars_to_beats(bars);
    cut(file.to_str()?, begin, end, tempo).filter(|sound| sound.long() > 0).map(|sound| sound.packed())
}

/// The stretches of a whole song that have sound, first and last bar. It is measured: a clip or a level proves nothing.
pub fn loud_bars(file: &Path, tempo: f64) -> Option<Vec<[i64; 2]>> {
    let song = cut(file.to_str()?, 0.0, None, tempo)?;
    loud_bar_spans(&song, tempo)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fade_out_quantize_beat_conversion_and_loud_bars() {
        let mut ragged = vec![vec![1.0; 100], vec![1.0; 5]];
        apply_fade_out(&mut ragged, 1000);
        assert_eq!(*ragged[0].last().unwrap(), 0.0);
        assert_eq!(*ragged[1].last().unwrap(), 0.0);

        let pcm = quantize_pcm16(&[vec![-2.0, 0.0, 2.0, f32::NAN]]);
        assert_eq!(pcm, vec![vec![-32767, 0, 32767, 0]]);

        assert_eq!(beat_to_frame(4.0, 120.0, 44100), Some(88200));
        assert_eq!(beat_to_frame(4.0, 0.0, 44100), None);
        assert_eq!(beat_to_frame(4.0, f64::NAN, 44100), None);
        assert_eq!(bars_to_beats(Some((1, 4))), (0.0, Some(16.0)));

        // At 120 BPM and 100 Hz, 1 bar (4 beats) = 2 seconds = 200 samples.
        let mut samples = vec![0.0; 600];
        samples[250] = 0.5; // bar 2
        let song = Sound { sides: vec![samples], rate: 100 };
        assert_eq!(loud_bar_spans(&song, 120.0), Some(vec![[2, 2]]));
        assert_eq!(loud_bar_spans(&song, 0.0), None);
    }

    struct Rng(u64);
    impl Rng {
        fn next_u64(&mut self) -> u64 {
            let mut x = self.0;
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            self.0 = x;
            x
        }
        fn range(&mut self, max: usize) -> usize {
            if max == 0 { 0 } else { (self.next_u64() as usize) % max }
        }
    }

    #[test]
    fn fuzz_sound_pure_core() {
        let mut rng = Rng(0x736f_756e_6466_757a);
        for _ in 0..1000 {
            let ch = rng.range(3);
            let mut sides: Sides = (0..ch)
                .map(|_| (0..rng.range(64)).map(|_| ((rng.range(201) as f32) - 100.0) / 100.0).collect())
                .collect();
            let rate = [0u32, 100, 8000, 44100][rng.range(4)];
            apply_fade_out(&mut sides, rate);
            let _ = quantize_pcm16(&sides);

            let s1 = Sound { sides: sides.clone(), rate };
            let s2 = Sound { sides, rate };
            let _ = s1.as_long_as(&s2);
            let _ = s1.louder(&s2);
            let _ = s1.clone().fitted(Some(&s2));

            let tempo = [0.0, -60.0, 120.0, 240.0, f64::NAN, f64::INFINITY][rng.range(6)];
            let _ = beat_to_frame(rng.range(32) as f64, tempo, rate);
            let _ = bars_to_beats(Some((rng.range(10) as i64 - 2, rng.range(10) as i64)));
            let _ = loud_bar_spans(&s1, tempo);
        }
    }
}
