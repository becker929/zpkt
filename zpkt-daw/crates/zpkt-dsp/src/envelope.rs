//! Automation, as Live plays it (`native.glide`, `eased`, `gate`, `mixer_gains`, and the scales they glide on).

use std::f64::consts::PI;

use serde::Deserialize;
use serde_json::Value;

use crate::Stereo;

pub const EQ_LATE_S: f64 = 220.0 / 44100.0;
const SWITCH_S: f64 = 44.0 / 44100.0;
const SMOOTH_S: [f64; 3] = [86.0 / 44100.0, 92.0 / 44100.0, 88.0 / 44100.0];
const SPEAKER_S: f64 = 75.0 / 44100.0;
const EASE_S: f64 = 176.0 / 44100.0;
const SILENT_DB: f64 = -70.0;

/// An envelope's points: a beat, and what the control is there.
pub type Events = [(f64, Value)];

/// Where a render lies in the song.
#[derive(Clone, Copy, Debug)]
pub struct Clock {
    pub rate: f64,
    pub tempo: f64,
    pub start_beat: f64,
}

impl Clock {
    /// The first whole sample at or after a beat, counted from the render's start.
    fn frame(&self, beat: f64) -> f64 {
        ((beat - self.start_beat) * 60.0 / self.tempo * self.rate - 1e-6).ceil()
    }

    /// The sample of the song that the render starts at.
    pub fn song_frame(&self) -> u64 {
        (self.start_beat * 60.0 / self.tempo * self.rate).round().max(0.0) as u64
    }

    fn frame_in(&self, beat: f64, frames: usize) -> usize {
        self.frame(beat).clamp(0.0, frames as f64) as usize
    }

    fn samples(&self, seconds: f64) -> usize {
        (seconds * self.rate).round_ties_even().max(1.0) as usize
    }
}

pub fn number(value: &Value) -> f64 {
    value.as_f64().unwrap_or_else(|| f64::from(u8::from(value.as_bool().unwrap_or(false))))
}

fn same(one: &Value, other: &Value) -> bool {
    one == other || (!one.is_string() && !other.is_string() && number(one) == number(other))
}

/// A switch's or a choice's envelope as (frame, value) from frame 0 on: each point holds until the next.
pub fn held(events: &Events, frames: usize, clock: Clock) -> Vec<(usize, Value)> {
    let mut out: Vec<(usize, Value)> = Vec::new();
    for (beat, value) in events {
        let at = clock.frame_in(*beat, frames);
        match out.last_mut() {
            Some(last) if last.0 == at => last.1 = value.clone(), // of points on one sample the last one counts
            Some(last) if same(&last.1, value) => {}
            _ => out.push((at, value.clone())),
        }
    }
    if out.is_empty() {
        out.push((0, Value::Null));
    }
    out
}

// ---- scales ---------------------------------------------------------------------------------------------------------

/// The scale that a control glides on.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Scale {
    Same,
    Db,
    Root,
    Log,
    Fader,
    Send,
    Slope,
}

const FADER_STEP: f64 = 0.0125;
const FADER_DB: [f64; 32] = [
    -65.494, -62.061, -59.474, -57.136, -54.926, -52.732, -50.606, -48.601, -46.563, -44.641, -42.787, -40.964, -39.24,
    -37.556, -35.931, -34.385, -32.891, -31.462, -30.096, -28.79, -27.545, -26.368, -25.252, -24.193, -23.204, -22.273,
    -21.404, -20.6, -19.857, -19.176, -18.558, -18.0,
];
const FADER_OFF: f64 = 0.00032;
const SEND_LOW_DB: [f64; 4] = [-70.0, -69.105, -67.603, FADER_DB[2] - 6.0];
const SEND_LOW_WAY: [f64; 4] = [0.0, FADER_STEP, 2.0 * FADER_STEP, 3.0 * FADER_STEP];

fn fader_way_at(n: usize) -> f64 {
    FADER_STEP * (n + 1) as f64
}

fn send_top() -> f64 {
    crate::pow(10.0, 6.0 / 20.0)
}

/// `np.interp` through `n` points.
fn between(x: f64, n: usize, xs: impl Fn(usize) -> f64, ys: impl Fn(usize) -> f64) -> f64 {
    if x < xs(0) {
        return ys(0);
    }
    let at = (0..n).rev().find(|&i| xs(i) <= x).unwrap_or(0);
    if at == n - 1 || xs(at) == x {
        return ys(at);
    }
    along((ys(at + 1) - ys(at)) / (xs(at + 1) - xs(at)), x - xs(at), ys(at))
}

/// `slope * far + from`, rounded as `np.interp` rounds it: once in the numpy that is made for Apple's processors (its
/// machine code has `fmadd` there), and twice elsewhere.
pub fn along(slope: f64, far: f64, from: f64) -> f64 {
    if cfg!(target_arch = "aarch64") { slope.mul_add(far, from) } else { slope * far + from }
}

fn fader_way(gain: f64) -> f64 {
    if gain <= FADER_OFF {
        return 0.0;
    }
    let level = 20.0 * gain.max(1e-9).log10();
    if level >= -18.0 {
        (level + 34.0) / 40.0
    } else if level < FADER_DB[0] {
        FADER_STEP * gain / crate::pow(10.0, FADER_DB[0] / 20.0)
    } else {
        between(level, 32, |i| FADER_DB[i], fader_way_at)
    }
}

fn fader_gain(way: f64) -> f64 {
    if way >= 0.4 {
        crate::pow(10.0, (40.0 * way - 34.0) / 20.0)
    } else if way < FADER_STEP {
        crate::pow(10.0, FADER_DB[0] / 20.0) * way.max(0.0) / FADER_STEP
    } else {
        crate::pow(10.0, between(way, 32, fader_way_at, |i| FADER_DB[i]) / 20.0)
    }
}

fn send_way(gain: f64) -> f64 {
    let level = 20.0 * gain.max(1e-9).log10();
    if level < SEND_LOW_DB[3] {
        between(level, 4, |i| SEND_LOW_DB[i], |i| SEND_LOW_WAY[i])
    } else {
        fader_way(gain * send_top())
    }
}

fn send_gain(way: f64) -> f64 {
    if way <= 0.0 {
        0.0
    } else if way < SEND_LOW_WAY[3] {
        crate::pow(10.0, between(way, 4, |i| SEND_LOW_WAY[i], |i| SEND_LOW_DB[i]) / 20.0)
    } else {
        fader_gain(way) / send_top()
    }
}

impl Scale {
    /// Where the control stands for a value.
    pub fn to(self, value: f64) -> f64 {
        match self {
            Scale::Same => value,
            Scale::Db => 20.0 * value.max(crate::pow(10.0, SILENT_DB / 20.0)).log10(),
            Scale::Root => value.sqrt(),
            Scale::Log => value.ln(),
            Scale::Fader => fader_way(value),
            Scale::Send => send_way(value),
            Scale::Slope => 1.0 - 1.0 / value,
        }
    }

    /// The other direction.
    pub fn back(self, stands: f64) -> f64 {
        match self {
            Scale::Same => stands,
            Scale::Db if stands <= SILENT_DB => 0.0,
            Scale::Db => crate::pow(10.0, stands / 20.0),
            Scale::Root => stands * stands,
            Scale::Log => stands.exp(),
            Scale::Fader => fader_gain(stands),
            Scale::Send => send_gain(stands),
            Scale::Slope => 1.0 / (1.0 - stands),
        }
    }
}

// ---- numbers that glide ---------------------------------------------------------------------------------------------

/// A number's envelope, sample by sample: straight lines between its points on the control's scale, smoothed by two
/// averages around each point, `late` seconds behind.
pub fn glide(events: &Events, frames: usize, clock: Clock, scale: Scale, late: f64) -> Vec<f64> {
    let [first, second, lead] = SMOOTH_S.map(|seconds| clock.samples(seconds));
    let mut beats: Vec<f64> = events.iter().map(|event| event.0).collect();
    let values: Vec<f64> = events.iter().map(|event| scale.to(number(&event.1))).collect();
    for i in 1..beats.len() {
        beats[i] = beats[i].max(beats[i - 1] + 1e-9); // two points on one beat are a jump
    }
    let window: Vec<f64> = {
        let (one, other) = (1.0 / first as f64, 1.0 / second as f64);
        (0..first + second - 1)
            .map(|n| (n.min(first - 1).min(second - 1).min(first + second - 2 - n) + 1) as f64 * (one * other))
            .collect()
    };
    let pad = (first + second) as f64;
    let mut point = 0;
    let mut line = |n: usize| {
        let sample = n as f64 - pad;
        let at = clock.start_beat + (sample - late * clock.rate) * clock.tempo / 60.0 / clock.rate;
        while point + 1 < beats.len() && beats[point + 1] <= at {
            point += 1;
        }
        if at <= beats[point] || point + 1 == beats.len() {
            return values[point];
        }
        let slope = (values[point + 1] - values[point]) / (beats[point + 1] - beats[point]);
        slope * (at - beats[point]) + values[point]
    };
    // The full convolution from `pad + lead` on: sample k of it is under the window that ends at k.
    let reach = window.len();
    let from = first + second + lead;
    let mut drawn: Vec<f64> = (0..from + frames).map(&mut line).collect();
    drawn.shrink_to_fit();
    let mut out = Vec::with_capacity(frames);
    let mut alike = drawn[from + 1 - reach..from].iter().rev().take_while(|x| **x == drawn[from - 1]).count();
    let mut flat: Option<f64> = None; // what a line that does not move comes out as
    for k in from..from + frames {
        alike = if drawn[k] == drawn[k - 1] { alike + 1 } else { 1 };
        if alike < reach {
            flat = None;
        }
        out.push(flat.unwrap_or_else(|| {
            let made = scale.back(dot(&drawn[k + 1 - reach..=k], &window));
            if alike >= reach {
                flat = Some(made);
            }
            made
        }));
    }
    out
}

/// The window is the same from both ends, so it need not be turned round.
fn dot(sound: &[f64], window: &[f64]) -> f64 {
    let mut lanes = [0.0; 8];
    let ((blocks, rest), (windows, last)) = (sound.as_chunks::<8>(), window.as_chunks::<8>());
    for (block, window) in blocks.iter().zip(windows) {
        for (lane, (x, w)) in lanes.iter_mut().zip(block.iter().zip(window)) {
            *lane += x * w;
        }
    }
    lanes.iter().sum::<f64>() + rest.iter().zip(last).map(|(x, w)| x * w).sum::<f64>()
}

/// A number of the Compressor's as its envelope moves it. Live hears of every point 176 samples before the first whole
/// sample at or after it, and takes 352 samples over it.
pub fn eased(events: &Events, frames: usize, clock: Clock, scale: Scale) -> Vec<f64> {
    let half = clock.samples(EASE_S) as f64;
    let times: Vec<f64> =
        events.iter().map(|event| (event.0 - clock.start_beat) * 60.0 / clock.tempo * clock.rate).collect();
    let values: Vec<f64> = events.iter().map(|event| scale.to(number(&event.1))).collect();
    let heard: Vec<f64> = times.iter().map(|time| (time - 1e-6).ceil() - half).collect();
    let mut out = vec![values[0]; frames];
    for i in 0..events.len() {
        let first = heard[i].max(0.0) as usize;
        if first >= frames {
            break;
        }
        let until = heard.get(i + 1).map_or(frames, |next| (next.max(0.0) as usize).min(frames));
        let jump = i > 0 && events[i].0 == events[i - 1].0;
        let leaves = i + 1 < events.len() && events[i + 1].0 != events[i].0 && values[i + 1] != values[i];
        for (n, sample) in out.iter_mut().enumerate().take(until).skip(first) {
            let since = n as f64 - heard[i];
            *sample = if jump {
                let x = (since / (2.0 * half)).clamp(0.0, 1.0);
                let way = if x < 0.5 { 2.0 * x * x } else { 1.0 - 2.0 * ((1.0 - x) * (1.0 - x)) };
                values[i - 1] + (values[i] - values[i - 1]) * way
            } else {
                values[i]
            };
            if leaves {
                let slope = (values[i + 1] - values[i]) / (times[i + 1] - times[i]);
                let early = since < 2.0 * half;
                *sample += if early { slope * since * since / (4.0 * half) } else { slope * (since - half) };
            }
        }
    }
    out.iter_mut().for_each(|sample| *sample = scale.back(*sample));
    out
}

// ---- switches -------------------------------------------------------------------------------------------------------

/// A device's own switch as the song goes: the frames that the device runs on, as stretches, and how much of it is
/// heard on every frame. `fade_s`: the seconds that it comes and goes in, where that isn't Live's own time.
pub fn gate(
    events: &Events,
    frames: usize,
    clock: Clock,
    fade_s: Option<f64>,
) -> (Vec<std::ops::Range<usize>>, Vec<f64>) {
    let length = clock.samples(fade_s.unwrap_or(SWITCH_S));
    let curve = |n: usize| (1.0 - (PI * n as f64 / length as f64).cos()) / 2.0;
    let mut weight = vec![0.0; frames];
    let mut runs = vec![false; frames];
    let flips = held(events, frames, clock);
    for (i, (at, on)) in flips.iter().enumerate() {
        let (at, until) = (*at, flips.get(i + 1).map_or(frames, |next| next.0));
        if number(on) != 0.0 {
            weight[at..until].fill(1.0);
            runs[at..until].fill(true);
            if i > 0 {
                (0..length.min(until - at)).for_each(|n| weight[at + n] = curve(n));
            }
        } else if i > 0 {
            for n in 0..length.min(frames - at) {
                weight[at + n] = weight[at + n].max(1.0 - curve(n));
                runs[at + n] = true;
            }
        }
    }
    let mut stretches: Vec<std::ops::Range<usize>> = Vec::new();
    for frame in (0..frames).filter(|&frame| runs[frame]) {
        match stretches.last_mut() {
            Some(last) if last.end == frame => last.end += 1,
            _ => stretches.push(frame..frame + 1),
        }
    }
    (stretches, weight)
}

#[derive(Debug, Default, Deserialize)]
pub struct MixerMoves {
    #[serde(default)]
    pub volume: Vec<(f64, Value)>,
    #[serde(default)]
    pub pan: Vec<(f64, Value)>,
    #[serde(default)]
    pub on: Vec<(f64, Value)>,
}

/// A track's fader, balance and switch as their envelopes move them: the gain of each side, sample by sample.
pub fn mixer_gains(moves: &MixerMoves, volume: f64, pan: f64, frames: usize, clock: Clock) -> Stereo {
    let mut gain = if moves.volume.is_empty() {
        vec![volume; frames]
    } else {
        glide(&moves.volume, frames, clock, Scale::Fader, 0.0)
    };
    if !moves.on.is_empty() {
        let heard = heard(&moves.on, frames, clock);
        gain.iter_mut().zip(heard).for_each(|(gain, heard)| *gain *= heard);
    }
    let place = |pan: f64| {
        let angle = (pan + 1.0) * PI / 4.0;
        (angle.cos(), angle.sin())
    };
    let root = 2f64.sqrt();
    let places: Vec<(f64, f64)> = if moves.pan.is_empty() {
        vec![place(pan)]
    } else {
        glide(&moves.pan, frames, clock, Scale::Same, 0.0).into_iter().map(place).collect()
    };
    let of = |frame: usize| if places.len() == 1 { places[0] } else { places[frame] };
    [
        gain.iter().enumerate().map(|(i, gain)| gain * root * of(i).0).collect(),
        gain.iter().enumerate().map(|(i, gain)| gain * root * of(i).1).collect(),
    ]
}

/// The track's switch: a straight fade of 75 samples, the first step on the first whole sample at or after the beat.
fn heard(events: &Events, frames: usize, clock: Clock) -> Vec<f64> {
    let length = clock.samples(SPEAKER_S);
    let mut flips: Vec<(usize, bool)> = Vec::new();
    for (beat, value) in events {
        let on = number(value) != 0.0;
        if flips.last().is_none_or(|last| last.1 != on) {
            flips.push((clock.frame_in(*beat, frames), on));
        }
    }
    let mut out = vec![0.0; frames];
    for (i, &(at, on)) in flips.iter().enumerate() {
        let until = flips.get(i + 1).map_or(frames, |next| next.0);
        out[at..until].fill(if on { 1.0 } else { 0.0 });
        if i > 0 {
            for n in 0..length.min(frames - at) {
                let ramp = (n as f64 + 1.0) / length as f64;
                out[at + n] = if on { ramp } else { out[at + n].max(1.0 - ramp) };
            }
        }
    }
    out
}
