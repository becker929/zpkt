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
        let n = self.long().min((0.02 * f64::from(self.rate)) as usize);
        for side in &mut self.sides {
            let begin = side.len() - n; // it ends in the middle of the song
            for (k, x) in side[begin..].iter_mut().enumerate() {
                *x *= if n > 1 { (1.0 - k as f64 / (n - 1) as f64) as f32 } else { 1.0 };
            }
        }
        let name = file.file_name().unwrap_or_default().to_string_lossy();
        let beside = file.with_file_name(format!(".{name}.{}.wav", std::process::id()));
        let sides: Vec<&[f32]> = self.sides.iter().map(Vec::as_slice).collect();
        audio::write_wav(&beside, &sides, self.rate)?;
        Ok(std::fs::rename(beside, file)?)
    }

    /// The sound as FLAC, a quarter of the file's size, so that a phone has it soon.
    pub fn packed(&self) -> Vec<u8> {
        let whole = |x: &f32| (x.clamp(-1.0, 1.0) * 32767.0).round_ties_even() as i16;
        let sides: Vec<Vec<i16>> = self.sides.iter().map(|side| side.iter().map(whole).collect()).collect();
        flac::packed(&sides, self.rate) // or `flac::plain`, a WAV of three times the size: the page plays either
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
    let at = |beat: f64| (beat * 60.0 / tempo * f64::from(rate)).round_ties_even().max(0.0) as usize;
    let (sides, info) = audio::read(file, at(begin), end.map_or(usize::MAX, at)).ok()?;
    Some(Sound { sides, rate: info.rate })
}

/// These bars of a whole song's file, or all of a shorter one, as FLAC.
pub fn packed(file: &Path, bars: Option<(i64, i64)>, tempo: f64) -> Option<Vec<u8>> {
    let (begin, end) = bars.map_or((0.0, None), |(a, b)| ((a - 1) as f64 * BAR, Some(b as f64 * BAR)));
    cut(file.to_str()?, begin, end, tempo).filter(|sound| sound.long() > 0).map(|sound| sound.packed())
}

/// The stretches of a whole song that have sound, first and last bar. It is measured: a clip or a level proves nothing.
pub fn loud_bars(file: &Path, tempo: f64) -> Option<Vec<[i64; 2]>> {
    let song = cut(file.to_str()?, 0.0, None, tempo)?;
    let long = BAR * 60.0 / tempo * f64::from(song.rate);
    let at = |bar: i64| ((bar as f64 * long).round_ties_even() as usize).min(song.long());
    let loud = |bar: &i64| {
        let (begin, end) = (at(bar - 1), at(*bar));
        song.sides.iter().any(|side| side[begin..end].iter().any(|x| x.abs() >= QUIET))
    };
    let bars = (song.long() as f64 / long).ceil() as i64;
    Some(ears::spans(&(1..=bars).filter(loud).collect()))
}
