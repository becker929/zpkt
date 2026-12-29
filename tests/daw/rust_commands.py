"""What `zpkt daw` may be told, for the Rust parser: every command, its options and its help, as Python's parser has them.

python -m tests.daw.rust_commands        writes zpkt-daw/crates/zpkt-project/src/commands.json
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any
from unittest import mock

from zpkt.daw import cli

FILE = Path(__file__).parents[2] / "zpkt-daw/crates/zpkt-project/src/commands.json"
HOW = "run `python -m tests.daw.rust_commands` with Python 3.13"
DOES = {"_StoreAction": "store", "_StoreTrueAction": "yes", "_AppendAction": "append", "_HelpAction": "help"}


def parser() -> argparse.ArgumentParser:
    """Python's own, which `parse_args` makes and keeps to itself."""
    found: list[argparse.ArgumentParser] = []

    def taken(self: argparse.ArgumentParser, *_: Any) -> argparse.Namespace:
        found.append(self)
        return argparse.Namespace()

    with mock.patch.object(argparse.ArgumentParser, "parse_args", taken):
        cli.parse_args([])
    return found[0]


def option(action: argparse.Action) -> dict[str, Any]:
    out: dict[str, Any] = {"name": action.dest, "does": DOES[type(action).__name__]}
    if action.option_strings:
        out["flags"] = list(action.option_strings)
    if isinstance(action.nargs, str):
        out["takes"] = action.nargs
    if action.type is not None:
        out["type"] = getattr(action.type, "__name__", "")
    if action.default not in (None, argparse.SUPPRESS) and action.default is not False:
        out["default"] = action.default
    if action.choices is not None:
        out["choices"] = list(action.choices)
    return out


def commands() -> dict[str, Any]:
    top = parser()
    [sub] = [action for action in top._actions if isinstance(action, argparse._SubParsersAction)]
    out: dict[str, Any] = {"help": top.format_help(), "commands": []}
    for name, one in sub.choices.items():
        row: dict[str, Any] = {"name": name, "help": one.format_help(), "options": [option(a) for a in one._actions]}
        if groups := [[a.dest for a in group._group_actions] for group in one._mutually_exclusive_groups]:
            row["either"] = groups
        out["commands"].append(row)
    return out


def text() -> str:
    with mock.patch.dict(os.environ, {"COLUMNS": "80", "LINES": "24"}):
        return json.dumps(commands(), indent=1) + "\n"


if __name__ == "__main__":
    FILE.write_text(text())
