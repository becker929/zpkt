"""Song structure on the bar grid: tempo, kickless runs (breaks), peak window.

Whole tracks compare badly: intros, breaks and outros dilute every average.
These instruments find each track's peak (the densest stretch while the kick
plays) so a mix can be compared with references section to section.

- tempo: 70-180 BPM. Onset autocorrelation scored at the 16th, 8th, beat and
  2 and 4 beats (the subdivisions keep 4/5 and 4/3 relatives out: 128 scored
  above 160 on HW002 when only 1-32 beat lags counted). Half against double,
  which autocorrelation cannot tell apart, is settled by the kick band: the
  tempo doubles while 35-120 Hz attacks also land halfway through the beat,
  and, unless they land there as hard as on it (HALF_BEAT_SURE), while the
  full-band onsets do too (SUB_OCTAVE_RATIO): an 88 BPM track whose bass hits
  every 8th read 176 before (zpkt#233). Then a 1-32 beat comb refines it
  within 1 %, 0.01 BPM steps, never outside the range. tempo_detail() returns
  the evidence: relatives' scores, the half-beat ratios, kick IOIs and pulse.
- pulse: the share of the onset envelope's variance that repeats with the beat
  (the envelope folded on the beat, 0-1, less what folding keeps of noise). Beat
  tracks read 0.4-0.9, a drone or noise 0-0.01; under PULSE_MIN a track has no pulse and its tempo means
  little (rhythm.analyze and the corpus's rhythm statistics leave it out). It is a
  ratio, so a file with next to no onsets (a steady test tone) can read any value.
- anchor: where beat 1 falls (s): the first sound. A render starting on bar 1,
  or after leading silence, reads right; a pickup, count-in or fade-in needs an
  explicit anchor (the beat phase can't settle it: in HW002 the kick band and
  the hats disagree by half a beat).
- bars: per-bar low (< 100 Hz) and high (2-16 kHz) energy in dB, from anchor_s.
- bar_table: per-bar dB in the bands of BAR_BANDS (sub, low, mid bite, highs).
- structure: section boundaries (a 2-bar step of >= MIN_JUMP_DB in any band, cliff or graded), graded
  builds and fades (straight-line runs of RAMP_BARS bars, one per stretch however many bands move; terminal
  fades marked fade_in / fade_out) and an 8-bar phase permutation test (zpkt#225).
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
HALF_BEAT_SURE = 0.9  # ... and that doubles on its own; between the two the full-band onsets must agree:
SUB_OCTAVE_RATIO = 0.9  # full-band onset peak halfway through the beat over the main one (8th bass at 85-90:
# 0.71-0.80; true doubles 0.97-1.0), the onsets smoothed over an 8th of the beat so tempo drift does not move it
PULSE_MIN = 0.1  # pulse under this: no beat (synthetic drone and noise 0-0.01, beat tracks 0.4-0.9)
KICK_IOI_MIN_S = 0.25  # kick IOIs shorter than this are not counted (0.15 s caught 16th basslines, zpkt#233)
PULSE_BINS = 64
KICK_BAND_HZ = (35.0, 120.0)
BAR_BANDS: dict[str, tuple[float, float]] = {
    "sub_20_120": (20.0, 120.0),
    "low_60_250": (60.0, 250.0),
    "bite_1k_3k2": (1000.0, 3200.0),
    "high_2k_16k": (2000.0, 16000.0),
    "broad_20_20k": (20.0, 20000.0),  # broadband: an entry spread thinly over every band shows here
}
MIN_JUMP_DB = 2.5  # boundary threshold; calibration: a 3 dB step is caught, a 1.5 dB step is not
CLIFF_FRACTION = 0.7  # a boundary is a cliff when one bar carries this much of the 2-bar step, else graded
RAMP_BARS = 8  # graded builds: straight-line fits over this many bars
RAMP_R = 0.9  # ... whose correlation with a line is at least this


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


def _smooth(env: FloatArray, frames: float) -> FloatArray:
    """env, floored at 0 and smoothed by a Hann window `frames` wide."""
    k = max(1, round(frames))
    return np.convolve(env - env.min(), np.hanning(k + 2)[1:-1], "same")


def _half_beat_ratio(attacks: FloatArray, fps: float, bpm: float) -> float:
    """An onset curve folded over one beat: the peak halfway through it over the main peak."""
    prof = _fold(attacks, 60 * fps / bpm)
    k = int(np.argmax(prof))
    if prof[k] <= 0:
        return 0.0
    nb = len(prof)
    return float(max(prof[(k + nb // 2 + j) % nb] for j in (-1, 0, 1)) / prof[k])


def _pulse(env: FloatArray, fps: float, bpm: float) -> float:
    """Share of the onset envelope's variance that repeats with the beat: the envelope folded on the beat into
    PULSE_BINS phases, the variance of that profile over the envelope's own, less what folding noise keeps."""
    period = 60 * fps / bpm
    n = int(len(env) // period)
    m = int(n * period)
    if n < 4 or m <= 2 * PULSE_BINS:
        return 0.0
    e = env[:m]
    v = float(e.var())
    if v <= 0:
        return 0.0
    ph = ((np.arange(m) % period) / period * PULSE_BINS).astype(int) % PULSE_BINS
    prof = np.bincount(ph, weights=e, minlength=PULSE_BINS) / np.maximum(np.bincount(ph, minlength=PULSE_BINS), 1)
    chance = PULSE_BINS / m  # what folding keeps of an envelope with no beat at all: short files keep more
    return float(max(0.0, (prof.var() / v - chance) / (1 - chance)))


def pulse(x: FloatArray, sr: int, bpm: float) -> float:
    """Pulse confidence at bpm, 0-1 (see the module docstring); under PULSE_MIN the track has no beat."""
    env, fps = onset_envelope(x, sr)
    return round(_pulse(env, fps, bpm), 3)


def tempo_detail(
    x: FloatArray,
    sr: int,
    lo: float = TEMPO_RANGE[0],
    hi: float = TEMPO_RANGE[1],
    step: float = 0.01,
    ioi_min_s: float = KICK_IOI_MIN_S,
) -> Json:
    """Tempo with its evidence: {bpm, pulse, has_pulse, relatives: [[bpm, score vs pick]], half_beat: [[bpm,
    kick-band ratio, full-band ratio]], kick_ioi_modes_s: [[seconds, count]]}. Kick IOIs under ioi_min_s are not
    counted. See the module docstring for the method."""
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
        whole = _half_beat_ratio(_smooth(env, 60 * fps / pick / 8), fps, pick)  # do all onsets split the beat?
        half.append([round(pick, 2), round(r, 2), round(whole, 2)])
        if r < HALF_BEAT_RATIO or (r < HALF_BEAT_SURE and whole < SUB_OCTAVE_RATIO):
            break
        pick *= 2
    fine = np.arange(max(lo, pick * 0.99), min(hi, pick * 1.01), step)
    pick = float(fine[int(np.argmax(score(fine, [(k, 1.0) for k in (1, 2, 4, 8, 16, 32)])))]) if len(fine) else pick
    best = float(score(np.array([pick]), sub)[0])
    rel = []
    for f in (0.5, 0.75, 0.8, 1.25, 4 / 3, 2.0):
        b = pick * f
        if lo <= b <= hi:
            rel.append([round(b, 2), round(float(score(np.array([b]), sub)[0]) / best, 3) if best else None])
    pk, _ = signal.find_peaks(attacks, height=np.percentile(attacks, 95), distance=max(1, int(ioi_min_s * fps)))
    hist, edges = np.histogram(np.diff(pk) / fps, bins=np.arange(ioi_min_s, 1.5, 0.01))
    modes = [[round(float(edges[i] + 0.005), 3), int(hist[i])] for i in np.argsort(hist)[::-1][:3] if hist[i]]
    pl = round(_pulse(env, fps, pick), 3)
    return {
        "bpm": round(pick, 2),
        "pulse": pl,
        "has_pulse": pl >= PULSE_MIN,
        "relatives": rel,
        "half_beat": half,
        "kick_ioi_modes_s": modes,
    }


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


def boundaries(table: Json, min_jump_db: float = MIN_JUMP_DB) -> list[Json]:
    """Section boundaries from a bar_table: bar n (1-based) starts a section when the mean of bars n, n+1 differs
    from the mean of bars n-2, n-1 by >= min_jump_db in any band of BAR_BANDS (broadband included). Of
    neighbouring candidates only the strongest is kept. Each boundary: {bar, jump_db (signed), band, kind}, where
    kind is "cliff" if the single step into bar n carries >= CLIFF_FRACTION of the jump, else "graded".
    Bars 1, 2 and the last bar cannot start a detected section (no two bars on each side)."""
    lv = {k: np.asarray(v, float) for k, v in table["bands"].items()}
    nb = len(next(iter(lv.values()), []))
    cand: dict[int, tuple[float, str]] = {}
    for n in range(2, nb - 1):
        best = max(((lv[k][n : n + 2].mean() - lv[k][n - 2 : n].mean(), k) for k in lv), key=lambda t: abs(t[0]))
        cand[n] = (float(best[0]), best[1])
    out: list[Json] = []
    for n, (j, k) in cand.items():
        s = abs(j)
        if s < min_jump_db:
            continue
        if s <= abs(cand.get(n - 1, (0.0, ""))[0]) or s < abs(cand.get(n + 1, (0.0, ""))[0]):
            continue
        one = float(lv[k][n] - lv[k][n - 1])
        kind = "cliff" if one * j > 0 and abs(one) >= CLIFF_FRACTION * s else "graded"
        out.append({"bar": n + 1, "jump_db": round(j, 2), "band": k, "kind": kind})
    return out


def ramps(table: Json, min_jump_db: float = MIN_JUMP_DB, bars_: int = RAMP_BARS, r_min: float = RAMP_R) -> list[Json]:
    """Graded builds and fades: runs of RAMP_BARS-bar windows whose level in one band fits a straight line
    (correlation >= r_min) and changes by >= min_jump_db end to end, without a boundary step inside. Overlapping
    windows in a band merge, and so do ramps in different bands that go the same way over the same bars (one fade
    of the whole mix is one ramp, not one per band; zpkt#233). Each: {bars: [first, last] 1-based, change_db and
    band (of the band that changes most), bands (every band in it), kind}. kind: "fade_in" (rises from bar 1 or 2),
    "fade_out" (falls to the last bar or the one before), else "build" (rises) or "fall"."""
    found: list[Json] = []
    nb = 0
    for k, v in table["bands"].items():
        y = np.asarray(v, float)
        nb = max(nb, len(y))
        t = np.arange(bars_)
        runs: list[list[Any]] = []
        for a in range(0, len(y) - bars_ + 1):
            w = y[a : a + bars_]
            if np.ptp(w) == 0:
                continue
            r = float(np.corrcoef(t, w)[0, 1])
            slope = float(np.polyfit(t, w, 1)[0])
            if abs(r) < r_min or abs(slope) * (bars_ - 1) < min_jump_db:
                continue
            if np.abs(np.diff(w)).max() >= min_jump_db:  # a cliff, not a ramp
                continue
            if runs and runs[-1][1] >= a and np.sign(runs[-1][2]) == np.sign(slope):
                runs[-1][1] = a + bars_ - 1
            else:
                runs.append([a, a + bars_ - 1, slope])
        for a, e, slope in runs:
            # trim flat bars off both ends: a window fits a line even with a few level bars before the climb
            while e - a > 1 and (y[a + 1] - y[a]) * np.sign(slope) < 0.3 * abs(slope):
                a += 1
            while e - a > 1 and (y[e] - y[e - 1]) * np.sign(slope) < 0.3 * abs(slope):
                e -= 1
            if e - a + 1 < bars_ // 2:
                continue
            found.append({"bars": [a + 1, e + 1], "change_db": round(float(y[e] - y[a]), 2), "band": k, "bands": [k]})
    return [_ramp_kind(r, nb) for r in _merge_ramps(found)]


def _merge_ramps(found: list[Json]) -> list[Json]:
    """Ramps going the same way whose bars overlap by at least half the shorter one, as one ramp over the union of
    their bars, named after the band that changes most."""
    out: list[Json] = []
    for r in sorted(found, key=lambda r: (r["bars"][0], -abs(r["change_db"]))):
        for m in out:
            same = (m["change_db"] > 0) == (r["change_db"] > 0)
            over = min(m["bars"][1], r["bars"][1]) - max(m["bars"][0], r["bars"][0]) + 1
            short = min(m["bars"][1] - m["bars"][0], r["bars"][1] - r["bars"][0]) + 1
            if same and over * 2 >= short:
                m["bars"] = [min(m["bars"][0], r["bars"][0]), max(m["bars"][1], r["bars"][1])]
                m["bands"] = list(dict.fromkeys([*m["bands"], r["band"]]))
                if abs(r["change_db"]) > abs(m["change_db"]):
                    m["change_db"], m["band"] = r["change_db"], r["band"]
                break
        else:
            out.append(dict(r))
    return out


def _ramp_kind(r: Json, nb: int) -> Json:
    up = r["change_db"] > 0
    if up and r["bars"][0] <= 2:
        kind = "fade_in"
    elif not up and r["bars"][1] >= nb - 1:
        kind = "fade_out"
    else:
        kind = "build" if up else "fall"
    return {**r, "kind": kind}


def phase_test(bars_: Sequence[int], n_bars: int, period: int = 8, n_perm: int = 2000, seed: int = 0) -> Json:
    """Do boundaries fall on a period-bar phrase grid more than chance? The statistic is the count of boundaries
    on the best phase ((bar - 1) % period); the p-value comes from placing the same number of boundaries at random
    among the bars a boundary can fall on (3 .. n_bars - 1), so choosing the best phase is paid for. Fixed seed:
    the same input always gives the same p. Also reports phase 0 (bars 1, 9, 17, ... for period 8) and the
    intervals between boundaries."""
    b = sorted(int(v) for v in bars_)
    elig = np.arange(3, n_bars)
    res: Json = {"period": period, "boundaries": len(b), "intervals": [int(d) for d in np.diff(b)]}
    if not b or len(elig) < len(b):
        return {**res, "best_phase": None, "on_best_phase": 0, "on_phase_0": 0, "p_value": None}
    counts = np.bincount([(v - 1) % period for v in b], minlength=period)
    obs = int(counts.max())
    rng = np.random.default_rng(seed)
    ph = (elig - 1) % period
    ge = 0
    for _ in range(n_perm):
        pick = rng.choice(len(elig), size=len(b), replace=False)
        ge += int(np.bincount(ph[pick], minlength=period).max() >= obs)
    return {
        **res,
        "best_phase": int(counts.argmax()),
        "on_best_phase": obs,
        "on_phase_0": int(counts[0]),
        "p_value": round((1 + ge) / (1 + n_perm), 4),
    }


def structure(table: Json, min_jump_db: float = MIN_JUMP_DB, period: int = 8) -> Json:
    """boundaries + ramps + phase_test on one bar_table (zpkt#225). A graded boundary inside a ramp going the same
    way is that ramp's slope, not a section edge: it is left out (and out of the phase test)."""
    rp = ramps(table, min_jump_db)
    bd = [
        d
        for d in boundaries(table, min_jump_db)
        if d["kind"] == "cliff"
        or not any(r["bars"][0] < d["bar"] <= r["bars"][1] and (r["change_db"] > 0) == (d["jump_db"] > 0) for r in rp)
    ]
    nb = len(next(iter(table["bands"].values()), []))
    return {
        "min_jump_db": min_jump_db,
        "boundaries": bd,
        "ramps": rp,
        "phase": phase_test([d["bar"] for d in bd], nb, period),
    }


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
