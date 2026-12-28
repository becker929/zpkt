"""Help text that fits where it is printed: boxed for a person's terminal, plain for a pipe. Every command line of
zpkt uses it (zpkt.cli, zpkt.ableton_live.cli, zpkt.audio.cli), so it sits below them all."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping


def plain_help(stdout_is_tty: bool, env: Mapping[str, str]) -> bool:
    """True when --help should be plain text: Rich's boxed panels are token padding for a pipe or NO_COLOR."""
    return not stdout_is_tty or bool(env.get("NO_COLOR"))


def use_plain_help() -> None:
    """Turn Rich help off for this process when output is piped or NO_COLOR is set. Call before the CLI runs."""
    if not plain_help(sys.stdout.isatty(), os.environ):
        return
    os.environ.setdefault("TYPER_USE_RICH", "0")
    import typer.core

    typer.core.HAS_RICH = False
