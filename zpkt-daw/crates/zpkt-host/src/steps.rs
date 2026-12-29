//! What a plug-in is told block by block, as Live tells it: its notes, its parameters' envelopes, the silence it runs
//! on before the first sample. And what Live makes of its quiet output. How each was measured in Live is written in
//! `zpkt.daw.host`.

use crate::model::{Change, Event, Midi, Move, Note, Sound};

pub const BLOCK: usize = 512;
/// Live compensates a plug-in's delay as reported at its audio device's rate, not the export's.
pub const LIVE_DEVICE_RATE: u32 = 48000;
/// The main run loop's time that a plug-in gets to take its state in.
pub const SETTLE_S: f64 = 0.5;
/// Silence that a plug-in is run on, transport stopped, before the render.
pub const WARM_S: f64 = 2.07;
/// Silence that Live runs a plug-in on between its reset and an export's first sample (`lead_in`).
pub const LEAD_FRAMES: usize = 4608;
/// Live's silence behind a plug-in is decided a block of this many samples at a time.
pub const SILENCE_BLOCK: usize = 512;
/// -100 dB: a block that stays under it is quiet (`live_silence`).
pub const SILENCE_PEAK: f32 = 1e-5;
/// Live gives a plug-in a parameter's new value once a block.
pub const PARAM_BLOCK: usize = 512;
/// A parameter that glides is a staircase of steps this long.
pub const PARAM_STEP: f64 = 200.0;
/// The value an envelope starts with reaches the plug-in this long before the first sample.
pub const PARAM_AHEAD: usize = 1536;

/// Are all of these smaller than `limit`? What is no number is not.
pub fn all_under(sound: &[f32], limit: f32) -> bool {
    let (chunks, rest) = sound.as_chunks::<32>();
    chunks.iter().all(|chunk| chunk.iter().fold(true, |all, x| all & (x.abs() < limit)))
        && rest.iter().all(|x| x.abs() < limit)
}

/// The notes as MIDI. At one frame a note ends before the next starts.
pub fn events(notes: &[Note], tempo: f64, rate: u32) -> Vec<Event> {
    let per_beat = 60.0 / tempo * f64::from(rate);
    let mut out = Vec::<(i64, u8, Midi)>::new();
    for [pitch, start, length, velocity] in notes {
        // As a clip's edge: the first whole sample at or after the beat.
        let on = (start * per_beat - 1e-6).ceil() as i64;
        let off = (on + 1).max(((start + length) * per_beat - 1e-6).ceil() as i64);
        out.push((on, 1, [0x90, *pitch as u8, velocity.round_ties_even().clamp(1.0, 127.0) as u8]));
        out.push((off, 0, [0x80, *pitch as u8, 64]));
    }
    out.sort_unstable();
    out.into_iter().map(|(frame, _order, data)| (frame, data)).collect()
}

/// A plug-in's output as Live passes it on: a quiet block with two quiet blocks before it is replaced by silence.
pub fn live_silence(out: &mut Sound) {
    let frames = out[0].len();
    let (mut before, mut last) = (true, true);
    for at in (0..frames).step_by(SILENCE_BLOCK) {
        let end = (at + SILENCE_BLOCK).min(frames);
        let quiet = out.iter().all(|side| all_under(&side[at..end], SILENCE_PEAK));
        if quiet && before && last {
            out.iter_mut().for_each(|side| side[at..end].fill(0.0));
        }
        (before, last) = (last, quiet);
    }
}

/// The silence a plug-in runs on before the first sample of a render: how long, and the beat it starts at.
pub fn lead_in(tempo: f64, start_beat: f64, rate: u32) -> (usize, f64) {
    (LEAD_FRAMES, start_beat - LEAD_FRAMES as f64 * tempo / 60.0 / f64::from(rate))
}

/// A plug-in parameter's envelope as Live plays it: the frame and the value wherever the plug-in is told a new one,
/// the first at frame 0. `lag` is how late the sound reaches the plug-in (the delay of those before it).
pub fn param_steps(
    points: &[(f64, f64)],
    frames: usize,
    rate: u32,
    tempo: f64,
    start_beat: f64,
    lag: usize,
) -> Vec<(i64, f64)> {
    let per_beat = 60.0 / tempo * f64::from(rate);
    let times: Vec<f64> = points.iter().map(|(beat, _)| (beat - start_beat) * per_beat).collect();
    let mut out = Vec::<(i64, f64)>::new();
    let mut at = 0; // how many points lie before the end of the block
    let begin = -((lag % PARAM_BLOCK) as i64);
    for start in (begin..frames.max(1) as i64).step_by(PARAM_BLOCK) {
        let last = (start + PARAM_BLOCK as i64 - 1) as f64 + 1e-6; // a step at or before it is in the block
        while at < times.len() && times[at] <= last {
            at += 1;
        }
        let value = if at == 0 || at == times.len() {
            points.get(at.saturating_sub(1)).map_or(0.0, |point| point.1)
        } else {
            let (t0, t1, v0, v1) = (times[at - 1], times[at], points[at - 1].1, points[at].1);
            let steps = ((last - t0) / PARAM_STEP).floor();
            if t1 > t0 && v1 != v0 { v0 + (v1 - v0) * steps * PARAM_STEP / (t1 - t0) } else { v0 }
        };
        if out.last().is_none_or(|held| held.1 != value) {
            out.push((start.max(0), value));
        }
    }
    out
}

/// Every parameter envelope of a plug-in as what the host tells it, in order.
pub fn param_changes(moves: &[Move], frames: usize, rate: u32, tempo: f64, start_beat: f64, lag: usize) -> Vec<Change> {
    let mut out: Vec<Change> = moves
        .iter()
        .flat_map(|drawn| {
            let steps = param_steps(&drawn.events, frames, rate, tempo, start_beat, lag);
            steps.into_iter().map(|(frame, value)| (frame, drawn.param.unwrap_or(-1), value))
        })
        .collect();
    out.sort_by_key(|change| change.0);
    out
}

/// The blocks that a run of `total` frames is cut into, as start and length: `first` frames, then whole blocks.
pub fn blocks(total: usize, block: usize, first: usize) -> impl Iterator<Item = (usize, usize)> {
    let mut at = 0;
    let mut next = if 0 < first && first < block { first } else { block };
    std::iter::from_fn(move || {
        if at >= total {
            return None;
        }
        let piece = (at, next.min(total) - at);
        (at, next) = (next.min(total), next + block);
        Some(piece)
    })
}

/// `-of` in blocks: how many frames are left of the block that `of` lies in.
pub fn short_first(of: usize) -> usize {
    (BLOCK - of % BLOCK) % BLOCK
}

/// Those of `rows` from frame `begin` to `end`. They are in order.
pub fn within<T>(rows: &[(i64, T)], begin: i64, end: i64) -> &[(i64, T)] {
    let from = rows.partition_point(|row| row.0 < begin);
    &rows[from..from.max(rows.partition_point(|row| row.0 < end))]
}

/// `within`, for the changes of parameters.
pub fn changes_within(rows: &[Change], begin: i64, end: i64) -> &[Change] {
    let from = rows.partition_point(|row| row.0 < begin);
    &rows[from..from.max(rows.partition_point(|row| row.0 < end))]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_run_is_cut_into_blocks() {
        assert_eq!(blocks(1300, 512, 0).collect::<Vec<_>>(), [(0, 512), (512, 512), (1024, 276)]);
        assert_eq!(blocks(1000, 512, 100).collect::<Vec<_>>(), [(0, 100), (100, 512), (612, 388)]);
        assert_eq!(blocks(50, 512, 100).collect::<Vec<_>>(), [(0, 50)]);
        assert_eq!(blocks(0, 512, 0).count(), 0);
    }

    #[test]
    fn a_note_ends_before_the_next_one_starts() {
        let made = events(&[[60.0, 0.0, 1.0, 100.4], [60.0, 1.0, 0.0, 0.0]], 120.0, 44100);
        let right = [(0, [0x90, 60, 100]), (22050, [0x80, 60, 64]), (22050, [0x90, 60, 1]), (22051, [0x80, 60, 64])];
        assert_eq!(made, right);
    }

    #[test]
    fn the_third_quiet_block_is_silence() {
        let mut out = [vec![1e-6f32; 3000], vec![1e-6f32; 3000]];
        out[1][600] = 0.5;
        live_silence(&mut out);
        let heard: Vec<bool> = out[0].chunks(512).map(|block| block[0] != 0.0).collect();
        assert_eq!(heard, [false, true, true, true, false, false]);
    }
}
