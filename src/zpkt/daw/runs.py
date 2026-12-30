"""The record of what zpkt.daw is doing and has done: the projects it knows, and each run's state and log lines.

    <data_dir>/daw/projects.json     {name: folder} of every project imported on this rig
    <project>/runs/<id>.json         one run: what, state (running, done, failed), began, ended, error, result
    <project>/runs/<id>.log          its lines, as they were said

The progress page (zpkt.app.adapters.daw) and `zpkt daw status` only read these files, so they show a run from any
process, and a run that died without saying so (its process is gone) reads as "stopped".
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import TracebackType
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw.model import Project, ProjectError

_behind: ThreadPoolExecutor | None = (
    None  # who writes the records down, where nobody shall wait for it (`write_behind`)
)
_ids: set[str] = set()  # of this process's runs
WAITS_S = 20.0  # for another program that changes the song
_held = threading.local()  # the songs that this thread is changing


def write_behind(on: bool) -> None:
    """In a process that stays: runs are written down by a thread of their own, in order. The disk they are on may be a
    slow one that is busy, and an edit is not heard any later for that. Off: once all of them are there."""
    global _behind
    was, _behind = _behind, None
    if was is not None:
        was.shutdown()
    if on:
        _behind = ThreadPoolExecutor(1, thread_name_prefix="daw-runs")


def _put(work: Callable[[], object]) -> None:
    if _behind is None:
        work()
    else:
        _behind.submit(work)


def home() -> Path:
    return config.rig().data_dir / "daw"


def _book(file: Path) -> dict[str, str]:
    """Every project written down, those whose folder is not there now included (its disk may be unplugged)."""
    try:
        book = json.loads(file.read_text())
    except (OSError, ValueError):
        return {}
    return {str(name): str(folder) for name, folder in book.items()} if isinstance(book, dict) else {}


def projects(file: Path | None = None) -> dict[str, Path]:
    """The projects that can be opened now."""
    book = _book(file or home() / "projects.json")
    return {name: Path(folder) for name, folder in book.items() if (Path(folder) / "project.json").is_file()}


def register(project: Project, file: Path | None = None) -> None:
    """Write the project down. The others stay, whether or not their folders are there now."""
    file = file or home() / "projects.json"
    book = {**_book(file), project.data["name"]: str(project.dir)}
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_name(f".{file.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(book, indent=1, sort_keys=True))
    os.replace(tmp, file)


def find(key: str, file: Path | None = None) -> Project:
    """The project named `key`, or the one in the folder `key`."""
    known = projects(file)
    if key in known:
        return Project.load(known[key])
    if (Path(key).expanduser() / "project.json").is_file():
        return Project.load(Path(key).expanduser())
    raise KeyError(
        f"no project {key!r}; the projects are {', '.join(sorted(known)) or '(none: zpkt daw new NAME --tempo 128)'}"
    )


@contextlib.contextmanager
def alone(folder: str | Path) -> Iterator[None]:
    """One program at a time reads a song, changes it and saves it: the chat, an agent's `zpkt daw set`, the one in Rust. Of two
    at once, the later one would write over what the other did. **The song is read in here**, else it may be an old one.

    The lock is a file on this machine, `<data_dir>/daw/locks/<song>.lock`. It ends with the program, however that ends."""
    name = hashlib.sha256(str(Path(folder).resolve()).encode()).hexdigest()[:16]
    mine: set[str] = _held.__dict__.setdefault("songs", set())
    if name in mine:
        yield
        return
    locks = home() / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    file, until = os.open(locks / f"{name}.lock", os.O_RDWR | os.O_CREAT, 0o600), time.monotonic() + WAITS_S
    try:
        while True:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > until:
                    raise ProjectError(
                        f"another program has been changing this song for {WAITS_S:g} s, so it stays as it is. Try again"
                    ) from None
                time.sleep(0.005)
        mine.add(name)
        try:
            yield
        finally:
            mine.discard(name)
    finally:
        os.close(file)


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class Run:
    """One run, written down as it goes: `with Run(project, "render", {...}) as run: run.log("...")`."""

    def __init__(self, project: Project, what: str, asked: dict[str, Any] | None = None) -> None:
        self.dir = project.dir / "runs"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.id = f"{time.strftime('%Y%m%d-%H%M%S')}-{what}"
        same = 1
        while self.id in _ids or (self.dir / f"{self.id}.json").exists():  # another in the same second
            same += 1
            self.id = f"{self.id.removesuffix(f'-{same - 1}')}-{same}"
        _ids.add(self.id)
        self.record: dict[str, Any] = {
            "id": self.id, "what": what, "asked": asked or {}, "state": "running", "began": time.time(),
            "pid": os.getpid(),
        }  # fmt: skip
        self.echo = True

    def _write(self) -> None:
        text, file = json.dumps(self.record, indent=1, default=str), self.dir / f"{self.id}.json"

        def write() -> None:
            tmp = file.with_suffix(".json.tmp")
            tmp.write_text(text)
            os.replace(tmp, file)

        _put(write)

    def _add(self, text: str) -> None:
        def add() -> None:
            with (self.dir / f"{self.id}.log").open("a") as f:
                f.write(text)

        _put(add)

    def log(self, line: str) -> None:
        if self.echo:
            print(line, flush=True)
        self._add(f"{time.strftime('%H:%M:%S')} {line}\n")

    def result(self, **values: Any) -> None:
        self.record.setdefault("result", {}).update(values)
        self._write()

    def __enter__(self) -> Run:
        self._write()
        return self

    def __exit__(self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        self.record["ended"] = time.time()
        if exc is None:
            self.record["state"] = "done"
        else:
            self.record["state"] = "failed"
            self.record["error"] = f"{type(exc).__name__}: {exc}"
            self.log("failed: " + self.record["error"])
            self._add("".join(traceback.format_exception(kind, exc, tb)))
        self._write()


def order(ident: str) -> tuple[str, int]:
    """Sorts the ids of runs of one kind by time: the tenth of a second comes after the second."""
    first, _, last = ident.rpartition("-")
    return (first, int(last)) if last.isdigit() and not first.isdigit() else (ident, 1)


def recent(project: Project, most: int = 20) -> list[dict[str, Any]]:
    """The project's latest runs, newest first, each with its last log lines."""
    out = []
    for file in sorted((project.dir / "runs").glob("*.json"), reverse=True)[:most]:
        try:
            record = json.loads(file.read_text())
        except (OSError, ValueError):
            continue
        if record.get("state") == "running" and not _alive(int(record.get("pid", 0) or 0)):
            record["state"] = "stopped"
            record["error"] = "its process is gone and it never said it finished"
        try:
            record["lines"] = file.with_suffix(".log").read_text(errors="replace").splitlines()[-40:]
        except OSError:
            record["lines"] = []
        out.append(record)
    return out
