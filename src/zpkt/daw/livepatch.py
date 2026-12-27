"""Patch out to Live: the stages only Live can render, sent to it as one small set and one export.

    door = livepatch.Door()                    # goes through the zpkt app, the one door to Live
    render.Render(project, 0, 64, live=door).run(["Main"])

For a wave of stages `build` writes a patch set beside the project's own set: one track per stage, named dp000,
dp001, ... A stage that starts at a track's own clips is that track as saved, cut down to the stage's devices. A
stage in the middle of a chain is a bare audio track holding one unwarped clip of the audio the engine made so far,
at the same place in the song, followed by the stage's devices as saved. A device keyed from another track gets a
silent-output track holding that key's audio. Every fader is at 0 dB and in the middle, every send is off and the
returns and the main are empty, so each exported file is exactly the stage's output. Live opens the set, exports
every track over the render's range in one pass, and the set that was in front before is opened again.

The patch set is rebuilt from the set file the project was imported from, so Live's devices arrive exactly as saved.
"""

from __future__ import annotations

import copy
import os
import shutil
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from zpkt.live import als

if TYPE_CHECKING:
    from zpkt.daw.render import Render

PATCH_NAMES = ("lab_dawpatch_a", "lab_dawpatch_b")
TRACKS = ("AudioTrack", "MidiTrack", "GroupTrack", "ReturnTrack")
SEND_OFF = "0.0003162277571"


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
            self.originals[0] = copy.deepcopy(main)
        self.clip = next((copy.deepcopy(c) for c in live.iter("AudioClip")), None)
        self.shell = next((copy.deepcopy(t) for t in tracks if t.tag == "AudioTrack"), None)
        if self.clip is None or self.shell is None:
            raise PatchError("the set has no audio track with a clip to model the patch tracks on")
        for t in list(tracks):
            if t.tag != "ReturnTrack":
                tracks.remove(t)
        for t in [*tracks, main]:
            if t is not None:
                _clear(t.find("DeviceChain/DeviceChain/Devices"))
                _clear(t.find("AutomationEnvelopes/Envelopes"))
                _set(t, "DeviceChain/Mixer/Volume/Manual", 1)
        self.next_id = max(
            [int(_value(live, "NextPointeeId", "0"))]
            + [int(e.get("Id", "0")) + 1 for t in self.originals.values() for e in als.pointee_elements(t)]
            + [int(e.get("Id", "0")) + 1 for e in als.pointee_elements(self.root)]
        )
        self.next_track = max(self.originals) + 1000
        self.names: dict[str, str] = {}

    # ---- pieces ------------------------------------------------------------------------------------------------------

    def _wav(self, fp: str) -> Path:
        import soundfile as sf

        file = self.work / f"{fp}.wav"
        if not file.exists():
            sf.write(file, np.load(self.render.path(fp)).T, self.render.rate, subtype="FLOAT")
        return file

    def _audio_clip(self, fp: str) -> ET.Element:
        r = self.render
        file = self._wav(fp)
        seconds = r.frames / r.rate
        clip = copy.deepcopy(self.clip)
        assert clip is not None
        clip.set("Time", f"{r.start:g}")
        clip.set("Id", "0")
        for path, value in (
            ("CurrentStart", r.start),
            ("CurrentEnd", r.end),
            ("Loop/LoopStart", 0),
            ("Loop/LoopEnd", seconds),
            ("Loop/StartRelative", 0),
            ("Loop/LoopOn", "false"),
            ("Loop/OutMarker", seconds),
            ("Loop/HiddenLoopStart", 0),
            ("Loop/HiddenLoopEnd", seconds),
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

    def _neutral(self, track: ET.Element, name: str, out: str = "AudioOut/Main") -> None:
        """The track plays straight to the main at 0 dB: no group, no sends, no mixer automation."""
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
        _set(mixer, "Volume/Manual", 1)
        _set(mixer, "Pan/Manual", 0)
        _set(mixer, "Speaker/Manual", "true")
        _set(mixer, "SoloSink", "false")
        if mixer is not None:
            for send in mixer.findall("Sends/TrackSendHolder/Send/Manual"):
                send.set("Value", SEND_OFF)

    def _prune_envelopes(self, track: ET.Element) -> None:
        """Keep only the automation of the devices still on the track."""
        devices = track.find("DeviceChain/DeviceChain/Devices")
        kept = {e.get("Id") for e in devices.iter("AutomationTarget")} if devices is not None else set()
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
        if fp:
            events = track.find("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events")
            assert events is not None
            events.append(self._audio_clip(fp))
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
        track.set("Id", str(self.next_track))
        self.next_track += 1
        return track.get("Id", "")

    def _rekey(self, track: ET.Element, keys: list[dict[str, Any]]) -> None:
        """Point each keyed device at a new silent-output track that holds the key's audio."""
        made: dict[int, str] = {}
        for key in keys:
            if key["fp"]:
                shell = self._new_shell(f"key{len(self.tracks)}", key["fp"], out="AudioOut/None")
                self.tracks.insert(0, shell)  # before the returns: Live refuses a set whose returns are not last
                made[key["track"]] = self._fresh(shell)
        for side in track.iter("SideChain"):
            target = side.find("RoutedInput/Routable/Target")
            value = target.get("Value", "") if target is not None else ""
            if target is None or not value.startswith("AudioIn/Track."):
                continue
            was = int(value.split(".")[1].split("/")[0])
            target.set("Value", f"AudioIn/Track.{made[was]}/PostFxOut" if was in made else "AudioIn/None")

    # ---- a stage -----------------------------------------------------------------------------------------------------

    def add(self, job: dict[str, Any]) -> str:
        name = f"dp{len(self.names):03d}"
        original = self.originals[job["track"]]
        wanted = set(job["devices"])
        if job["source"]:
            track = copy.deepcopy(original)
            devices = track.find("DeviceChain/DeviceChain/Devices")
            assert devices is not None
            for i, dev in enumerate(list(devices)):
                if i not in wanted:
                    devices.remove(dev)
            self._neutral(track, name)
        else:
            track = self._new_shell(name, job["input"])
            devices = track.find("DeviceChain/DeviceChain/Devices")
            assert devices is not None
            source_devices = original.findall("DeviceChain/DeviceChain/Devices/*")
            for i in job["devices"]:
                devices.append(copy.deepcopy(source_devices[i]))
            envelopes = track.find("AutomationEnvelopes/Envelopes")
            for env in original.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope"):
                if envelopes is not None:
                    envelopes.append(copy.deepcopy(env))
        self._prune_envelopes(track)
        self._fresh(track)
        self._rekey(track, job["keys"])
        self.tracks.insert(0, track)
        self.names[job["fp"]] = name
        return name

    def save(self, path: Path) -> Path:
        _set(self.live, "NextPointeeId", self.next_id + 1)
        ET.indent(self.root, space="\t")
        als.save(self.tree, path, overwrite=True)
        return path


def build(render: Render, jobs: list[dict[str, Any]], path: Path, work: Path) -> dict[str, str]:
    """Write the patch set for `jobs` at `path`; answers each job's fingerprint and the track that renders it."""
    work.mkdir(parents=True, exist_ok=True)
    builder = Builder(render, work)
    for job in jobs:
        builder.add(job)
    builder.save(path)
    report = als.check(str(path))
    if report.problems:
        path.unlink()
        raise PatchError("the patch set failed its checks and was not given to Live: " + "; ".join(report.problems[:4]))
    return builder.names


class Door:
    """Runs a wave in Live, through the zpkt app."""

    def __init__(self, restore: bool = True) -> None:
        self.restore = restore
        self.waves: list[dict[str, Any]] = []

    def run(self, jobs: list[dict[str, Any]], render: Render) -> None:
        import soundfile as sf

        from zpkt.live import render as live_render
        from zpkt.live import rig, session
        from zpkt.live.app_transport import via_app

        began = time.time()
        home = Path(render.project.data["source"]["als"]).parent
        front, _guessed = session.front_set()
        name = next(n for n in PATCH_NAMES if n != front)
        work = render.project.dir / "patch" / f"{int(began)}"
        names = build(render, jobs, home / f"{name}.als", work)
        client = via_app("cli")
        try:
            opened = session.open_set(client, name, timeout_s=300.0)
        except session.Guard as exc:
            kept = work / "refused.als"
            shutil.copyfile(home / f"{name}.als", kept)
            if not rig.live_running():
                raise LiveDied(
                    f"Live quit while it opened the patch set ({len(jobs)} stages). The set is kept at {kept}; "
                    "start Live again with `zpkt live rig reset`."
                ) from exc
            self._recover(client, front)
            raise PatchError(
                f"Live did not open the patch set ({exc}); it is kept at {kept}; see the end of Live's Log.txt"
            ) from exc
        try:
            out = work / "x.wav"
            live_render.export(
                client,
                out,
                render.start,
                render.end - render.start,
                mode="All Individual Tracks",
                bits=32,
                sample_rate=render.rate,
                tempo=render.tempo,
                silent_ok=True,
            )
            for job in jobs:
                file = work / f"x {names[job['fp']]}.wav"
                if not file.is_file():
                    raise PatchError(f"Live wrote no file for {job['track_name']} ({names[job['fp']]})")
                data, rate = sf.read(file, dtype="float32", always_2d=True)
                if rate != render.rate:
                    raise PatchError(f"Live exported at {rate} Hz, not {render.rate}")
                audio = np.zeros((2, render.frames), dtype=np.float32)
                n = min(render.frames, len(data))
                audio[:, :n] = data[:n].T[:2] if data.shape[1] > 1 else np.repeat(data[:n].T, 2, axis=0)
                tmp = render.cache / f"{job['fp']}.tmp.npy"
                np.save(tmp, audio)
                os.replace(tmp, render.path(job["fp"]))
        finally:
            if self.restore and front and front not in PATCH_NAMES:
                try:
                    session.open_set(client, front, save_current=False, timeout_s=300.0)
                except session.Guard as exc:  # the render is done; say that the old set did not come back
                    self.waves.append({"restore_failed": str(exc)})
        self.waves.append(
            {"stages": len(jobs), "set": name, "opened_s": round(opened, 1), "seconds": round(time.time() - began, 1)}
        )

    def _recover(self, client: Any, front: str) -> None:
        """Live refused the patch set: it shows a message over an empty set. Close the message (Return) and open
        the set that was in front again, so Live is never left blocked."""
        from zpkt.live import config, session, ui

        try:
            if ui.dialogs():
                ui.osa(
                    f'tell application "{config.rig().live_app}" to activate\ndelay 0.4\n'
                    'tell application "System Events" to key code 36',
                    timeout=15,
                )
                time.sleep(1.0)
            if front and front not in PATCH_NAMES:
                session.open_set(client, front, save_current=False, timeout_s=300.0)
        except (ui.UiError, session.Guard) as exc:
            self.waves.append({"restore_failed": str(exc)})
