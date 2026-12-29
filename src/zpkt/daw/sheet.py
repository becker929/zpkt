"""A blind sheet: plans for the same message side by side, and a person taps the good ones. The page is /daw/sheet.

Nobody is told whose plan is whose, not even the page: it gets only the steps, in a shuffled order. A few messages come at
a time, because a person's patience is what a test costs. After those there can be more.

    <data_dir>/daw/plans/sheet.json            {"name", "ask", "at_a_time", "rows": [{"id", "ask", "options": [{"steps", "whose"}]}]}
    <data_dir>/daw/plans/sheet-answers.jsonl   a line for each answer, and lines are only ever added

Both are readable by their owner alone. scripts/try_planners.py makes a sheet, and counts the answers.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from zpkt.daw import locked
from zpkt.daw.model import ProjectError

Row = dict[str, Any]


def home() -> Path:
    return locked.home()


def put(file: Path, value: Any) -> None:
    tmp = file.with_name(f".{file.name}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(tmp, file)


def make(name: str, ask: str, rows: Sequence[Row], at_a_time: int) -> None:
    """Put a sheet up. It takes the place of the one before, and that one's answers stay in the file."""
    made = f"{name}/{time.time_ns()}"
    put(home() / "sheet.json", {"name": name, "made": made, "ask": ask, "at_a_time": at_a_time, "rows": list(rows)})


def _sheet() -> Row:
    with contextlib.suppress(OSError, ValueError):
        got = json.loads((home() / "sheet.json").read_text())
        if isinstance(got, dict):
            return got
    return {"name": "", "made": "", "ask": "", "at_a_time": 1, "rows": []}


def _given(sheet: Row) -> dict[str, Row]:
    """The answers to this sheet that count, the oldest first."""
    kept = dict[str, Row]()
    with contextlib.suppress(OSError):
        for line in (home() / "sheet-answers.jsonl").read_text().splitlines():
            row = json.loads(line)
            if row["made"] != sheet["made"]:
                continue
            kept.pop(row["id"], None)
            if row["good"] is not None:  # None: taken back
                kept[row["id"]] = row
    return kept


def state() -> Row:
    """What the page needs: the next message with its plans, and how far this is. Never whose plan it is."""
    sheet = _sheet()
    done, some = _given(sheet), int(sheet["at_a_time"])
    left = [row for row in sheet["rows"] if row["id"] not in done]
    row = left[0] if left else None
    shown = {"id": row["id"], "ask": row["ask"], "options": [o["steps"] for o in row["options"]]} if row else None
    return {"question": sheet["ask"], "row": shown, "done": len(done), "left": len(left), "at_a_time": some,
            "rest": bool(done) and len(done) % some == 0}  # fmt: skip


def answer(ident: str, good: Sequence[int], words: str = "") -> None:
    """Which plans are good, by their places, and what the person wrote. None of them is an answer too."""
    sheet = _sheet()
    row = next((r for r in sheet["rows"] if r["id"] == ident), None)
    if row is None or ident in _given(sheet):
        raise ProjectError("this one has an answer already: reload the page")
    if len(set(good)) != len(good) or any(type(n) is not int or not 0 <= n < len(row["options"]) for n in good):
        raise ProjectError("there is no such plan on this page")
    _add({"made": sheet["made"], "id": ident, "good": list(good), "words": words[:5000]})


def undo() -> None:
    sheet = _sheet()
    if done := _given(sheet):
        _add({"made": sheet["made"], "id": list(done)[-1], "good": None})


def _add(row: Row) -> None:
    file = home() / "sheet-answers.jsonl"
    with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
        f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **row}) + "\n")


def answers(name: str) -> list[Row]:
    """The answers to the sheet that is up, with whose plans were good: [{"id", "good": ["large", ...]}]."""
    sheet = _sheet()
    if sheet["name"] != name:
        return []
    rows = {row["id"]: row for row in sheet["rows"]}
    return [{"id": ident, "good": [who for n in given["good"] for who in rows[ident]["options"][n]["whose"]]}
            for ident, given in _given(sheet).items()]  # fmt: skip
