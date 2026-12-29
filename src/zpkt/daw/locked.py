"""The locked songs: what was asked about them is for testing, and nothing may ever learn from it.

A planner that has seen a song once knows it. So a fair test needs whole songs that were never in a prompt as an example,
never made into invented data, and never trained on. One rule decides, in one place, and whatever learns has to ask it:

    side(song, session)    "test"      the song is locked
                           "neither"   nobody knows the song, and a locked one was worked on in the same session
                           "learn"     everything else
    guard(rows)            the rows that may be learned from; it raises when one of them is of a locked song

`pick` chooses once among the songs that were asked about so far, in an order that nobody chose (a hash of the name). It
locks songs until FIRST asks are behind the lock, never the one with the most asks, and never more than half of them all.
What it chose is in <data_dir>/daw/plans/locked.json, and is not chosen again. A song that comes up later is locked when
its hash says so: one in ONE_IN. So the test grows with the rest, and nobody has to remember to lock anything.

A song has many names: "HW003 drums", "song_HW003_drums", "hw003 v2.als". `key` makes them one. `also` in the file adds
what it cannot see: {"also": {"night drive": "hw003"}}.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import time
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from zpkt.daw import runs

FIRST = 50  # asks behind the lock that the first pick aims for
ONE_IN = 5  # of the songs that come later
Row = dict[str, Any]


class Locked(RuntimeError):
    """Something was about to learn from a locked song."""


def home() -> Path:
    """The folder of the plans, which nobody else may look into."""
    folder = runs.home() / "plans"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder.chmod(0o700)
    return folder


def _file() -> Path:
    return runs.home() / "plans" / "locked.json"


def _list() -> Row:
    """What was chosen. A file that cannot be read stops everything: better no lesson than one from the test."""
    try:
        kept = json.loads(_file().read_text())
        return {"songs": dict(kept["songs"]), "also": dict(kept.get("also") or {})}
    except FileNotFoundError:
        return {"songs": {}, "also": {}}
    except (OSError, ValueError, KeyError, TypeError) as why:
        raise Locked(f"{_file()} can't be read, so nothing may be learned from: {why}") from why


# ---- a song and its names ----------------------------------------------------------------------------------------------

CATALOGUE = re.compile(r"(?<![a-z0-9])([a-z]{2,4})[ _-]?(\d{3})(?!\d)")  # HW003: what a person numbers their songs with
NOT_A_NAME = re.compile(
    r"\b(?:song|lab|copy|orig(?:inal)?|short|long|edit|final|new|old|test|mix|master|drums?|stems?|version|take|project|set"
    r"|v ?\d+|\d+)\b"
)


def key(name: str | None) -> str:
    """One name for a song, whatever its set, copy or project is called. "": there is no name to tell it by."""
    plain = Path(str(name or "")).name.lower()
    plain = re.sub(r"\.(?:als|adg|zpkt)$", "", plain)
    if hit := CATALOGUE.search(plain):
        return hit[1] + hit[2]
    words = re.sub(r"[\W_]+", " ", plain).strip()
    rest = " ".join(NOT_A_NAME.sub(" ", words).split())
    return rest or words


def _turn(song: str) -> int:
    return int(hashlib.sha256(f"locked\n{song}".encode()).hexdigest()[:12], 16)


def is_locked(song: str | None, kept: Row | None = None) -> bool:
    """Is this song (any name of it) for testing alone? A song without a name is not; see `side`."""
    kept, one = kept or _list(), key(song)
    one = kept["also"].get(one, one)
    if one in kept["songs"]:
        return bool(kept["songs"][one])
    return bool(one) and _turn(one) % ONE_IN == 0


def side(song: str | None, session_songs: Iterable[str | None] = (), kept: Row | None = None) -> str:
    """Where something that was said about this song belongs. `session_songs`: the others of the same session."""
    kept = kept or _list()
    if is_locked(song, kept):
        return "test"
    if not key(song) and any(is_locked(other, kept) for other in session_songs):
        return "neither"
    return "learn"


def guard(rows: Iterable[Row]) -> list[Row]:
    """These rows, each with its `song`, for something that learns: a training, invented data, examples in a prompt."""
    rows, kept = list(rows), _list()
    wrong = sum(is_locked(row.get("song"), kept) for row in rows)
    if wrong:
        raise Locked(f"{wrong} of these {len(rows)} are about a locked song: nothing may learn from them")
    return rows


# ---- the first pick ----------------------------------------------------------------------------------------------------


def chosen(asks: Mapping[str, int]) -> dict[str, bool]:
    """Which of these songs to lock, by how much was asked about each."""
    most, half = max(asks, key=lambda song: (asks[song], song), default=""), sum(asks.values()) / 2
    out, n = dict.fromkeys(asks, False), 0
    for song in sorted(asks, key=_turn):
        if song != most and n < FIRST and n + asks[song] <= half:
            out[song], n = True, n + asks[song]
    return out


def pick(asks: Mapping[str, int]) -> dict[str, bool]:
    """Choose once. What was chosen before stays, and a song that is new since then goes by its hash."""
    file = _file()
    if file.exists():
        songs: dict[str, bool] = _list()["songs"]
        return songs
    home()
    out = chosen({key(song): n for song, n in asks.items() if key(song)})
    row = {"v": 1, "t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "songs": out, "also": {}}
    with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(row, f, indent=1)
    return out


# ---- what there is -----------------------------------------------------------------------------------------------------


def with_songs(rows: Iterable[Row]) -> list[Row]:
    """The compiled asks (scripts/compile_transcripts.py) with their song. One that names none gets its session's, when
    that session worked on one song only."""
    rows = [row for row in rows if row.get("sound")]
    of = dict[str, set[str]]()
    for row in rows:
        of.setdefault(str(row.get("session")), set()).update({key(row.get("song"))} - {""})
    out = []
    for row in rows:
        others = of[str(row.get("session"))]
        only = next(iter(others)) if len(others) == 1 else ""
        out.append({**row, "song": key(row.get("song")) or only, "session_songs": sorted(others)})
    return out


def counts(rows: Iterable[Row]) -> Row:
    """What the lock leaves for a test and for learning, in numbers alone."""
    rows, kept = with_songs(rows), _list()
    by_song = Counter(row["song"] for row in rows if row["song"])
    sides = Counter(side(row["song"], row["session_songs"], kept) for row in rows)
    songs = Counter("locked" if is_locked(song, kept) else "open" for song in by_song)
    return {
        "asks": len(rows), "asks whose song is known": sum(by_song.values()), "songs": len(by_song),
        "songs locked": songs["locked"], "asks to test with": sides["test"], "asks to learn from": sides["learn"],
        "of those, asks whose song nobody knows": sum(
            not row["song"] and side("", row["session_songs"], kept) == "learn" for row in rows),
        "asks for neither": sides["neither"],
        "asks per locked song": sorted((n for song, n in by_song.items() if is_locked(song, kept)), reverse=True),
        "asks per open song": sorted((n for song, n in by_song.items() if not is_locked(song, kept)), reverse=True),
    }  # fmt: skip


def main() -> None:
    p = argparse.ArgumentParser(description="The locked songs: which asks are for testing alone. Prints numbers only.")
    p.add_argument("--pick", action="store_true", help="choose the songs, if that was not done yet")
    args = p.parse_args()
    rows = list[Row]()
    with contextlib.suppress(OSError):
        rows = [json.loads(line) for line in (runs.home() / "transcripts.jsonl").read_text().splitlines()]
    if args.pick:
        from zpkt.daw import examples

        pick(Counter(row["song"] for row in with_songs(rows) if row["song"]))
        if (examples.home() / "decisions.jsonl").exists():
            examples.write()  # what was approved about a locked song leaves the training file
    print("chosen" if _file().exists() else "not chosen yet: only the hash decides (--pick chooses)")
    print("\n".join(f"  {what}: {n}" for what, n in counts(rows).items()))


if __name__ == "__main__":
    main()
