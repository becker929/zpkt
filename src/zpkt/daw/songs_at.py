"""Which song somebody was working on at a time, from what the machine wrote down by itself.

A person says "the hats are too loud" and names no song: they are looking at it. But whoever learns from that has to know
the song, so that nothing is learned from one that is locked (zpkt.daw.locked). These files have a song and a time:

    <sets_dir>/changes/<set>.jsonl       a value of the mix that moved, and when (zpkt.ableton_live.changes)
    a set's Backup folder                Live's own copies, one for each save: "HW003 [2026-12-01 101530].als"
    the sets themselves                  when each was saved last
    <data_dir>/audio-log.sqlite          what was measured of a song (zpkt.audio.audiolog)
    <project>/runs/<id>.json             a render of zpkt daw
    Live's Log.txt                       the sets that it opened

`near` answers a song only when everything within NEAR_S of the time is about that one. Two songs at once, or none: "".
"""

from __future__ import annotations

import bisect
import contextlib
import json
import re
import sqlite3
from collections.abc import Iterator, Sequence
from datetime import datetime
from pathlib import Path

from zpkt.ableton_live import config
from zpkt.daw import locked, runs

NEAR_S = 45 * 60.0  # before the time, and a third of it after
SAVED = re.compile(r"^(?P<name>.+?) \[(?P<t>\d{4}-\d\d-\d\d \d{6})\]$")
OPENED = re.compile(r"^(?P<t>\d{4}-\d\d-\d\dT[\d:.]+).*?(?P<file>[^/\"':]+)\.als\b")
# Copies that zpkt makes to try something in Live: nobody works on a song in them
OURS = re.compile(r"^(?:tmp|_|zpkt[-_ ]|patch|lab_wave|null|scratch)", re.I)

At = tuple[float, str, str]  # when, the song's key, which file says so


def _when(text: str, form: str) -> float:
    try:
        return datetime.strptime(text, form).timestamp()  # in the machine's own time, as it was written
    except ValueError:
        return 0.0


def _moved() -> Iterator[At]:
    for file in (config.rig().sets_dir / "changes").glob("*.jsonl"):
        for line in file.read_text(errors="replace").splitlines():
            if hit := re.search(r'"at":\s*"([\d-]+ [\d:]+)"', line):
                yield _when(hit[1], "%Y-%m-%d %H:%M:%S"), file.stem, "a change in the mix"


def _saved() -> Iterator[At]:
    for folder in {config.rig().sets_dir, config.rig().projects}:
        for file in folder.rglob("*.als"):
            if hit := SAVED.match(file.stem):
                yield _when(hit["t"], "%Y-%m-%d %H%M%S"), hit["name"], "a save in Live"
            elif file.parent.name != "Backup":
                yield file.stat().st_mtime, file.stem, "a save in Live"


def _measured() -> Iterator[At]:
    log = config.rig().data_dir / "audio-log.sqlite"
    if log.is_file():
        with contextlib.closing(sqlite3.connect(f"file:{log}?mode=ro", uri=True)) as db:
            for at, name in db.execute("SELECT at, set_name FROM readings"):
                yield float(at), str(name), "a measurement"


def _rendered() -> Iterator[At]:
    for name, where in runs.projects().items():
        for file in (where / "runs").glob("*.json"):
            with contextlib.suppress(ValueError, TypeError, AttributeError):
                yield float(json.loads(file.read_text()).get("began") or 0), name, "a render"


def _opened() -> Iterator[At]:
    rig = config.rig()
    if rig.live_prefs_dir and (told := rig.live_prefs_dir / "Log.txt").is_file():
        with told.open(errors="replace") as lines:
            for line in lines:
                if ".als" in line and (hit := OPENED.match(line)):
                    yield _when(hit["t"][:19], "%Y-%m-%dT%H:%M:%S"), hit["file"], "Live opened it"


def all_of_them() -> list[At]:
    """Every time that a file says which song it was, the oldest first. A file that can't be read says nothing."""
    out = set[At]()
    for source in (_moved, _saved, _measured, _rendered, _opened):
        with contextlib.suppress(OSError, sqlite3.Error):
            for t, name, how in source():
                one = locked.key(name)
                if t > 0 and one and not OURS.match(Path(name).name):
                    out.add((t, one, how))
    return sorted(out)


def near(known: Sequence[At], t: float) -> tuple[str, str]:
    """(the song that was worked on at `t`, how that is known), or ("", "") when nothing or more than one song was."""
    if not t:
        return "", ""
    some = known[bisect.bisect_left(known, (t - NEAR_S,)) : bisect.bisect_right(known, (t + NEAR_S / 3, "\uffff"))]
    songs = {song for _t, song, _how in some}
    if len(songs) != 1:
        return "", ""
    how = min(some, key=lambda at: abs(at[0] - t))[2]
    return next(iter(songs)), f"{how} near that time"
