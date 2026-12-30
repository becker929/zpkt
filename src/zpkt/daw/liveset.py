"""A project written back into a Live set: a copy of the set it came from, with the project's edits in it.

    written = liveset.export(project, "song_edit.als")                     # a new file; the source is never touched
    written = liveset.export(project, "song_subs.als", substitutes=True)   # with the stand-in plug-ins in place
    report = liveset.verify(project, "song_edit.als")                      # read it back, without Live

What goes over: faders, balances, switches and sends that an edit changed, device switches, the clips of every
track whose clips were edited (cut, moved, copied, placed, notes), devices the project added, and new tracks. With
`substitutes`, each device of Live's that the project's `substitutes.json` names is replaced by its stand-in
plug-ins (a VST3 with its state, an EQ Eight or a Utility of Live's with the fitted settings), or switched off
where the table says it does nothing; chains side by side and stand-ins for stretched clips are left as Live's.

A clip that is as the set has it stays the set's own element. A changed one is written onto a clip of the same
file from the same track (its warp markers and everything else Live keeps go along), a new file onto any clip of
the set. Each written clip is read back by the importer on the spot and has to give the project's clip.

What a copied part says about where it came from does not go along: an envelope that moves another track's settings,
the settings kept for another plug-in, a route by a device's old place, a number Live gave the original for scripts.
The written set may hold no fault (`als.faults`) that its source has not, or it is not kept.

`verify` imports the written set into a folder of its own and holds the project against it: every track, clip and
device. With `null` it also renders both in the renderer and compares the audio. Nothing here opens Live, so
whether Live loads the file as it stands is not known until somebody opens it there.
"""

from __future__ import annotations

import copy
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping, Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any

from zpkt.ableton_live import als
from zpkt.daw import importer, livepatch, substitute, turns
from zpkt.daw.livepatch import _clear, _set, _value
from zpkt.daw.model import MAIN_ID, AudioClip, Clip, Device, MidiClip, Project, ProjectError, Track

AUDIO_EVENTS = "DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events"
MIDI_EVENTS = "DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events"
DEVICES = "DeviceChain/DeviceChain/Devices"
HEX_LINE = 80
# What a clip is apart from where it lies and how it is cut: two clips that agree in these play the same file the
# same way, so one can be written onto the other.
CLIP_SAME = ("file", "warped", "mode", "gain", "pitch", "fades", "loop", "bpm", "at_s")
CLIP_DERIVED = ("plain", "free", "stretchable", "stretch")  # worked out by the importer from the rest
CLOSE = 1e-9
LAST_SELECTED = ("LastSelectedTimeableIndex", "LastSelectedClipEnvelopeIndex")
RACKS = "Branches"  # what a device that holds chains of its own has in its XML


def _num(value: float) -> str:
    """A number as Live writes it: no ".0" on a whole one."""
    text = repr(float(value))
    return text[:-2] if text.endswith(".0") else text


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return bool(a == b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= CLOSE * max(1.0, abs(float(a)), abs(float(b)))
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return bool(a == b)


def _apart(notes: Sequence[Sequence[float]]) -> list[list[float]]:
    """The notes with none ringing into the next one of its pitch: a clip of Live's holds no two at once. (A loop
    played out does, when a note is longer than the loop.)"""
    out: list[list[float]] = []
    last: dict[float, list[float]] = {}
    for note in sorted((list(n) for n in notes), key=lambda n: (n[1], n[0])):
        before = last.get(note[0])
        if before is not None and before[1] + before[2] > note[1]:
            before[2] = note[1] - before[1]
        last[note[0]] = note
        out.append(note)
    return [n for n in out if n[2] > 0]


def _nobody(elem: ET.Element) -> None:
    """A copied part has no number of its own for Max and scripts: Live gives one when somebody asks."""
    for e, at in als.lom_ids(elem):
        e.set(at, "0")


def _clip_read(elem: ET.Element) -> Clip:
    """The clip as the importer reads it."""
    return importer._audio_clip(elem) if elem.tag == "AudioClip" else importer._midi_clip(elem)


def _clip_differs(want: Mapping[str, object], got: Mapping[str, object]) -> list[str]:
    """The settings in which a clip of the project and a clip read from a set differ."""
    keys = [k for k in got if k not in ("off", "name", *CLIP_DERIVED)]
    return [k for k in keys if k in want and not _same(want[k], got[k])]


def _plays_alike(clip: Mapping[str, object], was: Mapping[str, object]) -> bool:
    """Whether a clip read from the set plays as this one does (`CLIP_SAME`)."""
    return all(_same(was[k], clip.get(k, was[k])) for k in CLIP_SAME)


class Writer(livepatch.Builder):
    """Writes the project into a copy of its set. It borrows the patch sets' way of making a track and of giving
    a copied part numbers no other part of the set has."""

    def __init__(self, project: Project, log: Callable[[str], None] | None = None) -> None:
        self.project = project
        self.log = log or (lambda _line: None)
        source = project.data.get("source", {}).get("als", "")
        if not Path(source).is_file():
            raise ProjectError(f"the set this project was imported from is gone: {source}")
        self.source = Path(source)
        self.tree = als.load(source)
        root = self.tree.getroot()
        live = root.find("LiveSet") if root is not None else None
        tracks = live.find("Tracks") if live is not None else None
        if root is None or live is None or tracks is None:
            raise ProjectError(f"{source} is not a Live set")
        self.root, self.live, self.tracks = root, live, tracks
        self.had = als.faults(root)  # what the set has of its own is not the writer's doing
        self.by_id = {int(t.get("Id", "-1")): t for t in tracks}
        main = live.find("MainTrack")
        if main is not None:
            self.by_id[MAIN_ID] = main
        model = ET.parse(Path(__file__).with_name("static") / "model.xml").getroot()
        self.clip = next((copy.deepcopy(c) for c in live.iter("AudioClip")), model.find("AudioClip"))
        self.shell = next((copy.deepcopy(t) for t in tracks if t.tag == "AudioTrack"), model.find("AudioTrack"))
        self.midi_shell = next((copy.deepcopy(t) for t in tracks if t.tag == "MidiTrack"), None)
        self.midi_clip = next((copy.deepcopy(c) for c in live.iter("MidiClip")), None)
        self.next_id = max(
            [int(_value(live, "NextPointeeId", "0"))] + [int(e.get("Id", "0")) + 1 for e in als.pointee_elements(root)]
        )
        self.next_track = max([i for i in self.by_id if i >= 0] + [0]) + 1
        self.racks = {  # the racks by their place: what plays into one names it by its track and its place there
            (ident, place): dev
            for ident, track in self.by_id.items()
            for place, dev in enumerate(track.findall(f"{DEVICES}/*"))
            if dev.find(RACKS) is not None
        }
        self.done: dict[str, int] = {}  # what was written, counted
        self.left: list[str] = []  # what was asked for and is not in the set, a line each

    def _count(self, what: str, n: int = 1) -> None:
        self.done[what] = self.done.get(what, 0) + n

    def _renumber(self, elem: ET.Element) -> None:
        """Numbers of its own for everything in a device that the set knows by number."""
        fresh: dict[str, str] = {}
        for e in als.pointee_elements(elem):
            fresh[e.get("Id", "")] = str(self.next_id)
            e.set("Id", str(self.next_id))
            self.next_id += 1
        for ref in elem.iter("PointeeId"):
            ref.set("Value", fresh.get(ref.get("Value", ""), ref.get("Value", "")))
        _nobody(elem)

    def _reroute(self) -> None:
        """What plays into a rack names it by its track and its place in the chain. A device put in front moves the
        rack, and a copied rack stands somewhere else: every such name is written for where the rack is now."""
        now = {id(d): (i, k) for i, t in self.by_id.items() for k, d in enumerate(t.findall(f"{DEVICES}/*"))}
        own = {id(d) for d in self.racks.values()}
        for track in self.by_id.values():
            copies = [d for d in track.findall(f"{DEVICES}/*") if d.find(RACKS) is not None and id(d) not in own]
            inside = {id(e): d for d in copies for e in d.iter("Target")}
            for e in track.iter("Target"):
                value = e.get("Value", "")
                hit = als.ROUTE.match(value)
                rack = self.racks.get((int(hit["track"]), int(hit["place"]))) if hit and hit["place"] else None
                if hit is None or rack is None:
                    continue
                copied = inside.get(id(e))  # a copied rack means itself, where it named the one it was made from
                ident, place = now.get(id(copied if copied is not None and copied.tag == rack.tag else rack), (0, -1))
                if place >= 0:
                    head, between = value[: hit.start("track")], value[hit.end("track") : hit.start("place")]
                    e.set("Value", f"{head}{ident}{between}{place}{value[hit.end('place') :]}")

    # ---- a track -----------------------------------------------------------------------------------------------------

    def _new_track(self, track: Track) -> ET.Element:
        """A track the project added: an empty one made from a track of the set's own kind."""
        shell = self.shell if track["kind"] == "audio" else self.midi_shell
        if shell is None:
            raise ProjectError(
                f"{track['name']}: the set has no MIDI track to make a new one from (the model that comes with the "
                "package is an audio track)"
            )
        new = copy.deepcopy(shell)
        _clear(new.find(DEVICES))
        _clear(new.find("AutomationEnvelopes/Envelopes"))
        _clear(new.find("TakeLanes/TakeLanes"))
        for slot in new.iter("ClipSlot"):
            _clear(slot.find("Value"))
        for events in new.iter("Events"):
            _clear(events)
        _set(new, "TrackDelay/Value", 0)
        _set(new, "LinkedTrackGroupId", -1)
        for part in new.iter():  # what was open or selected on the track it is made from
            if part.tag in ("SelectedDevice", "SelectedEnvelope", *LAST_SELECTED):
                part.set("Value", "0")
            elif part.tag == "IsContentSelectedInDocument":
                part.set("Value", "false")
        _nobody(new)
        self._fit(new)
        chain = new.find("DeviceChain")
        for path, value in (
            ("AudioInputRouting/Target", "AudioIn/External/S0"),
            ("AudioInputRouting/UpperDisplayString", "Ext. In"),
            ("AudioInputRouting/LowerDisplayString", "1/2"),
            ("MainSequencer/MonitoringEnum", 2 if track["kind"] == "audio" else 1),
        ):
            _set(chain, path, value)
        self._neutral(new, track["name"])
        self.next_track = track["id"]  # the project's own number for it: other tracks may name it
        self._fresh(new)
        self._count("new tracks")
        return new

    def _fit(self, new: ET.Element) -> None:
        """As many sends as the set has returns, and as many clip slots as its other tracks have: a set with no audio
        track gets its new one from the package's model, which was made for another set."""
        wanted = [("DeviceChain/Mixer/Sends", sum(t.tag == "ReturnTrack" for t in self.tracks))]
        usual = als.slots(self.live)
        if usual is not None:
            wanted += [(f"DeviceChain/{part}/ClipSlotList", usual) for part in als.SEQUENCERS]
        for path, count in wanted:
            row = new.find(path)
            if row is None or len(row) == 0:
                continue
            for extra in list(row)[count:]:
                row.remove(extra)
            while len(row) < count:
                one = copy.deepcopy(row[-1])
                one.set("Id", str(int(one.get("Id", "0")) + 1))
                for e in als.pointee_elements(one):  # `_fresh` gives each its number, and needs them told apart
                    e.set("Id", f"{e.get('Id')}.{len(row)}")
                row.append(one)

    def _route(self, elem: ET.Element, track: Track) -> None:
        """Where a new track plays into, and the group it is in."""
        _set(elem, "TrackGroupId", track["group"])
        target, upper, lower = "AudioOut/Main", "Main", ""
        if track["out"] == "group":
            target, upper = "AudioOut/GroupTrack", "Group"
        elif str(track["out"]).startswith("track:"):
            into = self.project.track(int(track["out"].split(":")[1]))
            target, upper, lower = f"AudioOut/Track.{into['id']}/TrackIn", into["name"], "Track In"
        elif track["out"] == "none":
            target, upper = "AudioOut/None", "Sends Only"
        for name, value in (("Target", target), ("UpperDisplayString", upper), ("LowerDisplayString", lower)):
            _set(elem, f"DeviceChain/AudioOutputRouting/{name}", value)

    def _mixer(self, elem: ET.Element, track: Track) -> None:
        """The fader, the balance, the switch and the sends, where the project has another value than the set."""
        mixer = elem.find("DeviceChain/Mixer")
        if mixer is None:
            return
        moved = set(track.get("moves", {}))
        for name, path, default, level in (
            ("volume", "Volume/Manual", 1.0, track["volume"]),
            ("pan", "Pan/Manual", 0.0, track["pan"]),
        ):
            if not _same(importer._f(mixer, path, default), level):
                _set(mixer, path, _num(level))
                self._count("faders and balances")
                if name in moved:
                    self.left.append(f"{track['name']}: its {name} has an envelope in the set, which Live plays")
        if "on" not in moved and (_value(mixer, "Speaker/Manual", "true") == "true") != bool(track["on"]):
            _set(mixer, "Speaker/Manual", "true" if track["on"] else "false")
            self._count("track switches")
        owners: list[Track | Device] = [track, *track["devices"]]
        for owner in owners:  # envelopes drawn in the project (edits.draw) are not written yet
            for what in owner.get("drawn", ()):
                where = track["name"] if owner is track else f"{track['name']}/{owner['name']}"
                self.left.append(f"{where}: the envelope drawn on its {what} is the project's only; Live has the set's")
        for device in (one for owner in track["devices"] for one in turns.on(owner)):
            for knob in device["knobs"]:
                where = f"{track['name']}/{device['name']}"
                self.left.append(f"{where}: its {knob['name']} is turned in the project only; Live has the set's")
        holders = mixer.findall("Sends/TrackSendHolder")
        for holder, gain in zip(holders, track["sends"], strict=False):
            was = importer._f(holder, "Send/Manual")
            if not _same(0.0 if was < importer.SILENT else was, gain):
                _set(holder, "Send/Manual", livepatch.SEND_OFF if gain <= 0.0 else _num(gain))
                self._count("sends")

    def _devices(self, elem: ET.Element, track: Track) -> dict[int, ET.Element]:
        """The chain in the project's order: the set's own devices switched as the project says, and the devices
        the project added. Answers the set's own devices by their place, for the substitutes."""
        chain = elem.find(DEVICES)
        if chain is None:
            return {}
        own = dict(enumerate(list(chain)))
        _clear(chain)
        for device in track["devices"]:
            if device.get("added"):
                dev = livepatch.added_device(self.project, device, [*chain, *own.values()])
                self._renumber(dev)
                self._count("new devices")
            else:
                dev = own[device["index"]]
                drawn = any(m.get("path") == "On" for m in device.get("automation", []))
                if not drawn and (_value(dev, "On/Manual", "true") == "true") != bool(device["on"]):
                    _set(dev, "On/Manual", "true" if device["on"] else "false")
                    self._count("device switches")
            chain.append(dev)
        return own

    # ---- clips -------------------------------------------------------------------------------------------------------

    def _audio(self, clip: AudioClip, like: ET.Element, same_file: bool, same_track: bool) -> ET.Element:
        new = copy.deepcopy(like)
        _nobody(new)
        if not same_track:  # its envelopes name the settings of the track it was on
            _clear(new.find("Envelopes/Envelopes"))
        new.set("Time", _num(clip["start"]))
        coarse = round(clip["pitch"])
        for path, value in (
            ("CurrentStart", _num(clip["start"])),
            ("CurrentEnd", _num(clip["end"])),
            ("Loop/LoopStart", _num(clip["from_s"])),
            ("Loop/LoopEnd", _num(clip["to_s"])),
            ("Loop/StartRelative", _num(clip["rel"])),
            ("Loop/LoopOn", "true" if clip["loop"] else "false"),
            ("Name", clip.get("name", "")),
            ("IsWarped", "true" if clip["warped"] else "false"),
            ("WarpMode", int(clip["mode"])),
            ("Disabled", "false"),
            ("SampleVolume", _num(clip["gain"])),
            ("PitchCoarse", coarse),
            ("PitchFine", _num((clip["pitch"] - coarse) * 100.0)),
            ("Fade", "true" if clip["fades"] else "false"),
            ("Fades/FadeInLength", _num(clip["fade_in"])),
            ("Fades/FadeOutLength", _num(clip["fade_out"])),
            ("Fades/IsDefaultFadeIn", "true" if clip["edge_in"] else "false"),
            ("Fades/IsDefaultFadeOut", "true" if clip["edge_out"] else "false"),
        ):
            _set(new, path, value)
        if not clip["loop"]:  # where it starts and ends, when it does not go round
            for path in ("Loop/OutMarker", "Loop/HiddenLoopEnd"):
                _set(new, path, _num(clip["to_s"]))
            _set(new, "Loop/HiddenLoopStart", _num(clip["from_s"]))
        if not same_file:  # a file the set does not play yet, on a clip of another file
            import soundfile as sf

            file = Path(clip["file"])
            info = sf.info(str(file))
            for path, value in (
                ("SampleRef/FileRef/RelativePathType", 0),
                ("SampleRef/FileRef/RelativePath", ""),
                ("SampleRef/FileRef/Path", str(file)),
                ("SampleRef/FileRef/OriginalFileSize", file.stat().st_size),
                ("SampleRef/FileRef/OriginalCrc", 0),
                ("SampleRef/LastModDate", int(file.stat().st_mtime)),
                ("SampleRef/DefaultDuration", info.frames),
                ("SampleRef/DefaultSampleRate", info.samplerate),
            ):
                _set(new, path, value)
            for path in (
                "Envelopes/Envelopes",
                "SampleRef/SourceContext",
                "Onsets/UserOnsets",
                "SavedWarpMarkersForStretched",
            ):
                _clear(new.find(path))  # the other file's: its envelopes, where it came from, its transients
            _set(new, "Onsets/HasUserOnsets", "false")
            markers = new.find("WarpMarkers")
            if markers is not None:  # as Live writes them for a clip it does not warp: the song's tempo
                _clear(markers)
                for i, (sec, beat) in enumerate(((0.0, 0.0), (60.0 / self.project.tempo / 32.0, 1.0 / 32.0))):
                    ET.SubElement(markers, "WarpMarker", Id=str(i), SecTime=repr(sec), BeatTime=repr(beat))
        return new

    def _midi(self, clip: MidiClip, like: ET.Element) -> ET.Element:
        new = copy.deepcopy(like)
        _nobody(new)
        new.set("Time", _num(clip["start"]))
        for path, value in (
            ("CurrentStart", _num(clip["start"])),
            ("CurrentEnd", _num(clip["end"])),
            ("Loop/LoopStart", _num(clip["loop_start"])),
            ("Loop/LoopEnd", _num(clip["loop_end"])),
            ("Loop/StartRelative", _num(clip["start_rel"])),
            ("Loop/LoopOn", "true" if clip["loop_on"] else "false"),
            ("Loop/OutMarker", _num(clip["loop_end"])),
            ("Loop/HiddenLoopStart", _num(clip["loop_start"])),
            ("Loop/HiddenLoopEnd", _num(clip["loop_end"])),
            ("Name", clip.get("name", "")),
            ("Disabled", "false"),
        ):
            _set(new, path, value)
        _clear(new.find("Envelopes/Envelopes"))
        _clear(new.find("Notes/PerNoteEventStore/EventLists"))
        _clear(new.find("Notes/NoteProbabilityGroups"))
        keys = new.find("Notes/KeyTracks")
        if keys is None:
            raise ProjectError("the set's MIDI clip has no place for notes")
        _clear(keys)
        serial = 1
        for i, pitch in enumerate(sorted({int(n[0]) for n in clip["notes"]})):
            key = ET.SubElement(keys, "KeyTrack", {"Id": str(i)})
            events = ET.SubElement(key, "Notes")
            for _pitch, at, length, velocity in sorted(
                (n for n in clip["notes"] if int(n[0]) == pitch), key=lambda n: n[1]
            ):
                ET.SubElement(
                    events, "MidiNoteEvent",
                    {"Time": _num(at), "Duration": _num(length), "Velocity": _num(velocity), "VelocityDeviation": "0",
                     "OffVelocity": "64", "Probability": "1", "IsEnabled": "true", "NoteId": str(serial)},
                )  # fmt: skip
                serial += 1
            ET.SubElement(key, "MidiKey", {"Value": str(pitch)})
        _set(new, "Notes/NoteIdGenerator/NextId", serial)
        return new

    def _clips(self, elem: ET.Element, track: Track) -> None:
        """The track's clips as the project has them."""
        audio = track["kind"] == "audio"
        events = elem.find(AUDIO_EVENTS if audio else MIDI_EVENTS)
        if events is None:
            raise ProjectError(f"{track['name']}: its track in the set has no place for clips")
        old = [(c, _clip_read(c)) for c in events if c.tag == ("AudioClip" if audio else "MidiClip")]
        others = [c for c in events if c.tag != ("AudioClip" if audio else "MidiClip")]
        made: list[ET.Element] = []
        for clip in track["clips"]:
            if clip["kind"] != ("audio" if audio else "midi"):
                raise ProjectError(f"{track['name']} is a {track['kind']} track and holds a {clip['kind']} clip")
            kept = next(
                (e for e, was in old if not was["off"] and not _clip_differs(clip, was) and e not in made), None
            )
            if kept is not None:
                made.append(kept)  # as the set has it: the set's own element
                continue
            if clip["kind"] == "audio":
                # A clip of the track that plays the same file the same way; else one of the same file; else one
                # of that file anywhere in the set; else (a file the set does not play yet) any clip.
                choices = [
                    [e for e, was in old if _plays_alike(clip, was)],
                    [e for e, was in old if was["kind"] == "audio" and was["file"] == clip["file"]],
                    [c for c in self.live.iter("AudioClip") if _value(c, "SampleRef/FileRef/Path") == clip["file"]],
                ]
                like = next((found[0] for found in choices if found), None)
                same_file = like is not None
                if like is None and clip["warped"]:
                    raise ProjectError(
                        f"{track['name']}: a warped clip of {clip['file']} has no clip in the set to go by"
                    )
                if like is None:
                    like = self.clip
                assert like is not None
                new = self._audio(clip, like, same_file, any(like is e for e, _was in old))
            else:
                like = old[0][0] if old else self.midi_clip
                if like is None:
                    raise ProjectError(f"{track['name']}: the set has no MIDI clip to make a new one from")
                apart = _apart(clip["notes"])
                if not _same(apart, sorted((list(n) for n in clip["notes"]), key=lambda n: (n[1], n[0]))):
                    self.left.append(
                        f"{track['name']}: in the clip at beat {clip['start']:g}, notes that rang into the next one of "
                        "their pitch end where it starts"
                    )
                clip = {**clip, "notes": apart}
                new = self._midi(clip, like)
            differs = _clip_differs(clip, _clip_read(new))
            if differs:
                raise ProjectError(
                    f"{track['name']}: the clip at beat {clip['start']:g} does not read back as the project has it "
                    f"({', '.join(differs)}); the set was not written"
                )
            made.append(new)
            self._count("clips written")
        spans = [(float(c.get("Time", "0")), importer._f(c, "CurrentEnd")) for c in made]
        for e, was in old:  # a clip that is switched off stays where nothing of the project lies
            if was["off"] and all(was["end"] <= lo or was["start"] >= hi for lo, hi in spans):
                made.append(e)
        gone = sum(1 for e, _was in old if e not in made)
        if gone:
            self._count("clips taken out", gone)
        made.sort(key=lambda c: float(c.get("Time", "0")))
        self._meet(made, [e for e, _was in old])
        serial = max([int(e.get("Id", "0")) for e, _was in old] + [-1]) + 1  # a number no clip of the track had
        _clear(events)
        for c in made:
            if not any(c is e for e, _was in old):
                c.set("Id", str(serial))
                serial += 1
            events.append(c)
        for c in others:
            events.append(c)

    def _meet(self, clips: Sequence[ET.Element], before: Sequence[ET.Element]) -> None:
        """Clips in a row, as Live keeps them: one ends where the next one starts, not a rounding error behind it,
        and a clip crossfades only with one that touches it. `before` is the row as the set had it."""

        def touching(row: Sequence[ET.Element]) -> set[int]:
            return {id(b) for a, b in pairwise(row) if _same(importer._f(a, "CurrentEnd"), float(b.get("Time", "0")))}

        for a, b in pairwise(clips):
            end, start = importer._f(a, "CurrentEnd"), float(b.get("Time", "0"))
            if end > start and _same(end, start):
                _set(a, "CurrentEnd", _num(start))
        had, has, kept = touching(before), touching(clips), {id(c) for c in before}
        for clip in clips:
            if id(clip) not in has and (id(clip) in had or id(clip) not in kept):
                _set(clip, "Fades/CrossfadeInState", 0)

    def _prune_moves(self, track: ET.Element, gone: Iterable[str | None]) -> None:
        """The envelopes of settings that are not there any more: the track's own and those in its clips."""
        lost = set(gone)
        for holder in [*track.findall("AutomationEnvelopes/Envelopes"), *track.iter("Envelopes")]:
            for env in list(holder):
                if _value(env, "EnvelopeTarget/PointeeId") in lost:
                    holder.remove(env)

    # ---- substitutes -------------------------------------------------------------------------------------------------

    def _vst3(self, one: dict[str, Any]) -> ET.Element:
        """A VST3 plug-in as a device of Live's: a plug-in device of the set, with this plug-in's name, class and
        state in it."""
        from zpkt.daw import vst3

        found = vst3.classes(one["path"])
        if not found:
            raise ProjectError(f"{one['path']} holds no audio plug-in")
        stem = importer._norm(Path(one["path"]).stem)
        name, cid = next((c for c in found if importer._norm(c[0]) == stem), found[0])
        fields = [int.from_bytes(cid[i : i + 4], "big", signed=True) for i in range(0, 16, 4)]
        models = [d for d in self.live.iter("PluginDevice") if d.find("PluginDesc/Vst3PluginInfo") is not None]
        like = next((d for d in models if _value(d, "PluginDesc/Vst3PluginInfo/Name") == name), None)
        like = like if like is not None else next(iter(models), None)
        if like is None:
            raise ProjectError("the set has no VST3 device to make another one from")
        dev = copy.deepcopy(like)
        info = dev.find("PluginDesc/Vst3PluginInfo")
        preset = info.find("Preset/Vst3Preset") if info is not None else None
        if info is None or preset is None:
            raise ProjectError("the set's VST3 device has no preset to write a state into")
        state, controller = substitute.states(Path(one["state"]).expanduser().read_bytes())
        for holder in (info, preset):
            for i, value in enumerate(fields):
                _set(holder, f"Uid/Fields.{i}", value)
            _set(holder, "DeviceType", 2)
        _set(info, "Name", name)
        _set(preset, "Name", "")
        for tag, data in (("ProcessorState", state), ("ControllerState", controller)):
            found_state = preset.find(tag)
            holder = found_state if found_state is not None else ET.SubElement(preset, tag)
            text = data.hex().upper()
            holder.text = (
                "\n" + "\n".join(text[i : i + HEX_LINE] for i in range(0, len(text), HEX_LINE)) + "\n" if text else None
            )
        if _value(like, "PluginDesc/Vst3PluginInfo/Name") != name:
            # Another plug-in's device: its list of parameters (on the device, and the settings of the same ones in
            # its preset), the preset it was loaded from and its sidechain are not this one's.
            for of_the_other in (dev.find("ParameterList"), preset.find("ParameterSettings"), preset.find("PresetRef")):
                _clear(of_the_other)
            for of_the_other in dev.findall("LastPresetRef/Value") + dev.findall("SourceContext/Value"):
                _clear(of_the_other)
            try:
                with vst3.Vst3(one["path"], cid=cid) as plug:
                    _set(info, "NumAudioInputs", len(plug.in_buses))
                    _set(info, "NumAudioOutputs", len(plug.out_buses))
            except Exception as exc:  # the counts stay the model's
                self.log(f"{name}: its buses could not be counted ({exc})")
        for side in dev.iter("SideChain"):
            _set(side, "RoutedInput/Routable/Target", "AudioIn/None")
            _set(side, "RoutedInput/Routable/UpperDisplayString", "No Input")
            _set(side, "RoutedInput/Routable/LowerDisplayString", "")
        _set(dev, "UserName", "")
        _set(dev, "On/Manual", "true")
        return dev

    def _substitute(self, row: dict[str, Any], elem: ET.Element, own: dict[int, ET.Element]) -> None:
        """One row of the project's substitutes: the device of Live's gives way to its stand-ins."""
        from zpkt.daw import parts

        what = f"{row['track']}: {row['tag']} at {row['index']}"
        old = own.get(int(row["index"]))
        chain = elem.find(DEVICES)
        if old is None or chain is None or old.tag != row["tag"]:
            self.left.append(f"{what} is not there any more: its substitute was left out")
            return
        if not row["with"]:
            _set(old, "On/Manual", "false")  # it does nothing in the song
            self._count("devices switched off (they do nothing)")
            return
        new: list[ET.Element] = []
        for one in row["with"]:
            if "parallel" in one:
                self.left.append(f"{what}: chains side by side are not written yet; Live's device stays")
                return
            if "native" in one:
                tag = one["native"]["device"]
                if tag not in ("Eq8", "StereoGain"):
                    self.left.append(f"{what}: a {tag} of the renderer's is not written yet; Live's device stays")
                    return
                dev = parts._model(self.project, tag)
                parts._write(dev, one["native"])
                _set(dev, "UserName", "")
            else:
                try:
                    dev = self._vst3(one)
                except (ProjectError, OSError) as exc:
                    self.left.append(f"{what}: {exc}; Live's device stays")
                    return
            new.append(dev)
        at = list(chain).index(old)
        gone = {e.get("Id") for e in als.pointee_elements(old)}
        chain.remove(old)
        self._prune_moves(elem, gone)  # they moved the device of Live's: nothing to move now
        for k, dev in enumerate(new):
            taken = [int(d.get("Id", "0")) for d in chain]
            dev.set("Id", str(max(taken) + 1 if taken else 0))
            self._renumber(dev)
            chain.insert(at + k, dev)
        self._count("substitutes", len(new))

    # ---- the whole ---------------------------------------------------------------------------------------------------

    def _whole_paths(self) -> None:
        """A set written into another folder: its files are found by their whole path. One that the source set
        names from its own folder (Live then looks beside the set first, and here finds nothing: every sample
        "could not be opened", 28 December 2026) is named by where it is."""
        for ref in self.tree.iter("FileRef"):
            kind, relative, path = ref.find("RelativePathType"), ref.find("RelativePath"), ref.find("Path")
            if kind is None or relative is None or path is None or kind.get("Value") != "3":
                continue
            beside = self.source.parent / relative.get("Value", "")
            if not Path(path.get("Value", "")).is_file() and beside.is_file():
                path.set("Value", str(beside))
            kind.set("Value", "0")
            relative.set("Value", "")

    def write(self, out: Path, substitutes: bool = False) -> Path:
        out = Path(out).expanduser()
        if out.suffix != ".als":
            raise ProjectError(f"{out.name}: a Live set's name ends in .als")
        if out.exists():
            raise ProjectError(f"{out} is there already: a set is only ever written as a new file")
        tracks = self.project.data["tracks"]
        missing = [t["name"] for t in tracks if not t.get("added") and t["id"] not in self.by_id]
        if missing:
            raise ProjectError(f"the set has no track for {', '.join(missing)}: import it again")
        if some := [line for line in self.project.data.get("edits", []) if OTHER_TRACKS.match(line)]:
            raise ProjectError(f"export-set can't write other groups or fewer tracks yet: {some[0]}")
        order: list[ET.Element] = []
        own: dict[int, dict[int, ET.Element]] = {}
        for track in tracks:
            if track.get("added"):
                elem = self._new_track(track)
                self._route(elem, track)
                self.by_id[track["id"]] = elem
            else:
                elem = self.by_id[track["id"]]
                if "was" in track:
                    _set(elem, "Name/EffectiveName", track["name"])
                    _set(elem, "Name/UserName", track["name"])
                    self._count("names")
            self._mixer(elem, track)
            own[track["id"]] = self._devices(elem, track)
            if track.get("clips_edited") and track["kind"] in ("audio", "midi"):
                self._clips(elem, track)
            if track["kind"] != "main":
                order.append(elem)
        strays = [t for t in self.tracks if not any(t is e for e in order)]
        _clear(self.tracks)
        for elem in (
            [e for e in order if e.tag != "ReturnTrack"] + strays + [e for e in order if e.tag == "ReturnTrack"]
        ):
            self.tracks.append(elem)  # Live refuses a set whose returns are not last
        if substitutes:
            for row in substitute.table(self.project):
                if row["track"] in self.project.data.get("deleted", []):
                    continue
                track = substitute.in_set(self.project, row["track"])
                if track is None:
                    self.left.append(f"{row['track']}: no such track; its substitute was left out")
                    continue
                self._substitute(row, self.by_id[track["id"]], own[track["id"]])
            if any(c.get("stretchable") for t in tracks for c in t["clips"]):
                self.left.append(
                    "stretched clips stay Live's own warping (the renderer's stand-in is not a clip of Live's)"
                )
        self._reroute()
        _set(self.live, "NextPointeeId", self.next_id + 1)
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.parent.resolve() != self.source.parent.resolve():
            self._whole_paths()
        als.save(self.tree, out, overwrite=False)
        problems = als.check(str(out)).problems + als.new_faults(self.had, als.faults(self.root))
        if problems:
            out.unlink()
            raise ProjectError("the set failed its checks and was not kept: " + "; ".join(problems[:4]))
        return out


def export(
    project: Project, out: str | Path, substitutes: bool = False, log: Callable[[str], None] | None = None
) -> dict[str, Any]:
    """Write the project into a new Live set at `out`. Answers what was written and what was left out."""
    writer = Writer(project, log)
    path = writer.write(Path(out), substitutes)
    return {"set": str(path), "source": str(writer.source), "written": writer.done, "left": writer.left}


# ---- reading it back -------------------------------------------------------------------------------------------------

OTHER_TRACKS = re.compile(r"\+group\s|-(?:group|tracks?|empty)\b|[^/@=]+\.group=")
TRACK_KEYS = ("id", "name", "kind", "group", "out", "volume", "pan", "on", "sends", "flags", "moves", "pre")
DEVICE_KEYS = ("kind", "tag", "name", "on", "role", "native", "state", "controller", "path", "key", "automated")


def _expected(project: Project, substitutes: bool, left: Sequence[str]) -> Project:
    """The project as the written set should read: the notes it wrote anew, and with `substitutes` those in place,
    where they were written."""
    kept = Project(project.dir, copy.deepcopy(project.data))
    for track in kept.data["tracks"]:
        for clip in track["clips"] if track.get("clips_edited") else ():
            if clip["kind"] == "midi" and any(line.startswith(f"{track['name']}: in the clip at") for line in left):
                clip["notes"] = _apart(clip["notes"])
    if not substitutes:
        return kept
    rows = substitute.table(project)
    wanted = [
        row
        for row in rows
        if not any(line.startswith(f"{row['track']}: {row['tag']} at {row['index']}") for line in left)
    ]
    for row in wanted:
        track = substitute.in_set(kept, row["track"])
        at = next((i for i, d in enumerate(track["devices"]) if d["index"] == row["index"]), None) if track else None
        if track is None or at is None:
            continue
        original: Device = track["devices"][at]
        track["devices"][at : at + 1] = [
            substitute._device(kept, original, row, n, one) for n, one in enumerate(row["with"])
        ] or [{**original, "on": False}]
    return kept


def differences(want: Project, got: Project) -> list[str]:
    """Where two projects are not the same song: tracks, their mixers, clips and devices, a line each."""
    out: list[str] = []
    theirs = {t["id"]: t for t in got.data["tracks"]}
    if [t["id"] for t in want.data["tracks"]] != [t["id"] for t in got.data["tracks"]]:
        out.append("the tracks are not the same, or not in the same order")
    if not _same(want.tempo, got.tempo):
        out.append(f"tempo: {want.tempo:g} and {got.tempo:g}")
    for track in want.data["tracks"]:
        other = theirs.get(track["id"])
        if other is None:
            out.append(f"{track['name']}: not in the set")
            continue
        for key in TRACK_KEYS:
            if not _same(track.get(key), other.get(key)):
                out.append(f"{track['name']}: {key} is {other.get(key)!r}, not {track.get(key)!r}")
        if len(track["clips"]) != len(other["clips"]):
            out.append(f"{track['name']}: {len(other['clips'])} clips, not {len(track['clips'])}")
        for a, b in zip(track["clips"], other["clips"], strict=False):
            keys = [k for k in b if k != "name" and not _same(a.get(k, b[k]), b[k])]
            if keys:
                out.append(f"{track['name']}: the clip at beat {a['start']:g} differs in {', '.join(keys)}")
        mine = track["devices"]
        if len(mine) != len(other["devices"]):
            out.append(f"{track['name']}: {len(other['devices'])} devices, not {len(mine)}")
        for a, b in zip(mine, other["devices"], strict=False):
            keys = [k for k in DEVICE_KEYS if not _same(a.get(k), b.get(k))]
            if a.get("substitute"):  # by what it is and how it is set; the table's name for it is not Live's
                keys = [k for k in keys if k != "name"]
            if keys:
                out.append(f"{track['name']}: device {b['name']} differs in {', '.join(keys)}")
    return out


def verify(
    project: Project,
    written: str | Path,
    substitutes: bool = False,
    left: Sequence[str] = (),
    null: bool = False,
    start: float = 0.0,
    end: float | None = None,
    rate: int = 44100,
    keep: str | Path | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Read the written set back without Live and hold it against the project: the data, and with `null` the
    renderer's render of each (Main, or every track that needs no Live when Main does). The set is imported into
    `keep`, or into a folder that is deleted again."""
    from zpkt.daw import places

    say = log or (lambda _line: None)
    folder = Path(keep) if keep else Path(tempfile.mkdtemp(prefix="zpkt-daw-readback-"))
    back: Project | None = None
    try:
        back = importer.from_als(written, folder, Path(written).stem)
        want = _expected(project, substitutes, left)
        report: dict[str, Any] = {
            "tracks": len(back.data["tracks"]),
            "clips": sum(len(t["clips"]) for t in back.data["tracks"]),
            "devices": sum(len(t["devices"]) for t in back.data["tracks"]),
            "differences": differences(want, back),
        }
        if null:
            report["null"] = _null(want, back, start, end, rate, not substitutes, say)
        return report
    finally:
        if not keep:
            if back is not None and places.cache(back).parent != back.dir:
                shutil.rmtree(places.cache(back).parent, ignore_errors=True)  # its cache on the rig's fast disk
            shutil.rmtree(folder, ignore_errors=True)


def _null(
    want: Project, back: Project, start: float, end: float | None, rate: int, merge: bool, say: Callable[[str], None]
) -> dict[str, Any]:
    """The renderer's render of the project against its render of the set read back. Main when the renderer can make
    it without Live; else every track it can. The set read back is a project of its own with a cache of its own;
    `same_job` says where the two had the same fingerprint anyway (the same clips through the same devices)."""
    from zpkt.daw import validate
    from zpkt.daw.render import NeedsLive, Render

    stop = end if end is not None else max(want.end_beat(), back.end_beat())
    # A set doesn't say that a track was made here, where notes without an instrument are silent (plan.source).
    made = {t["id"] for t in want.data["tracks"] if t.get("added") or t.get("bare")}
    marked = [{**t, "added": True} if t["id"] in made else t for t in back.data["tracks"]]
    back = Project(back.dir, {**back.data, "tracks": marked})

    def one(name: str) -> dict[str, Any] | None:
        # A render of its own each time: one that stopped for want of Live takes the track it stopped at for silent.
        ours = Render(want, start, stop, rate=rate, whole=True, merge=merge, log=say)
        theirs = Render(back, start, stop, rate=rate, whole=True, merge=merge, log=say)
        a_fp, b_fp = ours.post(ours.project.track(name)), theirs.post(theirs.project.track(name))
        if a_fp is None or b_fp is None:
            return None if a_fp is None and b_fp is None else {"track": name, "verdict": "one of the two is silent"}
        a_done = ours.run([], extra=[a_fp])
        theirs.run([], extra=[b_fp])
        found = validate.compare(ours.heard(a_fp), theirs.heard(b_fp))
        return {
            "track": name, "verdict": found["verdict"], "residual_db": found["residual_db"],
            "peak": found.get("ref_peak", 0.0), "same_job": a_fp == b_fp, "jobs": a_done["counts"]["jobs"],
        }  # fmt: skip

    try:
        return {"compared": "Main", "rows": [row for row in [one("Main")] if row]}
    except (NeedsLive, ProjectError) as exc:
        say(f"Main needs Live ({str(exc)[:80]}): comparing every track that needs none")
    rows, needs = [], []
    for track in want.data["tracks"]:
        try:
            row = one(track["name"])
        except (NeedsLive, ProjectError):
            needs.append(track["name"])
            continue
        if row:
            rows.append(row)
    return {"compared": "tracks", "rows": rows, "needs_live": needs}
