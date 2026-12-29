"""The other side of zpkt-project's example `answer`: Python's functions and Rust's, asked the same."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

ANSWER = os.environ.get("ZPKT_RUST_PROJECT", "")


class Rust:
    def __init__(self, program: str = ANSWER, **env: str) -> None:
        self.line = subprocess.Popen(
            [program], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env={**os.environ, **env}
        )

    def __call__(self, do: str, **given: Any) -> dict[str, Any]:
        """{"ok": the answer} or {"no": why not}."""
        assert self.line.stdin is not None and self.line.stdout is not None
        self.line.stdin.write(json.dumps({"do": do, **given}, default=str) + "\n")
        self.line.stdin.flush()
        said = self.line.stdout.readline()
        assert said, f"it ended at {do} {given}"
        answer: dict[str, Any] = json.loads(said)
        return answer

    def close(self) -> None:
        self.line.kill()
        self.line.wait()


def python(work: Callable[[], Any]) -> dict[str, Any]:
    try:
        return {"ok": work()}
    except Exception as exc:
        return {"no": str(exc), "why": type(exc).__name__}


def files(folder: Path) -> dict[str, bytes]:
    """Everything in a folder, by its path in there."""
    return {str(f.relative_to(folder)): f.read_bytes() for f in sorted(folder.rglob("*")) if f.is_file()}
