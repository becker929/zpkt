"""Made-up kits and sounds for zpkt.engine's tests: a Drum Rack preset written here (gzipped XML shaped as Live's),
WAVs generated here, and a tiny stand-in for MotL's engine. Nothing of Live's library is read or kept."""

from __future__ import annotations

import gzip
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

BUILD_MACHINE = "/Volumes/data/tmp/trunk/Core Library"  # where Live's presets say their samples are: not here


def wav(path: Path, seconds: float = 0.05, rate: int = 48000, channels: int = 1, hz: float = 220.0) -> Path:
    """A short decaying tone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(seconds * rate)) / rate
    x = 0.5 * np.sin(2 * np.pi * hz * t) * np.exp(-t * 20)
    sf.write(str(path), np.repeat(x[:, None], channels, axis=1), rate, subtype="FLOAT")
    return path


def _v(parent: ET.Element, tag: str, value: object) -> ET.Element:
    return ET.SubElement(parent, tag, Value=str(value))


def _range(parent: ET.Element, tag: str, lo: int, hi: int) -> None:
    r = ET.SubElement(parent, tag)
    _v(r, "Min", lo)
    _v(r, "Max", hi)


def _fileref(parent: ET.Element, rel: str) -> None:
    ref = ET.SubElement(parent, "FileRef")
    _v(ref, "RelativePathType", 5)
    _v(ref, "RelativePath", rel)
    _v(ref, "Path", f"{BUILD_MACHINE}/{rel}")
    _v(ref, "LivePackName", "Core Library")


def _preset(parent: ET.Element, tag: str, kind: str = "AbletonDevicePreset", user: str = "") -> ET.Element:
    """A device preset in a chain; the device element."""
    p = ET.SubElement(parent, kind)
    device = ET.SubElement(ET.SubElement(p, "Device"), tag, Id="0")
    _v(device, "UserName", user)
    return device


def _manual(parent: ET.Element, path: str, value: object) -> None:
    """A parameter as Live stores it: path/Manual Value=..."""
    e = parent
    for tag in path.split("/"):
        e = ET.SubElement(e, tag)
    _v(e, "Manual", value)


def mixer(parent: ET.Element, volume: float = 1.0, pan: float = 0.0) -> None:
    """A chain's mixer, as a pad's or a rack chain's MixerPreset holds it: Volume is a linear gain."""
    device = _preset(ET.SubElement(parent, "MixerPreset"), "AudioBranchMixerDevice")
    _manual(device, "Volume", volume)
    _manual(device, "Panorama", pan)


def simpler(parent: ET.Element, parts: list[dict[str, Any]], user: str = "", **own: float) -> None:
    """A Simpler with multisample parts: {"name", "rel", "keys": (lo, hi), "vels": (lo, hi), "start", "end", "frames",
    "root", "detune", "volume", "pan"}; `own`: its transpose, fine (cents), volume (dB) and pan."""
    device = _preset(parent, "OriginalSimpler", user=user)
    sp = ET.SubElement(ET.SubElement(ET.SubElement(device, "Player"), "MultiSampleMap"), "SampleParts")
    for path, k in (("Pitch/TransposeKey", "transpose"), ("Pitch/TransposeFine", "fine"),
                    ("VolumeAndPan/Volume", "volume"), ("VolumeAndPan/Panorama", "pan")):  # fmt: skip
        if k in own:
            _manual(device, path, own[k])
    for i, part in enumerate(parts):
        e = ET.SubElement(sp, "MultiSamplePart", Id=str(i))
        _v(e, "Name", part["name"])
        _range(e, "KeyRange", *part.get("keys", (0, 127)))
        _range(e, "VelocityRange", *part.get("vels", (1, 127)))
        _v(e, "RootKey", part.get("root", 60))
        _v(e, "Detune", part.get("detune", 0))
        _v(e, "TuneScale", 100)
        _v(e, "Volume", part.get("volume", 1))
        _v(e, "Panorama", part.get("pan", 0))
        frames = part.get("frames", 2400)
        _v(e, "SampleStart", part.get("start", 0))
        _v(e, "SampleEnd", part.get("end", frames - 1))
        ref = ET.SubElement(e, "SampleRef")
        _fileref(ref, part["rel"])
        _v(ref, "DefaultDuration", frames)


def pad(
    rack: ET.Element,
    pitch: int,
    *,
    choke: int = 0,
    sending: int = 60,
    parts: list[dict[str, Any]] | None = None,
    drum_cell: str | None = None,
    synth: str | None = None,
    effects: tuple[str, ...] = (),
    user: str = "",
    pad_mixer: tuple[float, float] | None = None,
    chain_mixer: tuple[float, float] | None = None,
    player: dict[str, float] | None = None,
) -> None:
    """One pad of the Drum Rack preset `rack` (its BranchPresets), on `pitch`, its instrument inside an Instrument
    Rack as Live's Core Library kits have it. `pad_mixer` and `chain_mixer`: (linear volume, pan) of the pad's chain
    and of the Instrument Rack's chain inside it; `player`: the Simpler's or Drum Sampler's own settings."""
    branch = ET.SubElement(rack, "DrumBranchPreset", Id="0")
    _v(branch, "Name", "")
    presets = ET.SubElement(branch, "DevicePresets")
    group = ET.SubElement(presets, "GroupDevicePreset")
    _v(ET.SubElement(ET.SubElement(group, "Device"), "InstrumentGroupDevice", Id="0"), "UserName", user)
    chain = ET.SubElement(ET.SubElement(group, "BranchPresets"), "InstrumentBranchPreset")
    inner = ET.SubElement(chain, "DevicePresets")
    zone = ET.SubElement(chain, "ZoneSettings")
    _range(zone, "KeyRange", 0, 127)
    _range(zone, "VelocityRange", 1, 127)
    if chain_mixer is not None:
        mixer(chain, *chain_mixer)
    if pad_mixer is not None:
        mixer(branch, *pad_mixer)
    if parts is not None:
        simpler(inner, parts, **(player or {}))
    if drum_cell is not None:
        device = _preset(inner, "DrumCell")
        _fileref(ET.SubElement(ET.SubElement(ET.SubElement(device, "UserSample"), "Value"), "SampleRef"), drum_cell)
        for tag, k in (("Voice_Transpose", "transpose"), ("Voice_Detune", "detune"), ("Volume", "volume"),
                       ("Pan", "pan")):  # fmt: skip
            if k in (player or {}):
                _manual(device, tag, (player or {})[k])
    if synth is not None:
        _preset(inner, synth)
    for fx in effects:
        _preset(inner, fx)
    zs = ET.SubElement(branch, "ZoneSettings")
    _v(zs, "ReceivingNote", 128 - pitch)  # as Live stores it
    _v(zs, "SendingNote", sending)
    _v(zs, "ChokeGroup", choke)


def drum_rack(wrapped: bool = False) -> tuple[ET.Element, ET.Element]:
    """An empty kit preset: (its root, the Drum Rack's BranchPresets). `wrapped`: inside an Instrument Rack with a
    Saturator after it, as some of Live's kits are."""
    root = ET.Element("Ableton", MajorVersion="5", MinorVersion="12.0_12402")
    top = ET.SubElement(root, "GroupDevicePreset")
    if not wrapped:
        ET.SubElement(ET.SubElement(top, "Device"), "DrumGroupDevice", Id="0")
        return root, ET.SubElement(top, "BranchPresets")
    ET.SubElement(ET.SubElement(top, "Device"), "InstrumentGroupDevice", Id="0")
    branch = ET.SubElement(ET.SubElement(top, "BranchPresets"), "InstrumentBranchPreset")
    presets = ET.SubElement(branch, "DevicePresets")
    inner = ET.SubElement(presets, "GroupDevicePreset")
    ET.SubElement(ET.SubElement(inner, "Device"), "DrumGroupDevice", Id="0")
    _preset(presets, "Saturator")
    return root, ET.SubElement(inner, "BranchPresets")


def save(root: ET.Element, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(ET.tostring(root, xml_declaration=True, encoding="UTF-8")))
    return path


def library(tmp: Path, name: str = "Test Core Kit", wrapped: bool = False) -> Path:
    """A library folder with one kit, `name`, and its samples: a kick of four velocity layers on keys 60-61 (the
    layer for velocity 100 at key 60 is "kick-hard"), a closed and an open hat in one choke group, a clap in a Drum
    Sampler, a pad that plays Operator, and a snare with a Saturator after it."""
    lib = tmp / "Core Library"
    drums = "Samples/Drums"
    for n in ("kick-soft", "kick-hard", "kick-low-hard", "closed", "open", "clap", "snare"):
        wav(lib / drums / f"{n}.wav")
    root, rack = drum_rack(wrapped)
    pad(
        rack,
        36,
        user="Bass Drum",
        parts=[
            {"name": "Kick Soft", "rel": f"{drums}/kick-soft.wav", "keys": (60, 60), "vels": (1, 63)},
            {"name": "Kick Low Hard", "rel": f"{drums}/kick-low-hard.wav", "keys": (61, 61), "vels": (64, 127)},
            {"name": "Kick Hard", "rel": f"{drums}/kick-hard.wav", "keys": (60, 60), "vels": (64, 127)},
            {"name": "Kick Hard 2", "rel": f"{drums}/kick-soft.wav", "keys": (60, 60), "vels": (90, 127)},
        ],
    )
    pad(rack, 42, choke=1, user="Closed Hat", parts=[{"name": "Closed", "rel": f"{drums}/closed.wav"}])
    pad(
        rack,
        46,
        choke=1,
        user="Open Hat",
        parts=[{"name": "Open", "rel": f"{drums}/open.wav", "start": 100, "end": 1999}],
    )
    pad(rack, 39, user="Clap", drum_cell=f"{drums}/clap.wav")
    pad(rack, 37, user="Zap", synth="Operator")
    pad(rack, 38, user="Snare", parts=[{"name": "Snare", "rel": f"{drums}/snare.wav"}], effects=("Saturator",))
    save(root, lib / "Racks" / "Drum Racks" / "Drum Machines" / f"{name}.adg")
    return lib


ENGINE = textwrap.dedent(
    '''
    """A stand-in for MotL's song: reads tempo, bars and bounce from the project, checks its samples and clips
    exist, and writes a tone of the right length to MIX and each STEM (silence for a track named "quiet")."""
    import math, os, struct, sys

    args = sys.argv[1:]
    if len(args) < 2 or len(args) % 2:
        print("usage: engine PROJECT MIX [TRACK STEM]..."); sys.exit(2)
    lines = [l.split() for l in open(args[0]).read().splitlines() if l.strip() and not l.startswith("#")]
    words = {l[0]: l for l in lines}
    tracks = [l[1] for l in lines if l[0] == "track"]
    for l in lines:
        if l[0] in ("sample", "clip") and not os.path.exists(os.path.join(os.path.dirname(args[0]), l[3])):
            print("bad " + l[0]); sys.exit(1)
    h = round(float(words["tempo"][1]) * 100)
    bars = int(words["bars"][1])
    first, last = (int(words["bounce"][1]), int(words["bounce"][2])) if "bounce" in words else (1, bars)
    frame = lambda beat: beat * 1000 * 288000 // h
    n = frame(4 * last) - frame(4 * (first - 1))
    for track, out in [("mix", args[1])] + list(zip(args[2::2], args[3::2])):
        if track != "mix" and track not in tracks + ["space", "echo"]:
            print("no track " + track); sys.exit(1)
        level = 0.0 if track == "quiet" else 0.25
        body = b"".join(struct.pack("<ff", s, s) for s in (level * math.sin(i * 0.05) for i in range(n)))
        head = b"RIFF" + struct.pack("<I", 36 + len(body)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 3, 2, 48000, 48000 * 8, 8, 32)
        open(out, "xb").write(head + b"data" + struct.pack("<I", len(body)) + body)
    print("wrote %d frames" % n)
    '''
)


def engine(tmp: Path) -> list[str]:
    """The stand-in engine's command."""
    script = tmp / "fake_engine.py"
    script.write_text(ENGINE)
    return [sys.executable, "-I", str(script)]
