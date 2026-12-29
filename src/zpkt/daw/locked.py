"""The locked songs: what was asked about them is for testing, and nothing may ever learn from it.

A planner that has seen a song once knows it. So a fair test needs whole songs that were never in a prompt as an example,
never made into invented data, and never trained on. One rule decides, in one place, and whatever learns has to ask it:

    side(song)             "test"      the song is locked
                           "neither"   nobody knows the song, so it may be a locked one
                           "learn"     everything else
    guard(rows, by)        the rows, for something that learns. It raises when one is not to be learned from, and writes
                           down that `by` learned

`pick` chooses once among the songs that were asked about so far, in an order that nobody chose (a hash of the name). It
locks songs until FIRST asks are behind the lock, never the one with the most asks, and never more than half of them all.
What it chose is in <data_dir>/daw/plans/locked.json. It can be chosen again only while nothing has learned yet. A song that comes up later is locked when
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


def side(song: str | None, kept: Row | None = None) -> str:
    """Where something that was said about this song belongs: "test", "learn", or "neither" when nobody knows the song."""
    if not key(song):
        return "neither"
    return "test" if is_locked(song, kept) else "learn"


def _learned() -> Path:
    return runs.home() / "plans" / "learned.jsonl"


def guard(rows: Iterable[Row], by: str) -> list[Row]:
    """These rows, each with its `song`, for something that learns: a training, invented data, examples in a prompt. `by`:
    what it is. From then on the songs can't be picked again."""
    rows, kept = list(rows), _list()
    wrong = sum(side(row.get("song"), kept) != "learn" for row in rows)
    if wrong:
        raise Locked(
            f"{wrong} of these {len(rows)} are about a locked song, or nobody knows which: nothing may learn from them"
        )
    if rows:
        home()
        line = json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "by": by, "rows": len(rows)})
        with os.fdopen(os.open(_learned(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
            f.write(line + "\n")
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


def pick(asks: Mapping[str, int], again: bool = False) -> dict[str, bool]:
    """Choose once. What was chosen before stays, and a song that is new since then goes by its hash. `again`: choose anew,
    as when the songs of more asks are known. Never once something has learned: a song that it knows can't be a test."""
    file, before = _file(), Row()
    if file.exists():
        songs: dict[str, bool] = _list()["songs"]
        if not again:
            return songs
        if _learned().exists():
            raise Locked("something has learned already (learned.jsonl), so the songs stay as they are")
        before = json.loads(file.read_text())
    home()
    out = chosen({key(song): n for song, n in asks.items() if key(song)})
    row = {"v": 1, "t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "songs": out, "also": before.get("also") or {}}
    if before:
        row["before"] = [*(before.get("before") or []), {"t": before.get("t"), "songs": before["songs"]}]
    tmp = file.with_name(f".{file.name}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(row, f, indent=1)
    os.replace(tmp, file)
    return out


# ---- what there is -----------------------------------------------------------------------------------------------------


def counts(rows: Iterable[Row]) -> Row:
    """What the lock leaves for a test and for learning, in numbers alone. `rows`: the compiled asks
    (scripts/compile_transcripts.py)."""
    kept = _list()
    songs = [key(row.get("song")) for row in rows if row.get("sound")]
    by_song = Counter(song for song in songs if song)
    sides = Counter(side(song, kept) for song in songs)
    shut = {song for song in by_song if is_locked(song, kept)}
    return {
        "asks": len(songs), "asks whose song is known": sum(by_song.values()), "songs": len(by_song), "songs locked": len(shut),
        "asks to test with": sides["test"], "asks to learn from": sides["learn"], "asks for neither": sides["neither"],
        "asks per locked song": sorted((n for song, n in by_song.items() if song in shut), reverse=True),
        "asks per open song": sorted((n for song, n in by_song.items() if song not in shut), reverse=True),
    }  # fmt: skip


def main() -> None:
    p = argparse.ArgumentParser(description="The locked songs: which asks are for testing alone. Prints numbers only.")
    p.add_argument("--pick", action="store_true", help="choose the songs, if that was not done yet")
    p.add_argument("--again", action="store_true", help="with --pick: choose anew, while nothing has learned yet")
    args = p.parse_args()
    rows = list[Row]()
    with contextlib.suppress(OSError):
        rows = [json.loads(line) for line in (runs.home() / "transcripts.jsonl").read_text().splitlines()]
    if args.pick:
        from zpkt.daw import examples

        pick(Counter(key(row.get("song")) for row in rows if row.get("sound") and key(row.get("song"))), args.again)
        if (examples.home() / "decisions.jsonl").exists():
            examples.write()  # what was approved about a locked song leaves the training file
    print("chosen" if _file().exists() else "not chosen yet: only the hash decides (--pick chooses)")
    print("\n".join(f"  {what}: {n}" for what, n in counts(rows).items()))


if __name__ == "__main__":
    main()
