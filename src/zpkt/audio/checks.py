"""Checks for faults a person hears and the short sheet misses: a few numbers each, and a note when one looks wrong.

The short sheet (`brief`) says how loud a file is and where its energy sits. Every fault Anthony had to hear himself
after an agent's change was something else (contrib/docs/journal and the research of 28 November 2026): a master
that flattened every hit while its peaks stayed under the ceiling, horns sitting on the kick's body, a kick whose
"fuzz" was a separate click, a high bell ringing through, a render with a hole in it. Each check here is a cheap
measure of one of those, from the signal alone or from two files:

- `listen(x, sr)`: one file. `crush` (samples piling up at the ceiling, flat tops, short-window crest), `hits` (the
  kick hits: how its high band decays against its body, how deep the gaps between hits fall), `bells` (narrow, long
  tones above 3 kHz) and `holes` (sudden dropouts and clicks).
- `added(before, after, sr)`: what a change (a master chain, a saturator, a limiter) added that is not a level or EQ
  change: the band-by-band distortion ratio after a per-band, per-frame gain is fitted away (after Tan, Moore &
  Zacharov's Rnonlin), and how much each kick hit lost against the rest.
- `masking(target, masker, sr)`: at each of the target's hits, how loud the masker is in the target's bands.

The thresholds behind the notes are provisional, set on one case: the HW002 drop bounced before its master chain,
through the chain Anthony heard clipping (27 November 2026) and through the eased chain he accepted. Clipped against
accepted: 4.2 % against 0.02 % of samples within 0.5 dB of the ceiling, 14.8 against 0 flat tops a second, a median
band distortion ratio of 16.6 against 33.7 dB, and 3.2 against 0.6 dB of crest lost on the kick hits. A note is a
reason to listen, not a verdict; numbers are rounded to 0.1.
"""

from __future__ import annotations

import itertools
from typing import Any

import numpy as np
from scipy import linalg, signal

# ---- notes: provisional thresholds (see the module's docstring for where they come from) ----------------------------
NEAR_CEILING_PCT = 0.5  # % of samples within NEAR_DB of the file's own peak
FLAT_TOPS_PER_S = 1.0  # runs of 3+ samples within FLAT_DB of the peak, a second
STEADY_CREST_DB = 3.5  # under this 400 ms crest the file is a steady tone (a sine's is 3.0): no crush note
DISTORTION_RATIO_DB = 25.0  # median band distortion ratio under this: the change reshaped the waveform
CREST_LOSS_DB = 2.0  # crest a kick hit lost to the change
MASKED_DB = 0.0  # the masker as loud as the target in a band of the target, at its hits
BELL_PROMINENCE_DB = 15.0  # a narrow tone this far over its neighbours above 3 kHz...
BELL_PERSISTENCE = 0.8  # ...in at least this share of the frames (the HW002 drop, no bell: 0.58)
NEAR_DB, FLAT_DB = 0.5, 0.1
KICK_BAND = (40.0, 120.0)
FUZZ_BAND = (1000.0, 5000.0)
HOLE_DB, AROUND_DB = -60.0, -40.0  # a 5 ms frame under HOLE_DB with the music around it over AROUND_DB
CLICK_RATIO = 25.0  # a prediction error this many times its block's median (the clean HW002 song peaks at 19.4)
MAX_TIMES = 8  # times listed per kind of event


def _r(v: float) -> float:
    return round(float(v), 1)


def _db(p: float) -> float:
    return 10.0 * float(np.log10(max(float(p), 1e-20)))


def _mono(x: np.ndarray) -> np.ndarray:
    return x.mean(axis=1) if x.ndim == 2 else x


def _band(x: np.ndarray, sr: int, lo: float, hi: float) -> np.ndarray:
    sos = signal.butter(4, [lo, min(hi, 0.45 * sr)], btype="band", fs=sr, output="sos")
    return signal.sosfilt(sos, x)


def _envelope(x: np.ndarray, sr: int, ms: float) -> np.ndarray:
    n = max(1, int(sr * ms / 1000))
    return np.sqrt(np.convolve(x**2, np.ones(n) / n, mode="same") + 1e-20)


def hits(x: np.ndarray, sr: int) -> np.ndarray:
    """Sample indexes of the kick hits: peaks of the 40-120 Hz envelope at least 200 ms apart."""
    env = _envelope(_band(_mono(x), sr, *KICK_BAND), sr, 5)
    if env.max() < 1e-6:
        return np.array([], dtype=int)
    found, _ = signal.find_peaks(env, height=0.3 * env.max(), distance=int(0.2 * sr))
    return found


def _runs(mask: np.ndarray) -> np.ndarray:
    edges = np.diff(np.r_[0, mask.astype(np.int8), 0])
    return np.flatnonzero(edges == -1) - np.flatnonzero(edges == 1)


# ---- one file --------------------------------------------------------------------------------------------------------


def crush(x: np.ndarray, sr: int) -> dict[str, Any]:
    """How hard something holds the file down: samples near the ceiling, flat tops, and crest in short windows.

    The ceiling is each 2-second window's own peak (the median over the windows is reported), so one louder hit
    elsewhere in the file does not hide a limiter working hard everywhere else. It is read on the mid (the mean of
    the channels): on the clipped HW002 master the mid piled 4.4 % of its samples within 0.5 dB of its ceiling while
    each side's own peaks, riding on wide highs, hid that (0.002 %)."""
    a = np.abs(_mono(x))[:, None]
    peak = float(a.max())
    if peak < 1e-6:
        return {"ceiling_db": None}
    step = min(len(a), 2 * sr)
    near_pct, flat_per_s = [], []
    for i in range(0, len(a) - step + 1, step):
        part = a[i : i + step]
        top = float(part.max())
        if top < 1e-6:
            continue
        near_pct.append(float((part >= top * 10 ** (-NEAR_DB / 20)).mean() * 100))
        level = top * 10 ** (-FLAT_DB / 20)
        flat_per_s.append(sum(int(np.sum(_runs(part[:, c] >= level) >= 3)) for c in range(part.shape[1])) / (step / sr))
    near, flat = float(np.median(near_pct or [0.0])), float(np.median(flat_per_s or [0.0]))
    m = _mono(x)
    n = int(0.4 * sr)
    crest = None
    if len(m) >= n:
        frames = m[: len(m) // n * n].reshape(-1, n)
        ms = np.mean(frames**2, axis=1)
        live = ms > 1e-8
        if live.any():
            crest = _r(np.median(10 * np.log10(np.max(frames[live] ** 2, axis=1) / ms[live])))
    return {
        "ceiling_db": _r(20 * np.log10(peak)),
        "near_ceiling_pct": round(near, 2),
        "flat_tops_per_s": _r(flat),
        "crest_400ms_db": crest,
    }


def crush_note(c: dict[str, Any]) -> str | None:
    """The note for a `crush` reading past its thresholds, or None. A steady tone (a sine bass, a test tone) sits
    near its own peak a fifth of the time with nothing wrong, so a crest under STEADY_CREST_DB says nothing."""
    if (c.get("crest_400ms_db") or 0.0) < STEADY_CREST_DB:
        return None
    if c.get("near_ceiling_pct", 0) > NEAR_CEILING_PCT or c.get("flat_tops_per_s", 0) > FLAT_TOPS_PER_S:
        return (
            f"{c['near_ceiling_pct']} % of samples sit within {NEAR_DB} dB of the ceiling and there are "
            f"{c['flat_tops_per_s']} flat tops a second: something is clipping or limiting hard. Listen for "
            "flattened hits."
        )
    return None


def kick(x: np.ndarray, sr: int) -> dict[str, Any]:
    """The kick hits: how many, how long its 1-5 kHz band lasts against its 40-120 Hz body (the time centre of each
    band's energy over the hit, as a ratio: fuzz that comes from distorting the body lasts about as long as the body,
    near 1; a click or a noise layer dies first, well under 1), whether the two envelopes move together, how late the
    fuzz peaks after the body, and how
    deep the level falls between hits. Clearest on the kick's own bounce: in a full mix, hats and other parts share
    the 1-5 kHz band. Each hit is read over 150 ms, short of the off-beat at any tempo under 200 BPM."""
    m = _mono(x)
    at = hits(m, sr)
    out: dict[str, Any] = {"count": len(at)}
    if len(at) < 2:
        return out
    n = int(0.15 * sr)
    body, fuzz = _envelope(_band(m, sr, *KICK_BAND), sr, 3), _envelope(_band(m, sr, *FUZZ_BAND), sr, 3)
    whole = _envelope(m, sr, 10)

    times = np.arange(n) / sr

    def centre_s(e: np.ndarray) -> float:  # where the hit's energy sits in time: a click's early, a body's later
        return float(np.sum(times[: len(e)] * e**2) / (np.sum(e**2) + 1e-20))

    ratios, corrs, lags, gaps = [], [], [], []
    for i, p in enumerate(at):
        if p + n <= len(m):
            b, f = body[p : p + n], fuzz[p : p + n]
            ratios.append(centre_s(f) / max(centre_s(b), 1e-4))
            if b.std() > 0 and f.std() > 0:
                corrs.append(float(np.corrcoef(b, f)[0, 1]))
            lags.append((int(np.argmax(f)) - int(np.argmax(b))) / sr * 1000)
        if i + 1 < len(at):
            seg = whole[p : at[i + 1]]
            gaps.append(_db(seg.max() ** 2) - _db(seg.min() ** 2))
    if ratios:
        out["fuzz_length_vs_body"] = round(float(np.median(ratios)), 2)
        out["fuzz_peak_lag_ms"] = _r(np.median(lags))
    if corrs:
        out["fuzz_follows_body"] = round(float(np.median(corrs)), 2)
    if gaps:
        out["gap_depth_db"] = _r(np.median(gaps))
    return out


def bells(x: np.ndarray, sr: int) -> dict[str, Any]:
    """Narrow tones above 3 kHz: how far the strongest stand over their neighbours, and in what share of the frames
    the most persistent one is there. A ringing bell or a whistling resonance scores high on both."""
    m = _mono(x)
    if len(m) < 4096:
        return {}
    f, _, s = signal.stft(m, fs=sr, nperseg=4096)
    keep = (f >= 3000) & (f <= min(10000, 0.45 * sr))
    power = np.abs(s[keep]) ** 2
    if power.sum() < 1e-12:
        return {}
    over = 10 * np.log10(power / (signal.medfilt(power, [31, 1]) + 1e-20) + 1e-20)
    return {
        "tone_over_neighbours_db": _r(np.percentile(over, 99.5)),
        "tone_persistence": round(float((over > 12).mean(axis=1).max()), 2),
    }


def holes(x: np.ndarray, sr: int) -> dict[str, Any]:
    """Sudden dropouts (5 ms under -60 dB with the music around it over -40 dB) and clicks (where a short linear
    prediction misses by far more than usual and the level 2 to 12 ms later is not up 6 dB on the level before,
    as it is after a drum hit), with the first few times in seconds. On the HW002 evaluation set (Desktop/
    hearing-eval, 28 Nov 2026) this finds 20 and 50 ms dropouts, not 5 ms ones, and single-sample clicks of 0.3
    (-10 dBFS) in the drop, not 0.1; a render compared with an earlier render of the same bars finds both."""
    m = _mono(x)
    n = int(0.005 * sr)
    out: dict[str, Any] = {"dropouts": 0, "clicks": 0}
    if len(m) < 20 * n:
        return out
    frames = m[: len(m) // n * n].reshape(-1, n)
    level = 10 * np.log10(np.mean(frames**2, axis=1) + 1e-20)
    around = np.maximum(np.r_[np.full(10, -200.0), level[:-10]], np.r_[level[10:], np.full(10, -200.0)])
    dropped = np.flatnonzero((level < HOLE_DB) & (around > AROUND_DB))
    starts = dropped[np.r_[True, np.diff(dropped) > 1]] if len(dropped) else dropped
    out["dropouts"] = len(starts)
    if len(starts):
        out["dropout_at_s"] = [round(float(i * n / sr), 2) for i in starts[:MAX_TIMES]]
    # clicks: a 24th-order prediction refitted every 2048 samples (one fit for the whole file mistook every hit of a
    # dense mix for a click: 24 on the clean HW002 song), its error against the block's own median
    order, block = 24, 2048
    z = np.zeros(len(m))
    for i in range(order, len(m) - block, block):
        seg = m[i - order : i + block].astype(np.float64)
        r = np.correlate(seg, seg, mode="full")[len(seg) - 1 : len(seg) + order + 1]
        if r[0] < 1e-12:
            continue
        try:
            a = linalg.solve_toeplitz(r[:order], -r[1 : order + 1])
        except (np.linalg.LinAlgError, ValueError):
            continue
        e = np.abs(signal.lfilter(np.r_[1.0, a], [1.0], seg))[order:]
        z[i : i + block] = e / (np.median(e) + 1e-12)
    peaks, _ = signal.find_peaks(z, distance=int(0.01 * sr), height=CLICK_RATIO)
    # a hit's attack also misses the prediction; a click is over at once, a hit leaves the level up after it
    w, gap = int(0.01 * sr), int(0.002 * sr)

    def rms(v: np.ndarray) -> float:
        return float(np.sqrt(np.mean(v**2))) if len(v) else 0.0

    firsts = [
        p for p in peaks if rms(m[p + gap : p + gap + w]) < 2.0 * rms(m[max(0, p - gap - w) : max(0, p - gap)]) + 1e-6
    ]
    out["clicks"] = len(firsts)
    if firsts:
        out["click_at_s"] = [round(float(i / sr), 3) for i in firsts[:MAX_TIMES]]
    return out


def listen(x: np.ndarray, sr: int) -> dict[str, Any]:
    """Every one-file check, and `notes` for any number past its provisional threshold."""
    out: dict[str, Any] = {"crush": crush(x, sr), "kick": kick(x, sr), "bells": bells(x, sr), "holes": holes(x, sr)}
    notes = [n for n in [crush_note(out["crush"])] if n]
    b = out["bells"]
    if b.get("tone_over_neighbours_db", 0) > BELL_PROMINENCE_DB and b.get("tone_persistence", 0) > BELL_PERSISTENCE:
        notes.append("a narrow tone above 3 kHz rings through most of the window: listen for a bell or whistle.")
    h = out["holes"]
    if h["dropouts"]:
        notes.append(f"{h['dropouts']} sudden dropout(s), first at {h['dropout_at_s'][0]} s.")
    if h["clicks"]:
        notes.append(f"{h['clicks']} click(s), first at {h['click_at_s'][0]} s.")
    if notes:
        out["notes"] = notes
    return out


# ---- two files -------------------------------------------------------------------------------------------------------


def align(before: np.ndarray, after: np.ndarray, sr: int, most_s: float = 0.5) -> tuple[np.ndarray, np.ndarray, int]:
    """The two signals lined up (the lag that best matches the first five seconds, at most `most_s`) and cut to the
    same length, and the lag in samples (positive: `after` is late)."""
    span = min(len(before), len(after), 5 * sr)
    c = signal.correlate(after[:span], before[:span], mode="full", method="fft")
    lags = np.arange(-span + 1, span)
    ok = np.abs(lags) <= int(most_s * sr)
    lag = int(lags[ok][np.argmax(c[ok])])
    if lag > 0:
        after = after[lag:]
    elif lag < 0:
        before = before[-lag:]
    n = min(len(before), len(after))
    return before[:n], after[:n], lag


def distortion_ratio(before: np.ndarray, after: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    """Band by band and frame by frame (30 ms, 24 bands from 40 Hz to 16 kHz), the power of `after` over what is left
    when the best single complex gain times `before` is taken away, in dB, as (bands, frames) with NaN where a band
    is empty, and each frame's centre in seconds. A level change, an EQ or a slow limiter is a gain per band and
    frame and scores high; clipping, saturation and fast limiting reshape the waveform within the frame and score
    low."""
    nper = max(64, int(0.03 * sr))
    f, t, b = signal.stft(before, fs=sr, nperseg=nper)
    _, _, a = signal.stft(after, fs=sr, nperseg=nper)
    edges = np.geomspace(40, min(16000, 0.45 * sr), 25)
    rows = []
    for lo, hi in itertools.pairwise(edges):
        m = (f >= lo) & (f < hi)
        if not m.any():
            continue
        bb, aa = b[m], a[m]
        g = np.sum(np.conj(bb) * aa, axis=0) / (np.sum(np.abs(bb) ** 2, axis=0) + 1e-20)
        left = np.sum(np.abs(aa - g * bb) ** 2, axis=0)
        power = np.sum(np.abs(aa) ** 2, axis=0)
        row = 10 * np.log10((power + 1e-20) / (left + 1e-20))
        row[power <= 1e-10 * max(float(power.max()), 1e-20)] = np.nan
        rows.append(row)
    return (np.array(rows) if rows else np.empty((0, len(t)))), t


def added(before: np.ndarray, after: np.ndarray, sr: int) -> dict[str, Any]:
    """What a change added beyond level and EQ, from the file before it and the file after it (the same music).

    `distortion_ratio_db` is the median over every band and frame; `distortion_ratio_at_hits_db` the median over the
    frames that hold a kick hit, where clipping that only touches the peaks shows (a hard clip of the kick's tops
    leaves 98 % of the frames alone)."""
    b, a, lag = align(_mono(before), _mono(after), sr)
    if len(b) < sr // 2 or np.mean(b**2) < 1e-12 or np.mean(a**2) < 1e-12:
        return {"error": "the two files need half a second or more of the same music, neither silent"}
    ratio, frame_t = distortion_ratio(b, a, sr)
    at = hits(b, sr)
    out: dict[str, Any] = {"lag_ms": _r(lag / sr * 1000)}
    if np.isfinite(ratio).any():
        out["distortion_ratio_db"] = _r(np.nanmedian(ratio))
        near = np.zeros(len(frame_t), dtype=bool)
        for p in at:
            near |= np.abs(frame_t - p / sr) <= 0.015
        if near.any() and np.isfinite(ratio[:, near]).any():
            out["distortion_ratio_at_hits_db"] = _r(np.nanmedian(ratio[:, near]))
    gain = np.sqrt(np.mean(a**2) / np.mean(b**2))
    w = int(0.01 * sr)
    lost, flattened, hf = [], [], []
    hb, ha = _band(b, sr, 2000, 12000), _band(a / gain, sr, 2000, 12000)
    for p in at:
        lo, hi = max(0, p - w), p + w
        if hi > len(b):
            continue
        db_, da = b[lo:hi], a[lo:hi] / gain
        pb, pa = _db(np.max(db_**2)), _db(np.max(da**2))
        lost.append(pb - pa)
        flattened.append((pb - _db(np.mean(db_**2))) - (pa - _db(np.mean(da**2))))
        end = min(len(b), p + 6 * w)
        hf.append(_db(np.mean(ha[p:end] ** 2)) - _db(np.mean(hb[p:end] ** 2)))
    if lost:
        out["hits"] = len(lost)
        out["hit_peak_lost_db"] = _r(np.median(lost))
        out["hit_crest_lost_db"] = _r(np.median(flattened))
        out["hit_highs_added_db"] = _r(np.median(hf))
    notes = []
    worst = min(out.get("distortion_ratio_db", 99.0), out.get("distortion_ratio_at_hits_db", 99.0))
    if worst < DISTORTION_RATIO_DB:
        notes.append(
            f"the change reshaped the waveform, not just its level or EQ (distortion ratio {worst} dB"
            f"{' at the kick hits' if worst < out.get('distortion_ratio_db', 99.0) else ''}, under "
            f"{DISTORTION_RATIO_DB:g}): listen for clipping or distortion."
        )
    if out.get("hit_crest_lost_db", 0.0) > CREST_LOSS_DB:
        notes.append(
            f"the kick hits lost {out['hit_crest_lost_db']} dB of crest against the rest: listen for flat hits."
        )
    if notes:
        out["notes"] = notes
    return out


def masking(target: np.ndarray, masker: np.ndarray, sr: int) -> dict[str, Any]:
    """At each hit of `target` (a kick, say) and over the next 80 ms, how loud `masker` is against it in each of the
    target's bands (19 from 40 Hz to 8 kHz, those holding the target's energy): dB, positive where the masker is
    louder. The three worst bands, and the median over all."""
    t, m = _mono(target), _mono(masker)
    n = min(len(t), len(m))
    t, m = t[:n], m[:n]
    at = hits(t, sr)
    if not len(at):
        return {"error": "the target has no hits to measure at"}
    f, _, ts = signal.stft(t, fs=sr, nperseg=2048, noverlap=1024)
    _, _, ms = signal.stft(m, fs=sr, nperseg=2048, noverlap=1024)
    frames = sorted({int(i) for p in at for i in range(p // 1024, p // 1024 + max(1, int(0.08 * sr) // 1024))})
    frames = [i for i in frames if i < ts.shape[1]]
    tp, mp = np.abs(ts[:, frames]) ** 2, np.abs(ms[:, frames]) ** 2
    edges = np.geomspace(40, min(8000, 0.45 * sr), 20)
    total = float(tp.sum())
    bands = {}
    for lo, hi in itertools.pairwise(edges):
        k = (f >= lo) & (f < hi)
        et, em = float(tp[k].sum()), float(mp[k].sum())
        if et > 1e-3 * total:
            bands[f"{lo:.0f}-{hi:.0f} Hz"] = _r(_db(em) - _db(et))
    if not bands:
        return {"error": "the target has no energy at its hits"}
    worst = sorted(bands.items(), key=lambda kv: -kv[1])[:3]
    out: dict[str, Any] = {
        "hits": len(at),
        "masker_vs_target_db": _r(np.median(list(bands.values()))),
        "worst_bands": dict(worst),
    }
    if worst[0][1] > MASKED_DB:
        out["notes"] = [
            f"at the target's hits the masker is louder than it in {sum(v > MASKED_DB for v in bands.values())} of "
            f"its bands, most in {worst[0][0]} (+{worst[0][1]} dB): listen for the target getting buried."
        ]
    return out
