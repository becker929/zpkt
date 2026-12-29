"""What `zpkt` and `zpkt-python` start.

`zpkt` is the program in Rust (zpkt-daw/), once `make rust` has put it beside this Python as `zpkt-rust`. That also puts
it in the place of `zpkt` itself, where it starts sooner. `uv sync` may put this command back there. It finds the program
all the same. Where nobody has built it, zpkt is Python as before.

`zpkt-python` is always Python, also for the renders of an app that it starts."""

from __future__ import annotations

import os
import sys

from zpkt import program


def main() -> None:
    if file := program.in_rust():
        os.execv(file, ["zpkt", *sys.argv[1:]])
    python()


def python() -> None:
    from zpkt import cli

    cli.main()


def only_python() -> None:
    os.environ[program.SWITCH] = "off"
    python()
