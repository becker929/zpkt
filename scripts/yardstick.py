"""How busy the computer is, and what a time taken on it would be if nothing else ran.

Other work can take most of a computer while an edit is timed (a model that trains, say). Nobody waits for it to end.
A small piece of work that is always the same is timed instead, right before each step (`Yard.take`): on one core, and
on all of them at once. How much longer it takes than on a free computer says how much longer the step took. A step is
partly the one and partly the other, so the answer is a span (`Yard.free`), and a rough one. Where the relation was
measured on this computer (scripts/yardstick_curve.py), its curve is used instead, up to the load it was measured at.

What a free computer needs is the best that was ever seen here, kept in zpkt's data folder. For all cores together it is
also worked out from how much of them the others use, since a computer that is never free would not show it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from multiprocessing import get_context
from pathlib import Path

import numpy as np

ROUNDS = 60  # about 0.05 s on one core of an M-series Mac


@dataclass
class Taken:
    one: float  # seconds on one core
    all: float  # on all of them, with as much work for each
    others: float  # cores that other programs use
    memory: str

    def told(self) -> str:
        used = f"others use {self.others:.1f} of {os.cpu_count()} cores"
        return f"yardstick: {self.one * 1000:.0f} ms on one core, {self.all * 1000:.0f} ms on all; {used}{self.memory}"


def work(rounds: int = ROUNDS) -> float:
    """The same work every time, as a plug-in does it: small blocks, one thread, little memory."""
    began = time.perf_counter()
    block, kept = np.linspace(-1, 1, 4096, dtype=np.float32), np.zeros(4096, dtype=np.float32)
    for _ in range(rounds * 20):
        kept = np.tanh(block + np.float32(0.5) * kept)
    return time.perf_counter() - began


def others() -> float:
    """How many cores the programs use that this script did not start."""
    ran = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,%cpu="], capture_output=True, text=True, check=False)
    rows = [line.split() for line in ran.stdout.splitlines()]
    parents = {int(pid): int(parent) for pid, parent, _cpu in rows}

    def ours(pid: int) -> bool:
        while pid > 1:
            if pid == os.getpid():
                return True
            pid = parents.get(pid, 0)
        return False

    return sum(float(cpu.replace(",", ".")) for pid, _parent, cpu in rows if not ours(int(pid))) / 100


def memory() -> str:
    """What is left of the memory, as far as this system says it in a line."""
    if sys.platform != "darwin":
        return ""
    free = subprocess.run(["memory_pressure", "-Q"], capture_output=True, text=True, check=False).stdout.split()
    swap = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, check=False).stdout.split()
    return f"; memory free {free[-1] if free else '?'}, swap used {swap[5] if len(swap) > 5 else '?'}"


class Yard:
    def __init__(self, book: Path) -> None:
        self.book, self.cores = book, os.cpu_count() or 1
        self._pool = ProcessPoolExecutor(self.cores, mp_context=get_context("spawn"))
        list(self._pool.map(work, [1] * self.cores * 4))  # they are there before anything is timed
        try:
            self.best = {key: float(value) for key, value in json.loads(book.read_text()).items()}
        except (OSError, ValueError, AttributeError):
            self.best = {}

    def take(self) -> Taken:
        busy = min(others(), self.cores - 1.0)
        one = min(work() for _ in range(2))
        began = time.perf_counter()
        list(self._pool.map(work, [ROUNDS // 4] * self.cores * 4))
        every = time.perf_counter() - began
        found = {"one": one, "all": every * (1 - busy / self.cores)}
        self.best = {key: min(value, self.best.get(key, value)) for key, value in found.items()}
        return Taken(one, every, busy, memory())

    def free(self, seconds: float, taken: list[Taken], what: str = "song") -> tuple[float, float]:
        """Between what and what a step would have taken on a free computer, given the yardsticks around it. `what` was
        timed: the "song", or the edited "place"."""
        slower = [
            float(np.mean([t.one for t in taken])) / self.best["one"],
            float(np.mean([t.all for t in taken])) / self.best["all"],
        ]
        if (found := self._curve(what, *slower)) is not None:
            slow, miss = found
            return seconds / max(1.0, slow * (1 + miss)), seconds / max(1.0, slow * (1 - miss))
        return seconds / max(1.0, *slower), seconds / max(1.0, min(slower))

    def _curve(self, what: str, one: float, every: float) -> tuple[float, float] | None:
        """How many times longer a step takes at this load, and how far that may be off, where it was measured."""
        from yardstick_curve import BY, Curve

        try:
            curve = Curve(**json.loads(self.book.with_name("yardstick-curve.json").read_text())["curves"][what])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        load = max(1.0, float(BY[curve.by](one, every)))
        return (float(curve.slower(load)), curve.miss) if load <= curve.most else None

    def close(self) -> None:
        self._pool.shutdown()
        self.book.write_text(json.dumps(self.best))
