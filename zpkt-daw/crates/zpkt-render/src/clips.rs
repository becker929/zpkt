//! A track's audio clips, placed: what they play of their files, their fades, and how two that touch are joined.

use std::path::Path;

use zpkt_base::project::{get, number, text};
use zpkt_base::{Result, Value, audio};

use crate::pool::each;
use crate::shelf::kept;
use crate::{Sound, round, silence};

pub const EDGE_FADE_S: f64 = 0.004; // Live's default fade at a clip's edge
const EDGE_STEP: usize = 32; // Live works the fade out every 32 samples and draws straight lines between
const HARD_TAIL_S: f64 = 0.001; // a clip with its fades switched off is faded out over this long after its end
const TOGETHER: usize = 4; // clips of one track that are read at once
const PAD: i64 = 64; // samples either side, so the resampler and the shift have settled where a span begins

/// The frame a clip edge at `beats` falls on: Live starts on the first whole sample at or after the beat.
pub fn clip_frame(beats: f64, tempo: f64, rate: u32) -> i64 {
    if !beats.is_finite() || !tempo.is_finite() || tempo <= 0.0 || rate == 0 {
        return 0;
    }
    let exact = beats * 60.0 / tempo * f64::from(rate) - 1e-6;
    if exact.is_finite() { exact.ceil() as i64 } else { 0 }
}

pub fn beats_to_frames(beats: f64, tempo: f64, rate: u32) -> i64 {
    if !beats.is_finite() || !tempo.is_finite() || tempo <= 0.0 || rate == 0 {
        return 0;
    }
    let exact = beats * 60.0 / tempo * f64::from(rate);
    if exact.is_finite() { round(exact) } else { 0 }
}

/// A fade-in of Live's over `length` samples: a smoothstep, exact at every 32nd sample with straight lines between.
pub fn fade_curve(length: usize) -> Vec<f32> {
    let whole = length.max(1) as f64;
    let curve = |at: usize| {
        let u = at as f64 / whole;
        3.0 * (u * u) - 2.0 * u.powf(3.0)
    };
    (0..length)
        .map(|n| {
            let from = n / EDGE_STEP * EDGE_STEP;
            let to = (from + EDGE_STEP).min(length);
            if n == from {
                return curve(from) as f32;
            }
            let slope = (curve(to) - curve(from)) / (to - from) as f64;
            zpkt_dsp::envelope::along(slope, (n - from) as f64, curve(from)) as f32
        })
        .collect()
}

/// Left and right gain of Live's stereo balance at `pan` (-1 to 1): 0 dB in the middle, +3 dB at either end.
pub fn pan_gains(pan: f64) -> (f64, f64) {
    let pan = if pan.is_finite() { pan.clamp(-1.0, 1.0) } else { 0.0 };
    let (side, angle) = (2f64.sqrt(), (pan + 1.0) * std::f64::consts::PI / 4.0);
    (angle.cos() * side, angle.sin() * side)
}

fn yes(clip: &Value, key: &str, unless: bool) -> bool {
    clip.get(key).map_or(unless, zpkt_base::project::truthy)
}

fn times(sound: &mut Sound, gain: f32) {
    sound.iter_mut().flatten().for_each(|sample| *sample *= gain);
}

/// The file's frames `first` to `last`, at `rate`, on both sides.
fn at_rate(file: &str, first: usize, last: usize, rate: u32) -> Result<Sound> {
    // libsndfile's sides one and two; a file with one has it on both.
    let (mut sides, info) = audio::read(Path::new(file), first, last)?;
    if info.rate != rate {
        sides = zpkt_soxr::resample(&sides, f64::from(info.rate), f64::from(rate))?;
    }
    sides.truncate(2);
    Ok(stereo(sides))
}

fn stereo(sides: Vec<Vec<f32>>) -> Sound {
    let mut channels = sides.into_iter();
    let left = channels.next().unwrap_or_default();
    let right = channels.next().unwrap_or_else(|| left.clone());
    [left, right]
}

/// Inclusive-exclusive frame range `[first, last)` in a file for a clip's `[from_s, to_s]` seconds.
fn clip_frame_range(from_s: f64, to_s: f64, file_rate: u32, file_frames: usize) -> (usize, usize) {
    if !from_s.is_finite() || file_rate == 0 {
        return (0, file_frames);
    }
    let its = f64::from(file_rate);
    let first = round(from_s * its).max(0) as usize;
    let first = first.min(file_frames);
    // Up to the last sample that begins before the clip's end: an end between two samples takes the one before it.
    let last = if to_s.is_finite() && to_s > from_s {
        let end = (to_s * its - 1e-6).ceil();
        if end.is_finite() && end > 0.0 { file_frames.min(end as usize) } else { 0 }
    } else {
        file_frames
    };
    (first, last.clamp(first, file_frames))
}

/// The part of the file that a plain clip plays, with the clip's gain.
pub fn read_clip(clip: &Value, rate: u32) -> Result<Sound> {
    let file = text(clip, "file");
    let info = audio::info(Path::new(file))?;
    let (first, last) = clip_frame_range(number(clip, "from_s"), number(clip, "to_s"), info.rate, info.frames);
    let numbers = [first as f64, last as f64, f64::from(rate)];
    let mut sound = Sound::clone(&*kept(file, "part", &numbers, || at_rate(file, first, last, rate))?);
    times(&mut sound, number(clip, "gain") as f32);
    Ok(sound)
}

/// What the clip's file holds just before the part that the clip plays: up to `frames` frames, fewer where the file
/// begins. Live plays it under the end of a clip that this one touches.
fn read_runup(clip: &Value, rate: u32, frames: usize) -> Result<Sound> {
    let file = text(clip, "file");
    let info = audio::info(Path::new(file))?;
    let its = f64::from(info.rate);
    let first = round(number(clip, "from_s") * its).max(0) as usize;
    let begin = first.saturating_sub((frames as f64 * its / f64::from(rate)).ceil() as usize);
    if begin == first || frames == 0 {
        return Ok(silence(0));
    }
    let mut sound = at_rate(file, begin, first, rate)?;
    for side in &mut sound {
        side.drain(..side.len().saturating_sub(frames));
    }
    times(&mut sound, number(clip, "gain") as f32);
    Ok(sound)
}

/// `frames` frames at `rate` of what the file holds from `at_s` (which may fall between two samples), run through
/// `speed` times as fast; silence where the file has ended.
fn file_span(file: &str, at_s: f64, frames: usize, rate: u32, speed: f64) -> Result<Sound> {
    let numbers = [at_s, frames as f64, f64::from(rate), speed];
    kept(file, "span", &numbers, || span_read(file, at_s, frames, rate, speed)).map(|sound| Sound::clone(&*sound))
}

fn span_read(file: &str, at_s: f64, frames: usize, rate: u32, speed: f64) -> Result<Sound> {
    let info = audio::info(Path::new(file))?;
    let (its, rate) = (f64::from(info.rate), f64::from(rate));
    let exact = at_s * its;
    let first = (exact + 1e-9).floor() as i64;
    let begin = (first - PAD).max(0);
    let stop = (info.frames as i64).min(first + (frames as f64 / rate * its * speed).ceil() as i64 + PAD);
    let mut out = silence(frames);
    if stop <= begin {
        return Ok(out);
    }
    let (mut sides, _) = audio::read(Path::new(file), begin as usize, stop as usize)?;
    let ratio = rate / (its * speed);
    if (ratio - 1.0).abs() > 1e-12 {
        sides = zpkt_soxr::resample(&sides, its * speed, rate)?;
    }
    let skip = ((first - begin) as f64 + exact - first as f64) * ratio;
    let whole = (skip + 1e-9).floor();
    let part = skip - whole;
    if part > 1e-6 {
        sides.iter_mut().for_each(|side| moved(side, part)); // the span begins between two samples
    }
    sides.truncate(2);
    let sound = stereo(sides);
    for (out, side) in out.iter_mut().zip(&sound) {
        let heard = side.get(whole as usize..).unwrap_or_default();
        let count = heard.len().min(frames);
        out[..count].copy_from_slice(&heard[..count]);
    }
    Ok(out)
}

/// A sound earlier by a part of a sample, as a phase.
fn moved(side: &mut [f32], part: f64) {
    let long = side.len();
    if long < 2 || !part.is_finite() {
        return;
    }
    let mut planner = realfft::RealFftPlanner::<f64>::new();
    let (there, back) = (planner.plan_fft_forward(long), planner.plan_fft_inverse(long));
    let mut sound: Vec<f64> = side.iter().map(|sample| f64::from(*sample)).collect();
    let mut bins = there.make_output_vec();
    if there.process(&mut sound, &mut bins).is_err() || bins.is_empty() {
        return;
    }
    let last = bins.len() - 1;
    for (n, bin) in bins.iter_mut().enumerate() {
        let turn = 2.0 * std::f64::consts::PI * (n as f64 / long as f64) * part;
        *bin *= realfft::num_complex::Complex::new(turn.cos(), turn.sin());
        if n == 0 || (n == last && long.is_multiple_of(2)) {
            bin.im = 0.0;
        }
    }
    if back.process(&mut bins, &mut sound).is_ok() {
        side.iter_mut().zip(&sound).for_each(|(sample, new)| *sample = (new / long as f64) as f32);
    }
}

/// The frames where a new sound starts (always frame 0): where the level jumps by 9 dB over the 20 ms before it, no
/// closer than 50 ms to the one before.
fn onsets(sound: &Sound, rate: u32) -> Vec<usize> {
    let hop = (rate as usize / 200).max(1);
    let count = sound[0].len().min(sound[1].len()) / hop;
    let mut out = vec![0];
    if count < 6 {
        return out;
    }
    let level: Vec<f32> = (0..count)
        .map(|n| {
            let sum: f32 = sound.iter().map(|side| pairwise(&side[n * hop..(n + 1) * hop])).sum();
            ((sum / (2 * hop) as f32).sqrt() + 1e-6).ln()
        })
        .collect();
    for i in 4..count {
        let rise = level[i] - level[i - 4..i].iter().sum::<f32>() / 4.0;
        let since = (i * hop - out[out.len() - 1]) as f64;
        if rise > 1.0 && level[i] > -8.0 && since > 0.05 * f64::from(rate) {
            let part: Vec<f32> = (i * hop..(i + 1) * hop).map(|n| sound[0][n].abs().max(sound[1][n].abs())).collect();
            let most = part.iter().copied().fold(0.0, f32::max);
            out.push(i * hop + part.iter().position(|sample| *sample > 0.01 * most).unwrap_or(0));
        }
    }
    out
}

/// The sum of the squares, as numpy adds a short row up: in blocks, so that little is lost.
fn pairwise(part: &[f32]) -> f32 {
    if part.len() > 128 {
        let half = part.len() / 2 / 8 * 8;
        return pairwise(&part[..half]) + pairwise(&part[half..]);
    }
    let (eights, rest) = part.as_chunks::<8>();
    let mut lanes = [0f32; 8];
    for eight in eights {
        lanes.iter_mut().zip(eight).for_each(|(lane, sample)| *lane += sample * sample);
    }
    let sum = ((lanes[0] + lanes[1]) + (lanes[2] + lanes[3])) + ((lanes[4] + lanes[5]) + (lanes[6] + lanes[7]));
    rest.iter().fold(sum, |sum, sample| sum + sample * sample)
}

/// A clip in Beats mode at another tempo, the way Beats mode works: nothing is stretched. The file is cut where its
/// sounds start, and each piece plays as it is from the moment its start falls on at the song's tempo.
fn sliced(clip: &Value, at_s: f64, frames: usize, rate: u32, faster: f64) -> Result<Sound> {
    let need = (frames as f64 * faster).ceil() as usize + rate as usize / 10;
    let span = file_span(text(clip, "file"), at_s, need, rate, 1.0)?;
    let mut cuts = onsets(&span, rate);
    cuts.push(need);
    let mut out = silence(frames);
    let fade = fade_curve((0.002 * f64::from(rate)) as usize);
    for cut in cuts.windows(2) {
        let (begin, end) = (cut[0], cut[1]);
        let at = round(begin as f64 / faster);
        let room = round(end as f64 / faster).min(frames as i64) - at;
        if room <= 0 {
            continue;
        }
        let (at, long) = (at as usize, (room as usize).min(end - begin));
        for (out, span) in out.iter_mut().zip(&span) {
            let mut piece = span[begin..begin + long].to_vec();
            let n = fade.len().min(piece.len());
            if end != need {
                for (sample, fade) in piece[long - n..].iter_mut().zip(&fade[fade.len() - n..]) {
                    *sample *= 1.0 - fade; // cut where the next piece starts
                }
            }
            out[at..at + long].copy_from_slice(&piece);
        }
    }
    Ok(out)
}

/// A stretched clip, at its own pitch, by Rubber Band. This is a stand-in for Live's warping, not a copy of it.
#[cfg(feature = "rubber-band")]
fn stretched(clip: &Value, at_s: f64, frames: usize, rate: u32, faster: f64) -> Result<Sound> {
    let per_s = f64::from(rate);
    let lead = at_s.min(0.05); // a little of what comes before, so the stretcher has settled where the span begins
    let need = ((frames as f64 / per_s + 0.05) * faster * per_s).ceil() as usize + (lead * per_s) as usize;
    let (file, pitch) = (text(clip, "file"), number(clip, "pitch"));
    let made = kept(file, "stretch", &[at_s, frames as f64, per_s, faster, pitch], || {
        let span = span_read(file, at_s - lead, need, rate, 1.0)?;
        let mut made = zpkt_rubberband::stretch(&span, rate, faster, pitch);
        let skip = round(lead / faster * per_s).max(0) as usize;
        for side in &mut made {
            side.drain(..skip.min(side.len()));
            side.resize(frames, 0.0);
        }
        Ok(made)
    })?;
    Ok(Sound::clone(&*made))
}

#[cfg(not(feature = "rubber-band"))]
fn stretched(clip: &Value, _at_s: f64, _frames: usize, _rate: u32, _faster: f64) -> Result<Sound> {
    let name = text(clip, "name");
    Err(format!("{name}: this zpkt was built without Rubber Band, so it cannot stretch a clip").into())
}

/// A piece of a clip whose speed changes: seconds from the piece's first frame, and the file's second that sounds there.
/// In order, from its beginning to its end.
type Way = Vec<(f64, f64)>;

/// The file's second at a beat of the clip, by its warp markers: straight between two, and on as it was past the ends.
fn second_at(marks: &[(f64, f64)], beat: f64) -> f64 {
    if marks.is_empty() {
        return 0.0;
    }
    if marks.len() == 1 || !beat.is_finite() {
        return if marks[0].0.is_finite() { marks[0].0 } else { 0.0 };
    }
    let after = marks.partition_point(|mark| mark.1 <= beat).clamp(1, marks.len() - 1);
    let ((s0, b0), (s1, b1)) = (marks[after - 1], marks[after]);
    let db = b1 - b0;
    if !db.is_finite() || db == 0.0 {
        return if s0.is_finite() { s0 } else { 0.0 };
    }
    let out = s0 + (beat - b0) * (s1 - s0) / db;
    if out.is_finite() { out } else if s0.is_finite() { s0 } else { 0.0 }
}

/// The beat of the clip at which the file begins, where the clip begins before it. None: it plays from its first beat on.
/// The clip starts at beat `at` of its own.
fn waits(clip: &Value, marks: Option<&[(f64, f64)]>, at: f64) -> Option<f64> {
    let begins = if let Some(marks) = marks {
        let after = marks.partition_point(|mark| mark.0 <= 0.0).clamp(1, marks.len() - 1);
        let ((s0, b0), (s1, b1)) = (marks[after - 1], marks[after]);
        b0 - s0 * (b1 - b0) / (s1 - s0)
    } else {
        -number(clip, "at_s") * number(clip, "bpm") / 60.0
    };
    (begins > at + 1e-6).then_some(begins)
}

/// Does a pass of this clip begin before its file does? Until 30 December 2026 it was then heard too early, so what the
/// cache has of such a clip is left behind.
pub fn waited(clip: &Value) -> bool {
    if !yes(clip, "warped", false) || !yes(clip, "free", false) {
        return false;
    }
    let (from, marks) = (number(clip, "from_s"), marks(clip));
    let first = if yes(clip, "loop", false) { from + number(clip, "rel") } else { from };
    waits(clip, marks.as_deref(), first.min(from)).is_some()
}

/// The warp markers of a clip that has more than one speed: (second of the file, beat of the clip).
fn marks(clip: &Value) -> Option<Vec<(f64, f64)>> {
    let marks: Vec<(f64, f64)> = serde_json::from_value(get(clip, "marks").clone()).ok()?;
    (marks.len() > 1).then_some(marks)
}

/// What a stretch of the clip from this beat on plays of the file.
fn way(marks: &[(f64, f64)], beat: f64, seconds: f64, tempo: f64) -> Way {
    if marks.is_empty() || !beat.is_finite() || !seconds.is_finite() || !tempo.is_finite() || tempo <= 0.0 {
        return vec![(0.0, 0.0), (seconds.max(0.0), 0.0)];
    }
    let per_s = tempo / 60.0;
    let last = beat + seconds * per_s;
    let inside = marks.iter().filter(|mark| mark.1 > beat + 1e-9 && mark.1 < last - 1e-9);
    std::iter::once((0.0, second_at(marks, beat)))
        .chain(inside.map(|(second, at)| ((at - beat) / per_s, *second)))
        .chain([(seconds, second_at(marks, last))])
        .collect()
}

/// `frames` frames of a clip along its `way`: in Re-Pitch the file runs faster and slower, in Beats each sound in it is
/// moved to its place, and in every other mode it is stretched.
fn bent(clip: &Value, way: &Way, frames: usize, rate: u32) -> Result<Sound> {
    let (file, mode) = (text(clip, "file"), get(clip, "mode").as_f64().unwrap_or_default());
    if mode == 3.0 {
        let mut out = silence(0);
        for part in way.windows(2) {
            let until = round(part[1].0 * f64::from(rate)).clamp(0, frames as i64) as usize;
            let count = until.saturating_sub(out[0].len());
            let speed = (part[1].1 - part[0].1) / (part[1].0 - part[0].0);
            if count == 0 || speed <= 0.0 {
                continue;
            }
            let late = out[0].len() as f64 / f64::from(rate) - part[0].0;
            let made = file_span(file, part[0].1 + late * speed, count, rate, speed)?;
            out.iter_mut().zip(made).for_each(|(out, made)| out.extend(made));
        }
        out.iter_mut().for_each(|side| side.resize(frames, 0.0));
        return Ok(out);
    }
    if mode == 0.0 && number(clip, "pitch") == 0.0 {
        return moved_hits(clip, way, frames, rate);
    }
    stretched_along(clip, way, frames, rate)
}

/// `sliced` along a `way`.
fn moved_hits(clip: &Value, way: &Way, frames: usize, rate: u32) -> Result<Sound> {
    let per_s = f64::from(rate);
    let (from, to) = (way[0].1, way[way.len() - 1].1);
    let need = ((to - from).max(0.0) * per_s).ceil() as usize + rate as usize / 10;
    let span = file_span(text(clip, "file"), from, need, rate, 1.0)?;
    let place = |frame: usize| {
        let second = from + frame as f64 / per_s;
        let after = way.partition_point(|part| part.1 <= second).clamp(1, way.len() - 1);
        let ((t0, s0), (t1, s1)) = (way[after - 1], way[after]);
        round((t0 + if s1 > s0 { (second - s0) * (t1 - t0) / (s1 - s0) } else { 0.0 }) * per_s).max(0) as usize
    };
    let mut cuts = onsets(&span, rate);
    cuts.push(need);
    let mut out = silence(frames);
    let fade = fade_curve((0.002 * per_s) as usize);
    for cut in cuts.windows(2) {
        let (begin, end) = (cut[0], cut[1]);
        let (at, until) = (place(begin), if end == need { frames } else { place(end).min(frames) });
        let long = until.saturating_sub(at).min(end - begin);
        for (out, span) in out.iter_mut().zip(&span) {
            let n = if end == need { 0 } else { fade.len().min(long) };
            for (k, sample) in span[begin..begin + long].iter().enumerate() {
                let left = long - k; // cut where the next one starts
                let by = if left <= n { 1.0 - fade[fade.len() - left] } else { 1.0 };
                out[at + k] = sample * by;
            }
        }
    }
    Ok(out)
}

#[cfg(feature = "rubber-band")]
fn stretched_along(clip: &Value, way: &Way, frames: usize, rate: u32) -> Result<Sound> {
    let per_s = f64::from(rate);
    let (file, pitch) = (text(clip, "file"), number(clip, "pitch"));
    let first = (way[1].1 - way[0].1) / (way[1].0 - way[0].0); // how fast the file runs at the beginning
    let lead = way[0].1.min(0.05); // of the file, so that the stretcher has settled
    let before = if first > 0.0 { lead / first } else { 0.0 };
    let mut numbers = vec![frames as f64, per_s, pitch];
    numbers.extend(way.iter().flat_map(|(at, second)| [*at, *second]));
    let made = kept(file, "bent", &numbers, || {
        let (from, to) = (way[0].1 - lead, way[way.len() - 1].1 + 0.05);
        let need = ((to - from) * per_s).ceil().max(1.0) as usize;
        let span = span_read(file, from, need, rate, 1.0)?;
        let along: Vec<(f64, f64)> = [(-before, from)]
            .iter()
            .chain(way)
            .map(|(at, second)| ((second - from) * per_s, at * per_s))
            .fold(Vec::new(), |mut along, one| {
                if along.last().is_none_or(|last: &(f64, f64)| one.0 > last.0 && one.1 > last.1) {
                    along.push(one);
                }
                along
            });
        let made = zpkt_rubberband::stretch_along(&span, rate, pitch, &along, frames);
        Ok(made)
    })?;
    Ok(Sound::clone(&*made))
}

#[cfg(not(feature = "rubber-band"))]
fn stretched_along(clip: &Value, _way: &Way, _frames: usize, _rate: u32) -> Result<Sound> {
    stretched(clip, 0.0, 0, 0, 1.0)
}

/// `frames` frames of a clip that is played without being exact to the sample, from the first whole sample at or after
/// its start, with its gain: a clip at another pitch, or a warped one, looped or not. The frames past the clip's end are
/// what the file holds next.
fn free_clip(clip: &Value, rate: u32, tempo: f64, frames: usize) -> Result<Sound> {
    let per_s = f64::from(rate);
    let (begins, file) = (number(clip, "start"), text(clip, "file"));
    let start = begins * 60.0 / tempo * per_s;
    let late = (clip_frame(begins, tempo, rate) as f64 - start) / per_s; // seconds of it gone at the first sample
    let gain = number(clip, "gain") as f32;
    if !yes(clip, "warped", false) {
        let speed = zpkt_dsp::pow(2.0, number(clip, "pitch") / 12.0);
        let mut sound = file_span(file, number(clip, "from_s") + late * speed, frames, rate, speed)?;
        times(&mut sound, gain);
        return Ok(sound);
    }
    let marks = marks(clip);
    let (beat, bpm) = (60.0 / tempo, number(clip, "bpm"));
    let faster = tempo / bpm; // seconds of the file in a second of the song: 1 unless the clip is stretched
    let looped = yes(clip, "loop", false);
    let mut out = silence(frames);
    let from = number(clip, "from_s");
    let mut at = from + if looped { number(clip, "rel") } else { 0.0 }; // in the clip's own beats
    let mut gone = 0.0; // seconds of the clip before this pass of its loop; frame f sounds at `late` + f / rate
    let mut frame = 0;
    while frame < frames {
        let left = if looped { (number(clip, "to_s") - at) * beat } else { f64::INFINITY };
        let until = if looped { frames.min(((gone + left - late) * per_s - 1e-6).ceil() as usize) } else { frames };
        let until = until.max(frame + 1);
        let mut into = late + frame as f64 / per_s - gone; // the pass has run this long at its first whole sample
        if let Some(begins) = waits(clip, marks.as_deref(), at + into / beat) {
            // Nothing is heard until the file begins.
            frame = until.min(frame + (((begins - at) * beat - into) * per_s - 1e-6).ceil().max(0.0) as usize);
            into = late + frame as f64 / per_s - gone;
        }
        if frame == until {
            gone += left;
            at = from;
            continue;
        }
        let begin = number(clip, "at_s") + at * 60.0 / bpm + into * faster;
        let piece = if let Some(marks) = &marks {
            let seconds = (until - frame) as f64 / per_s;
            bent(clip, &way(marks, at + into / beat, seconds, tempo), until - frame, rate)?
        } else if yes(clip, "stretch", false) {
            let beats = get(clip, "mode").as_f64() == Some(0.0) && number(clip, "pitch") == 0.0;
            let stand_in = if beats { sliced } else { stretched };
            stand_in(clip, begin, until - frame, rate, faster)?
        } else {
            file_span(file, begin, until - frame, rate, 1.0)?
        };
        for (out, piece) in out.iter_mut().zip(&piece) {
            out[frame..until].copy_from_slice(piece);
        }
        gone += left;
        (frame, at) = (until, from);
    }
    times(&mut out, gain);
    Ok(out)
}

fn add(out: &mut Sound, data: &Sound, at: i64) {
    let skip = if at < 0 { usize::try_from(at.unsigned_abs()).unwrap_or(usize::MAX) } else { 0 };
    let at = at.max(0) as usize;
    for (out, data) in out.iter_mut().zip(data) {
        let room = out.len().saturating_sub(at);
        let heard = data.get(skip..).unwrap_or_default();
        if room > 0 {
            out[at..].iter_mut().zip(heard).for_each(|(out, sample)| *out += sample);
        }
    }
}

/// The clips of a job on `frames` frames of silence that begin at beat `start`.
pub fn placed(clips: &[Value], start: f64, frames: usize, tempo: f64, rate: u32) -> Result<Sound> {
    let mut out = silence(frames);
    let heard: Vec<(&Value, usize)> =
        clips.iter().filter_map(|clip| Some((clip, heard(clip, start, frames, tempo, rate)?))).collect();
    // Read side by side, some at a time, and laid down one after the other, as a clip can meet the one before it.
    for some in heard.chunks(4 * TOGETHER) {
        let read = each(TOGETHER, some.to_vec(), |(clip, room)| played(clip, room, tempo, rate));
        for ((clip, room), data) in some.iter().zip(read) {
            place(&mut out, clip, *room, data?, (start, tempo, rate))?;
        }
    }
    Ok(out)
}

/// The frames between a clip's start and its end, or nothing where not even its fades are heard in these frames.
fn heard(clip: &Value, start: f64, frames: usize, tempo: f64, rate: u32) -> Option<usize> {
    let first = clip_frame(number(clip, "start"), tempo, rate);
    let at = first.saturating_sub(clip_frame(start, tempo, rate));
    let room = clip_frame(number(clip, "end"), tempo, rate).saturating_sub(first);
    let limit = i64::try_from(frames).unwrap_or(i64::MAX).saturating_add(i64::from(rate));
    let out = at > limit || at.saturating_add(room) < -i64::from(rate);
    (!out).then_some(room.max(0) as usize)
}

/// The fade after a clip's end, where its fades are switched off (none where another clip starts there).
fn hard_tail(clip: &Value, rate: u32) -> Vec<f32> {
    fade_curve(if yes(clip, "met", false) { 0 } else { (HARD_TAIL_S * f64::from(rate)) as usize })
}

/// What a clip plays, before its fades.
fn played(clip: &Value, room: usize, tempo: f64, rate: u32) -> Result<Sound> {
    if !yes(clip, "free", false) {
        return read_clip(clip, rate);
    }
    let more = if yes(clip, "fades", true) { 0 } else { hard_tail(clip, rate).len() };
    free_clip(clip, rate, tempo, room + more)
}

/// Apply a hard-tail fade-out starting at `room` (safe even if a channel is shorter than `room`).
fn apply_hard_tail(data: &mut Sound, room: usize, tail: &[f32]) {
    for side in data {
        if let Some(after) = side.get_mut(room..) {
            after.iter_mut().zip(tail).for_each(|(sample, t)| *sample *= 1.0 - t);
        }
    }
}

/// Apply a fade-out curve starting at frame `begin`, zeroing any samples past the end of `fade`.
fn apply_fade_out(data: &mut Sound, begin: usize, fade: &[f32]) {
    for side in data {
        for (n, sample) in side.iter_mut().skip(begin).enumerate() {
            *sample = fade.get(n).map_or(0.0, |f| *sample * (1.0 - f));
        }
    }
}

/// Synthesize the crossfade run-up buffer from pre-clip samples, ramping any missing leading samples from 0.
fn build_runup_ramp(before: &Sound, first: [f32; 2], count: usize, fade: &[f32]) -> Sound {
    let mut sound = silence(count);
    for ((dst, src), fallback) in sound.iter_mut().zip(before).zip(first) {
        let have = src.len().min(count);
        let missing = count - have;
        let kept = &src[src.len() - have..];
        dst[missing..].copy_from_slice(kept);
        let target = kept.first().copied().unwrap_or(fallback);
        if missing > 0 {
            for (n, sample) in dst[..missing].iter_mut().enumerate() {
                *sample = target * (n as f32 / missing as f32);
            }
        }
        dst.iter_mut().zip(fade).for_each(|(sample, f)| *sample *= f);
    }
    sound
}

/// The clip's sound into the track's, with its fades.
fn place(out: &mut Sound, clip: &Value, room: usize, mut data: Sound, clock: (f64, f64, u32)) -> Result<()> {
    let (start, tempo, rate) = clock;
    let per_s = f64::from(rate);
    let (begins, ends) = (number(clip, "start"), number(clip, "end"));
    let first = clip_frame(begins, tempo, rate);
    let at = first - clip_frame(start, tempo, rate);
    let free = yes(clip, "free", false);
    if free && !yes(clip, "fades", true) {
        // Fades switched off: it starts at once, and what the file holds next fades out after its end (unless another
        // clip starts there: then it stops at once too).
        let tail = hard_tail(clip, rate);
        apply_hard_tail(&mut data, room, &tail);
        add(out, &data, at);
        return Ok(());
    }
    let fade = fade_curve((EDGE_FADE_S * per_s) as usize);
    let (edge_in, edge_out, butt) = (yes(clip, "edge_in", true), yes(clip, "edge_out", true), yes(clip, "butt", false));
    if butt && edge_in && !data[0].is_empty() && !data[1].is_empty() && !free {
        run_up(out, clip, [data[0][0], data[1][0]], at, (start, tempo, rate))?;
    }
    data.iter_mut().for_each(|side| side.truncate(room));
    let long = data[0].len().min(data[1].len());
    let n = fade.len().min(long / 2);
    let drawn = |key: &str| fade_curve((number(clip, key).max(0.0) * per_s) as usize);
    // The first sample at or after (the clip's exact end - the fade's length), counted from the clip's start.
    let fades_from = |seconds: f64| {
        if !ends.is_finite() || !tempo.is_finite() || tempo <= 0.0 || !seconds.is_finite() {
            return 0;
        }
        (ends * 60.0 / tempo * per_s - seconds * per_s - 1e-6).ceil() as i64 - first
    };
    if !edge_in {
        // A fade drawn on the clip: from nothing on the clip's first sample, inside the clip.
        let drawn = drawn("fade_in");
        data.iter_mut().for_each(|side| side.iter_mut().zip(&drawn).for_each(|(sample, fade)| *sample *= fade));
    } else if !butt {
        data.iter_mut().for_each(|side| side[..n].iter_mut().zip(&fade).for_each(|(sample, fade)| *sample *= fade));
    }
    // A fade out belongs to the clip's end, not to the file's: a file that stops a sample short of the clip is faded
    // all the same.
    if !edge_out {
        let drawn = drawn("fade_out");
        apply_fade_out(&mut data, fades_from(number(clip, "fade_out")).max(0) as usize, &drawn);
    } else if n > 0 {
        let begin = fades_from(EDGE_FADE_S);
        if n == fade.len() && begin >= 0 && begin as usize + n <= room {
            apply_fade_out(&mut data, begin as usize, &fade);
        } else if long == room {
            // Shorter than two fades: not measured, they meet in its middle.
            for side in &mut data {
                let last = side[room - n..].iter_mut().zip(&fade[fade.len() - n..]);
                last.for_each(|(sample, fade)| *sample *= 1.0 - fade);
            }
        }
    }
    add(out, &data, at);
    Ok(())
}

/// Live crossfades two clips that touch, in the 4 ms before the seam: while the earlier clip fades out, the later one's
/// file fades in, from what it holds before the clip's first sample. Where the file begins inside those 4 ms, a straight
/// ramp from nothing up to the file's first sample stands for what is missing.
fn run_up(out: &mut Sound, clip: &Value, first: [f32; 2], at: i64, clock: (f64, f64, u32)) -> Result<()> {
    let (start, tempo, rate) = clock;
    let fade = fade_curve((EDGE_FADE_S * f64::from(rate)) as usize);
    let exact = number(clip, "start") * 60.0 / tempo * f64::from(rate);
    let begin = (exact - EDGE_FADE_S * f64::from(rate) - 1e-6).ceil() as i64 - clip_frame(start, tempo, rate);
    let count = at - begin; // the fade's length, or one more: the earlier clip's fade can end a sample early
    if count <= 0 {
        return Ok(());
    }
    let count = count as usize;
    let before = read_runup(clip, rate, count)?;
    let mut sound = build_runup_ramp(&before, first, count, &fade);
    // Not past the clip's own first sample.
    let last = (at.min(out[0].len() as i64) - begin).clamp(0, count as i64) as usize;
    sound.iter_mut().for_each(|side| side.truncate(last));
    add(out, &sound, begin);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    struct Rng(u64);

    impl Rng {
        fn new(seed: u64) -> Self {
            Self(seed)
        }

        fn next_u64(&mut self) -> u64 {
            self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
            let mut z = self.0;
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
            z ^ (z >> 31)
        }

        fn usize(&mut self, max: usize) -> usize {
            if max == 0 { 0 } else { (self.next_u64() as usize) % max }
        }

        fn bool(&mut self) -> bool {
            self.next_u64() & 1 == 1
        }

        fn i64_edge(&mut self) -> i64 {
            match self.usize(10) {
                0 => 0,
                1 => -1,
                2 => 1,
                3 => i64::MIN,
                4 => i64::MAX,
                5 => -100,
                6 => 100,
                _ => (self.next_u64() as i64) % 512,
            }
        }

        fn f64(&mut self) -> f64 {
            match self.usize(16) {
                0 => 0.0,
                1 => -0.0,
                2 => f64::NAN,
                3 => f64::INFINITY,
                4 => f64::NEG_INFINITY,
                5 => f64::MIN_POSITIVE,
                6 => f64::MAX,
                7 => -f64::MAX,
                8 => -1.0,
                9 => 1.0,
                10 => 120.0,
                _ => {
                    let bits = self.next_u64();
                    if self.bool() { f64::from_bits(bits) } else { ((bits as i64 % 20_000) as f64) / 100.0 }
                }
            }
        }

        fn f32(&mut self) -> f32 {
            match self.usize(12) {
                0 => 0.0,
                1 => 1.0,
                2 => -1.0,
                3 => f32::NAN,
                4 => f32::INFINITY,
                5 => f32::NEG_INFINITY,
                _ => ((self.next_u64() as i64 % 2000) as f32) / 1000.0,
            }
        }

        fn sound(&mut self, max_len: usize) -> Sound {
            let l_len = self.usize(max_len);
            let r_len = if self.bool() { l_len } else { self.usize(max_len) };
            let left = (0..l_len).map(|_| self.f32()).collect();
            let right = (0..r_len).map(|_| self.f32()).collect();
            [left, right]
        }
    }

    #[test]
    fn clip_frame_and_pan_gains_handle_normal_and_invalid_inputs() {
        assert_eq!(clip_frame(2.0, 120.0, 48_000), 48_000);
        assert_eq!(beats_to_frames(2.0, 120.0, 48_000), 48_000);
        assert_eq!(clip_frame(1.0, 0.0, 48_000), 0);
        assert_eq!(clip_frame(f64::NAN, 120.0, 48_000), 0);
        assert_eq!(beats_to_frames(1.0, -10.0, 48_000), 0);

        let (l, r) = pan_gains(0.0);
        assert!((l - 1.0).abs() < 1e-12 && (r - 1.0).abs() < 1e-12);
        let (l_nan, r_nan) = pan_gains(f64::NAN);
        assert!((l_nan - 1.0).abs() < 1e-12 && (r_nan - 1.0).abs() < 1e-12);
        let (l_hi, r_hi) = pan_gains(10.0);
        assert!(l_hi >= 0.0 && r_hi >= 0.0 && (r_hi - 2f64.sqrt()).abs() < 1e-12);
    }

    #[test]
    fn stereo_takes_first_two_channels_and_duplicates_mono() {
        assert_eq!(stereo(vec![]), [Vec::<f32>::new(), Vec::<f32>::new()]);
        assert_eq!(stereo(vec![vec![1.0, 2.0]]), [vec![1.0, 2.0], vec![1.0, 2.0]]);
        assert_eq!(
            stereo(vec![vec![1.0], vec![2.0], vec![3.0]]),
            [vec![1.0], vec![2.0]]
        );
    }

    #[test]
    fn clip_frame_range_always_returns_valid_bounds() {
        assert_eq!(clip_frame_range(0.0, 1.0, 48_000, 96_000), (0, 48_000));
        assert_eq!(clip_frame_range(5.0, 1.0, 48_000, 96_000), (96_000, 96_000));
        assert_eq!(clip_frame_range(f64::NAN, 1.0, 48_000, 96_000), (0, 96_000));
        assert_eq!(clip_frame_range(-1.0, 0.5, 48_000, 10_000), (0, 10_000));
    }

    #[test]
    fn second_at_and_way_guard_empty_singleton_and_duplicate_beats() {
        assert_eq!(second_at(&[], 1.0), 0.0);
        assert_eq!(second_at(&[(2.5, 4.0)], 1.0), 2.5);
        assert_eq!(second_at(&[(1.0, 2.0), (3.0, 2.0)], 2.0), 1.0);
        assert!((second_at(&[(0.0, 0.0), (1.0, 2.0)], 1.0) - 0.5).abs() < 1e-12);

        let w = way(&[(0.0, 0.0), (1.0, 2.0)], 0.0, 0.5, 120.0);
        assert_eq!(w.len(), 2);
        assert_eq!(w[0], (0.0, 0.0));
        assert!((w[1].0 - 0.5).abs() < 1e-12 && (w[1].1 - 0.5).abs() < 1e-12);

        let bad = way(&[(0.0, 0.0), (1.0, 2.0)], 0.0, 1.0, 0.0);
        assert_eq!(bad, vec![(0.0, 0.0), (1.0, 0.0)]);
    }

    #[test]
    fn add_moved_onsets_and_runup_ramp_never_panic_on_edge_cases() {
        let mut out = silence(4);
        let data = [vec![1.0, 2.0], vec![3.0, 4.0]];
        add(&mut out, &data, i64::MIN);
        assert_eq!(out, silence(4));

        add(&mut out, &data, -1);
        assert_eq!(out, [vec![2.0, 0.0, 0.0, 0.0], vec![4.0, 0.0, 0.0, 0.0]]);

        let mut empty: Vec<f32> = Vec::new();
        moved(&mut empty, 0.5);
        let mut one = vec![1.0];
        moved(&mut one, f64::NAN);
        assert_eq!(one, vec![1.0]);

        // Ragged stereo channels must not panic in onsets.
        let ragged = [vec![0.0; 512], vec![0.0; 12]];
        assert_eq!(onsets(&ragged, 48_000), vec![0]);

        // Run-up ramp when `before` is longer than `count` or ragged must not panic.
        let fade = fade_curve(4);
        let before = [vec![0.5; 10], vec![0.25; 2]];
        let ramp = build_runup_ramp(&before, [1.0, 1.0], 4, &fade);
        assert_eq!(ramp[0].len(), 4);
        assert_eq!(ramp[1].len(), 4);
    }

    #[test]
    fn fuzz_all_clips_pure_helpers() {
        let mut rng = Rng::new(0x5a50_4b54_1999_0005);

        // 1. clip_frame + beats_to_frames + pan_gains + fade_curve (1,000 iterations)
        for _ in 0..1_000 {
            let beats = rng.f64();
            let tempo = rng.f64();
            let rate = [0, 8_000, 44_100, 48_000, 96_000][rng.usize(5)];
            let _ = clip_frame(beats, tempo, rate);
            let _ = beats_to_frames(beats, tempo, rate);

            let (l, r) = pan_gains(rng.f64());
            assert!(l.is_finite() && r.is_finite());
            assert!(l >= -1e-12 && r >= -1e-12);

            let len = rng.usize(160);
            let curve = fade_curve(len);
            assert_eq!(curve.len(), len);
            assert!(curve.iter().all(|v| v.is_finite() && *v >= -1e-6 && *v <= 1.0 + 1e-6));
        }

        // 2. stereo + clip_frame_range + add + apply_hard_tail + apply_fade_out + build_runup_ramp (1,000 iterations)
        for _ in 0..1_000 {
            let n_ch = rng.usize(5);
            let channels: Vec<Vec<f32>> =
                (0..n_ch).map(|_| (0..rng.usize(16)).map(|_| rng.f32()).collect()).collect();
            let st = stereo(channels);
            if n_ch == 1 {
                assert_eq!(st[0].len(), st[1].len());
            }

            let file_frames = rng.usize(200_000);
            let file_rate = [0, 44_100, 48_000][rng.usize(3)];
            let (first, last) = clip_frame_range(rng.f64(), rng.f64(), file_rate, file_frames);
            assert!(first <= last && last <= file_frames);

            let mut out = rng.sound(64);
            let data = rng.sound(64);
            add(&mut out, &data, rng.i64_edge());

            let tail = fade_curve(rng.usize(32));
            let mut d1 = rng.sound(48);
            apply_hard_tail(&mut d1, rng.usize(64), &tail);
            apply_fade_out(&mut d1, rng.usize(64), &tail);

            let count = rng.usize(64);
            let fade = fade_curve(rng.usize(64));
            let ramp = build_runup_ramp(&data, [rng.f32(), rng.f32()], count, &fade);
            assert_eq!(ramp[0].len(), count);
            assert_eq!(ramp[1].len(), count);
        }

        // 3. second_at + way + heard + hard_tail (1,000 iterations)
        for _ in 0..1_000 {
            let n = rng.usize(6);
            let mut marks: Vec<(f64, f64)> = (0..n).map(|_| (rng.f64(), rng.f64())).collect();
            marks.sort_by(|a, b| a.1.total_cmp(&b.1));
            let s = second_at(&marks, rng.f64());
            assert!(s.is_finite());

            let w = way(&marks, rng.f64(), rng.f64(), rng.f64());
            assert!(w.len() >= 2);

            let clip = json!({
                "start": rng.f64(),
                "end": rng.f64(),
                "met": rng.bool(),
            });
            let _ = heard(&clip, rng.f64(), rng.usize(100_000), rng.f64(), [0, 44_100, 48_000][rng.usize(3)]);
            let _ = hard_tail(&clip, [0, 44_100, 48_000][rng.usize(3)]);
        }

        // 4. moved + onsets + pairwise (300 iterations — FFT & DSP)
        for _ in 0..300 {
            let len = rng.usize(64);
            let mut side: Vec<f32> = (0..len).map(|_| if rng.bool() { 0.5 } else { -0.5 }).collect();
            moved(&mut side, rng.f64());
            assert_eq!(side.len(), len);

            let sound = rng.sound(1200);
            let cuts = onsets(&sound, [0, 8_000, 44_100, 48_000][rng.usize(4)]);
            assert_eq!(cuts[0], 0);
            let _ = pairwise(&sound[0]);
        }
    }
}

