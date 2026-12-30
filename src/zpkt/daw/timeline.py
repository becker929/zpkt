"""The whole song as the pages draw it: its tracks as lanes, and what plays in each clip (static/shell/timeline.js).

    view(project)    {"tempo", "bars", "beats_per_bar", "locators", "tracks", "clips", "files"}
        tracks       [{"id", "name", "color", "muted", "hush", "regions": [{"id", "start", "end", "name", "color", "muted"}]}]
        clips        {region's id: what plays in it}: a file and how it lies on the beats, or notes
        files        the files of the audio clips. The page must not see them: whoever serves this gives each another name

It is the form that zpkt.app.deskstate and zpkt.app.clipview give for a song in Live, so one page draws both. Here it comes
from the project alone, and Live has no part in it.

What is silent looks silent, also where the track's own switch is on: who is heard, and why not, says zpkt.daw.chat_ears,
as in the chat. A clip that is heard in some of its bars only is drawn in pieces, and each piece has the clip's id."""

from __future__ import annotations

import functools
import math
import re
from typing import Any

from zpkt.daw import chat_ears
from zpkt.daw.model import AudioClip, Clip, MidiClip, Project, Track
from zpkt.daw.words import BAR

Row = dict[str, Any]
MAX_NOTES = 2000  # of one clip
# A track's colour is a number in its set. These are the colours that Live shows for them, in its order, 7 letters apart.
COLORS = (
    "ff94a6 ffa529 cc9927 f7f47c bffb00 1aff2f 25ffa8 5cffe8 8bc5ff 5480e4 92a7ff d86ce4 e553a0 ffffff "
    "ff3636 f66c03 99724b fff034 87ff67 3dc300 00bfaf 19e9ff 10a4ee 007dc0 886ce4 b677c6 ff39d4 d0d0d0 "
    "e2675a ffa374 d3ad71 edffae d2e498 bad074 9bc48d d4fde1 cdf1f8 b9c1e3 cdbbe4 ae98e5 e5dce1 a9a9a9 "
    "c6928b b78256 99836a bfba69 a6be00 7db04d 88c2ba 9bb3c4 85a5c2 8393cc a595b5 bf9fbe bc7196 7b7b7b "
    "af3333 a95131 724f41 dbc300 85961f 539f31 0a9c8e 236384 1a2f96 2f52a2 624bad a34bad cc2e6e 3c3c3c"
)


@functools.lru_cache(maxsize=1024)
def _color(file: str) -> str:
    """The colour that a track has in its set. It stands near the top, before the clips. A blob never changes."""
    try:
        with open(file, "rb") as held:
            found = re.search(rb'<Color Value="(\d+)"', held.read(16384))
    except OSError:
        return ""
    color = COLORS[7 * int(found[1]) :][:6] if found else ""
    return f"#{color}" if color else ""


def _audio(clip: AudioClip, tempo: float) -> Row:
    """The file, and where in it the clip is: `sm` is the clip's own place at its start, `markers` are [second, place]."""
    out: Row = {"kind": "audio", "file": clip["file"], "warping": False, "sm": clip["from_s"], "looping": False}
    if not clip["warped"]:
        speed = 2.0 ** (clip["pitch"] / 12.0)
        if speed == 1.0:
            return out
        # Another pitch runs through the file at another speed
        return out | {"warping": True, "markers": [[0.0, 0.0], [speed * 60.0 / tempo, 1.0]], "sm": clip["from_s"] * tempo / 60.0 / speed}  # fmt: skip
    loop = bool(clip.get("loop"))
    # Of a clip that is stretched unevenly the project has no markers: its file is drawn at the song's tempo then
    beat, at = 60.0 / (clip.get("bpm") or tempo), clip.get("at_s", 0.0)
    return out | {
        "warping": True,
        "markers": [[at, 0.0], [at + beat, 1.0]],
        "looping": loop,
        "sm": clip["from_s"] + (clip.get("rel", 0.0) if loop else 0.0),
        "ls": clip["from_s"],
        "le": clip["to_s"],
    }


def _midi(clip: MidiClip) -> Row:
    return {"kind": "midi", "looping": clip["loop_on"], "sm": clip["loop_start"] + clip["start_rel"],
            "ls": clip["loop_start"], "le": clip["loop_end"], "notes": clip["notes"][:MAX_NOTES]}  # fmt: skip


def _pieces(clip: Clip, heard: set[int]) -> list[tuple[float, float, bool]]:
    """The clip from beat to beat, and whether that part is silent."""
    start, end = clip["start"], clip["end"]
    if clip.get("off"):
        return [(start, end, True)]
    out = list[tuple[float, float, bool]]()
    first = math.floor(start / BAR) + 1
    for bar in range(first, max(first, math.ceil(end / BAR)) + 1):
        silent, until = bar not in heard, min(end, bar * BAR)
        if out and out[-1][2] == silent:
            out[-1] = (out[-1][0], until, silent)
        else:
            out.append((out[-1][1] if out else start, until, silent))
    return out


def _track(track: Track, row: Row, color: str, tempo: float) -> tuple[Row, dict[str, Row]]:
    regions, clips = list[Row](), dict[str, Row]()
    for n, clip in enumerate(track["clips"]):
        ident = f"t{track['id']}.{n}"
        inside = _midi(clip) if clip["kind"] == "midi" else _audio(clip, tempo)
        clips[ident] = {"start": clip["start"], "end": clip["end"], **inside}
        regions += [
            {"id": ident, "start": start, "end": end, "name": clip["name"], "color": color, "muted": silent}
            for start, end, silent in _pieces(clip, row["bars"])
        ]
    lane = {
        "id": f"t{track['id']}",
        "name": track["name"],
        "color": color,
        "muted": not row["bars"],
        "hush": row["why"],
    }
    return lane | {"regions": regions}, clips


def view(project: Project) -> Row:
    tracks, clips = list[Row](), dict[str, Row]()
    for track, row in zip(project.tracks, chat_ears.heard(project), strict=True):
        color = _color(str(project.dir / "blobs" / track["xml"])) if track["xml"] else ""
        lane, inside = _track(track, row, color, project.tempo)
        tracks.append(lane)
        clips |= inside
    return {
        "tempo": project.tempo,
        "beats_per_bar": BAR,
        "bars": max(1, math.ceil(project.end_beat() / BAR)),
        "locators": [],
        "tracks": tracks,
        "clips": clips,
        "files": sorted({one["file"] for one in clips.values() if one["kind"] == "audio"}),
    }
