"""Every way out of this process that leads to Ableton Live, watched: a network connection (Live's Remote Script and
the app both listen on one), and the programs that open Live or press its buttons."""

from __future__ import annotations

import socket
import subprocess
from collections.abc import Container
from pathlib import Path
from typing import Any

import pytest

LIVES_PROGRAMS = {"open", "osascript", "hs"}


def watch(monkeypatch: pytest.MonkeyPatch, allowed: Container[int] = ()) -> list[str]:
    """The tries, as they come. Each is refused. `allowed` are ports of this machine that a test serves itself."""
    out: list[str] = []
    connect, start = socket.socket.connect, subprocess.Popen.__init__

    def connects(self: socket.socket, address: Any) -> None:
        own_file = self.family == getattr(socket, "AF_UNIX", None)  # `zpkt daw keep`: a file of the user's own
        if own_file or (address[0] == "127.0.0.1" and address[1] in allowed):
            return connect(self, address)
        out.append(f"a connection to {address}")
        raise ConnectionRefusedError("nothing here may reach Live")

    def starts(self: Any, args: Any, *more: Any, **named: Any) -> None:
        program = Path(str(args if isinstance(args, str) else args[0]).split()[0]).name
        if program in LIVES_PROGRAMS:
            out.append(f"the program {program}")
            raise FileNotFoundError(program)
        start(self, args, *more, **named)

    monkeypatch.setattr(socket.socket, "connect", connects)
    monkeypatch.setattr(subprocess.Popen, "__init__", starts)
    return out
