"""What zpkt daw does only in Rust (zpkt-daw/), asked of the program from Python.

A song that starts from nothing, and all that is taken into a song or out of it, is made by one program. The app's chat tries
an edit in Python before it makes it, so Python asks the program for the edited project, and both have the same.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from zpkt import program
from zpkt.daw.model import ProjectError

NEEDED = "that needs `zpkt` in Rust: run `make rust` once"


def _program() -> Path:
    found = program.there()
    if found is None:
        raise ProjectError(NEEDED)
    return found


def run(argv: Sequence[str]) -> int:
    """This `zpkt daw` command, by the program. Answers the code that it ended with."""
    return subprocess.run([str(_program()), "daw", *argv], env={**os.environ, program.SWITCH: "on"}).returncode


def knobs(folder: Path, of: str, about: str | None) -> list[dict[str, Any]]:
    """The knobs of the plug-ins of a track, or of one of them, that a message may be about. None: all of them."""
    asked = [
        str(_program()),
        "daw",
        "knobs",
        str(folder.absolute()),
        of,
        *([] if about is None else ["--about", about]),
        "--json",
    ]
    made = subprocess.run(asked, capture_output=True, text=True, env={**os.environ, program.SWITCH: "on"})
    if made.returncode != 0:
        return []  # no plug-in there
    found: list[dict[str, Any]] = json.loads(made.stdout)
    return found


def edited(folder: Path, data: dict[str, Any], lines: Sequence[str]) -> tuple[dict[str, Any], list[str]]:
    """The project's data with these edits made, and the lines as they are kept. Nothing is saved."""
    asked = json.dumps({"dir": str(folder.absolute()), "data": data, "lines": list(lines)})
    made = subprocess.run([str(_program()), "--edited"], input=asked, capture_output=True, text=True)
    try:
        answer = json.loads(made.stdout)
    except ValueError:
        raise ProjectError(f"zpkt ended while it made an edit: {made.stderr.strip()[-300:]}") from None
    if "failed" in answer:
        raise ProjectError(answer["failed"])
    return answer["data"], answer["lines"]
