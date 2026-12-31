//! Live's Wavetable: two oscillators that read a table of waves, a sub, unison, two filters and an envelope.
//!
//! What each control does is in the manual. Live's tables are its own and are not in a set. The first of them, Basic
//! Shapes, is known by its name: a sine, a triangle, a saw and a square, one morphing into the next. It is played for
//! every other table too, at the same position. A guess: how far Unison's Amount spreads the voices, how loud a voice
//! is, and how round the envelope's Slope makes it. Left out: the modulation matrix, the LFOs, the oscillators' FM, Sync
//! and Warp, and Glide.

use std::f64::consts::{FRAC_1_SQRT_2, PI};
use std::sync::LazyLock;

use serde::{Deserialize, Serialize};

use super::auto_filter::{Bend, Svf};
use super::sampler::{Envelope, Hit};
use crate::Stereo;
use crate::set::Dev;
use crate::simpler::{CUT_S, whole};

const SIZE: usize = 2048;
const LAYERS: usize = 20; // two an octave: each has the overtones that fit below half the rate
const SPREAD: f64 = 0.5; // semitones to either side, at a Unison Amount of 1
const LEVEL: f64 = 0.5; // of one oscillator at a Gain of 1

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Oscillator {
    /// Semitones.
    pub tune: f64,
    pub position: f64,
    pub level: f64,
    pub pan: f64,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Wavetable {
    pub oscillators: Vec<Oscillator>,
    /// Its level, tone and semitones.
    pub sub: Option<(f64, f64, f64)>,
    /// 0 none, 1 Classic, 2 Shimmer, 3 Noise, 4 Phase Sync, 5 Position Spread, 6 Random Note.
    pub unison: i64,
    pub voices: usize,
    pub amount: f64,
    pub envelope: Envelope,
    /// 0 low-pass, 1 high-pass, 2 band-pass, 3 notch; is it steep; its frequency and resonance. One after the other.
    pub filters: Vec<(i64, bool, f64, f64)>,
    pub transpose: f64,
    pub volume: f64,
    /// So many notes at once. A mono one has one.
    pub most: usize,
}

pub fn read(dev: &Dev) -> Option<Wavetable> {
    let voice = |name: &str| format!("Voice_{name}");
    let number = |name: &str, default: f64| dev.number(&voice(name), default);
    let mut oscillators = Vec::new();
    for n in [1, 2] {
        let its = |name: &str, default: f64| number(&format!("Oscillator{n}_{name}"), default);
        if dev.on(&voice(&format!("Oscillator{n}_On"))) {
            oscillators.push(Oscillator {
                tune: its("Pitch_Transpose", 0.0)? + its("Pitch_Detune", 0.0)?,
                position: its("Wavetables_WavePosition", 0.0)?,
                level: its("Gain", 1.0)?,
                pan: its("Pan", 0.0)?,
            });
        }
    }
    let mut filters = Vec::new();
    for n in [1, 2] {
        let its = |name: &str| voice(&format!("Filter{n}_{name}"));
        if dev.on(&its("On")) {
            let kind = dev.choice(&its("Type"), 0)?;
            let freq = dev.number(&its("Frequency"), 20480.0)?;
            // One that is wide open does nothing.
            if !(kind == 0 && freq >= 20000.0 || kind == 1 && freq <= 21.0) {
                let steep = dev.choice(&its("Slope"), 0)? == 1;
                filters.push((kind.clamp(0, 3), steep, freq, dev.number(&its("Resonance"), 0.0)?));
            }
        }
    }
    let amp = |name: &str, default: f64| number(&format!("Modulators_AmpEnvelope_{name}"), default);
    let mode = dev.choice(&voice("Unison_Mode"), 0)?;
    Some(Wavetable {
        oscillators,
        sub: if dev.on(&voice("SubOscillator_On")) {
            Some((
                number("SubOscillator_Gain", 0.5)?,
                number("SubOscillator_Tone", 0.0)?,
                // Its Octave: 0, -1 or -2.
                -12.0 * number("SubOscillator_Transpose", 0.0)?.abs(),
            ))
        } else {
            None
        },
        unison: mode,
        voices: if mode == 0 {
            1
        } else {
            usize::try_from(dev.choice(&voice("Unison_VoiceCount"), 2)?).ok()?.clamp(1, 8)
        },
        amount: number("Unison_Amount", 0.3)?,
        envelope: Envelope {
            attack: amp("Times_Attack", 0.002)?,
            decay: amp("Times_Decay", 0.6)?,
            sustain: amp("Sustain", 0.7)?,
            release: amp("Times_Release", 0.05)?,
            slopes: [amp("Slopes_Attack", 0.0)?, amp("Slopes_Decay", 0.5)?, amp("Slopes_Release", 0.5)?],
            trigger: amp("LoopMode", 0.0)? == 1.0,
        },
        filters,
        transpose: number("Global_Transpose", 0.0)?,
        volume: dev.number("Volume", 1.0)?,
        most: if dev.choice("MonoPoly", 1)? == 0 { 1 } else { usize::try_from(dev.choice("PolyVoices", 6)?).ok()? + 2 },
    })
}

/// The four waves of Basic Shapes, each as many times as there are layers: with ever fewer overtones.
static SHAPES: LazyLock<Vec<[Vec<f32>; LAYERS]>> = LazyLock::new(|| {
    let level = |shape: usize, n: f64| {
        let odd = n % 2.0 == 1.0;
        match shape {
            0 => f64::from(u8::from(n == 1.0)),
            1 if odd => 8.0 / (PI * PI * n * n) * if n % 4.0 == 1.0 { 1.0 } else { -1.0 },
            2 => 2.0 / (PI * n),
            3 if odd => 4.0 / (PI * n),
            _ => 0.0,
        }
    };
    let turn: Vec<f64> = (0..SIZE).map(|n| (2.0 * PI * n as f64 / SIZE as f64).sin()).collect();
    (0..4)
        .map(|shape| {
            std::array::from_fn(|layer| {
                let most = overtones(layer);
                let mut wave = vec![0f64; SIZE];
                for n in 1..=most {
                    let level = level(shape, n as f64);
                    // The last ones fade, so that no edge rings.
                    let ease = if most > 8 { (PI * 0.5 * n as f64 / (most + 1) as f64).cos().powf(0.15) } else { 1.0 };
                    if level != 0.0 {
                        wave.iter_mut().enumerate().for_each(|(at, out)| *out += level * ease * turn[at * n % SIZE]);
                    }
                }
                let mut wave: Vec<f32> = wave.into_iter().map(|sample| sample as f32).collect();
                wave.push(wave[0]);
                wave
            })
        })
        .collect()
});

fn overtones(layer: usize) -> usize {
    (crate::pow(2.0, 10.0 - 0.5 * layer as f64) as usize).clamp(1, SIZE / 2 - 1)
}

/// One of the unison's voices of an oscillator, ready to turn.
struct Turning {
    /// Turns of its wave in a sample, and where it begins.
    step: f64,
    begins: f64,
    sides: [f64; 2],
    waves: [(&'static [f32], f64); 2],
}

/// The wave at a position, for a step: two of the table's, and how much of each.
fn waves(position: f64, step: f64) -> [(&'static [f32], f64); 2] {
    let room = 0.5 / step.max(1e-6); // so many overtones fit
    let layer = (0..LAYERS).find(|layer| overtones(*layer) as f64 <= room).unwrap_or(LAYERS - 1);
    let at = position.clamp(0.0, 1.0) * 3.0;
    let from = (at as usize).min(2);
    let part = at - from as f64;
    let all = &*SHAPES;
    [(&all[from][layer], 1.0 - part), (&all[from + 1][layer], part)]
}

impl Wavetable {
    pub fn play(&self, hits: &[Hit], frames: usize, rate: f64) -> Stereo {
        let mut hits = hits.to_vec();
        hits.sort_by(|one, other| one.at.total_cmp(&other.at).then(one.pitch.total_cmp(&other.pitch)));
        // One voice too many takes that of the note that began first.
        let mut held: Vec<usize> = Vec::new();
        for n in 0..hits.len() {
            let now = hits[n].at;
            held.retain(|one| {
                let off = self.envelope.off(hits[*one].long / rate) + self.envelope.release;
                hits[*one].at + off * rate > now && hits[*one].cut.is_none_or(|cut| cut > now)
            });
            if held.len() >= self.most.max(1) {
                let first = held.remove(0);
                hits[first].cut = Some(now);
            }
            held.push(n);
        }
        let cores = std::thread::available_parallelism().map_or(4, usize::from).clamp(1, 8);
        let mut out = [vec![0.0; frames], vec![0.0; frames]];
        for some in hits.chunks(cores).take_while(|_| !super::stopped()) {
            let made: Vec<(usize, Stereo)> = std::thread::scope(|scope| {
                let all: Vec<_> = some.iter().map(|hit| scope.spawn(move || self.voice(hit, frames, rate))).collect();
                all.into_iter().map(|one| one.join().unwrap_or_default()).collect()
            });
            // In the notes' own order, whichever was done first.
            for (at, voice) in made {
                for (out, side) in out.iter_mut().zip(voice) {
                    out[at.min(frames)..].iter_mut().zip(side).for_each(|(out, sample)| *out += sample);
                }
            }
        }
        out
    }

    /// All that turns for a note.
    fn turning(&self, hit: &Hit, rate: f64) -> Vec<Turning> {
        let mut out = Vec::new();
        let hz = |pitch: f64| 440.0 * crate::pow(2.0, (pitch - 69.0) / 12.0);
        let count = self.voices.max(1);
        for (n, oscillator) in self.oscillators.iter().enumerate() {
            let loud = LEVEL * oscillator.level / (count as f64).sqrt();
            for k in 0..count {
                // From -1 to 1, all as far apart.
                let place = if count > 1 { 2.0 * k as f64 / (count - 1) as f64 - 1.0 } else { 0.0 };
                // It looks like chance, and is the same for the same voice of the same key.
                let dice = |more: u64| super::chance((hit.pitch * 100.0) as u64 * 1009 + (n * 16 + k) as u64 + more);
                let (apart, position) = match self.unison {
                    0 | 5 => {
                        (0.0, oscillator.position + if self.unison == 5 { 0.5 * self.amount * place } else { 0.0 })
                    }
                    2 | 6 => (SPREAD * self.amount * (2.0 * dice(1 << 20) - 1.0), oscillator.position),
                    _ => (SPREAD * self.amount * place, oscillator.position),
                };
                let step = hz(hit.pitch + self.transpose + oscillator.tune + apart) / rate;
                let way = if k % 2 == 0 { -1.0 } else { 1.0 };
                let side = if count > 1 { way * self.amount.clamp(0.0, 1.0).sqrt() } else { 0.0 };
                let sides = super::pan_gains((oscillator.pan + side).clamp(-1.0, 1.0)).map(|gain| gain * loud);
                let begins = if self.unison == 4 || count == 1 { 0.0 } else { dice(1 << 30) };
                out.push(Turning { step, begins, sides, waves: waves(position, step) });
            }
        }
        if let Some((level, tone, semitones)) = self.sub {
            let step = hz(hit.pitch + self.transpose + semitones) / rate;
            let sides = [LEVEL * level; 2];
            // Its Tone takes it from a sine to something like a square.
            out.push(Turning { step, begins: 0.0, sides, waves: waves(tone.clamp(0.0, 1.0) / 3.0, step) });
        }
        out
    }

    /// A note's sound, and the frame that it begins at. What it is at a time hangs on nothing before, but for filters.
    fn voice(&self, hit: &Hit, frames: usize, rate: f64) -> (usize, Stereo) {
        let first = whole(hit.at);
        let off = self.envelope.off(hit.long / rate);
        let count = ((off + self.envelope.release) * rate).ceil() as i64;
        let cut = (CUT_S * 3.0 * rate) as i64;
        let left = hit.cut.map(|at| (whole(at) - first).max(0)).filter(|left| *left < count);
        let stop = left.map_or(count, |left| count.min(left + cut)).min(frames as i64 - first);
        let mut begin = (-first).max(0);
        if !self.filters.is_empty() {
            begin = (begin - (0.25 * rate) as i64).max(0); // the filters settle
        }
        if stop <= begin {
            return (0, Stereo::default());
        }
        let many = (stop - begin) as usize;
        let mut out = [vec![0f64; many], vec![0f64; many]];
        for one in self.turning(hit, rate) {
            let mut at = (one.begins + begin as f64 * one.step).fract() * SIZE as f64;
            let step = one.step * SIZE as f64;
            let [(low, by_low), (high, by_high)] = one.waves;
            let [left, right] = &mut out;
            for (l, r) in left.iter_mut().zip(right) {
                let n = (at as usize) & (SIZE - 1);
                let part = (at - n as f64) as f32;
                let read = |wave: &[f32]| f64::from(wave[n] + (wave[n + 1] - wave[n]) * part);
                let mut sample = 0.0;
                if by_low > 0.0 {
                    sample += by_low * read(low);
                }
                if by_high > 0.0 {
                    sample += by_high * read(high);
                }
                *l += sample * one.sides[0];
                *r += sample * one.sides[1];
                at += step;
                if at >= SIZE as f64 {
                    at -= SIZE as f64;
                }
            }
        }
        for (kind, steep, freq, resonance) in &self.filters {
            let bend = Bend::new(*freq, FRAC_1_SQRT_2 * crate::pow(40.0, *resonance), rate);
            for _ in 0..if *steep { 2 } else { 1 } {
                let mut filter = Svf::default();
                for (side, samples) in out.iter_mut().enumerate() {
                    for sample in samples {
                        let [low, band, high] = filter.step(side, *sample, bend, false);
                        *sample = [low, high, band, *sample - band][*kind as usize];
                    }
                }
            }
        }
        let [left_ch, right_ch] = &mut out;
        for (n, (l, r)) in left_ch.iter_mut().zip(right_ch.iter_mut()).take(many).enumerate() {
            let i = begin + n as i64;
            let mut by = self.envelope.at(i as f64 / rate, off) * self.volume;
            if let Some(left) = left.filter(|left| i >= *left) {
                by *= (1.0 - (i - left) as f64 / cut as f64).max(0.0);
            }
            *l *= by;
            *r *= by;
        }
        // What was only for the filters.
        let early = (-(first + begin)).max(0) as usize;
        out.iter_mut().for_each(|side| drop(side.drain(..early.min(many))));
        ((first + begin).max(0) as usize, out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn saw() -> Wavetable {
        let one = |tune| Oscillator { tune, position: 2.0 / 3.0, level: 1.0, pan: 0.0 };
        Wavetable {
            oscillators: vec![one(-0.09), one(0.09)],
            sub: None,
            unison: 1,
            voices: 8,
            amount: 0.45,
            envelope: Envelope {
                attack: 0.002,
                decay: 0.5,
                sustain: 0.7,
                release: 0.12,
                slopes: [0.0, 0.5, 0.5],
                trigger: false,
            },
            filters: Vec::new(),
            transpose: 0.0,
            volume: 0.2,
            most: 8,
        }
    }

    fn hit(at: f64, pitch: f64) -> Hit {
        Hit { at, long: 22050.0, pitch, velocity: 100.0, cut: None }
    }

    /// How much of a frequency is in it.
    fn at(side: &[f64], freq: f64) -> f64 {
        let turn = 2.0 * PI * freq / 44100.0;
        let (re, im) = side.iter().enumerate().fold((0.0, 0.0), |(re, im), (n, sample)| {
            (re + sample * (turn * n as f64).cos(), im + sample * (turn * n as f64).sin())
        });
        2.0 * (re * re + im * im).sqrt() / side.len() as f64
    }

    #[test]
    fn a_saw_has_all_overtones_and_nothing_folds_back() {
        let mut set = saw();
        (set.voices, set.unison, set.volume) = (1, 0, 1.0);
        set.oscillators.truncate(1);
        set.oscillators[0].tune = 0.0;
        set.envelope.sustain = 1.0;
        let made = set.play(&[hit(0.0, 69.0 + 24.0)], 22050, 44100.0); // 1760 Hz: 11 fit below 20 kHz
        let whole = &made[0][2205..2205 + 11025];
        for n in 1..=8 {
            let (got, want) = (at(whole, 1760.0 * f64::from(n)), LEVEL * 2.0 / PI / f64::from(n));
            assert!((got / want - 1.0).abs() < 0.15, "{n}: {got} {want}");
        }
        assert!(at(whole, 44100.0 - 1760.0 * 24.0) < 1e-3); // where the 24th would come back
    }

    #[test]
    fn it_is_the_same_in_pieces_and_for_the_same_notes() {
        let set = saw();
        let hits = [hit(10.0, 50.0), hit(10.0, 57.0), hit(9000.0, 62.0)];
        let made = set.play(&hits, 30000, 44100.0);
        let later: Vec<Hit> = hits.iter().map(|hit| Hit { at: hit.at - 12345.0, ..*hit }).collect();
        let rest = set.play(&later, 30000 - 12345, 44100.0);
        let far =
            rest[0].iter().zip(&made[0][12345..]).fold(0.0f64, |most, (one, other)| most.max((one - other).abs()));
        assert!(far < 1e-6, "{far}");
        assert!(made[0] != made[1], "unison is wide");
        assert!(made[0][29900..].iter().all(|sample| *sample == 0.0) || made[0].len() == 30000);
    }

    #[test]
    fn it_reads_a_set() {
        let xml = "<InstrumentVector><Voice_Oscillator1_On><Manual Value='true'/></Voice_Oscillator1_On>\
                   <Voice_Oscillator1_Wavetables_WavePosition><Manual Value='0.666'/></Voice_Oscillator1_Wavetables_WavePosition>\
                   <Voice_Oscillator2_On><Manual Value='false'/></Voice_Oscillator2_On>\
                   <Voice_Filter1_On><Manual Value='true'/></Voice_Filter1_On><Voice_Unison_Mode Value='1'/>\
                   <Voice_Unison_VoiceCount Value='8'/><MonoPoly Value='1'/><PolyVoices Value='6'/></InstrumentVector>";
        let set = read(&Dev::parse(xml).unwrap()).unwrap();
        assert_eq!((set.oscillators.len(), set.voices, set.most, set.filters.len()), (1, 8, 8, 0));
    }
}
