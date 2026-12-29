"""Versions of a song: `zpkt daw save`, `versions`, `open`, `compare`. A version holds what the song is, and no sound.

    versions.save(project, "kick up")     the song as it is now, as a version
    versions.listed(project)              the versions, the oldest first
    versions.put_back(project, "3")       a version into the song. What was there is saved first, if it wasn't yet
    versions.taken(project, "3")          a version as a project of its own, to render it and leave the song as it is

    <project>/versions/0003.gz            line 1: its number, name, time and what it needs. Then project.json, as it was

**It is small.** project.json packs to a tenth of its size or less. Plug-in states and Live's XML are blobs, which never
change and which the versions share. So a version names them, as the song does.

**Its sound is made again** when it is opened or compared. What the cache still has is not made twice.

**It opens as it was**, whatever was changed since:

- project.json comes back to the last letter.
- The stand-ins for Live's devices come back too (`substitutes.json`). Their states are kept as blobs, because a new fit
  writes its files anew.
- The Live set may have been saved since. A song is imported again when its set has changed, and that would mix the two.
  So an opened version takes the set of today as seen (`source.sha`), and keeps the one it came from as `source.was`.
- A sound file on a track is not copied. When one has changed or is gone, that is said.
"""

from __future__ import annotations

import gzip
import json
import os
import stat
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from zpkt.daw import substitute
from zpkt.daw.model import PROJECT, VERSION, Project, ProjectError, sha

Row = dict[str, Any]
FOLDER = "versions"
FORM = 1
NOW = "now"  # the song as it is, where a version is asked for
LONGEST = 80  # letters of a name


def folder(project: Project) -> Path:
    return project.dir / FOLDER


# ---- the song as it is ------------------------------------------------------------------------------------------------


def _text(project: Project) -> bytes:
    """project.json as it is on the disk. An opened version's set is the one it came from again."""
    held = (project.dir / PROJECT).read_bytes()
    data = json.loads(held)
    source = data.get("source") or {}
    if "was" not in source:
        return held
    source["sha"] = source.pop("was")
    return json.dumps(data, indent=1).encode()


def _stand_ins(project: Project) -> str | None:
    try:
        return (project.dir / substitute.FILE).read_text()
    except OSError:
        return None


def _mark(text: bytes, stand_ins: str | None, states: dict[str, str]) -> str:
    """The same for two versions that are the same song. A stand-in's state counts by what is in it, not by its file."""
    table = None if stand_ins is None else _with_states(json.loads(stand_ins), states)
    return sha(text + b"\0" + json.dumps(table).encode())


def _with_states(held: Any, states: dict[str, str]) -> Any:
    """A table of stand-ins, with other names for some states."""
    if isinstance(held, dict):
        return {
            key: states.get(value, value) if key == "state" and isinstance(value, str) else _with_states(value, states)
            for key, value in held.items()
        }
    return [_with_states(value, states) for value in held] if isinstance(held, list) else held


def _states(stand_ins: str | None) -> dict[str, bytes]:
    """The states that the table names and that are there."""
    out = {}
    for state in sorted(set(_named(json.loads(stand_ins or "[]"), "state"))):
        try:
            out[state] = Path(state).expanduser().read_bytes()
        except OSError:
            continue  # the song plays without that one now, and says so
    return out


def _now(project: Project) -> tuple[bytes, str | None, dict[str, bytes], str]:
    """The song as it is: project.json, its stand-ins, their states, and its mark."""
    text, stand_ins = _text(project), _stand_ins(project)
    states = _states(stand_ins)
    return text, stand_ins, states, _mark(text, stand_ins, {state: sha(held) for state, held in states.items()})


def _named(held: Any, key: str) -> Iterator[str]:
    """Every file that `held` names under this key, however deep."""
    if isinstance(held, dict):
        for name, value in held.items():
            if name == key and isinstance(value, str):
                yield value
            else:
                yield from _named(value, key)
    elif isinstance(held, list):
        for value in held:
            yield from _named(value, key)


def sounds(data: Row) -> list[str]:
    """The sound files that a song plays."""
    return sorted(set(_named(data["tracks"], "file")))


def _stamp(file: str) -> list[int] | None:
    try:
        found = Path(file).stat()
    except OSError:
        return None
    return [found.st_size, found.st_mtime_ns] if stat.S_ISREG(found.st_mode) else None


# ---- what is kept -----------------------------------------------------------------------------------------------------


def _files(project: Project) -> list[Path]:
    return sorted(f for f in folder(project).glob("*.gz") if f.stem.isdigit())


def heads(project: Project) -> list[Row]:
    """What each version says of itself, the oldest first."""
    out = []
    for file in _files(project):
        try:
            with gzip.open(file) as held:
                out.append(json.loads(held.readline()))
        except (OSError, EOFError, ValueError):
            continue  # damaged: the others can still be opened
    return sorted(out, key=lambda row: int(row["n"]))


def _told(head: Row, now: str) -> Row:
    return {**{key: head[key] for key in ("n", "name", "saved", "edits")}, "now": head["mark"] == now}


def listed(project: Project) -> list[Row]:
    """[{"n", "name", "saved": seconds since 1970, "edits": how many, "now": is it the song as it is?}]"""
    now = _now(project)[3]
    return [_told(head, now) for head in heads(project)]


def label(row: Row) -> str:
    return f'{row["n"]} "{row["name"]}"' if row["name"] else str(row["n"])


def _name(name: str) -> str:
    name = " ".join(name.split())
    if (name.isascii() and name.isdigit()) or name.lower() == NOW:
        raise ProjectError(f"a version can't be called {name!r}: that already means another one")
    if len(name) > LONGEST:
        raise ProjectError(f"a version's name has at most {LONGEST} letters")
    return name


def save(project: Project, name: str = "") -> Row:
    """Keep the song as it is as a version, and answer its row. A song that is kept already is not kept twice, unless it
    gets another name."""
    name, known, (text, stand_ins, states, mark) = _name(name), heads(project), _now(project)
    if same := [head for head in known if head["mark"] == mark and name in ("", head["name"])]:
        return {**_told(same[-1], mark), "new": False}
    data = json.loads(text)
    head = {
        "form": FORM, "n": 1 + max((int(head["n"]) for head in known), default=0), "name": name, "saved": time.time(),
        "edits": len(data.get("edits", [])), "mark": mark, "stand_ins": stand_ins,
        "states": {state: project.put(held) for state, held in states.items()},
        "sounds": {file: _stamp(file) for file in sounds(data)},
    }  # fmt: skip
    folder(project).mkdir(exist_ok=True)
    file = folder(project) / f"{head['n']:04d}.gz"
    tmp = file.with_name(f".{file.name}.{os.getpid()}.tmp")
    tmp.write_bytes(gzip.compress(json.dumps(head).encode() + b"\n" + text, mtime=0))
    os.replace(tmp, file)
    return {**_told(head, mark), "new": True}


def _held(project: Project, key: str | int) -> tuple[Row, bytes]:
    """The version of this number, or the newest of this name."""
    asked, known = " ".join(str(key).split()), heads(project)
    found = [head for head in known if asked in (str(head["n"]), head["name"])]
    if not found:
        names = ", ".join(label(head) for head in known) or "none: zpkt daw save SONG"
        raise ProjectError(f"there is no version {asked}. The versions are {names}")
    head = found[-1]
    if head["form"] != FORM:
        raise ProjectError(f"version {label(head)} was saved by a newer zpkt")
    text = gzip.decompress((folder(project) / f"{int(head['n']):04d}.gz").read_bytes()).partition(b"\n")[2]
    if _mark(text, head["stand_ins"], head["states"]) != head["mark"]:
        raise ProjectError(f"version {label(head)} is damaged, so the song stays as it is")
    return head, text


def _set_now(data: Row) -> str | None:
    """The Live set's fingerprint as it is now, or None where the set is not there."""
    try:
        return sha(Path(data["source"]["als"]).read_bytes())
    except (OSError, KeyError):
        return None


def _checked(head: Row, data: Row) -> str | None:
    """Can it be opened as it was? Answers `_set_now`."""
    now = _set_now(data)
    if data.get("version") != VERSION and now not in (None, data["source"].get("sha")):
        raise ProjectError(
            f"version {label(head)} is from an older zpkt, which has to read the Live set again. The set was changed "
            "since, so the version can't be made as it was"
        )
    return now


def _their_stand_ins(project: Project, head: Row) -> str | None:
    """The table of stand-ins. A state whose file is another one by now is read from its blob."""
    if head["stand_ins"] is None:
        return None
    there = _states(head["stand_ins"])
    moved = {
        state: str(project.dir.resolve() / "blobs" / blob)
        for state, blob in head["states"].items()
        if state not in there or sha(there[state]) != blob
    }
    return json.dumps(_with_states(json.loads(head["stand_ins"]), moved), indent=1) if moved else str(head["stand_ins"])


def _changed(head: Row) -> list[str]:
    """What is said of the sound files that are not as they were."""
    out = []
    for file, was in head["sounds"].items():
        if was is not None and (now := _stamp(file)) != was:
            out.append(f"{file} " + ("is not there any more" if now is None else "was changed since"))
    return out


def taken(project: Project, key: str | int) -> tuple[Row, Project, list[Row], list[str]]:
    """A version to be rendered, and the song stays as it is: its row, the version as a project in the same folder, the rows
    of its stand-ins, and what is not as it was."""
    head, text = _held(project, key)
    data = json.loads(text)
    now = _checked(head, data)
    if data.get("version") != VERSION and now is not None:
        raise ProjectError(f"version {label(head)} is from an older zpkt. Open it once: that reads the Live set again")
    table = json.loads(_their_stand_ins(project, head) or "[]")
    return _told(head, ""), Project(project.dir, data), table, _changed(head)


def put_back(project: Project, key: str | int) -> Row:
    """Put a version into the song: {"opened": its row, "saved": the row of the song as it was, or None where a version
    had it already, "notes": what is not as it was}."""
    head, text = _held(project, key)
    data, notes = json.loads(text), _changed(head)
    now = _checked(head, data)
    kept = None
    if not any(row["now"] for row in listed(project)):
        kept = save(project, f"before opening {head['n']}")
    if now is not None and now != data["source"].get("sha"):
        data["source"]["was"], data["source"]["sha"] = data["source"].get("sha"), now
        text = json.dumps(data, indent=1).encode()
        notes.append("the Live set was changed since. The song stays as it is in this version")
    table, file = _their_stand_ins(project, head), project.dir / substitute.FILE
    if table != _stand_ins(project):
        if table is None:
            file.unlink(missing_ok=True)
        else:
            _write(file, table.encode())
        notes.append("the stand-ins for Live's devices are this version's own again")
    _write(project.dir / PROJECT, text)
    return {"opened": _told(head, head["mark"]), "saved": kept, "notes": notes}


def _write(file: Path, held: bytes) -> None:
    tmp = file.with_name(f".{file.name}.{os.getpid()}.tmp")
    tmp.write_bytes(held)
    os.replace(tmp, file)


# ---- two of them ------------------------------------------------------------------------------------------------------


def differs(one: Project, other: Project) -> tuple[list[str], list[str]]:
    """The edits that only the first has, and those that only the other has."""

    def but(some: list[str], others: list[str]) -> list[str]:
        left, out = list(others), []
        for line in some:
            if line in left:
                left.remove(line)
            else:
                out.append(line)
        return out

    a, b = (list(p.data.get("edits", [])) for p in (one, other))
    return but(a, b), but(b, a)
