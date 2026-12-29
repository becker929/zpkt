"""A render without Live: what the song still lacks for it, and what of its sound Live made before.

    lacks.missing(project, jobs)        # {"Kick bus": ["Saturator", "Glue Compressor"], "Lead": ["Operator"]}
    lacks.said(missing)                 # the same as the words a person or an agent reads
    lacks.borrowed(render, goals)       # {"Vox": ["Reverb"]}: this sound came out of the cache, and Live made it

`zpkt daw` never opens Live by itself. A stage that the renderer cannot run gets its stand-in (zpkt.daw.substitute),
or the sound that is in the cache already. With neither the render stops and says which devices are missing.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from zpkt.daw import plan
from zpkt.daw.jobs import LiveJob
from zpkt.daw.model import Device, Project, ProjectError, Track

if TYPE_CHECKING:
    from zpkt.daw.render import Render

# The names Live shows, where the tag in its files is another word.
SHOWN = {
    "AudioEffectGroupDevice": "Audio Effect Rack",
    "DrumGroupDevice": "Drum Rack",
    "Eq8": "EQ Eight",
    "FilterEQ3": "EQ Three",
    "InstrumentGroupDevice": "Instrument Rack",
    "InstrumentVector": "Wavetable",
    "MidiEffectGroupDevice": "MIDI Effect Rack",
    "MultiSampler": "Sampler",
    "OriginalSimpler": "Simpler",
    "StereoGain": "Utility",
    "UltraAnalog": "Analog",
}


def shown(device: Device) -> str:
    """A device by the name a person knows it by: "GlueCompressor" is "Glue Compressor"."""
    if device["kind"] != "live" or device["tag"].startswith("MxDevice"):  # a plug-in, or a Max for Live device
        return device["name"]
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", device["tag"])
    return SHOWN.get(device["tag"], re.sub(r"\d+$", "", spaced))


def _reasons(project: Project, job: LiveJob) -> list[str]:
    """What about this stage the renderer cannot run."""
    track = project.track(job["track_name"])
    if job.get("whole"):
        return [flag for flag in plan.whole(track)]
    devices = [d for d in track["devices"] if d["index"] in job["devices"] and not plan.hosted(d)]
    found = [shown(d) for d in devices]
    if job["source"] and all(clip["kind"] == "audio" for clip in track["clips"]):
        return ["a stretched audio clip", *found]
    return found or ["an instrument for its notes"]


def missing(project: Project, jobs: Iterable[LiveJob]) -> dict[str, list[str]]:
    """What the renderer cannot run in these stages, by track."""
    out: dict[str, list[str]] = {}
    for job in jobs:
        names = out.setdefault(job["track_name"], [])
        names += [name for name in _reasons(project, job) if name not in names]
    return out


def lacking(track: Track) -> list[str]:
    """What the renderer cannot run of this track, whether or not its sound is in the cache."""
    if whole := plan.whole(track):
        return whole
    found = [shown(d) for d in track["devices"] if d["on"] and d["kind"] != "pass" and not plan.hosted(d)]
    if plan.source(track) != "live":
        return found
    if all(clip["kind"] == "audio" for clip in track["clips"]):
        return ["a stretched audio clip", *found]
    return found or ["an instrument for its notes"]


@dataclass
class Without:
    """What a render went without (`zpkt daw render --rest`), by track."""

    tracks: dict[str, list[str]] = field(default_factory=dict)  # with clips of their own: not heard at all
    devices: dict[str, list[str]] = field(default_factory=dict)  # buses, groups, returns, the Main: heard without these

    def lines(self) -> list[str]:
        return [
            f"{start}: {name}: {', '.join(what)}"
            for start, rows in ((LEFT_OUT, self.tracks), (PLAYED_WITHOUT, self.devices))
            for name, what in rows.items()
        ]


LEFT_OUT, PLAYED_WITHOUT = "left out, zpkt daw cannot play it yet", "played without what zpkt daw cannot play yet"


def _cut_down(track: Track) -> None:
    """The track without what the renderer cannot run. One with clips of its own gives no sound then: without its
    instrument or an effect it would be another sound. What plays through it is still heard."""
    whole = plan.whole(track)
    track["flags"] = [flag for flag in track["flags"] if flag not in whole]
    track["devices"] = [d for d in track["devices"] if not d["on"] or d["kind"] == "pass" or plan.hosted(d)]
    track["clips"] = []


def rest(render: Render, project: Project, targets: Sequence[str]) -> tuple[Project, Without]:
    """The song without the tracks and devices that only Live can play and has not played, or the song itself. A song
    that lacks nothing costs one look at its tracks."""
    without = Without()
    while True:
        heard = plan.heard(project) | {project.track(name)["id"] for name in targets}
        lack = {t["id"]: what for t in project.tracks if t["id"] in heard and (what := lacking(t))}
        if not lack:
            return project, without
        fork, gone = render.fork(project), dict[int, list[str]]()
        for ident, what in lack.items():  # each asked by itself: two tracks that play the same have one job
            track = project.track(ident)
            try:
                fp = fork.post(track) if plan.whole(track) else fork.pre(track)
                missing_ = fp is not None and fork.for_live([fp])
            except ProjectError:  # its clips were edited, and are Live's to play: that would stop the render too
                missing_ = True
            if missing_:
                gone[ident] = what
        if not gone:
            return project, without  # it is all in the cache
        project = Project(project.dir, copy.deepcopy(project.data))
        for track in project.tracks:
            if track["id"] in gone:
                rows = without.tracks if track["clips"] else without.devices
                rows[track["name"]] = gone[track["id"]]
                _cut_down(track)


def listed(tracks: dict[str, list[str]]) -> str:
    return "\n".join(f"  {name}: {', '.join(what)}" for name, what in tracks.items())


def said(tracks: dict[str, list[str]]) -> str:
    n = len(tracks)
    return (
        f"zpkt daw cannot play {n} track{'' if n == 1 else 's'} of this song yet, so nothing was rendered.\n"
        f"{listed(tracks)}\n"
        "Give each device a stand-in in the project's substitutes.json, or switch it off with `zpkt daw set`."
    )


def borrowed(render: Render, goals: Sequence[str | None]) -> dict[str, list[str]]:
    """Of the sound of these jobs, what Live made in an earlier render, by track. It came out of the cache."""
    seen, stack, lives = set[str](), [fp for fp in goals if fp], list[LiveJob]()
    while stack:
        fp = stack.pop()
        if fp in seen:
            continue
        seen.add(fp)
        job = render.jobs[fp]
        if job["kind"] == "live":
            lives.append(job)
        stack.extend(job["deps"])
    return missing(render.project, sorted(lives, key=lambda job: job["track_name"]))


def borrowed_said(tracks: dict[str, list[str]]) -> str:
    return f"Live made some of this sound in an earlier render, and it came from the cache:\n{listed(tracks)}"
