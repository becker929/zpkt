"""Test and calibration signals.

Probe signals are meant to be dragged into Ableton, run through a device,
exported, and measured against the dry file with `eq-diff` or `comp-probe`.
"""

from __future__ import annotations

import numpy as np
from scipy import signal

from .arrays import FloatArray, Json
from .util import lin


def sine(
    freq: float, dbfs: float, dur: float, sr: int, ch: int = 2, phase: float = 0.0, fade_ms: float = 0.0
) -> FloatArray:
    """Sine with PEAK at dbfs (dBFS sample-peak convention)."""
    t = np.arange(round(dur * sr)) / sr
    s = lin(dbfs) * np.sin(2 * np.pi * freq * t + phase)
    if fade_ms:
        s *= _fade(len(s), sr, fade_ms)
    return np.repeat(s[:, None], ch, axis=1)


def _fade(n: int, sr: int, ms: float) -> FloatArray:
    k = np.arange(n)
    nf = max(1, int(sr * ms / 1000))
    return np.minimum(1.0, np.minimum(k, n - 1 - k) / nf)


def pink(
    dur: float,
    sr: int,
    ch: int = 2,
    seed: int = 0,
    rms_dbfs: float | None = None,
    band: tuple[float, float] | None = None,
) -> FloatArray:
    """Pink noise by 1/f spectral shaping; optional band-limit and RMS level.
    rms_dbfs uses the plain (not sine-referenced) RMS."""
    rng = np.random.default_rng(seed)
    n = round(dur * sr)
    X = np.fft.rfft(rng.standard_normal((n, ch)), axis=0)
    f = np.fft.rfftfreq(n, 1 / sr)
    shape = np.zeros_like(f)
    shape[1:] = 1 / np.sqrt(f[1:])
    if band:
        lo, hi = band
        shape[(f < lo) | (f > hi)] = 0
    y = np.fft.irfft(X * shape[:, None], n=n, axis=0)
    y /= np.sqrt(np.mean(y**2))
    return y * (lin(rms_dbfs) if rms_dbfs is not None else lin(-20))


def white(dur: float, sr: int, ch: int = 2, seed: int = 0, rms_dbfs: float = -20) -> FloatArray:
    rng = np.random.default_rng(seed)
    return rng.standard_normal((int(dur * sr), ch)) * lin(rms_dbfs)


def bandlimited_click(
    sr: int, peak: float = 0.9, offset_frac: float = 0.37, cutoff: float = 0.4, dur: float = 1.0, ch: int = 2
) -> FloatArray:
    """One isolated band-limited pulse whose true peak (= `peak`) falls BETWEEN samples.
    Worst case for a true-peak meter; the answer is known exactly."""
    n = int(dur * sr)
    t = np.arange(n) - (n // 2 + offset_frac)
    h = np.sinc(2 * cutoff * t) * np.kaiser(n, 12)
    h = h / (2 * cutoff) * (2 * cutoff)  # sinc(0) = 1 at the fractional centre
    return np.repeat((peak * h)[:, None], ch, axis=1)


# --------------------------------------------------- compressor probe
COMP_PROBE_LAYOUT: Json = {
    "freq_hz": 1000.0,
    "ramp": [0.5, 20.5],  # seconds: -60 -> 0 dBFS linear-in-dB ramp
    "steps": [  # (start, end, direction) of each hold after a step
        [21.0, 23.0, "up"],
        [23.0, 25.0, "down"],
        [25.0, 27.0, "up"],
        [27.0, 29.0, "down"],
        [29.0, 31.0, "up"],
        [31.0, 33.0, "down"],
    ],
    "step_levels_dbfs": [-40.0, -10.0],
    "total_s": 33.5,
}


def comp_probe(sr: int = 44100, ch: int = 2) -> tuple[FloatArray, Json]:
    """1 kHz tone: silence, a 20 s level ramp (-60..0 dBFS), then three 30 dB up/down steps.
    Render it through a compressor with makeup OFF (or note the makeup), export, then
    `zpkt audio comp-probe probe.wav render.wav`."""
    lay = COMP_PROBE_LAYOUT
    n = int(lay["total_s"] * sr)
    t = np.arange(n) / sr
    level = np.full(n, -120.0)
    a, b = lay["ramp"]
    m = (t >= a) & (t < b)
    level[m] = -60 + 60 * (t[m] - a) / (b - a)
    lo, hi = lay["step_levels_dbfs"]
    level[(t >= b) & (t < lay["steps"][0][0])] = lo
    for s0, s1, kind in lay["steps"]:
        level[(t >= s0) & (t < s1)] = hi if kind == "up" else lo
    level[t >= lay["steps"][-1][1]] = -120.0
    s = lin(level) * np.sin(2 * np.pi * lay["freq_hz"] * t)
    return np.repeat(s[:, None], ch, axis=1), lay


def eq_probe(sr: int = 44100, dur: float = 20.0, ch: int = 2, seed: int = 1) -> FloatArray:
    """Pink noise at -20 dBFS RMS: run it through an EQ, export, then `zpkt audio eq-diff`."""
    return pink(dur, sr, ch, seed=seed, rms_dbfs=-20)


def kcal_files(sr: int = 44100, dur: float = 60.0) -> dict[str, FloatArray]:
    """K-System calibration: pink noise at -20/-14/-12 dBFS RMS (sine-referenced, AES-17),
    full band and 500 Hz-2 kHz band, left-only and right-only.
    Play each; set monitor gain so one speaker reads 83 dB SPL C-weighted slow at K-20."""
    out = {}
    for k in (20, 14, 12):
        for band, name in ((None, "fullband"), ((500, 2000), "500-2k")):
            # AES-17 RMS reads +3.01 dB vs plain RMS for noise; so plain RMS = -K - 3.01
            y = pink(dur, sr, 1, seed=k, rms_dbfs=-k - 3.0103, band=band)
            z = np.zeros_like(y)
            out[f"K-{k}_{name}_L.wav"] = np.hstack([y, z])
            out[f"K-{k}_{name}_R.wav"] = np.hstack([z, y])
    return out


def kick_loop(sr: int = 44100, bpm: float = 160, bars: int = 4, ch: int = 2, seed: int = 0) -> FloatArray:
    """Four-on-the-floor synthetic kick with a sharp click and a 200 ms body, plus a
    quiet sustained rumble. Known structure for calibrating punch measures."""
    rng = np.random.default_rng(seed)
    beat = 60 / bpm
    n = int(bars * 4 * beat * sr)
    y = np.zeros(n)
    k = int(0.3 * sr)
    t = np.arange(k) / sr
    f = 50 + 150 * np.exp(-t / 0.02)
    body = np.sin(2 * np.pi * np.cumsum(f) / sr) * np.exp(-t / 0.12)
    click = rng.standard_normal(k) * np.exp(-t / 0.002) * 0.8
    kick = 0.5 * body + click * 0.5
    for i in range(bars * 4):
        a = int(i * beat * sr)
        y[a : a + k] += kick[: n - a]
    y += 0.03 * np.sin(2 * np.pi * 45 * np.arange(n) / sr)
    y *= 0.5 / np.max(np.abs(y))
    return np.repeat(y[:, None], ch, axis=1)


def song_sections(
    sr: int = 44100, bpm: float = 160.0, ch: int = 2, seed: int = 0, dropout_bar: int | None = None
) -> tuple[FloatArray, dict[str, list[int]]]:
    """A techno-shaped song with a known layout, for calibrating sections.py.

    intro 8 bars (kick + hats) | break bars 9-16 (no kick, quiet pad) |
    drop 8 bars (kick + hats) | peak (kick + hats 6.02 dB louder, as many bars
    as sections.peak_window spans) | outro 8 bars (kick + hats).
    The kick is a clickless 50-200 Hz sweep, so the 2-16 kHz band is all hats.
    `dropout_bar` (1-based) silences the kick for one bar.
    Returns (x, truth) with 1-based inclusive bar ranges."""
    rng = np.random.default_rng(seed)
    beat = 60 / bpm
    bar = 4 * beat
    wb = max(1, round(30.0 / bar))
    layout = [
        ("intro", 8, True, 1.0),
        ("break", 8, False, 0.0),
        ("drop", 8, True, 1.0),
        ("peak", wb, True, 2.0),
        ("outro", 8, True, 1.0),
    ]
    nbars = sum(n for _, n, _, _ in layout)
    n = int(nbars * bar * sr) + sr
    y = np.zeros(n)
    k = int(0.25 * sr)
    t = np.arange(k) / sr
    kick = np.sin(2 * np.pi * np.cumsum(50 + 150 * np.exp(-t / 0.03)) / sr) * np.exp(-t / 0.1)
    h = int(0.04 * sr)
    sos = signal.butter(4, 6000, "high", fs=sr, output="sos")
    hat = signal.sosfilt(sos, rng.standard_normal(h)) * np.exp(-np.arange(h) / sr / 0.01)
    b0 = 0
    truth = {}
    for name, nb, has_kick, hat_amp in layout:
        truth[name] = [b0 + 1, b0 + nb]
        for b in range(b0, b0 + nb):
            for q in range(4):
                a = int((b * bar + q * beat) * sr)
                if has_kick and b + 1 != dropout_bar:
                    y[a : a + k] += 0.6 * kick
                if hat_amp:
                    o = int((b * bar + (q + 0.5) * beat) * sr)
                    y[o : o + h] += 0.05 * hat_amp * hat
        b0 += nb
    a, e = int((truth["break"][0] - 1) * bar * sr), int(truth["break"][1] * bar * sr)
    pad = signal.sosfilt(signal.butter(2, [300, 3000], "bandpass", fs=sr, output="sos"), rng.standard_normal(e - a))
    y[a:e] += 0.01 * pad
    y *= 0.5 / np.max(np.abs(y))
    return np.repeat(y[:, None], ch, axis=1), truth


def drone(sr: int = 44100, dur: float = 40.0, ch: int = 2, seed: int = 0) -> FloatArray:
    """A beatless drone (zpkt#233): five detuned low sines, each swelling at its own slow rate (0.03-0.11 Hz), and
    300-4000 Hz noise swelling at 0.05 Hz. No onset repeats, so it has no pulse at any tempo."""
    rng = np.random.default_rng(seed)
    n = int(dur * sr)
    t = np.arange(n) / sr
    y = np.zeros(n)
    for i, f in enumerate((55.0, 55.4, 82.6, 110.3, 164.8)):
        y += np.sin(2 * np.pi * f * t + i) * (0.6 + 0.4 * np.sin(2 * np.pi * rng.uniform(0.03, 0.11) * t + i))
    nz = signal.sosfilt(signal.butter(2, [300, 4000], "bandpass", fs=sr, output="sos"), rng.standard_normal(n))
    y += 0.5 * nz * (0.5 + 0.5 * np.sin(2 * np.pi * 0.05 * t))
    y *= 0.5 / np.max(np.abs(y))
    return np.repeat(y[:, None], ch, axis=1)


def one_side_clipped(sr: int = 44100, bars: int = 8, side: int = 1, drive_db: float = 9.5) -> FloatArray:
    """A stereo mix limited hard on one channel only (zpkt#233): kick_loop over a pink bed that differs left and
    right, both channels peaking at -1 dBFS, then channel `side` driven drive_db into a hard clip at -1 dBFS. The
    other channel fills the clipped one's flat tops in on the mid."""
    kick = kick_loop(sr, bpm=160, bars=bars)
    bed = pink(len(kick) / sr, sr, ch=2, seed=3, rms_dbfs=-30)
    n = min(len(kick), len(bed))
    x = kick[:n] + bed[:n]
    x *= lin(-1.0) / np.max(np.abs(x), axis=0)
    x[:, side] = np.clip(x[:, side] * lin(drive_db), -lin(-1.0), lin(-1.0))
    return x


def tempo_track(
    sr: int = 44100,
    bpm: float = 120.0,
    bars: int = 24,
    lead_beats: float = 0.0,
    bass: str | None = None,
    kick_every: int = 1,
    ch: int = 2,
    seed: int = 0,
    fade_bars: int = 0,
    fade_db: float = 12.0,
) -> FloatArray:
    """A track with a known tempo and beat 1, for calibrating sections.tempo and anchor.

    A 50-200 Hz kick every `kick_every` beats (2 = half-time feel: the tempo is still `bpm`), off-beat hats, and
    optionally a 55 Hz bass on straight eighths (bass="eighths") or dotted eighths (bass="dotted"), after
    `lead_beats` beats of silence. Beat 1 is at lead_beats * 60 / bpm seconds. `fade_bars`: the whole mix fades out
    over the last that many bars, falling fade_db in a straight line in dB (every band at once: one fade)."""
    rng = np.random.default_rng(seed)
    beat = 60 / bpm
    n = int((lead_beats + bars * 4) * beat * sr) + sr
    y = np.zeros(n)
    k = int(0.25 * sr)
    t = np.arange(k) / sr
    kick = np.sin(2 * np.pi * np.cumsum(50 + 150 * np.exp(-t / 0.03)) / sr) * np.exp(-t / 0.1)
    h = int(0.04 * sr)
    hat = signal.sosfilt(signal.butter(4, 6000, "high", fs=sr, output="sos"), rng.standard_normal(h))
    hat *= np.exp(-np.arange(h) / sr / 0.01)
    nb_ = int(0.12 * sr)
    bt = np.arange(nb_) / sr
    note = np.sin(2 * np.pi * 55 * bt) * np.exp(-bt / 0.05)
    for q in range(bars * 4):
        a = int((lead_beats + q) * beat * sr)
        if q % kick_every == 0:
            y[a : a + k] += 0.6 * kick
        o = int((lead_beats + q + 0.5) * beat * sr)
        y[o : o + h] += 0.05 * hat
    if bass:
        step = {"eighths": 0.5, "dotted": 0.75}[bass]
        p = 0.0
        while p < bars * 4:
            a = int((lead_beats + p) * beat * sr)
            y[a : a + nb_] += 0.3 * note
            p += step
    if fade_bars:
        a, e = int((lead_beats + (bars - fade_bars) * 4) * beat * sr), int((lead_beats + bars * 4) * beat * sr)
        g = np.ones(n)
        g[a:e] = 10 ** (-fade_db * np.arange(e - a) / (e - a) / 20)
        g[e:] = 10 ** (-fade_db / 20)
        y *= g
    y *= 0.5 / np.max(np.abs(y))
    return np.repeat(y[:, None], ch, axis=1)


def section_track(
    sr: int = 44100,
    bpm: float = 140.0,
    step_db: float = 3.0,
    ch: int = 2,
    seed: int = 0,
) -> tuple[FloatArray, Json]:
    """48 bars with known section boundaries, for calibrating sections.boundaries / ramps (zpkt#225).

    Bars 1-8 kick and hats; 9 a 55 Hz bass enters (layer cliff); 17 a 1.2 kHz stab enters (mid cliff); 21 white
    noise enters over every band, the highs and mids rising a few dB (broadband entry); 25-32 a break, kick and bass
    out; 33 they return; 37 the stab steps up by step_db (a small step in one band); 41-48 the hats rise 9 dB in a
    straight line (a graded build, about 1.3 dB a bar). Returns (x, truth) with truth = {boundaries: [bar, ...],
    ramp: [first, last], ramp_band, step_bar}."""
    rng = np.random.default_rng(seed)
    beat = 60 / bpm
    nbars = 48
    n = int(nbars * 4 * beat * sr) + sr
    y = np.zeros(n)
    k = int(0.25 * sr)
    t = np.arange(k) / sr
    kick = np.sin(2 * np.pi * np.cumsum(50 + 150 * np.exp(-t / 0.03)) / sr) * np.exp(-t / 0.1)
    h = int(0.04 * sr)
    hat = signal.sosfilt(signal.butter(4, 6000, "high", fs=sr, output="sos"), rng.standard_normal(h))
    hat *= np.exp(-np.arange(h) / sr / 0.01)
    nn = int(0.12 * sr)
    bt = np.arange(nn) / sr
    bass = np.sin(2 * np.pi * 55 * bt) * np.exp(-bt / 0.08)
    stab = np.sin(2 * np.pi * 1200 * bt) * np.exp(-bt / 0.04)
    for q in range(nbars * 4):
        bar = q // 4 + 1
        a = int(q * beat * sr)
        brk = 25 <= bar <= 32
        if not brk:
            y[a : a + k] += 0.6 * kick
        o = int((q + 0.5) * beat * sr)
        ramp_db = 9.0 * (q - 40 * 4) / (8 * 4 - 1) if bar >= 41 else 0.0
        y[o : o + h] += 0.2 * 10 ** (ramp_db / 20) * hat
        if bar >= 9 and not brk:
            for e in (0.0, 0.5):
                b0 = int((q + e) * beat * sr)
                y[b0 : b0 + nn] += 0.8 * bass
        if bar >= 17:
            g = 10 ** (step_db / 20) if bar >= 37 else 1.0
            s0 = int((q + 0.75) * beat * sr)
            y[s0 : s0 + nn] += 0.15 * g * stab
    a21 = int(20 * 4 * beat * sr)
    y[a21:] += 0.02 * rng.standard_normal(n - a21)
    y *= 0.5 / np.max(np.abs(y))
    truth: Json = {"boundaries": [9, 17, 21, 25, 33, 37], "ramp": [41, 48], "ramp_band": "high_2k_16k", "step_bar": 37}
    return np.repeat(y[:, None], ch, axis=1), truth


def groove_track(
    sr: int = 44100,
    bpm: float = 128.0,
    bars: int = 16,
    low: str = "beat",
    swing_ms: float | None = 0.0,
    lead_s: float = 0.0,
    ch: int = 2,
    seed: int = 0,
    click_lead_ms: float | None = None,
) -> FloatArray:
    """A groove with known rhythm answers, for calibrating meters.rhythm (zpkt#224).

    low="beat": a kick and a 90 Hz bass note on every beat, the same every beat (r4 and r16 near 1).
    low="bar": no kick; a 90 Hz bass on steps 1, 4, 7, 11, 14 of the bar (a bar-long figure: r4 low, r16 near 1).
    low="random": that bass on random steps, different every bar (r4 and r16 low).
    Hats on every 16th, the second and fourth of each beat `swing_ms` late (None: hats on the 8ths only, so no
    16ths to read). `lead_s` seconds of silence first. `click_lead_ms` (low="beat"): each kick also has a loud 5-10 kHz
    click that many ms ahead of the grid, as a kick's attack click reads ahead of its body (zpkt#233)."""
    rng = np.random.default_rng(seed)
    beat = 60.0 / bpm
    step = beat / 4
    n = int((lead_s + bars * 4 * beat) * sr) + sr
    y = np.zeros(n)
    k = int(0.2 * sr)
    t = np.arange(k) / sr
    kick = np.sin(2 * np.pi * np.cumsum(50 + 120 * np.exp(-t / 0.02)) / sr) * np.exp(-t / 0.08)
    nn = int(step * 0.9 * sr)
    bt = np.arange(nn) / sr
    bass = np.sin(2 * np.pi * 90 * bt) * np.minimum(1.0, (nn - np.arange(nn)) / (0.005 * sr))
    h = int(0.02 * sr)
    hat = signal.sosfilt(signal.butter(4, 6000, "high", fs=sr, output="sos"), rng.standard_normal(h))
    hat *= np.exp(-np.arange(h) / sr / 0.004)
    figure = (0, 3, 6, 10, 13)
    c = int(0.003 * sr)
    click = signal.sosfilt(signal.butter(4, [5000, 10000], "bandpass", fs=sr, output="sos"), rng.standard_normal(c))
    click *= np.exp(-np.arange(c) / sr / 0.001) / np.max(np.abs(click))
    for b in range(bars):
        on = (
            range(0, 16, 4)
            if low == "beat"
            else figure
            if low == "bar"
            else sorted(rng.choice(16, size=5, replace=False).tolist())
        )
        for s in range(16):
            a = int((lead_s + (b * 16 + s) * step) * sr)
            if low == "beat" and s % 4 == 0:
                y[a : a + k] += 0.6 * kick
                if click_lead_ms is not None:
                    o = max(0, a - int(click_lead_ms / 1000.0 * sr))
                    y[o : o + c] += 0.5 * click[: len(y) - o]
            if s in on:
                y[a : a + nn] += 0.4 * bass
            if swing_ms is None and s % 2:
                continue
            late = (swing_ms or 0.0) / 1000.0 if s % 2 else 0.0
            o = int((lead_s + (b * 16 + s) * step + late) * sr)
            y[o : o + h] += 0.08 * hat
    y *= 0.5 / np.max(np.abs(y))
    return np.repeat(y[:, None], ch, axis=1)
