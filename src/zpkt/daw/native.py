"""Live's own devices, done by the engine itself: the ones whose arithmetic was measured in Live and is repeated here.

    settings = native.read(element)          # at import: what the device is set to, or None when the engine has
                                             # no version of it or it is set to something that was not measured
    out = native.run(settings, audio, rate)  # float32 stereo in, float32 stereo out

How they were measured (zpkt.daw.lab): a set with one track a case, each a probe (an impulse on each side, noise,
a step, a ramp) through one device with chosen settings, exported by Live. The impulse responses give the filters exactly;
the noise says whether the whole signal agrees. Every setting below is within -110 dB of Live on its lab cases
(tests/daw/data/live_devices.npz holds Live's responses, and the tests hold the engine to them). A native device
still has to pass a check against Live on the rig before the plan uses it (zpkt.daw.trust, "Eq8 (native)").

EQ Eight (`Eq8`), as Live 12 does it:

- Every band is a biquad of the Audio EQ Cookbook (Robert Bristow-Johnson), worked out in double precision at the
  rate of the export: the 12 dB cuts, bell, notch and shelves with the stored frequency, gain and Q.
- A shelf's Q is not the stored one: Q' = 1/sqrt(2) + log10(Q + 1 - 1/sqrt(2)). (In a set with
  `Live8ShelfScaleLegacyMode` it is Q / 4.)
- A 48 dB cut is four cookbook 12 dB sections at the same frequency with the Qs of an eighth-order Butterworth
  filter, each times k = 1 + 0.6060485 * log10(Q * sqrt(2)).
- Adaptive Q multiplies a bell's Q by factor ** (|gain in dB| - 6), factor 1.12 as stored; shelves only when the
  set says `AdaptiveQAffectsShelves` (after the shelf's own Q rule). Cuts and notches are not touched.
- Scale multiplies every band's gain (before adaptive Q looks at it); the output gain is in dB.
- Stereo mode uses each band's first settings on both sides; left/right uses the second settings on the right;
  mid/side filters (L+R)/2 with the first and (L-R)/2 with the second.
- Not taken: oversampling on (`Precision` 1), which sounds different near the top of the spectrum.

Utility (`StereoGain`), in this order: the DC filter (a cookbook 12 dB low cut at 5 Hz with a Q of 0.5), phase
switches, channel mode (left, stereo, right, swap), then mid and side: width scales the side (mono: no side; with
the mid/side balance on, the mid is min(1, 2 - b) and the side min(1, b)), bass mono high-passes the side with a
third-order Butterworth filter at its frequency, then the balance (the mixer's own sine law, unity in the middle),
the gain and mute. A Utility that is only a gain (17 of the 20 in the two HW songs) is one multiplication in single
precision and comes out bit for bit as Live's; with width or balance in play it is within -110 dB (Live's balance
is up to 3 millionths under the sine law, as a table read between its entries would be). Not taken: the legacy
mode. On a step or a ramp the DC filter is within -90 dB of Live, not
-110: Live's own rounding shows there, and no setting of the filter comes closer.

Saturator: only with dry/wet at the bottom (0, or the 9e-13 a dragged knob stores), where Live passes the input
on bit for bit, oversampling on or off (three buses of each HW song are set so). With oversampling off its curves have no memory (the output is a function of
the input sample alone: soft sine is sin(pi/2 x), the sinoid fold the same without a ceiling, and analog clip is
the input itself up to 0.3), but every Saturator in our songs is oversampled, and that filter is not measured.
"""

from __future__ import annotations

import copy
import json
import math
import xml.etree.ElementTree as ET
from typing import Any

import numpy as np

LOW_CUT_48, LOW_CUT_12, LOW_SHELF, BELL, NOTCH, HIGH_SHELF, HIGH_CUT_12, HIGH_CUT_48 = range(8)
BUTTERWORTH_8 = tuple(1.0 / (2.0 * math.cos(math.pi * (2 * k + 1) / 16.0)) for k in range(4))
STEEP_Q = 0.6060485  # measured: the 48 dB cuts' section Qs grow by this per decade of Q
ROOT_HALF = 1.0 / math.sqrt(2.0)
ALL_DRY = 1e-9  # a dry/wet this low is all dry: a knob dragged to the bottom stores 9e-13, far under a file's last bit
DC_HZ = 5.0  # Utility's DC filter: a 12 dB cut here with a Q of a half


def _signal() -> Any:
    """scipy's filters, loaded when a device first runs: the import takes 0.4 s, which a command that renders from
    the cache (0.3 s for a whole song) or only reads a project need not spend."""
    from scipy import signal

    return signal


def _value(dev: ET.Element, path: str, default: str = "") -> str:
    found = dev.find(path)
    if found is None:
        return default
    manual = found.find("Manual")
    return (manual if manual is not None else found).get("Value", default)


def _on(dev: ET.Element, path: str) -> bool:
    return _value(dev, path, "false") == "true"


def _number(dev: ET.Element, path: str, default: float) -> float:
    return float(_value(dev, path, repr(default)))


def _bands(dev: ET.Element, side: str) -> list[dict[str, float]]:
    out = []
    for i in range(8):
        at = f"Bands.{i}/{side}"
        if dev.find(at) is not None and _on(dev, f"{at}/IsOn"):
            out.append(
                {
                    "mode": int(_value(dev, f"{at}/Mode", "3")),
                    "freq": _number(dev, f"{at}/Freq", 1000.0),
                    "gain": _number(dev, f"{at}/Gain", 0.0),
                    "q": _number(dev, f"{at}/Q", ROOT_HALF),
                }
            )
    return out


def _read_eq8(dev: ET.Element) -> dict[str, Any] | None:
    if _value(dev, "Precision", "0") != "0":
        return None  # oversampling: not measured
    channels = int(_value(dev, "Mode", "0"))
    if channels not in (0, 1, 2):
        return None
    first, second = _bands(dev, "ParameterA"), _bands(dev, "ParameterB") if channels else []
    if any(not 0 <= b["mode"] <= 7 or b["q"] <= 0 or b["freq"] <= 0 for b in first + second):
        return None
    return {
        "device": "Eq8",
        "channels": channels,
        "scale": _number(dev, "Scale", 1.0),
        "gain_db": _number(dev, "GlobalGain", 0.0),
        "adaptive": _on(dev, "AdaptiveQ"),
        "factor": _number(dev, "AdaptiveQFactor", 1.12),
        "shelves": _on(dev, "AdaptiveQAffectsShelves"),
        "legacy": _on(dev, "Live8ShelfScaleLegacyMode"),
        "bands": first,
        "bands_b": second,
    }


def _read_utility(dev: ET.Element) -> dict[str, Any] | None:
    if _on(dev, "LegacyMode"):
        return None  # not measured
    channels = int(_value(dev, "ChannelMode", "1"))
    if channels not in (0, 1, 2, 3):
        return None
    return {
        "device": "StereoGain",
        "dc": _on(dev, "DcFilter"),
        "invert_l": _on(dev, "PhaseInvertL"),
        "invert_r": _on(dev, "PhaseInvertR"),
        "channels": channels,
        "width": _number(dev, "StereoWidth", 1.0),
        "ms_on": _on(dev, "MidSideBalanceOn"),
        "ms": _number(dev, "MidSideBalance", 1.0),
        "mono": _on(dev, "Mono"),
        "bass_mono": _on(dev, "BassMono"),
        "bass_freq": _number(dev, "BassMonoFrequency", 120.0),
        "balance": _number(dev, "Balance", 0.0),
        "gain": _number(dev, "Gain", 1.0),
        "mute": _on(dev, "Mute"),
    }


def _read_saturator(dev: ET.Element) -> dict[str, Any] | None:
    """Only a Saturator that is all dry: it passes its input on untouched, whatever its curve is set to."""
    wet = _number(dev, "DryWet", 1.0)
    if not 0.0 <= wet <= ALL_DRY:
        return None  # its curves are Live's (all of ours are oversampled, and the oversampler is not measured)
    if _on(dev, "PreDcFilter") or _number(dev, "PostDrive", 0.0) != 0.0 or _value(dev, "PostClip", "0") != "0":
        return None  # not measured: these may reach the dry signal too
    return {"device": "Saturator", "wet": wet}


def _read_compressor(dev: ET.Element) -> dict[str, Any] | None:
    """A Compressor in peak or RMS mode, listening to its own input or to another track ("keyed": the render hands
    that track's sound in). The rest is Live's: expand mode, the linear envelope, auto release, a sidechain mixed
    with the input or with a gain of its own, and any sidechain filter but the high-pass."""
    model = int(_value(dev, "Model", "1"))
    if model not in (0, 1) or not _on(dev, "LogEnvelope") or _on(dev, "AutoReleaseControlOnOff"):
        return None
    keyed = _on(dev, "SideChain/OnOff")
    if _on(dev, "SideListen") or _on(dev, "Live8LegacyMode"):
        return None
    routed = _value(dev, "SideChain/RoutedInput/Routable/Target", "AudioIn/None") != "AudioIn/None"
    plain = _number(dev, "SideChain/DryWet", 1.0) == 1.0 and _number(dev, "SideChain/RoutedInput/Volume", 1.0) == 1.0
    if keyed and routed and not plain:  # with nothing routed in, Live passes the sound through whatever these say
        return None  # the key mixed with the input, or with a gain of its own: not measured
    look = int(_value(dev, "LookAhead", "0"))
    filtered = _on(dev, "SideChainEq_On")
    if look not in (0, 1, 2) or (filtered and int(_value(dev, "SideChainEq_Mode", "5")) != 5):
        return None
    out: dict[str, Any] = {
        "device": "Compressor2",
        "threshold": _number(dev, "Threshold", 1.0),
        "ratio": _number(dev, "Ratio", 4.0),
        "attack": _number(dev, "Attack", 1.0),
        "release": _number(dev, "Release", 30.0),
        "knee": _number(dev, "Knee", 6.0),
        "peak": model == 0,
        "look": look,
        "gain": _number(dev, "Gain", 0.0),
        "makeup": _on(dev, "GainCompensation"),
        "wet": _number(dev, "DryWet", 1.0),
        "key_cut": [_number(dev, "SideChainEq_Freq", 80.0), _number(dev, "SideChainEq_Q", ROOT_HALF)]
        if filtered
        else None,
    }
    if keyed:  # only then, so a Compressor that listens to itself keeps the settings (and the cache) it had
        out["keyed"] = True
    return out


READERS = {"Eq8": _read_eq8, "StereoGain": _read_utility, "Saturator": _read_saturator, "Compressor2": _read_compressor}


def steps(dev: ET.Element, moves: list[dict[str, Any]]) -> list[list[Any]] | None:
    """The device's settings as its automation switches them: [[beat, settings], ...], the first from before the
    song; one entry when nothing ever changes. None when an envelope glides (only jumps are followed) or when the
    device is set to something unmeasured at any point."""
    if any(m["path"] is None or not m["step"] for m in moves):
        return None
    out: list[list[Any]] = []
    for beat in sorted({e[0] for m in moves for e in m["events"]}):
        at = copy.deepcopy(dev)
        for m in moves:
            value = [e[1] for e in m["events"] if e[0] <= beat][-1:]  # of points at one time the last one counts
            manual = at.find(f"{m['path']}/Manual")
            if manual is None:
                return None
            if value:
                manual.set("Value", str(value[0]).lower() if isinstance(value[0], bool) else repr(value[0]))
        settings = read(at)
        if settings is None:
            return None
        if not out or out[-1][1] != settings:
            out.append([beat, settings])
    return out


def run_steps(
    switched: list[list[Any]],
    audio: np.ndarray,
    rate: float,
    tempo: float,
    start_beat: float,
    key: np.ndarray | None = None,
) -> np.ndarray:
    """A device whose settings jump as the song goes (`steps`): each of its settings plays the whole sound, and the
    result is each one's stretch of it, cut at the first whole sample at or after the beat of the jump."""
    made: dict[str, np.ndarray] = {}
    frames = audio.shape[1]
    cuts = [0] + [
        min(frames, max(0, math.ceil((beat - start_beat) * 60.0 / tempo * rate - 1e-6))) for beat, _ in switched[1:]
    ]
    out = np.zeros((2, frames), dtype=np.float32)
    for i, (_beat, settings) in enumerate(switched):
        start, stop = cuts[i], cuts[i + 1] if i + 1 < len(cuts) else frames
        if stop <= start:
            continue
        name = json.dumps(settings, sort_keys=True)
        if name not in made:
            made[name] = run(settings, audio, rate, key)
        out[:, start:stop] = made[name][:, start:stop]
    return out


def run_device(
    device: dict[str, Any],
    audio: np.ndarray,
    rate: float,
    tempo: float,
    start_beat: float,
    key: np.ndarray | None = None,
) -> np.ndarray:
    """A project's device in the engine's own version: as it is set, or as its automation switches it."""
    if device.get("steps"):
        return run_steps(device["steps"], audio, rate, tempo, start_beat, key)
    return run(device["native"], audio, rate, key)


def read(dev: ET.Element) -> dict[str, Any] | None:
    """What this device of Live's is set to, for `run`; None when the engine leaves it to Live."""
    reader = READERS.get(dev.tag)
    try:
        return reader(dev) if reader else None
    except ValueError:
        return None  # a setting that does not read as a number: Live knows what it means


# ---- EQ Eight ---------------------------------------------------------------------------------------------------------


def cookbook(mode: int, freq: float, gain_db: float, q: float, rate: float) -> list[float]:
    """One biquad of the Audio EQ Cookbook as b0 b1 b2 1 a1 a2 (a section for scipy's sosfilt)."""
    w = 2.0 * math.pi * freq / rate
    cs, alpha, a = math.cos(w), math.sin(w) / (2.0 * q), 10.0 ** (gain_db / 40.0)
    if mode == LOW_CUT_12:
        b, den = [(1 + cs) / 2, -(1 + cs), (1 + cs) / 2], [1 + alpha, -2 * cs, 1 - alpha]
    elif mode == HIGH_CUT_12:
        b, den = [(1 - cs) / 2, 1 - cs, (1 - cs) / 2], [1 + alpha, -2 * cs, 1 - alpha]
    elif mode == BELL:
        b, den = [1 + alpha * a, -2 * cs, 1 - alpha * a], [1 + alpha / a, -2 * cs, 1 - alpha / a]
    elif mode == NOTCH:
        b, den = [1.0, -2 * cs, 1.0], [1 + alpha, -2 * cs, 1 - alpha]
    elif mode == LOW_SHELF:
        s = 2.0 * math.sqrt(a) * alpha
        b = [a * ((a + 1) - (a - 1) * cs + s), 2 * a * ((a - 1) - (a + 1) * cs), a * ((a + 1) - (a - 1) * cs - s)]
        den = [(a + 1) + (a - 1) * cs + s, -2 * ((a - 1) + (a + 1) * cs), (a + 1) + (a - 1) * cs - s]
    elif mode == HIGH_SHELF:
        s = 2.0 * math.sqrt(a) * alpha
        b = [a * ((a + 1) + (a - 1) * cs + s), -2 * a * ((a - 1) + (a + 1) * cs), a * ((a + 1) + (a - 1) * cs - s)]
        den = [(a + 1) - (a - 1) * cs + s, 2 * ((a - 1) - (a + 1) * cs), (a + 1) - (a - 1) * cs - s]
    else:
        raise ValueError(f"no cookbook filter for band mode {mode}")
    return [b[0] / den[0], b[1] / den[0], b[2] / den[0], 1.0, den[1] / den[0], den[2] / den[0]]


def eq8_sections(settings: dict[str, Any], bands: list[dict[str, float]], rate: float) -> np.ndarray:
    """The biquads of these bands, in order, as an array for sosfilt (no rows: nothing to do)."""
    rows = []
    for band in bands:
        mode, freq, q = int(band["mode"]), band["freq"], band["q"]
        gain = band["gain"] * settings["scale"]
        if mode in (LOW_CUT_48, HIGH_CUT_48):
            k = 1.0 + STEEP_Q * math.log10(q / ROOT_HALF)
            one = LOW_CUT_12 if mode == LOW_CUT_48 else HIGH_CUT_12
            rows += [cookbook(one, freq, 0.0, section * k, rate) for section in BUTTERWORTH_8]
            continue
        shelf = mode in (LOW_SHELF, HIGH_SHELF)
        if shelf:
            q = q / 4.0 if settings["legacy"] else ROOT_HALF + math.log10(q + 1.0 - ROOT_HALF)
        if settings["adaptive"] and (mode == BELL or (shelf and settings["shelves"])):
            q *= settings["factor"] ** (abs(gain) - 6.0)
        if mode in (BELL, LOW_SHELF, HIGH_SHELF) and gain == 0.0:
            continue  # no gain: the band does nothing
        rows.append(cookbook(mode, freq, gain, q, rate))
    return np.array(rows, dtype=np.float64).reshape(-1, 6)


def _filtered(sections: np.ndarray, audio: np.ndarray) -> np.ndarray:
    return np.asarray(_signal().sosfilt(sections, audio, axis=-1)) if len(sections) else audio


def run_eq8(settings: dict[str, Any], audio: np.ndarray, rate: float) -> np.ndarray:
    first = eq8_sections(settings, settings["bands"], rate)
    if settings["channels"] == 0:
        out = _filtered(first, audio)
    else:
        second = eq8_sections(settings, settings["bands_b"], rate)
        if settings["channels"] == 1:
            out = np.stack([_filtered(first, audio[0]), _filtered(second, audio[1])])
        else:
            mid = _filtered(first, (audio[0] + audio[1]) / 2.0)
            side = _filtered(second, (audio[0] - audio[1]) / 2.0)
            out = np.stack([mid + side, mid - side])
    if settings["gain_db"] == 0.0:
        return np.asarray(out)
    # The output gain is a multiplication in single precision, as Live does it: with no band on, the result is
    # Live's bit for bit.
    return np.asarray(out, dtype=np.float32) * np.float32(10.0 ** (settings["gain_db"] / 20.0))


# ---- Utility ----------------------------------------------------------------------------------------------------------


def run_utility(settings: dict[str, Any], audio: np.ndarray, rate: float) -> np.ndarray:
    if settings.get("dc"):
        block = np.array([cookbook(LOW_CUT_12, DC_HZ, 0.0, 0.5, rate)])
        audio = np.asarray(_signal().sosfilt(block, audio, axis=-1))
    left = -audio[0] if settings["invert_l"] else audio[0]
    right = -audio[1] if settings["invert_r"] else audio[1]
    if settings["channels"] == 0:
        right = left
    elif settings["channels"] == 2:
        left = right
    elif settings["channels"] == 3:
        left, right = right, left
    shaped = settings["mono"] or settings["ms_on"] or settings["width"] != 1.0 or settings["bass_mono"]
    if not (shaped or settings.get("dc") or settings["balance"] != 0.0):
        # Only a gain (and switches): one multiplication in single precision, as Live does it. Bit for bit Live's.
        single = np.float32(0.0 if settings["mute"] else settings["gain"])
        return np.stack([left, right]).astype(np.float32) * single
    mid, side = (left + right) / 2.0, (left - right) / 2.0
    if settings["mono"]:
        side = np.zeros_like(side)
    elif settings["ms_on"]:
        mid, side = mid * min(1.0, 2.0 - settings["ms"]), side * min(1.0, settings["ms"])
    else:
        side = side * settings["width"]
    if settings["bass_mono"] and not settings["mono"]:
        high = _signal().butter(3, settings["bass_freq"], "highpass", fs=rate, output="sos")
        side = np.asarray(_signal().sosfilt(high, side))
    angle = (settings["balance"] + 1.0) * math.pi / 4.0
    gain = 0.0 if settings["mute"] else settings["gain"]
    return np.stack(
        [
            (mid + side) * (math.sqrt(2.0) * math.cos(angle) * gain),
            (mid - side) * (math.sqrt(2.0) * math.sin(angle) * gain),
        ]
    )


def run_saturator(settings: dict[str, Any], audio: np.ndarray, rate: float) -> np.ndarray:
    if settings["wet"] > ALL_DRY:
        raise ValueError("only a Saturator that is all dry is the engine's")
    return audio


# ---- Compressor -------------------------------------------------------------------------------------------------------

RMS_S = 0.024  # the RMS mode's window: one pole with this time, its state kept in single precision
MAKEUP = 0.7  # makeup is this share of what a signal at 0 dB would lose
LOOK_MS = (0.0, 1.0, 10.0)


def _jit(loop: Any) -> Any:
    """Compiled when numba is there (the same arithmetic, a few hundred times faster), plain Python when not."""
    try:
        from numba import njit
    except ImportError:
        return loop
    return njit(cache=True)(loop)


def _mean_square(square: np.ndarray, keep: float) -> np.ndarray:
    out = np.empty(len(square))
    state = np.float32(0.0)
    for i in range(len(square)):
        state = np.float32(keep * state + (1.0 - keep) * square[i])
        out[i] = state
    return out


def _ballistics(target: np.ndarray, attack: float, release: float) -> np.ndarray:
    out = np.empty(len(target))
    state = 0.0
    for i in range(len(target)):
        keep = attack if target[i] > state else release
        state = keep * state + (1.0 - keep) * target[i]
        out[i] = state
    return out


_LOOPS: dict[str, Any] = {}


def _loop(name: str) -> Any:
    if name not in _LOOPS:
        _LOOPS[name] = _jit({"mean_square": _mean_square, "ballistics": _ballistics}[name])
    return _LOOPS[name]


def run_compressor(
    settings: dict[str, Any], audio: np.ndarray, rate: float, key: np.ndarray | None = None
) -> np.ndarray:
    """Live 12's Compressor, feed-forward, working on the gain in dB:
    the level is the mean of the two sides (of their absolute values in peak mode, of their squares through a 24 ms
    pole in RMS mode); the curve gives the reduction in dB, with a quadratic knee `knee` dB either side of the
    threshold; attack and release are one pole each on that reduction; lookahead reads the level that much ahead.
    A keyed one reads the level from `key` (the other track's sound) and from nothing when no key is given, as Live
    does with its sidechain on and nothing routed to it."""
    if settings.get("keyed"):
        key = np.zeros_like(audio) if key is None else np.asarray(key, dtype=np.float64)[:, : audio.shape[1]]
    else:
        key = audio
    if settings["key_cut"]:
        freq, q = settings["key_cut"]
        key = np.asarray(_signal().sosfilt(np.array([cookbook(LOW_CUT_12, freq, 0.0, q, rate)]), audio, axis=-1))
    if settings["peak"]:
        level = 20.0 * np.log10(np.maximum(np.abs(key).mean(axis=0), 1e-12))
    else:
        mean = _loop("mean_square")(np.square(key).mean(axis=0), math.exp(-1.0 / (RMS_S * rate)))
        level = 10.0 * np.log10(np.maximum(mean, 1e-24))
    threshold = 20.0 * math.log10(max(settings["threshold"], 1e-12))
    over, slope, knee = level - threshold, 1.0 - 1.0 / settings["ratio"], settings["knee"]
    if knee > 0.0:
        bend = slope * np.square(over + knee) / (4.0 * knee)
        target = np.where(over <= -knee, 0.0, np.where(over >= knee, slope * over, bend))
    else:
        target = slope * np.maximum(over, 0.0)
    attack = math.exp(-1.0 / (settings["attack"] * 1e-3 * rate))
    release = math.exp(-1.0 / (settings["release"] * 1e-3 * rate))
    reduction = _loop("ballistics")(np.ascontiguousarray(target), attack, release)
    ahead = round(LOOK_MS[settings["look"]] * rate / 1000.0)
    if ahead:
        reduction = np.concatenate([reduction[ahead:], np.full(ahead, reduction[-1])])
    up = settings["gain"] + (-threshold * slope * MAKEUP if settings["makeup"] else 0.0)
    wet = audio * np.power(10.0, (up - reduction) / 20.0)
    return wet if settings["wet"] >= 1.0 else audio * (1.0 - settings["wet"]) + wet * settings["wet"]


RUNNERS = {"Eq8": run_eq8, "StereoGain": run_utility, "Saturator": run_saturator, "Compressor2": run_compressor}


def run(settings: dict[str, Any], audio: np.ndarray, rate: float, key: np.ndarray | None = None) -> np.ndarray:
    """The device's sound: `audio` (2 x frames) through it, at the rate of the render. Double precision inside, as
    Live does it; float32 out. `key` is what a keyed Compressor listens to (the same shape)."""
    if settings["device"] == "Compressor2":
        out = run_compressor(settings, np.asarray(audio, dtype=np.float64), float(rate), key)
    else:
        out = RUNNERS[settings["device"]](settings, np.asarray(audio, dtype=np.float64), float(rate))
    return np.ascontiguousarray(out, dtype=np.float32)
