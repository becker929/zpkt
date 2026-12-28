"""Known-answer checks for every instrument.

Each check returns rows: (instrument, case, expected, measured, tolerance, ok, basis).
`basis` names where the expected value comes from:
  EBU-3341 / EBU-3342 / BS.1770  -> published standard test cases (re-synthesised here)
  analytic                       -> closed-form maths
  self-consistency               -> the instrument recovers a known processor's settings
  cross-check                    -> an independent implementation (pyloudnorm, ffmpeg ebur128)

Run: python3 -m mlab calibrate   or   python3 -m pytest calibration -q
"""

from __future__ import annotations

import datetime as dt
import gzip
import os
import re
import shutil
import subprocess
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
LAB = os.path.dirname(HERE)
sys.path.insert(0, LAB)

from zpkt.audio.meters import als, bitdepth, compare, delivery, dsp, dynamics, premaster, siggen  # noqa: E402
from zpkt.audio.meters import io as aio  # noqa: E402
from zpkt.audio.meters import loudness as L  # noqa: E402
from zpkt.audio.meters import spectrum as S  # noqa: E402
from zpkt.audio.meters.util import db, lin  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
HW = os.path.join(LAB, "audio", "hw002")


def row(inst, case, exp, meas, tol, basis):
    ok = abs(meas - exp) <= tol if isinstance(exp, (int, float)) else bool(meas == exp)
    return {
        "instrument": inst,
        "case": case,
        "expected": exp,
        "measured": meas,
        "tol": tol,
        "ok": bool(ok),
        "basis": basis,
    }


def seq(parts, sr, f=1000.0):
    return np.vstack([siggen.sine(f, lv, d, sr) for lv, d in parts])


# ------------------------------------------------------------------ loudness
def check_kweighting():
    ref = [
        (1.53512485958697, -2.69169618940638, 1.19839281085285, -1.69065929318241, 0.73248077421585),
        (1.0, -2.0, 1.0, -1.99004745483398, 0.99007225036621),
    ]
    rows = []
    for i, ((b, a), rf) in enumerate(zip(L.k_weighting(48000), ref, strict=True)):
        got = (*b, a[1], a[2])
        err = max(abs(g - e) for g, e in zip(got, rf, strict=True))
        rows.append(
            row(
                "loudness",
                f"K-weighting stage {i + 1} coefficients @48k (max abs err)",
                0.0,
                float(err),
                1e-8,
                "BS.1770",
            )
        )
    return rows


def check_ebu3341():
    rows = []
    cases = [
        ("1: -23 dBFS 20 s", [(-23, 20)], -23.0),
        ("2: -33 dBFS 20 s", [(-33, 20)], -33.0),
        ("3: -36/-23/-36", [(-36, 10), (-23, 60), (-36, 10)], -23.0),
        ("4: -72/-36/-23/-36/-72", [(-72, 10), (-36, 10), (-23, 60), (-36, 10), (-72, 10)], -23.0),
        ("5: -26/-20/-26 x 20.1 s", [(-26, 20.1), (-20, 20.1), (-26, 20.1)], -23.0),
    ]
    for name, parts, exp in cases:
        rows.append(
            row(
                "loudness",
                f"integrated, Tech 3341 case {name}",
                exp,
                float(L.integrated(seq(parts, 48000), 48000)),
                0.1,
                "EBU-3341",
            )
        )
    for sr in (44100, 96000):
        rows.append(
            row(
                "loudness",
                f"integrated case 1 at {sr} Hz",
                -23.0,
                float(L.integrated(seq([(-23, 20)], sr), sr)),
                0.1,
                "EBU-3341",
            )
        )
    x = seq([(-23, 20)], 48000)
    rows.append(
        row("loudness", "momentary max, steady -23 tone", -23.0, float(L.momentary(x, 48000).max()), 0.1, "EBU-3341")
    )
    rows.append(
        row("loudness", "short-term max, steady -23 tone", -23.0, float(L.short_term(x, 48000).max()), 0.1, "EBU-3341")
    )
    return rows


def check_ebu3342():
    rows = []
    for name, parts, exp in [
        ("1: -20/-30", [(-20, 20), (-30, 20)], 10),
        ("2: -20/-15", [(-20, 20), (-15, 20)], 5),
        ("3: -40/-20", [(-40, 20), (-20, 20)], 20),
        ("4: -50/-35/-20/-35/-50", [(-50, 20), (-35, 20), (-20, 20), (-35, 20), (-50, 20)], 15),
    ]:
        rows.append(
            row(
                "loudness",
                f"LRA, Tech 3342 case {name}",
                exp,
                float(L.analyze(seq(parts, 48000), 48000).lra),
                1.0,
                "EBU-3342",
            )
        )
    return rows


def check_truepeak():
    rows = []
    sr = 48000
    n = sr * 2
    k = np.arange(n)
    fade = np.minimum(1, np.minimum(k, n - 1 - k) / (0.05 * sr))
    s = np.sin(2 * np.pi * 0.25 * k + np.pi / 4) * fade
    s /= np.abs(s[2400:-2400]).max()
    rows.append(
        row(
            "true peak",
            "fs/4 sine at 45°: TP - sample peak",
            3.0103,
            L.true_peak(s[:, None], sr) - L.sample_peak(s[:, None]),
            0.05,
            "analytic",
        )
    )
    c = siggen.bandlimited_click(sr, 0.9, 0.37)
    rows.append(
        row(
            "true peak",
            "isolated band-limited pulse, peak between samples",
            float(db(0.9)),
            L.true_peak(c, sr),
            0.1,
            "analytic",
        )
    )
    rows.append(
        row(
            "true peak",
            "same pulse: sample peak under-reads by > 0.3 dB",
            True,
            bool(L.sample_peak(c) < db(0.9) - 0.3),
            0,
            "analytic",
        )
    )
    rng = np.random.default_rng(3)
    errs = [
        L.true_peak((np.sin(2 * np.pi * f * k / sr + ph) * fade)[:, None], sr)
        for f, ph in zip(rng.uniform(0.02, 0.45, 60) * sr, rng.uniform(0, 2 * np.pi, 60), strict=True)
    ]
    rows.append(
        row(
            "true peak",
            "60 random full-scale sines 0.02-0.45 fs: worst |error| dB",
            0.0,
            float(np.max(np.abs(errs))),
            0.1,
            "analytic",
        )
    )
    x = siggen.pink(10, 44100, seed=5, rms_dbfs=-12)
    y = dsp.limiter(x, 44100, ceiling_db=-1.0)
    rows.append(
        row(
            "true peak",
            "reference limiter holds -1 dBTP on hot pink noise (TP)",
            -1.0,
            L.true_peak(y, 44100),
            0.05,
            "self-consistency",
        )
    )
    return rows


def check_crossref(hw_files=()):
    """Independent implementations: pyloudnorm (integrated) and ffmpeg ebur128 (I, LRA, TP)."""
    rows = []
    sr = 48000
    signals = {
        "pink -20 dBFS": siggen.pink(20, sr, seed=2, rms_dbfs=-20),
        "EBU 3342 case 4": seq([(-50, 20), (-35, 20), (-20, 20), (-35, 20), (-50, 20)], sr),
    }
    for f in hw_files:
        a = aio.load(f)
        signals[os.path.basename(f)] = (a.x, a.sr)
    try:
        import pyloudnorm as pyln
    except ImportError:
        pyln = None
    for name, v in signals.items():
        x, fs = v if isinstance(v, tuple) else (v, sr)
        mine = L.analyze(x, fs)
        if pyln:
            rows.append(
                row(
                    "loudness",
                    f"integrated vs pyloudnorm: {name}",
                    float(pyln.Meter(fs).integrated_loudness(x)),
                    float(mine.integrated),
                    0.1,
                    "cross-check",
                )
            )
        ff = ffmpeg_ebur128(x, fs)
        if ff:
            rows.append(
                row(
                    "loudness",
                    f"integrated vs ffmpeg ebur128: {name}",
                    ff["I"],
                    float(mine.integrated),
                    0.2,
                    "cross-check",
                )
            )
            rows.append(
                row("loudness", f"LRA vs ffmpeg ebur128: {name}", ff["LRA"], float(mine.lra), 0.5, "cross-check")
            )
            rows.append(
                row("true peak", f"TP vs ffmpeg ebur128: {name}", ff["TP"], float(mine.true_peak), 0.3, "cross-check")
            )
    return rows


def ffmpeg_ebur128(x, sr):
    if not shutil.which("ffmpeg"):
        return None
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.wav")
        aio.save(p, x, sr)
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", p, "-af", "ebur128=peak=true", "-f", "null", "-"],
            capture_output=True,
            text=True,
        )
    txt = res.stderr.split("Summary:")[-1]
    try:
        integrated = float(re.search(r"I:\s+(-?[\d.]+) LUFS", txt).group(1))
        LRA = float(re.search(r"LRA:\s+(-?[\d.]+) LU", txt).group(1))
        TP = float(re.search(r"Peak:\s+(-?[\d.]+) dBFS", txt).group(1))
    except AttributeError:
        return None
    return {"I": integrated, "LRA": LRA, "TP": TP}


# ------------------------------------------------------------------ dynamics
def check_dynamics():
    rows = []
    sr = 44100
    rows.append(
        row(
            "dynamics",
            "crest factor of a sine (dB)",
            3.0103,
            dynamics.crest_db(siggen.sine(100, -6, 2, sr)),
            0.01,
            "analytic",
        )
    )
    sq = np.sign(np.sin(2 * np.pi * 100 * np.arange(sr) / sr))[:, None] * 0.5
    rows.append(row("dynamics", "crest factor of a square wave (dB)", 0.0, dynamics.crest_db(sq), 0.01, "analytic"))
    gr = dsp.gain_computer(np.array([-10.0]), -20.0, 4.0, 0.0)[0]
    rows.append(row("dynamics", "gain computer: 10 dB over, 4:1 -> 7.5 dB GR", 7.5, float(gr), 1e-9, "analytic"))
    kl = siggen.kick_loop(sr)
    base = dynamics.transient_contrast(kl, sr)["transient_contrast_median_db"]
    slow = dynamics.transient_contrast(dsp.compressor(kl, sr, -30, 4, 30, 80, 0), sr)["transient_contrast_median_db"]
    fast = dynamics.transient_contrast(dsp.compressor(kl, sr, -30, 4, 0.1, 80, 0), sr)["transient_contrast_median_db"]
    rows.append(
        row(
            "dynamics",
            "punch: slow-attack comp raises hit-vs-body contrast (> +2 dB)",
            True,
            bool(slow - base > 2),
            0,
            "self-consistency",
        )
    )
    rows.append(
        row(
            "dynamics",
            "punch: 0.1 ms attack gives > 3 dB less contrast than 30 ms",
            True,
            bool(slow - fast > 3),
            0,
            "self-consistency",
        )
    )
    lim = dsp.limiter(kl * lin(12), sr, -1.0)
    rows.append(
        row(
            "dynamics",
            "punch: 12 dB into a limiter lowers contrast (> 2 dB)",
            True,
            bool(base - dynamics.transient_contrast(lim, sr)["transient_contrast_median_db"] > 2),
            0,
            "self-consistency",
        )
    )
    probe, lay = siggen.comp_probe(sr)
    wet = dsp.compressor(probe, sr, -20, 4, 10, 100, 6)
    delayed = np.vstack([np.zeros((1024, 2)), wet])[: len(wet)]  # plugin latency
    d2, w2, lag = dynamics.probe_align(probe, delayed)
    est = dynamics.comp_probe(d2, w2, sr, lay)
    rows.append(
        row("comp-probe", "1024-sample plugin latency found by onset alignment", 1024, lag, 0, "self-consistency")
    )
    rows.append(
        row(
            "comp-probe",
            "attack ms with 1024-sample latency (10 ms set)",
            10,
            est.get("attack_ms", -1),
            2.0,
            "self-consistency",
        )
    )
    rows.append(
        row(
            "comp-probe",
            "release ms with 1024-sample latency (100 ms set)",
            100,
            est.get("release_ms", -1),
            20.0,
            "self-consistency",
        )
    )
    for th, ra, kn, at, rl in [(-30, 4, 6, 10, 100), (-18, 2, 0, 1, 50), (-24, 8, 10, 30, 300)]:
        wet = dsp.compressor(probe, sr, th, ra, at, rl, kn, detector="peak")
        est = dynamics.comp_probe(probe, wet, sr, lay)
        tag = f"thr {th} / {ra}:1 / knee {kn} / A {at} ms / R {rl} ms"
        rows.append(row("comp-probe", f"threshold, {tag}", th, est["threshold_db"], 1.5, "self-consistency"))
        rows.append(row("comp-probe", f"ratio, {tag}", ra, est["ratio"], 0.15 * ra, "self-consistency"))
        rows.append(
            row("comp-probe", f"attack ms, {tag}", at, est.get("attack_ms", -1), max(2.0, 0.2 * at), "self-consistency")
        )
        rows.append(
            row(
                "comp-probe",
                f"release ms, {tag}",
                rl,
                est.get("release_ms", -1),
                max(4.0, 0.2 * rl),
                "self-consistency",
            )
        )
    return rows


# ------------------------------------------------------------------ spectrum / EQ
def check_spectrum():
    rows = []
    sr = 44100
    x = siggen.pink(30, sr, seed=4)
    tb = S.tonal_balance(x, sr)
    rows.append(row("spectrum", "pink noise density slope (dB/oct)", -3.01, tb["slope_db_per_oct"], 0.3, "analytic"))
    bands = [v for c, v in tb["third_octave"] if 100 <= c <= 10000]
    rows.append(
        row(
            "spectrum",
            "pink noise 1/3-oct band spread 100 Hz-10 kHz (max-min dB)",
            0.0,
            float(max(bands) - min(bands)),
            1.5,
            "analytic",
        )
    )
    s = siggen.sine(1000, -10, 5, sr)
    to = S.third_octave(s, sr)
    i = int(np.argmin([abs(c - 1000) for c, _ in to]))
    rows.append(
        row(
            "spectrum",
            "1 kHz sine lands in the 1 kHz band (> 30 dB above neighbours)",
            True,
            bool(to[i][1] - max(to[i - 1][1], to[i + 1][1]) > 30),
            0,
            "analytic",
        )
    )
    bandsEQ = [
        {"type": "peak", "f": 1000, "gain_db": 6, "q": 1.0},
        {"type": "lowshelf", "f": 100, "gain_db": -4, "q": 0.707},
        {"type": "highshelf", "f": 8000, "gain_db": 3, "q": 0.707},
    ]
    y = dsp.eq(x, sr, bandsEQ)
    res = S.eq_diff(x, y, sr)
    f = np.array(res["freq_hz"])
    g = np.array(res["gain_db"])
    for fq in (40, 100, 1000, 3000, 12000):
        exp = float(sum(dsp.biquad_response_db(b["type"], b["f"], sr, b["gain_db"], b["q"], [fq])[0] for b in bandsEQ))
        rows.append(
            row("eq-diff", f"recovered EQ gain at {fq} Hz", exp, float(np.interp(fq, f, g)), 0.3, "self-consistency")
        )
    for ph in (40, 60, 80):
        _, lp = S.iso226(ph, [1000])
        rows.append(
            row(
                "equal-loudness", f"ISO 226 contour at 1 kHz equals {ph} phon", float(ph), float(lp[0]), 0.05, "ISO 226"
            )
        )
    _, lo = S.iso226(40, [50])
    rows.append(
        row(
            "equal-loudness",
            "40 phon needs more SPL at 50 Hz than at 1 kHz (> +20 dB)",
            True,
            bool(lo[0] - 40 > 20),
            0,
            "ISO 226",
        )
    )
    st = S.stereo_by_band(np.hstack([x[:, :1], -x[:, :1]]), sr)
    rows.append(
        row("stereo", "polarity-inverted channels: low-band correlation", -1.0, st[0]["correlation"], 0.01, "analytic")
    )
    return rows


# ------------------------------------------------------------------ bit depth
def check_bitdepth():
    rows = []
    sr = 44100
    x = siggen.pink(5, sr, seed=6, rms_dbfs=-20)
    for bits in (16, 24):
        rows.append(
            row(
                "bitdepth",
                f"effective bits of a {bits}-bit quantised signal",
                bits,
                bitdepth.effective_bits(dsp.quantize(x, bits)),
                0,
                "analytic",
            )
        )
    rows.append(row("bitdepth", "effective bits of float noise (> 24)", 32, bitdepth.effective_bits(x), 0, "analytic"))
    for d in ("none", "rpdf", "tpdf"):
        e = dsp.quantize(x, 16, d, seed=1) - x
        rows.append(
            row(
                "bitdepth",
                f"16-bit error floor, {d} (dBFS rms)",
                bitdepth.theoretical_floor_dbfs(16, d),
                float(db(np.sqrt(np.mean(e**2)))),
                0.2,
                "analytic",
            )
        )
    n = sr * 6
    t = np.arange(n) / sr
    fade = (np.sin(2 * np.pi * 1000 * t) * lin(np.linspace(-40, -96, n)))[:, None]
    tr = bitdepth.truncation_distortion(fade, dsp.truncate(fade, 16), sr, 1000)
    dt_ = bitdepth.truncation_distortion(fade, dsp.quantize(fade, 16, "tpdf"), sr, 1000)
    rows.append(
        row(
            "bitdepth",
            "truncation puts >8 dB more of its error at harmonics than TPDF",
            True,
            bool(tr - dt_ > 8),
            0,
            "analytic",
        )
    )
    e = dsp.quantize(x, 16, "tpdf", shaping=True) - x
    f, p = __import__("scipy.signal", fromlist=["welch"]).welch(e[:, 0], sr, nperseg=4096)
    tilt = 10 * np.log10(p[(f > 15000) & (f < 20000)].mean() / p[(f > 1000) & (f < 5000)].mean())
    rows.append(
        row("bitdepth", "noise-shaped dither error rises > 6 dB toward HF", True, bool(tilt > 6), 0, "analytic")
    )
    return rows


# ------------------------------------------------------------------ premaster
def check_premaster():
    rows = []
    sr = 44100
    from scipy import signal as sps

    hp = sps.butter(2, 25, "highpass", fs=sr, output="sos")  # real mixes carry no infrasound
    m = sps.sosfilt(hp, siggen.pink(8, sr, ch=1, seed=7), axis=0)
    side = sps.sosfilt(hp, siggen.pink(8, sr, ch=1, seed=17), axis=0) * 0.3
    base = np.hstack([m + side, m - side])  # correlated stereo, like a mix
    base = base * (lin(-6) / np.max(np.abs(base)))
    k = np.arange(len(base))
    fade = np.clip((np.minimum(k, len(base) - 1 - k) - 0.1 * sr) / (0.3 * sr), 0, 1)[:, None]
    clean = base * fade  # 0.1 s silence, then a 0.3 s fade

    def status(x, check, subtype="PCM_24"):
        res = premaster.run(aio.Audio(x, sr, "t", subtype, "WAV"))
        return next(r_["status"] for r_ in res["checks"] if r_["check"] == check), res["overall"]

    rows.append(
        row("premaster", "clean 24-bit mix with fades: overall", "PASS", status(clean, "format")[1], 0, "planted fault")
    )
    c = clean.copy()
    c[40000:40010] = 1.0
    rows.append(
        row(
            "premaster",
            "10 samples at full scale: clipped_runs",
            "FAIL",
            status(c, "clipped_runs")[0],
            0,
            "planted fault",
        )
    )
    rows.append(
        row(
            "premaster",
            "DC offset -40 dBFS: dc_offset_dbfs",
            "WARN",
            status(clean + 0.01, "dc_offset_dbfs")[0],
            0,
            "planted fault",
        )
    )
    inv = clean.copy()
    inv[:, 1] *= -1
    rows.append(
        row(
            "premaster",
            "one channel polarity-inverted: correlation",
            "FAIL",
            status(inv, "correlation")[0],
            0,
            "planted fault",
        )
    )
    crushed = dsp.clip(clean * lin(20), -0.3)
    rows.append(
        row(
            "premaster",
            "clipped/limited main bus (PLR < 8): plr_db",
            "WARN",
            status(crushed, "plr_db")[0],
            0,
            "planted fault",
        )
    )
    rows.append(
        row(
            "premaster",
            "no fade-out: tail_last_10ms_dbfs",
            "WARN",
            status(base, "tail_last_10ms_dbfs")[0],
            0,
            "planted fault",
        )
    )
    rows.append(
        row("premaster", "16-bit export: format", "WARN", status(clean, "format", "PCM_16")[0], 0, "planted fault")
    )
    return rows


# ------------------------------------------------------------------ compare / delivery / als
def check_compare_delivery():
    rows = []
    sr = 44100
    a = aio.from_array(siggen.pink(10, sr, seed=8, rms_dbfs=-18), sr)
    b = aio.from_array(siggen.pink(10, sr, seed=9, rms_dbfs=-26), sr)
    (xa, _), (xb, _) = compare.match([a, b])[0]
    rows.append(
        row(
            "compare",
            "loudness match: |LUFS A - LUFS B|",
            0.0,
            abs(L.integrated(xa, sr) - L.integrated(xb, sr)),
            0.01,
            "analytic",
        )
    )
    rows.append(row("compare", "ABX: P(>=10 of 12 by guessing)", 0.0193, compare.binom_p(10, 12), 0.0001, "analytic"))
    rows.append(row("compare", "ABX: P(>=9 of 12 by guessing)", 0.0730, compare.binom_p(9, 12), 0.0001, "analytic"))
    nm = delivery.normalization(-8.0, -0.5)
    rows.append(
        row("delivery", "YouTube gain for a -8 LUFS master", -6.0, nm["youtube"]["gain_db"], 1e-9, "platform model")
    )
    nm = delivery.normalization(-20.0, -6.0)
    rows.append(
        row("delivery", "YouTube leaves a -20 LUFS master alone", 0.0, nm["youtube"]["gain_db"], 1e-9, "platform model")
    )
    if delivery.codec_available("aac128"):
        x = siggen.pink(8, sr, seed=10, rms_dbfs=-18)
        y = delivery.roundtrip(x, sr, "aac128")
        from scipy import signal as sps

        sos = sps.butter(4, 4000, "lowpass", fs=sr, output="sos")
        a_, b_ = sps.sosfilt(sos, x[: len(y), 0]), sps.sosfilt(sos, y[:, 0])
        cc = float(np.corrcoef(a_, b_)[0, 1])
        rows.append(
            row("delivery", "AAC round-trip time-aligned (correlation below 4 kHz)", 1.0, cc, 0.02, "self-consistency")
        )
    return rows


def check_als():
    rows = []
    s12 = als.read(os.path.join(FIX, "L12-automation.als"))
    rows.append(row("als", "Live 12 set: tempo read from MainTrack", 120.0, s12["tempo"], 0, "fixture"))
    s10 = als.read(os.path.join(FIX, "example-140.als"))
    rows.append(row("als", "Live 10 set: tempo read from MasterTrack", 140.0, s10["tempo"], 0, "fixture"))
    # plant devices into a copy of the Live 12 fixture
    with gzip.open(os.path.join(FIX, "L12-automation.als")) as fh:
        raw = fh.read().decode()
    lim = '<Limiter Id="900"><On><Manual Value="true" /></On><UserName Value="" /></Limiter>'
    plug = (
        '<PluginDevice Id="901"><On><Manual Value="false" /></On><UserName Value="" /><PluginDesc>'
        '<VstPluginInfo Id="0"><PlugName Value="Decapitator" /></VstPluginInfo></PluginDesc></PluginDevice>'
    )

    def plant(text, after_tag, xml):
        i = text.index(after_tag)
        mt = re.compile(r"<Devices\s*/>|<Devices>").search(text, i)
        tag = mt.group(0)
        new = "<Devices>" + xml + ("</Devices>" if tag.endswith("/>") else "")
        return text[: mt.start()] + new + text[mt.end() :]

    raw2 = plant(plant(raw, "<MainTrack", lim), "<AudioTrack", plug)
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "planted.als")
        with gzip.open(p, "wb") as f:
            f.write(raw2.encode())
        s = als.read(p)
    txt = " ".join(s["findings"])
    rows.append(row("als", "planted Limiter on main bus is flagged", True, "Limiter" in txt, 0, "planted fault"))
    rows.append(
        row("als", "planted switched-off Decapitator is flagged", True, "Decapitator" in txt, 0, "planted fault")
    )
    return rows


def check_edge_cases():
    rows = []
    sr = 44100
    z = np.zeros((sr * 5, 2))
    res = premaster.run(aio.Audio(z, sr, "silent", "PCM_24", "WAV"))
    rows.append(row("premaster", "all-zero file: overall", "FAIL", res["overall"], 0, "planted fault"))
    nm = delivery.normalization(L.integrated(z, sr), L.true_peak(z, sr))
    rows.append(
        row(
            "delivery",
            "all-zero file: no platform gain invented",
            True,
            nm["spotify"]["gain_db"] is None,
            0,
            "planted fault",
        )
    )
    short = siggen.sine(1000, -20, 1.0, sr)
    rows.append(
        row(
            "loudness",
            "1 s file: LRA undefined (needs > 3 s)",
            True,
            bool(np.isnan(L.analyze(short, sr).lra)),
            0,
            "EBU-3342",
        )
    )
    return rows


def check_sections():
    """A synthetic song with known tempo, break, peak and drop (siggen.song_sections)."""
    from zpkt.audio.meters import sections as SE

    rows = []
    sr = 44100
    for bpm in (157.3, 140.0):
        x, truth = siggen.song_sections(sr, bpm)
        a = SE.analyze(x, sr)
        rows.append(row("sections", f"tempo of a {bpm} BPM song (BPM)", bpm, a["bpm"], 0.05, "analytic"))
        rows.append(
            row(
                "sections",
                f"break found at bars {truth['break']} ({bpm} BPM)",
                truth["break"],
                a["main_break"],
                0,
                "analytic",
            )
        )
        rows.append(
            row(
                "sections",
                f"peak window = densest {truth['peak']} ({bpm} BPM)",
                truth["peak"],
                a["peak_bars"],
                0,
                "analytic",
            )
        )
        rows.append(
            row(
                "sections",
                f"drop vs peak highs, hats +6.02 dB in peak ({bpm} BPM)",
                -6.02,
                a["drop_vs_peak_high_db"],
                0.5,
                "analytic",
            )
        )
    # tempo across the EBM range (zpkt#223): half-time, dotted and straight-eighth bass, lead-in silence
    for bpm, kw, what in (
        (80.0, {}, "80 BPM"),
        (105.0, {}, "105 BPM"),
        (122.0, {"bass": "dotted"}, "122 BPM, dotted-eighth bass"),
        (140.0, {"bass": "eighths"}, "140 BPM, straight-eighth bass"),
        (160.0, {"lead_beats": 1.5}, "160 BPM after a 1.5-beat lead-in"),
        (90.0, {"kick_every": 2}, "90 BPM, kick every other beat"),
    ):
        x = siggen.tempo_track(sr, bpm, **kw)
        rows.append(row("sections", f"tempo of {what} (BPM)", bpm, SE.tempo(x, sr), 0.1, "analytic"))
    x = siggen.tempo_track(sr, 160.0, lead_beats=1.5)
    rows.append(
        row("sections", "beat 1 after a 1.5-beat lead-in at 160 BPM (s)", 0.5625, SE.anchor(x, sr), 0.015, "analytic")
    )
    # zpkt#233: an 8th-note bass at 85-90 BPM must not double the tempo; a drone has no pulse and stays in range
    for bpm in (85.0, 88.0, 90.0):
        x = siggen.tempo_track(sr, bpm, bass="eighths")
        rows.append(
            row(
                "sections",
                f"{bpm} BPM, bass on every 8th: not read double (BPM)",
                bpm,
                SE.tempo(x, sr),
                0.1,
                "planted fault",
            )
        )
    x = siggen.tempo_track(sr, 176.0)
    rows.append(
        row(
            "sections", "176 BPM, kick every beat: still doubled from 88 (BPM)", 176.0, SE.tempo(x, sr), 0.1, "analytic"
        )
    )
    d = SE.tempo_detail(siggen.drone(sr, 40.0), sr)
    for case, exp, got in (
        (f"beatless drone: pulse under {SE.PULSE_MIN} (no beat)", True, d["pulse"] < SE.PULSE_MIN),
        ("beatless drone: tempo stays inside 70-180 BPM (181.78 before)", True, 70.0 <= d["bpm"] < 180.0),
    ):
        rows.append(row("sections", case, exp, got, 0, "planted fault"))
    d = SE.tempo_detail(siggen.tempo_track(sr, 128.0), sr)
    rows.append(row("sections", "128 BPM kick track: pulse over 0.5", True, d["pulse"] > 0.5, 0, "analytic"))
    # section boundaries (zpkt#225): layer cliffs, a broadband entry, an 8-bar break, a small step, a graded build
    x, tr = siggen.section_track(sr, 140.0, step_db=3.0)
    st = SE.structure(SE.bar_table(x, sr, 140.0, SE.anchor(x, sr)))
    found = [d["bar"] for d in st["boundaries"]]
    hit = len(set(found) & set(tr["boundaries"]))
    for case, exp, got, tol in (
        ("boundaries: recall on 6 planted (layers, broadband, break, 3 dB step)", 1.0, hit / len(tr["boundaries"]), 0),
        ("boundaries: precision (nothing found that was not planted)", 1.0, hit / max(1, len(found)), 0),
        ("boundaries: the broadband noise entry (bar 21) is found", True, 21 in found, 0),
        (
            "boundaries: every planted boundary is a one-bar cliff",
            True,
            all(d["kind"] == "cliff" for d in st["boundaries"]),
            0,
        ),
        ("graded build is not reported as a boundary", True, not any(41 < b_ <= 48 for b_ in found), 0),
    ):
        rows.append(row("sections", case, exp, got, tol, "planted fault"))
    rp = [r_ for r_ in st["ramps"] if tr["ramp_band"] in r_["bands"]]
    rows.append(
        row(
            "sections",
            "graded build (hats +9 dB over bars 41-48): first bar",
            tr["ramp"][0],
            rp[0]["bars"][0] if rp else -1,
            1,
            "planted fault",
        )
    )
    rows.append(
        row("sections", "graded build: last bar", tr["ramp"][1], rp[0]["bars"][1] if rp else -1, 0, "planted fault")
    )
    x, _ = siggen.section_track(sr, 140.0, step_db=1.5)
    st = SE.structure(SE.bar_table(x, sr, 140.0, SE.anchor(x, sr)))
    rows.append(
        row(
            "sections",
            f"minimum step: a 1.5 dB step is under min_jump {SE.MIN_JUMP_DB} dB (not found)",
            False,
            37 in [d["bar"] for d in st["boundaries"]],
            0,
            "planted fault",
        )
    )
    x = siggen.tempo_track(sr, 140.0, bars=32, bass="eighths")
    st = SE.structure(SE.bar_table(x, sr, 140.0, SE.anchor(x, sr)))
    rows.append(row("sections", "steady 32-bar loop: no boundaries", 0, len(st["boundaries"]), 0, "planted fault"))
    # zpkt#233: a fade of the whole mix over the last 8 bars is one ramp (not one per band), marked a fade-out
    x = siggen.tempo_track(sr, 140.0, bars=32, bass="eighths", fade_bars=8)
    st = SE.structure(SE.bar_table(x, sr, 140.0, SE.anchor(x, sr)))
    rp = st["ramps"]
    for case, exp, got, tol in (
        ("12 dB fade-out in every band over bars 25-32: one ramp", 1, len(rp), 0),
        ("that ramp is a fade_out", "fade_out", rp[0]["kind"] if rp else None, 0),
        ("that ramp starts at bar 25", 25, rp[0]["bars"][0] if rp else -1, 1),
        ("no section boundary inside the fade", 0, len(st["boundaries"]), 0),
    ):
        rows.append(row("sections", case, exp, got, tol, "planted fault"))
    on8 = SE.phase_test(list(range(9, 128, 8)), 128)
    rows.append(
        row(
            "sections",
            "8-bar phase: 15 boundaries all on bars 9, 17, ... of 128: p < 0.001",
            True,
            on8["p_value"] < 0.001,
            0,
            "analytic",
        )
    )
    rnd = SE.phase_test([4, 11, 19, 30, 46, 53, 70, 85, 99, 118], 128)
    rows.append(
        row(
            "sections", "8-bar phase: 10 boundaries on mixed phases: p > 0.1", True, rnd["p_value"] > 0.1, 0, "analytic"
        )
    )
    # planted fault: a one-bar kick dropout inside the peak must not move the window
    x, truth = siggen.song_sections(sr, 150.0, dropout_bar=truth["peak"][0] + 5)
    a = SE.analyze(x, sr)
    rows.append(
        row(
            "sections", "peak window survives a one-bar kick dropout", truth["peak"], a["peak_bars"], 0, "planted fault"
        )
    )
    return rows


def check_rhythm():
    """Groove on the 16th grid (zpkt#224): r4, r16 and the 16th offset on siggen.groove_track."""
    from zpkt.audio.meters import rhythm as RH

    rows = []
    sr = 44100
    for bpm in (95.0, 128.0, 160.0):
        beat = RH.analyze(siggen.groove_track(sr, bpm, low="beat"), sr, bpm)
        rows.append(row("rhythm", f"r4, a low hit on every beat ({bpm} BPM)", 1.0, beat["r4"], 0.05, "analytic"))
        rows.append(row("rhythm", f"r16, every bar the same ({bpm} BPM)", 1.0, beat["r16"], 0.05, "analytic"))
        fig = RH.analyze(siggen.groove_track(sr, bpm, low="bar"), sr, bpm)
        rows.append(
            row("rhythm", f"r4 < 0.2 for a bar-long bass figure ({bpm} BPM)", True, fig["r4"] < 0.2, 0, "analytic")
        )
        rows.append(
            row("rhythm", f"r16 of that figure, repeated every bar ({bpm} BPM)", 1.0, fig["r16"], 0.05, "analytic")
        )
        rnd = RH.analyze(siggen.groove_track(sr, bpm, low="random"), sr, bpm)
        rows.append(
            row("rhythm", f"r16 < 0.3 when every bar differs ({bpm} BPM)", True, rnd["r16"] < 0.3, 0, "planted fault")
        )
        for swing in (0.0, 20.0, -8.0):
            got = RH.analyze(siggen.groove_track(sr, bpm, swing_ms=swing, lead_s=0.31), sr, bpm)["grid_offset_ms"]
            rows.append(
                row(
                    "rhythm",
                    f"16th offset {swing:+g} ms after a 0.31 s lead-in ({bpm} BPM)",
                    swing,
                    got,
                    2.5,
                    "analytic",
                )
            )
    none = RH.analyze(siggen.groove_track(sr, 128.0, swing_ms=None), sr, 128.0)["grid_offset_ms"]
    rows.append(row("rhythm", "no 16ths in the highs: no offset (None)", True, none is None, 0, "analytic"))
    # zpkt#233: a kick click ahead of the grid is not swing; a peak on the window's edge gives no offset; a drone no grid
    for lead in (8.0, 15.0):
        got = RH.analyze(siggen.groove_track(sr, 128.0, lead_s=0.31, click_lead_ms=lead), sr, 128.0)["grid_offset_ms"]
        rows.append(
            row("rhythm", f"straight 16ths, kick click {lead:g} ms ahead: offset 0 ms", 0.0, got, 1.0, "planted fault")
        )
    got = RH.analyze(siggen.groove_track(sr, 128.0, swing_ms=45.0, lead_s=0.31), sr, 128.0)
    rows.append(
        row(
            "rhythm",
            "16ths 45 ms late at 128 BPM, past the 42 ms window: edge, no offset",
            True,
            got["edge"] and got["grid_offset_ms"] is None,
            0,
            "planted fault",
        )
    )
    got = RH.analyze(siggen.drone(sr, 30.0), sr)
    rows.append(
        row(
            "rhythm",
            "beatless drone: no pulse, no r4 and no offset",
            True,
            not got["has_pulse"] and got["r4"] is None and got["grid_offset_ms"] is None,
            0,
            "planted fault",
        )
    )
    return rows


def check_crush():
    """checks.crush on a stereo mix limited on one channel only (zpkt#233): the mid hides it, the channel shows it."""
    from zpkt.audio import checks as C

    rows = []
    sr = 44100
    for side, name in ((1, "right"), (0, "left")):
        got = C.crush(siggen.one_side_clipped(sr, side=side), sr)
        mid = got["by_channel"]["mid"]["flat_tops_per_s"]
        rows.append(
            row(
                "crush",
                f"{name} channel clipped: mid alone reads under {C.FLAT_TOPS_PER_S} flat tops/s",
                True,
                mid < C.FLAT_TOPS_PER_S,
                0,
                "planted fault",
            )
        )
        rows.append(
            row("crush", f"{name} channel clipped: worst channel named", name, got["worst"], 0, "planted fault")
        )
        rows.append(
            row(
                "crush",
                f"{name} channel clipped: the note speaks",
                True,
                C.crush_note(got) is not None,
                0,
                "planted fault",
            )
        )
    return rows


def _region_gain(x, sr, lo, hi, gain_db, ramp_hz=6.0):
    """x with [lo, hi) Hz scaled by gain_db (FFT), ramping back to 0 dB over ramp_hz outside it.
    The ramp keeps Welch leakage at the region's edges from eating the offset."""
    X = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(len(x), 1 / sr)
    g = np.interp(f, [lo - ramp_hz, lo, hi, hi + ramp_hz], [0.0, gain_db, gain_db, 0.0], left=0.0, right=0.0)
    return np.fft.irfft(X * lin(g)[:, None], n=len(x), axis=0)


def _boxcar_spectral(seg, sr, lufs):
    """Exact reference for target.spectral: one boxcar FFT of the whole window (every sample weighted
    the same), channel-averaged density, integrated per band and region; dB rel the given LUFS."""
    from zpkt.audio.meters import target as T

    x = np.asarray(seg, float)
    x = x[:, None] if x.ndim == 1 else x
    x = x - x.mean(axis=0)
    n = len(x)
    p = (2 * np.abs(np.fft.rfft(x, axis=0)) ** 2 / (sr * n)).mean(axis=1)
    f = np.fft.rfftfreq(n, 1 / sr)
    c, lo, hi = T.band_grid(sr)
    bands = {
        round(float(cc), 1): float(10 * np.log10(v) - lufs) for cc, v in zip(c, T.band_power(f, p, lo, hi), strict=True)
    }
    rp = T.band_power(f, p, *T.region_edges(sr))
    return bands, {k: float(10 * np.log10(v) - lufs) for k, v in zip(T.REGION_KEYS, rp, strict=True)}


def beat_loop(sr, bpm=160.0, dur=14.0, last_beat_db=0.0, last_beat_at=None):
    """Strictly periodic loop: a 70 Hz kick (60 ms decay) on every beat, a 30 ms 8-14 kHz hat
    (the same noise every time) on every off-beat. Optionally one beat starting at last_beat_at
    gets its hat last_beat_db louder."""
    from scipy import signal as sps

    beat = 60.0 / bpm
    n = round(dur * sr)
    t = np.arange(n) / sr
    ph = t % beat
    kick = 0.5 * np.sin(2 * np.pi * 70.0 * ph) * np.exp(-ph / 0.06)
    hn = int(0.03 * sr)
    burst = (
        sps.sosfilt(
            sps.butter(6, [8000, 14000], "bandpass", fs=sr, output="sos"),
            np.random.default_rng(41).standard_normal(hn + 2000),
        )[2000:]
        * 0.5
    )
    hat = np.zeros(n)
    k = 0
    while (k + 0.5) * beat < dur:
        a = round((k + 0.5) * beat * sr)
        m = min(hn, n - a)
        g = lin(last_beat_db) if last_beat_at is not None and k * beat >= last_beat_at - 1e-9 else 1.0
        hat[a : a + m] += burst[:m] * g
        k += 1
    y = kick + hat
    return np.stack([y, y], axis=1)


def check_target():
    """A mix against references per window (mlab/target.py). Windows of 8 s (bar 0.5 s) keep it fast."""
    from scipy import signal as sps

    from zpkt.audio.meters import target as T

    rows = []
    sr = 44100
    w = T.windows(24.0, 1.5)
    rows.append(
        row(
            "target",
            "windows for drop 24 s, bar 1.5 s: build, drop (s)",
            [[0.0, 24.0], [24.0, 48.0]],
            [list(w["build"]), list(w["drop"])],
            0,
            "analytic",
        )
    )
    rows.append(
        row(
            "target",
            "layout {drop2: bars 16-24} adds 48-60 s",
            [48.0, 60.0],
            list(T.windows(24.0, 1.5, {"drop2": (16, 24)})["drop2"]),
            0,
            "analytic",
        )
    )
    # the band integrator: a 1/f density on the Welch grid has ln(10^0.1) in every 1/3 octave
    f = np.arange(T.nperseg(sr) // 2 + 1) * sr / T.nperseg(sr)
    _, lo, hi = T.band_grid(sr)
    p = np.where(f > 0, 1 / np.maximum(f, 1e-9), 0.0)
    err = 10 * np.log10(T.band_power(f, p, lo, hi) / np.log(10**0.1))
    rows.append(
        row(
            "target",
            "band power of a 1/f density, 25 Hz-16 kHz: worst error (dB)",
            0.0,
            float(np.max(np.abs(err))),
            0.05,
            "analytic",
        )
    )

    bar, wins = 0.5, T.windows(8.0, 0.5)
    x = siggen.pink(16, sr, seed=21)
    px = T.profile(x, sr, wins, bar)
    # profile's bands and regions against one boxcar FFT of the same window (every sample weighted the same)
    d = px["windows"]["drop"]
    i0, i1 = round(d["span_s"][0] * sr), round(d["span_s"][1] * sr)
    eb, er = _boxcar_spectral(x[i0:i1], sr, d["lufs"])
    rows.append(
        row(
            "target",
            "pink, 8 s: worst abs(region - boxcar FFT region) (dB rel LUFS)",
            0.0,
            max(abs(v - er[k]) for k, v in d["regions"].items()),
            0.15,
            "analytic",
        )
    )
    rows.append(
        row(
            "target",
            "pink, 8 s: worst abs(band - boxcar FFT band) 31.5 Hz-16 kHz (dB rel LUFS)",
            0.0,
            max(abs(v - eb[round(c_, 1)]) for c_, v in d["bands"] if T.in_score(c_)),
            0.3,
            "analytic",
        )
    )

    # +6 dB RBJ peak at 1 kHz, Q 1: expected band change = power mean of |H|^2 over log f (pink weighting)
    eqd = dsp.eq(x, sr, [{"type": "peak", "f": 1000.0, "gain_db": 6.0, "q": 1.0}])
    g = T.gaps(T.profile(eqd, sr, wins, bar), {"dry": px})["windows"]["drop"]
    by = {b["hz"]: b["diff"] for b in g["bands"]}

    def mean_resp(fc):
        ff = np.geomspace(fc / 10**0.05, fc * 10**0.05, 2000)
        return 10 * np.log10(np.mean(10 ** (dsp.biquad_response_db("peak", 1000.0, sr, 6.0, 1.0, ff) / 10)))

    rows.append(
        row(
            "target",
            "pink through +6 dB peak 1 kHz Q1: diff(1 kHz) - diff(125 Hz) (dB)",
            float(mean_resp(1000.0) - mean_resp(125.9)),
            by[1000.0] - by[125.9],
            0.3,
            "analytic",
        )
    )

    # stereo sine, -6 dBFS peak: band = 20 log A - 3.0103; LUFS = -0.691 + 20 log A + K(1 kHz)
    kdb = sum(20 * np.log10(abs(sps.freqz(b_, a_, worN=[1000.0], fs=sr)[1][0])) for b_, a_ in L.k_weighting(sr))
    s = T.profile(siggen.sine(1000, -6, 16, sr), sr, wins, bar)["windows"]["drop"]
    rows.append(
        row(
            "target",
            "stereo 1 kHz sine, -6 dBFS: 1 kHz band = -3.0103 + 0.691 - K(1 kHz) (dB rel LUFS)",
            float(-3.0103 + 0.691 - kdb),
            dict((round(c_, 1), v) for c_, v in s["bands"])[1000.0],
            0.005,
            "BS.1770",
        )
    )

    mono = T.profile(siggen.pink(16, sr, ch=1, seed=22), sr, wins, bar)["windows"]["drop"]
    rows.append(
        row(
            "target",
            "mono file: highest side-minus-mid over regions (floor -99, must be <= -60)",
            -99.0,
            max(mono["side_minus_mid_db"].values()),
            39.0,
            "analytic",
        )
    )
    lr = T.side_minus_mid(siggen.pink(32, sr, seed=23), sr)
    rows.append(
        row(
            "target",
            "independent L/R pink, 32 s: worst abs side-minus-mid over regions (dB)",
            0.0,
            max(abs(v) for v in lr.values()),
            0.5,
            "analytic",
        )
    )

    # refs = the mix with the deep sub (20-48 Hz) at +1 and +3 dB -> the mix is 1 dB under their range
    refs = {f"+{k}": T.profile(_region_gain(x, sr, 20, 48, float(k)), sr, wins, bar) for k in (1, 3)}
    g = T.gaps(px, refs)["windows"]["drop"]["regions"]["deep_sub"]
    rows.append(
        row("target", "refs at +1/+3 dB in deep sub 20-48 Hz: mix outside (dB)", -1.0, g["outside"], 0.1, "analytic")
    )
    refs = {f"-{k}": T.profile(_region_gain(x, sr, 20, 48, -float(k)), sr, wins, bar) for k in (1, 3)}
    g = T.gaps(px, refs)["windows"]["drop"]["regions"]["deep_sub"]
    rows.append(
        row("target", "refs at -1/-3 dB in deep sub 20-48 Hz: mix outside (dB)", 1.0, g["outside"], 0.1, "analytic")
    )

    n = siggen.pink(8, sr, seed=24)
    cp = T.profile(np.vstack([n, n * lin(6.0)]), sr, wins, bar)
    rows.append(
        row("target", "drop 6 dB louder than build: section contrast (LU)", 6.0, cp["contrast_lu"], 0.1, "analytic")
    )
    # each window is normalised by its own LUFS: the same noise 6 dB louder reads the same bands
    bb = dict(cp["windows"]["build"]["bands"])
    rows.append(
        row(
            "target",
            "same noise, drop 6 dB louder: worst abs(drop band - build band) (dB rel LUFS)",
            0.0,
            max(abs(v - bb[c_]) for c_, v in cp["windows"]["drop"]["bands"] if T.in_score(c_)),
            0.05,
            "analytic",
        )
    )

    # 160 BPM loop (kick on the beat, hat off the beat): window phase must not tilt the balance
    lsr, lw = 48000, {"build": None, "drop": (0, 4)}
    loop = beat_loop(lsr)
    keys = ("kick_body", "air_8_14k")
    on = T.profile(loop, lsr, T.windows(6.0, 1.5, lw), 1.5)["windows"]["drop"]
    off = T.profile(loop, lsr, T.windows(6.1875, 1.5, lw), 1.5)["windows"]["drop"]
    rows.append(
        row(
            "target",
            "160 BPM kick/off-beat-hat loop: window on the beat vs half a beat later, "
            "worst abs change in kick body and air 8-14k (dB)",
            0.0,
            max(abs(on["regions"][k] - off["regions"][k]) for k in keys),
            0.1,
            "analytic",
        )
    )
    i0, i1 = round(6.0 * lsr), round(12.0 * lsr)
    _, er = _boxcar_spectral(loop[i0:i1], lsr, on["lufs"])
    rows.append(
        row(
            "target",
            "160 BPM loop on the beat: worst abs(region - boxcar FFT region), kick body and air 8-14k (dB)",
            0.0,
            max(abs(on["regions"][k] - er[k]) for k in keys),
            0.15,
            "analytic",
        )
    )

    # pink band-limited to 18 kHz, so the resampler's roll-off near 22 kHz leaves it untouched
    x18 = siggen.pink(16, sr, seed=26, band=(1, 18000))
    x48 = sps.resample_poly(x18, 160, 147, axis=0)
    g = T.gaps(T.profile(x18, sr, wins, bar), {"48k": T.profile(x48, 48000, wins, bar)})["windows"]["drop"]
    worst = max(abs(b["diff"]) for b in g["bands"] if 30 <= b["hz"] <= 17000)
    rows.append(
        row(
            "target",
            "same pink at 44.1 kHz (mix) and 48 kHz (ref): worst abs band diff 31.5 Hz-16 kHz (dB)",
            0.0,
            worst,
            0.3,
            "analytic",
        )
    )
    # non-stationary, 24 s window: an 8-14 kHz burst in the last 300 ms must count at both rates
    bw = T.windows(24.0, 1.5, {"drop": None})
    y = siggen.pink(24, sr, seed=27, rms_dbfs=-30, band=(1, 18000))
    y[-int(0.3 * sr) :] += siggen.pink(0.3, sr, seed=28, rms_dbfs=-12, band=(8000, 14000))[: int(0.3 * sr)]
    y48 = sps.resample_poly(y, 160, 147, axis=0)
    b41 = dict(T.profile(y, sr, bw, 1.5)["windows"]["build"]["bands"])
    b48 = {round(c_, 1): v for c_, v in T.profile(y48, 48000, bw, 1.5)["windows"]["build"]["bands"]}
    rows.append(
        row(
            "target",
            "24 s window, HF burst in its last 300 ms, 44.1 vs 48 kHz: worst abs band diff 31.5 Hz-16 kHz (dB)",
            0.0,
            max(abs(v - b48[round(c_, 1)]) for c_, v in b41.items() if T.in_score(c_)),
            0.1,
            "analytic",
        )
    )

    # true peak with real context: a 50 Hz sine at 0.9 whose window edges fall on its crest
    tt = np.arange(int(20 * sr)) / sr
    cs = 0.9 * np.cos(2 * np.pi * 50.0 * tt)
    tp = T.profile(np.stack([cs, cs], axis=1), sr, T.windows(10.0, 0.5), 0.5)["windows"]
    rows.append(
        row(
            "target",
            "50 Hz sine at 0.9, window edges on its crest: worst true peak (dBTP)",
            float(20 * np.log10(0.9)),
            max(tp[w]["true_peak_db"] for w in tp),
            0.05,
            "analytic",
        )
    )

    short = T.profile(siggen.pink(9.5, sr, seed=25), sr, wins, bar)
    rows.append(
        row(
            "target",
            "drop window clipped to 3 bars is skipped, contrast undefined",
            True,
            "drop" in short["skipped"] and short["contrast_lu"] is None,
            0,
            "planted fault",
        )
    )
    return rows


def eqfit_stems(sr=44100, dur=16.0):
    """Three uncorrelated synthetic buses: pink noise shaped to a low 'kick', a mid 'stab', high 'hats'."""
    from scipy import signal as sps

    def bus(seed, sos, rms_db):
        y = sps.sosfilt(sos, siggen.pink(dur, sr, seed=seed), axis=0)
        return y * lin(rms_db) / np.sqrt(np.mean(y**2))

    return {
        "kick": bus(31, sps.butter(4, [25, 110], "bandpass", fs=sr, output="sos"), -14.0),
        "stab": bus(32, sps.butter(4, [300, 2500], "bandpass", fs=sr, output="sos"), -20.0),
        "hats": bus(33, sps.butter(4, 3500, "highpass", fs=sr, output="sos"), -24.0),
    }


def check_eqfit():
    """EQ moves on stems recovered from a target made with known RBJ moves (mlab/eqfit.py)."""
    from zpkt.audio.meters import eqfit as E
    from zpkt.audio.meters import target as T

    rows = []
    sr, bar = 44100, 0.5
    wins = T.windows(8.0, bar)
    st = eqfit_stems(sr)
    kick_eq = {"kind": "peak", "f": 50.0, "gain_db": 6.0, "q": 1.0}
    hats_eq = {"kind": "highshelf", "f": 8000.0, "gain_db": -6.0, "q": 0.707}

    fq = np.geomspace(20, 20000, 300)
    exp = -2.0 + sum(
        dsp.biquad_response_db(b["kind"], b["f"], sr, b["gain_db"], b["q"], fq) for b in (kick_eq, hats_eq)
    )
    got = E.response_db({"gain_db": -2.0, "eq": [kick_eq, hats_eq]}, fq, sr)
    rows.append(
        row(
            "eqfit",
            "response_db = fader + sum of dsp.biquad_response_db (max abs err dB)",
            0.0,
            float(np.max(np.abs(got - exp))),
            1e-6,
            "analytic",
        )
    )

    def rbj(x, b):
        return dsp.eq(x, sr, [{"type": b["kind"], "f": b["f"], "gain_db": b["gain_db"], "q": b["q"]}])

    plain = sum(st.values())
    moved = rbj(st["kick"], kick_eq) + st["stab"] + rbj(st["hats"], hats_eq)
    p_plain, p_moved = T.profile(plain, sr, wins, bar), T.profile(moved, sr, wins, bar)
    model = E.Model(st, sr, wins, bar)

    free = {"kick": [dict(kick_eq, gain_db=[-12, 12])], "hats": [dict(hats_eq, gain_db=[-12, 12])]}
    res = E.fit(st, sr, wins, T.ref_stats({"moved": p_moved}), free, bar_s=bar, model=model)
    v = {(p["stem"], p["param"]): p["value"] for p in res["params"]}
    rows.append(
        row(
            "eqfit",
            "gains free: kick peak 50 Hz Q1, +6 dB applied (dB)",
            6.0,
            v[("kick", "eq[0].gain_db")],
            0.5,
            "self-consistency",
        )
    )
    rows.append(
        row(
            "eqfit",
            "gains free: hats high shelf 8 kHz, -6 dB applied (dB)",
            -6.0,
            v[("hats", "eq[0].gain_db")],
            0.5,
            "self-consistency",
        )
    )
    rows.append(
        row(
            "eqfit",
            "model check, uncorrelated stems: max |predicted - measured| band 31.5 Hz-16 kHz (dB)",
            0.0,
            max(m["max_abs_err_db"] for m in res["model_check"].values()),
            0.5,
            "self-consistency",
        )
    )

    free_f = {"kick": free["kick"], "hats": [dict(hats_eq, gain_db=[-12, 12], f=[4000, 12000])]}
    res = E.fit(st, sr, wins, T.ref_stats({"moved": p_moved}), free_f, bar_s=bar, model=model)
    f = next(p["value"] for p in res["params"] if p["param"] == "eq[0].f")
    rows.append(
        row(
            "eqfit",
            "shelf frequency free in 4-12 kHz: octaves from the 8 kHz applied",
            0.0,
            float(np.log2(f / 8000.0)),
            1 / 3,
            "self-consistency",
        )
    )

    res = E.fit(st, sr, wins, T.ref_stats({"plain": p_plain}), free_f, bar_s=bar, model=model)
    rows.append(
        row(
            "eqfit",
            "target = the unmodified sum: largest |fitted gain| (dB)",
            0.0,
            max(abs(p["value"]) for p in res["params"] if p["param"].endswith("gain_db")),
            0.25,
            "self-consistency",
        )
    )

    pred = model.predict({"kick": {"eq": [kick_eq]}, "hats": {"eq": [hats_eq]}})
    meas = p_moved["windows"]["drop"]["lufs"] - p_plain["windows"]["drop"]["lufs"]
    rows.append(
        row(
            "eqfit",
            "predicted LUFS change of the applied moves vs measured on the EQ'd sum (LU)",
            float(meas),
            pred["drop"]["lufs"] - model.predict({})["drop"]["lufs"],
            0.1,
            "self-consistency",
        )
    )
    return rows


ALL = [
    check_edge_cases,
    check_kweighting,
    check_ebu3341,
    check_ebu3342,
    check_truepeak,
    check_dynamics,
    check_spectrum,
    check_bitdepth,
    check_premaster,
    check_compare_delivery,
    check_als,
    check_sections,
    check_rhythm,
    check_crush,
    check_target,
    check_eqfit,
]


def hw_files():
    if not os.path.isdir(HW):
        return []
    return sorted(
        os.path.join(HW, f)
        for f in os.listdir(HW)
        if os.path.splitext(f)[1].lower() in (".wav", ".mp3", ".flac", ".aif", ".aiff")
    )[:3]


def run_all(crosscheck=True):
    rows = []
    for fn in ALL:
        rows += fn()
    if crosscheck:
        rows += check_crossref(hw_files())
    return rows


def write_report(path, crosscheck=True):
    rows = run_all(crosscheck)
    n_ok = sum(r_["ok"] for r_ in rows)
    lines = [
        "# Calibration report",
        "",
        f"Generated {dt.datetime.now().strftime('%Y-%m-%d %H:%M')} by `python3 -m mlab calibrate`.",
        f"**{n_ok} / {len(rows)} checks pass.**",
        "",
        "Basis: EBU-3341/3342 and BS.1770 = published test cases, re-synthesised; analytic = closed-form; "
        "self-consistency = recovers a known processor; cross-check = independent implementation; "
        "planted fault = a defect inserted on purpose.",
        "",
        "| instrument | case | expected | measured | tol | ok | basis |",
        "|---|---|---|---|---|---|---|",
    ]
    for r_ in rows:
        m = r_["measured"]
        m = round(m, 4) if isinstance(m, float) else m
        e = r_["expected"]
        e = round(e, 4) if isinstance(e, float) else e
        case = str(r_["case"]).replace("|", "\\|")
        lines.append(
            f"| {r_['instrument']} | {case} | {e} | {m} | {r_['tol']} | {'✅' if r_['ok'] else '❌'} | {r_['basis']} |"
        )
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"{n_ok}/{len(rows)} checks pass -> {os.path.relpath(path, LAB)}")
    for r_ in rows:
        if not r_["ok"]:
            print(f"  FAIL {r_['instrument']}: {r_['case']}: expected {r_['expected']}, got {r_['measured']}")
    return n_ok == len(rows)
