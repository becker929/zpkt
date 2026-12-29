"""The renders of a song: which stay, and which go.

    renders.found(project)            every render in the project's folder, and why it stays or goes
    renders.clear(project)            delete those that go
    renders.trim(project)             the same after a render, where the rig asks for it: `zpkt daw renders --keep 5`

Every edit that is heard leaves a file of the whole song, 46 MB for two minutes, and an A/B leaves two or more. They are
made while somebody works. One can only be made again where its song was saved as a version (zpkt.daw.versions), or is still
what it was. A file that is meant to stay is an export (`zpkt daw export`): those have
a folder of their own, and nothing here touches it.

**What stays:**

- the latest renders, `KEEP` of them. A render is all that one command made: one with four variants counts once. The same
  sound rendered again counts once too.
- a file that a song or a version plays as a clip.
- the whole songs of the chat's last two messages in each song, so that before and after can still be switched.
- a file with a name that zpkt doesn't give. Somebody else put it there.

A listening round has copies of its own (zpkt.app.rounds), and so have the bars that the chat plays.

**Nothing goes by itself until somebody turns it on.** Then only what was made since goes by itself. What was there before
waits for `zpkt daw renders SONG --clear`.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from zpkt.daw import places, runs, versions, wav
from zpkt.daw.model import Project, ProjectError

Row = dict[str, Any]
KEEP = 5
CHATS = 2  # messages of a chat whose whole songs stay
SONG = re.compile(r".*_[\d.e+-]+_(?:[0-9a-f]{8}|silent)\.wav")  # as `Render.write` names a file
FIRST = re.compile(
    r".*_first_[0-9a-f]{8}\.wav"
)  # the edited place of one edit. Without a mark, the next takes its place


def _folder(project: Project) -> Path:
    return project.dir / "renders"


def _latest(project: Project, keep: int) -> tuple[float, set[str]]:
    """When the oldest of the latest renders began, and the files of all of them, by name. 0: there are no more than that."""
    seen, names = list[set[str]](), set[str]()
    records = sorted((project.dir / "runs").glob("*-render*.json"), key=lambda f: runs.order(f.stem), reverse=True)
    for file in records:
        try:
            record = json.loads(file.read_text())
            made = {Path(row["file"]).name for row in record["result"]["files"].values()}
            began = float(record["began"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue  # it made no file, or not yet
        if made and made not in seen:
            seen.append(made)
            names |= made
            if len(seen) == keep:
                return began, names
    return 0.0, names


def _played(folder: Path) -> set[str]:
    """The renders in this folder that a song or a version of one plays, by name."""
    out = set[str]()

    def look(files: list[str]) -> None:
        out.update(Path(file).name for file in files if Path(file).parent == folder or _same(Path(file).parent, folder))

    for project in _songs():
        look(versions.sounds(project.data))
        for head in versions.heads(project):
            look(list(head["sounds"]))
    return out


def _songs() -> list[Project]:
    out = []
    for where in runs.projects().values():
        try:
            out.append(Project.load(where))
        except (OSError, ValueError, RuntimeError):
            continue
    return out


def _same(one: Path, other: Path) -> bool:
    return one.name == other.name and one.resolve() == other.resolve()


def _offered(folder: Path) -> set[str]:
    """The whole songs that the chat can still switch between, by name."""
    out = set[str]()
    for file in (runs.home() / "chat").glob("*.jsonl"):
        left = CHATS
        try:
            lines = file.read_text().splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            try:
                row = json.loads(line)
                songs = [Path(row[key]) for key in ("song", "song_before") if row[key]] if row["type"] == "turn" else []
            except (ValueError, KeyError, TypeError):
                continue
            if songs:
                out.update(song.name for song in songs if _same(song.parent, folder))
                left -= 1
            if not left:
                break
    return out


def found(project: Project, keep: int = KEEP) -> list[Row]:
    """[{"file", "bytes", "made": seconds since 1970, "stays": why, or ""}], the oldest first."""
    folder, out = _folder(project), list[Row]()
    since, latest = _latest(project, keep)
    for file in folder.glob("*.wav") if folder.is_dir() else []:
        if ".tmp" in file.suffixes:
            continue
        try:
            made, size = file.lstat().st_mtime, file.stat().st_size
        except OSError:
            continue
        ours = SONG.fullmatch(file.name) or FIRST.fullmatch(file.name)
        why = "" if ours else "zpkt did not name it"
        if ours and (file.name in latest or not since or made >= since):
            why = "latest"
        out.append({"file": str(file), "bytes": size, "made": made, "stays": why})
    if any(not row["stays"] for row in out):  # the rest is only read where something would go
        played, offered = _played(folder), _offered(folder)
        for row in out:
            name = Path(row["file"]).name
            row["stays"] = row["stays"] or ("a song plays it" if name in played else "the chat offers it" if name in offered else "")  # fmt: skip
    return sorted(out, key=lambda row: (row["made"], row["file"]))


def clear(project: Project, keep: int = KEEP, since: float = 0.0) -> list[Row]:
    """Delete the renders that nothing keeps, and that were made after `since`. Answers their rows."""
    gone = []
    for row in found(project, keep):
        if not row["stays"] and row["made"] >= since:
            Path(row["file"]).unlink(missing_ok=True)
            gone.append(row)
    return gone


def trim(project: Project) -> None:
    """After a render: what the rig wants gone (`places.renders`)."""
    keep, since = places.renders()
    if keep:
        clear(project, keep, since)


# ---- a file that is meant to stay --------------------------------------------------------------------------------------


def place(project: Project, file: str) -> Path:
    """Where somebody wants a file. One that is there already is never written over."""
    to = Path(file).expanduser().absolute()
    if to.is_dir():
        return export_to(project, file)
    if to.exists():
        raise ProjectError(f"{to} is there already")
    return to


def export_to(project: Project, file: str | None = None, version: str = "") -> Path:
    """Where an export goes: this file, or one in this folder, or one in the project's own exports/."""
    if file and not Path(file).expanduser().is_dir():
        return place(project, file)
    home = Path(file).expanduser().absolute() if file else project.dir.absolute() / "exports"
    title = re.sub(r"[/:\\\x00-\x1f]+", "-", " - ".join(x for x in (str(project.data["name"]), version) if x))
    name, n = f"{title} {time.strftime('%Y-%m-%d %H.%M')}", 1
    while (to := home / f"{name}{f' ({n})' if n > 1 else ''}.wav").exists():
        n += 1
    return to


def put(made: Path, to: Path) -> None:
    """The finished file there too. On a disk that has clones it takes no room of its own until one of the two goes."""
    to.parent.mkdir(parents=True, exist_ok=True)
    tmp = to.with_name(f".{to.name}.tmp")
    tmp.unlink(missing_ok=True)
    if not wav.clone(made.resolve(), tmp):
        shutil.copyfile(made, tmp)
    tmp.rename(to)
