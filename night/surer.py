"""Can wrong edits be told from right ones before they are made? Two ways, tried on kept answers, with no model.

    python night/surer.py SET ANSWERS [ANSWERS ...]

1. How sure the model was: the least likely token of an edit, in answers kept with --sure. An edit below a limit isn't made,
   and the person is asked instead.
2. Two models: an edit is only made if both of them wrote it.

One line for each: right, missing, nothing and WRONG after the adapters and the checks. Counts only.
"""

from __future__ import annotations

import itertools
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1]))
from scripts import score_several as s  # noqa: E402

LIMITS = (0.0, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.98, 0.99)
Row = dict[str, Any]


def edits_of(row: Row) -> list[Any]:
    try:
        return list(json.loads(row["answer"])["edits"])
    except (ValueError, KeyError, TypeError):
        return []


def places(text: str) -> list[tuple[int, int]]:
    """Where each edit stands in the model's own words, in bytes."""
    if not text.startswith("{"):  # one line for each
        out, at = list[tuple[int, int]](), 0
        for line in text.split("\n"):
            size = len(line.encode())
            if line.strip() and line.strip() != "-":
                out.append((at, at + size + 1))
            at += size + 1
        return out
    out, at, read = [], text.index("[") + 1, json.JSONDecoder()
    while text[at : at + 1] == "{":
        end = read.raw_decode(text, at)[1]
        out.append((len(text[:at].encode()), len(text[:end].encode())))
        at = end + 1
    return out


def chances(row: Row) -> list[float]:
    """For each edit, the chance of its least likely token."""
    at, tokens = 0, list[tuple[int, int, float]]()
    for size, log in row["sure"]:
        tokens.append((at, at + size, log))
        at += size
    return [
        math.exp(min((log for a, b, log in tokens if a < end and b > first), default=0.0))
        for first, end in places(row["text"])
    ]


def only(row: Row, keep: list[bool]) -> Row:
    left = [e for e, yes in zip(edits_of(row), keep, strict=True) if yes]
    return {"answer": json.dumps({"edits": left}, separators=(",", ":"), ensure_ascii=False)}


def line(name: str, rows: list[Row], given: Row) -> None:
    n, half = Counter[str](), Counter[str]()
    for k, (row, ask) in enumerate(zip(rows, given["asks"], strict=True)):
        song = s.song_of(given["songs"][ask["song"]])
        verdict = s.judged(s.three_times(song, ask, row)[0]["kept"], ask, song.bars)["verdict"]
        n[verdict] += 1
        half["A" if k < len(rows) // 2 else "B"] += verdict == "WRONG"
    print(f"{name:44}" + "".join(f"{n[v]:>9}" for v in s.VERDICTS) + f"   wrong in each half: {half['A']}, {half['B']}")


def main() -> None:
    given = json.loads(Path(sys.argv[1]).read_text())
    held = {Path(f).stem: json.loads(Path(f).read_text())["trained"] for f in sys.argv[2:] if Path(f).exists()}
    print(f"{'':44}" + "".join(f"{v:>9}" for v in s.VERDICTS))
    for name, rows in held.items():
        if "sure" not in rows[0]:
            line(name, rows, given)
            continue
        likely = list[list[float]]()
        for row in rows:
            found = chances(row)
            likely.append(found if len(found) == len(edits_of(row)) else [0.0] * len(edits_of(row)))
        for limit in LIMITS:
            line(
                f"{name}, sure {limit:g}",
                [only(row, [c >= limit for c in cs]) for row, cs in zip(rows, likely, strict=True)],
                given,
            )
    for (one, mine), (two, theirs) in itertools.combinations(held.items(), 2):
        both = list[Row]()
        for a, b, ask in zip(mine, theirs, given["asks"], strict=True):
            bars = given["songs"][ask["song"]]["bars"]
            there = [s.plain(e, bars) for e in s.known(edits_of(b))]
            both.append(
                only(a, [e.get("do") in ("ask", "cannot") or e in s.known([e]) and s.plain(e, bars) in there for e in edits_of(a)])
            )
        line(f"{one} and {two}", both, given)


if __name__ == "__main__":
    main()
