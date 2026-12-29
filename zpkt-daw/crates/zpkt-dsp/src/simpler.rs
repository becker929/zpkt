//! Simpler playing one sample from start to end, which is what a drum pad is (`drumrack.simpler`).

use serde::Deserialize;

use crate::Stereo;

const VELOCITY_DB: f64 = 0.4; // per step of velocity, at "Vel > Vol" 100 %
const VELOCITY_ZERO: f64 = 70.0; // the velocity that plays at the Volume as set
const KERNEL: [f64; 5] = [-0.0120397640, 0.0613491851, 0.8910009191, 0.0613491851, -0.0120397640];
const SNAP_SWING: f64 = 0.005; // a crossing counts when the sample is this far from zero on both sides of it
const SNAP_REACH: usize = 3;
pub(crate) const CUT_S: f64 = 0.001; // the fade of a hit that the same pad's next hit cuts

#[derive(Clone, Debug, Deserialize)]
pub struct Simpler {
    pub start: usize,
    pub end: usize,
    pub snap: bool,
    pub fade_out_ms: f64,
    pub transpose: f64,
    pub root: f64,
    pub volume_db: f64,
    pub velocity: f64,
}

/// A note of a pad: when it begins (in samples), its pitch and velocity.
#[derive(Clone, Copy, Debug, PartialEq, PartialOrd)]
pub struct Hit {
    pub at: f64,
    pub pitch: f64,
    pub velocity: f64,
}

impl Simpler {
    /// The pad's sample at every note, `frames` long. `its_rate`: the sample's own.
    pub fn play(&self, sample: [&[f64]; 2], its_rate: f64, hits: &mut [Hit], frames: usize, rate: f64) -> Stereo {
        let mut end = self.end.min(sample[0].len().saturating_sub(1));
        if self.snap {
            end = snapped(sample[0], end);
        }
        let heard = sample.map(|side| through_kernel(side.get(self.start..=end).unwrap_or_default()));
        let long = heard[0].len();
        let mut out = [vec![0.0; frames], vec![0.0; frames]];
        let fade = (self.fade_out_ms / 1000.0 * rate).round_ties_even();
        let cut = (CUT_S * rate).round_ties_even().max(1.0) as i64;
        hits.sort_by(|one, other| one.partial_cmp(other).unwrap_or(std::cmp::Ordering::Equal));
        for (n, hit) in hits.iter().enumerate() {
            let step = crate::pow(2.0, (self.transpose + hit.pitch - self.root) / 12.0) * its_rate / rate;
            let first = whole(hit.at);
            let count = (long as f64 / step).ceil() as i64;
            if first >= frames as i64 || first + count <= 0 || count <= 0 {
                continue;
            }
            // The pad's next hit takes the voice.
            let left = hits.get(n + 1).map(|next| whole(next.at) - first).filter(|left| *left < count);
            let stop = left.map_or(count, |left| count.min(left + cut));
            let db = self.volume_db + self.velocity * VELOCITY_DB * (hit.velocity.round_ties_even() - VELOCITY_ZERO);
            let level = crate::pow(10.0, db / 20.0);
            // It may have begun before the first frame.
            for i in (-first).max(0)..stop.min(frames as i64 - first) {
                let mut by = [1.0; 2];
                if fade != 0.0 {
                    by[0] = ((count - i) as f64 / fade).clamp(0.0, 1.0);
                }
                if let Some(left) = left.filter(|left| i >= *left) {
                    by[1] = 1.0 + (i - left) as f64 * (-1.0 / (stop - left) as f64);
                }
                for (out, heard) in out.iter_mut().zip(&heard) {
                    let sound = if step == 1.0 { heard[i as usize] } else { between(heard, i as f64 * step) };
                    out[(first + i) as usize] += sound * by[0] * by[1] * level;
                }
            }
        }
        out
    }
}

/// What a velocity adds to the Volume as it is set, at so much of "Vel > Vol".
pub(crate) fn velocity_db(share: f64, velocity: f64) -> f64 {
    share * VELOCITY_DB * (velocity.round_ties_even() - VELOCITY_ZERO)
}

/// The first whole sample at or after a time.
pub(crate) fn whole(at: f64) -> i64 {
    (at - 1e-6).ceil() as i64
}

/// `np.convolve(side, KERNEL, "same")`: as long as the longer of the two.
pub(crate) fn through_kernel(side: &[f64]) -> Vec<f64> {
    if side.is_empty() {
        return Vec::new();
    }
    let from = (side.len().min(KERNEL.len()) - 1) / 2;
    (from..from + side.len().max(KERNEL.len()))
        .map(|n| (0..5).filter_map(|k| Some(KERNEL[k] * side.get(n.checked_sub(k)?)?)).sum())
        .collect()
}

/// The sample between its samples: Lagrange through the six around `at`.
pub(crate) fn between(sample: &[f64], at: f64) -> f64 {
    let base = at.floor();
    let frac = at - base;
    let mut out = 0.0;
    for j in -2..4i64 {
        let Some(value) = usize::try_from(base as i64 + j).ok().and_then(|at| sample.get(at)) else { continue };
        let weight = (-2..4i64).filter(|m| *m != j).fold(1.0, |w, m| w * ((frac - m as f64) / (j - m) as f64));
        out += value * weight;
    }
    out
}

/// Where a sample with Snap on ends: the last crossing of zero at or before `end` with a real swing.
pub(crate) fn snapped(left: &[f64], end: usize) -> usize {
    let last = end.min(left.len().saturating_sub(1));
    let low = |part: &[f64]| part.iter().copied().fold(f64::INFINITY, f64::min);
    let high = |part: &[f64]| part.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    for i in (SNAP_REACH + 1..=last).rev() {
        let (up, down) = (left[i - 1] < 0.0 && 0.0 <= left[i], left[i - 1] > 0.0 && 0.0 >= left[i]);
        if !(up || down) {
            continue;
        }
        let (before, after) = (&left[i - SNAP_REACH..i], &left[i..left.len().min(i + SNAP_REACH + 1)]);
        if (up && low(before) <= -SNAP_SWING && high(after) >= SNAP_SWING)
            || (down && high(before) >= SNAP_SWING && low(after) <= -SNAP_SWING)
        {
            return i;
        }
    }
    end
}
