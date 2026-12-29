"""How fast does the installed Serum 2 render the same made-up notes? Used by night/70-*.sh.

    python serum_time.py [SECONDS]

It starts from Serum's own first patch, turns a few of its knobs as a host does, and prints what Serum says of them. It
saves no preset, reads no song and plays nothing aloud.
"""

from __future__ import annotations

import ctypes
import re
import resource
import sys
import time
from ctypes import POINTER, c_double, c_int32, c_uint32, c_void_p
from typing import Any

import numpy as np

from zpkt.daw.vst3 import Stream, Vst3, _method

SERUM = "/Library/Audio/Plug-Ins/VST3/Serum2.vst3"
RATE = 44100


class Info(ctypes.Structure):
    _fields_ = [
        ("id", c_uint32), ("title", ctypes.c_uint16 * 128), ("short", ctypes.c_uint16 * 128),
        ("units", ctypes.c_uint16 * 128), ("steps", c_int32), ("default", c_double), ("unit", c_int32), ("flags", c_int32),
    ]  # fmt: skip


def words(text: Any) -> str:
    return bytes(text).decode("utf-16-le", "replace").split("\0")[0]


class Knobs:
    def __init__(self, fx: Vst3) -> None:
        fx.normalized(0, 0.0)  # makes the other half of the plug-in, which knows the names
        self.ctl = fx.controller
        _method(self.ctl, 5, c_int32, c_void_p)(Stream(fx.state()).ptr)
        self.ids: dict[str, int] = {}
        for i in range(_method(self.ctl, 8, c_int32)()):
            info = Info()
            _method(self.ctl, 9, c_int32, c_int32, POINTER(Info))(i, ctypes.byref(info))
            self.ids.setdefault(words(info.title), int(info.id))

    def value(self, name: str) -> float:
        return float(_method(self.ctl, 14, c_double, c_uint32)(self.ids[name]))

    def said(self, name: str, value: float | None = None) -> str:
        text = (ctypes.c_uint16 * 128)()
        at = self.value(name) if value is None else value
        _method(self.ctl, 10, c_int32, c_uint32, c_double, c_void_p)(self.ids[name], at, ctypes.addressof(text))
        return words(text)

    def aim(self, name: str, wanted: float) -> float:
        """The place from 0 to 1 where Serum's own words come nearest to a number (seconds count as 1000 ms)."""
        best = (1e18, 0.0)
        for i in range(2001):
            text = self.said(name, i / 2000)
            hit = re.search(r"-?\d+(?:\.\d+)?", text)
            if hit:
                n = float(hit[0]) * (1000 if re.search(r"\d\s*s\b", text) else 1)
                best = min(best, (abs(n - wanted), i / 2000))
        return best[1]


def notes(what: str, seconds: float) -> list[tuple[int, int, float, bool]]:
    """The same notes as in bench.h."""
    out: list[tuple[int, int, float, bool]] = []

    def note(at: float, length: float, pitch: int, loud: float) -> None:
        if at + length <= seconds:
            out.append((round(at * RATE), pitch, loud * 127, True))
            out.append((round((at + length) * RATE), pitch, 0.0, False))

    if what == "plain":
        line = [36, 36, 48, 39, 36, 43, 46, 48]
        for i in range(int(seconds / 0.1875) + 1):
            note(i * 0.1875, 0.15, line[i % 8], 0.7 if i % 3 else 0.95)
    else:
        chords = [[48, 55, 60, 63], [44, 51, 56, 60], [51, 58, 63, 67], [46, 53, 58, 62]]
        step, length = (7.5, 1.0) if what == "tail" else (2.0, 1.9)
        for i in range(int(seconds / step) + 1):
            for pitch in chords[i % 4]:
                note(i * step, length, pitch, 0.8)
    return sorted(out, key=lambda n: (n[0], n[3]))


CASES: list[tuple[str, str, dict[str, float]]] = [
    ("plain", "plain", {"Env 1 Release": 50}),
    ("chord, 1 voice each", "chord", {"Env 1 Release": 300}),
    ("chord, unison 8", "chord", {"Env 1 Release": 300, "A Unison": 8}),
    ("chord, unison 16", "chord", {"Env 1 Release": 300, "A Unison": 16}),
    ("tail of 4 s, unison 16", "tail", {"Env 1 Release": 4000, "A Unison": 16}),
]


def cpu() -> float:
    u = resource.getrusage(resource.RUSAGE_SELF)
    return u.ru_utime + u.ru_stime


def main() -> None:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 20.0
    frames = int(seconds * RATE)
    for title, what, turned in CASES:
        for filtered in (True, False) if what == "plain" else (True,):
            fx = Vst3(SERUM, rate=RATE, block=512)
            knobs = Knobs(fx)
            moves = [(knobs.ids[n], knobs.aim(n, v)) for n, v in turned.items()]
            if filtered:
                moves += [(knobs.ids["Filter 1 On"], 1.0)]
            told = ", ".join(f"{n} {knobs.said(n, v)}" for n, (_i, v) in zip(turned, moves, strict=False))
            fx.idle(1.0)
            fx.process(frames=RATE, changes=[(0, i, v) for i, v in moves])
            took, used, sounds = [], [], []
            for _ in range(3):
                began, before = time.perf_counter(), cpu()
                sounds.append(np.array(fx.process(frames=frames, notes=notes(what, seconds))))
                took.append(time.perf_counter() - began)
                used.append(cpu() - before)
            x = sounds[0]
            apart = float(np.abs(sounds[1] - sounds[2]).max())
            print(
                f"serum {title}, filter {'on (' + knobs.said('Filter 1 Type') + ')' if filtered else 'off'}, {told}: "
                f"{seconds / min(used):.1f} times real time by processor time, {seconds / min(took):.1f} by the clock, "
                f"peak {20 * np.log10(max(float(np.abs(x).max()), 1e-9)):.1f} dB, rms {20 * np.log10(max(float(x.std()), 1e-9)):.1f} dB, "
                f"two renders differ by {20 * np.log10(max(apart, 1e-9)):.0f} dB",
                flush=True,
            )


if __name__ == "__main__":
    main()
