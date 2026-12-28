"""The Short's arrangement with HW002's original instruments: the canonical arrangement (8d2a2) written into a copy of
the short template (the set HW003 was started from: HW002's instruments and chains, no clips), as a Live set.

    python3 contrib/arranger/origshort.py FULL.als TEMPLATE.als OUT.als [SHORT.als]

The arrangement page places loops, and each loop is some bars of the full song on one stem (loops.json: `src`). Here
the same bars are taken from the full set's own clips instead of from a bounce: a region of a loop becomes the
source track's clips in those bars, copied to where the region plays and repeated for as long as it lasts. A stem
that is one pad of a Drum Rack takes only that pad's notes. The notes of a MIDI track are written as one clip, since
two regions on one rack (two pads) play at the same time.

With the released Short's set as SHORT.als, its transitions come along as they are there: printed files on two
tracks into the Transitions bus (`transitions`). The mix page's gain and pan per lane are in the template already (on
the tracks, and on the pads' chains in the racks).
"""

from __future__ import annotations

import copy
import gzip
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import hw002

BEATS = hw002.BEATS_PER_BAR
END = hw002.SHORT_BARS * BEATS

# stem -> the full set's tracks it plays, by name there
STEMS = {
    "kick-rumble": ["kick", "rumble"],
    "kick": ["kick"],
    "rumble": ["rumble"],
    "crash": ["6-2022-05-30-005"],
    "splash": ["10-ARC RAIDERS - Bastion Encounter"],
    "chord": ["12-2022-06-02-001 [2026-05-25 092256]"],
    "break-hit": ["14-ARC RAIDERS - Bastion Encounter"],
    "break-stab": ["15-2023-11-14_bodhi-anthony-tech-01_9_stems_sound 4_ synth"],
    "break-horn": ["16-2023-11-14_bodhi-anthony-tech-01_1_stems_sound 1_ synth horn-001"],
    "break-chop": ["17-2023-10-07-09-20"],
    "break-beatbox": ["18-beatbox"],
    "perc1": ["perc 1"],
    "perc2": ["perc 2"],
}
# stem -> (track, the note of the one pad it is)
PADS = {
    "p1-oh": ("perc 1", 117),
    "p1-ch": ("perc 1", 95),
    "p1-rd": ("perc 1", 83),
    "p1-oh66": ("perc 1", 120),
    "p2-rd2": ("perc 2", 32),
    "p2-rd1": ("perc 2", 33),
    "p2-oh": ("perc 2", 60),
    "p2-ch27": ("perc 2", 120),
    "p2-ch1": ("perc 2", 127),
}
# the full set's track -> the template's
NAMES = {
    "6-2022-05-30-005": "crash src",
    "10-ARC RAIDERS - Bastion Encounter": "splash src",
    "12-2022-06-02-001 [2026-05-25 092256]": "chord src",
    "14-ARC RAIDERS - Bastion Encounter": "break hit src",
    "15-2023-11-14_bodhi-anthony-tech-01_9_stems_sound 4_ synth": "break stab src",
    "16-2023-11-14_bodhi-anthony-tech-01_1_stems_sound 1_ synth horn-001": "break horn src",
    "17-2023-10-07-09-20": "break chop src",
    "18-beatbox": "break beatbox src",
}


def _v(e: ET.Element, path: str, default: str = "") -> str:
    found = e.find(path)
    return found.attrib["Value"] if found is not None else default


def _set(e: ET.Element, path: str, value: float | str) -> None:
    found = e.find(path)
    if found is not None:
        found.set("Value", value if isinstance(value, str) else repr(float(value)))


def _tracks(root: ET.Element) -> dict[str, ET.Element]:
    tracks = root.find("LiveSet/Tracks")
    assert tracks is not None
    return {_v(t, "Name/EffectiveName"): t for t in tracks}


def _events(track: ET.Element) -> ET.Element:
    found = track.find("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events")
    if found is None:
        found = track.find("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events")
    assert found is not None
    return found


def windows(regions: list[dict], clips: dict[str, dict]) -> list[tuple[str, int | None, float, float, float]]:
    """(track in the full set, pad note or None, source beat, length in beats, beat it plays at) for every pass of
    every region."""
    out = []
    for r in regions:
        clip = clips[r["clip"]]
        stem, bar, bars = clip["src"]["stem"], clip["src"]["bar"], clip["fileBars"]
        played = 0
        while played < r["len"]:
            n = min(bars, r["len"] - played) if clip["kind"] == "loop" or not played else 0
            if not n:
                break
            for track in [PADS[stem][0]] if stem in PADS else STEMS[stem]:
                pad = PADS[stem][1] if stem in PADS else None
                out.append((track, pad, bar * BEATS, n * BEATS, (r["start"] + played) * BEATS))
            played += n
    return out


def cut_audio(clip: ET.Element, a: float, b: float, to: float, tempo: float) -> ET.Element | None:
    """The part of an audio clip that plays in [a, b), as a clip of its own starting at `to` + (how far into the
    window it starts)."""
    start, end = float(_v(clip, "CurrentStart")), float(_v(clip, "CurrentEnd"))
    ns, ne = max(a, start), min(b, end)
    if ne <= ns:
        return None
    new = copy.deepcopy(clip)
    skipped, at = ns - start, to + ns - a
    new.set("Time", repr(at))
    _set(new, "CurrentStart", at)
    _set(new, "CurrentEnd", at + ne - ns)
    low, high = float(_v(clip, "Loop/LoopStart")), float(_v(clip, "Loop/LoopEnd"))
    if _v(clip, "Loop/LoopOn") == "true":
        _set(new, "Loop/StartRelative", (float(_v(clip, "Loop/StartRelative", "0")) + skipped) % (high - low))
        return new
    # Not looped: the markers are where it starts and ends, in beats when warped and in seconds of the file when not
    # (a clip played at another pitch runs through its file that much faster).
    per_beat = 1.0
    if _v(clip, "IsWarped") != "true":
        semis = float(_v(clip, "PitchCoarse", "0")) + float(_v(clip, "PitchFine", "0")) / 100.0
        per_beat = 60.0 / tempo * 2.0 ** (semis / 12.0)
    low += skipped * per_beat
    high = low + (ne - ns) * per_beat
    for path, value in (
        ("Loop/LoopStart", low),
        ("Loop/LoopEnd", high),
        ("Loop/OutMarker", high),
        ("Loop/HiddenLoopStart", low),
        ("Loop/HiddenLoopEnd", high),
    ):
        _set(new, path, value)
    return new


def notes_in(clip: ET.Element, a: float, b: float, pad: int | None) -> list[tuple[float, int, dict[str, str]]]:
    """(beat in the song, note, the event's own attributes) of the notes a MIDI clip plays in [a, b)."""
    start, end = float(_v(clip, "CurrentStart")), float(_v(clip, "CurrentEnd"))
    low, high = float(_v(clip, "Loop/LoopStart")), float(_v(clip, "Loop/LoopEnd"))
    looped, first = _v(clip, "Loop/LoopOn") == "true", low + float(_v(clip, "Loop/StartRelative", "0"))
    out = []
    for track in clip.findall("Notes/KeyTracks/KeyTrack"):
        note = int(_v(track, "MidiKey"))
        if pad is not None and note != pad:
            continue
        for event in track.findall("Notes/MidiNoteEvent"):
            if event.get("IsEnabled", "true") != "true":
                continue
            inside = float(event.attrib["Time"])
            if not low <= inside < high and looped:
                continue
            at = start + (inside - first) % (high - low) if looped else start + inside - first
            while at < min(end, b):
                if at >= max(start, a):
                    attrs = dict(event.attrib)
                    attrs["Duration"] = repr(min(float(attrs["Duration"]), min(end, b) - at))
                    out.append((at, note, attrs))
                if not looped:
                    break
                at += high - low
    return out


def midi_clip(like: ET.Element, notes: list[tuple[float, int, dict[str, str]]]) -> ET.Element:
    """One clip from 0 to the end of the Short holding these notes, made from a clip of the same track."""
    new = copy.deepcopy(like)
    new.set("Time", "0")
    for path, value in (
        ("CurrentStart", 0.0),
        ("CurrentEnd", END),
        ("Loop/LoopStart", 0.0),
        ("Loop/LoopEnd", END),
        ("Loop/StartRelative", 0.0),
        ("Loop/OutMarker", END),
        ("Loop/HiddenLoopStart", 0.0),
        ("Loop/HiddenLoopEnd", END),
    ):
        _set(new, path, value)
    _set(new, "Loop/LoopOn", "false")
    tracks = new.find("Notes/KeyTracks")
    assert tracks is not None
    for old in list(tracks):
        tracks.remove(old)
    serial = 1
    for i, note in enumerate(sorted({n for _, n, _ in notes})):
        track = ET.SubElement(tracks, "KeyTrack", {"Id": str(i)})
        events = ET.SubElement(track, "Notes")
        for at, _, attrs in sorted((x for x in notes if x[1] == note), key=lambda x: x[0]):
            ET.SubElement(events, "MidiNoteEvent", {**attrs, "Time": repr(at), "NoteId": str(serial)})
            serial += 1
        ET.SubElement(track, "MidiKey", {"Value": str(note)})
    _set(new, "Notes/NoteIdGenerator/NextId", str(serial))
    return new


def _pointees(e: ET.Element) -> list[ET.Element]:
    """The elements whose Id is one of the set's own numbers (no two alike in a set)."""
    return [
        x
        for x in e.iter()
        if "Id" in x.attrib
        and (
            x.tag in ("AutomationTarget", "ModulationTarget", "Pointee")
            or x.tag.endswith("ModulationTarget")
            or x.tag.startswith("ControllerTargets.")
        )
    ]


def copy_track(target: ET.Element, track: ET.Element, before: str, routes: dict[str, str]) -> None:
    """A track of another set, put into this one before the track named `before`: its numbers made new, and the
    track it plays into named by this set's number for it."""
    new = copy.deepcopy(track)
    tracks = target.find("LiveSet/Tracks")
    following = target.find("LiveSet/NextPointeeId")
    assert tracks is not None and following is not None
    start = max([int(following.attrib["Value"])] + [int(e.attrib["Id"]) + 1 for e in _pointees(target)])
    remap = {}
    for k, e in enumerate(_pointees(new)):
        remap[e.attrib["Id"]] = str(start + k)
        e.set("Id", remap[e.attrib["Id"]])
    for ref in new.iter("PointeeId"):
        ref.set("Value", remap[ref.attrib["Value"]])
    following.set("Value", str(start + len(remap)))
    for e in new.iter("Target"):
        for old, mine in routes.items():
            if f"Track.{old}/" in e.attrib.get("Value", ""):
                e.set("Value", e.attrib["Value"].replace(f"Track.{old}/", f"Track.{mine}/"))
    new.set("Id", str(max(int(t.attrib["Id"]) for t in tracks) + 1))
    names = [_v(t, "Name/EffectiveName") for t in tracks]
    tracks.insert(names.index(before), new)


def transitions(target: ET.Element, short: Path) -> list[str]:
    """The transitions the released Short plays: its risers and hat fills, which are printed files there (made in
    a set of their own), each on a track into the Transitions bus. Its reverses and downlifters are faded out on
    the desk, so they are left out."""
    source = ET.fromstring(gzip.decompress(short.read_bytes()))
    theirs, mine = _tracks(source), _tracks(target)
    routes = {theirs["Transitions bus"].attrib["Id"]: mine["Transitions bus"].attrib["Id"]}
    for name in ("fx-riser", "fx-fill"):
        copy_track(target, theirs[name], "mon A", routes)
    return ["fx-riser", "fx-fill"]


def build(
    full: Path, template: Path, out: Path, recipe: Path, loops: Path, short: Path | None = None
) -> dict[str, int]:
    source = ET.fromstring(gzip.decompress(full.read_bytes()))
    target = ET.fromstring(gzip.decompress(template.read_bytes()))
    tempo = float(_v(source, "LiveSet/MainTrack/DeviceChain/Mixer/Tempo/Manual", str(hw002.TEMPO_BPM)))
    clips = {c["id"]: c for c in json.loads(loops.read_text())["clips"]}
    wanted = windows(json.loads(recipe.read_text())["regions"], clips)
    src, dst = _tracks(source), _tracks(target)
    placed: dict[str, int] = {}
    for name in sorted({w[0] for w in wanted}):
        mine = sorted((w for w in wanted if w[0] == name), key=lambda w: w[4])
        events = _events(dst[NAMES.get(name, name)])
        for old in list(events):
            events.remove(old)
        originals = list(_events(src[name]))
        if src[name].tag == "MidiTrack":
            notes = [
                (to + at - a, note, attrs)
                for _, pad, a, length, to in mine
                for clip in originals
                for at, note, attrs in notes_in(clip, a, a + length, pad)
            ]
            new = [midi_clip(originals[0], notes)]
            placed[name] = len(notes)
        else:
            new = [
                cut
                for _, _, a, length, to in mine
                for clip in originals
                if (cut := cut_audio(clip, a, a + length, to, tempo)) is not None
            ]
            placed[name] = len(new)
        for i, clip in enumerate(new):
            clip.set("Id", str(i))
            events.append(clip)
    if short is not None:
        for name in transitions(target, short):
            placed[name] = len(_events(_tracks(target)[name]))
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wb") as f:
        f.write(b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(target, encoding="utf-8"))
    return placed


if __name__ == "__main__":
    if len(sys.argv) not in (4, 5):
        sys.exit(__doc__)
    data = hw002.DATA
    done = build(
        Path(sys.argv[1]),
        Path(sys.argv[2]),
        Path(sys.argv[3]),
        data / "arrangements" / f"{hw002.CANONICAL}.json",
        data / "loops.json",
        Path(sys.argv[4]) if len(sys.argv) == 5 else None,
    )
    for track, n in done.items():
        print(f"{track}: {n}")
