"""How close is our own distortion to Dist COLDFIRE, setting by setting, and how long do both take? Used by night/6*.sh.

    python coldfire_beside.py PLAY 0 1 2 ...    # PLAY: our program, built by the script

For each setting it writes ours as numbers from the fits (found-*.json), plays the song's own sound for that setting and
made-up test sounds through both, and prints how far apart they are. All files stay in /tmp/zpkt-coldfire.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
from scipy import signal

import coldfire as cf
import coldfire_fit as fits

RATE, FOLDER = fits.RATE, fits.FOLDER
OURS_LATE = 60


def db(value: float) -> float:
    return float(20 * np.log10(max(abs(value), 1e-9)))


def words(*values: Any) -> str:
    return " ".join(v if isinstance(v, str) else f"{v:.10g}" for v in values)


def bend(knots: np.ndarray, values: np.ndarray) -> str:
    """A curve as our program reads it: four points on each octave, each with its slope."""
    from scipy.interpolate import PchipInterpolator

    curve = PchipInterpolator(knots, values)
    slope = curve.derivative()
    first, last = knots[knots > 0][0], knots[-1]
    octaves = round(np.log2(last / first))
    side = np.array([first * 2.0**o * (1 + part / 4) for o in range(octaves) for part in range(4)] + [last])
    pairs = [v for x in (*side, *-side) for v in (float(curve(x)), float(slope(x)))]
    return words("shape", "bend", first, float(curve(0)), float(slope(0)), *pairs)


def slowly(at: np.ndarray, values: np.ndarray, pull: float) -> str:
    """A curve through points that lie anywhere, on the places that our program has."""
    from scipy.interpolate import PchipInterpolator

    curve = PchipInterpolator(at, values)
    slope = curve.derivative()
    first = float(min(at[at > 0][0], -at[at < 0][-1]))
    octaves = int(np.floor(np.log2(min(at[-1], -at[0]) / first)))
    side = np.array([first * 2.0**o * (1 + part / 4) for o in range(octaves) for part in range(4)] + [first * 2.0**octaves])
    pairs = [v for x in (*side, *-side) for v in (float(curve(x)), float(slope(x)))]
    return words("shape", "slow", pull, first, float(curve(0)), float(slope(0)), *pairs)


def drawn(first: float, f: Any) -> str:
    knots = fits.knots_from(first / 1, 8.0)
    side = np.array([first * 2.0**o * (1 + part / 4) for o in range(round(np.log2(knots[-1] / first))) for part in range(4)] + [knots[-1]])
    pairs = [v for x in (*side, *-side) for v in (float(f(x)), float((f(x * (1 + 1e-6)) - f(x * (1 - 1e-6))) / (2e-6 * x)))]
    return words("shape", "bend", first, float(f(0.0)), float((f(1e-9) - f(-1e-9)) / 2e-9), *pairs)


def third_octaves(x: np.ndarray) -> np.ndarray:
    """The loudness of each third of an octave from 25 Hz to 16 kHz, over the whole sound, in dB."""
    freqs, power = signal.welch(x, RATE, nperseg=16384, axis=-1)
    power = np.atleast_2d(power).sum(0)
    middles = 1000 * 2.0 ** (np.arange(-16, 13) / 3)
    return np.array([10 * np.log10(power[(freqs >= m * 2 ** (-1 / 6)) & (freqs < m * 2 ** (1 / 6))].sum() + 1e-20) for m in middles])


def apart(real: np.ndarray, ours: np.ndarray) -> str:
    """How much is left when ours is taken from the real one, and how the loudness of each third of an octave differs."""
    left = db(float((real - ours).std() / (real.std() + 1e-12)))
    a, b = third_octaves(real), third_octaves(ours)
    heard = a > a.max() - 40
    off = (b - a)[heard]
    return f"left {left:.1f} dB; louder by {db(float(ours.std() / (real.std() + 1e-12))):+.2f} dB; thirds within {np.abs(off).max():.2f} dB, mostly {np.abs(off).mean():.2f}"


def ours(play: str, k: int, text: str, x: np.ndarray, times: int = 1) -> tuple[np.ndarray, float]:
    """Our sound for x, with its delay taken off, and how many times faster than real time it was made."""
    (FOLDER / f"ours-{k}.txt").write_text(text)
    fed = np.concatenate([x, np.zeros((2, OURS_LATE))], axis=1).astype("<f4")
    fed.tofile(FOLDER / f"ours-{k}.in.f32")
    said = subprocess.run(
        [play, str(FOLDER / f"ours-{k}.txt"), str(FOLDER / f"ours-{k}.in.f32"), str(FOLDER / f"ours-{k}.out.f32"), str(times)],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    seconds = float(said.split(" in ")[1].split()[0]) / 1e3
    made = np.fromfile(FOLDER / f"ours-{k}.out.f32", dtype="<f4").reshape(2, -1)[:, OURS_LATE:].astype(np.float64)
    return made, fed.shape[1] / RATE / seconds


# ---- our settings, from what the fits found -------------------------------------------------------------------------

Q = 2**-0.5


def stage(part: str) -> tuple[str, list[str], float]:
    """The best model found for a part, as lines for our program; its name; and how far off it was, in dB."""
    book = {}
    for found in [FOLDER / f"found-{part}.json", *FOLDER.glob(f"found-{part}.[0-9].json")]:
        book |= json.loads(found.read_text()) if found.exists() else {}
    # A filter that helps by less than 1 dB is not worth its work.
    more = {n: 1.12 if n.endswith((", late, shelf", ", late, low pass")) else 1.0 for n in book}
    name = min((n for n in book if ", up to" not in n), key=lambda n: book[n]["off"] * more[n])
    p = [float(v) for v in book[name]["p"]]
    return name, lines_of(name, p, part), db(book[name]["off"])


def curve_of(first: float, values: list[float]) -> str:
    return bend(fits.knots_from(first), np.array(values))


def lines_of(name: str, p: list[float], part: str) -> list[str]:
    first = 0.0005 if part == "3A" else 0.004  # where a force's curve begins
    kind, _, way = name.partition(", ")
    if way.startswith("up to"):
        way = ""
    if kind in ("rectifier", "coil", "sine", "wrap"):
        count = {"rectifier": 4, "coil": 3, "sine": 4, "wrap": 2}[kind]
        numbers = p[:count]
        if way != "alone":
            rest, late = p[count + 1 :], p[count]
            lines = [f"wait {late * 4:.6g}"]
        if kind == "rectifier":
            lines += [words("shape", "turn", *numbers[:3]), f"after low_cut_2 {abs(numbers[3]):.8g} {Q:.10f}"]
        elif kind == "coil":
            lines += [words("shape", "coil", abs(numbers[0]) * 2 * np.pi, abs(numbers[1]), max(1.0, numbers[2]))]
        elif kind == "wrap":
            lines += [words("shape", "wrap", numbers[1], numbers[0] / (2 * numbers[1]))]
        else:
            if way == "alone":
                return [words("shape", "sine", *numbers[:2])]
            lines += [words("before", "low_cut", abs(numbers[2])), words("shape", "sine", *numbers[:2]), words("after", "low_cut", abs(numbers[3]))]
        if way.endswith("low pass"):
            lines += [words("after", "high_cut", abs(rest[0]))]
        if way.endswith("shelf"):
            lines += [words("after", "shelf", 1.0, abs(rest[0]), abs(rest[1]))]
        return lines
    if kind.startswith("waveshaper") and way == "the mean of a curve":
        return [curve_of(0.0002, p).replace("shape bend", "shape mean")]
    if kind == "steps" and way.startswith("held"):
        hold, turn = int(way.split()[1]), int(way.split()[3].strip(","))
        lines = [f"wait {p[3] * 4:.6g}", words("shape", "steps", abs(p[0]), abs(p[1]), 1.0, hold, turn), words("after", "low_cut", abs(p[2]))]
        return lines + ([words("after", "high_cut_2", abs(p[4]), Q)] if len(p) > 4 else [])
    sat = fits.SATS.get(name.split()[-1])
    low, high = (lambda kept, hz: words("shelf", kept, 1.0, hz)), (lambda kept, hz: words("shelf", 1.0, kept, hz))

    def sized(count: int) -> None:
        p[:count] = [abs(v) for v in p[:count]]

    def curve(first: float, values: list[float]) -> str:
        return bend(fits.knots_from(first), np.array(values))

    if kind.startswith("tape "):
        return [f"wait {p[4] * 4:.6g}", drawn(0.05, lambda x: p[0] * sat(p[1] * x)), "after " + high(abs(p[2]), abs(p[3]))]
    if kind == "tape" and way.startswith("a shelf from"):
        sized(2)
        return [f"wait {p[2] * 4:.6g}", "before " + low(p[0], p[1]), curve(0.05, p[3:]), "after " + low(1 / p[0], p[1])]
    if kind == "force" and way in ("dry beside it", "slow"):
        sized(4)
        knots, values = fits.knots_from(first), np.array(p[5:])
        after = ["after " + low(1 / p[0], p[1]), words("after", "low_cut", p[3]), words("past", p[4]), "before " + low(p[0], p[1])]
        if way != "slow":
            return [bend(knots, values), words("after", "high_cut", p[2]), *after]
        middle = len(values) // 2
        pull = abs((values[middle + 1] - values[middle - 1]) / (2 * first) * 2 * np.pi * p[2] / fits.FAST)
        at, out = fits.slow_curve(knots, values, pull)
        return [slowly(at, out, pull), *after]
    if kind == "tape" and way == "a curve":
        return [f"wait {p[0] * 4:.6g}", curve(0.05, p[1:])]
    if kind == "tape":
        sized(2)
        shelf = high(p[0], p[1])
        return [f"wait {p[2] * 4:.6g}", curve(0.05, p[3:]), ("before " if way.startswith("a shelf") else "after ") + shelf]
    if kind.startswith("transistor "):
        shape = drawn(0.0002, lambda x: p[0] * x + p[1] * sat(p[2] * x))
        return [f"wait {p[6] * 4:.6g}", shape, words("after", "high_cut_2", abs(p[3]), abs(p[5])), words("after", "low_cut", abs(p[4]))]
    if kind == "transistor":
        sized(3)
        return [f"wait {p[3] * 4:.6g}", curve(0.0002, p[4:]), words("after", "high_cut_2", p[0], p[2]), words("after", "low_cut", p[1])]
    if kind.startswith("waveshaper "):
        return [f"wait {p[3] * 4:.6g}", drawn(0.0002, lambda x: p[0] * sat(p[1] * x)), words("after", "high_cut", abs(p[2]))]
    if kind == "waveshaper" and "earlier" in name:
        return [f"wait {max(0.0, p[0] + float(way.split()[0])) * 4:.6g}", curve(0.0002, p[1:])]
    if kind == "waveshaper":
        sized(1)
        return [f"wait {p[1] * 4:.6g}", curve(0.0002, p[2:]), words("after", "high_cut", p[0])]
    if kind == "tube" and "four filters" in way:
        p[:6] = [abs(v) for v in p[:6]]
        return [f"wait {p[6] * 4:.6g}", curve(0.002, p[7:]), words("after", "low_cut_2", p[0], p[1]), "after " + high(p[2], p[3]), words("after", "high_cut_2", p[4], p[5])]
    if kind == "tube":
        n = 4 if way.startswith("a cut, a curve") else 3
        sized(n)
        lines = [f"wait {p[n] * 4:.6g}", curve(0.002, p[n + 1 :]), words("after", "low_cut", p[0])]
        lines += [("before " if way.startswith("a shelf") else "after ") + high(p[1], p[2])]
        return lines + ([words("before", "low_cut", p[3])] if n == 4 else [])
    if kind == "force" and way.startswith("two sides"):
        shape = drawn(first, lambda u: np.where(u > 0, p[1] * sat(p[0] / p[1] * u), p[2] * sat(p[0] / p[2] * u)) + p[3] * u)
        q = [abs(v) for v in p]
        return [f"wait {p[8] * 4:.6g}", "before " + low(q[4], q[5]), shape, "after " + low(1 / q[4], q[5]), words("after", "high_cut", q[6]), words("after", "low_cut", q[7])]
    if kind == "force" and way.startswith("low shelves"):
        last = words("high_cut_2", abs(p[1]), Q) if "steep" in way else words("high_cut", abs(p[1]))
        return [f"wait {p[2] * 4:.6g}", words("before", "low_shelf_2", 0.25, abs(p[0])), curve(first, p[3:]), words("after", "low_shelf_2", 4.0, abs(p[0])), f"after {last}"]
    if kind == "force" and way.startswith("a shelf"):
        sized(4)
        return [f"wait {p[4] * 4:.6g}", "before " + low(p[0], p[1]), curve(first, p[5:]), "after " + low(1 / p[0], p[1]), words("after", "high_cut", p[2]), words("after", "low_cut", p[3])]
    if kind == "force":
        sized(6)
        return [f"wait {p[6] * 4:.6g}", words("before", "low_cut", p[0]), "before " + low(p[4], p[5]), curve(first, p[7:]), "after " + low(p[1], p[2]), words("after", "high_cut", p[3])]
    if kind.startswith("steps"):
        return [f"wait {p[3] * 4:.6g}", words("shape", "steps", abs(p[0]), abs(p[1]), 1.0), words("after", "high_cut_2", abs(p[2]), Q)]
    raise SystemExit(f"no way yet to write {name}")


# Each setting: its parts, and how they are wired. What a fit was made with (a level of -12 dB) is already taken off.
WIRED: dict[int, dict[str, list[str]]] = {
    0: {"alone": ["0A"]}, 1: {"alone": ["1A"]}, 2: {"bands": ["2A", "2B"]}, 3: {"alone": ["3A"]}, 7: {"bands": ["7A", "7B"]},
    4: {"beside a dry one": ["dry", "4B"]}, 9: {"row": ["9A", "9B"], "beside": ["9A", "9B"]}, 11: {"none": []},
    12: {"row": ["12A", "12B"], "beside": ["12A", "12B"]},
}  # fmt: skip


def written(k: int, way: str, rows: dict[int, float], hz: dict[int, float]) -> str:
    """Our settings for one of the songs' settings."""
    level = lambda n: 48 * rows[n] - 24  # noqa: E731
    lines = [words("in_db", level(cf.IN)), words("out_db", level(cf.OUT)), words("mix", rows[cf.MIX]), words("tilt", 2 * rows[cf.COLOR] - 1)]
    if way == "bands":
        lines.append(words("bands", hz[6]))
    elif way == "row":
        lines.append("row")
    for part in WIRED[k][way]:
        if part == "dry":
            lines += [words("stage", db(1 - rows[5])), "shape straight"]
            continue
        other = cf.B * (part[-1] == "B")
        share = db(rows[5]) if "dry" in WIRED[k][way] else 0.0
        lines += [words("stage", level(cf.LEVEL + other) + share), *stage(part)[1]]
        if rows[cf.POST + other] > 0.5:
            lines += [words("after", "high_cut_2", hz[cf.LP + other], Q)] * 2 + ["after gain -0.41"]
    return "\n".join(lines) + "\n"


def late_by(real: np.ndarray, made: np.ndarray) -> int:
    """How many samples the real one's sound comes after ours."""
    size = 2 ** int(np.ceil(np.log2(2 * real.shape[1])))
    a, b = np.fft.rfft(real.sum(0), size), np.fft.rfft(made.sum(0), size)
    at = int(np.fft.irfft(a * np.conj(b), size).argmax())
    return at - size if at > size // 2 else at


def moved(x: np.ndarray, by: int) -> np.ndarray:
    return np.roll(x, by, axis=1)


def gains() -> None:
    """What the in, out and level knobs do: how far each is from 48 dB times its value, less 24, at 51 places."""
    at = np.linspace(0, 1, 51)
    x = np.zeros((2, 2000))
    x[:, 0] = 1e-3
    for name, k, knob, more in (("in", 11, cf.IN, {}), ("out", 11, cf.OUT, {}), ("level", 1, cf.LEVEL, {}), ("mix", 11, cf.MIX, {})):
        bench = cf.Bench(k, {**cf.PLAIN, **more})
        found = []
        for value in at:
            bench.turn({knob: float(value)})
            y = bench.raw(x)[0]
            # The largest sample of a click that went through both rate changes, or by the dry way.
            found.append(y[95] / 1e-3 if knob == cf.MIX else db(float(y[95]) / 1e-3 / 0.632664) - (48 * value - 24))
        bench.close()
        print(f"{name}: {' '.join(f'{v:.3f}' for v in found)}", flush=True)


def chain(play: str, one: int, two: int) -> None:
    """Two in a row, as in a kick group: ours after ours, beside the real one after the real one."""
    x, between, real = (np.load(FOLDER / f"{name}.npy").astype(np.float64) for name in (f"{one}.in", f"{two}.in", f"{two}.out"))
    first = np.load(FOLDER / f"{one}.out.npy").astype(np.float64)
    print(f"#{one} into #{two}: what the second gets is what the first gives: {apart(first, between)}")
    ways = [min(WIRED[k], key=list(WIRED[k]).index) for k in (one, two)]
    made, fast = ours(play, one, written(one, ways[0], fits.parameters(one), fits.told_hz(one)), x, 3)
    # Something else stands between the two. So the second gets what it got, and what ours differed by on top.
    made, faster = ours(play, two, written(two, ways[1], fits.parameters(two), fits.told_hz(two)), between + made - first, 3)
    print(f"#{one} into #{two}: ours, {apart(real, made)}; {1 / (1 / fast + 1 / faster):.0f} times real time for both")
    # Bar by bar: where is it furthest off?
    size = 2 * RATE
    rows = [(db(float((real - made)[:, i : i + size].std() / (real[:, i : i + size].std() + 1e-9))), i // RATE) for i in range(0, real.shape[1] - size, size) if real[:, i : i + size].std() > 0.01]
    rows.sort()
    print(f"   each two seconds with sound: best {rows[0][0]:.1f} dB, middle {rows[len(rows) // 2][0]:.1f}, worst {rows[-1][0]:.1f} at {rows[-1][1]} s")


def main() -> None:
    if sys.argv[1] == "gains":
        return gains()
    if sys.argv[1] == "chain":
        return chain(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
    play = sys.argv[1]
    for k in [int(v) for v in sys.argv[2:]]:
        rows, hz = fits.parameters(k), fits.told_hz(k)
        print(f"#{k} told: split {hz.get(6)}, low pass {hz.get(cf.LP)} {hz.get(cf.LP + cf.B)} Hz")
        for part in {p for parts in WIRED[k].values() for p in parts if p != "dry"}:
            name, _lines, off = stage(part)
            print(f"#{k} {part}: {name}, {off:.1f} dB")
        x, real = np.load(FOLDER / f"{k}.in.npy").astype(np.float64), np.load(FOLDER / f"{k}.out.npy").astype(np.float64)
        tests, where = fits.tests()
        bench = cf.Bench(k)
        quiet = 10 ** (-(48 * rows[cf.IN] - 24) / 20)  # so that the levels are those that the parts get
        test = np.repeat((tests * min(1.0, quiet))[None], 2, axis=0)
        answered = bench.raw(np.concatenate([test, np.zeros((2, 95))], axis=1))[:, 95:]
        fed = x[:, : 60 * RATE]
        began = time.perf_counter()
        bench.raw(fed)
        speed = (fed.shape[1] / RATE + 0.5) / (time.perf_counter() - began)
        bench.close()
        for way in WIRED[k]:
            made, ours_speed = ours(play, k, written(k, way, rows, hz), x, 3)
            by = late_by(real, made)
            print(f"#{k} {way}: its song, {apart(real, moved(made, by))} (real one {by} later); real {speed:.0f} times real time, ours {ours_speed:.0f}")
            made, _speed = ours(play, k, written(k, way, rows, hz), test)
            left = [f"{name} {db(float((answered[:, a:b] - made[:, a:b]).std() / (answered[:, a:b].std() + 1e-9))):.0f}" for name, a, b in where]
            print(f"   test sounds: {apart(answered, made)}; one by one: {', '.join(left)}", flush=True)


if __name__ == "__main__":
    main()
