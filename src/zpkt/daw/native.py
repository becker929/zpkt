"""Live's own devices, done by the renderer itself: the ones whose arithmetic was measured in Live and is repeated here.

The same arithmetic is in Rust (zpkt-daw/crates/zpkt-dsp). Where that is built it does the work (zpkt.daw.dsp), and what
is here is what the tests hold it to.

    settings = native.read(element)          # at import: what the device is set to, or None when the renderer has
                                             # no version of it or it is set to something that was not measured
    out = native.run(settings, audio, rate)  # float32 stereo in, float32 stereo out

How they were measured (zpkt.daw.lab): a set with one track a case, each a probe (an impulse on each side, noise,
a step, a ramp) through one device with chosen settings, exported by Live. The impulse responses give the filters exactly;
the noise says whether the whole signal agrees. Every setting below is within -110 dB of Live on its lab cases
(tests/daw/data/live_devices.npz holds Live's responses, and the tests hold the renderer to them). A native device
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
import re
import xml.etree.ElementTree as ET
from itertools import pairwise
from typing import Any

import numpy as np

from zpkt.daw import dsp
from zpkt.daw.model import Device, Move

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


def switched(
    events: list[list[Any]],
    audio: np.ndarray,
    key: np.ndarray | None,
    rate: float,
    tempo: float,
    start_beat: float,
    play: Any,
    fresh: bool = False,
    fade_s: float | None = None,
) -> np.ndarray:
    """A device whose own switch has an envelope (`gate`): `play(audio, key, at)` is the device, given only the
    stretches it runs on (`at`: which frames of the render they are), so it goes on where it stopped. With `fresh`
    it starts anew each time it is switched on (Live's Compressor does: exact to -127 dB; its EQ does not)."""
    frames = audio.shape[1]
    at, weight = gate(events, frames, rate, tempo, start_beat, fade_s)
    if len(at) == frames and float(weight.min()) == 1.0:
        return np.asarray(play(audio, key, None))
    wet = np.array(audio, dtype=np.float64)
    stretches = np.split(at, np.flatnonzero(np.diff(at) > 1) + 1) if fresh and len(at) else [at]
    for part in stretches:
        if len(part):
            wet[:, part] = play(audio[:, part], key[:, part] if key is not None else None, part)
    return np.ascontiguousarray(wet * weight + audio * (1.0 - weight), dtype=np.float32)


def run_device(
    device: Device,
    audio: np.ndarray,
    rate: float,
    tempo: float,
    start_beat: float,
    key: np.ndarray | None = None,
    xml: bytes | None = None,
) -> np.ndarray:
    """A project's device in the renderer's own version: as it is set, or as its automation moves it (`moves`, with
    the device's own XML) and switches it on and off (`switch`)."""
    if dsp.lib():
        return dsp.run_device(device, audio, rate, tempo, start_beat, key, xml)

    def play(part: np.ndarray, part_key: np.ndarray | None, at: np.ndarray | None) -> np.ndarray:
        if device.get("moves"):
            if xml is None:
                raise ValueError(f"{device.get('name')}: its settings move and its XML was not handed in")
            return run_moving(ET.fromstring(xml), device["moves"], part, rate, tempo, start_beat, part_key, at)
        return run_here(device["native"], part, rate, part_key)

    if device.get("switch"):
        fresh = device["native"]["device"] == "Compressor2"
        return switched(device["switch"], audio, key, rate, tempo, start_beat, play, fresh, device.get("fade_s"))
    return play(audio, key, None)


# ---- Automation, as Live plays it ------------------------------------------------------------------------------------
# Measured on Live 12.4 at 44.1 kHz (27 December 2026): a constant signal and noise through Utility, EQ Eight, a
# Compressor, a plug-in and the mixer, with envelopes drawn on their switches and numbers.
#   A device's own switch: from the first whole sample at or after the beat the device and the dry sound cross over
#     in 44 samples (a raised cosine). Switched off, the device stops after those 44 samples and keeps its state;
#     switched on, it goes on from there (a filter exact to -130 dB, a compressor and a plug-in the same way).
#   Any other switch or choice: at once, on the first whole sample at or after the beat.
#   A number: a straight line between its points on the control's own scale (Utility's gain and the fader in dB, its
#     width as a square root, a frequency as a logarithm), smoothed over 177 samples around each point (two averages,
#     of 86 and 92: Live's own curve at a jump is within 0.005 of that, and a glide's last 2 ms within 0.02).
#     EQ Eight follows 220 samples later.
#   The track's switch: a straight fade of 75 samples, the first step on the first whole sample at or after the beat. Its balance: a straight line.
SWITCH_S = 44 / 44100
SMOOTH_S = (86 / 44100, 92 / 44100, 88 / 44100)  # two averages, and how far ahead of a point they begin
EQ_LATE_S = 220 / 44100
SPEAKER_S = 75 / 44100
SILENT_DB = -70.0
EQ_BLOCK = 32  # samples between two settings of a gliding EQ

FADER_STEP = 0.0125  # the fader below -18 dB (0.4 of its way): dB at every 0.0125 of the way, from Live's export
FADER_DB = [
    -65.494, -62.061, -59.474, -57.136, -54.926, -52.732, -50.606, -48.601, -46.563, -44.641, -42.787, -40.964,
    -39.24, -37.556, -35.931, -34.385, -32.891, -31.462, -30.096, -28.79, -27.545, -26.368, -25.252, -24.193,
    -23.204, -22.273, -21.404, -20.6, -19.857, -19.176, -18.558, -18.0,
]  # fmt: skip
FADER_WAY = [FADER_STEP * (i + 1) for i in range(len(FADER_DB))]
FADER_OFF = 0.00032  # what the set holds for a fader all the way down: silence


def fader_way(gain: Any) -> np.ndarray:
    """Where the fader stands (0 to 1; 0.85 is 0 dB) for a gain: 40 dB over its length down to -18 dB, Live's own
    curve below that."""
    gain = np.asarray(gain, dtype=np.float64)
    level = 20.0 * np.log10(np.maximum(gain, 1e-9))
    low = np.where(
        level < FADER_DB[0], FADER_STEP * gain / 10.0 ** (FADER_DB[0] / 20.0), np.interp(level, FADER_DB, FADER_WAY)
    )
    return np.where(gain <= FADER_OFF, 0.0, np.where(level >= -18.0, (level + 34.0) / 40.0, low))


def fader_gain(way: Any) -> np.ndarray:
    """The gain of the fader at `way` (the other direction of `fader_way`)."""
    way = np.asarray(way, dtype=np.float64)
    low = np.where(
        way < FADER_STEP,
        10.0 ** (FADER_DB[0] / 20.0) * np.maximum(way, 0.0) / FADER_STEP,
        10.0 ** (np.interp(way, FADER_WAY, FADER_DB) / 20.0),
    )
    return np.where(way >= 0.4, 10.0 ** ((40.0 * way - 34.0) / 20.0), low)


SEND_TOP = 10.0 ** (6.0 / 20.0)  # a send is the fader's curve 6 dB down: all the way up is 0 dB
SEND_LOW_DB = [-70.0, -69.105, -67.603, FADER_DB[2] - 6.0]  # its last stretch, from Live's export: it ends at -70 dB
SEND_LOW_WAY = [0.0, FADER_STEP, 2 * FADER_STEP, 3 * FADER_STEP]


def send_way(gain: Any) -> np.ndarray:
    """Where a send's knob stands (0 to 1) for a gain."""
    gain = np.asarray(gain, dtype=np.float64)
    level = 20.0 * np.log10(np.maximum(gain, 1e-9))
    return np.where(level < SEND_LOW_DB[-1], np.interp(level, SEND_LOW_DB, SEND_LOW_WAY), fader_way(gain * SEND_TOP))


def send_gain(way: Any) -> np.ndarray:
    """The gain of a send at `way`: nothing at the bottom, which the set holds as -70 dB."""
    way = np.asarray(way, dtype=np.float64)
    low = 10.0 ** (np.interp(way, SEND_LOW_WAY, SEND_LOW_DB) / 20.0)
    return np.where(way <= 0.0, 0.0, np.where(way < SEND_LOW_WAY[-1], low, fader_gain(way) / SEND_TOP))


def _to_slope(ratio: Any) -> np.ndarray:
    return 1.0 - 1.0 / np.asarray(ratio, dtype=np.float64)


def _from_slope(slope: Any) -> np.ndarray:
    return 1.0 / (1.0 - np.asarray(slope, dtype=np.float64))


def _to_db(value: Any) -> np.ndarray:
    return 20.0 * np.log10(np.maximum(np.asarray(value, dtype=np.float64), 10.0 ** (SILENT_DB / 20.0)))


def _from_db(level: Any) -> np.ndarray:
    level = np.asarray(level, dtype=np.float64)
    return np.where(level <= SILENT_DB, 0.0, 10.0 ** (level / 20.0))


def _same(value: Any) -> np.ndarray:
    return np.asarray(value, dtype=np.float64)


# The numbers the renderer follows as they glide: (device, where in its XML) -> (its name in the Utility's settings
# or None, to the control's scale, back, seconds it runs late). Any other gliding number is Live's.
SCALES: list[tuple[str, str, str | None, Any, Any, float]] = [
    ("StereoGain", r"Gain", "gain", _to_db, _from_db, 0.0),
    ("StereoGain", r"StereoWidth", "width", np.sqrt, np.square, 0.0),
    ("StereoGain", r"Balance", "balance", _same, _same, 0.0),
    ("StereoGain", r"MidSideBalance", "ms", _same, _same, 0.0),
    ("Eq8", r"Bands\.\d/Parameter[AB]/Gain", None, _same, _same, EQ_LATE_S),
    ("Eq8", r"Bands\.\d/Parameter[AB]/(Freq|Q)", None, np.log, np.exp, EQ_LATE_S),
    ("Eq8", r"GlobalGain|Scale", None, _same, _same, EQ_LATE_S),
]


def scale(tag: str, path: str | None) -> tuple[str | None, Any, Any, float] | None:
    for device, pattern, name, to, back, late in SCALES:
        if device == tag and path is not None and re.fullmatch(pattern, path):
            return name, to, back, late
    return None


# The Compressor's numbers glide by another rule (`eased`): where in its XML -> (its name in the settings, to the
# control's scale, back). The threshold is on the fader's curve, the ratio on 1 - 1/ratio, the output gain in dB.
EASED: dict[str, tuple[str, Any, Any]] = {
    "Threshold": ("threshold", fader_way, fader_gain),
    "Ratio": ("ratio", _to_slope, _from_slope),
    "Gain": ("gain", _same, _same),
}
EASE_S = 176 / 44100  # half the time the Compressor takes over a point of an envelope


def frame_of(beat: float, rate: float, tempo: float, start_beat: float) -> int:
    """The first whole sample at or after a beat, counted from the render's start."""
    return math.ceil((beat - start_beat) * 60.0 / tempo * rate - 1e-6)


def held(events: list[list[Any]], frames: int, rate: float, tempo: float, start_beat: float) -> list[tuple[int, Any]]:
    """A switch's or a choice's envelope as (frame, value) from frame 0 on: each point holds until the next."""
    out: list[tuple[int, Any]] = []
    for beat, value in events:
        at = min(frames, max(0, frame_of(beat, rate, tempo, start_beat)))
        if out and out[-1][0] == at:
            out[-1] = (at, value)  # of points on one sample the last one counts
        elif not out or out[-1][1] != value:
            out.append((at, value))
    return out or [(0, None)]


def glide(
    events: list[list[Any]],
    frames: int,
    rate: float,
    tempo: float,
    start_beat: float,
    to: Any = _same,
    back: Any = _same,
    late: float = 0.0,
) -> np.ndarray:
    """A number's envelope, sample by sample, as Live plays it: straight lines between its points on the control's
    scale (`to`, `back`), smoothed, `late` seconds behind."""
    first, second, lead = (max(1, round(seconds * rate)) for seconds in SMOOTH_S)
    beats, values = [float(e[0]) for e in events], to(np.array([float(e[1]) for e in events]))
    for i in range(1, len(beats)):  # two points on one beat are a jump: the second a hair later, for the lines
        beats[i] = max(beats[i], beats[i - 1] + 1e-9)
    pad = first + second
    at = start_beat + (np.arange(-pad, frames + pad) - late * rate) * tempo / 60.0 / rate
    window = np.convolve(np.ones(first) / first, np.ones(second) / second)
    smooth = np.convolve(np.interp(at, beats, values), window, "full")
    return np.asarray(back(smooth[pad + lead : pad + lead + frames]), dtype=np.float64)


def eased(
    events: list[list[Any]],
    frames: int,
    rate: float,
    tempo: float,
    start_beat: float,
    to: Any = _same,
    back: Any = _same,
) -> np.ndarray:
    """A number of the Compressor's as its envelope moves it, sample by sample. Live hears of every point 176
    samples before the first whole sample at or after it, and takes 352 samples over it:
      a jump is an S (two parabolas) from the old value to the new one;
      a glide begins as a parabola that meets the line, as drawn, at the end of those 352 samples;
      at a glide's end the number is set to the point's value at once, 176 samples before the point.
    All of it on the control's scale (`to`, `back`). `eases` says which envelopes are made of these three only."""
    half = max(1, round(EASE_S * rate))
    times = [(float(e[0]) - start_beat) * 60.0 / tempo * rate for e in events]
    values = [float(v) for v in to(np.array([float(e[1]) for e in events]))]
    out = np.full(frames, values[0])
    for i, (time, value) in enumerate(zip(times, values, strict=True)):
        heard = math.ceil(time - 1e-6) - half
        first = max(heard, 0)
        if first >= frames:
            break
        since = np.arange(first, frames, dtype=np.float64) - heard
        if i and events[i][0] == events[i - 1][0]:  # a jump
            x = np.clip(since / (2 * half), 0.0, 1.0)
            out[first:] = values[i - 1] + (value - values[i - 1]) * np.where(
                x < 0.5, 2.0 * x * x, 1.0 - 2.0 * np.square(1.0 - x)
            )
        else:
            out[first:] = value
        if i + 1 < len(events) and events[i + 1][0] != events[i][0] and values[i + 1] != value:
            slope = (values[i + 1] - value) / (times[i + 1] - time)
            out[first:] += np.where(since < 2 * half, slope * since * since / (4 * half), slope * (since - half))
    return np.asarray(back(out), dtype=np.float64)


def eases(events: list[list[Any]], tempo: float) -> bool:
    """Is the envelope one `eased` was measured on? Not when two of its points are less than 10 ms apart (a jump's
    two aside), nor when a glide begins at a jump: Live plays that glide some 90 samples late, by a rule not found."""
    gap = 0.010 * tempo / 60.0
    beats, values = [float(e[0]) for e in events], [float(e[1]) for e in events]
    for i in range(1, len(events)):
        apart = beats[i] - beats[i - 1]
        if 0.0 < apart < gap and (values[i] != values[i - 1] or i + 1 < len(events)):
            return False
        if apart == 0.0 and i >= 2 and beats[i - 2] == beats[i]:
            return False  # three points on one beat
        if apart == 0.0 and values[i] != values[i - 1] and i + 1 < len(events) and values[i + 1] != values[i]:
            return False
    return True


def gate(
    events: list[list[Any]], frames: int, rate: float, tempo: float, start_beat: float, fade_s: float | None = None
) -> tuple[np.ndarray, np.ndarray]:
    """A device's own switch as the song goes: the frames the device runs on (it stops while it is off, a
    crossover's length after the switch), and how much of it is heard on every frame (0 to 1).
    `fade_s`: the crossover's own length, for a switch that isn't Live's."""
    length = max(1, round((fade_s or SWITCH_S) * rate))
    curve = (1.0 - np.cos(np.pi * np.arange(length + 1) / length)) / 2.0
    weight = np.zeros(frames)
    runs = np.zeros(frames, dtype=bool)
    flips = held(events, frames, rate, tempo, start_beat)
    for i, (at, on) in enumerate(flips):
        until = flips[i + 1][0] if i + 1 < len(flips) else frames
        if on:
            weight[at:until], runs[at:until] = 1.0, True
            if i:  # switched on here: it comes in over the crossover
                n = min(length, until - at)
                weight[at : at + n] = curve[:n]
        elif i:  # switched off here: it goes out over the crossover and runs that long
            n = min(length, frames - at)
            weight[at : at + n] = np.maximum(weight[at : at + n], 1.0 - curve[:n])
            runs[at : at + n] = True
    return np.flatnonzero(runs), weight


def mixer_gains(
    moves: dict[str, list[list[Any]]],
    volume: float,
    pan: float,
    frames: int,
    rate: float,
    tempo: float,
    start_beat: float,
) -> np.ndarray:
    """A track's fader, balance and switch as their envelopes move them: the gain of each side, sample by sample
    (2 x frames). `volume` and `pan` are what the track has where there is no envelope."""
    if dsp.lib():
        return dsp.mixer_gains(moves, volume, pan, frames, rate, tempo, start_beat)
    gain = np.full(frames, float(volume))
    if moves.get("volume"):
        gain = glide(moves["volume"], frames, rate, tempo, start_beat, fader_way, fader_gain)
    angle = np.full(frames, float(pan))
    if moves.get("pan"):
        angle = glide(moves["pan"], frames, rate, tempo, start_beat)
    if moves.get("on"):
        length = max(1, round(SPEAKER_S * rate))
        heard = np.zeros(frames)
        flips: list[tuple[int, Any]] = []
        for beat, value in moves["on"]:
            at = min(frames, max(0, frame_of(beat, rate, tempo, start_beat)))
            if not flips or flips[-1][1] != value:
                flips.append((at, value))
        for i, (at, on) in enumerate(flips):
            until = flips[i + 1][0] if i + 1 < len(flips) else frames
            heard[at:until] = 1.0 if on else 0.0
            if i:
                n = min(length, frames - at)
                ramp = (np.arange(n) + 1.0) / length  # the first sample at or after the beat is one step in
                heard[at : at + n] = np.maximum(heard[at : at + n], 1.0 - ramp) if not on else ramp
        gain = gain * heard
    angle = (angle + 1.0) * math.pi / 4.0
    return np.stack([gain * math.sqrt(2.0) * np.cos(angle), gain * math.sqrt(2.0) * np.sin(angle)])


def send_gains(events: list[list[Any]], frames: int, rate: float, tempo: float, start_beat: float) -> np.ndarray:
    """A send as its envelope moves it: its gain, sample by sample. The fader's smoothing, on the send's own curve."""
    if dsp.lib():
        return dsp.send_gains(events, frames, rate, tempo, start_beat)
    return glide(events, frames, rate, tempo, start_beat, send_way, send_gain)


def follows(dev: ET.Element, moves: list[Move], tempo: float = 120.0) -> bool:
    """Can the renderer play this device of Live's with these envelopes on its settings (its own switch aside)? Every
    switch and choice, as long as each state it is put in is one the renderer has; a number only where its scale is
    known (`SCALES`, and `EASED` for the Compressor, where the envelope is one `eases` knows)."""
    if dev.tag not in READERS or any(m["path"] is None for m in moves):
        return False
    glides = [m for m in moves if not m["step"]]
    if dev.tag == "Compressor2":
        if any(m["path"] not in EASED or not eases(m["events"], tempo) for m in glides):
            return False
        level = [m for m in glides if m["path"] != "Gain"]  # with lookahead and makeup, what moves the level
        if level and int(_value(dev, "LookAhead", "0")) != 0 and _on(dev, "GainCompensation"):
            return False  # is not measured
    elif any(scale(dev.tag, m["path"]) is None for m in glides):
        return False
    at = copy.deepcopy(dev)
    for beat in sorted({e[0] for m in moves for e in m["events"]}):
        for m in moves:
            manual = at.find(f"{m['path']}/Manual")
            value = [e[1] for e in m["events"] if e[0] <= beat][-1:]
            if manual is None:
                return False
            if value:
                manual.set("Value", str(value[0]).lower() if isinstance(value[0], bool) else repr(value[0]))
        if read(at) is None:
            return False
    return True


def _put(dev: ET.Element, path: str, value: Any) -> None:
    manual = dev.find(f"{path}/Manual")
    assert manual is not None
    manual.set(
        "Value",
        str(value).lower()
        if isinstance(value, (bool, np.bool_))
        else repr(float(value))
        if isinstance(value, (float, np.floating))
        else str(value),
    )


def run_moving(
    dev: ET.Element,
    moves: list[Move],
    audio: np.ndarray,
    rate: float,
    tempo: float,
    start_beat: float,
    key: np.ndarray | None = None,
    at: np.ndarray | None = None,
) -> np.ndarray:
    """A device of Live's with envelopes on its settings (`follows` said yes). `at` says which frame of the render
    each sample of `audio` is (a device that was switched off for a while is given the rest of the song only)."""
    total = int(at[-1]) + 1 if at is not None and len(at) else audio.shape[1]
    where = np.arange(audio.shape[1]) if at is None else at
    dev = copy.deepcopy(dev)
    placed = [(path, m) for m in moves if (path := m["path"]) is not None]  # `follows` takes no others
    jumps = [(path, held(m["events"], total, rate, tempo, start_beat)) for path, m in placed if m["step"]]
    curves: dict[str, tuple[str | None, np.ndarray]] = {}
    for path, m in placed:
        if not m["step"] and dev.tag == "Compressor2":
            known, to, back = EASED[path]
            curves[path] = (known, eased(m["events"], total, rate, tempo, start_beat, to, back)[where])
        elif not m["step"]:
            name, to, back, late = scale(dev.tag, path)  # type: ignore[misc]
            curves[path] = (name, glide(m["events"], total, rate, tempo, start_beat, to, back, late)[where])
    cuts = sorted({0, *(int(np.searchsorted(where, frame)) for _path, flips in jumps for frame, _value in flips)})
    cuts = [c for c in cuts if c < audio.shape[1]] + [audio.shape[1]]
    if dev.tag == "Eq8":
        return _moving_eq8(dev, jumps, curves, cuts, where, audio, rate)
    # Utility and the Compressor: each state of the switches plays the whole sound (their filters and envelopes run
    # on whatever the switches say) and is heard for its stretch; their gliding numbers go in sample by sample.
    out = np.zeros((2, audio.shape[1]), dtype=np.float32)
    made: dict[str, np.ndarray] = {}
    for start, stop in pairwise(cuts):
        for path, flips in jumps:
            _put(dev, path, [value for frame, value in flips if frame <= where[start]][-1])
        settings = read(dev)
        assert settings is not None
        name = json.dumps(settings, sort_keys=True)
        if name not in made:
            for _path, (setting, curve) in curves.items():
                assert setting is not None  # a Utility's or a Compressor's number: `SCALES` and `EASED` name it
                settings[setting] = curve
            made[name] = run_here(settings, audio, rate, key)
        out[:, start:stop] = made[name][:, start:stop]
    return out


def _moving_eq8(
    dev: ET.Element,
    jumps: list[tuple[str, list[tuple[int, Any]]]],
    curves: dict[str, tuple[Any, np.ndarray]],
    cuts: list[int],
    where: np.ndarray,
    audio: np.ndarray,
    rate: float,
) -> np.ndarray:
    """EQ Eight as its settings move: a new set of filters every `EQ_BLOCK` samples while a number glides, each
    filter keeping its state. A band switched on starts from nothing; one switched off is gone at once."""
    audio = np.asarray(audio, dtype=np.float64)
    out = np.zeros_like(audio)
    state: dict[Any, np.ndarray] = {}
    edges = set(cuts)
    if curves:  # the grid is the song's, so a render of a part of it changes its filters on the same samples
        moving = np.zeros(audio.shape[1], dtype=bool)
        for _name, curve in curves.values():
            moving[1:] |= np.diff(curve) != 0.0
        on_grid = np.flatnonzero((where % EQ_BLOCK == 0) & moving)
        edges |= {int(i) for i in on_grid}
        if len(on_grid):
            edges.add(min(audio.shape[1], int(np.flatnonzero(moving)[-1]) + 1))
    order = sorted(edges)
    for start, stop in pairwise(order):
        middle = min(stop - 1, start + EQ_BLOCK // 2) if curves else start
        for path, flips in jumps:
            _put(dev, path, [value for frame, value in flips if frame <= where[start]][-1])
        for path, (_name, curve) in curves.items():
            _put(dev, path, float(curve[middle]))
        settings = read(dev)
        assert settings is not None
        for side, bands in (("ParameterA", settings["bands"]), ("ParameterB", settings["bands_b"])):
            on = [
                i for i in range(8) if dev.find(f"Bands.{i}/{side}") is not None and _on(dev, f"Bands.{i}/{side}/IsOn")
            ]
            for number, band in zip(on, bands, strict=False):
                band["band"] = number
        out[:, start:stop] = _eq8_stateful(settings, audio[:, start:stop], rate, state)
    return np.ascontiguousarray(out, dtype=np.float32)


def read(dev: ET.Element) -> dict[str, Any] | None:
    """What this device of Live's is set to, for `run`; None when the renderer leaves it to Live."""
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


def _band_rows(settings: dict[str, Any], band: dict[str, float], rate: float) -> list[list[float]]:
    """The biquads of one band (none when it does nothing)."""
    mode, freq, q = int(band["mode"]), band["freq"], band["q"]
    gain = band["gain"] * settings["scale"]
    if mode in (LOW_CUT_48, HIGH_CUT_48):
        k = 1.0 + STEEP_Q * math.log10(q / ROOT_HALF)
        one = LOW_CUT_12 if mode == LOW_CUT_48 else HIGH_CUT_12
        return [cookbook(one, freq, 0.0, section * k, rate) for section in BUTTERWORTH_8]
    shelf = mode in (LOW_SHELF, HIGH_SHELF)
    if shelf:
        q = q / 4.0 if settings["legacy"] else ROOT_HALF + math.log10(q + 1.0 - ROOT_HALF)
    if settings["adaptive"] and (mode == BELL or (shelf and settings["shelves"])):
        q *= settings["factor"] ** (abs(gain) - 6.0)
    if mode in (BELL, LOW_SHELF, HIGH_SHELF) and gain == 0.0:
        return []  # no gain: the band does nothing
    return [cookbook(mode, freq, gain, q, rate)]


def eq8_sections(settings: dict[str, Any], bands: list[dict[str, float]], rate: float) -> np.ndarray:
    """The biquads of these bands, in order, as an array for sosfilt (no rows: nothing to do)."""
    rows = [row for band in bands for row in _band_rows(settings, band, rate)]
    return np.array(rows, dtype=np.float64).reshape(-1, 6)


def _eq8_stateful(settings: dict[str, Any], audio: np.ndarray, rate: float, state: dict[Any, np.ndarray]) -> np.ndarray:
    """A stretch of sound through EQ Eight with its filters' memories in `state`, by band (`band`: its number, which
    `_moving_eq8` adds to the settings). A band that was not there starts from nothing; one that is gone, or whose
    gain is nothing, is forgotten."""
    used = set()

    def through(side: str, bands: list[dict[str, float]], x: np.ndarray) -> np.ndarray:
        for band in bands:
            for n, row in enumerate(_band_rows(settings, band, rate)):
                name = (side, band["band"], n)
                zi = state.get(name)
                if zi is None or zi.shape[1:-1] != x.shape[:-1]:
                    zi = np.zeros((1, *x.shape[:-1], 2))
                x, state[name] = _signal().sosfilt(np.array([row]), x, axis=-1, zi=zi)
                used.add(name)
        return x

    if settings["channels"] == 0:
        out = through("a", settings["bands"], audio)
    elif settings["channels"] == 1:
        out = np.stack([through("a", settings["bands"], audio[0]), through("b", settings["bands_b"], audio[1])])
    else:
        mid = through("a", settings["bands"], (audio[0] + audio[1]) / 2.0)
        side = through("b", settings["bands_b"], (audio[0] - audio[1]) / 2.0)
        out = np.stack([mid + side, mid - side])
    for name in set(state) - used:
        del state[name]
    if settings["gain_db"] == 0.0:
        return np.asarray(out)
    return np.asarray(out, dtype=np.float32) * np.float32(10.0 ** (settings["gain_db"] / 20.0))


class Memory:
    """What a device keeps from one piece of a sound to the next (`run`): its filters and envelopes, in the order in
    which it comes to them. The pieces one after another are then the whole sound to the last bit."""

    def __init__(self, held: list[Any] | None = None) -> None:
        self.held, self.turn = held or [], 0
        self.rust: dsp.Held | None = None  # the same, where the device runs there

    def recall(self, nothing: Any) -> Any:
        """What the filter or envelope whose turn it is has kept; `nothing` the first time."""
        if self.turn == len(self.held):
            self.held.append(nothing)
        return self.held[self.turn]

    def keep(self, state: Any) -> None:
        self.held[self.turn] = state
        self.turn += 1

    def copy(self) -> Memory:
        other = Memory(list(self.held))  # no state is ever written into: a new one takes its place
        other.rust = dsp.Held(self.rust) if self.rust else None
        return other


def _filtered(sections: np.ndarray, audio: np.ndarray, memory: Memory | None = None) -> np.ndarray:
    if not len(sections):
        return audio
    if memory is None:
        return np.asarray(_signal().sosfilt(sections, audio, axis=-1))
    out, state = _signal().sosfilt(
        sections, audio, axis=-1, zi=memory.recall(np.zeros((len(sections), *audio.shape[:-1], 2)))
    )
    memory.keep(state)
    return np.asarray(out)


def run_eq8(settings: dict[str, Any], audio: np.ndarray, rate: float, memory: Memory | None = None) -> np.ndarray:
    first = eq8_sections(settings, settings["bands"], rate)
    if settings["channels"] == 0:
        out = _filtered(first, audio, memory)
    else:
        second = eq8_sections(settings, settings["bands_b"], rate)
        if settings["channels"] == 1:
            out = np.stack([_filtered(first, audio[0], memory), _filtered(second, audio[1], memory)])
        else:
            mid = _filtered(first, (audio[0] + audio[1]) / 2.0, memory)
            side = _filtered(second, (audio[0] - audio[1]) / 2.0, memory)
            out = np.stack([mid + side, mid - side])
    if settings["gain_db"] == 0.0:
        return np.asarray(out)
    # The output gain is a multiplication in single precision, as Live does it: with no band on, the result is
    # Live's bit for bit.
    return np.asarray(out, dtype=np.float32) * np.float32(10.0 ** (settings["gain_db"] / 20.0))


# ---- Utility ----------------------------------------------------------------------------------------------------------


def run_utility(settings: dict[str, Any], audio: np.ndarray, rate: float, memory: Memory | None = None) -> np.ndarray:
    if settings.get("dc"):
        block = np.array([cookbook(LOW_CUT_12, DC_HZ, 0.0, 0.5, rate)])
        audio = _filtered(block, audio, memory)
    left = -audio[0] if settings["invert_l"] else audio[0]
    right = -audio[1] if settings["invert_r"] else audio[1]
    if settings["channels"] == 0:
        right = left
    elif settings["channels"] == 2:
        left = right
    elif settings["channels"] == 3:
        left, right = right, left
    # A number that glides (`run_moving`) comes as an array, a value a sample.
    wide = bool(np.any(np.asarray(settings["width"]) != 1.0))
    shaped = settings["mono"] or settings["ms_on"] or wide or settings["bass_mono"]
    if not (shaped or settings.get("dc") or bool(np.any(np.asarray(settings["balance"]) != 0.0))):
        # Only a gain (and switches): one multiplication in single precision, as Live does it. Bit for bit Live's.
        single = np.asarray(0.0 if settings["mute"] else settings["gain"], dtype=np.float32)
        return np.stack([left, right]).astype(np.float32) * single
    mid, side = (left + right) / 2.0, (left - right) / 2.0
    if settings["mono"]:
        side = np.zeros_like(side)
    elif settings["ms_on"]:
        mid, side = mid * np.minimum(1.0, 2.0 - settings["ms"]), side * np.minimum(1.0, settings["ms"])
    else:
        side = side * settings["width"]
    if settings["bass_mono"] and not settings["mono"]:
        high = _signal().butter(3, settings["bass_freq"], "highpass", fs=rate, output="sos")
        side = _filtered(high, side, memory)
    angle = (np.asarray(settings["balance"]) + 1.0) * math.pi / 4.0
    gain = 0.0 if settings["mute"] else settings["gain"]
    return np.stack(
        [
            (mid + side) * (math.sqrt(2.0) * np.cos(angle) * gain),
            (mid - side) * (math.sqrt(2.0) * np.sin(angle) * gain),
        ]
    )


def run_saturator(
    settings: dict[str, Any], audio: np.ndarray, rate: float, _memory: Memory | None = None
) -> np.ndarray:
    if settings["wet"] > ALL_DRY:
        raise ValueError("only a Saturator that is all dry is the renderer's")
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


def _mean_square(square: np.ndarray, keep: float, state: float) -> tuple[np.ndarray, float]:
    out = np.empty(len(square))
    held = np.float32(state)
    for i in range(len(square)):
        held = np.float32(keep * held + (1.0 - keep) * square[i])
        out[i] = held
    return out, float(held)


def _ballistics(target: np.ndarray, attack: float, release: float, state: float) -> tuple[np.ndarray, float]:
    out = np.empty(len(target))
    for i in range(len(target)):
        keep = attack if target[i] > state else release
        state = keep * state + (1.0 - keep) * target[i]
        out[i] = state
    return out, state


_LOOPS: dict[str, Any] = {}


def _loop(name: str) -> Any:
    if name not in _LOOPS:
        _LOOPS[name] = _jit({"mean_square": _mean_square, "ballistics": _ballistics}[name])
    return _LOOPS[name]


def run_compressor(
    settings: dict[str, Any], audio: np.ndarray, rate: float, key: np.ndarray | None = None,
    memory: Memory | None = None, last: bool = True,
) -> np.ndarray:  # fmt: skip
    """Live 12's Compressor, feed-forward, working on the gain in dB:
    the level is the mean of the two sides (of their absolute values in peak mode, of their squares through a 24 ms
    pole in RMS mode); the curve gives the reduction in dB, with a quadratic knee `knee` dB either side of the
    threshold; attack and release are one pole each on that reduction; lookahead reads the level that much ahead.
    A keyed one reads the level from `key` (the other track's sound) and from nothing when no key is given, as Live
    does with its sidechain on and nothing routed to it."""
    memory = memory or Memory()
    if settings.get("keyed"):
        key = np.zeros_like(audio) if key is None else np.asarray(key, dtype=np.float64)[:, : audio.shape[1]]
    else:
        key = audio
    if settings["key_cut"]:
        freq, q = settings["key_cut"]
        key = _filtered(np.array([cookbook(LOW_CUT_12, freq, 0.0, q, rate)]), key, memory)
    if settings["peak"]:
        level = 20.0 * np.log10(np.maximum(np.abs(key).mean(axis=0), 1e-12))
    else:
        square, slow = np.square(key).mean(axis=0), math.exp(-1.0 / (RMS_S * rate))
        mean, state = _loop("mean_square")(square, slow, memory.recall(0.0))
        memory.keep(state)
        level = 10.0 * np.log10(np.maximum(mean, 1e-24))
    # The threshold, the ratio and the output gain may each be one number or one for every sample (an envelope).
    threshold = 20.0 * np.log10(np.maximum(settings["threshold"], 1e-12))
    over, slope, knee = level - threshold, 1.0 - 1.0 / np.asarray(settings["ratio"]), settings["knee"]
    if knee > 0.0:
        bend = slope * np.square(over + knee) / (4.0 * knee)
        target = np.where(over <= -knee, 0.0, np.where(over >= knee, slope * over, bend))
    else:
        target = slope * np.maximum(over, 0.0)
    attack = math.exp(-1.0 / (settings["attack"] * 1e-3 * rate))
    release = math.exp(-1.0 / (settings["release"] * 1e-3 * rate))
    reduction, state = _loop("ballistics")(np.ascontiguousarray(target), attack, release, memory.recall(0.0))
    memory.keep(state)
    ahead = round(LOOK_MS[settings["look"]] * rate / 1000.0)
    gain = settings["gain"]
    if ahead:  # the sound is held back that long: what is done to it, a gliding output gain too, is read ahead
        before, early = memory.recall((audio[:, :0], ahead))  # sound that waits for it, and how much comes too early
        skip, end = min(early, len(reduction)), reduction[-1]
        audio, reduction = np.concatenate([before, audio], axis=1), reduction[skip:]
        now = audio.shape[1] if last else len(reduction)
        memory.keep((audio[:, now:], early - skip))
        audio, reduction = audio[:, :now], np.concatenate([reduction, np.full(now - len(reduction), end)])
        if np.ndim(gain):  # never in pieces
            gain = np.concatenate([gain[ahead:], np.full(ahead, gain[-1])])
    up = gain + (-threshold * slope * MAKEUP if settings["makeup"] else 0.0)
    wet = audio * np.power(10.0, (up - reduction) / 20.0)
    return wet if settings["wet"] >= 1.0 else audio * (1.0 - settings["wet"]) + wet * settings["wet"]


RUNNERS = {"Eq8": run_eq8, "StereoGain": run_utility, "Saturator": run_saturator, "Compressor2": run_compressor}


def run(
    settings: dict[str, Any], audio: np.ndarray, rate: float, key: np.ndarray | None = None,
    memory: Memory | None = None, last: bool = True,
) -> np.ndarray:  # fmt: skip
    """The device's sound: `audio` (2 x frames) through it, at the rate of the render. Double precision inside, as
    Live does it; float32 out. `key` is what a keyed Compressor listens to (the same shape). With a `memory` the audio
    is a piece of a longer sound, and goes on from the piece before. What a device that looks ahead cannot say yet
    comes with the next piece, or with the `last` one."""
    if not dsp.lib():
        return run_here(settings, audio, rate, key, memory, last)
    if memory is not None and memory.rust is None:
        memory.rust = dsp.Held()
    return dsp.run(settings, audio, rate, key, memory.rust if memory else None, last)


def run_here(
    settings: dict[str, Any], audio: np.ndarray, rate: float, key: np.ndarray | None = None,
    memory: Memory | None = None, last: bool = True,
) -> np.ndarray:  # fmt: skip
    """`run`, in Python."""
    if memory is not None:
        memory.turn = 0
    if settings["device"] == "Compressor2":
        out = run_compressor(settings, np.asarray(audio, dtype=np.float64), float(rate), key, memory, last)
    else:
        runner: Any = RUNNERS[settings["device"]]
        out = runner(settings, np.asarray(audio, dtype=np.float64), float(rate), memory)
    return np.ascontiguousarray(out, dtype=np.float32)
