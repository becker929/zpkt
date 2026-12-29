"""Models of the parts of Dist COLDFIRE, fitted to what comes out of it. Used by night/68-*.sh and on.

    python coldfire_fit.py record 0A 1A ...    # plays test sounds through each part alone and keeps what comes out
    python coldfire_fit.py fit 0A 1A ...       # fits models to that and prints how far off they are, with their numbers

It knows the plug-in only from outside: sound in, sound out. All files stay in /tmp/zpkt-coldfire.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from scipy import fft, interpolate, optimize, signal

import coldfire as cf

RATE = 44100
FAST = 4 * RATE
FOLDER = Path(os.environ.get("COLDFIRE_HOME", "/tmp/zpkt-coldfire"))
LATE = 96  # less half a sample, as the filters below answer half a sample early

# The odd taps of a half-band filter: what a click through the plug-in gives when nothing in it is in use.
TAPS = np.array(
    [0.632664, -0.200484, 0.108259, -0.065219, 0.03924, -0.021667, 0.00921, -0.000326, -0.005846, 0.00987, -0.012172,
     0.013107, -0.012992, 0.012113, -0.010723, 0.009045, -0.007264, 0.005525, -0.003939, 0.002567, -0.001462, 0.000598,
     -0.000019, -0.00041, 0.000537, -0.000702, 0.000693, -0.000557, 0.000448, -0.000352, 0.00027, -0.000202, 0.000146,
     -0.000103, 0.00007, -0.000045, 0.000028, -0.000016, 0.000008, -0.000004]
)  # fmt: skip
SIDE = np.r_[TAPS[::-1], TAPS]
SHORT = signal.firwin(31, 0.5, window=("kaiser", 8.0))  # the second step: 88.2 to 176.4 kHz


def up(x: np.ndarray) -> np.ndarray:
    two = np.empty(2 * len(x))
    two[0::2], two[1::2] = x, signal.fftconvolve(x, SIDE)[len(TAPS) : len(TAPS) + len(x)]
    four = np.zeros(4 * len(x))
    four[0::2] = 2 * two
    return np.asarray(signal.fftconvolve(four, SHORT)[15 : 15 + len(four)])


def down(four: np.ndarray) -> np.ndarray:
    two = signal.fftconvolve(four, SHORT)[15 : 15 + len(four)][0::2]
    # Half a sample before x went in. The plug-in's is 95.5 samples after it: so take 96 off.
    even, odd = two[0::2], two[1::2]
    return np.asarray(0.5 * odd + 0.5 * signal.fftconvolve(even, SIDE)[len(TAPS) : len(TAPS) + len(even)])


# ---- filters at the fast rate ---------------------------------------------------------------------------------------


def sos1(b: list[float], a: list[float]) -> np.ndarray:
    """A first or second order filter of s, with its frequencies in Hz, put into z where they stay in place."""
    scale = 2 * np.pi
    b2, a2 = [v * scale**i for i, v in enumerate(b)], [v * scale**i for i, v in enumerate(a)]
    z, p = signal.bilinear(b2, a2, FAST)
    z, p = np.pad(z, (0, 3 - len(z))), np.pad(p, (0, 3 - len(p)))
    return np.r_[z, p][None, :]


def kept(freq: float) -> float:
    """What to ask the bilinear transform for, so that a frequency stays where it is."""
    return float(FAST / np.pi * np.tan(np.pi * min(freq, 0.49 * FAST) / FAST))


def shelf(low: float, high: float, freq: float) -> np.ndarray:
    """First order: a gain of `low` far below, `high` far above; `freq` lies in the middle of the two on a log scale."""
    ratio = np.sqrt(abs(high / low))
    pole, zero = kept(freq * ratio), kept(freq / ratio)  # H = high (s + zero) / (s + pole), and H(0) = high zero / pole = low
    return sos1([high, high * zero], [1.0, pole])


def low1(freq: float) -> np.ndarray:
    return sos1([0.0, kept(freq)], [1.0, kept(freq)])


def cut1(freq: float) -> np.ndarray:
    return sos1([1.0, 0.0], [1.0, kept(freq)])


def low2(freq: float, q: float = 2**-0.5) -> np.ndarray:
    warped = kept(freq)
    return sos1([0.0, 0.0, warped**2], [1.0, warped / q, warped**2])


def cut2(freq: float, q: float = 2**-0.5) -> np.ndarray:
    return sos1([1.0, 0.0, 0.0], [1.0, kept(freq) / q, kept(freq) ** 2])


def through(x: np.ndarray, *filters: np.ndarray) -> np.ndarray:
    return np.asarray(signal.sosfilt(np.concatenate(filters), x))


# ---- what is played -------------------------------------------------------------------------------------------------

LEVELS = (0.03, 0.1, 0.3, 1.0, 3.0)


def tests() -> tuple[np.ndarray, list[tuple[str, int, int]]]:
    """Sweeps, two tones and noise at five levels, and which frames are what."""
    here = np.random.default_rng(3)
    t = np.arange(int(0.2 * RATE)) / RATE
    fade = np.minimum(1, np.minimum(t, t[::-1]) / 0.01)
    sweep = np.sin(2 * np.pi * 30 * 0.2 / np.log(300) * (300 ** (t / 0.2) - 1)) * fade
    tones = (0.6 * np.sin(2 * np.pi * 47 * t) + 0.4 * np.sin(2 * np.pi * 911 * t)) * fade
    noise = signal.sosfilt(signal.butter(1, [60, 3000], "band", fs=RATE, output="sos"), here.standard_normal(len(t)))
    noise *= 0.4 / noise.std() * fade
    parts, where, at = [], [], 0
    for level in LEVELS:
        for name, one in (("sweep", sweep), ("tones", tones), ("noise", noise)):
            parts += [level * one, np.zeros(RATE // 40)]
            where.append((f"{name} {level}", at, at + len(one)))
            at += len(one) + RATE // 40
    return np.concatenate(parts), where


def record(which: list[tuple[int, int]]) -> None:
    x, _where = tests()
    for k, stage in which:
        split = {(2, 0): 1.0, (7, 0): 1.0, (2, cf.B): 0.0, (7, cf.B): 0.0}.get((k, stage))
        bench = cf.alone(k, stage)
        bench.turn({cf.LEVEL + stage: 0.25, cf.POST + stage: 0.0, **({6: split} if split is not None else {})})
        song = np.load(FOLDER / f"{k}.in.npy")[0].astype(np.float64)
        rows = parameters(k)
        song *= 10 ** ((48 * rows[cf.IN] - 24) / 20)
        size = RATE
        power = np.convolve(song**2, np.ones(size), "valid")[:: RATE // 10]
        start = max(0, int(power.argmax()) * (RATE // 10) - RATE // 4)
        excerpt = song[start : start + size]
        fed = np.r_[x, excerpt]
        y = bench.raw(np.r_[fed, np.zeros(LATE)])[0][LATE:] * 10 ** (12 / 20)
        np.savez(FOLDER / f"part-{name_of(k, stage)}.npz", x=fed, y=y)
        bench.close()
        print(f"{name_of(k, stage)}: in {np.abs(excerpt).max():.2f}, out {np.abs(y[len(x) :]).max():.3f} most in the song")


def parameters(k: int) -> dict[int, float]:
    bench = cf.Bench(k)
    data = (FOLDER / f"song-{bench.t['song']}" / "blobs" / bench.t["device"]["state"]).read_bytes()
    found = {number: value for number, _name, value, _said in cf.parameters(bench.fx.fx, data)[:183]}
    bench.close()
    return found


def name_of(k: int, stage: int) -> str:
    return f"{k}{'B' if stage else 'A'}"


# ---- fitting --------------------------------------------------------------------------------------------------------


class Data:
    def __init__(self, name: str) -> None:
        self.name = name
        held = np.load(FOLDER / f"part-{name}.npz")
        self.x, self.y = held["x"], held["y"][: len(held["x"])]
        self.where = [*tests()[1]]
        self.where.append(("song", self.where[-1][2] + RATE // 40, len(self.x)))
        self.fast = up(self.x)
        self.weight = np.zeros(len(self.x))
        for _name, a, b in self.where:
            self.weight[a:b] = 1 / (np.sqrt((self.y[a:b] ** 2).mean()) * np.sqrt(b - a) + 1e-9)

    def off(self, made: np.ndarray) -> np.ndarray:
        return np.asarray((made - self.y) * self.weight)

    def told(self, made: np.ndarray) -> str:
        rows = [20 * np.log10(np.sqrt((self.off(made)[a:b] ** 2).sum()) + 1e-9) for _name, a, b in self.where]
        return " ".join(f"{v:.0f}" for v in rows)


Model = Callable[[np.ndarray, np.ndarray], np.ndarray]  # its numbers, the sound at the fast rate


def fit(data: Data, name: str, model: Model, start: list[float], most: int = 25) -> np.ndarray:
    began = time.time()
    thin = slice(None, None, 3)  # every third sample is enough to steer by

    def off(p: np.ndarray) -> np.ndarray:
        with np.errstate(all="ignore"):
            return np.nan_to_num(data.off(down(model(p, data.fast)))[thin], nan=1e3, posinf=1e3, neginf=-1e3)

    size = np.maximum(np.abs(start), 1e-3)
    found = optimize.least_squares(lambda q: off(q * size), np.array(start) / size, max_nfev=most, x_scale="jac", method="trf")
    p = np.asarray(found.x * size)
    made = down(model(p, data.fast))
    print(f"{name}: {data.told(made)} | {' '.join(f'{v:.5g}' for v in p)} ({time.time() - began:.0f} s)", flush=True)
    kept = FOLDER / f"found-{data.name}.json"
    book = json.loads(kept.read_text()) if kept.exists() else {}
    book[name] = {"p": p.tolist(), "off": float(np.sqrt((data.off(made) ** 2).sum() / len(data.where)))}
    kept.write_text(json.dumps(book))
    return p


def later(x: np.ndarray, samples: float) -> np.ndarray:
    """The sound at the fast rate, so many samples of the plain rate later. Its end is silent, so nothing comes round."""
    size = fft.next_fast_len(len(x) + 64, real=True)
    turn = np.exp(-2j * np.pi * np.arange(size // 2 + 1) / size * 4 * samples)
    return np.asarray(fft.irfft(fft.rfft(x, size) * turn, size)[: len(x)])


def bent(knots: np.ndarray, values: np.ndarray, x: np.ndarray) -> np.ndarray:
    """A curve through these points; outside them it goes on straight."""
    curve = interpolate.PchipInterpolator(knots, values)
    slope = curve.derivative()
    inside = np.clip(x, knots[0], knots[-1])
    out = curve(inside)
    return np.asarray(
        out + np.where(x > knots[-1], slope(knots[-1]) * (x - knots[-1]), 0) + np.where(x < knots[0], slope(knots[0]) * (x - knots[0]), 0)
    )


def rectifier(p: np.ndarray, x: np.ndarray) -> np.ndarray:
    gain, center, slope, freq = p
    return through(gain * np.where(x > -center, x, -center + slope * (x + center)), cut2(abs(freq)))


def sine(p: np.ndarray, x: np.ndarray) -> np.ndarray:
    return np.asarray(p[0] * np.sin(p[1] * x))


SATS: dict[str, Callable[[np.ndarray], np.ndarray]] = {
    "tanh": np.tanh, "clip": lambda x: np.clip(x, -1, 1), "x/(1+|x|)": lambda x: x / (1 + np.abs(x)),
    "atan": lambda x: 2 / np.pi * np.arctan(np.pi / 2 * x), "x/sqrt(1+x2)": lambda x: x / np.sqrt(1 + x * x),
    "1-exp": lambda x: np.sign(x) * (1 - np.exp(-np.abs(x))), "cubic": lambda x: np.where(np.abs(x) < 1.5, x - x**3 * 4 / 27, np.sign(x)),
    "sin": lambda x: np.where(np.abs(x) < np.pi / 2, np.sin(x), np.sign(x)),
}  # fmt: skip


def main() -> None:
    what, names = sys.argv[1], sys.argv[2:]
    if what == "record":
        return record([(int(name[:-1]), cf.B * (name[-1] == "B")) for name in names])
    for name in names:
        data = Data(name)
        print(f"== {name}: how far off in dB, for sweep, tones and noise at 0.03, 0.1, 0.3, 1 and 3, then the song", flush=True)
        FITS[name](data)


def coil_run(x: np.ndarray, p: np.ndarray) -> np.ndarray:
    from numba import njit

    global _coil
    if _coil is None:

        @njit(cache=False, fastmath=False)
        def run(x: np.ndarray, small: float, big: float, power: float, step: float) -> np.ndarray:
            flux, out = 0.0, np.empty_like(x)
            for i in range(len(x)):
                # Half of the step before, half of this one, by Newton's method.
                new = flux
                for _ in range(6):
                    size = abs(new) + 1e-30
                    current = small * new + big * np.sign(new) * size**power
                    slope = small + big * power * size ** (power - 1)
                    new -= (new - flux - step * (x[i] - current)) / (1 + step * slope)
                size = abs(new) + 1e-30
                out[i] = x[i] - small * new - big * np.sign(new) * size**power
                flux = new
            return out

        _coil = run
    return np.asarray(_coil(x, abs(p[0]) * 2 * np.pi, abs(p[1]), max(1.0, p[2]), 1 / FAST))


_coil: Any = None


def knots_from(first: float, last: float = 4.0) -> np.ndarray:
    side = first * 2.0 ** np.arange(0, int(np.ceil(np.log2(last / first))) + 1)
    return np.asarray(np.r_[-side[::-1], 0.0, side])


def every_way(data: Data, name: str, shape: Callable[[np.ndarray, np.ndarray], np.ndarray], start: list[float], after: list[np.ndarray],
              before: Callable[[np.ndarray], list[np.ndarray]] | None = None, most: int = 30) -> None:  # fmt: skip
    """The shape alone, a while later, and with a low pass or a shelf after it: which of them does the part need?"""
    n = len(start)

    def bend(p: np.ndarray, x: np.ndarray, *more: np.ndarray) -> np.ndarray:
        made = shape(p[:n], through(x, *before(p)) if before else x)
        made = later(made, p[n])
        return through(made, *after, *more) if after or more else made

    def far(late: float) -> float:
        return float((data.off(down(bend(np.array([*start, late]), data.fast))) ** 2).sum())

    # A shape that folds has many wrong delays that look right from close by. So look at all of them first.
    late = min(np.arange(0, 1.8, 0.05), key=far)
    print(f"{name}: from the start the best delay is {late:.2f}", flush=True)
    best = fit(data, f"{name}, late", bend, [*start, late + 0.001], most).tolist()
    fit(data, f"{name}, late, low pass", lambda p, x: bend(p, x, low1(abs(p[n + 1]))), [*best, 40000.0], most)
    fit(data, f"{name}, late, shelf", lambda p, x: bend(p, x, shelf(1, abs(p[n + 1]), abs(p[n + 2]))), [*best, 0.9, 12000.0], most)


# With the split at its top the lows still go through its two low passes; at its bottom the highs through two low cuts.
LOW_20K = np.concatenate([low2(20000.0), low2(20000.0)])


def fit_0a(data: Data) -> None:
    every_way(data, "rectifier", rectifier, [1.07, 0.38, -0.47, 20.0], [])


def fit_1a(data: Data) -> None:
    every_way(data, "coil, a power", lambda p, x: coil_run(x, p), [2.0, 1e4, 1.7], [])


def fit_2a(data: Data) -> None:
    for name in ("tanh", "atan", "x/sqrt(1+x2)", "1-exp", "cubic", "sin"):
        fit(data, f"tape {name}", lambda p, x, f=SATS[name]: later(through(p[0] * f(p[1] * x), shelf(1, abs(p[2]), abs(p[3])), LOW_20K), p[4]), [1.2, 0.8, 1.6, 9000.0, 0.01], 30)
    curved(data, "tape, a curve, a shelf", 1.0, 0.05, None, [1.6, 9000.0], lambda p: [shelf(1, abs(p[0]), abs(p[1])), LOW_20K])
    curved(data, "tape, a shelf, a curve", 1.0, 0.05, lambda p: [shelf(1, abs(p[0]), abs(p[1]))], [1.6, 9000.0], lambda p: [LOW_20K])


def curved(data: Data, name: str, gain: float, first: float, before: Callable[[np.ndarray], list[np.ndarray]] | None, start: list[float],
           after: Callable[[np.ndarray], list[np.ndarray]], top: float = 3.0, most: int = 25) -> None:  # fmt: skip
    """Filters, any curve, filters, and some time. The curve's points come last in what it prints."""
    knots, n = knots_from(first), len(start)

    def model(p: np.ndarray, x: np.ndarray) -> np.ndarray:
        inner = through(x, *before(p)) if before else x
        return later(through(bent(knots, p[n + 1 :], inner), *after(p)), p[n])

    fit(data, name, model, [*start, 0.01, *(top * np.tanh(gain / top * knots))], most)


def fold(data: Data, start: list[float]) -> None:
    """A sine of the sound, after the split's two low cuts at some frequency."""
    every_way(data, "sine", lambda p, x: sine(p[:2], through(x, cut2(abs(p[2])), cut2(abs(p[2])))), [*start, 20.0], [])


def fit_2b(data: Data) -> None:
    fold(data, [0.207, 27.3])


def fit_7b(data: Data) -> None:
    fold(data, [0.186, 103.4])


def force(data: Data, gain: float, top: float, extra: list[np.ndarray]) -> None:
    curved(
        data, "force, a shelf, a curve, the shelf undone", gain, 0.002, lambda p: [shelf(abs(p[0]), 1, abs(p[1]))], [0.2, 300.0, 20000.0, 1.0],
        lambda p: [shelf(1 / abs(p[0]), 1, abs(p[1])), low1(abs(p[2])), cut1(abs(p[3])), *extra], top,
    )  # fmt: skip
    curved(
        data, "force, a cut, a shelf, a curve, a shelf", gain, 0.002, lambda p: [cut1(abs(p[0])), shelf(abs(p[4]), 1, abs(p[5]))],
        [1.0, 5.0, 300.0, 20000.0, 0.2, 300.0], lambda p: [shelf(abs(p[1]), 1, abs(p[2])), low1(abs(p[3])), *extra], top,
    )  # fmt: skip
    for name in ("tanh", "1-exp", "clip"):
        def two_sides(p: np.ndarray, x: np.ndarray, f: Callable[[np.ndarray], np.ndarray] = SATS[name]) -> np.ndarray:
            u = through(x, shelf(abs(p[4]), 1, abs(p[5])))
            bend = np.where(u > 0, p[1] * f(p[0] / p[1] * u), p[2] * f(p[0] / p[2] * u)) + p[3] * u
            return later(through(bend, shelf(1 / abs(p[4]), 1, abs(p[5])), low1(abs(p[6])), cut1(abs(p[7])), *extra), p[8])

        fit(data, f"force, two sides {name}", two_sides, [gain, top, top, 0.01, 0.2, 300.0, 20000.0, 1.0, 0.01], 40)


def fit_4b(data: Data) -> None:
    for name in ("tanh", "clip", "x/(1+|x|)", "1-exp"):
        fit(data, f"transistor {name}", lambda p, x, f=SATS[name]: later(through(p[0] * x + p[1] * f(p[2] * x), low2(abs(p[3]), abs(p[5])), cut1(abs(p[4]))), p[6]), [1.2315, 0.1305, 1592.0, 10300.0, 2.0, 0.7, 0.01], 40)
    curved(data, "transistor, a curve", 100.0, 0.0002, None, [10300.0, 2.0, 0.7], lambda p: [low2(abs(p[0]), abs(p[2])), cut1(abs(p[1]))], 0.13)


def wrap(p: np.ndarray, x: np.ndarray) -> np.ndarray:
    return np.asarray(p[0] * x - 2 * p[1] * np.round(p[0] * x / (2 * p[1])))


def crush(p: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Steps that grow with the sound."""
    steps = np.round(np.log1p(np.minimum(np.abs(x), 1) / abs(p[0])) / abs(p[1]))
    return np.asarray(np.sign(x) * np.minimum(abs(p[0]) * np.expm1(abs(p[1]) * steps), 1.0))


def fit_9b(data: Data) -> None:
    for a, b in ((0.08, 0.12), (0.12, 0.09), (0.2, 0.06)):
        fit(data, f"steps from {a} {b}", lambda p, x: later(through(crush(p, x), low2(abs(p[2]))), p[3]), [a, b, 14000.0, 0.01], 30)


def fit_12a(data: Data) -> None:
    curved(data, "waveshaper, a curve", 44.0, 0.0002, None, [40000.0], lambda p: [low1(abs(p[0]))], 0.17)
    for name in ("clip", "tanh", "1-exp"):
        fit(data, f"waveshaper {name}", lambda p, x, f=SATS[name]: later(through(p[0] * f(p[1] * x), low1(abs(p[2]))), p[3]), [0.17, 250.0, 40000.0, 0.01], 30)


def fit_12b(data: Data) -> None:
    curved(data, "tube, a curve, filters", 7.7, 0.002, None, [16.0, 0.7, 6000.0], lambda p: [cut1(abs(p[0])), shelf(1, abs(p[1]), abs(p[2]))], 0.21)
    curved(data, "tube, a shelf, a curve, a cut", 7.7, 0.002, lambda p: [shelf(1, abs(p[1]), abs(p[2]))], [16.0, 0.7, 6000.0], lambda p: [cut1(abs(p[0]))], 0.21)
    curved(data, "tube, a cut, a curve, filters", 7.7, 0.002, lambda p: [cut1(abs(p[3]))], [16.0, 0.7, 6000.0, 5.0], lambda p: [cut1(abs(p[0])), shelf(1, abs(p[1]), abs(p[2]))], 0.21)


FITS: dict[str, Callable[[Data], None]] = {
    "0A": fit_0a, "1A": fit_1a, "2A": fit_2a, "2B": fit_2b, "7B": fit_7b, "4B": fit_4b, "9B": fit_9b, "12A": fit_12a, "12B": fit_12b,
    "3A": lambda data: force(data, 12.3, 0.2, []), "7A": lambda data: force(data, 2.68, 0.2, [LOW_20K]),
    "9A": lambda data: every_way(data, "wrap", wrap, [14.18, 0.2205], []),
}  # fmt: skip

if __name__ == "__main__":
    main()
