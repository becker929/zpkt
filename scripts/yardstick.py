"""How busy the computer is, and what a time taken on it would be if nothing else ran.

Other work can take most of a computer while an edit is timed (a model that trains, say). Nobody waits for it to end.
A small piece of work that is always the same is timed instead, right before each step (`Yard.take`): on one core, and
on all of them at once. How much longer it takes than on a free computer says how much longer the step took. A step is
partly the one and partly the other, so the answer is a span (`Yard.free`), and a rough one. Where the relation was
measured on this computer (scripts/yardstick_curve.py), its curve is used instead, up to the load it was measured at.

What a free computer needs is the best that was ever seen here, kept in zpkt's data folder. For all cores together it is
also worked out from how much of them the others use, since a computer that is never free would not show it.

That work runs on the processor alone. A model that trains is on the graphics processor of a Mac, and takes from the
memory and its speed. The yardstick does not feel that, so it says how busy the graphics processor is and how much
memory is wired (`BUSY`). Run as a script it takes a few seconds, says what it sees, and fails if that is busy:

    .venv/bin/python scripts/yardstick.py && .venv/bin/python scripts/time_edits.py ...
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from multiprocessing import get_context
from pathlib import Path

import numpy as np

BUSY = 20.0  # percent: a graphics processor that draws a screen stays under it, one that trains does not
ROUNDS = 60  # about 0.05 s on one core of an M-series Mac


@dataclass
class Taken:
    one: float  # seconds on one core
    all: float  # on all of them, with as much work for each
    others: float  # cores that other programs use
    memory: str
    gpu: float | None = None  # percent of the time that it is busy, where the system says so

    def told(self) -> str:
        used = f"others use {self.others:.1f} of {os.cpu_count()} cores"
        used += f", the graphics processor is {self.gpu:.0f}% busy" if self.gpu is not None else ""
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
    held = wired(subprocess.run(["vm_stat"], capture_output=True, text=True, check=False).stdout)
    left = f"; memory free {free[-1] if free else '?'}, swap used {swap[5] if len(swap) > 5 else '?'}"
    return left + (f", {held:.1f} GB wired" if held is not None else "")


def wired(said: str) -> float | None:
    """The GB that are never swapped out, as `vm_stat` says it: a model that trains has its own there."""
    page, count = re.search(r"page size of (\d+) bytes", said), re.search(r"Pages wired down:\s+(\d+)", said)
    return int(page[1]) * int(count[1]) / 2**30 if page and count else None


def gpu_busy(said: str) -> float | None:
    """The same of the graphics processor, as `ioreg` says it: in percent, the busiest one's."""
    found = re.findall(r'"Device Utilization %"\s*=\s*(\d+)', said)
    return max(map(float, found)) if found else None


def gpu(looks: int = 3) -> float | None:
    """How busy is the graphics processor? The median of a few looks, since each is of a moment."""
    if sys.platform != "darwin":
        return None
    found = list[float]()
    for k in range(looks):
        time.sleep(0.2 if k else 0)
        ran = subprocess.run(
            ["ioreg", "-r", "-d", "1", "-c", "IOAccelerator"], capture_output=True, text=True, check=False
        )
        if (busy := gpu_busy(ran.stdout)) is not None:
            found.append(busy)
    return float(np.median(found)) if found else None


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
        return Taken(one, every, busy, memory(), gpu())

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


def main() -> None:
    busy = gpu(20)
    print(Taken(min(work() for _ in range(5)), float("nan"), others(), memory(), busy).told().replace("nan ms", "?"))
    ran = subprocess.run(["ps", "-A", "-o", "rss=,comm="], capture_output=True, text=True, check=False).stdout
    rows = sorted((line.split(None, 1) for line in ran.splitlines()), key=lambda row: -int(row[0]))[:4]
    print("most memory: " + ", ".join(f"{Path(name).name} {int(size) / 2**20:.1f} GB" for size, name in rows))
    if busy is not None and busy >= BUSY:
        sys.exit("something works on the graphics processor (a model that trains?): times taken now are loaded ones")


if __name__ == "__main__":
    main()
