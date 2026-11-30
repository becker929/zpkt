"""Song structure on the bar grid: tempo, kickless runs (breaks), peak window.

Whole tracks compare badly: intros, breaks and outros dilute every average.
These instruments find each track's peak (the densest stretch while the kick
plays) so a mix can be compared with references section to section.

- tempo: 70-180 BPM. Onset autocorrelation scored at the 16th, 8th, beat and
  2 and 4 beats (the subdivisions keep 4/5 and 4/3 relatives out: 128 scored
  above 160 on HW002 when only 1-32 beat lags counted). Half against double,
  which autocorrelation cannot tell apart, is settled by the kick band: the
  tempo doubles while 35-120 Hz attacks also land halfway through the beat.
  Then a 1-32 beat comb refines it within 1 %, 0.01 BPM steps. tempo_detail()
  returns the evidence: relatives' scores, the half-beat ratios and kick IOIs.
- anchor: where beat 1 falls (s): the first sound. A render starting on bar 1,
  or after leading silence, reads right; a pickup, count-in or fade-in needs an
  explicit anchor (the beat phase can't settle it: in HW002 the kick band and
  the hats disagree by half a beat).
- bars: per-bar low (< 100 Hz) and high (2-16 kHz) energy in dB, from anchor_s.
- bar_table: per-bar dB in the bands of BAR_BANDS (sub, low, mid bite, highs).
- kickless runs: bars whose low band is >= 8 dB under the track median.
- peak window: ~30 s on the bar grid, kick in >= 90 % of bars, most high-band energy.

Known answers live in calibration/checks.py (check_sections).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
from scipy import signal

from . import bands as B
from . import loudness as L
from . import spectrum as S
from .arrays import BoolArray, FloatArray, Json

KICK_DROP_DB = 8.0
PEAK_S = 30.0
PEAK_KICK_FRACTION = 0.9
TEMPO_RANGE = (70.0, 180.0)
HALF_BEAT_RATIO = 0.5  # kick-band peak halfway through the beat, as a fraction of the main peak, that doubles
KICK_BAND_HZ = (35.0, 120.0)
BAR_BANDS: dict[str, tuple[float, float]] = {
    "sub_20_120": (20.0, 120.0),
    "low_60_250": (60.0, 250.0),
    "bite_1k_3k2": (1000.0, 3200.0),
    "high_2k_16k": (2000.0, 16000.0),
}


def onset_envelope(x: FloatArray, sr: int, hop: int = 256, n_fft: int = 1024) -> tuple[FloatArray, float]:
    """Half-wave rectified spectral flux of the log-magnitude STFT (mono)."""
    m = x.mean(axis=1) if x.ndim == 2 else x
    _, _, z = signal.stft(m, sr, nperseg=n_fft, noverlap=n_fft - hop, boundary=None, padded=False)
    mag = np.log1p(1000 * np.abs(z))
    flux = np.maximum(np.diff(mag, axis=1), 0).sum(axis=0)
    return flux - flux.mean(), sr / hop


def _autocorr(env: FloatArray) -> FloatArray:
    ac = np.correlate(env, env, "full")[len(env) - 1 :]
    return ac / ac[0] if ac[0] > 0 else ac


def _kick_attacks(x: FloatArray, sr: int, hop: int) -> FloatArray:
    """Rises of 35-120 Hz energy per frame (dB, >= 0): where the kick band hits."""
    m = x.mean(axis=1) if x.ndim == 2 else x
    low = signal.sosfilt(signal.butter(4, KICK_BAND_HZ, "bandpass", fs=sr, output="sos"), m)
    nf = len(low) // hop
    if nf < 2:
        return np.zeros(1)
    e = 10 * np.log10(np.mean(low[: nf * hop].reshape(nf, hop) ** 2, axis=1) + 1e-10)
    return np.maximum(np.diff(e), 0)


def _fold(env: FloatArray, period: float, nb: int = 32) -> FloatArray:
    """Mean of env at each of nb phases of a period (in frames), median removed."""
    n = int(len(env) // period)
    if n < 4:
        return np.zeros(nb)
    m = int(n * period)
    ph = ((np.arange(m) % period) / period * nb).astype(int) % nb
    prof = np.bincount(ph, weights=env[:m], minlength=nb) / np.maximum(np.bincount(ph, minlength=nb), 1)
    return prof - np.median(prof)


def _half_beat_ratio(attacks: FloatArray, fps: float, bpm: float) -> float:
    """Kick-band attacks folded over one beat: the peak halfway through it over the main peak."""
    prof = _fold(attacks, 60 * fps / bpm)
    k = int(np.argmax(prof))
    if prof[k] <= 0:
        return 0.0
    nb = len(prof)
    return float(max(prof[(k + nb // 2 + j) % nb] for j in (-1, 0, 1)) / prof[k])


def tempo_detail(
    x: FloatArray, sr: int, lo: float = TEMPO_RANGE[0], hi: float = TEMPO_RANGE[1], step: float = 0.01
) -> Json:
    """Tempo with its evidence: {bpm, relatives: [[bpm, score vs pick]], half_beat: [[bpm, ratio]],
    kick_ioi_modes_s: [[seconds, count]]}. See the module docstring for the method."""
    env, fps = onset_envelope(x, sr)
    ac = _autocorr(env)
    lag = np.arange(len(ac))

    def score(bpm: FloatArray, ks: Sequence[tuple[float, float]]) -> FloatArray:
        per = 60 * fps / bpm
        out = np.zeros_like(per)
        for k, w in ks:
            out += w * np.interp(k * per, lag, ac)
        return out

    sub = ((0.25, 1.0), (0.5, 1.0), (1.0, 1.0), (2.0, 0.5), (4.0, 0.5))
    cands = np.arange(lo, hi, step)
    sc = score(cands, sub)
    pick = float(cands[int(np.argmax(sc))])
    attacks = _kick_attacks(x, sr, round(sr / fps))
    half = []
    while pick * 2 <= hi:
        r = _half_beat_ratio(attacks, fps, pick)
        half.append([round(pick, 2), round(r, 2)])
        if r < HALF_BEAT_RATIO:
            break
        pick *= 2
    fine = np.arange(pick * 0.99, pick * 1.01, step)
    pick = float(fine[int(np.argmax(score(fine, [(k, 1.0) for k in (1, 2, 4, 8, 16, 32)])))])
    best = float(score(np.array([pick]), sub)[0])
    rel = []
    for f in (0.5, 0.75, 0.8, 1.25, 4 / 3, 2.0):
        b = pick * f
        if lo <= b <= hi:
            rel.append([round(b, 2), round(float(score(np.array([b]), sub)[0]) / best, 3) if best else None])
    pk, _ = signal.find_peaks(attacks, height=np.percentile(attacks, 95), distance=max(1, int(0.15 * fps)))
    hist, edges = np.histogram(np.diff(pk) / fps, bins=np.arange(0.15, 1.5, 0.01))
    modes = [[round(float(edges[i] + 0.005), 3), int(hist[i])] for i in np.argsort(hist)[::-1][:3] if hist[i]]
    return {"bpm": round(pick, 2), "relatives": rel, "half_beat": half, "kick_ioi_modes_s": modes}


def tempo(x: FloatArray, sr: int, lo: float = TEMPO_RANGE[0], hi: float = TEMPO_RANGE[1], step: float = 0.01) -> float:
    """Tempo in BPM within [lo, hi). tempo_detail() gives the evidence behind it."""
    return float(tempo_detail(x, sr, lo, hi, step)["bpm"])


def anchor(x: FloatArray, sr: int, gate_db: float = -40.0) -> float:
    """Time of beat 1 in seconds: the first sample within gate_db of the track's peak. Exact for a render that
    starts on bar 1 or after leading silence. A pickup, a count-in or a fade-in needs an explicit anchor: the beat
    phase is no help, since the kick band (kick, rumble swells, sidechain dips) and the hats disagree on it."""
    m = np.abs(x).max(axis=1) if x.ndim == 2 else np.abs(x)
    peak = float(m.max()) if len(m) else 0.0
    if peak <= 0:
        return 0.0
    return round(int(np.argmax(m > peak * 10 ** (gate_db / 20))) / sr, 4)


def bar_seconds(bpm: float) -> float:
    """Length of one 4/4 bar in seconds."""
    return 4 * 60 / bpm


def bars(x: FloatArray, sr: int, bpm: float, anchor_s: float = 0.0) -> tuple[FloatArray, FloatArray]:
    """Per-bar (low_db, high_db) arrays on a grid starting at anchor_s (default sample 0)."""
    bar = bar_seconds(bpm)
    x = x[int(anchor_s * sr) :]
    nb = int(len(x) / sr / bar)
    lo = signal.sosfilt(signal.butter(4, B.KICK_LOWPASS_HZ, "low", fs=sr, output="sos"), x.mean(axis=1))
    hi = signal.sosfilt(signal.butter(4, B.HATS_HZ, "bandpass", fs=sr, output="sos"), x.mean(axis=1))
    low_db, high_db = np.empty(nb), np.empty(nb)
    for b in range(nb):
        a, e = int(b * bar * sr), int((b + 1) * bar * sr)
        low_db[b] = 10 * np.log10(np.mean(lo[a:e] ** 2) + 1e-12)
        high_db[b] = 10 * np.log10(np.mean(hi[a:e] ** 2) + 1e-12)
    return low_db, high_db


def bar_table(x: FloatArray, sr: int, bpm: float, anchor_s: float = 0.0) -> Json:
    """Per-bar level (dB) in each band of BAR_BANDS on the grid from anchor_s:
    {bpm, anchor_s, bar_s, bands: {name: [dB per bar]}}. Bar n starts at anchor_s + (n - 1) * bar_s."""
    bar = bar_seconds(bpm)
    m = (x.mean(axis=1) if x.ndim == 2 else x)[int(anchor_s * sr) :]
    nb = int(len(m) / sr / bar)
    out: dict[str, list[float]] = {}
    for name, (f1, f2) in BAR_BANDS.items():
        y = signal.sosfilt(signal.butter(4, (f1, min(f2, 0.45 * sr)), "bandpass", fs=sr, output="sos"), m)
        out[name] = [
            round(float(10 * np.log10(np.mean(y[int(b * bar * sr) : int((b + 1) * bar * sr)] ** 2) + 1e-12)), 2)
            for b in range(nb)
        ]
    return {"bpm": round(bpm, 2), "anchor_s": round(anchor_s, 4), "bar_s": round(bar, 6), "bands": out}


def kick_mask(low_db: FloatArray) -> BoolArray:
    return low_db > np.median(low_db) - KICK_DROP_DB


def kickless_runs(kick: Sequence[bool] | BoolArray, min_bars: int = 2) -> list[list[int]]:
    """1-based inclusive [first, last] bar ranges without kick."""
    runs: list[list[int]] = []
    start: int | None = None
    for b, k in enumerate([*kick, True]):
        if not k and start is None:
            start = b
        if k and start is not None:
            if b - start >= min_bars:
                runs.append([start + 1, b])
            start = None
    return runs


def peak_window(high_db: FloatArray, kick: BoolArray, bpm: float, seconds: float = PEAK_S) -> list[int] | None:
    """1-based inclusive bar range of the densest kick section, or None."""
    wb = max(1, round(seconds / bar_seconds(bpm)))
    best, at = -np.inf, None
    for b in range(0, len(high_db) - wb + 1):
        if kick[b : b + wb].mean() < PEAK_KICK_FRACTION:
            continue
        v = high_db[b : b + wb].mean()
        if v > best:
            best, at = v, b
    return None if at is None else [at + 1, at + wb]


def excerpt(x: FloatArray, sr: int, bpm: float, bar_range: Sequence[int]) -> FloatArray:
    bar = bar_seconds(bpm)
    return x[int((bar_range[0] - 1) * bar * sr) : int(bar_range[1] * bar * sr)]


def analyze(x: FloatArray, sr: int, bpm: float | None = None) -> Json:
    bpm = bpm or tempo(x, sr)
    low_db, high_db = bars(x, sr, bpm)
    kick = kick_mask(low_db)
    runs = kickless_runs(kick)
    pk = peak_window(high_db, kick, bpm)
    inner = [r for r in runs if r[0] > 1 and r[1] < len(kick)]
    main = max(inner, key=lambda r: r[1] - r[0]) if inner else None
    drop = None
    if main and pk:
        drop = float(high_db[main[1] : main[1] + 8].mean() - high_db[pk[0] - 1 : pk[1]].mean())
    return {
        "bpm": round(bpm, 2),
        "bars": len(kick),
        "kickless_runs": runs,
        "main_break": main,
        "peak_bars": pk,
        "drop_vs_peak_high_db": None if drop is None else round(drop, 2),
        "peak_after_main_break": bool(main and pk and pk[0] > main[1]),
    }


def peak_profile(x: FloatArray, sr: int, bpm: float, bar_range: Sequence[int]) -> Json:
    """Measures of a peak excerpt that do not depend on its level."""
    seg = excerpt(x, sr, bpm, bar_range)
    from . import dynamics as D

    st = S.stereo_by_band(seg, sr)
    return {
        "lufs": round(L.integrated(seg, sr), 2),
        "third_octave_rel": _rel_third_octave(seg, sr),
        "low_corr": st[0]["correlation"] if st else None,
        "low_side_minus_mid_db": st[0]["side_minus_mid_db"] if st else None,
        "crest_median_db": D.micro(seg, sr)["block_crest_median_db"],
    }


def _rel_third_octave(x: FloatArray, sr: int) -> list[tuple[Any, float]]:
    bands = S.third_octave(x, sr)
    lv = np.array([v for _, v in bands])
    lv -= 10 * np.log10(np.sum(10 ** (lv / 10)))
    return [(round(c, 1), round(float(v), 2)) for (c, _), v in zip(bands, lv, strict=True)]
