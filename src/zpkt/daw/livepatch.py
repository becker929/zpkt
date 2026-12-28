"""Patch out to Live: the stages only Live can render, sent to it as one small set and one export.

    door = livepatch.Door()                    # goes through the zpkt app, the one door to Live
    render.Render(project, 0, 64, live=door).run(["Main"])

For a wave of stages `build` writes a patch set beside the project's own set: one track per stage, named dp000,
dp001, ... A stage that starts at a track's own clips is that track as saved, cut down to the stage's devices. A
stage in the middle of a chain is a bare audio track holding one unwarped clip of the audio the renderer made so far,
at the same place in the song, followed by the stage's devices as saved. A device keyed from another track gets a
silent-output track holding that key's audio. Every fader is at 0 dB and in the middle, every send is off and the
returns and the main are empty, so each exported file is exactly the stage's output. Live opens the set, exports
every track over the render's range in one pass, and the set that was in front before is opened again.

The patch set is rebuilt from the set file the project was imported from, so Live's devices arrive exactly as saved.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from zpkt.ableton_live import als
from zpkt.daw import importer, places
from zpkt.daw.jobs import FaderJob, Heard, Job, LateJob, LiveJob
from zpkt.daw.model import MAIN_ID, Device, sha
from zpkt.daw.render import pan_gains

if TYPE_CHECKING:
    from zpkt.daw.render import Render

PATCH_PREFIX = "lab_dawpatch_"


def is_patch(name: str | None) -> bool:
    return bool(name) and str(name).startswith(PATCH_PREFIX)


def patch_names(home: Path) -> tuple[str, str]:
    """The two patch sets of the sets in `home`. Their names carry the folder, because Live is told to open a set
    by its name and the rig looks a name up in every project's folder: one name in two folders would open the
    other project's old patch set (it did, once: the export came back at the wrong tempo)."""
    tag = sha(str(home.resolve()).encode())[:6]
    return f"{PATCH_PREFIX}{tag}_a", f"{PATCH_PREFIX}{tag}_b"


TRACKS = ("AudioTrack", "MidiTrack", "GroupTrack", "ReturnTrack")
SEND_OFF = "0.0003162277571"


POST_FX = "PostFxOut"
MIXER_PARTS = ("Volume", "Pan", "Speaker")
MAX_FADER = 1.99  # Live's fader stops at +6 dB
POST_MIXER = "TrackOut"  # Live's name for a track's output after its fader ("Post Mixer"); a wrong name is silence


STANDIN_GAPS = True  # play a file of the cache to Live only where it holds sound (`Builder._sounding`)
GAP_BLOCK = 512  # the blocks Live works in, counted from the start of the range
GAP_START = "clip"  # where a stretch starts: the song's clip, or (experiments) "sample" or "block"


class LiveDied(RuntimeError):
    """Live quit under a patch set. Nothing more can be asked of it until it is started again."""


class PatchError(RuntimeError):
    """The patch set could not be built, or Live did not render it."""


def _set(elem: ET.Element | None, path: str, value: object) -> None:
    found = elem.find(path) if elem is not None else None
    if found is not None:
        found.set("Value", str(value))


def _value(elem: ET.Element, path: str, default: str = "") -> str:
    found = elem.find(path)
    return default if found is None else found.get("Value", default)


def _clear(elem: ET.Element | None) -> None:
    if elem is not None:
        for child in list(elem):
            elem.remove(child)


def added_device(project: Any, device: Device, chain: Iterable[ET.Element]) -> ET.Element:
    """A device the project added (zpkt.daw.parts), from its own XML: its place in the list of the chain's devices
    is a number no other device there has, and it is switched as the project says."""
    dev = ET.fromstring(project.blob(device["xml"]))
    taken = [int(d.get("Id", "0")) for d in chain]
    dev.set("Id", str(max(taken) + 1 if taken else 0))
    _set(dev, "On/Manual", "true" if device["on"] else "false")
    return dev


class Builder:
    """Makes the patch set for one wave."""

    def __init__(self, render: Render, work: Path) -> None:
        self.render = render
        self.work = work
        source = render.project.data["source"]["als"]
        if not Path(source).is_file():
            raise PatchError(f"the set this project was imported from is gone: {source}")
        self.tree = als.load(source)
        root = self.tree.getroot()
        if root is None:
            raise PatchError(f"{source} is empty")
        self.root: ET.Element = root
        found = self.root.find("LiveSet")
        if found is None:
            raise PatchError(f"{source} is not a Live set")
        live = found
        self.live = live
        tracks = live.find("Tracks")
        assert tracks is not None
        self.tracks = tracks
        self.originals: dict[int, ET.Element] = {int(t.get("Id", "-1")): copy.deepcopy(t) for t in tracks}
        main = live.find("MainTrack")
        if main is not None:
            self.originals[MAIN_ID] = copy.deepcopy(main)
        # The patch tracks are modelled on an audio track and a clip of the set itself (its own version of Live);
        # a set with neither (MIDI tracks only) gets the model that comes with the package (Live 12).
        model = ET.parse(Path(__file__).with_name("static") / "model.xml").getroot()
        self.clip = next((copy.deepcopy(c) for c in live.iter("AudioClip")), model.find("AudioClip"))
        self.shell = next((copy.deepcopy(t) for t in tracks if t.tag == "AudioTrack"), model.find("AudioTrack"))
        for t in list(tracks):
            if t.tag != "ReturnTrack":
                tracks.remove(t)
        for left in [*tracks, main]:
            if left is not None:
                _clear(left.find("DeviceChain/DeviceChain/Devices"))
                _clear(left.find("AutomationEnvelopes/Envelopes"))
                _set(left, "DeviceChain/Mixer/Volume/Manual", 1)
        self.next_id = max(
            [int(_value(live, "NextPointeeId", "0"))]
            + [int(e.get("Id", "0")) + 1 for t in self.originals.values() for e in als.pointee_elements(t)]
            + [int(e.get("Id", "0")) + 1 for e in als.pointee_elements(self.root)]
        )
        self.next_track = max(self.originals) + 1000
        self.names: dict[str, str] = {}  # fingerprint -> the patch track whose export is that job's audio
        self.at: dict[str, tuple[str, str]] = {}  # fingerprint -> (track id, tap): where a listener finds it
        self.derive: dict[str, tuple[str, float, float]] = {}  # fingerprint -> (another, left, right): it, divided
        self.elems: dict[str, ET.Element] = {}
        self.pushed: set[str] = set()  # tracks that already play into another track
        # A fader with envelopes is the renderer's own arithmetic (native.mixer_gains): Live is not asked for it.
        self.faders = {j["deps"][0]: j for j in render.jobs.values() if j["kind"] == "fader" and not j.get("moves")}

    # ---- pieces ------------------------------------------------------------------------------------------------------

    def _wav(self, fp: str) -> Path:
        import soundfile as sf

        # In the cache, beside the array: Live writes its analysis (.asd) next to the file, and so has nothing to
        # analyse the next time this audio is played to it (2 s a file). A file Live exported is used as it is.
        file = self.render.cache / f"{fp}.wav"
        if not file.exists():
            sf.write(file, self.render.load(fp).T, self.render.rate, subtype="FLOAT")
        return file

    def _sounding(self, fp: str) -> list[tuple[int, int]]:
        """The stretches of the file that Live is to play, as (first frame, frame after the last). Where the song
        itself has nothing playing into a stage, Live's devices rest, and one whose resting state is not its
        state after silence (an upward compressor: Multiband Dynamics) comes out of that rest differently than
        out of a clip that plays digital silence (`STANDIN_GAPS`). So a file of the cache is played only where it
        holds sound, on the grid of blocks Live works in, and a stretch starts where the song's own clip starts
        (`Render.playing`): Live wakes a stage's devices on that sample, not on the block's first. Sound that no
        clip of the song explains (what a device lets ring) starts on its own first sample."""
        audio = self.render.load(fp)
        frames = audio.shape[1]
        count = -(-frames // GAP_BLOCK)
        padded = np.zeros((audio.shape[0], count * GAP_BLOCK), dtype=audio.dtype)
        padded[:, :frames] = audio
        loud = np.abs(padded).reshape(audio.shape[0], count, GAP_BLOCK).max(axis=(0, 2)) > 0
        edges = np.flatnonzero(np.diff(np.concatenate([[False], loud, [False]]).astype(np.int8)))
        playing = self.render.playing(fp)
        out: list[tuple[int, int]] = []
        for lo, hi in zip(edges[::2], edges[1::2], strict=True):
            first, after = int(lo) * GAP_BLOCK, min(int(hi) * GAP_BLOCK, frames)
            if GAP_START != "block":
                sound = first + int(np.argmax(np.any(audio[:, first:after] != 0, axis=0)))
                clip = [p for p, q in playing if p <= sound < q] if GAP_START == "clip" else []
                first = max(clip[0], out[-1][1] if out else 0) if clip else sound
            out.append((first, after))
        return out

    def _audio_clips(self, fp: str) -> list[ET.Element]:
        """The clips that play a file of the cache from the start of the range: one over the whole of it, or
        (`STANDIN_GAPS`) one over each stretch that holds sound."""
        frames = self.render.frames
        if not STANDIN_GAPS:
            return [self._audio_clip(fp, 0, frames, 0)]
        return [self._audio_clip(fp, lo, hi, k) for k, (lo, hi) in enumerate(self._sounding(fp))]

    def _audio_clip(self, fp: str, first: int, after: int, ident: int) -> ET.Element:
        """A clip that plays frames `first` up to `after` of the file, each where it belongs in the range."""
        r = self.render
        file = self._wav(fp)
        seconds = r.frames / r.rate
        per_beat = 60.0 / r.tempo * r.rate
        # An edge a quarter of a sample early: Live starts a clip on the first whole sample at or after its beat
        # and ends it on the sample before its end, so a rounding error cannot move either by a sample.
        start = r.start if first == 0 else r.start + (first - 0.25) / per_beat
        end = r.end if after >= r.frames else r.start + (after - 0.25) / per_beat
        clip = copy.deepcopy(self.clip)
        assert clip is not None
        clip.set("Time", repr(float(start)))
        clip.set("Id", str(ident))
        for path, value in (
            ("CurrentStart", repr(float(start))),
            ("CurrentEnd", repr(float(end))),
            ("Loop/LoopStart", repr(first / r.rate)),
            ("Loop/LoopEnd", repr(after / r.rate) if after < r.frames else seconds),
            ("Loop/StartRelative", 0),
            ("Loop/LoopOn", "false"),
            ("Loop/OutMarker", repr(after / r.rate) if after < r.frames else seconds),
            ("Loop/HiddenLoopStart", repr(first / r.rate)),
            ("Loop/HiddenLoopEnd", repr(after / r.rate) if after < r.frames else seconds),
            ("Name", "patch"),
            ("IsWarped", "false"),
            ("Disabled", "false"),
            ("SampleVolume", 1),
            ("PitchCoarse", 0),
            ("PitchFine", 0),
            ("Fades/FadeInLength", 0),
            ("Fades/FadeOutLength", 0),
            ("Fades/IsDefaultFadeIn", "false"),
            ("Fades/IsDefaultFadeOut", "false"),
            ("SampleRef/FileRef/RelativePathType", 0),
            ("SampleRef/FileRef/RelativePath", ""),
            ("SampleRef/FileRef/Path", str(file)),
            ("SampleRef/FileRef/OriginalFileSize", file.stat().st_size),
            ("SampleRef/FileRef/OriginalCrc", 0),
            ("SampleRef/LastModDate", int(file.stat().st_mtime)),
            ("SampleRef/DefaultDuration", r.frames),
            ("SampleRef/DefaultSampleRate", r.rate),
        ):
            _set(clip, path, value)
        _clear(clip.find("Envelopes/Envelopes"))
        markers = clip.find("WarpMarkers")
        if markers is not None:
            _clear(markers)
            for i, (sec, beat) in enumerate(((0.0, 0.0), (60.0 / r.tempo / 32.0, 1.0 / 32.0))):
                ET.SubElement(markers, "WarpMarker", Id=str(i), SecTime=repr(sec), BeatTime=repr(beat))
        return clip

    def _neutral(self, track: ET.Element, name: str, out: str = "AudioOut/Main", keep_mixer: bool = False) -> None:
        """The track plays straight to the main at 0 dB: no group, no sends, no mixer automation. With `keep_mixer`
        its fader, balance and switch stay as the set has them (a whole track of Live's)."""
        _set(track, "Name/EffectiveName", name)
        _set(track, "Name/UserName", name)
        _set(track, "TrackGroupId", -1)
        _set(track, "Freeze", "false")
        _set(track, "DeviceChain/AudioOutputRouting/Target", out)
        _set(
            track, "DeviceChain/AudioOutputRouting/UpperDisplayString", "Main" if out.endswith("Main") else "Sends Only"
        )
        _set(track, "DeviceChain/AudioOutputRouting/LowerDisplayString", "")
        mixer = track.find("DeviceChain/Mixer")
        if not keep_mixer:
            _set(mixer, "Volume/Manual", 1)
            _set(mixer, "Pan/Manual", 0)
            _set(mixer, "Speaker/Manual", "true")
        _set(mixer, "SoloSink", "false")
        if mixer is not None:
            for send in mixer.findall("Sends/TrackSendHolder/Send/Manual"):
                send.set("Value", SEND_OFF)

    def _prune_envelopes(self, track: ET.Element, mixer: bool = False) -> None:
        """Keep only the automation of the devices still on the track (and, with `mixer`, of its fader, balance
        and switch)."""
        devices = track.find("DeviceChain/DeviceChain/Devices")
        kept = {e.get("Id") for e in devices.iter("AutomationTarget")} if devices is not None else set()
        for part in MIXER_PARTS if mixer else ():
            found = track.find(f"DeviceChain/Mixer/{part}")
            kept |= {e.get("Id") for e in found.iter("AutomationTarget")} if found is not None else set()
        envelopes = track.find("AutomationEnvelopes/Envelopes")
        if envelopes is not None:
            for env in list(envelopes):
                target = env.find("EnvelopeTarget/PointeeId")
                if target is None or target.get("Value") not in kept:
                    envelopes.remove(env)

    def _new_shell(self, name: str, fp: str | None, out: str = "AudioOut/Main") -> ET.Element:
        track = copy.deepcopy(self.shell)
        assert track is not None
        _clear(track.find("DeviceChain/DeviceChain/Devices"))
        _clear(track.find("AutomationEnvelopes/Envelopes"))
        _clear(track.find("TakeLanes/TakeLanes"))
        for slot in track.iter("ClipSlot"):
            _clear(slot.find("Value"))
        for events in (
            track.find("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events"),
            track.find("DeviceChain/FreezeSequencer/Sample/ArrangerAutomation/Events"),
        ):
            _clear(events)
        _set(track, "DeviceChain/MainSequencer/MonitoringEnum", 2)  # off: it plays its clip, or is told to listen
        if fp:
            events = track.find("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events")
            assert events is not None
            for clip in self._audio_clips(fp):
                events.append(clip)
        self._neutral(track, name, out)
        return track

    def _fresh(self, track: ET.Element) -> str:
        """Give the track and everything in it ids no other track of the patch set has; answers the track's id."""
        remap: dict[str, str] = {}
        for e in als.pointee_elements(track):
            remap[e.get("Id", "")] = str(self.next_id)
            e.set("Id", str(self.next_id))
            self.next_id += 1
        for ref in track.iter("PointeeId"):
            if ref.get("Value") in remap:
                ref.set("Value", remap[ref.get("Value", "")])
        # What the track says about itself by its own number goes with it: a drum rack's chains play into the
        # rack's return chain as "AudioOut/Track.<own id>/DeviceIn.0.R0,ChainIn". Left pointing at the old number
        # they play straight out instead, past the return chain (heard as +7.5 dB on a 909 kit).
        own = re.compile(rf"(?<=/Track\.){re.escape(track.get('Id', ''))}(?=/|,|$)")
        for e in track.iter():
            value = e.get("Value")
            if value and "/Track." in value:
                e.set("Value", own.sub(str(self.next_track), value))
        track.set("Id", str(self.next_track))
        self.next_track += 1
        return track.get("Id", "")

    # ---- wiring: who hears whom inside the set ----------------------------------------------------------------------
    #
    # Live renders every track of a patch set in a pass of its own, so a set is kept to one track per stage. A
    # stage's fader is set on its own track (the export is then the sound after the fader; the sound before it is
    # that, divided by the fader's gains). A sum is no track at all: each part plays into the track that hears the
    # sum. Only a part with a gain of its own (a send), or one that is already playing into another track, gets a
    # small track in between.

    def _place(self, track: ET.Element) -> str:
        ident = self._fresh(track)
        self.tracks.insert(0, track)  # before the returns: Live refuses a set whose returns are not last
        self.elems[ident] = track
        return ident

    def _hear(self, track: ET.Element, ident: str, tap: str, label: str = "patch") -> None:
        """The track hears another track of the set instead of playing a clip."""
        _set(track, "DeviceChain/AudioInputRouting/Target", f"AudioIn/Track.{ident}/{tap}")
        _set(track, "DeviceChain/AudioInputRouting/UpperDisplayString", label)
        _set(
            track, "DeviceChain/AudioInputRouting/LowerDisplayString", "Post Mixer" if tap == POST_MIXER else "Post FX"
        )
        _set(track, "DeviceChain/MainSequencer/MonitoringEnum", 0)

    def _fader(self, track: ET.Element, fader: FaderJob) -> None:
        _set(track, "DeviceChain/Mixer/Volume/Manual", repr(float(fader["volume"])))
        _set(track, "DeviceChain/Mixer/Pan/Manual", repr(float(fader["pan"])))

    def _fader_over(self, fp: str) -> FaderJob | None:
        """The fader job that follows `fp`, when Live can do it on the same track: it is still to be made, and
        loud enough on both sides that the sound before it can be had back from the sound after it."""
        fader = self.faders.get(fp)
        if fader is None or self.render.have(fader["fp"]):
            return None
        left, right = pan_gains(fader["pan"])
        if min(left, right) * fader["volume"] < 1e-3 or fader["volume"] > MAX_FADER:
            return None
        return fader

    def where(self, fp: str) -> tuple[str, str]:
        """The track of the set, and the tap on it, where the audio of `fp` is found; made now if it is not there
        yet: a clip of a file we have, a stage of Live's, or a fader or sum Live does between two of them."""
        if fp in self.at:
            return self.at[fp]
        if self.render.have(fp):
            self.at[fp] = (self._place(self._new_shell(f"in{len(self.at):03d}", fp)), POST_MIXER)
            return self.at[fp]
        job = self.render.jobs[fp]
        if job["kind"] == "live":
            self.add(job)
            return self.at[fp]
        if job["kind"] == "fader":
            dep = job["deps"][0]
            before = self.render.jobs[dep]
            if before["kind"] == "live" and not self.render.have(dep):
                self.add(before)  # the stage's own track carries the fader, when it can
            if fp not in self.at:
                self._bus(job, [(dep, 1.0)], fader=job)
            return self.at[fp]
        if job["kind"] == "mix":
            self._bus(job, list(zip(job["deps"], job["gains"], strict=True)), fader=self._fader_over(fp))
            return self.at[fp]
        if job["kind"] == "late":
            self._late(job)
            return self.at[fp]
        raise PatchError(f"a {job['kind']} job cannot be done inside Live")

    def _bus(self, job: Job, parts: list[tuple[str, float]], fader: FaderJob | None) -> None:
        """A track with no devices that hears `parts` and, with `fader`, sends them on through that fader."""
        name = f"dp{len(self.names):03d}"
        track = self._new_shell(name, None)
        ident = self._place(track)
        if fader is not None:
            self._fader(track, fader)
            self.names[fader["fp"]] = name
            self.at[fader["fp"]] = (ident, POST_MIXER)
            if job is not fader:
                self.at[job["fp"]] = (ident, POST_FX)
        else:
            self.names[job["fp"]] = name
            self.at[job["fp"]] = (ident, POST_MIXER)
        self._feed(track, ident, name, parts)

    def _late(self, job: LateJob) -> None:
        """A track that hears the job's input and plays it on a number of samples later: Live's own track delay.
        Its export is not taken (the renderer moves the audio itself afterwards, which costs nothing)."""
        track = self._new_shell(f"dl{len(self.at):03d}", None)
        ident = self._place(track)
        provider, tap = self.where(job["deps"][0])
        self._hear(track, provider, tap)
        _set(track, "TrackDelay/Value", int(job["samples"]))
        _set(track, "TrackDelay/IsValueSampleBased", "true")
        self.at[job["fp"]] = (ident, POST_MIXER)

    def _feed(self, track: ET.Element, ident: str, name: str, parts: list[tuple[str, float]]) -> None:
        """The track hears the sum of `parts` (each a fingerprint and a gain)."""
        _set(track, "DeviceChain/MainSequencer/MonitoringEnum", 0)
        flat: list[tuple[str, float]] = []

        def spread(fp: str, gain: float) -> None:
            job = self.render.jobs[fp]
            if job["kind"] == "mix" and not self.render.have(fp) and fp not in self.at:
                for dep, inner in zip(job["deps"], job["gains"], strict=True):
                    spread(dep, gain * inner)  # a sum inside a sum: its parts play straight in, with both gains
            else:
                flat.append((fp, gain))

        for fp, gain in parts:
            spread(fp, gain)
        for k, (fp, gain) in enumerate(flat):
            provider, tap = self.where(fp)
            if gain == 1.0 and len(flat) == 1:
                self._hear(track, provider, tap)
            elif gain == 1.0 and tap == POST_MIXER and provider not in self.pushed:
                self.pushed.add(provider)
                _set(self.elems[provider], "DeviceChain/AudioOutputRouting/Target", f"AudioOut/Track.{ident}/TrackIn")
                _set(self.elems[provider], "DeviceChain/AudioOutputRouting/UpperDisplayString", name)
                _set(self.elems[provider], "DeviceChain/AudioOutputRouting/LowerDisplayString", "Track In")
            else:
                between = self._new_shell(f"{name}t{k}", None, out=f"AudioOut/Track.{ident}/TrackIn")
                self._hear(between, provider, tap)
                _set(between, "DeviceChain/Mixer/Volume/Manual", repr(float(gain)))
                self._place(between)

    def _rekey(self, track: ET.Element, keys: list[Heard]) -> None:
        """Point each keyed device at the track of the set that holds its key's audio."""
        made: dict[int, tuple[str, str]] = {}
        for key in keys:
            if not key["fp"]:
                continue
            if self.render.have(key["fp"]) and key["fp"] not in self.at:
                shell = self._new_shell(f"key{len(self.at):03d}", key["fp"], out="AudioOut/None")
                self.at[key["fp"]] = (self._place(shell), POST_FX)
            made[key["track"]] = self.where(key["fp"])
        for side in track.iter("SideChain"):
            target = side.find("RoutedInput/Routable/Target")
            value = target.get("Value", "") if target is not None else ""
            if target is None or not value.startswith("AudioIn/Track."):
                continue
            was = int(value.split(".")[1].split("/")[0])
            target.set("Value", f"AudioIn/Track.{made[was][0]}/{made[was][1]}" if was in made else "AudioIn/None")

    # ---- a stage -----------------------------------------------------------------------------------------------------

    def add(self, job: LiveJob) -> str:
        """The track for one stage of Live's; answers its name. Asking twice makes it once."""
        if job["fp"] in self.at:
            return self.names.get(job["fp"], "")
        name = f"dp{len(self.names):03d}"
        original = self.originals.get(job["track"])
        # Devices the project added to the track (zpkt.daw.parts) are not in the set: each has its own XML.
        mine = next((t for t in self.render.project.data["tracks"] if t["id"] == job["track"]), None)
        added = {d["index"]: d for d in (mine["devices"] if mine else []) if d.get("added")}
        feeds = self.render.jobs.get(job["input"]) if job["input"] else None
        # What the stage hears is its own track's clips, as they are in the set: Live plays them itself. Nothing
        # of ours has to be written as a file, and Live has nothing new to analyse (2 s a file).
        own = bool(feeds and feeds["kind"] == "clips" and feeds.get("as_imported") and feeds["track"] == job["track"])
        source = job["source"] or own
        whole = bool(job.get("whole"))  # the stage is the track with its own mixer: what it gives is after the fader
        ours = not source and job["input"] is not None and self.render.have(job["input"])
        if original is None and (source or whole):
            raise PatchError(f"{job['track_name']} is a track the project added: Live has no clips of it to play")
        track: ET.Element
        if source:
            assert original is not None
            track = copy.deepcopy(original)
            devices = track.find("DeviceChain/DeviceChain/Devices")
            assert devices is not None
            kept = dict(enumerate(list(devices)))
            _clear(devices)
            for i in job["devices"]:  # in the project's order: an added device stands where the project put it
                dev = self._added(added[i], [*devices, *kept.values()]) if i in added else kept[i]
                devices.append(dev)
                _set(dev, "On/Manual", "true")  # asked for is on, whatever the set says (an edit can say so)
            self._neutral(track, name, keep_mixer=whole)
        else:
            track = self._new_shell(name, job["input"] if ours else None)
            if whole:  # the original's fader, balance and switch, with their automation (copied just below)
                assert original is not None
                mixer, theirs = track.find("DeviceChain/Mixer"), original.find("DeviceChain/Mixer")
                if mixer is not None and theirs is not None:
                    for part in MIXER_PARTS:
                        old, new = mixer.find(part), theirs.find(part)
                        if old is not None and new is not None:
                            mixer.insert(list(mixer).index(old), copy.deepcopy(new))
                            mixer.remove(old)
            devices = track.find("DeviceChain/DeviceChain/Devices")
            assert devices is not None
            source_devices = original.findall("DeviceChain/DeviceChain/Devices/*") if original is not None else []
            for i in job["devices"]:
                one = self._added(added[i], devices) if i in added else copy.deepcopy(source_devices[i])
                kind = importer.role(one)
                if kind != "audio":
                    what = "an instrument" if kind == "instrument" else "a MIDI effect"
                    raise PatchError(
                        f"{job['track_name']}: device {i} ({one.tag}) is {what} and was asked to "
                        "follow audio; Live quits on such a set, so it was not made"
                    )
                devices.append(one)
                _set(devices[-1], "On/Manual", "true")
            envelopes = track.find("AutomationEnvelopes/Envelopes")
            for env in (
                original.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope") if original is not None else []
            ):
                if envelopes is not None:
                    envelopes.append(copy.deepcopy(env))
        self._prune_envelopes(track, mixer=whole)
        ident = self._place(track)
        fader = self._fader_over(job["fp"])
        if fader is not None:
            self._fader(track, fader)
            left, right = pan_gains(fader["pan"])
            self.names[fader["fp"]] = name
            self.at[fader["fp"]] = (ident, POST_MIXER)
            self.at[job["fp"]] = (ident, POST_FX)
            self.derive[job["fp"]] = (fader["fp"], fader["volume"] * left, fader["volume"] * right)
        else:
            self.names[job["fp"]] = name
            self.at[job["fp"]] = (ident, POST_MIXER)
        if job["input"] and not ours and not source:
            self._feed(track, ident, name, [(job["input"], 1.0)])
        self._rekey(track, job["keys"])
        return name

    def _added(self, device: Device, chain: Iterable[ET.Element]) -> ET.Element:
        """A device the project added, from its own XML, numbered as no other device of the chain is."""
        return added_device(self.render.project, device, chain)

    def save(self, path: Path) -> Path:
        _set(self.live, "NextPointeeId", self.next_id + 1)
        # The range, as the set's time selection: a set just opened offers that to its export dialog (not the
        # loop brace, not the end of its last clip), so the door has nothing to select.
        _set(self.live, "TimeSelection/AnchorTime", f"{self.render.start:g}")
        _set(self.live, "TimeSelection/OtherTime", f"{self.render.end:g}")
        ET.indent(self.root, space="\t")
        als.save(self.tree, path, overwrite=True)
        return path


def build(render: Render, jobs: list[LiveJob], path: Path, work: Path) -> Builder:
    """Write the patch set for `jobs` at `path`. Answers the track whose export is the audio of each fingerprint:
    the jobs', and those of the faders and sums Live does between them."""
    work.mkdir(parents=True, exist_ok=True)
    builder = Builder(render, work)
    for job in jobs:
        builder.add(job)
    builder.save(path)
    report = als.check(str(path))
    if report.problems:
        path.unlink()
        raise PatchError("the patch set failed its checks and was not given to Live: " + "; ".join(report.problems[:4]))
    return builder


def _stayed() -> Path:
    """The rig's note of the song a render that was told to stay took Live away from."""
    from zpkt.ableton_live import config

    return config.rig().data_dir / "daw" / "stayed.json"


def left_behind() -> str | None:
    """The song to bring back: a render was told to leave its patch set in front (`--stay`) and a patch set still
    is. None when nothing was left, or when someone has opened another set since (the note is then dropped)."""
    from zpkt.ableton_live import session

    note = _stayed()
    try:
        song = str(json.loads(note.read_text())["song"])
    except (OSError, ValueError, KeyError):
        return None
    try:
        front, _guessed = session.front_set()
    except session.Guard:
        return None
    if is_patch(front):
        return song
    note.unlink(missing_ok=True)
    return None


class Door:
    """Runs a wave in Live, through the zpkt app."""

    def __init__(self, restore: bool = True) -> None:
        self.restore = restore
        self.waves: list[dict[str, Any]] = []
        self.front: str | None = None  # the set that was in front before the first wave

    def close(self) -> None:
        """Open the set that was in front before the first wave again. Once, after the last wave: a song takes far
        longer to open than a patch set, so going back between waves would be most of a render's time."""
        from zpkt.ableton_live import session
        from zpkt.ableton_live.app_transport import via_app

        front, self.front = self.front, None
        if not self.restore:
            # Told to stay: keep the song's name for the next render that is not, whether it goes to Live or not.
            if front and not is_patch(front) and not _stayed().is_file():
                _stayed().parent.mkdir(parents=True, exist_ok=True)
                _stayed().write_text(json.dumps({"song": front}))
            return
        front = front or left_behind()  # no wave of this render's: the patch set an earlier one left in front
        if not (front and not is_patch(front)):
            return
        began = time.time()
        try:
            session.open_set(via_app("cli"), front, save_current=False, timeout_s=300.0)
            _stayed().unlink(missing_ok=True)
            self.waves.append({"restored": front, "seconds": round(time.time() - began, 1)})
        except session.Guard as exc:  # the render is done; say that the old set did not come back
            self.waves.append({"restore_failed": str(exc)})

    def run(self, jobs: list[LiveJob], render: Render) -> None:
        from zpkt.ableton_live import config, rig, session
        from zpkt.ableton_live import render as live_render
        from zpkt.ableton_live.app_transport import via_app

        began = time.time()
        home = Path(render.project.data["source"]["als"]).parent
        front, _guessed = session.front_set()
        if self.front is None:
            # A patch set in front was left by a render told to stay (its note names the song it took Live from)
            # or by a run that was cut short: go back to that song, else to this project's.
            song = Path(render.project.data["source"]["als"]).stem
            self.front = (left_behind() or song) if is_patch(front) else front
        name = next(n for n in patch_names(home) if n != front)
        work = places.trips(render.project) / f"{int(began)}"
        made = build(render, jobs, home / f"{name}.als", work)
        if config.rig().set_path(name).resolve() != (home / f"{name}.als").resolve():
            raise PatchError(f"Live would open {config.rig().set_path(name)} for {name}, not the patch set just made")
        names = made.names
        built = time.time()
        render.release()  # from here on Live works and we wait: the time to write our own audio to the cache
        client = via_app("cli")
        try:
            session.open_set(client, name, save_current=not is_patch(front), timeout_s=300.0)
        except session.Guard as exc:
            kept = work / "refused.als"
            shutil.copyfile(home / f"{name}.als", kept)
            if not rig.live_running():
                raise LiveDied(
                    f"Live quit while it opened the patch set ({len(jobs)} stages). The set is kept at {kept}; "
                    "start Live again with `zpkt ableton_live rig reset`."
                ) from exc
            self._recover(client, front)
            raise PatchError(
                f"Live did not open the patch set ({exc}); it is kept at {kept}; see the end of Live's Log.txt"
            ) from exc
        ready = time.time()
        try:
            out = work / "x.wav"
            need = int(len(made.tracks) * render.frames * 8 * 1.2)  # a file a track, 32-bit stereo
            if shutil.disk_usage(work).free < need:
                raise PatchError(f"this trip to Live writes about {need / 1e9:.1f} GB and the disk has less left")
            # The patch set's file stores the range as its time selection (Builder.save), and a set just opened
            # offers that to the export dialog. So nothing is selected here: selecting takes a second and leaves
            # the patch set with changes, and Live then asks whether to save them before it opens the next set
            # (3 to 5 s). The export script checks the range the dialog offers before it exports.
            # No tempo: the export then does not read every file through to check it (8 s for 15 song-length
            # files). `adopt` checks the length of each file it takes from its header instead.
            # A second take of a check (`Render.plugin_check`) is Live's second export of the set it has open. A
            # trip with such a take exports twice: the first export is for the other stages, the second for it.
            twice = any(job.get("take", 0) % 2 for job in jobs)
            for second in [False, True] if twice else [False]:
                target = work / "second" / "x.wav" if second else out
                target.parent.mkdir(parents=True, exist_ok=True)
                live_render.export(
                    client,
                    target,
                    render.start,
                    render.end - render.start,
                    mode="All Individual Tracks",
                    bits=32,
                    sample_rate=render.rate,
                    pace="quick",
                    stored=True,
                )
                for fp, track_name in names.items():
                    job = render.jobs[fp]
                    second_take = job["kind"] == "live" and bool(job.get("take", 0) % 2)
                    if render.have(fp) or second_take != second:
                        continue  # a file of ours, there only to be heard by a stage; or the other export's
                    file = target.parent / f"x {track_name}.wav"
                    if not file.is_file():
                        raise PatchError(f"Live wrote no file for {job['track_name']} ({track_name})")
                    render.adopt(fp, file)
            for fp, (after, left, right) in made.derive.items():
                if not render.have(fp):  # the sound before the fader, from the sound after it
                    render.link(fp, after, left, right)
        except BaseException:
            self.close()
            raise
        wave = {
            "stages": len(jobs),
            "set": name,
            "build_s": round(built - began, 1),
            "open_s": round(ready - built, 1),
            "export_s": round(time.time() - ready, 1),
            "seconds": round(time.time() - began, 1),
        }
        shutil.rmtree(work, ignore_errors=True)  # its audio moved into the cache; the rest was only for the trip
        self.waves.append(wave)
        render.log(f"live  {wave['build_s']} s to build, {wave['open_s']} s to open, {wave['export_s']} s to export")

    def spare(self, names: tuple[str, str]) -> str:
        """The one of two set names that Live does not have in front (it will not open that one again)."""
        from zpkt.ableton_live import session

        front, _guessed = session.front_set()
        return next(n for n in names if n != front)

    def export(self, project: Any, name: str, start: float, end: float, rate: int, out: Path) -> None:
        """Open the set `name`, written beside the project's set, and export each of its tracks: `out`'s name
        with the track's after it. The set stays in front; `close` brings the song back."""
        from zpkt.ableton_live import config, session
        from zpkt.ableton_live import render as live_render
        from zpkt.ableton_live.app_transport import via_app

        began = time.time()
        source = Path(project.data["source"]["als"])
        if config.rig().set_path(name).resolve() != (source.parent / f"{name}.als").resolve():
            raise PatchError(f"Live would open {config.rig().set_path(name)} for {name}, not the set just made")
        front, _guessed = session.front_set()
        if self.front is None:
            self.front = (left_behind() or source.stem) if is_patch(front) else front
        client = via_app("cli")
        try:
            session.open_set(client, name, save_current=not is_patch(front), timeout_s=300.0)
        except session.Guard as exc:
            self._recover(client, front)
            self.close()
            raise PatchError(f"Live did not open {name} ({exc}); see the end of Live's Log.txt") from exc
        try:
            live_render.export(
                client, out, start, end - start, mode="All Individual Tracks", bits=32, sample_rate=rate, pace="quick"
            )
        except BaseException:
            self.close()
            raise
        self.waves.append({"asked": name, "seconds": round(time.time() - began, 1)})

    def _recover(self, client: Any, front: str) -> None:
        """Live refused the patch set: it shows a message over an empty set. Close the message (Return) and open
        the set that was in front again, so Live is never left blocked."""
        from zpkt.ableton_live import config, session, ui

        try:
            if ui.dialogs():
                ui.osa(
                    f'tell application "{config.rig().live_app}" to activate\ndelay 0.4\n'
                    'tell application "System Events" to key code 36',
                    timeout=15,
                )
                time.sleep(1.0)
            if front and not is_patch(front):
                session.open_set(client, front, save_current=False, timeout_s=300.0)
        except (ui.UiError, session.Guard) as exc:
            self.waves.append({"restore_failed": str(exc)})
