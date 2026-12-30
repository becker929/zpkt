"""Edits to a project, one line each. The project is ours to change; Live's set is not touched.

    Fills 4.volume=-6dB        a fader: a level in dB, or a plain gain (0.5); -inf is silence
    Fills 4.pan=-0.3           the balance, -1 (left) to 1 (right)
    Fills 3.on=false           the track's switch
    Fills 4.send1=-12dB        the level into the first return
    Kick bus/desk Sat.on=false a device's switch: by its name on the track, or by its place (Kick bus/3)

A plug-in's knob is turned by its name, as the plug-in shows it (in Rust; `zpkt daw knobs` lists them). The line that is
kept has its number, and its place from 0 to 1 (`turns.py`):

    Kick bus/Drive.Mix=40%     Kick bus/Drive.Output-=3dB     Kick bus/Drive.Mode=Soft     Kick bus/Drive.Mix=saved
    Kick bus/Drive.param3=0.4 (Mix: 40 %)

The arrangement is edited the same way, a line each, with the beats counted from the song's start:

    Hats: cut 16 32                       nothing plays in beats 16 to 32: clips are shortened, split or dropped
    Hats: move 16 32 to 48                what plays in 16 to 32 goes to beat 48 (whatever was there makes room)
    Hats: copy 16 32 to 48                the same, and it stays where it was too
    Hats: copy 16 32 to 48 until 128      again and again, as far as beat 128. The last one is cut there
    Kick: copy 0 128 to 0 on Kick 2       onto another track of its kind: its notes, or its audio
    Hats: audio 32 /path/hit.wav          a file from beat 32, as long as it is; length=4 gain=-3dB pitch=-2
    Bass: notes 32 36 36@0+0.5 43@1+0.25v90   a MIDI clip over beats 32 to 36: pitch@beat+length, v for velocity
    Hats: clips                           (with `zpkt daw set`: nothing changes, the track's clips are listed)

An envelope is drawn with `@` and its points, beat:value each; between two points the value glides, two points on
one beat are a jump, and no points at all take the envelope away. The renderer plays it by Live's rules (README,
Automation); what it has no rule for is refused, because Live would not know of the envelope:

    Hats.volume@ 16:-6dB 32:0dB           the fader (pan, on and send<N> the same way)
    Hats.on@ 0:on 16:off 24:on            the track's switch
    Kick bus/EQ Eight.Bands.3/ParameterA/Gain@ 0:0 16:6    a device's setting, by its place in Live's XML; the
                                          device by its name, its place (Kick bus/0) or what Live calls its kind
    Kick bus/Compressor.Threshold@ 8:-12dB 16:-30dB        (Utility, EQ Eight, Compressor: what `native` follows)
    Verb/Supermassive.on@ 0:off 32:on     a device's own switch
    Verb/Supermassive.param0@ 0:0 16:1    a hosted plug-in's parameter by its number, 0 to 1 (`host.PARAMS`)
    Drums/Snare/Supermassive.param0@ 0:0 16:1   the same on a pad of a Drum Rack; without the pad's name if only one
                                          pad has such a device

A new track and a new device are a line each too (`parts.py`):

    +track Hats2 audio                         an audio track; midi for notes; after=<track> out=<track>|main
    Lead/+device from=Bass/2                   a copy of a device of another track (a hosted plug-in, or one of ours)
    Lead/+device utility gain=-6dB             a Utility; `eq hp=80 bell=1000,-3,2` an EQ Eight; at=0 for a place

A track gets another name, goes into a group, or goes away. These are made in Rust (`zpkt-project/src/names.rs` has the rules):

    Fills 4.name=Kick mid                      whatever plays, ducks or stands in for something still does
    +names {"Kick":"Old kick","Kick 2":"Kick"}  several at once, so two can trade their names
    +group Tops                                a new group. It takes the place of the first track that goes into it
    Hats.group=Tops                            into a group, or out of it with `none`
    -group Tops                                the group goes, and its tracks stay
    -track Noise                               a track goes, or a group with all that is in it
    -tracks ["Noise","Crash"]                  several. `-empty` is every track, bus and group that holds nothing

Time is taken out of the whole song the same way, in Rust (`zpkt-project/src/time.rs`):

    -time 32 64                                beats 32 to 64 go on every track, and what follows closes up
    -time but 272 304                          all but beats 272 to 304 goes, and these begin at beat 0 now

A cut edge gets Live's default edge. Clips the renderer plays are heard at once; a track whose clips only Live can
play (an instrument of Live's, a stretched clip) needs a trip to Live with a patch set, as its devices do.

`apply` makes an edited copy for a render to work from (a variant); `keep` writes the edits into the project,
where they are also listed (`project.data["edits"]`), so that importing the set again can make them once more.
"""

from __future__ import annotations

import copy
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator, Sequence
from typing import Any, Literal

from zpkt.daw import in_rust, parts
from zpkt.daw.model import AudioClip, Clip, Device, MidiClip, Move, Project, ProjectError, Rack, Track, sha

AS_IS = "as is"
NAMES = r"""\+names\s*\{|\+group\s|-group\s[^/=@:;"\\]+$|-track\s[^/=@:;"\\]+$|-tracks\s*\[|-empty$|[^/@=]+\.\s*(?:name|group)\s*="""
IN_RUST = re.compile(rf"bars=|-time\s[^=@:]*$|{NAMES}")  # lines that only the program in Rust makes (zpkt.daw.in_rust)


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


def _device(track: Track, key: str) -> Device:
    found = [d for d in track["devices"] if d["name"] == key or str(d["index"]) == key]
    if len(found) != 1:
        names = ", ".join(f"{d['index']} {d['name']}" for d in track["devices"])
        raise ProjectError(f"{track['name']} has {len(found)} devices called {key!r}: {names}")
    return found[0]


ARRANGE = re.compile(r"^(?P<track>.+?):\s+(?P<verb>cut|move|copy|audio|notes|clips)\b\s*(?P<rest>.*)$")
COPIES = re.compile(r"^(?P<begin>\S+) (?P<end>\S+) to (?P<to>\S+)(?: until (?P<until>\S+))?(?: on (?P<on>.+))?$")
MOST_COPIES = 4000
NOTE = re.compile(r"^(\d+)@([\d.]+)\+([\d.]+)(?:v([\d.]+))?$")


def part(clip: Clip, start: float, end: float, tempo: float) -> Clip:
    """What the clip plays in beats [start, end), as a clip of its own."""
    start, end = max(start, clip["start"]), min(end, clip["end"])
    head, tail = start - clip["start"], clip["end"] - end
    if clip["kind"] == "midi":  # the notes it plays there, loops played out
        from zpkt.daw.render import expand_notes

        played = copy.deepcopy(clip)
        played["start"], played["end"] = start, end
        played.update({"loop_start": 0.0, "loop_end": end - start, "start_rel": 0.0, "loop_on": False})
        played["notes"] = expand_notes([clip], start, end)
        return played
    out = copy.deepcopy(clip)
    out["start"], out["end"] = start, end
    if head:
        out.update({"edge_in": True, "fade_in": 0.0})
    if tail:
        out.update({"edge_out": True, "fade_out": 0.0})
    if not clip["warped"]:  # the file's seconds, at the clip's speed
        speed = 60.0 / tempo * 2.0 ** (clip["pitch"] / 12.0)
        out["from_s"], out["to_s"] = clip["from_s"] + head * speed, clip["to_s"] - tail * speed
    elif clip["loop"]:  # the loop stays; the clip starts further into it
        out["rel"] = (clip["rel"] + head) % (clip["to_s"] - clip["from_s"])
    else:  # the clip's own beats
        out["from_s"], out["to_s"] = clip["from_s"] + head, clip["to_s"] - tail
    return out


def _clear(track: Track, start: float, end: float, tempo: float) -> None:
    kept: list[Clip] = []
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


def _audio(line: str, words: Sequence[str], tempo: float) -> AudioClip:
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


def _copies(project: Project, track: Track, line: str, rest: str) -> None:
    """What plays in some beats, again and again, or onto another track."""
    hit = COPIES.match(rest)
    if hit is None:
        raise ProjectError(f"{line!r}: write copy <from> <until> to <beat> until <beat> on <track>")
    start, end, to = _numbers(line, [hit["begin"], hit["end"], hit["to"]], 3)
    until = _numbers(line, [hit["until"]], 1)[0] if hit["until"] else to + end - start
    goal = next((t for t in project.data["tracks"] if t["name"] == (hit["on"] or track["name"])), None)
    if goal is None:
        raise ProjectError(f"{line!r}: no track {hit['on']!r}")
    if goal["kind"] != track["kind"]:
        raise ProjectError(f"{line!r}: {goal['name']} is a {goal['kind']} track")
    if end <= start or until <= to:
        raise ProjectError(f"{line!r}: it would have no length")
    if (until - to) / (end - start) > MOST_COPIES:
        raise ProjectError(f"{line!r}: more than {MOST_COPIES} copies")
    tempo = project.tempo
    taken = [part(c, start, end, tempo) for c in track["clips"] if c["end"] > start and c["start"] < end]
    _clear(goal, to, until, tempo)
    place, count = to, 0
    while place < until:
        for one in taken:
            clip = copy.deepcopy(one)
            clip["start"], clip["end"] = clip["start"] + place - start, clip["end"] + place - start
            if clip["start"] < until:
                goal["clips"].append(part(clip, clip["start"], until, tempo) if clip["end"] > until else clip)
        count += 1
        place = to + count * (end - start)
    goal["clips"].sort(key=lambda c: c["start"])
    goal["clips_edited"] = True


def _notes(line: str, words: Sequence[str]) -> MidiClip:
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


def listed(track: Track) -> list[str]:
    """The track's clips, a line each."""
    return [
        f"{c['start']:g}-{c['end']:g} {c['kind']} "
        + (f"{len(c['notes'])} notes" if c["kind"] == "midi" else str(c["file"]).rsplit("/", 1)[-1])
        + (" (off)" if c.get("off") else "")
        for c in track["clips"]
    ]


def arrange(project: Project, track: Track, line: str, verb: str, rest: str) -> None:
    """One edit of a track's clips."""
    words, tempo = rest.split(), project.tempo
    if verb == "clips":
        return
    if track["kind"] not in ("audio", "midi"):
        raise ProjectError(f"{line!r}: {track['name']} is a {track['kind']} track: it has no clips")
    if verb == "copy" and len(words) > 4:
        _copies(project, track, line, " ".join(words))
        return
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
        new: Clip = _audio(line, words, tempo) if verb == "audio" else _notes(line, words)
        if new["kind"] != track["kind"]:
            raise ProjectError(f"{line!r}: {track['name']} is a {track['kind']} track")
        if new["end"] <= new["start"]:
            raise ProjectError(f"{line!r}: the clip would have no length")
        _clear(track, new["start"], new["end"], tempo)
        track["clips"].append(new)
    track["clips"].sort(key=lambda c: c["start"])
    track["clips_edited"] = True  # no longer the set's own clips: Live cannot play them from the set as it is


# ---- envelopes ---------------------------------------------------------------------------------------------------------

DRAW = re.compile(r"^(?P<target>[^:=@]+)@(?P<points>(?:\s+\S+:\S+)*)\s*$")
IN_DB = (("Eq8", r"Bands\.\d/Parameter[AB]/Gain|GlobalGain"), ("Compressor2", r"Gain"))  # kept in dB in the set
AS_GAIN = (("StereoGain", r"Gain"), ("Compressor2", r"Threshold"))  # kept as a plain gain: "-6dB" is turned into one
TOP = {"volume": 2.0, "send": 1.0}  # a fader goes up to +6 dB, a send to 0 dB
SHOWN = {"Eq8": "EQ Eight", "StereoGain": "Utility", "Compressor2": "Compressor"}  # as Live shows an unnamed one
BEFORE = -63072000.0  # where Live puts the point that says what the value is before the first one


def _points(line: str, text: str, read: Callable[[str], Any]) -> list[list[Any]]:
    """The points of a drawn envelope as the importer keeps one: [beat, value] each, in order, and before them the
    point Live puts before the song, which says what the value is until the first point."""
    points: list[list[Any]] = []
    for word in text.split():
        beat, _colon, value = word.partition(":")
        try:
            points.append([float(beat), read(value)])
        except ValueError:
            raise ProjectError(f"{line!r}: {word!r} is not a point: write <beat>:<value>") from None
        if len(points) > 1 and points[-1][0] < points[-2][0]:
            raise ProjectError(f"{line!r}: the points must go on in time ({word!r} is before the one before it)")
    return [[BEFORE, points[0][1]], *points] if points else []


def _within(line: str, low: float, high: float, read: Callable[[str], float]) -> Callable[[str], float]:
    def checked(text: str) -> float:
        value = read(text)
        if not low <= value <= high:
            raise ProjectError(f"{line!r}: {text!r} is outside what the control can do ({low:g} to {high:g})")
        return value

    return checked


def _draw_mixer(project: Project, track: Track, line: str, field: str, text: str) -> None:
    """An envelope on the track's fader, balance, switch or a send: `moves` and `send_moves`, as the importer
    writes them (native.mixer_gains, native.send_gains)."""
    from zpkt.daw.render import MIXER_FLAGS

    stem = [f for f in track["flags"] if f.startswith(MIXER_FLAGS)]
    if stem:
        raise ProjectError(f"{line!r}: {track['name']} is played by Live as one stem ({stem[0]}), mixer and all")
    send = field.startswith("send") and field[4:].isdigit()
    if field == "volume":
        events = _points(line, text, _within(line, 0.0, TOP["volume"], _gain))
    elif field == "pan":
        events = _points(line, text, _within(line, -1.0, 1.0, float))
    elif field == "on" and track["kind"] != "main":
        events = _points(line, text, _switch)
    elif send and 1 <= int(field[4:]) <= len(track["sends"]) and track["kind"] not in ("main", "return"):
        index = int(field[4:]) - 1
        if index < len(project.returns) and project.returns[index].get("pre"):
            raise ProjectError(f"{line!r}: {project.returns[index]['name']} is set to Pre: such a send is Live's")
        events = _points(line, text, _within(line, 0.0, TOP["send"], _gain))
    else:
        raise ProjectError(f"{line!r}: an envelope can be drawn on a track's volume, pan, on or send<N>")
    held, name = (track.setdefault("send_moves", {}), str(index)) if send else (track.setdefault("moves", {}), field)
    held.pop(name, None)
    if events:
        held[name] = events
        if field == "on":
            track["on"] = True  # at some point of the song, as the importer says it
    drawn: tuple[Literal["moves", "send_moves"], ...] = ("moves", "send_moves")
    for key in drawn:
        if not track.get(key):
            track.pop(key, None)
    _note(track, field, bool(events))


def _note(owner: Track | Device, what: str, there: bool) -> None:
    """What was drawn here is the project's only: the write-back says so (`liveset`)."""
    drawn = [w for w in owner.get("drawn", []) if w != what] + ([what] if there else [])
    owner.pop("drawn", None)
    if drawn:
        owner["drawn"] = drawn


def _draw_device(project: Project, device: Device, line: str, field: str, text: str) -> None:
    """An envelope on a device's switch or on one of its settings: the device's `automation`, read again by the
    importer's own rule for what the renderer follows. An envelope the renderer cannot play is refused."""
    from zpkt.daw import importer, plan

    def target(move: Move) -> str | None:
        return f"param{move['param']}" if "param" in move else move["path"]

    dev = ET.fromstring(project.blob(device["xml"]))
    new: Move
    if field == "on":
        new = {"path": "On", "events": _points(line, text, _switch), "step": True}
    elif re.fullmatch(r"param\d+", field) and device["kind"] in ("vst2", "vst3"):
        events = _points(line, text, _within(line, 0.0, 1.0, float))
        new = {"path": None, "events": events, "step": False, "param": int(field[5:]), "range": [0.0, 1.0]}
    else:
        found = dev.findall(field) if re.fullmatch(r"[\w./]+", field) else []
        manual = found[0].find("Manual") if len(found) == 1 else None
        if manual is None or found[0].find("AutomationTarget") is None:
            raise ProjectError(f"{line!r}: {device['name']} has no setting {field!r} an envelope can be drawn on")
        switch = manual.attrib.get("Value") in ("true", "false")
        glides = found[0].find("ModulationTarget") is not None  # a number; a switch or a choice only jumps

        def read(value: str) -> Any:
            return _switch(value) if switch else _number(line, dev.tag, field, value)

        new = {"path": field, "events": _points(line, text, read), "step": not glides}
    moves = [m for m in device.get("automation", []) if target(m) != target(new)] + ([new] if new["events"] else [])
    said: tuple[Literal["followed", "switch", "fade_s", "moves", "automation"], ...]
    said = ("followed", "switch", "fade_s", "moves", "automation")
    for key in said:
        device.pop(key, None)
    device["automated"] = bool(moves)
    ours = device["kind"] == "live" and device.get("native") is not None and device["tag"] != "DrumGroupDevice"
    importer._followed(device, dev, moves, ours, project.tempo)
    if not moves:
        device.pop("automation", None)
    if (moves and not device.get("followed")) or not plan.hosted({**device, "substitute": True}):
        why = "the renderer has no rule for it (README, Automation)" if moves else "Live would still play the set's"
        raise ProjectError(f"{line!r}: {why}, and Live does not know of an envelope drawn here")
    if new["events"] and "param" in new:  # an envelope says where a knob is at any time
        knobs = [row for row in device.pop("knobs", []) if (row.get("of"), row["param"]) != (None, new["param"])]
        if knobs:
            device["knobs"] = knobs
    _note(device, field, bool(new["events"]))


def _number(line: str, tag: str, path: str, text: str) -> float:
    """A device's number as the set keeps it. "-6dB" is fine where the set keeps dB, or a gain."""
    word = text.strip().lower()
    if not word.endswith("db"):
        return float(word)
    if any(tag == t and re.fullmatch(pattern, path) for t, pattern in IN_DB):
        return float(word[:-2])
    if any(tag == t and re.fullmatch(pattern, path) for t, pattern in AS_GAIN):
        return _gain(word)
    raise ProjectError(f"{line!r}: {path} is not kept in dB: write the number as the set has it")


def draw(project: Project, line: str, target: str, text: str) -> None:
    """One envelope: `<track>.<field>@ points` or `<track>/<device>.<setting>@ points`."""
    name, slash, rest = target.strip().partition("/")
    if not slash:
        name, _dot, field = name.rpartition(".")
    track = next((t for t in project.data["tracks"] if t["name"] == name.strip()), None)
    if track is None:
        raise ProjectError(f"{line!r}: no track {name.strip()!r}")
    if not slash:
        _draw_mixer(project, track, line, field.strip(), text)
        return
    for at in (i for i, c in enumerate(rest) if c == "."):  # a device's name may hold a dot, and so may a setting
        key = rest[:at].strip()
        found = [d for d in track["devices"] if key in (d["name"], str(d["index"]), SHOWN.get(d["tag"]))]
        if len(found) == 1:
            _draw_device(project, found[0], line, rest[at + 1 :].strip(), text)
            return
        inside = [(holder, d) for holder, name, d in _on_pads(track) if key in (d["name"], name)] if not found else []
        if len(inside) == 1:
            holder, device = inside[0]
            field = rest[at + 1 :].strip()
            _draw_device(project, device, line, field, text)
            moves = json.dumps(device.get("automation", []), sort_keys=True)  # another sound of the rack too
            holder["print"] = sha(f"{holder.get('print') or holder['xml']} {key} {moves}".encode())
            _note(holder, f"{key} {field}", bool(device.get("automation")))
            return
    names = ", ".join(
        [f"{d['index']} {d['name']}" for d in track["devices"]] + [name for _h, name, _d in _on_pads(track)]
    )
    raise ProjectError(f"{line!r}: write <track>/<device>.<setting>@ points; {track['name']} has: {names}")


def _on_pads(track: Track) -> Iterator[tuple[Device, str, Device]]:
    """The devices on the pads of a track's Drum Racks: the rack, "<pad>/<device>" and the device."""

    def inside(rack: Rack, before: str) -> Iterator[tuple[str, Device]]:
        for pad in rack["pads"]:
            name = f"{before}{pad['name']}/"
            yield from ((name + device["name"], device) for device in pad["devices"])
            if "rack" in pad:
                yield from inside(pad["rack"], name)

    for device in track["devices"]:
        if "rack" in device:
            yield from ((device, name, one) for name, one in inside(device["rack"], ""))


def change(project: Project, line: str) -> str:
    """Make one edit in the project's data. Answers the line as it is kept: one that makes the same again."""
    line = line.strip()
    if IN_RUST.match(line) or _is_knob(project, line):
        project.data, (line,) = in_rust.edited(project.dir, project.data, [line])
        return line
    _make(project, line)
    return line


def _is_knob(project: Project, line: str) -> bool:
    """`<track>/<device>.<knob>=<value>`, and not a device's switch?"""
    if parts.is_part(line) or ARRANGE.match(line) or DRAW.match(line):
        return False
    left, eq, _value = line.partition("=")
    track, slash, rest = left.partition("/")
    _device, dot, field = rest.rpartition(".")
    known = any(one["name"] == track.strip() for one in project.data["tracks"])
    return bool(eq and slash and dot and known) and field.strip() != "on"


def _make(project: Project, line: str) -> None:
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
    hit = DRAW.match(line)
    if hit:
        draw(project, line, hit["target"], hit["points"])
        return
    edit = parse(line)
    track = next((t for t in project.data["tracks"] if t["name"] == edit["track"]), None)
    if track is None:
        raise ProjectError(f"{line!r}: no track {edit['track']!r}")
    field, value = edit["field"], edit["value"]
    if edit["device"] is not None:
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
    lines = [change(project, line) for line in lines]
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
            if not (IN_RUST.match(line) or ARRANGE.match(line) or parts.is_part(line) or DRAW.match(line)):
                parse(line)
    return out
