"""The way to zpkt-daw/crates/zpkt-words, for the tests that hold it against Python: one program that answers a line of
JSON for each call. Edits of a project are made here, by Python's own code, when it asks for them."""

from __future__ import annotations

import ast
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zpkt.daw import edits, substitute
from zpkt.daw.model import Project, ProjectError

DOOR = os.environ.get("ZPKT_WORDS_DOOR", "")
HERE = Path(__file__).parent
Row = dict[str, Any]


def quiet(_line: str) -> None:
    """Nobody reads what a stand-in says here."""


MADE_BY: dict[str, Callable[[Project, list[str]], Project]] = {
    "apply": edits.apply,
    "applied": lambda project, _lines: substitute.applied(project, quiet),
    "edited": lambda project, lines: substitute.edited(project, lines, quiet),
}


class Rust:
    """The program. `model`: what the edit model answers, where a call asks for one. `run`: does what stands between
    the two halves of a call."""

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.runs = subprocess.Popen([DOOR], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
        self.model: Callable[[Any, Row], str] = lambda _text, _form: ""
        self.run: Callable[[], Row] = lambda: {}

    def _put(self, row: Row) -> None:
        assert self.runs.stdin
        self.runs.stdin.write(json.dumps(row) + "\n")
        self.runs.stdin.flush()

    def ask(self, call: str, **more: Any) -> Any:
        assert self.runs.stdout
        self._put({"call": call, **more})
        while line := self.runs.stdout.readline():
            got = json.loads(line)
            if "done" in got:
                return got["done"]
            if "model" in got:
                self._put({"answer": self.model(got["model"], got["form"])})
                continue
            if "run" in got:
                self._put(self.run())
                continue
            try:
                made = MADE_BY[got["need"]](Project(got["dir"], got["data"]), got["lines"])
                self._put({"data": made.data})
            except (ProjectError, KeyError, ValueError) as why:
                self._put({"no": str(why)})
        raise AssertionError(f"the Rust program ended in {call!r}: {more}")

    def end(self) -> None:
        assert self.runs.stdin and self.runs.stdout
        self.runs.stdin.close()
        self.runs.wait(timeout=10)
        self.runs.stdout.close()


def sentences() -> list[str]:
    """Every sentence of the repo that is an order, or that a test tells apart from one."""
    given = json.loads((HERE / "data/plain_asks.json").read_text())
    out = [ask["say"] for ask in [*given["asks"], *given["unseen"]]]
    for name in ("say", "say_several", "orders", "shadow", "examples", "plans", "planlog", "by_agent"):
        for node in ast.walk(ast.parse((HERE / f"test_{name}.py").read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and " " in node.value.strip():
                out.append(node.value)
    return [text for text in dict.fromkeys(out) if len(text) < 700]
