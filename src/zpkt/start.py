"""What `zpkt` and `zpkt-python` start.

`zpkt` is the program in Rust (zpkt-daw/), once `make rust` has put it beside this Python as `zpkt-rust`. That also puts
it in the place of `zpkt` itself, where it starts sooner. `uv sync` may put this command back there. It finds the program
all the same. Where nobody has built it, zpkt is Python as before.

`zpkt-python` is always Python, also for the renders of an app that it starts."""

from __future__ import annotations

import os
import sys
from pathlib import Path

SWITCH = "ZPKT_DAW_RUST"  # `off`: Python does `zpkt daw`
OFF = ("off", "0", "no", "false")


def program() -> Path | None:
    """The program in Rust, if it is there and does `zpkt daw`: `ZPKT_PROGRAM`, or the one beside this Python. A script
    that starts it will do too, but not the command that Python installs."""
    if os.environ.get(SWITCH, "").lower() in OFF:
        return None
    file = Path(os.environ.get("ZPKT_PROGRAM") or Path(sys.prefix, "bin", "zpkt-rust"))
    try:
        with file.open("rb") as begins:
            return file if os.access(file, os.X_OK) and b"import main" not in begins.read(1000) else None
    except OSError:
        return None


def main() -> None:
    if file := program():
        os.execv(file, ["zpkt", *sys.argv[1:]])
    python()


def python() -> None:
    from zpkt import cli

    cli.main()


def only_python() -> None:
    os.environ[SWITCH] = "off"
    python()
