"""A render without Live: what the song still lacks for it, and what of its sound Live made before.

    lacks.missing(project, jobs)        # {"Kick bus": ["Saturator", "Glue Compressor"], "Lead": ["Operator"]}
    lacks.said(missing)                 # the same as the words a person or an agent reads
    lacks.borrowed(render, goals)       # {"Vox": ["Reverb"]}: this sound came out of the cache, and Live made it

`zpkt daw` never opens Live by itself. A stage that the renderer cannot run gets its stand-in (zpkt.daw.substitute),
or the sound that is in the cache already. With neither the render stops and says which devices are missing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from zpkt.daw import plan
from zpkt.daw.jobs import LiveJob
from zpkt.daw.model import Device, Project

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
