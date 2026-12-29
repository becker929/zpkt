"""`daw.render` by the `zpkt` program, when it runs `zpkt daw` itself (`ZPKT_DAW_RUST=on`, zpkt-daw/).

The app and the command then use the same open plug-ins: those that `zpkt daw keep` has. Without it the app opens each
of them once more, and a song's plug-ins take a gigabyte or two. The program is asked as a person asks it on the
command line. It says the edited place and what only Live has as lines of JSON meanwhile (`ZPKT_DAW_EVENTS=on`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ON = ("on", "1", "yes", "true")


def program() -> Path | None:
    """The program, if it does `zpkt daw` here and is there: `ZPKT_PROGRAM`, or the one beside this Python.
    A script there that starts the program will do too."""
    if os.environ.get("ZPKT_DAW_RUST", "").lower() not in ON:
        return None
    file = Path(os.environ.get("ZPKT_PROGRAM") or Path(sys.prefix, "bin", "zpkt"))
    try:
        with file.open("rb") as start:
            return None if b"zpkt.cli" in start.read(1000) else file  # that is the command which Python installs
    except OSError:
        return None


@dataclass
class Rendered:
    code: int = 1
    answer: dict[str, Any] = field(default_factory=dict)
    missing: dict[str, Any] | None = None  # what only Live can play, by track
    error: str = ""


@dataclass
class Asked:
    """One render that runs. `heard` is set once the edited place is there, or once it is known that none comes."""

    process: subprocess.Popen[str]
    heard: threading.Event
    done: Callable[[], Rendered]


def render(
    file: Path, folder: Path, names: Sequence[str], lines: Sequence[str], start: float, end: float | None,
    *, substitutes: bool, exact: bool, tell: Callable[[dict[str, Any]], None],
) -> Asked:  # fmt: skip
    """`tell` gets each edited place: its file, its track, and the beats where it begins and ends."""
    argv = [str(file), "daw", "render", str(folder), "--json", "--start", str(start)]
    argv += [word for name in names for word in ("--track", name)]
    argv += ["--end", str(end)] if end is not None else []
    argv += ["--variant", "; ".join(lines)] if lines else []
    argv += ["--substitutes" if substitutes else "--no-substitutes", *(["--exact"] if exact else [])]
    # The app has the edit model beside the command itself (`daw_commands.beside_the_model`).
    env = {**os.environ, "ZPKT_DAW_EVENTS": "on", "ZPKT_EDIT_MODEL_SHADOW": "false"}
    process = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    made, heard, said = Rendered(), threading.Event(), list[str]()

    def listen() -> None:
        assert process.stderr is not None
        for line in process.stderr:
            event = _event(line)
            if "heard" in event:
                tell(event["heard"])
                heard.set()
            elif "missing" in event:
                made.missing = event["missing"]
            else:
                said.append(line)
        heard.set()

    ear = threading.Thread(target=listen, daemon=True)
    ear.start()

    def done() -> Rendered:
        assert process.stdout is not None
        out = process.stdout.read()
        ear.join()
        made.code, made.error = process.wait(), "".join(said).strip()
        if made.code == 0:
            made.answer = json.loads(out[out.index("{") :])
        return made

    return Asked(process, heard, done)


def _event(line: str) -> dict[str, Any]:
    if not line.startswith("{"):
        return {}
    try:
        event = json.loads(line)
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}
