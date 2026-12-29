"""Live's Drum Rack, played by the renderer: pads of one-shot samples, each through its own chain of devices.

    settings = drumrack.read(dev, describe)     # at import: what the rack holds, or None when it stays Live's
    audio = drumrack.render(settings, notes, frames=..., tempo=..., start_beat=..., rate=..., blobs=...)

A pad hears one note (or every note, when it holds a rack of its own), plays it on its instrument and sends the
sound through its devices and its fader; the rack is the sum of its pads. The instrument is Simpler playing one
sample from start to end ("1-Shot", trigger), which is what a drum pad is; the devices are the renderer's own
(`zpkt.daw.host`: plug-ins and zpkt.daw.native), so a pad with a device only Live has keeps the rack with Live
(`zpkt.daw.plan.hosted`).

What Simpler does was measured against Live on HW003's kick rack (27 December 2026: the sample player alone, at
ten velocities, three velocity amounts and four transpositions):

- **Level**: the Volume in dB, plus 0.4 dB for each step of velocity above 70 times "Vel > Vol" (so 45 % at
  velocity 100 is +5.4 dB and at 127 +10.3 dB).
- **Tone**: Simpler does not hand the file's samples on as they are. At the sample's own pitch each one comes out as
  five of the file's (`KERNEL`: -0.09 dB overall, -2.5 dB at the very top), exact to -149 dB.
- **Start**: on the first whole sample at or after the note's beat, from the sample's first sample (a beat that
  falls between samples does not shift the reading).
- **Pitch**: the sample read faster or slower: `KERNEL` first, then six-point Lagrange between the samples
  (-64 dB against Live two and five semitones down; -40 dB seven up, where Live also guards against aliasing).
- **Fade out**: a straight line over the last "Fade Out" milliseconds, whatever the pitch.
- **Snap**: the sample ends at a zero crossing before its end marker. Which one Live takes was seen on one sample
  only (it passed three small crossings for one with a swing above -46 dB on both sides); `_snapped` does that, and
  the song's check against Live's print says whether it held.

Not played here, so such a rack stays Live's: Classic and Slice modes, a filter, an LFO or a pitch envelope, warped
samples, more than one sample, a fade in, pan, choke groups and the rack's own returns. Two hits of one pad that
overlap: the later one cuts the earlier (not measured: HW003's hits do not overlap).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.daw import dsp
from zpkt.daw.model import Device, Pad, Played, Rack, Simpler

VERSION = 1  # of the sound this makes: a change to it throws away what the cache holds from racks

VELOCITY_DB = 0.4  # per step of velocity, at "Vel > Vol" 100 %
VELOCITY_ZERO = 70.0  # the velocity that plays at the Volume as set
KERNEL = (-0.0120397640, 0.0613491851, 0.8910009191, 0.0613491851, -0.0120397640)  # around each of the file's samples
SNAP_SWING = 0.005  # a crossing counts when the sample is this far from zero on both sides, within SNAP_REACH
SNAP_REACH = 3
CUT_SECONDS = 0.001  # the fade of a hit that the same pad's next hit cuts


def _v(elem: ET.Element, path: str, default: str = "") -> str:
    found = elem.find(path)
    if found is None:
        return default
    manual = found.find("Manual")
    return (manual if manual is not None else found).attrib.get("Value", default)


def _simpler(dev: ET.Element) -> Simpler | None:
    parts = dev.findall("Player/MultiSampleMap/SampleParts/MultiSamplePart")
    if len(parts) != 1:
        return None
    part = parts[0]
    plain = (
        _v(dev, "Globals/PlaybackMode") == "1"
        and _v(dev, "VolumeAndPan/OneShotEnvelope/SustainMode") == "0"
        and float(_v(dev, "VolumeAndPan/OneShotEnvelope/FadeInTime", "0")) == 0.0
        and all(_v(dev, f"{p}/IsOn", "false") == "false" for p in ("Filter", "Lfo", "Pitch/Envelope", "AuxEnv"))
        and all(_v(aux, "IsOn", "false") == "false" for aux in dev.findall("AuxLfos/*"))
        and _v(part, "SampleWarpProperties/IsWarped", "false") == "false"
        and all(
            float(_v(dev, p, "0")) == 0.0
            for p in (
                "VolumeAndPan/Panorama",
                "VolumeAndPan/PanoramaRnd",
                "VolumeAndPan/VolumeKeyScale",
                "VolumeAndPan/VolumeLfoAmount",
                "Pitch/PitchLfoAmount",
                "Globals/SpreadAmount",
            )
        )
        and float(_v(part, "Volume", "1")) == 1.0
        and float(_v(part, "Panorama", "0")) == 0.0
        and float(_v(part, "Detune", "0")) == 0.0
        and float(_v(part, "TuneScale", "100")) == 100.0
    )
    file = _v(part, "SampleRef/FileRef/Path")
    if not plain or not file:
        return None
    return {
        "file": file,
        "start": int(_v(part, "SampleStart", "0")),
        "end": int(_v(part, "SampleEnd", "0")),
        "root": int(_v(part, "RootKey", "60")),
        "transpose": float(_v(dev, "Pitch/TransposeKey", "0")) + float(_v(dev, "Pitch/TransposeFine", "0")) / 100.0,
        "volume_db": float(_v(dev, "VolumeAndPan/Volume", "0")),
        "velocity": float(_v(dev, "VolumeAndPan/VolumeVelScale", "0")),
        "fade_out_ms": float(_v(dev, "VolumeAndPan/OneShotEnvelope/FadeOutTime", "0")),
        "snap": _v(dev, "Player/Snap", "false") == "true",
    }


def switches(dev: ET.Element) -> dict[str, ET.Element]:
    """The automation targets of the pads' own switches, by id: the one envelope on a pad that `render` plays."""
    found = {}
    for branch in dev.findall("Branches/DrumBranch"):
        target = branch.find("MixerDevice/Speaker/AutomationTarget")
        if target is not None:
            found[target.attrib.get("Id", "")] = branch
    return found


def read(
    dev: ET.Element,
    describe: Callable[[ET.Element, int], Device],
    automated: dict[str, list[list[Any]]] | None = None,
) -> Rack | None:
    """What a Drum Rack holds, for `render`; None when it has something the renderer does not play. `describe` makes
    a pad's device into a device of the project (the importer's own way, so its plug-in states are kept).
    `automated` is the track's envelopes by target: a pad's switch that has one is kept as the pad's `switch`."""
    if dev.tag != "DrumGroupDevice" or dev.find("ReturnBranches/*") is not None:
        return None
    pads = []
    for branch in dev.findall("Branches/DrumBranch"):
        chain = branch.findall("DeviceChain/MidiToAudioDeviceChain/Devices/*")
        target = branch.find("MixerDevice/Speaker/AutomationTarget")
        drawn = (automated or {}).get(target.attrib.get("Id", "")) if target is not None else None
        if (_v(branch, "MixerDevice/Speaker", "true") != "true" and not drawn) or not chain:
            continue  # a pad that is switched off, or an empty one, makes no sound
        if _v(branch, "BranchInfo/ChokeGroup", "0") != "0" or float(_v(branch, "MixerDevice/Panorama", "0")) != 0.0:
            return None
        first = chain[0]
        if _v(first, "On", "true") != "true":
            continue
        played: Played = {}
        if first.tag == "OriginalSimpler":
            sample = _simpler(first)
            if sample is None:
                return None
            played["simpler"] = sample
        elif first.tag == "DrumGroupDevice":
            inside = read(first, describe)
            if inside is None:
                return None
            played["rack"] = inside
        else:
            return None
        pad: Pad = {
            "name": _v(branch, "Name/EffectiveName"),
            # Live counts the pads from the top: 128 less the number is the note; 0 is a pad that hears every note
            # and hands it on as it came (a rack inside the pad).
            "note": 128 - int(_v(branch, "BranchInfo/ReceivingNote", "0"))
            if _v(branch, "BranchInfo/ReceivingNote", "0") != "0"
            else None,
            "plays": int(_v(branch, "BranchInfo/SendingNote", "60")),
            "volume": float(_v(branch, "MixerDevice/Volume", "1")),
            **played,
            "devices": [made for i, d in enumerate(chain[1:], 1) if (made := describe(d, i))["on"]],
        }
        if drawn:
            pad["switch"] = [p[:2] for p in drawn]  # switched off and on as the song goes: [beat, on]
        pads.append(pad)
    return {"pads": pads}


def devices(settings: Rack) -> list[Device]:
    """Every device the rack's pads have, the racks inside included."""
    out = []
    for pad in settings["pads"]:
        out += pad["devices"]
        if pad.get("rack"):
            out += devices(pad["rack"])
    return out


def files(settings: Rack) -> list[str]:
    """The sample files the rack plays."""
    out = []
    for pad in settings["pads"]:
        if pad.get("simpler"):
            out.append(pad["simpler"]["file"])
        if pad.get("rack"):
            out += files(pad["rack"])
    return out


def _between(sample: np.ndarray, where: np.ndarray) -> np.ndarray:
    """The sample between its samples, at the positions `where`: Lagrange through the six around each."""
    out = np.zeros((sample.shape[0], len(where)))
    base = np.floor(where).astype(int)
    frac = where - base
    points = range(-2, 4)
    for j in points:
        weight = np.ones(len(where))
        for m in points:
            if m != j:
                weight *= (frac - m) / (j - m)
        at = base + j
        inside = (at >= 0) & (at < sample.shape[1])
        out[:, inside] += sample[:, at[inside]] * weight[inside]
    return out


def _snapped(sample: np.ndarray, end: int) -> int:
    """Where a sample with Snap on ends: the last crossing of zero at or before `end` with a real swing."""
    left = sample[0]
    for i in range(min(end, len(left) - 1), SNAP_REACH, -1):
        before, after = left[i - SNAP_REACH : i], left[i : i + SNAP_REACH + 1]
        if (before.min() <= -SNAP_SWING and after.max() >= SNAP_SWING and left[i - 1] < 0 <= left[i]) or (
            before.max() >= SNAP_SWING and after.min() <= -SNAP_SWING and left[i - 1] > 0 >= left[i]
        ):
            return i
    return end


_samples: dict[str, tuple[np.ndarray, int]] = {}


def _sample(file: str) -> tuple[np.ndarray, int]:
    if file not in _samples:
        import soundfile as sf

        audio, rate = sf.read(file, dtype="float64", always_2d=True)
        audio = audio.T
        _samples[file] = (np.vstack([audio, audio]) if audio.shape[0] == 1 else audio[:2], int(rate))
    return _samples[file]


def simpler(settings: Simpler, notes: Sequence[Sequence[float]], frames: int, tempo: float, rate: int) -> np.ndarray:
    """The pad's sample at every note: (pitch, beat from the first frame, length, velocity)."""
    whole, its_rate = _sample(settings["file"])
    if dsp.lib():
        return dsp.simpler(settings, whole, its_rate, notes, frames, tempo, rate)
    end = min(settings["end"], whole.shape[1] - 1)
    if settings["snap"]:
        end = _snapped(whole, end)
    sample = np.stack([np.convolve(side, KERNEL, "same") for side in whole[:, settings["start"] : end + 1]])
    out = np.zeros((2, frames))
    per_beat = 60.0 / tempo * rate
    fade = round(settings["fade_out_ms"] / 1000.0 * rate)
    cut = max(1, round(CUT_SECONDS * rate))
    starts = sorted((start * per_beat, pitch, velocity) for pitch, start, _length, velocity in notes)
    for n, (at, pitch, velocity) in enumerate(starts):
        step = 2.0 ** ((settings["transpose"] + pitch - settings["root"]) / 12.0) * its_rate / rate
        first = int(np.ceil(at - 1e-6))  # as a clip's edge: the first whole sample at or after the beat
        count = int(np.ceil(sample.shape[1] / step))
        if first >= frames or first + count <= 0 or count <= 0:
            continue
        hit = sample[:, :count].copy() if step == 1.0 else _between(sample, np.arange(count) * step)
        if fade:
            line = np.clip((count - np.arange(count)) / fade, 0.0, 1.0)
            hit *= line
        if n + 1 < len(starts):  # the pad's next hit takes the voice
            left = int(np.ceil(starts[n + 1][0] - 1e-6)) - first
            if left < count:
                hit = hit[:, : left + cut]
                hit[:, left:] *= np.linspace(1.0, 0.0, hit.shape[1] - left, endpoint=False)
        level = settings["volume_db"] + settings["velocity"] * VELOCITY_DB * (round(velocity) - VELOCITY_ZERO)
        hit = hit[:, max(0, -first) : frames - first]  # it may have begun before the first frame
        first = max(0, first)
        out[:, first : first + hit.shape[1]] += hit * 10.0 ** (level / 20.0)
    return out


def open_pads(settings: Rack, blobs: Path, rate: int) -> list[dict[str, Any]]:
    """Every pad's devices loaded (`host.load_device`; `host.settle` makes them ready), pad by pad as `render`
    wants them: {"devices": [...], "rack": the same for a rack inside the pad, or None}."""
    from zpkt.daw import host

    return [
        {
            "devices": [host.load_device(device, blobs, rate) for device in pad["devices"]],
            "rack": open_pads(pad["rack"], blobs, rate) if pad.get("rack") else None,
        }
        for pad in settings["pads"]
    ]


def hosted(opened: list[dict[str, Any]]) -> list[Any]:
    """Every open device of `open_pads`, the racks inside included."""
    out = []
    for pad in opened:
        out += pad["devices"]
        if pad["rack"]:
            out += hosted(pad["rack"])
    return out


def render(
    settings: Rack,
    notes: Sequence[Sequence[float]],
    *,
    frames: int,
    tempo: float,
    start_beat: float,
    rate: int,
    blobs: Path,
    opened: list[dict[str, Any]] | None = None,
    since: int = 0,
    held: dict[Any, Any] | None = None,
) -> np.ndarray:
    """The rack's sound for these notes: every pad that hears one, through its devices and fader, summed. The pads
    run at once, a thread each. `opened` is the pads' devices open already (`open_pads`); without it they are
    opened and closed here. Only what comes from frame `since` on is answered, and what the samples made of the frames
    before is in `held` for the next time, when the same notes are asked for a little further (zpkt.daw.first)."""
    from zpkt.daw import host

    own, held = opened is None, {} if held is None else held
    if opened is None:
        opened = open_pads(settings, blobs, rate)
        host.settle(hosted(opened))

    def played(k: int, pad: Pad, mine: Sequence[Sequence[float]]) -> np.ndarray:
        made, done = held.get(k) or (np.zeros((2, 0)), 0)
        if made.shape[1] < frames:
            made = np.concatenate([made[:, :done], np.zeros((2, max(frames, 2 * done) - done))], axis=1)
        if done < frames:
            gone = done / rate * tempo / 60.0
            later = [(pitch, start - gone, length, vel) for pitch, start, length, vel in mine]
            made[:, done:frames] = simpler(pad["simpler"], later, frames - done, tempo, rate)
        held[k] = made, max(done, frames)
        return made[:, :frames]

    def sound(both: tuple[int, Pad, dict[str, Any]]) -> np.ndarray | None:
        k, pad, its = both
        if pad["note"] is None:
            mine = list(notes)
        else:
            mine = [(pad["plays"], start, length, vel) for pitch, start, length, vel in notes if pitch == pad["note"]]
        if not mine:
            return None
        if pad.get("rack"):
            audio = render(
                pad["rack"], mine, frames=frames, tempo=tempo, start_beat=start_beat, rate=rate, blobs=blobs,
                opened=its["rack"], held=held.setdefault(k, {}),
            )  # fmt: skip
        else:
            audio = played(k, pad, mine)
        for device, fx in zip(pad["devices"], its["devices"], strict=True):
            audio = host.play(fx, device, audio, frames=frames, rate=rate, tempo=tempo, start_beat=start_beat)
        if pad.get("switch"):  # the pad's own switch with an envelope: faded as a track's is (native.mixer_gains)
            from zpkt.daw import native

            gains = native.mixer_gains({"on": pad["switch"]}, pad["volume"], 0.0, frames, rate, tempo, start_beat)
            return np.asarray(np.asarray(audio[:, since:], dtype=np.float64) * gains[:, since:])
        return np.asarray(np.asarray(audio[:, since:], dtype=np.float64) * pad["volume"])

    out = np.zeros((2, frames - since))
    try:
        for made in host.together(sound, list(zip(range(len(opened)), settings["pads"], opened, strict=True))):
            if made is not None:  # summed in the pads' own order, whichever was done first
                out += made
    finally:
        if own:
            for fx in hosted(opened):
                fx.close()
    return out
