"""Live's Drum Rack presets read for the engine: each pad's pitch and the one sample it plays.

A kit is a Drum Rack preset (an .adg file: gzipped XML) in Live's Core Library, found by the name Live's browser gives
it (zpkt.ableton_live.steps.kits): "909 Core Kit" is `Racks/Drum Racks/Drum Machines/909 Core Kit.adg` under the library.
The library is the Core Library inside the rig's Live app (zpkt.ableton_live.config: live_app), or folders the caller names.

    kit = kits.resolve("909 Core Kit")          # Kit: its pads by pitch, what was left out
    kit.pads[36].sample.source                  # .../Samples/Multisamples/Drum Machines/909/Kick 909 Tune11.wav
    kit.chokes([36, 42, 46])                    # [[42, 46]]: the pads of one choke group among those pitches

**A pad's pitch.** Each pad (a DrumBranchPreset) has ZoneSettings/ReceivingNote, which Live stores as 128 minus the
pitch: the 909 Core Kit's kick has 92, its rim shot 91, its clap 89, its closed hat 86 and its open hat 82, which
are 36, 37, 39, 42 and 46, where Live plays them (contrib/docs/techniques/bass-from-perc-loop.md: "kick 36, clap 39,
closed hat 42") and where General MIDI puts those sounds. A pad's ChokeGroup (0: none) is Live's choke: the pads of
one group cut each other off, as the 909's closed and open hats do.

**The sample a pad plays.** The pad sends its SendingNote (60, C3, on all but a handful of pads) to the instrument in
its chain. Of that instrument's sample zones, through any Instrument Rack inside the pad and in the order of the
file, the first whose key range holds that note and whose velocity range holds 100 is the pad's sample: the zone
Live plays for a note of velocity 100. A Simpler or a Sampler has one zone per multisample part; a Drum Sampler
(DrumCell) has one sample for every key and velocity. When no zone holds the note, the first that holds velocity 100
at any key is taken, then the first zone at all, and the kit says so. A zone's sample start and end are kept: the
sample is cut to them when it is converted.

**Where the file is.** The paths in the preset are relative to the library the kit came from (the absolute paths in
it are Ableton's build machine's), so a sample is looked for under each library, beside the preset, then at its
absolute path.

**A pad's tune, volume and pan** (`Pad.tune`, `Pad.volume_db`, `Pad.pan`; MotL's `song` plays them as `pad` lines)
are the sums of what the preset sets on the way from the pad to its sample:

- the pad's chain mixer (DrumBranchPreset/MixerPreset: Volume, a linear gain; Panorama), and the mixer of each
  Instrument Rack chain inside it that answers the pad's note (the 909 Core Kit's closed hat is at -4 dB there);
- the sample player: a Simpler's or Sampler's Pitch/TransposeKey and TransposeFine (cents), VolumeAndPan/Volume (dB)
  and Panorama (the 909 Core Kit's Simplers are at -8.56 dB, its toms and cymbals at -12); a Drum Sampler's
  Voice_Transpose, Voice_Detune (GUESS: cents), Volume (dB) and Pan;
- the zone that plays: (the note it is sent - its RootKey) times TuneScale / 100, Detune (cents), Volume (a linear
  gain) and Panorama.

Volumes are added in dB and tunings in semitones, as Live stacks them. Pans are added and clamped to -1..1: a GUESS
of how Live's chain pans and a sampler's pan combine (every pad of the 909 and 808 Core Kits pans 0, so it has not
mattered yet).

**What is left out, and listed (`Kit.left_out`):** the rest of each pad's own processing (its sampler's envelopes,
filter, LFOs and velocity response, its chain's sends, and its MIDI and audio effects), a kit's effects around its
Drum Rack, a pad that plays a synthesizer and not a sample (it is silent), and the layers of a pad that plays more
than one sample at once (the first is played).
"""

from __future__ import annotations

import gzip
import hashlib
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from zpkt.ableton_live import config

KITS_FOLDER = Path("Racks") / "Drum Racks"
VELOCITY = 100  # the note velocity a pad's sample is chosen for
DEFAULT_SENDING_NOTE = 60  # C3: what a pad sends to its instrument unless it says otherwise
SAMPLERS = ("OriginalSimpler", "MultiSampler")  # zones: MultiSamplePart, with key and velocity ranges
DRUM_SAMPLER = "DrumCell"  # Live 12's Drum Sampler: one sample
INSTRUMENT_RACK = "InstrumentGroupDevice"
DRUM_RACK = "DrumGroupDevice"
MIXERS = ("AudioBranchMixerDevice", "MidiBranchMixerDevice")  # a chain's own mixer: part of every chain
# Live's names for the device tags a kit holds, so a list of what was left out reads as Live shows it.
NAMES = {
    "OriginalSimpler": "Simpler",
    "MultiSampler": "Sampler",
    "DrumCell": "Drum Sampler",
    "InstrumentGroupDevice": "Instrument Rack",
    "AudioEffectGroupDevice": "Audio Effect Rack",
    "MidiEffectGroupDevice": "MIDI Effect Rack",
    "Eq8": "EQ Eight",
    "ChannelEq": "Channel EQ",
    "FilterEQ3": "EQ Three",
    "GlueCompressor": "Glue Compressor",
    "Compressor2": "Compressor",
    "StereoGain": "Utility",
    "MidiPitcher": "Pitch",
    "MidiVelocity": "Velocity",
    "MidiNoteLength": "Note Length",
    "MidiScale": "Scale",
    "MidiChord": "Chord",
    "MidiArpeggiator": "Arpeggiator",
    "InstrumentVector": "Wavetable",
    "InstrumentMeld": "Meld",
    "UltraAnalog": "Analog",
    "MxDeviceInstrument": "Max for Live instrument",
    "MxDeviceMidiEffect": "Max for Live MIDI effect",
    "MxDeviceAudioEffect": "Max for Live audio effect",
    "DrumBuss": "Drum Buss",
    "Redux2": "Redux",
    "Chorus2": "Chorus-Ensemble",
    "AutoFilter2": "Auto Filter",
    "MultibandDynamics": "Multiband Dynamics",
}
INSTRUMENTS = (
    "Operator", "Drift", "InstrumentVector", "InstrumentMeld", "UltraAnalog", "Collision", "StringStudio",
    "Tension", "LoungeLizard", "InstrumentImpulse", "MxDeviceInstrument", "PluginDevice", "AuPluginDevice",
)  # fmt: skip
ALWAYS_IGNORED = (
    "each pad's own processing but its tuning, volume and pan: its sampler's envelopes, filter, LFOs and velocity "
    "response, and its chain's sends"
)
SILENT_DB = -70.0  # the engine's silence: a pad or a fader at or under it plays nothing


class KitError(LookupError):
    """A kit that is not there, or a file that is not a Drum Rack preset."""


@dataclass(frozen=True)
class Sample:
    """A sample file in the library, and the frames of it a zone plays (in the file's own rate)."""

    source: Path
    start: int = 0
    end: int | None = None  # the last frame played; None: to the end of the file

    @property
    def trimmed(self) -> bool:
        return self.start > 0 or self.end is not None

    def file_name(self) -> str:
        """The converted file's name: the source's name made safe for a project line (no spaces), and eight hex
        digits of the source's path, size, time and the frames played, so a changed source is converted again."""
        try:
            st = self.source.stat()
            stamp = f"{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            stamp = "missing"
        key = f"{self.source}|{stamp}|{self.start}|{self.end}"
        digest = hashlib.sha1(key.encode()).hexdigest()[:8]
        stem = re.sub(r"[^a-z0-9_-]+", "-", self.source.stem.lower()).strip("-")[:40] or "sample"
        return f"{stem}-{digest}.wav"


@dataclass
class Pad:
    """One pad: its pitch, a name for people, the sample it plays (None: silent), its choke group, and its tuning
    (semitones), volume (dB) and pan (-1..1) as the preset sets them on the way to the sample."""

    pitch: int
    name: str
    sample: Sample | None
    choke: int = 0
    notes: list[str] = field(default_factory=list)  # what of this pad is not played, in words
    tune: float = 0.0
    volume_db: float = 0.0
    pan: float = 0.0


@dataclass
class Kit:
    name: str
    file: Path
    pads: dict[int, Pad]
    ignored: list[str] = field(default_factory=list)  # what of the whole kit is not played; a pad's is its own

    def chokes(self, pitches: Iterable[int]) -> list[list[int]]:
        """The choke groups among `pitches`: each a sorted list of two or more pitches whose pads share a group.
        A group of one is left out (nothing to cut off); at most 8 pitches a group, as the engine takes."""
        groups: dict[int, list[int]] = {}
        for p in sorted(set(pitches)):
            pad = self.pads.get(p)
            if pad is not None and pad.choke:
                groups.setdefault(pad.choke, []).append(p)
        return [g[:8] for _, g in sorted(groups.items()) if len(g) >= 2]

    def left_out(self, pitches: Iterable[int]) -> list[str]:
        """What of the kit is not played, in words: the kit's own, then each of `pitches`' pads'."""
        pads = [self.pads[p] for p in sorted(set(pitches)) if p in self.pads]
        return [*self.ignored, *(f"pad {pad.pitch} ({pad.name}): {n}" for pad in pads for n in pad.notes)]

    def summary(self, pitches: Iterable[int]) -> dict[str, object]:
        """For build.json: the file, and the name and sample of each of `pitches`' pads (None: the kit has none)."""
        out: dict[str, object] = {}
        for p in sorted(set(pitches)):
            pad = self.pads.get(p)
            if pad is None:
                out[str(p)] = None
                continue
            out[str(p)] = {
                "name": pad.name,
                "sample": str(pad.sample.source) if pad.sample else None,
                **({"frames": [pad.sample.start, pad.sample.end]} if pad.sample and pad.sample.trimmed else {}),
                **({"choke": pad.choke} if pad.choke else {}),
                **{
                    k: round(v, 3) for k, v in (("tune", pad.tune), ("volume_db", pad.volume_db), ("pan", pad.pan)) if v
                },
            }
        return {"file": str(self.file), "pads": out}


# ---- finding a kit --------------------------------------------------------------------------------------------------


def core_library() -> Path:
    """The Core Library inside the rig's Live app: the rig's live_app is a path to the app or its name in
    /Applications (as zpkt.app.songs.live_app_dir reads it)."""
    app = Path(config.rig().live_app)
    app = app if app.is_absolute() else Path("/Applications") / f"{app.name.removesuffix('.app')}.app"
    return app / "Contents" / "App-Resources" / "Core Library"


def find(name: str, libraries: Sequence[Path]) -> Path:
    """The preset of the kit called `name` (with or without ".adg"; any case): under each library's
    Racks/Drum Racks, in the order of `libraries`, then of the folders' names. A path to an .adg file is itself."""
    given = Path(name).expanduser()
    if given.suffix.lower() == ".adg" and given.is_file():
        return given
    want = name.strip().removesuffix(".adg").lower()
    for library in libraries:
        folder = library / KITS_FOLDER
        if not folder.is_dir():
            continue
        for f in sorted(folder.rglob("*.adg")):
            if f.stem.lower() == want:
                return f
    where = ", ".join(str(lib / KITS_FOLDER) for lib in libraries) or "no library"
    raise KitError(f"no kit called {name!r} in {where}")


def resolve(name: str, libraries: Sequence[Path] | None = None) -> Kit:
    """The kit called `name`, read from its preset; KitError when there is none."""
    libs = list(libraries) if libraries else [core_library()]
    path = find(name, libs)
    return read(path, libs, name=name)


# ---- reading a preset -----------------------------------------------------------------------------------------------


def _int(e: ET.Element | None, path: str, default: int) -> int:
    found = None if e is None else e.find(path)
    if found is None:
        return default
    try:
        return int(float(found.get("Value", default)))
    except ValueError:
        return default


def _float(e: ET.Element | None, path: str, default: float) -> float:
    found = None if e is None else e.find(path)
    if found is None:
        return default
    try:
        value = float(found.get("Value", default))
    except ValueError:
        return default
    return value if math.isfinite(value) else default


def _db(gain: float) -> float:
    """A linear gain (Live's mixer Volume, a zone's Volume) in dB; the engine's silence for 0."""
    return 20.0 * math.log10(gain) if gain > 0 else SILENT_DB


def _text(e: ET.Element | None, path: str) -> str:
    found = None if e is None else e.find(path)
    return "" if found is None else str(found.get("Value", "")).strip()


def _kids(e: ET.Element | None, path: str) -> list[ET.Element]:
    """The children of `e`'s element at `path`, in order; [] when there is none."""
    found = None if e is None else e.find(path)
    return [] if found is None else list(found)


def _device(preset: ET.Element) -> ET.Element | None:
    """The device a preset holds (its Device element's one child)."""
    holder = preset.find("Device")
    return holder[0] if holder is not None and len(holder) else None


def _name(tag: str) -> str:
    return NAMES.get(tag, tag)


def read(path: Path, libraries: Sequence[Path], name: str | None = None) -> Kit:
    """The kit in the Drum Rack preset at `path`; its samples are looked for under `libraries`."""
    try:
        root = ET.fromstring(gzip.decompress(path.read_bytes()))
    except (OSError, EOFError, gzip.BadGzipFile, ET.ParseError) as exc:
        raise KitError(f"{path.name}: not a Drum Rack preset (gzipped XML): {exc}") from exc
    top = root.find("GroupDevicePreset")
    if top is None:
        raise KitError(f"{path.name}: not a rack preset (no GroupDevicePreset)")
    kit = Kit(name=name or path.stem, file=path, pads={}, ignored=[ALWAYS_IGNORED])
    rack = _drum_rack(top, kit.ignored)
    if rack is None:
        raise KitError(f"{path.name}: no Drum Rack in it")
    finder = _Finder(libraries, path)
    for branch in _kids(rack, "BranchPresets"):
        if branch.tag != "DrumBranchPreset":
            continue
        pad = _pad(branch, finder)
        if pad is None:
            continue
        if pad.pitch in kit.pads:  # Live plays one pad a note; the first in the file is kept
            kit.ignored.append(f"pad {pad.pitch} ({pad.name}): a second pad on the same note")
            continue
        kit.pads[pad.pitch] = pad
    return kit


def _drum_rack(preset: ET.Element, ignored: list[str]) -> ET.Element | None:
    """The preset of the Drum Rack that plays: the preset itself, or the first one inside an Instrument Rack's
    chains (Live's kits that wrap a Drum Rack with effects). What is around it is listed in `ignored`."""
    device = _device(preset)
    if device is None:
        return None
    if device.tag == DRUM_RACK:
        return preset
    if device.tag != INSTRUMENT_RACK:
        return None
    branches = _kids(preset, "BranchPresets")
    for i, branch in enumerate(branches):
        presets = _kids(branch, "DevicePresets")
        for j, inner in enumerate(presets):
            found = _drum_rack(inner, ignored)
            if found is None:
                continue
            around = [_name(d.tag) for k, p in enumerate(presets) if k != j and (d := _device(p)) is not None]
            if around:
                ignored.append("the kit's own effects around its Drum Rack: " + ", ".join(around))
            if len(branches) > 1:
                ignored.append(f"the kit is a rack of {len(branches)} chains: chain {i + 1}'s Drum Rack is played")
            return found
    return None


class Level(NamedTuple):
    """Tuning (semitones), volume (dB) and pan (-1..1), as they add up on the way from a pad to its sample."""

    tune: float = 0.0
    volume_db: float = 0.0
    pan: float = 0.0

    def __add__(self, other: object) -> Level:
        if not isinstance(other, Level):
            return NotImplemented
        return Level(self.tune + other.tune, self.volume_db + other.volume_db, self.pan + other.pan)


def _mixer(preset: ET.Element) -> Level:
    """A chain's mixer (its MixerPreset): Volume is a linear gain, Panorama -1..1."""
    mixer = preset.find("MixerPreset/AbletonDevicePreset/Device/AudioBranchMixerDevice")
    return Level(0.0, _db(_float(mixer, "Volume/Manual", 1.0)), _float(mixer, "Panorama/Manual", 0.0))


def _player(device: ET.Element) -> Level:
    """A sample player's own tuning, volume and pan: a Simpler's or a Sampler's, or a Drum Sampler's."""
    if device.tag == DRUM_SAMPLER:
        tune = _float(device, "Voice_Transpose/Manual", 0.0) + _float(device, "Voice_Detune/Manual", 0.0) / 100.0
        return Level(tune, _float(device, "Volume/Manual", 0.0), _float(device, "Pan/Manual", 0.0))
    tune = _float(device, "Pitch/TransposeKey/Manual", 0.0) + _float(device, "Pitch/TransposeFine/Manual", 0.0) / 100.0
    volume = _float(device, "VolumeAndPan/Volume/Manual", 0.0)
    return Level(tune, volume, _float(device, "VolumeAndPan/Panorama/Manual", 0.0))


@dataclass
class _Zone:
    name: str
    sample: Sample | None
    keys: tuple[int, int]
    velocities: tuple[int, int]
    missing: str = ""  # the file the preset names, when it is not there
    level: Level = field(default_factory=Level)  # the chains', the player's and the zone's own, for the pad's note


@dataclass
class _Chain:
    """What a pad's chain holds, in the order of the file."""

    zones: list[_Zone] = field(default_factory=list)
    effects: list[str] = field(default_factory=list)  # devices besides the sample players and the racks
    synths: list[str] = field(default_factory=list)  # instruments that play no sample
    players: int = 0  # sample players that answered the note (layers)
    title: str = ""  # the first name a device in the chain was given


class _Finder:
    """A sample's file: under each library, beside the preset, then where the preset says."""

    def __init__(self, libraries: Sequence[Path], preset: Path) -> None:
        self.libraries = list(libraries)
        self.preset = preset

    def __call__(self, ref: ET.Element | None) -> tuple[Path | None, str]:
        if ref is None:
            return None, ""
        rel, absolute = _text(ref, "RelativePath"), _text(ref, "Path")
        tries: list[Path] = []
        if rel:
            tries += [lib / rel for lib in self.libraries] + [self.preset.parent / rel]
        if absolute:
            tries.append(Path(absolute))
            if "/Core Library/" in absolute:
                tail = absolute.split("/Core Library/", 1)[1]
                tries += [lib / tail for lib in self.libraries]
        for t in tries:
            if t.is_file():
                return t, ""
        return None, rel or absolute


def _pad(branch: ET.Element, finder: _Finder) -> Pad | None:
    zone = branch.find("ZoneSettings")
    if zone is None or zone.find("ReceivingNote") is None:
        return None
    pitch = 128 - _int(zone, "ReceivingNote", 128)
    if not 0 <= pitch <= 127:
        return None
    key = _int(zone, "SendingNote", DEFAULT_SENDING_NOTE)
    chain = _Chain()
    _walk(_kids(branch, "DevicePresets"), key, finder, chain, _mixer(branch))
    title = _text(branch, "Name") or chain.title
    notes: list[str] = []
    playing = [
        z for z in chain.zones if z.keys[0] <= key <= z.keys[1] and z.velocities[0] <= VELOCITY <= z.velocities[1]
    ]
    chosen: _Zone | None = None
    if playing:
        chosen = playing[0]
    elif chain.zones:
        loud = [z for z in chain.zones if z.velocities[0] <= VELOCITY <= z.velocities[1]]
        chosen = (loud or chain.zones)[0]
        notes.append(f"no zone holds key {key} at velocity {VELOCITY}: took {chosen.name!r}")
    if chain.players > 1:
        notes.append(f"{chain.players} sample players layered: only the first is played")
    if chain.effects:
        notes.append("its effects: " + ", ".join(chain.effects))
    sample = None
    if chosen is not None:
        sample = chosen.sample
        if sample is None:
            notes.append(f"its sample {chosen.missing!r} is not in the library: silent")
    elif chain.synths:
        notes.append(f"plays {', '.join(chain.synths)}, not a sample: silent")
    else:
        notes.append("plays nothing: silent")
    name = title or (chosen.name if chosen else "") or f"pad {pitch}"
    level = chosen.level if chosen is not None and sample is not None else Level()
    return Pad(
        pitch=pitch,
        name=name,
        sample=sample,
        choke=_int(zone, "ChokeGroup", 0),
        notes=notes,
        tune=level.tune,
        volume_db=max(SILENT_DB, level.volume_db),
        pan=min(1.0, max(-1.0, level.pan)),
    )


def _walk(presets: list[ET.Element], key: int, finder: _Finder, chain: _Chain, above: Level) -> None:
    """Collect the zones and the other devices of a chain's devices, into Instrument Racks' chains that answer the
    key at velocity 100; `above` is the level of the chains around these devices."""
    for preset in presets:
        device = _device(preset)
        if device is None:
            continue
        chain.title = chain.title or _text(device, "UserName")
        if device.tag in SAMPLERS:
            player = above + _player(device)
            zones = [_part(part, finder, key, player) for part in device.iter("MultiSamplePart")]
            if any(z.keys[0] <= key <= z.keys[1] and z.velocities[0] <= VELOCITY <= z.velocities[1] for z in zones):
                chain.players += 1
            chain.zones += zones
        elif device.tag == DRUM_SAMPLER:
            ref = device.find("UserSample/Value/SampleRef/FileRef")
            if ref is None:
                ref = next((r for r in device.iter("FileRef") if _text(r, "RelativePath") or _text(r, "Path")), None)
            found, missing = finder(ref)
            label = (found or Path(missing or "drum sampler")).stem
            sample = Sample(found) if found else None
            chain.zones.append(_Zone(label, sample, (0, 127), (1, 127), missing, above + _player(device)))
            chain.players += 1
        elif device.tag == INSTRUMENT_RACK:
            for branch in _kids(preset, "BranchPresets"):
                zone = branch.find("ZoneSettings")
                keys = (_int(zone, "KeyRange/Min", 0), _int(zone, "KeyRange/Max", 127))
                vels = (_int(zone, "VelocityRange/Min", 1), _int(zone, "VelocityRange/Max", 127))
                if keys[0] <= key <= keys[1] and vels[0] <= VELOCITY <= vels[1]:
                    _walk(_kids(branch, "DevicePresets"), key, finder, chain, above + _mixer(branch))
        elif device.tag in INSTRUMENTS:
            chain.synths.append(_name(device.tag))
        elif device.tag not in MIXERS:
            chain.effects.append(_name(device.tag))


def _part(part: ET.Element, finder: _Finder, key: int, player: Level) -> _Zone:
    """A sampler's zone; its level is the player's and its own for `key`: (key - RootKey) times TuneScale / 100 plus
    Detune (cents), Volume (a linear gain) and Panorama."""
    found, missing = finder(part.find("SampleRef/FileRef"))
    shift = (key - _int(part, "RootKey", key)) * _float(part, "TuneScale", 100.0) / 100.0
    own = Level(
        shift + _float(part, "Detune", 0.0) / 100.0, _db(_float(part, "Volume", 1.0)), _float(part, "Panorama", 0.0)
    )
    start = max(0, _int(part, "SampleStart", 0))
    end = _int(part, "SampleEnd", -1)
    duration = _int(part, "SampleRef/DefaultDuration", 0)
    last = end if end >= 0 and (duration <= 0 or end < duration - 1) else None
    sample = Sample(found, start, last) if found else None
    return _Zone(
        name=_text(part, "Name") or (found.stem if found else missing),
        sample=sample,
        keys=(_int(part, "KeyRange/Min", 0), _int(part, "KeyRange/Max", 127)),
        velocities=(_int(part, "VelocityRange/Min", 1), _int(part, "VelocityRange/Max", 127)),
        missing=missing,
        level=player + own,
    )
