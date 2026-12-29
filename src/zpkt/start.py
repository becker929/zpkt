"""What `zpkt` and `zpkt-python` start.

`zpkt` is the program in Rust (zpkt-daw/), once `make rust` has put it beside this Python as `zpkt-rust`. That also puts
it in the place of `zpkt` itself, where it starts sooner. `uv sync` may put this command back there. It finds the program
all the same. Where nobody has built it, zpkt is Python as before.

`zpkt-python` is always Python, also for the renders of an app that it starts."""

from __future__ import annotations

import os
import sys

SWITCH = "ZPKT_DAW_RUST"  # `off`: Python does `zpkt daw`
OFF = ("off", "0", "no", "false")


def main() -> None:
    program = os.path.join(sys.prefix, "bin", "zpkt-rust")
    if os.environ.get(SWITCH, "").lower() not in OFF and os.access(program, os.X_OK):
        os.execv(program, ["zpkt", *sys.argv[1:]])
    python()


def python() -> None:
    from zpkt import cli

    cli.main()


def only_python() -> None:
    os.environ[SWITCH] = "off"
    python()
