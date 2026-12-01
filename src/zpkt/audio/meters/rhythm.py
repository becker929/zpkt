"""Groove on the 16th grid, without madmom (zpkt#224): how the low end repeats and where the 16ths land.

- phase: where beat 1 sits within a beat (s): the offset that puts the most kick-band (35-120 Hz) onsets on
  the beat grid. Unlike sections.anchor it does not need the track to start on bar 1, only on a beat.
- step levels: the 60-250 Hz level (dB) of every 16th step from that phase. Bars quieter than the loudest by
  more than QUIET_BAR_DB (breaks, intro, outro) are left out of what follows.
- r4: correlation of each step with the step one beat later, within a bar. Near 1: every beat of the bar is
  the same (four on the floor, a bass on every beat); near 0 or below: a bar-long pattern (a sequenced hook).
- r16: the same one bar later. Near 1: the bar repeats; low: bars differ.
- trough_db: in a kept bar, its loudest step minus its quietest, averaged: how deep the gaps between low hits go.
- grid_offset_ms: how late the second and fourth 16ths of the beat land against the 8ths before them (ms), from
  5-10 kHz onsets folded on the beat (hats, shakers). Positive is late: swing. None when the highs have no 16ths
  (any of the four peaks under SIXTEENTH_MIN), or when a peak sits on the edge of its +-0.09-beat search window
  (`edge`: it belongs to something else, or the real one is outside). A kick's attack click reads in the highs
  ahead of the beat; when the beat's peak leads the half beat's by more than CLICK_LEAD_MS, the half beat is the
  8th both 16ths are read against (`click_lead_ms`). `steps_ms`: where each of the four peaks fell. The fold is
  placed by the kick's phase; a track with no kick on the beat takes the phase from its bass, which can be off,
  and then the offsets mean little.
- pulse: sections.tempo_detail's pulse confidence. A track without one (a drone) has no grid: r4, r16,
  trough_db and the 16th offsets are None.

Known answers: calibration/checks.py (check_rhythm), on siggen.groove_track.
"""

from __future__ import annotations

import numpy as np
from scipy import signal

from .arrays import FloatArray, Json

QUIET_BAR_DB = 12.0
LOW_HZ = (60.0, 250.0)
KICK_HZ = (35.0, 120.0)
HIGH_HZ = (5000.0, 10000.0)
WRAP_S = 0.03  # s
FLOOR_DB = 60.0  # step levels are floored this far under the loudest step (digital silence reads -120)
FOLD_BINS = 240  # per beat, for grid_offset_ms
SIXTEENTH_MIN = 1.5  # each peak in the folded highs (beat, 16ths, half beat) must be this many times the median
CLICK_LEAD_MS = 5.0  # the beat's highs leading the half beat's by more than this: a kick click (zpkt#233)


def _bands(m: FloatArray, sr: int, hop: int, n_fft: int) -> tuple[FloatArray, FloatArray, float]:
    f, _, z = signal.stft(m, sr, nperseg=n_fft, noverlap=n_fft - hop, boundary="zeros", padded=True)
    return f, np.abs(z) ** 2, sr / hop


def _onset(e: FloatArray) -> FloatArray:
    return np.maximum(np.diff(np.log1p(e / (e.mean() + 1e-12) * 10.0), prepend=0.0), 0.0)


def phase(x: FloatArray, sr: int, bpm: float) -> float:
    """Seconds from the start to the first beat that best lines up the kick band's onsets (0 <= phase < 1 beat)."""
    m = x.mean(axis=1) if x.ndim == 2 else x
    f, p, fps = _bands(m, sr, 256, 2048)
    ko = _onset(p[(f >= KICK_HZ[0]) & (f < KICK_HZ[1])].sum(axis=0))
    beat = 60.0 / bpm
    best, at = -1.0, 0.0
    for ph in np.arange(0.0, beat, 0.002):
        idx = np.round((ph + np.arange(int((len(m) / sr - ph) / beat)) * beat) * fps).astype(int)
        idx = idx[idx < len(ko)]
        v = float(ko[idx].sum() + 0.5 * ko[np.clip(idx + 1, 0, len(ko) - 1)].sum())
        if v > best:
            best, at = v, float(ph)
    return 0.0 if at > beat - WRAP_S else at  # onsets read a few ms early: just before the next beat is beat 0


def step_levels(x: FloatArray, sr: int, bpm: float, phase_s: float) -> FloatArray:
    """The 60-250 Hz level (dB) of each whole bar's 16 steps from phase_s: shape (bars, 16)."""
    m = x.mean(axis=1) if x.ndim == 2 else x
    sos = signal.butter(4, LOW_HZ, "bandpass", fs=sr, output="sos")
    y = signal.sosfilt(sos, m[int(phase_s * sr) :])
    step = 15.0 / bpm
    n = int(len(y) / sr / step) // 16 * 16
    lv = np.array([np.mean(y[int(k * step * sr) : int((k + 1) * step * sr)] ** 2) for k in range(n)])
    out = 10 * np.log10(lv + 1e-12)
    return np.maximum(out, out.max() - FLOOR_DB).reshape(-1, 16) if len(out) else out.reshape(-1, 16)


def _lagcorr(bars: FloatArray, lag: int) -> float | None:
    flat = bars.reshape(-1)
    a, b = [], []
    for i in range(len(bars)):
        lo = i * 16
        if lo + 16 + lag <= len(flat):
            a.append(flat[lo : lo + 16])
            b.append(flat[lo + lag : lo + 16 + lag])
    if not a:
        return None
    xa, xb = np.concatenate(a), np.concatenate(b)
    if xa.std() < 1e-9 or xb.std() < 1e-9:
        return 1.0 if np.allclose(xa, xb, atol=1e-6) else None
    return round(float(np.corrcoef(xa, xb)[0, 1]), 3)


def grid_offset_ms(x: FloatArray, sr: int, bpm: float, phase_s: float) -> Json:
    """Where the 16ths after each beat and after its half land against the straight grid (ms, + late)."""
    m = x.mean(axis=1) if x.ndim == 2 else x
    f, p, fps = _bands(m, sr, 64, 1024)
    ho = _onset(p[(f >= HIGH_HZ[0]) & (f < HIGH_HZ[1])].sum(axis=0))
    beat = 60.0 / bpm
    t = np.arange(len(ho)) / fps - phase_s
    keep = t >= 0
    ph = ((t[keep] % beat) / beat * FOLD_BINS).astype(int) % FOLD_BINS
    fold = np.bincount(ph, weights=ho[keep], minlength=FOLD_BINS) / np.maximum(np.bincount(ph, minlength=FOLD_BINS), 1)
    hs = np.convolve(np.r_[fold, fold, fold], np.ones(3) / 3.0, "same")[FOLD_BINS : 2 * FOLD_BINS]
    base = float(np.median(hs)) + 1e-12

    def near(frac: float, w: float = 0.09) -> tuple[float, float, bool]:
        c = round(frac * FOLD_BINS)
        half = int(w * FOLD_BINS)
        idx = np.arange(c - half, c + half + 1)
        j = int(np.argmax(hs[idx % FOLD_BINS]))
        i = int(idx[j])
        return (i - c) / FOLD_BINS * beat * 1000.0, float(hs[i % FOLD_BINS]) / base, j in (0, len(idx) - 1)

    (o0, a0, e0), (o1, a1, e1), (o2, a2, e2), (o3, a3, e3) = near(0.0), near(0.25), near(0.5), near(0.75)
    on = min(a0, a1, a2, a3) >= SIXTEENTH_MIN
    edge = e0 or e1 or e2 or e3  # a peak on the window's edge is something else's (or the true one is outside)
    steps = [round(v, 1) for v in (o0, o1, o2, o3)]
    lead = o2 - o0
    clicked = lead > CLICK_LEAD_MS  # the beat's peak leads the half beat's: a kick's click, not the hats
    eighth = o2 if clicked else o0
    second, fourth = o1 - eighth, o3 - o2  # each against the 8th before it, so an error in the phase cancels
    ok = on and not edge
    return {
        "second_16th_ms": round(second, 1) if ok else None,
        "fourth_16th_ms": round(fourth, 1) if ok else None,
        "grid_offset_ms": round((second + fourth) / 2, 1) if ok else None,
        "steps_ms": steps,
        "edge": edge,
        "click_lead_ms": round(lead, 1) if clicked else None,
    }


def analyze(x: FloatArray, sr: int, bpm: float | None = None) -> Json:
    """bpm (sections.tempo unless given), pulse (sections' pulse confidence) and has_pulse, phase_s, r4, r16,
    trough_db, bars_kept and the 16th offsets. Without a pulse there is no grid to read: those are None."""
    from . import sections as SE

    if bpm:
        pl = SE.pulse(x, sr, bpm)
    else:
        d = SE.tempo_detail(x, sr)
        bpm, pl = float(d["bpm"]), float(d["pulse"])
    has = pl >= SE.PULSE_MIN
    ph = phase(x, sr, bpm)
    bars = step_levels(x, sr, bpm, ph)
    out: Json = {"bpm": round(bpm, 2), "pulse": pl, "has_pulse": has, "phase_s": round(ph, 4)}
    if len(bars) < 4 or not has:
        return {**out, "r4": None, "r16": None, "trough_db": None, "bars_kept": len(bars), "grid_offset_ms": None}
    mean = bars.mean(axis=1)
    kept = bars[mean > mean.max() - QUIET_BAR_DB]
    return {
        **out,
        "r4": _lagcorr(kept, 4),
        "r16": _lagcorr(kept, 16),
        "trough_db": round(float(np.mean(kept.max(axis=1) - kept.min(axis=1))), 2),
        "bars_kept": len(kept),
        **grid_offset_ms(x, sr, bpm, ph),
    }
