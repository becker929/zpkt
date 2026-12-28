"""What Live never saves and a set written by us could hold: found in the file, without opening Live.

    faults(root)      a line for each, by track name
    new_faults(a, b)  the lines of b that a has not: what an edit of a set brought in

`check` looks at ids and track envelopes, and a set that fails it is not kept. These are the next layer: how the parts
of a set hang together. A set that Live saved can have a few of them (a track it lost, say), so only what an edit
brought in counts against a written set.
"""

from __future__ import annotations

import collections
import re
import xml.etree.ElementTree as ET
from itertools import pairwise

from zpkt.ableton_live.als.file import pointee_elements, track_name

CLIPS = ("AudioClip", "MidiClip")
SEQUENCERS = ("MainSequencer", "FreezeSequencer")
ROUTE = re.compile(r"^(?:Audio|Midi)(?:In|Out)/Track\.(?P<track>-?\d+)/(?:Device(?:In|Out)\.(?P<place>\d+))?")
NEAR = 1e-6  # beats: what two sums of the same numbers can differ by


def _v(elem: ET.Element, path: str, default: str = "") -> str:
    found = elem.find(path)
    return default if found is None else found.get("Value", default)


def _kids(elem: ET.Element, path: str) -> list[ET.Element]:
    found = elem.find(path)
    return [] if found is None else list(found)


def lom_ids(root: ET.Element) -> list[tuple[ET.Element, str]]:
    """Every (element, attribute) that holds a number Live gave to an object for Max and scripts. 0 is none; any
    other belongs to one object of the set."""
    return [(e, "Value") for e in root.iter() if e.tag.endswith(("LomId", "LomIdView")) and "Value" in e.attrib] + [
        (e, "LomId") for e in root.iter() if "LomId" in e.attrib
    ]


def lanes(track: ET.Element) -> list[list[ET.Element]]:
    """The track's clips, a list for each place clips lie in a row: the arrangement and each take lane."""
    return [found for events in track.iter("Events") if (found := [c for c in events if c.tag in CLIPS])]


def faults(root: ET.Element) -> list[str]:
    live = root.find("LiveSet")
    if live is None:
        return ["not a Live set"]
    tracks = _kids(live, "Tracks")
    main = [t for t in [live.find("MainTrack")] if t is not None]
    out = _tracks(live, tracks)
    chains = {t.get("Id", ""): _kids(t, "DeviceChain/DeviceChain/Devices") for t in tracks}
    for track in [*tracks, *main]:
        name = track_name(track)
        out += [f"{name}: {line}" for line in [*_routes(track, chains), *_clips(track), *_ranges(track)]]
    given = collections.Counter(
        (at if at == "Value" and e.tag.endswith("View") else "", e.get(at, "0")) for e, at in lom_ids(root)
    )
    out += [f"Live's number {n} for scripts is on {k} objects" for (_kind, n), k in given.items() if n != "0" and k > 1]
    return out


def new_faults(before: list[str], after: list[str]) -> list[str]:
    return list((collections.Counter(after) - collections.Counter(before)).elements())


def slots(live: ET.Element) -> int | None:
    """How many clip slots a track of this set has: as many as most of its tracks have, which is not always the number
    of scenes (HW003, saved by Live 12.4.16, has eight scenes, and nine slots on every track). None: no telling."""
    rows = [
        len(row)
        for track in _kids(live, "Tracks")
        for part in SEQUENCERS
        if (row := track.find(f"DeviceChain/{part}/ClipSlotList")) is not None and len(row)
    ]
    return collections.Counter(rows).most_common(1)[0][0] if rows else None


def _tracks(live: ET.Element, tracks: list[ET.Element]) -> list[str]:
    out = []
    ids = collections.Counter(t.get("Id") for t in tracks)
    out += [f"{n} tracks have the number {ident}" for ident, n in ids.items() if n > 1]
    returns = sum(t.tag == "ReturnTrack" for t in tracks)
    usual = slots(live)
    open_groups: list[str] = []  # the groups a track here can be in: the last one opened and those around it
    for t in tracks:
        name, group = track_name(t), _v(t, "TrackGroupId", "-1")
        while open_groups and open_groups[-1] != group:
            open_groups.pop()
        if group != "-1" and not open_groups:
            out.append(f"{name}: is in group {group}, and does not stand among that group's tracks")
        if t.tag == "GroupTrack":
            open_groups.append(t.get("Id", ""))
        if group == "-1" and _v(t, "DeviceChain/AudioOutputRouting/Target") == "AudioOut/GroupTrack":
            out.append(f"{name}: plays into a group, and is in none")  # Live is said to crash on this one
        sends = t.find("DeviceChain/Mixer/Sends")
        if sends is not None and len(sends) != returns:
            out.append(f"{name}: has {len(sends)} sends, and the set has {returns} returns")
        for part in SEQUENCERS:
            row = t.find(f"DeviceChain/{part}/ClipSlotList")
            if row is not None and len(row) not in (0, usual):
                out.append(f"{name}: has {len(row)} clip slots ({part}), and the set's tracks have {usual}")
    return out


def _routes(track: ET.Element, chains: dict[str, list[ET.Element]]) -> list[str]:
    """Everything that names a track, and a device on it, by number: what is there?"""
    out = []
    for e in track.iter("Target"):
        hit = ROUTE.match(e.get("Value", ""))
        if not hit:
            continue
        chain = chains.get(hit["track"])
        if chain is None:
            out.append(f"{e.get('Value')} names a track the set has not")
        elif hit["place"] and int(hit["place"]) >= len(chain):
            out.append(f"{e.get('Value')} names a device that track has not")
        elif hit["place"] and "/DeviceIn." in e.get("Value", "") and chain[int(hit["place"])].find("Branches") is None:
            out.append(f"{e.get('Value')} names a rack, and a {chain[int(hit['place'])].tag} is there")
    return out


def _clips(track: ET.Element) -> list[str]:
    out = []
    own = {e.get("Id") for e in pointee_elements(track)}
    for lane in lanes(track):
        for clip in lane:
            at, start, end = clip.get("Time", "0"), _v(clip, "CurrentStart", "0"), _v(clip, "CurrentEnd", "0")
            if float(end) <= float(start):
                out.append(f"the clip at beat {at} has no length")
            if abs(float(at) - float(start)) > NEAR:
                out.append(f"the clip at beat {at} says that it starts at {start}")
        for a, b in pairwise(lane):
            if float(b.get("Time", "0")) < float(a.get("Time", "0")):
                out.append(f"the clip at beat {b.get('Time')} stands behind a later one")
            elif float(_v(a, "CurrentEnd", "0")) > float(b.get("Time", "0")) + NEAR:
                out.append(f"the clips at beats {a.get('Time')} and {b.get('Time')} lie over each other")
        for a, b in zip([None, *lane], lane, strict=False):
            met = a is not None and abs(float(_v(a, "CurrentEnd", "0")) - float(b.get("Time", "0"))) <= NEAR
            if _v(b, "Fades/CrossfadeInState", "0") != "0" and not met:
                out.append(f"the clip at beat {b.get('Time')} crossfades with a clip that is not there")
    for tag in CLIPS:
        for clip in track.iter(tag):
            strange = [r for r in clip.iter("PointeeId") if r.get("Value") not in own]
            if strange:
                out.append(
                    f"{len(strange)} envelopes in the clip at beat {clip.get('Time')} move another track's settings"
                )
            out += [f"in the clip at beat {clip.get('Time')} {line}" for line in _notes(clip)]
    return out


def _notes(clip: ET.Element) -> list[str]:
    notes = clip.find("Notes")
    if notes is None:
        return []
    out = []
    every = list(notes.iter("MidiNoteEvent"))
    ids = [int(n.get("NoteId", "0")) for n in every if n.get("NoteId")]
    if len(set(ids)) != len(ids):
        out.append("notes share a number")
    if ids and int(_v(notes, "NoteIdGenerator/NextId", "0")) <= max(ids):
        out.append(f"the next note's number is not above {max(ids)}")
    for key in notes.findall("KeyTracks/KeyTrack"):
        pitch = int(_v(key, "MidiKey", "60"))
        if not 0 <= pitch <= 127:
            out.append(f"a note has the pitch {pitch}")
        row = [(float(n.get("Time", "0")), float(n.get("Duration", "0"))) for n in key.iter("MidiNoteEvent")]
        if any(length <= 0 for _at, length in row):
            out.append(f"a note of pitch {pitch} has no length")
        if any(b[0] < a[0] or a[0] + a[1] > b[0] + NEAR for a, b in pairwise(row)):
            out.append(f"notes of pitch {pitch} lie over each other")
    return out


def _ranges(track: ET.Element) -> list[str]:
    """Settings outside what their control can do."""
    out = []
    for e in track.iter():
        manual, span = e.find("Manual"), e.find("MidiControllerRange")
        low, high = (_v(span, "Min"), _v(span, "Max")) if span is not None else ("", "")
        if manual is None or not low or not high:
            continue
        value = float(manual.get("Value", "0"))
        if not float(low) - 1e-6 <= value <= float(high) + 1e-6:
            out.append(f"{e.tag} is {value:g}, and goes from {float(low):g} to {float(high):g}")
    return out
