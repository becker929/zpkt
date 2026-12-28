"""Edits to a project, one line each. The project is ours to change; Live's set is not touched.

    Fills 4.volume=-6dB        a fader: a level in dB, or a plain gain (0.5); -inf is silence
    Fills 4.pan=-0.3           the balance, -1 (left) to 1 (right)
    Fills 3.on=false           the track's switch
    Fills 4.send1=-12dB        the level into the first return
    Kick bus/desk Sat.on=false a device's switch: by its name on the track, or by its place (Kick bus/3)

The arrangement is edited the same way, a line each, with the beats counted from the song's start:

    Hats: cut 16 32                       nothing plays in beats 16 to 32: clips are shortened, split or dropped
    Hats: move 16 32 to 48                what plays in 16 to 32 goes to beat 48 (whatever was there makes room)
    Hats: copy 16 32 to 48                the same, and it stays where it was too
    Hats: audio 32 /path/hit.wav          a file from beat 32, as long as it is; length=4 gain=-3dB pitch=-2
    Bass: notes 32 36 36@0+0.5 43@1+0.25v90   a MIDI clip over beats 32 to 36: pitch@beat+length, v for velocity
    Hats: clips                           (with `zpkt daw set`: nothing changes, the track's clips are listed)

A new track and a new device are a line each too (`parts.py`):

    +track Hats2 audio                         an audio track; midi for notes; after=<track> out=<track>|main
    Lead/+device from=Bass/2                   a copy of a device of another track (a hosted plug-in, or one of ours)
    Lead/+device utility gain=-6dB             a Utility; `eq hp=80 bell=1000,-3,2` an EQ Eight; at=0 for a place

A cut edge gets Live's default edge. Clips the engine plays are heard at once; a track whose clips only Live can
play (an instrument of Live's, a stretched clip) needs a trip to Live with a patch set, as its devices do.

`apply` makes an edited copy for a render to work from (a variant); `keep` writes the edits into the project,
where they are also listed (`project.data["edits"]`), so that importing the set again can make them once more.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Sequence
from typing import Any

from zpkt.daw import parts
from zpkt.daw.model import Project, ProjectError

AS_IS = "as is"


def _gain(text: str) -> float:
    text = text.strip().lower().replace(" ", "")
    if text in ("-inf", "-infdb", "off"):
        return 0.0
    if text.endswith("db"):
        return float(10.0 ** (float(text[:-2]) / 20.0))
    return float(text)


def _switch(text: str) -> bool:
    word = text.strip().lower()
    if word in ("true", "on", "yes", "1"):
        return True
    if word in ("false", "off", "no", "0"):
        return False
    raise ProjectError(f"{text!r} is not on or off")


def parse(line: str) -> dict[str, Any]:
    """One edit as {"track", "device" (None for the track itself), "field", "value"}."""
    left, eq, value = line.partition("=")
    target, dot, field = left.strip().rpartition(".")
    if not (eq and dot and target and field):
        raise ProjectError(f"{line!r} is not an edit: write <track>.<field>=<value>")
    track, _slash, device = target.partition("/")
    return {"track": track.strip(), "device": device.strip() or None, "field": field.strip(), "value": value.strip()}


def _device(track: dict[str, Any], key: str) -> dict[str, Any]:
    found = [d for d in track["devices"] if d["name"] == key or str(d["index"]) == key]
    if len(found) != 1:
        names = ", ".join(f"{d['index']} {d['name']}" for d in track["devices"])
        raise ProjectError(f"{track['name']} has {len(found)} devices called {key!r}: {names}")
    return found[0]


ARRANGE = re.compile(r"^(?P<track>.+?):\s+(?P<verb>cut|move|copy|audio|notes|clips)\b\s*(?P<rest>.*)$")
NOTE = re.compile(r"^(\d+)@([\d.]+)\+([\d.]+)(?:v([\d.]+))?$")


def part(clip: dict[str, Any], start: float, end: float, tempo: float) -> dict[str, Any]:
    """What the clip plays in beats [start, end), as a clip of its own."""
    start, end = max(start, clip["start"]), min(end, clip["end"])
    head, tail = start - clip["start"], clip["end"] - end
    out = copy.deepcopy(clip)
    out["start"], out["end"] = start, end
    if clip["kind"] == "midi":  # the notes it plays there, loops played out
        from zpkt.daw.render import expand_notes

        out.update(loop_start=0.0, loop_end=end - start, start_rel=0.0, loop_on=False)
        out["notes"] = expand_notes([clip], start, end)
        return out
    if head:
        out.update(edge_in=True, fade_in=0.0)
    if tail:
        out.update(edge_out=True, fade_out=0.0)
    if not clip["warped"]:  # the file's seconds, at the clip's speed
        speed = 60.0 / tempo * 2.0 ** (clip["pitch"] / 12.0)
        out["from_s"], out["to_s"] = clip["from_s"] + head * speed, clip["to_s"] - tail * speed
    elif clip["loop"]:  # the loop stays; the clip starts further into it
        out["rel"] = (clip["rel"] + head) % (clip["to_s"] - clip["from_s"])
    else:  # the clip's own beats
        out["from_s"], out["to_s"] = clip["from_s"] + head, clip["to_s"] - tail
    return out


def _clear(track: dict[str, Any], start: float, end: float, tempo: float) -> None:
    kept = []
    for clip in track["clips"]:
        if clip["end"] <= start or clip["start"] >= end:
            kept.append(clip)
            continue
        if clip["start"] < start:
            kept.append(part(clip, clip["start"], start, tempo))
        if clip["end"] > end:
            kept.append(part(clip, end, clip["end"], tempo))
    track["clips"] = kept


def _numbers(line: str, words: Sequence[str], count: int) -> list[float]:
    try:
        return [float(w) for w in words[:count]] if len(words) >= count else [][count]
    except (ValueError, IndexError):
        raise ProjectError(f"{line!r}: {count} beat(s) are needed") from None


def _audio(line: str, words: Sequence[str], tempo: float) -> dict[str, Any]:
    import soundfile as sf

    (at,) = _numbers(line, words, 1)
    extra = [w for w in words[1:] if re.match(r"^(length|gain|pitch)=", w)]
    file = " ".join(w for w in words[1:] if w not in extra)
    asked = dict(w.split("=", 1) for w in extra)
    try:
        info = sf.info(file)
    except Exception as error:
        raise ProjectError(f"{line!r}: {file!r} is not a sound file ({error})") from None
    pitch = float(asked.get("pitch", 0))
    seconds = info.frames / info.samplerate / 2.0 ** (pitch / 12.0)
    length = min(float(asked["length"]), seconds * tempo / 60.0) if "length" in asked else seconds * tempo / 60.0
    return {
        "kind": "audio", "name": file.rsplit("/", 1)[-1], "start": at, "end": at + length, "file": file,
        "warped": False, "mode": 0, "from_s": 0.0, "to_s": length * 60.0 / tempo * 2.0 ** (pitch / 12.0),
        "gain": _gain(asked.get("gain", "1")), "pitch": pitch, "fade_in": 0.0, "fade_out": 0.0, "edge_in": True,
        "edge_out": True, "off": False, "fades": True, "loop": False, "rel": 0.0, "bpm": None, "at_s": 0.0,
        "free": pitch != 0, "stretchable": False, "plain": True,
    }  # fmt: skip


def _notes(line: str, words: Sequence[str]) -> dict[str, Any]:
    start, end = _numbers(line, words, 2)
    notes = []
    for word in words[2:]:
        hit = NOTE.match(word)
        if not hit:
            raise ProjectError(f"{line!r}: {word!r} is not a note: write pitch@beat+length, or pitch@beat+lengthv100")
        notes.append([int(hit[1]), float(hit[2]), float(hit[3]), float(hit[4] or 100)])
    return {
        "kind": "midi", "name": "", "start": start, "end": end, "loop_start": 0.0, "loop_end": end - start,
        "start_rel": 0.0, "loop_on": False, "off": False, "notes": sorted(notes, key=lambda n: (n[1], n[0])),
    }  # fmt: skip


def listed(track: dict[str, Any]) -> list[str]:
    """The track's clips, a line each."""
    return [
        f"{c['start']:g}-{c['end']:g} {c['kind']} "
        + (f"{len(c['notes'])} notes" if c["kind"] == "midi" else str(c["file"]).rsplit("/", 1)[-1])
        + (" (off)" if c.get("off") else "")
        for c in track["clips"]
    ]


def arrange(project: Project, track: dict[str, Any], line: str, verb: str, rest: str) -> None:
    """One edit of a track's clips."""
    words, tempo = rest.split(), project.tempo
    if verb == "clips":
        return
    if track["kind"] not in ("audio", "midi"):
        raise ProjectError(f"{line!r}: {track['name']} is a {track['kind']} track: it has no clips")
    if verb == "cut":
        start, end = _numbers(line, words, 2)
        _clear(track, start, end, tempo)
    elif verb in ("move", "copy"):
        if len(words) != 4 or words[2] != "to":
            raise ProjectError(f"{line!r}: write {verb} <from> <until> to <beat>")
        start, end = _numbers(line, words, 2)
        (to,) = _numbers(line, words[3:], 1)
        taken = [part(c, start, end, tempo) for c in track["clips"] if c["end"] > start and c["start"] < end]
        if verb == "move":
            _clear(track, start, end, tempo)
        _clear(track, to, to + end - start, tempo)
        for clip in taken:
            clip["start"], clip["end"] = clip["start"] + to - start, clip["end"] + to - start
        track["clips"] += taken
    else:
        new = _audio(line, words, tempo) if verb == "audio" else _notes(line, words)
        if new["kind"] != track["kind"]:
            raise ProjectError(f"{line!r}: {track['name']} is a {track['kind']} track")
        if new["end"] <= new["start"]:
            raise ProjectError(f"{line!r}: the clip would have no length")
        _clear(track, new["start"], new["end"], tempo)
        track["clips"].append(new)
    track["clips"].sort(key=lambda c: c["start"])
    track["clips_edited"] = True  # no longer the set's own clips: Live cannot play them from the set as it is


def change(project: Project, line: str) -> None:
    """Make one edit in the project's data."""
    line = line.strip()
    if parts.TRACK.match(line) or line.startswith("+track"):
        parts.add_track(project, line)
        return
    if parts.DEVICE.match(line):
        parts.add_device(project, line)
        return
    hit = ARRANGE.match(line)
    if hit:
        found = next((t for t in project.data["tracks"] if t["name"] == hit["track"]), None)
        if found is None:
            raise ProjectError(f"{line!r}: no track {hit['track']!r}")
        arrange(project, found, line, hit["verb"], hit["rest"])
        return
    edit = parse(line)
    track = next((t for t in project.data["tracks"] if t["name"] == edit["track"]), None)
    if track is None:
        raise ProjectError(f"{line!r}: no track {edit['track']!r}")
    field, value = edit["field"], edit["value"]
    if edit["device"] is not None:
        if field != "on":
            raise ProjectError(f"{line!r}: of a device only `on` can be edited yet")
        _device(track, edit["device"])["on"] = _switch(value)
    elif field == "volume":
        track["volume"] = _gain(value)
    elif field == "pan":
        track["pan"] = max(-1.0, min(1.0, float(value)))
    elif field == "on":
        track["on"] = _switch(value)
    elif field.startswith("send") and field[4:].isdigit() and 1 <= int(field[4:]) <= len(track["sends"]):
        track["sends"][int(field[4:]) - 1] = _gain(value)
    else:
        raise ProjectError(f"{line!r}: {field!r} is not volume, pan, on or send<N>")


def apply(project: Project, lines: Sequence[str]) -> Project:
    """A copy of the project with the edits made. It shares the folder (blobs and cache) and is never saved."""
    variant = Project(project.dir, copy.deepcopy(project.data))
    for line in lines:
        change(variant, line)
    return variant


def keep(project: Project, lines: Sequence[str]) -> None:
    """Make the edits in the project itself, list them in it and save it."""
    for line in lines:
        change(project, line)
    lines = [line for line in lines if not ((hit := ARRANGE.match(line)) and hit["verb"] == "clips")]
    project.data.setdefault("edits", []).extend(lines)
    project.save()


def variants(vary: Sequence[str], variant: Sequence[str]) -> list[tuple[str, list[str]]]:
    """The variants a render was asked for, as (label, edits). `variant` is one variant each ("a.volume=-6dB;
    b.on=false", or "as is" for the project unchanged); `vary` is one edit with several values
    ("a.volume=-6dB,-3dB,0dB"): a variant per value."""
    out: list[tuple[str, list[str]]] = []
    for text in variant:
        lines = [] if text.strip().lower() == AS_IS else [part.strip() for part in text.split(";") if part.strip()]
        out.append(("; ".join(lines) or AS_IS, lines))
    for text in vary:
        left, _eq, values = text.partition("=")
        for value in values.split(","):
            line = f"{left.strip()}={value.strip()}"
            out.append((line, [line]))
    for _label, lines in out:
        for line in lines:
            if not (ARRANGE.match(line) or parts.is_part(line)):
                parse(line)
    return out
