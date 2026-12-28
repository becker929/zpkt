"""The record of what zpkt.daw is doing and has done: the projects it knows, and each run's state and log lines.

    <data_dir>/daw/projects.json     {name: folder} of every project imported on this rig
    <project>/runs/<id>.json         one run: what, state (running, done, failed), began, ended, error, result
    <project>/runs/<id>.log          its lines, as they were said

The progress page (zpkt.app.adapters.daw) and `zpkt daw status` only read these files, so they show a run from any
process, and a run that died without saying so (its process is gone) reads as "stopped".
"""

from __future__ import annotations

import json
import os
import time
import traceback
from pathlib import Path
from types import TracebackType
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw.model import Project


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
    raise KeyError(f"no project {key!r}; the projects are {', '.join(sorted(known)) or '(none: zpkt daw import SET)'}")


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
        while (self.dir / f"{self.id}.json").exists():  # another in the same second
            same += 1
            self.id = f"{self.id.removesuffix(f'-{same - 1}')}-{same}"
        self.record: dict[str, Any] = {
            "id": self.id, "what": what, "asked": asked or {}, "state": "running", "began": time.time(),
            "pid": os.getpid(),
        }  # fmt: skip
        self.echo = True

    def _write(self) -> None:
        tmp = self.dir / f"{self.id}.json.tmp"
        tmp.write_text(json.dumps(self.record, indent=1, default=str))
        os.replace(tmp, self.dir / f"{self.id}.json")

    def log(self, line: str) -> None:
        with (self.dir / f"{self.id}.log").open("a") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {line}\n")
        if self.echo:
            print(line, flush=True)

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
            with (self.dir / f"{self.id}.log").open("a") as f:
                f.write("".join(traceback.format_exception(kind, exc, tb)))
        self._write()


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
