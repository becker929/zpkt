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
import shutil
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from zpkt.daw import importer
from zpkt.daw.render import pan_gains
from zpkt.live import als

if TYPE_CHECKING:
    from zpkt.daw.render import Render

PATCH_NAMES = ("lab_dawpatch_a", "lab_dawpatch_b")
TRACKS = ("AudioTrack", "MidiTrack", "GroupTrack", "ReturnTrack")
SEND_OFF = "0.0003162277571"


POST_FX = "PostFxOut"
MAX_FADER = 1.99  # Live's fader stops at +6 dB
POST_MIXER = "TrackOut"  # Live's name for a track's output after its fader ("Post Mixer"); a wrong name is silence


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
        self.names: dict[str, str] = {}  # fingerprint -> the patch track whose export is that job's audio
        self.at: dict[str, tuple[str, str]] = {}  # fingerprint -> (track id, tap): where a listener finds it
        self.derive: dict[str, tuple[str, float, float]] = {}  # fingerprint -> (another, left, right): it, divided
        self.elems: dict[str, ET.Element] = {}
        self.pushed: set[str] = set()  # tracks that already play into another track
        self.faders = {j["deps"][0]: j for j in render.jobs.values() if j["kind"] == "fader"}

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
        _set(track, "DeviceChain/MainSequencer/MonitoringEnum", 2)  # off: it plays its clip, or is told to listen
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

    def _fader(self, track: ET.Element, fader: dict[str, Any]) -> None:
        _set(track, "DeviceChain/Mixer/Volume/Manual", repr(float(fader["volume"])))
        _set(track, "DeviceChain/Mixer/Pan/Manual", repr(float(fader["pan"])))

    def _fader_over(self, fp: str) -> dict[str, Any] | None:
        """The fader job that follows `fp`, when Live can do it on the same track: it is still to be made, and
        loud enough on both sides that the sound before it can be had back from the sound after it."""
        fader = self.faders.get(fp)
        if fader is None or self.render.path(fader["fp"]).exists():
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
        if self.render.path(fp).exists():
            self.at[fp] = (self._place(self._new_shell(f"in{len(self.at):03d}", fp)), POST_MIXER)
            return self.at[fp]
        job = self.render.jobs[fp]
        if job["kind"] == "live":
            self.add(job)
            return self.at[fp]
        if job["kind"] == "fader":
            dep = job["deps"][0]
            if self.render.jobs[dep]["kind"] == "live" and not self.render.path(dep).exists():
                self.add(self.render.jobs[dep])  # the stage's own track carries the fader, when it can
            if fp not in self.at:
                self._bus(job, [(dep, 1.0)], fader=job)
            return self.at[fp]
        if job["kind"] == "mix":
            self._bus(job, list(zip(job["deps"], job["gains"], strict=True)), fader=self._fader_over(fp))
            return self.at[fp]
        raise PatchError(f"a {job['kind']} job cannot be done inside Live")

    def _bus(self, job: dict[str, Any], parts: list[tuple[str, float]], fader: dict[str, Any] | None) -> None:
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

    def _feed(self, track: ET.Element, ident: str, name: str, parts: list[tuple[str, float]]) -> None:
        """The track hears the sum of `parts` (each a fingerprint and a gain)."""
        _set(track, "DeviceChain/MainSequencer/MonitoringEnum", 0)
        flat: list[tuple[str, float]] = []

        def spread(fp: str, gain: float) -> None:
            job = self.render.jobs[fp]
            if job["kind"] == "mix" and not self.render.path(fp).exists() and fp not in self.at:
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

    def _rekey(self, track: ET.Element, keys: list[dict[str, Any]]) -> None:
        """Point each keyed device at the track of the set that holds its key's audio."""
        made: dict[int, tuple[str, str]] = {}
        for key in keys:
            if not key["fp"]:
                continue
            if self.render.path(key["fp"]).exists() and key["fp"] not in self.at:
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

    def add(self, job: dict[str, Any]) -> str:
        """The track for one stage of Live's; answers its name. Asking twice makes it once."""
        if job["fp"] in self.at:
            return self.names.get(job["fp"], "")
        name = f"dp{len(self.names):03d}"
        original = self.originals[job["track"]]
        wanted = set(job["devices"])
        ours = bool(job["input"]) and self.render.path(job["input"]).exists()
        if job["source"]:
            track = copy.deepcopy(original)
            devices = track.find("DeviceChain/DeviceChain/Devices")
            assert devices is not None
            for i, dev in enumerate(list(devices)):
                if i not in wanted:
                    devices.remove(dev)
                else:
                    _set(dev, "On/Manual", "true")  # asked for is on, whatever the set says (an edit can say so)
            self._neutral(track, name)
        else:
            track = self._new_shell(name, job["input"] if ours else None)
            devices = track.find("DeviceChain/DeviceChain/Devices")
            assert devices is not None
            source_devices = original.findall("DeviceChain/DeviceChain/Devices/*")
            for i in job["devices"]:
                kind = importer.role(source_devices[i])
                if kind != "audio":
                    what = "an instrument" if kind == "instrument" else "a MIDI effect"
                    raise PatchError(
                        f"{job['track_name']}: device {i} ({source_devices[i].tag}) is {what} and was asked to "
                        "follow audio; Live quits on such a set, so it was not made"
                    )
                devices.append(copy.deepcopy(source_devices[i]))
                _set(devices[-1], "On/Manual", "true")
            envelopes = track.find("AutomationEnvelopes/Envelopes")
            for env in original.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope"):
                if envelopes is not None:
                    envelopes.append(copy.deepcopy(env))
        self._prune_envelopes(track)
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
        if job["input"] and not ours and not job["source"]:
            self._feed(track, ident, name, [(job["input"], 1.0)])
        self._rekey(track, job["keys"])
        return name

    def save(self, path: Path) -> Path:
        _set(self.live, "NextPointeeId", self.next_id + 1)
        ET.indent(self.root, space="\t")
        als.save(self.tree, path, overwrite=True)
        return path


def build(render: Render, jobs: list[dict[str, Any]], path: Path, work: Path) -> Builder:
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


class Door:
    """Runs a wave in Live, through the zpkt app."""

    def __init__(self, restore: bool = True) -> None:
        self.restore = restore
        self.waves: list[dict[str, Any]] = []
        self.front: str | None = None  # the set that was in front before the first wave

    def close(self) -> None:
        """Open the set that was in front before the first wave again. Once, after the last wave: a song takes far
        longer to open than a patch set, so going back between waves would be most of a render's time."""
        from zpkt.live import session
        from zpkt.live.app_transport import via_app

        front, self.front = self.front, None
        if not (self.restore and front and front not in PATCH_NAMES):
            return
        began = time.time()
        try:
            session.open_set(via_app("cli"), front, save_current=False, timeout_s=300.0)
            self.waves.append({"restored": front, "seconds": round(time.time() - began, 1)})
        except session.Guard as exc:  # the render is done; say that the old set did not come back
            self.waves.append({"restore_failed": str(exc)})

    def run(self, jobs: list[dict[str, Any]], render: Render) -> None:
        import soundfile as sf

        from zpkt.live import render as live_render
        from zpkt.live import rig, session
        from zpkt.live.app_transport import via_app

        began = time.time()
        home = Path(render.project.data["source"]["als"]).parent
        front, _guessed = session.front_set()
        if self.front is None:  # a patch set left in front by a run that was cut short: go back to the song instead
            self.front = Path(render.project.data["source"]["als"]).stem if front in PATCH_NAMES else front
        name = next(n for n in PATCH_NAMES if n != front)
        work = render.project.dir / "patch" / f"{int(began)}"
        made = build(render, jobs, home / f"{name}.als", work)
        names = made.names
        built = time.time()
        client = via_app("cli")
        try:
            session.open_set(client, name, save_current=front not in PATCH_NAMES, timeout_s=300.0)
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
        ready = time.time()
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
            for fp, track_name in names.items():
                if render.path(fp).exists():
                    continue  # a file of ours, there only to be heard by a stage
                job = render.jobs[fp]
                file = work / f"x {track_name}.wav"
                if not file.is_file():
                    raise PatchError(f"Live wrote no file for {job['track_name']} ({track_name})")
                data, rate = sf.read(file, dtype="float32", always_2d=True)
                if rate != render.rate:
                    raise PatchError(f"Live exported at {rate} Hz, not {render.rate}")
                audio = np.zeros((2, render.frames), dtype=np.float32)
                n = min(render.frames, len(data))
                audio[:, :n] = data[:n].T[:2] if data.shape[1] > 1 else np.repeat(data[:n].T, 2, axis=0)
                render.keep(fp, audio)
            for fp, (after, left, right) in made.derive.items():
                if not render.path(fp).exists():  # the sound before the fader, from the sound after it
                    render.keep(fp, render.load(after) / np.array([[left], [right]], dtype=np.float32))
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
        self.waves.append(wave)
        render.log(f"live  {wave['build_s']} s to build, {wave['open_s']} s to open, {wave['export_s']} s to export")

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
