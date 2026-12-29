"""Random command lines, read by Python's parser and by Rust's: the same answer, or the same words for what is wrong.

python -m tests.daw.fuzz_rust_args 0 20000        the seeds; needs ZPKT_RUST_PROJECT (rust_project.py)
"""

from __future__ import annotations

import contextlib
import io
import os
import random
import sys
from typing import Any
from unittest import mock

from tests.daw import rust_commands
from tests.daw.rust_project import Rust
from zpkt.daw import cli

WORDS = [
    "song",
    "a.volume=-6dB",
    "Hats: cut 1 2",
    "-3",
    "-0.5",
    "-.5",
    "-1e3",
    "1",
    "2.5",
    "1_0",
    " 7",
    "inf",
    "nan",
    "x",
]
WORDS += [
    "",
    "-",
    "--",
    "- x",
    "-a b",
    "--nothing",
    "-q",
    "new",
    "add",
    "wait",
    "read",
    "é",
    "it's",
    'say "so"',
    "a\\b",
    "=",
    "--=3",
]


def flags() -> dict[str, list[str]]:
    known = rust_commands.commands()["commands"]
    return {row["name"]: [flag for one in row["options"] for flag in one.get("flags", [])] for row in known}


def line(dice: random.Random, known: dict[str, list[str]]) -> list[str]:
    """Words as somebody may type them, most of them good."""
    out = []
    if dice.random() < 0.04:
        out.append(
            dice.choice(
                ["-h", "--help", "--he", "--foo", "--", "-x", "-1", "-hx", "-h=1", "--help=2", "--bad=1", "--no thing"]
            )
        )
    if dice.random() < 0.02:
        return out
    name = dice.choice(list(known)) if dice.random() < 0.98 else dice.choice(["", "sett", "se", "-"])
    out.append(name)
    for _ in range(dice.choice([0, 1, 1, 2, 3, 4, 6])):
        kind, flag = dice.random(), dice.choice(known.get(name) or ["--help"])
        if flag in ("-h", "--help") and dice.random() < 0.8:
            kind = 1.0
        if kind < 0.35:
            out.append(flag)
        elif kind < 0.45:
            out.append(flag[: dice.randrange(1, len(flag) + 1)])
        elif kind < 0.55:
            out.append(f"{flag[: dice.randrange(2, len(flag) + 1)]}={dice.choice(WORDS)}")
        elif kind < 0.57:
            out.append(f"-h{dice.choice(WORDS)}")
        else:
            out.append(dice.choice(WORDS))
    return out


def ours(argv: list[str]) -> dict[str, Any]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            given = vars(cli.parse_args(argv))
        except SystemExit:
            return {"out": out.getvalue()} if out.getvalue() else {"err": err.getvalue()}
    command = given.pop("command")
    return {"command": command, "given": given}


def theirs(rust: Rust, argv: list[str]) -> dict[str, Any]:
    answer: dict[str, Any] = rust("args", argv=argv)["ok"]
    return answer


def plain(value: dict[str, Any]) -> dict[str, Any]:
    """With each fraction as a text, as the answer of Rust has it."""
    if "given" not in value:
        return value
    said = {k: v if not isinstance(v, float) else "NaN" if v != v else f"{v:g}" for k, v in value["given"].items()}
    return {**value, "given": said}


def differences(rust: Rust, first: int, last: int) -> list[Any]:
    known, out = flags(), []
    with mock.patch.dict(os.environ, {"COLUMNS": "80", "LINES": "24"}):
        for seed in range(first, last):
            argv = line(random.Random(seed), known)
            one, other = plain(ours(argv)), theirs(rust, argv)
            if one != other:
                out.append((argv, one, other))
    return out


if __name__ == "__main__":
    first, last = int(sys.argv[1]), int(sys.argv[2])
    found = differences(Rust(), first, last)
    for argv, one, other in found[:12]:
        print(argv, "\n   python", str(one)[-300:], "\n   rust  ", str(other)[-300:])
    print(f"lines {first} to {last - 1}: {len(found)} differ")
