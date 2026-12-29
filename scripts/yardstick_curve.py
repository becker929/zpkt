"""How much longer an edit takes on a busy computer, as a curve that is fitted to times taken at several loads.

    .venv/bin/python scripts/yardstick_curve.py song_HW003_drums kick -- --substitutes
    .venv/bin/python scripts/yardstick_curve.py --from yardstick-curve.json   # fit again, time nothing

The same edit is rendered again and again: one beat of the track moves by a hair, and each time by another one.
Meanwhile some processes work as hard as they can, more of them at some times than at others, in no order. Right
before each edit the yardstick is taken (scripts/yardstick.py). Other programs may run as well, since it counts them too.

What is fitted is the edit's time against how many times longer the yardstick takes than on a free computer. The curve
is a polynomial that never falls. A free computer is where the yardstick takes as long as at best, so that is where the
curve says how long the edit takes there. How good a curve is, is asked of loads that it has not seen: each load is left
out once, and the curve fitted to the others says how long the edit takes there. The same is asked of plain scaling, an
edit that slows down exactly as the yardstick does. The best is kept in zpkt's data folder for `time_edits.py`. Beyond
the busiest computer that it has seen it is not used.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import random
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import numpy as np

os.environ["ZPKT_EDIT_MODEL_SHADOW"] = "false"  # the edits here are nobody's (zpkt.daw.shadow)
LOADS = (0.0, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5)  # so many processes for each core of the computer
DEGREES = (1, 2, 3)
PAUSE_S = 0.6  # after an edit: the keeper has written its files by then, and the proof has not begun (keep.PAUSE_S)
BY: dict[str, Callable[[Any, Any], Any]] = {  # what may stand for the load: how many times longer the yardstick takes
    "one core": lambda one, _all: one,
    "all cores": lambda _one, every: every,
    "both": lambda one, every: (one * every) ** 0.5,
}


@dataclass
class Curve:
    """`free` seconds on a free computer, and `degree` steps up from there, none of which goes down."""

    by: str
    most: float  # the busiest computer it was fitted to
    free: float
    steps: list[float]
    miss: float = 0.0  # how far it is off at a load it has not seen, as a share: half of them are closer

    def slower(self, load: np.ndarray | float) -> np.ndarray:
        """How many times longer than on a free computer."""
        up = _basis(np.asarray(load, dtype=float), self.most, len(self.steps)) @ np.array(self.steps)
        return 1 + up / self.free

    def told(self) -> str:
        """The same as a polynomial of the load above a free computer's, x."""
        n = len(self.steps)
        at = np.linspace(1, self.most, n + 1)
        found = np.polyfit(at - 1, self.slower(at), n)[::-1]
        return f"{found[0]:.2f}" + "".join(
            f" {'-' if c < 0 else '+'} {abs(c):.3f} x^{k + 1}" for k, c in enumerate(found[1:])
        )


def _basis(load: np.ndarray, most: float, degree: int) -> np.ndarray:
    """Polynomials that rise from 0 to 1 between a free computer and the busiest. Any sum of them that takes none away
    never falls there, and every polynomial of the first or second degree that never falls is such a sum."""
    from math import comb

    u = np.clip((load - 1) / max(most - 1, 1e-9), 0, 1)[..., None]
    each = np.concatenate([comb(degree, k) * u**k * (1 - u) ** (degree - k) for k in range(degree + 1)], axis=-1)
    return np.cumsum(each[..., ::-1], axis=-1)[..., ::-1][..., 1:]


def _least(rows: np.ndarray, times: np.ndarray) -> np.ndarray:
    """The factors, none below 0, with which the columns come closest to the times. Each miss is a share, and counts as
    it is and not squared: one edit that took much longer for a reason of its own does not bend the curve."""
    a, weight = rows / times[:, None], np.ones(len(times))
    found = np.zeros(rows.shape[1])
    for _ in range(12):
        found = _squares(a * weight[:, None], weight)
        weight = np.maximum(np.abs(a @ found - 1), 0.01) ** -0.5
    return found


def _squares(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    best, found = np.inf, np.zeros(a.shape[1])
    for many in range(1, a.shape[1] + 1):
        for some in itertools.combinations(range(a.shape[1]), many):
            got = np.linalg.lstsq(a[:, some], b, rcond=None)[0]
            left = float(np.sum((a[:, some] @ got - b) ** 2))
            if (got >= 0).all() and left < best - 1e-12:
                best, found = left, np.zeros(a.shape[1])
                found[list(some)] = got
    return found


def fit(by: str, load: np.ndarray, times: np.ndarray, degree: int, most: float | None = None) -> Curve:
    most = most or float(load.max())
    rows = np.concatenate([np.ones((len(load), 1)), _basis(load, most, degree)], axis=1)
    found = _least(rows, times)
    return Curve(by, most, float(found[0]), [float(step) for step in found[1:]])


def scaled(load: np.ndarray, times: np.ndarray) -> float:
    """Seconds on a free computer, if the edit slows down exactly as the yardstick does."""
    return float(_least(load[:, None], times)[0])


def compare(points: Sequence[dict[str, float]], what: str) -> tuple[list[tuple[str, float, float]], Curve]:
    """Each way of saying how long an edit takes, with how far it misses at loads it has not seen: half of the points
    are closer, and the furthest. The curve is the best of them."""
    times = np.array([p[what] for p in points])
    levels = np.array([p["load"] for p in points])
    out, curves = list[tuple[str, float, float]](), list[Curve]()
    for by, of in BY.items():
        load = np.maximum(1.0, of(np.array([p["one"] for p in points]), np.array([p["all"] for p in points])))
        ways: dict[str, Callable[[np.ndarray], np.ndarray]] = {
            "plain scaling": lambda known, load=load: scaled(load[known], times[known]) * load  # type: ignore[misc]
        }
        for degree in DEGREES:

            def curve(known: np.ndarray, load: np.ndarray = load, degree: int = degree) -> np.ndarray:
                got = fit("", load[known], times[known], degree, float(load.max()))
                return got.free + _basis(load, got.most, degree) @ np.array(got.steps)

            ways[f"polynomial of degree {degree}"] = curve
        for name, says in ways.items():
            off = np.zeros(len(times))
            for level in np.unique(levels):
                off[levels == level] = np.abs(says(levels != level) / times - 1)[levels == level]
            out.append((f"{name}, {by}", float(np.median(off)), float(off.max())))
            if name[-1].isdigit():
                made = fit(by, load, times, int(name[-1]))
                made.miss = float(np.median(off))
                curves.append(made)
    usable = [curve for curve in curves if curve.free > 0]
    return out, min(usable, key=lambda curve: curve.miss)


# ---- times ------------------------------------------------------------------------------------------------------------


def _burn(k: int, wanted: Any) -> None:
    """Work as a model that trains does it, some of it in small blocks and some with a lot of memory, while more than `k`
    processes are wanted. Below 0 it ends."""
    from yardstick import work

    rng = np.random.default_rng(os.getpid())
    one, other = (rng.random((512, 512), dtype=np.float32) for _ in range(2))
    while wanted.value >= 0:
        if wanted.value <= k:
            time.sleep(0.005)
            continue
        work(5)
        for _ in range(4):
            one = np.tanh(one @ other / 256)


def measure(args: argparse.Namespace) -> list[dict[str, float]]:
    from time_edits import ZPKT, Keeper, hits
    from yardstick import Yard

    from zpkt.daw import runs

    cores, spawn = os.cpu_count() or 1, get_context("spawn")
    yard, points = Yard(runs.home() / "yardstick.json"), list[dict[str, float]]()
    beat = next(beat for beat in hits(args.song, args.track, []) if beat >= args.beat) - 0.05
    environ = {"VECLIB_MAXIMUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    os.environ |= environ
    keeper = Keeper()
    hairs = iter(random.sample(range(100, 3000), 200))  # the same edit again would come from the cache

    def edit() -> tuple[float, float]:
        moved = f"{args.track}: move {beat:g} {beat + 1:g} to {beat + next(hairs) / 65536:.6f}"
        asked = [*ZPKT, "render", args.song, *args.flags, "--variant", moved]
        began, place = time.perf_counter(), 0.0
        ran = subprocess.Popen(asked, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        said = ""
        for line in ran.stdout or []:
            place = place or (time.perf_counter() - began if "first, beats" in line else 0.0)
            said += line
        if ran.wait() or not place:
            raise SystemExit(f"the edit was not heard:\n{said}")
        return place, time.perf_counter() - began

    loads = [round(load * cores) for load in LOADS]
    order = [load for _ in range(args.times) for load in random.sample(loads, len(loads))]
    wanted = spawn.Value("i", 0)
    others = [spawn.Process(target=_burn, args=(k, wanted), daemon=True) for k in range(max(loads))]
    for other in others:
        other.start()
    try:
        subprocess.run([*ZPKT, "render", args.song, *args.flags], check=True, stdout=subprocess.DEVNULL)
        keeper.wait("warm:", "the quick render could not")
        edit()
        edit()  # from here on each edit goes on from one like it
        for load in order:
            wanted.value = load
            time.sleep(PAUSE_S)
            took = yard.take()
            place, song = edit()
            one, every = took.one / yard.best["one"], took.all / yard.best["all"]
            points.append({"load": load, "one": one, "all": every, "place": place, "song": song, "others": took.others})
            print(
                f"{load:3d} processes: the yardstick takes {one:.2f} times as long on one core, {every:.2f} on all; "
                f"the place {place:.2f} s, the song {song:.2f} s", flush=True,
            )  # fmt: skip
    finally:
        wanted.value = -1
        yard.close()
        keeper.close()
    return points


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("song", nargs="?")
    p.add_argument("track", nargs="?")
    p.add_argument("--beat", type=float, default=8.0, help="move the first hit from here on")
    p.add_argument("--times", type=int, default=3, help="so many edits at each load")
    p.add_argument("--from", dest="file", type=Path, help="points that were taken before")
    p.add_argument("flags", nargs="*")
    args = p.parse_args()
    if args.file:
        points = json.loads(args.file.read_text())["points"]
    elif args.song and args.track:
        points = measure(args)
    else:
        p.error("name a song and a track, or --from a file")
    curves = {}
    for what in ("place", "song"):
        ways, best = compare(points, what)
        curves[what] = best.__dict__
        print(f"\nthe {what}: {len(points)} points at {len({q['load'] for q in points})} loads")
        for name, half, most in sorted(ways, key=lambda way: way[1]):
            print(f"  {name:36s} half of the points it has not seen are within {half:6.1%}, all within {most:6.1%}")
        print(f"  the best curve goes by {best.by}, up to {best.most:.2f} times: {best.told()}")
        print(f"  on a free computer it takes {best.free:.2f} s")
    if not args.file:
        from zpkt.daw import runs

        file = runs.home() / "yardstick-curve.json"
        file.write_text(json.dumps({"points": points, "curves": curves}, indent=1))
        print(f"\nkept in {file}")


if __name__ == "__main__":
    main()
