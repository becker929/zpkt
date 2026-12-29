"""The plug-in's process in Rust (`zpkt-daw/crates/zpkt-host`), for `zpkt.daw.kept`. Off by default.

    ZPKT_RUST_HOST=on          # the program that `make rust` put beside Python
    ZPKT_RUST_HOST=PATH        # another one

It does what `zpkt.daw.kept.Seat` does, with the same samples: open the plug-in, play the song, and leave copies of
itself along it. What it is told and what it answers are the same words. Only the line to it is another one: a pair of
sockets, and on it a message's length (4 bytes), its JSON, and the sound it names, two sides one after the other.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np

ROOM_B = 1 << 20  # on the line
FILE = Path(sys.prefix) / "bin" / "zpkt-seat"


def program() -> Path | None:
    """The program, or None: today's Python does it."""
    said = os.environ.get("ZPKT_RUST_HOST", "")
    if said.lower() in ("", "off", "0", "no", "false"):
        return None
    found = FILE if said.lower() in ("on", "1", "yes", "true") else Path(said)
    if not found.is_file():
        raise FileNotFoundError(f"ZPKT_RUST_HOST: there is no {found}. `make rust` builds it.")
    return found


class Line:
    """This end of the line, used like a `multiprocessing` connection."""

    def __init__(self, end: socket.socket) -> None:
        self._end = end

    def say(self, what: dict[str, Any], sound: np.ndarray | None = None) -> None:
        if sound is not None:
            sound = np.ascontiguousarray(sound, dtype="<f4")
            what = {**what, "sound": sound.shape[1]}
        text = json.dumps(what).encode()
        self._end.sendall(len(text).to_bytes(4, "little") + text + (b"" if sound is None else sound.tobytes()))

    def hear(self) -> tuple[dict[str, Any], np.ndarray | None]:
        what = json.loads(self._read(int.from_bytes(self._read(4), "little")))
        if "sound" not in what:
            return what, None
        frames = what.pop("sound")
        return what, np.frombuffer(self._read(8 * frames), dtype="<f4").reshape(2, frames)

    def _read(self, count: int) -> bytes:
        got = bytearray(count)
        room, at = memoryview(got), 0
        while at < count:
            read = self._end.recv_into(room[at:])
            if not read:
                raise EOFError
            at += read
        return bytes(got)

    def poll(self, long_s: float = 0.0) -> bool:
        return bool(select.select([self._end], [], [], long_s)[0])

    def close(self) -> None:
        self._end.close()


class SeatLine(Line):
    """The same with the words of `zpkt.daw.kept`."""

    def send(self, what: tuple[Any, ...]) -> None:
        if len(what) == 3:  # `KeptPlugin.be`
            device, blobs, book = what
            return self.say({"be": {"device": device, "blobs": blobs, "book": book}})
        word, asked = what
        piece = asked.get("piece") if isinstance(asked, dict) else None
        if piece is not None:
            asked = {key: value for key, value in asked.items() if key != "piece"}
        self.say({"ask": word, "what": asked}, piece)

    def recv(self) -> tuple[str, Any]:
        said, sound = self.hear()
        word = next(iter(said))
        return word, sound if sound is not None else said[word]


class Process:
    """The process, used like a `multiprocessing` one."""

    def __init__(self, how: str) -> None:
        file = program()
        assert file is not None
        ours, theirs = socket.socketpair()
        for end in (ours, theirs):  # a Mac gives 8 KB unless asked: too little for two seconds of sound
            end.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, ROOM_B)
            end.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, ROOM_B)
        with theirs:
            self._ran = subprocess.Popen([str(file), how], stdin=theirs.fileno())
        self.end, self.pid = ours, self._ran.pid

    def is_alive(self) -> bool:
        return self._ran.poll() is None

    @property
    def exitcode(self) -> int | None:
        return self._ran.poll()

    def terminate(self) -> None:
        self._ran.terminate()

    def kill(self) -> None:
        self._ran.kill()

    def join(self, long_s: float | None = None) -> None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._ran.wait(long_s)
