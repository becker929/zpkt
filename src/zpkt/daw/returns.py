"""A return that plays into a track, not into the main, arrives there late.

Live lines every track up for the main: each is held back by what the longest way to the main takes longer than
its own (delay compensation). A return is lined up as if it played straight into the main, also when its output
is another track. Its sound then enters that track later than the track's other inputs, by all the delay Live
counts between that track's input and the main. Measured on a copy of HW002 with sends up (44.1 kHz, Live 12.4):
68 samples into its Premaster (the Limiter's look-ahead of 1.5 ms counts 65 samples, 3 ms 129, 6 ms 257; its
oversampled Saturator 3), 582 into any of its buses. A device that is switched off counts as before. With the
return moved by that much the Premaster is Live's to -152 dB; without, to -11 dB.

The renderer does not know what delay Live counts for each of its devices, so it asks Live, once a set: `measure`
writes a copy of the set in which every device is switched off (every track of the copy is then a plain sum, and
its delays are still the set's), sends one track to each such return, has Live export the copy's tracks and reads
off them how late the return sits in the track it plays into. The numbers stay in the project (`late`), a sample
rate each, for as long as the set's tracks and devices are the ones measured.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from zpkt.daw import places, runs
from zpkt.daw.model import Project, Track, sha

if TYPE_CHECKING:
    from collections.abc import Callable

WINDOW = 32.0  # beats of the set the copy is exported over
SPAN = 16384  # samples: the latest a return is looked for
LEFT_DB = -60.0  # what may be left of the return in the track once it is put where it was found: else no answer
SEND_OFF = "0.0003162277571"

_seen: dict[tuple[str, str], dict[str, dict[str, int]]] = {}  # what this process measured, a project folder and key


class NotMeasured(RuntimeError):
    """Live's stems of the copy did not say how late a return is."""


def into_tracks(project: Project) -> list[Track]:
    """The returns whose output is a track."""
    return [t for t in project.returns if str(t["out"]).startswith("track:")]


def target(project: Project, ret: Track) -> Track:
    return project.track(int(str(ret["out"]).split(":")[1]))


def key(project: Project) -> str:
    """Names the set as far as its delays go: every track's place and its devices as they were imported."""
    rows = [
        [t["id"], t["kind"], t["out"], t["group"], [[d["kind"], d.get("print") or d.get("name")] for d in t["devices"]]]
        for t in project.tracks
    ]
    return sha(json.dumps(rows, sort_keys=True, default=str).encode())[:16]


def known(project: Project, ret: Track, rate: int) -> int | None:
    """How many samples late the return is where it plays, if that was measured for the set as it is."""
    name = key(project)
    for late in (project.data.get("late"), _seen.get((str(project.dir), name))):
        if late and late.get("key", name) == name:
            found = late.get(str(ret["id"]), {}).get(str(rate))
            if found is not None:
                return int(found)
    return None


def keep(project: Project, found: dict[int, int], rate: int) -> None:
    """Write what was measured into the project: the one in hand and the one in its folder."""
    with runs.alone(project.dir):
        _keep(project, found, rate)


def _keep(project: Project, found: dict[int, int], rate: int) -> None:
    name = key(project)
    held = [project.data]
    try:
        on_disk = Project.load(project.dir)
        held.append(on_disk.data)
    except Exception:
        on_disk = None
    for data in held:
        late = data.get("late")
        if not late or late.get("key") != name:
            late = data["late"] = {"key": name}
        for ident, samples in found.items():
            late.setdefault(str(ident), {})[str(rate)] = int(samples)
    _seen[(str(project.dir), name)] = dict(project.data["late"])
    if on_disk is not None:
        on_disk.save()


def plan(project: Project) -> dict[str, Any]:
    """Which track sends to which return in the copy, and the beats that are exported."""
    wanted = into_tracks(project)
    if not wanted:
        return {"senders": {}, "start": 0.0, "end": 0.0}
    barred: set[int] = set()  # a track on a return's way to the main cannot send to it: Live switches that send off
    for ret in wanted:
        track = target(project, ret)
        while track["kind"] != "main" and track["id"] not in barred:
            barred.add(track["id"])
            out = str(track["out"])
            if out.startswith("track:"):
                track = project.track(int(out.split(":")[1]))
            elif out == "group":
                track = project.track(track["group"])
            else:
                break
    can = [
        t
        for t in project.tracks
        if t["kind"] == "audio" and t.get("clips") and t["id"] not in barred and len(t["sends"]) >= len(project.returns)
    ]
    if not can:
        raise NotMeasured("the set has no audio track with a clip that could be sent to its returns")
    first = min(can, key=lambda t: min(c["start"] for c in t["clips"]))
    start = float(int(min(c["start"] for c in first["clips"])))
    end = start + WINDOW
    in_window = [t for t in can if any(c["start"] < end and c["end"] > start for c in t["clips"])]
    senders = {}
    for k, ret in enumerate(wanted):
        senders[str(ret["id"])] = in_window[k % len(in_window)]["id"]
    return {"senders": senders, "start": start, "end": end}


def build(project: Project, made: dict[str, Any], path: Path) -> Path:
    """The copy of the project's set that says how late its returns are: every device off, each track named by
    its id, one track sent to each return that plays into a track and nothing else sent there."""
    from zpkt.ableton_live import als

    tree = als.load(project.data["source"]["als"])
    root = tree.getroot()
    assert root is not None
    tracks = {int(t.get("Id", "-1")): t for t in root.findall("LiveSet/Tracks/*")}
    for elem in [*tracks.values(), *root.findall("LiveSet/MainTrack"), *root.findall("LiveSet/MasterTrack")]:
        for on in elem.findall("DeviceChain/DeviceChain/Devices/*/On/Manual"):
            on.set("Value", "false")
    order = [t["id"] for t in project.returns]
    wanted = into_tracks(project)
    plain = {t["id"] for t in wanted} | {target(project, t)["id"] for t in wanted}
    senders = {int(ret): sender for ret, sender in made["senders"].items()}
    for ident, elem in tracks.items():
        for part, value in (("Name/EffectiveName", f"p{ident}"), ("Name/UserName", f"p{ident}")):
            found = elem.find(part)
            if found is not None:
                found.set("Value", value)
        mixer = elem.find("DeviceChain/Mixer")
        if mixer is None:
            continue
        if ident in plain or ident in senders.values():
            _set(mixer, "Speaker/Manual", "true")
        if ident in plain:
            _set(mixer, "Volume/Manual", "1")
            _set(mixer, "Pan/Manual", "0")
        for index, send in enumerate(mixer.findall("Sends/TrackSendHolder/Send/Manual")):
            if index < len(order) and order[index] in senders:
                send.set("Value", "1" if senders[order[index]] == ident else SEND_OFF)
    als.save(tree, path, overwrite=True)
    return path


def _set(elem: Any, path: str, value: str) -> None:
    found = elem.find(path)
    if found is not None:
        found.set("Value", value)


def lag(rest: np.ndarray, sound: np.ndarray, span: int = SPAN) -> int:
    """How many samples later than in `sound` its content sits in `rest` (0 to `span`)."""
    a, b = rest.sum(axis=0), sound.sum(axis=0)
    size = 1 << int(np.ceil(np.log2(len(a) + len(b))))
    cross = np.fft.irfft(np.fft.rfft(a, size) * np.conj(np.fft.rfft(b, size)), size)
    return int(np.argmax(np.abs(cross[: span + 1])))


def _level(a: np.ndarray) -> float:
    return float(20.0 * np.log10(np.sqrt(np.mean(a.astype(np.float64) ** 2)) + 1e-30))


def read(project: Project, work: Path, prefix: str = "p") -> dict[int, int]:
    """How late each return is in the track it plays into, from Live's stems of the copy `build` made."""
    import soundfile as sf

    def stem(ident: int) -> np.ndarray:
        named = re.compile(rf"{re.escape(prefix)} (?:[A-Z]+-)?p{ident}\.wav")  # Live puts a return's letter first
        files = [f for f in work.iterdir() if named.fullmatch(f.name)]
        if len(files) != 1:
            raise NotMeasured(f"Live wrote {len(files)} files for {project.track(ident)['name']}")
        audio, _rate = sf.read(files[0], dtype="float64", always_2d=True)
        return np.asarray(audio.T)

    found: dict[int, int] = {}
    by_target: dict[int, list[Track]] = {}
    for ret in into_tracks(project):
        by_target.setdefault(target(project, ret)["id"], []).append(ret)
    for ident, rets in by_target.items():
        track = project.track(ident)
        rest = stem(ident)
        for feeder in project.feeders(track):
            if feeder["kind"] != "return":
                rest = rest - stem(feeder["id"])[:, : rest.shape[1]]
        sounds = {ret["id"]: stem(ret["id"])[:, : rest.shape[1]] for ret in rets}
        total = sum(sounds.values())
        if _level(np.asarray(total)) < -120.0:
            raise NotMeasured(f"nothing came out of the returns that play into {track['name']}")
        for ret in rets:
            found[ret["id"]] = lag(rest, sounds[ret["id"]])
        for ret in rets:
            late = found[ret["id"]]
            moved = np.zeros_like(rest)
            moved[:, late:] = sounds[ret["id"]][:, : rest.shape[1] - late]
            rest = rest - moved
        left = _level(rest) - _level(np.asarray(total))
        if left > LEFT_DB:
            names = ", ".join(ret["name"] for ret in rets)
            raise NotMeasured(
                f"{names} in {track['name']}: {left:.0f} dB is left with the returns put where they seem to be"
            )
    return found


def measure(project: Project, rate: int, door: Any, log: Callable[[str], None] | None = None) -> dict[int, int]:
    """Ask Live how late the project's returns are where they play into a track, and keep the answer."""
    from zpkt.daw import livepatch

    say = log or (lambda _line: None)
    began = time.time()
    made = plan(project)
    home = Path(project.data["source"]["als"]).parent
    tag = f"{livepatch.PATCH_PREFIX}{sha(str(home.resolve()).encode())[:6]}"
    name = door.spare((f"{tag}_p", f"{tag}_q"))  # Live does not open again the set it has in front
    work = places.trips(project) / f"late-{int(began)}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        build(project, made, home / f"{name}.als")
        door.export(project, name, made["start"], made["end"], rate, work / "p.wav")
        found = read(project, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    keep(project, found, rate)
    try:
        from zpkt.daw import logbook

        logbook.late(project, found, rate)
    except Exception as exc:
        say(f"the audio log did not take the returns' delay: {exc}")
    for ret in into_tracks(project):
        say(
            f"live  {ret['name']} plays into {target(project, ret)['name']} {found[ret['id']]} samples late "
            f"(asked of Live in {time.time() - began:.1f} s)"
        )
    return found
