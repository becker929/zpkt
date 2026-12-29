//! Simpler and Sampler beyond a plain one-shot (`crate::simpler`, which is measured): zones, an envelope, a loop, a
//! filter, a sample's own level and place.
//!
//! What each control does is in the manual. A guess: how round an envelope's Slope makes it. A warped sample plays at
//! its own speed here, so one with a beat of its own is as slow or quick as its file. An LFO is left out.

use std::f64::consts::FRAC_1_SQRT_2;

use serde::{Deserialize, Serialize};

use super::auto_filter::{Bend, Svf};
use crate::Stereo;
use crate::simpler::{CUT_S, between, snapped, through_kernel, velocity_db, whole};

/// A note: when it begins and how long it is, in samples from the first frame (it may have begun before that), and
/// where another pad cuts it off.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Hit {
    pub at: f64,
    pub long: f64,
    pub pitch: f64,
    pub velocity: f64,
    pub cut: Option<f64>,
}

/// One sample, and the notes that it is for.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Zone {
    pub file: String,
    pub start: usize,
    pub end: usize,
    pub root: f64,
    /// Semitones, and how many a key is.
    pub detune: f64,
    pub scale: f64,
    pub level: f64,
    pub pan: f64,
    pub keys: [f64; 2],
    pub velocities: [f64; 2],
    /// Where it turns round while the note is held, whether it goes back and forth, and the frames of its crossfade.
    pub turn: Option<(usize, usize, bool, f64)>,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Sampler {
    pub zones: Vec<Zone>,
    /// It plays to its end whatever the note's length is, and the next hit takes its voice.
    pub one_shot: bool,
    /// One-shot: seconds in, and out before its end.
    pub fades: [f64; 2],
    /// Else: its envelope.
    pub envelope: Envelope,
    pub reverse: bool,
    pub snap: bool,
    pub transpose: f64,
    pub volume_db: f64,
    pub velocity: f64,
    pub pan: f64,
    /// 0 low-pass, 1 high-pass, 2 band-pass, 3 notch; is it steep; its frequency and resonance.
    pub filter: Option<(i64, bool, f64, f64)>,
}

/// Seconds, a level, and how round each stretch is.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Envelope {
    pub attack: f64,
    pub decay: f64,
    pub sustain: f64,
    pub release: f64,
    pub slopes: [f64; 3],
    /// It runs to its end whatever the note's length is.
    pub trigger: bool,
}

impl Envelope {
    /// The way from 0 to 1, round where its slope is more than 0: quick at first, then slower.
    fn round(way: f64, slope: f64) -> f64 {
        let k = 5.0 * slope;
        if k.abs() < 1e-3 { way } else { (1.0 - (-k * way).exp()) / (1.0 - (-k).exp()) }
    }

    fn held(&self, at: f64) -> f64 {
        if at < self.attack {
            Envelope::round(at / self.attack, self.slopes[0])
        } else if at < self.attack + self.decay {
            1.0 - (1.0 - self.sustain) * Envelope::round((at - self.attack) / self.decay, self.slopes[1])
        } else {
            self.sustain
        }
    }

    /// When a note that is held so long is let go.
    pub fn off(&self, long: f64) -> f64 {
        if self.trigger { self.attack + self.decay } else { long }
    }

    /// How loud it is so many seconds after the note began. `off`: when the note was let go.
    pub fn at(&self, at: f64, off: f64) -> f64 {
        if at < off {
            return self.held(at);
        }
        let gone = at - off;
        if gone >= self.release {
            0.0
        } else {
            self.held(off) * (1.0 - Envelope::round(gone / self.release, self.slopes[2]))
        }
    }
}

impl Sampler {
    /// `samples`: each zone's own, and its rate.
    pub fn play(&self, samples: &[(&Stereo, f64)], hits: &[Hit], frames: usize, rate: f64) -> Stereo {
        let mut out = [vec![0.0; frames], vec![0.0; frames]];
        for (zone, (sample, its_rate)) in self.zones.iter().zip(samples) {
            let mut mine: Vec<Hit> = hits
                .iter()
                .filter(|hit| (zone.keys[0]..=zone.keys[1]).contains(&hit.pitch))
                .filter(|hit| (zone.velocities[0]..=zone.velocities[1]).contains(&hit.velocity.round()))
                .copied()
                .collect();
            mine.sort_by(|one, other| one.at.total_cmp(&other.at));
            let last = sample[0].len().saturating_sub(1);
            let mut end = zone.end.min(last);
            if self.snap && self.one_shot {
                end = snapped(&sample[0], end);
            }
            let from = zone.start.min(end);
            let heard = sample.each_ref().map(|side| {
                let mut part = side.get(from..=end).unwrap_or_default().to_vec();
                if self.reverse {
                    part.reverse();
                }
                through_kernel(&part)
            });
            let turn = zone.turn.map(|(begin, stop, back, fade)| {
                let place = |at: usize| (at.clamp(from, end) - from) as f64;
                (place(begin), place(stop), back, fade)
            });
            for (n, hit) in mine.iter().enumerate().take_while(|_| !super::stopped()) {
                let next = mine.get(n + 1).filter(|_| self.one_shot).map(|next| next.at);
                self.voice(zone, &heard, *its_rate, turn, hit, next, rate, &mut out);
            }
        }
        out
    }

    #[allow(clippy::too_many_arguments)]
    fn voice(
        &self,
        zone: &Zone,
        heard: &Stereo,
        its_rate: f64,
        turn: Option<(f64, f64, bool, f64)>,
        hit: &Hit,
        next: Option<f64>,
        rate: f64,
        out: &mut Stereo,
    ) {
        let frames = out[0].len() as i64;
        let semitones = self.transpose + zone.detune + (hit.pitch - zone.root) * zone.scale;
        let step = crate::pow(2.0, semitones / 12.0) * its_rate / rate;
        let first = whole(hit.at);
        let long = heard[0].len() as f64;
        let turn = turn.filter(|(begin, stop, ..)| stop - begin > 4.0 && !self.one_shot);
        let off = self.envelope.off(hit.long / rate);
        // How many frames it lasts: to the sample's end, or until its envelope is over.
        let ends = if turn.is_some() { f64::INFINITY } else { (long / step).ceil() };
        let count = if self.one_shot { ends } else { ends.min(((off + self.envelope.release) * rate).ceil()) };
        let count = count.min(1e15) as i64;
        let left = [next, hit.cut].into_iter().flatten().map(|at| whole(at) - first).min().filter(|left| *left < count);
        let cut = (CUT_S * rate).round().max(1.0) as i64;
        let stop = left.map_or(count, |left| count.min(left.max(0) + cut));
        let db = self.volume_db + velocity_db(self.velocity, hit.velocity);
        let level = crate::pow(10.0, db / 20.0) * zone.level;
        let sides = super::pan_gains((zone.pan + self.pan).clamp(-1.0, 1.0));
        let mut filter = self.filter.map(|(kind, steep, freq, resonance)| {
            (kind, steep, Bend::new(freq, FRAC_1_SQRT_2 * crate::pow(40.0, resonance), rate), [Svf::default(); 2])
        });
        // A filter remembers, so what came before the first frame is run too.
        let begin = if filter.is_some() { 0 } else { (-first).max(0) };
        for i in begin..stop.min(frames - first) {
            let seconds = i as f64 / rate;
            let mut by = if self.one_shot {
                let (into, to_go) = (seconds, (count - i) as f64 / rate);
                (if self.fades[0] > 0.0 { (into / self.fades[0]).min(1.0) } else { 1.0 })
                    * (if self.fades[1] > 0.0 { (to_go / self.fades[1]).min(1.0) } else { 1.0 })
            } else {
                self.envelope.at(seconds, off)
            };
            if let Some(left) = left.filter(|left| i >= *left) {
                by *= 1.0 - (i - left) as f64 / (stop - left) as f64;
            }
            let (at, fade) = around(i as f64 * step, turn);
            for side in 0..2 {
                let read = |at: f64| {
                    if at.fract() == 0.0 {
                        heard[side].get(at as usize).copied().unwrap_or(0.0)
                    } else {
                        between(&heard[side], at)
                    }
                };
                let mut sound = read(at);
                if let Some((other, part)) = fade {
                    sound = sound * (1.0 - part) + read(other) * part;
                }
                if let Some((kind, steep, bend, both)) = &mut filter {
                    for one in &mut both[..if *steep { 2 } else { 1 }] {
                        let [low, band, high] = one.step(side, sound, *bend, false);
                        sound = [low, high, band, sound - band][(*kind).clamp(0, 3) as usize];
                    }
                }
                if first + i >= 0 {
                    out[side][(first + i) as usize] += sound * by * level * sides[side];
                }
            }
        }
    }
}

/// Where in the sample a voice is that has gone so far, in one with a loop; and what is faded in there, where the loop
/// has a crossfade.
fn around(at: f64, turn: Option<(f64, f64, bool, f64)>) -> (f64, Option<(f64, f64)>) {
    let Some((begin, stop, back, fade)) = turn else { return (at, None) };
    let long = stop - begin;
    if back {
        let into = (at - begin).max(0.0) % (2.0 * long);
        return (
            if at < stop {
                at
            } else if into < long {
                begin + into
            } else {
                stop - (into - long)
            },
            None,
        );
    }
    let now = if at < stop { at } else { begin + (at - begin) % long };
    let fade = fade.min(long).min(begin);
    let over = now - (stop - fade);
    (now, (fade > 0.0 && over > 0.0).then(|| (now - long, over / fade)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn plain() -> Sampler {
        Sampler {
            zones: vec![Zone {
                file: String::new(),
                start: 0,
                end: 9999,
                root: 60.0,
                detune: 0.0,
                scale: 1.0,
                level: 1.0,
                pan: 0.0,
                keys: [0.0, 127.0],
                velocities: [0.0, 127.0],
                turn: None,
            }],
            one_shot: false,
            fades: [0.0; 2],
            envelope: Envelope {
                attack: 0.0,
                decay: 0.1,
                sustain: 0.5,
                release: 0.05,
                slopes: [0.0; 3],
                trigger: false,
            },
            reverse: false,
            snap: false,
            transpose: 0.0,
            volume_db: 0.0,
            velocity: 0.0,
            pan: 0.0,
            filter: None,
        }
    }

    fn sine() -> Stereo {
        let side: Vec<f64> = (0..10000).map(|n| (f64::from(n) * 0.05).sin()).collect();
        [side.clone(), side]
    }

    const HIT: Hit = Hit { at: 100.0, long: 8820.0, pitch: 60.0, velocity: 100.0, cut: None };

    fn peak(sound: &Stereo, from: usize, to: usize) -> f64 {
        sound[0][from..to].iter().fold(0.0, |most, sample| most.max(sample.abs()))
    }

    #[test]
    fn it_follows_its_envelope() {
        let (set, sample) = (plain(), sine());
        let made = set.play(&[(&sample, 44100.0)], &[HIT], 20000, 44100.0);
        assert_eq!(peak(&made, 0, 100), 0.0);
        assert!(peak(&made, 100, 300) > 0.9);
        assert!((peak(&made, 6000, 8800) - 0.5).abs() < 0.01);
        assert_eq!(peak(&made, 8920 + 2205 + 1, 20000), 0.0);
        // The same in two pieces, as an edit that is listened to is made.
        let later = Hit { at: HIT.at - 3000.0, ..HIT };
        let rest = set.play(&[(&sample, 44100.0)], &[later], 17000, 44100.0);
        assert!(rest[0].iter().zip(&made[0][3000..]).all(|(one, other)| (one - other).abs() < 1e-12));
    }

    #[test]
    fn a_loop_goes_on_for_as_long_as_the_note() {
        for back in [false, true] {
            let mut set = plain();
            set.zones[0].turn = Some((2000, 8000, back, 200.0));
            let long = Hit { long: 40000.0, ..HIT };
            let made = set.play(&[(&sine(), 44100.0)], &[long], 50000, 44100.0);
            assert!((peak(&made, 30000, 40000) - 0.5).abs() < 0.02);
        }
    }

    #[test]
    fn another_pad_cuts_it() {
        let cut = Hit { cut: Some(3000.0), ..HIT };
        let made = plain().play(&[(&sine(), 44100.0)], &[cut], 10000, 44100.0);
        assert!(peak(&made, 2000, 3000) > 0.5 && peak(&made, 3045, 10000) == 0.0);
    }
}
