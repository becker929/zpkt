"""Models of the parts of Dist COLDFIRE, fitted to what comes out of it. Used by night/68-*.sh and on.

    python coldfire_fit.py record 0A 1A ...    # plays test sounds through each part alone and keeps what comes out
    python coldfire_fit.py fit 0A 1A ...       # fits models to that and prints how far off they are, with their numbers

It knows the plug-in only from outside: sound in, sound out. All files stay in /tmp/zpkt-coldfire.
"""

from __future__ import annotations

import json
import os
import re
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

# The step between 44.1 and 88.2 kHz: half of a filter with 112 taps that are the same from both ends, from its middle on.
# A click through the plug-in with nothing in use goes through it twice. Only one such filter also lets nothing fold back.
STEEP = np.array(
    [0.43261839, 0.16567557, -0.07088495, -0.07776681, 0.02962205, 0.05204314, -0.01337289, -0.03869686, 0.00476824, 0.02993170,
     0.00033553, -0.02342905, -0.00345164, 0.01828328, 0.00528640, -0.01408228, -0.00623485, 0.01061616, 0.00655167, -0.00776506,
     -0.00641971, 0.00544975, 0.00597965, -0.00360875, -0.00534454, 0.00218620, 0.00460514, -0.00112726, -0.00383273, 0.00037775,
     0.00308221, 0.00011689, -0.00239231, -0.00040925, 0.00178757, 0.00054804, -0.00128139, -0.00057862, 0.00087456, 0.00053638,
     -0.00056561, -0.00045743, 0.00033692, 0.00035593, -0.00018769, -0.00026578, 0.00008049, 0.00016738, -0.00004201, -0.00012139,
     -0.00000986, 0.00005228, 0.00001397, -0.00000959, 0.00000249, 0.00000055],
)  # fmt: skip
STEEP = np.r_[STEEP[::-1], STEEP]
SHORT = signal.firwin(31, 0.5, window=("kaiser", 8.0))  # the second step: 88.2 to 176.4 kHz


def up(x: np.ndarray) -> np.ndarray:
    two = np.zeros(2 * len(x))
    two[0::2] = 2 * x
    two = signal.fftconvolve(two, STEEP)[56 : 56 + len(two)]
    four = np.zeros(4 * len(x))
    four[0::2] = 2 * two
    return np.asarray(signal.fftconvolve(four, SHORT)[15 : 15 + len(four)])


def down(four: np.ndarray) -> np.ndarray:
    two = signal.fftconvolve(four, SHORT)[15 : 15 + len(four)][0::2]
    # Half a sample before x went in. The plug-in's is 95.5 samples after it: so take 96 off.
    return np.asarray(signal.fftconvolve(two, STEEP)[56 : 56 + len(two)][0::2])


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


def low_shelf2(low: float, freq: float) -> np.ndarray:
    """Second order: `low` times below the frequency, as it was above. The one with 1 / `low` undoes it."""
    zero, pole = kept(freq) * low**0.25, kept(freq) / low**0.25
    return sos1([1.0, 2**0.5 * zero, zero**2], [1.0, 2**0.5 * pole, pole**2])


def through(x: np.ndarray, *filters: np.ndarray) -> np.ndarray:
    return np.asarray(signal.sosfilt(np.concatenate(filters), x))


# ---- what is played -------------------------------------------------------------------------------------------------

LOUDER = 10 ** (12 / 20)  # each part is recorded 12 dB down, so that the clip at the end is out of the way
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


def record(which: list[tuple[int, int]], turned: dict[int, float] | None = None, mark: str = "") -> None:
    """`turned`: settings of the part to turn first, as numbers of stage A's."""
    x, _where = tests()
    for k, stage in which:
        split = {(2, 0): 1.0, (7, 0): 1.0}.get((k, stage))  # the lows' part gets all; the highs' what it gets in the song
        bench = cf.alone(k, stage)
        bench.turn({cf.LEVEL + stage: 0.25, cf.POST + stage: 0.0, **({6: split} if split is not None else {})})
        # The lows that the other way hands on are loud: so play all of it 24 dB more quietly, or the clip at the end shows.
        quieter = 24.0 if (k, stage) in ((2, cf.B), (7, cf.B)) else 0.0
        bench.turn({cf.OUT: (24 - quieter) / 48})
        bench.turn({knob + stage: value for knob, value in (turned or {}).items()})
        song = np.load(FOLDER / f"{k}.in.npy")[0].astype(np.float64)
        rows = parameters(k)
        song *= 10 ** ((48 * rows[cf.IN] - 24) / 20)
        size = RATE
        power = np.convolve(song**2, np.ones(size), "valid")[:: RATE // 10]
        start = max(0, int(power.argmax()) * (RATE // 10) - RATE // 4)
        excerpt = song[start : start + size]
        fed = np.r_[x, excerpt]
        y = bench.raw(np.r_[fed, np.zeros(LATE)])[0][LATE:] * LOUDER * 10 ** (quieter / 20)
        np.savez(FOLDER / f"part-{name_of(k, stage)}{mark}.npz", x=fed, y=y, balance=rows[5], split=told_hz(k).get(6, 0.0))
        bench.close()
        if not mark:
            print(f"{name_of(k, stage)}: in {np.abs(excerpt).max():.2f}, out {np.abs(y[len(x) :]).max():.3f} most in the song")


def parameters(k: int) -> dict[int, float]:
    bench = cf.Bench(k)
    data = (FOLDER / f"song-{bench.t['song']}" / "blobs" / bench.t["device"]["state"]).read_bytes()
    found = {number: value for number, _name, value, _said in cf.parameters(bench.fx.fx, data)[:183]}
    bench.close()
    return found


def told_hz(k: int) -> dict[int, float]:
    """The frequencies that the plug-in tells for its settings."""
    bench = cf.Bench(k)
    data = (FOLDER / f"song-{bench.t['song']}" / "blobs" / bench.t["device"]["state"]).read_bytes()
    found = {}
    for number, _name, _value, said in cf.parameters(bench.fx.fx, data)[:183]:
        if hz := re.match(r"\s*([\d.]+)\s*(k?)Hz", said, re.IGNORECASE):
            found[number] = float(hz[1]) * (1000 if hz[2] else 1)
    bench.close()
    return found


def waves(name: str) -> None:
    """One turn of a sine through a part, and what the best model makes of it less that, in thousandths of the largest."""
    k, stage = int(name[:-1]), cf.B * (name[-1] == "B")
    p = np.array(json.loads((FOLDER / f"found-{name}.json").read_text())["force, a shelf, a curve, the shelf undone"]["p"])
    knots = knots_from(0.0005 if name == "3A" else 0.004)

    def model(x: np.ndarray) -> np.ndarray:
        made = through(bent(knots, p[5:], through(x, shelf(abs(p[0]), 1, abs(p[1])))), shelf(1 / abs(p[0]), 1, abs(p[1])), low1(abs(p[2])), cut1(abs(p[3])))
        return down(later(made, p[4]))

    bench = cf.alone(k, stage)
    bench.turn({cf.LEVEL + stage: 0.25, cf.POST + stage: 0.0, **({6: 1.0} if k in (2, 7) else {})})
    for samples in (441, 126, 42):
        for level in (0.003, 0.03, 0.3, 3.0):
            real = cf.period(bench, samples, level, LATE) * LOUDER
            turns = max(8, 4410 // samples)
            x = level * np.sin(2 * np.pi * np.arange(turns * samples) / samples)
            made = model(up(np.r_[np.zeros(200), x, np.zeros(200)]))[200 : 200 + turns * samples].reshape(turns, samples)[-2]
            most, step = float(np.abs(real).max()), max(1, samples // 42)
            print(f"{samples} {level} {most:.4g}: {' '.join(str(round(v)) for v in real[::step] / most * 999)}")
            print(f"   off by {20 * np.log10((made - real).std() / real.std()):.1f} dB, mean {(made - real).mean() / most * 999:.0f}: {' '.join(str(round(v)) for v in (made - real)[::step] / most * 999)}")
    bench.close()


def quiet() -> None:
    """What a tiny click through one part gives, at a few frequencies: how loud in dB, and how far turned, 95.5 samples taken off."""
    freqs = np.array([20, 28, 40, 56, 80, 160, 320, 640, 1280, 2560, 5120, 10240, 14480, 20480.0])
    for k, stage, more in ((2, cf.B, {cf.DRIVE: 0.0, 6: 0.0}), (2, cf.B, {cf.DRIVE: 0.0}), (2, cf.B, {cf.DRIVE: 0.0, 6: 0.0, cf.POST: 1.0}), (3, 0, {}), (7, 0, {6: 1.0}), (2, 0, {6: 1.0}), (9, 0, {}), (12, cf.B, {})):
        bench = cf.alone(k, stage)
        bench.turn({cf.LEVEL + stage: 0.25, cf.POST + stage: 0.0, **{knob if knob == 6 else knob + stage: v for knob, v in more.items()}})
        for size in (1e-5, 1e-3):
            y, late = cf.click(bench, size)
            h = cf.at_freqs(y, 95.5, freqs) * LOUDER
            print(f"#{k}{'B' if stage else 'A'} {more} {size}: late {late}: {' '.join(f'{20 * np.log10(abs(v) + 1e-9):.2f}/{np.degrees(np.angle(v)):.0f}' for v in h)}")
        bench.close()


def spectra(names: list[str]) -> None:
    """Sines through one part: each harmonic, folded or not, as thousandths of the largest and degrees, with the 95.5 samples
    taken off. 441 samples hold a whole number of turns, and no two harmonics meet."""
    for name in names:
        k, stage = int(name[:-1]), cf.B * (name[-1] == "B")
        bench = cf.alone(k, stage)
        bench.turn({cf.LEVEL + stage: 0.25, cf.POST + stage: 0.0, **({6: 1.0 if not stage else 0.0} if k in (2, 7) else {})})
        for turns in (1, 10, 40, 80):
            for level in (0.03, 0.3, 1.5):
                x = level * np.sin(2 * np.pi * turns * np.arange(441 * 60) / 441)
                y = bench.raw(np.r_[x, np.zeros(LATE)])[0][LATE:][441 * 50 : 441 * 51] * LOUDER
                bins = np.fft.fft(y) / 441
                at = (np.arange(24) * turns + 220) % 441 - 220
                h = bins[at] * np.exp(-1j * np.pi * at / 441)
                most = np.abs(h).max()
                print(f"{name} {turns} {level} {most:.4g}: {' '.join('.' if abs(v) < most / 1500 else f'{abs(v) / most * 999:.0f}/{np.degrees(np.angle(v)):.0f}' for v in h)}", flush=True)
        bench.close()


def spot(one: int, two: int, at: float) -> None:
    """Loudness, quarter by quarter of a second, near a place where two in a row differ: the real sounds, then ours."""
    names = {f"{one}.in": None, f"{one}.out": None, f"{two}.in": None, f"{two}.out": None}
    for name in names:
        print(f"{name}: {loudness(np.load(FOLDER / f'{name}.npy').astype(np.float64), at)}")
    for k in (one, two):
        made = np.fromfile(FOLDER / f"ours-{k}.out.f32", dtype="<f4").reshape(2, -1)[:, 60:].astype(np.float64)
        real = np.load(FOLDER / f"{k}.out.npy").astype(np.float64)
        print(f"ours {k}: {loudness(made, at)}")
        print(f"   less the real one: {loudness(made[:, : real.shape[1]] - real[:, : made.shape[1]], at)}")


def loudness(x: np.ndarray, at: float) -> str:
    size = RATE // 4
    return " ".join(f"{20 * np.log10(x[:, int(i * size) : int(i * size) + size].std() + 1e-9):.0f}" for i in range(int(4 * at) - 4, int(4 * at) + 12))


def name_of(k: int, stage: int) -> str:
    return f"{k}{'B' if stage else 'A'}"


# ---- fitting --------------------------------------------------------------------------------------------------------


class Data:
    def __init__(self, name: str) -> None:
        self.name, name = name, name.split(".")[0]
        part = name.split("_")[0]
        held = np.load(FOLDER / f"part-{name}.npz")
        self.x, self.y = held["x"], held["y"][: len(held["x"])]
        self.held, self.part = {name: held[name] for name in held.files}, part
        self.where = [*tests()[1]]
        self.where.append(("song", self.where[-1][2] + RATE // 40, len(self.x)))
        self.fast = up(self.x)
        # Where the sound goes two ways and only one of them has this part, the other way hands its sound on, and the
        # 12 dB that were given back above made that louder too. Take it out, and give the part what it gets.
        self.split = 20000.0 if part[-1] == "A" else float(held["split"])
        if part[:-1] in ("2", "7"):
            self.apart(self.split)
        if part == "4B":
            balance = float(held["balance"])
            self.y = (self.y - LOUDER * (1 - balance) * down(self.fast)) / balance
        self.weigh()
        self.steer = np.ones(len(self.x))  # what counts while a fit looks for its numbers

    def apart(self, split: float) -> None:
        """Only what this part gets and gives, where the sound is split in two at this frequency."""
        self.split, fast = split, up(self.x)
        mine, other = (low2(split), cut2(split)) if self.part[-1] == "A" else (cut2(split), low2(split))
        self.y = self.held["y"][: len(self.x)] - LOUDER * down(through(fast, other, other))
        self.fast = through(fast, mine, mine)

    def weigh(self) -> None:
        self.weight = np.zeros(len(self.x))
        for _name, a, b in self.where:
            self.weight[a:b] = 1 / (np.sqrt((self.y[a:b] ** 2).mean()) * np.sqrt(b - a) + 1e-9)

    def only(self, *names: str) -> None:
        """Lets only some of the sounds count: those with one of these words in their name."""
        self.steer[:] = 0
        for name, a, b in self.where:
            self.steer[a:b] = any(word in name.split() for word in names)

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
            return np.nan_to_num((data.off(down(model(p, data.fast))) * data.steer)[thin], nan=1e3, posinf=1e3, neginf=-1e3)

    size = np.maximum(np.abs(start), 1e-3)
    found = optimize.least_squares(lambda q: off(q * size), np.array(start) / size, max_nfev=most, x_scale="jac", method="trf")
    p = np.asarray(found.x * size)
    made = down(model(p, data.fast))
    print(f"{name}: {data.told(made)} | {' '.join(f'{v:.5g}' for v in p)} ({time.time() - began:.0f} s)", flush=True)
    kept = FOLDER / f"found-{data.name}.json"
    book = json.loads(kept.read_text()) if kept.exists() else {}
    book[name] = {"p": p.tolist(), "off": float(np.sqrt(((data.off(made) * data.steer) ** 2).sum() / max(1, sum(data.steer[a] > 0 for _n, a, _b in data.where))))}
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


def laws(name: str) -> None:
    """How a part's numbers go with its drive: from the song's drive down to 0 and up to 1, each from the last one's."""
    k, stage = int(name[:-1]), cf.B * (name[-1] == "B")
    at = parameters(k)[cf.DRIVE + stage]
    ways: dict[str, tuple[str, Model, list[float]]] = {
        "0A": ("rectifier", rectifier, [1.0694, 0.37592, 1 - 2 * at, 20.18]),
        "1A": ("coil", lambda p, x: coil_run(x, p), [1.6213, 1.8713e5, 1.8393]),
        "2B": ("sine", lambda p, x: through(sine(p[:2], through(x, cut1(abs(p[2])))), cut1(abs(p[3]))), [0.2073, 27.3, 3.0, 1.0]),
    }  # fmt: skip
    kind, model, first = ways[name]
    grid = np.round(np.arange(0, 1.01, 0.1), 2)
    for side in (grid[grid <= at][::-1], grid[grid > at]):
        p, last = list(first), at
        for drive in side:
            if kind == "rectifier":
                p[2] += 2 * (last - drive)
            if kind == "sine":
                p[1] *= float(np.exp(5.18 * (drive - last)))
            record([(k, stage)], {cf.DRIVE: float(drive)}, f"_{round(drive * 10)}")
            data = Data(f"{name}_{round(drive * 10)}")
            if kind == "sine":
                data.only("0.03", *(["0.1"] if p[1] < 30 else []), *(["0.3"] if p[1] < 10 else []))
            p, last = [float(v) for v in fit(data, f"{kind} at drive {drive}", model, p, 25)], drive


def main() -> None:
    what, names = sys.argv[1], sys.argv[2:]
    if what == "quiet":
        return quiet()
    if what == "spot":
        return spot(int(names[0]), int(names[1]), float(names[2]))
    if what == "staircase":
        return staircase(names[0])
    if what == "spectra":
        return spectra(names)
    if what == "waves":
        return waves(names[0])
    if what == "laws":
        return laws(names[0])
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
    octaves = 2.0 ** np.arange(0, int(np.ceil(np.log2(last / first))) + 1)
    side = first * np.r_[np.outer(octaves[:-1], [1, 1.5]).ravel(), octaves[-1]]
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
        return float(((data.off(down(bend(np.array([*start, late]), data.fast))) * data.steer) ** 2).sum())

    # A shape that folds has many wrong delays that look right from close by. So look at all of them first. And where a
    # loud sound is folded many times, the least error comes from a sound that is too quiet, so begin with the quiet ones.
    folds = name in ("sine", "wrap")
    if folds:
        data.only("0.03")
    late = min(np.arange(0, 1.8, 0.05), key=far)
    print(f"{name}: from the start the best delay is {late:.2f}", flush=True)
    best = [*start, late + 0.001]
    for more in (("0.03",), ("0.03", "0.1"), ("0.03", "0.1", "0.3")) if folds else ():
        data.only(*more)
        best = fit(data, f"{name}, up to {more[-1]}", bend, best, most).tolist()
    best = fit(data, f"{name}, late", bend, best, most).tolist()
    fit(data, f"{name}, late, low pass", lambda p, x: bend(p, x, low1(abs(p[n + 1]))), [*best, 40000.0], most)
    fit(data, f"{name}, late, shelf", lambda p, x: bend(p, x, shelf(1, abs(p[n + 1]), abs(p[n + 2]))), [*best, 0.9, 12000.0], most)


def fit_0a(data: Data) -> None:
    every_way(data, "rectifier", rectifier, [1.07, 0.38, -0.47, 20.0], [])


def fit_1a(data: Data) -> None:
    every_way(data, "coil, a power", lambda p, x: coil_run(x, p), [2.0, 1e4, 1.7], [])


def fit_2a(data: Data) -> None:
    for name in ("tanh", "atan"):
        fit(data, f"tape {name}", lambda p, x, f=SATS[name]: later(through(p[0] * f(p[1] * x), shelf(1, abs(p[2]), abs(p[3]))), p[4]), [1.2, 0.8, 0.9, 9000.0, 0.01], 30)
    for less in (0.4, 2.5):
        curved(data, f"tape, a shelf from {less}, a curve, the shelf undone", 1.0, 0.05, lambda p: [shelf(abs(p[0]), 1, abs(p[1]))], [less, 1500.0],
               lambda p: [shelf(1 / abs(p[0]), 1, abs(p[1]))])  # fmt: skip
    curved(data, "tape, a curve", 1.0, 0.05, None, [], lambda p: [])
    curved(data, "tape, a curve, a shelf", 1.0, 0.05, None, [0.9, 9000.0], lambda p: [shelf(1, abs(p[0]), abs(p[1]))])
    curved(data, "tape, a shelf, a curve", 1.0, 0.05, lambda p: [shelf(1, abs(p[0]), abs(p[1]))], [0.9, 9000.0], lambda p: [])


def curved(data: Data, name: str, gain: float, first: float, before: Callable[[np.ndarray], list[np.ndarray]] | None, start: list[float],
           after: Callable[[np.ndarray], list[np.ndarray]], top: float = 3.0, most: int = 25) -> None:  # fmt: skip
    """Filters, any curve, filters, and some time. The curve's points come last in what it prints."""
    knots, n = knots_from(first), len(start)

    def model(p: np.ndarray, x: np.ndarray) -> np.ndarray:
        inner = through(x, *before(p)) if before else x
        made = later(bent(knots, p[n + 1 :], inner), p[n])
        return through(made, *after(p)) if after(p) else made

    fit(data, name, model, [*start, 0.01, *(top * np.tanh(gain / top * knots))], most)


def fold(data: Data, start: list[float]) -> None:
    """A plain sine, from the quiet sounds up. The plug-in tells the split's frequency in whole Hz, so its decimals are looked for."""
    data.only("0.03")
    told, rows = data.split, []
    for split in (told + np.arange(-0.6, 0.61, 0.05)).tolist():
        data.apart(split)
        rows.append((float(((data.off(down(sine(np.array(start), data.fast))) * data.steer) ** 2).sum()), split))
    split = min(rows)[1]
    data.apart(split)
    best = start
    for more in (("0.03",), ("0.03", "0.1"), ("0.03", "0.1", "0.3"), ("0.03", "0.1", "0.3", "1.0", "song")):
        data.only(*more)
        best = fit(data, f"sine, up to {more[-1]}", sine, best, 20).tolist()
    data.steer[:] = 1
    fit(data, "sine, alone", sine, best, 20)
    kept = FOLDER / f"found-{data.name}.json"
    book = json.loads(kept.read_text())
    book["sine, alone"]["split"] = split
    kept.write_text(json.dumps(book))
    print(f"split at {split:.2f} Hz, told {told:.0f}; how far off from -0.6 on: {' '.join(f'{10 * np.log10(off):.0f}' for off, _s in rows)}", flush=True)


def fit_2b(data: Data) -> None:
    fold(data, [0.207, 27.3])


def fit_7b(data: Data) -> None:
    fold(data, [0.186, 103.4])


def slow(u: np.ndarray, knots: np.ndarray, values: np.ndarray, k: float) -> np.ndarray:
    """A curve that its output follows at a pace that goes with its slope, like diodes beside a capacitor. For a quiet
    sound it is a low pass of the first order; the more it bends, the quicker it follows. What comes out next is a
    curve of what came out last and `k` times what goes in, through the points `value + k * knot`."""
    from numba import njit

    global _slow
    if _slow is None:

        @njit(cache=False)
        def run(u: np.ndarray, k: float, at: np.ndarray, c: np.ndarray) -> np.ndarray:
            v, out, last = 0.0, np.empty_like(u), len(at) - 2
            for i in range(len(u)):
                s = v + k * u[i]
                j = min(max(np.searchsorted(at, s) - 1, 0), last)
                d = s - at[j]
                v = ((c[0, j] * d + c[1, j]) * d + c[2, j]) * d + c[3, j]
                out[i] = v
            return out

        _slow = run
    curve = interpolate.PchipInterpolator(*slow_curve(knots, values, k))
    return np.asarray(_slow(u, k, curve.x, curve.c))


def slow_curve(knots: np.ndarray, values: np.ndarray, k: float) -> tuple[np.ndarray, np.ndarray]:
    values = values - values[len(values) // 2]
    values = np.maximum.accumulate(values + 1e-9 * np.arange(len(values)))
    return values + k * knots, values


_slow: Any = None


def force_ways(data: Data, first: float, way: str) -> None:
    """From the best static curve on: the dry sound beside the curve, a curve that is slow, or both."""
    start = json.loads((FOLDER / f"found-{data.name.split('.')[0]}.json").read_text())["force, a shelf, a curve, the shelf undone"]["p"]
    knots, middle = knots_from(first), len(start[5:]) // 2
    pre, post = (lambda p: shelf(abs(p[0]), 1, abs(p[1]))), (lambda p: shelf(1 / abs(p[0]), 1, abs(p[1])))

    def beside(p: np.ndarray, x: np.ndarray) -> np.ndarray:
        made = bent(knots, p[5:], through(x, pre(p))) + p[4] * x
        return through(made, post(p), low1(abs(p[2])), cut1(abs(p[3])))

    def slowly(p: np.ndarray, x: np.ndarray) -> np.ndarray:
        gain = (p[5 + middle + 1] - p[5 + middle - 1]) / (2 * first)
        made = slow(through(x, pre(p)), knots, p[5:], abs(gain * 2 * np.pi * p[2] / FAST)) + p[4] * x
        return through(made, post(p), cut1(abs(p[3])))

    begin = [*start[:3], 1.0, 0.01, *start[5:]]
    fit(data, f"force, {way}", beside if way == "dry beside it" else slowly, begin, 22)


def force(data: Data, gain: float, top: float, extra: list[np.ndarray], first: float) -> None:
    curved(
        data, "force, a shelf, a curve, the shelf undone", gain, first, lambda p: [shelf(abs(p[0]), 1, abs(p[1]))], [0.2, 300.0, 20000.0, 1.0],
        lambda p: [shelf(1 / abs(p[0]), 1, abs(p[1])), low1(abs(p[2])), cut1(abs(p[3])), *extra], top,
    )  # fmt: skip


def force_squared(data: Data, gain: float, top: float, first: float) -> None:
    """The lows are turned down by 12 dB before the curve and up again after it."""
    begin = [309.0, 18000.0]
    for name, last in (("a low pass", low1), ("a steep low pass", low2)):
        curved(data, f"force, low shelves, {name}", gain, first, lambda p: [low_shelf2(0.25, abs(p[0]))], begin,
               lambda p, last=last: [low_shelf2(4.0, abs(p[0])), last(abs(p[1]))], top, 14)  # fmt: skip


def fit_4b(data: Data) -> None:
    for name in ("tanh", "clip", "x/(1+|x|)", "1-exp"):
        fit(data, f"transistor {name}", lambda p, x, f=SATS[name]: later(through(p[0] * x + p[1] * f(p[2] * x), low2(abs(p[3]), abs(p[5])), cut1(abs(p[4]))), p[6]), [0.01, 0.1843, 1592.0, 10300.0, 2.0, 0.7, 0.01], 40)
    curved(data, "transistor, a curve", 100.0, 0.0002, None, [10300.0, 2.0, 0.7], lambda p: [low2(abs(p[0]), abs(p[2])), cut1(abs(p[1]))], 0.13)


def wrap(p: np.ndarray, x: np.ndarray) -> np.ndarray:
    return np.asarray(p[0] * x - 2 * p[1] * np.round(p[0] * x / (2 * p[1])))


def wrapped(turns: np.ndarray) -> np.ndarray:
    """What is left of a sound less its nearest whole number: the mean of that on the way from each sample to the next."""
    before = np.r_[0.0, turns[:-1]]
    step, middle = turns - before, 0.5 * (turns + before)
    flat = np.abs(step) < 1e-6
    area = lambda t: 0.5 * (t - np.round(t)) ** 2  # noqa: E731
    return np.where(flat, middle - np.round(middle), (area(turns) - area(before)) / np.where(flat, 1.0, step))


def fit_9a(data: Data) -> None:
    """Where a wrap jumps, a small step tells nothing. So try each speed and each delay, and take the size that goes best."""
    rows: list[tuple[float, float, float, float]] = []

    def look(speeds: np.ndarray, delays: np.ndarray) -> None:
        for speed in speeds:
            made = wrapped(speed * data.fast)
            for delay in delays:
                a, b = down(later(made, delay)) * data.weight * data.steer, data.y * data.weight * data.steer
                size = float(a @ b / (a @ a))
                rows.append((float(np.sqrt(((size * a - b) ** 2).sum() / len(data.where))), float(speed), float(delay), size))

    data.only("0.03", "0.1")
    look(np.arange(32.05, 32.25, 0.01), np.array([0.75]))
    for names, speeds, delays in ((("0.03", "0.1"), 0.003, 0.0), (("0.03", "0.1"), 0.0, 0.02), (("0.1", "0.3"), 0.001, 0.0), (("0.3", "1.0"), 0.0003, 0.0), (("0.3", "1.0"), 0.0, 0.004), (("1.0", "3.0"), 0.0001, 0.0)):
        _off, speed, delay, _size = min(rows)
        rows.clear()
        data.only(*names)
        look(speed + speeds * np.arange(-5, 6) if speeds else np.array([speed]), delay + delays * np.arange(-4, 5) if delays else np.array([delay]))
    off, speed, delay, size = min(rows)
    print(f"wrap: {data.told(size * down(later(wrapped(speed * data.fast), delay)))} | {speed:.5f} times {size:.5f}, {delay:.3f} late", flush=True)
    (FOLDER / f"found-{data.name}.json").write_text(json.dumps({"wrap, late": {"p": [size * speed, size / 2, delay], "off": off}}))


def staircase(name: str) -> None:
    """The steps of a part that makes them: up and down with soft turns, a little larger each time. And what it does to the lows."""
    k, stage = int(name[:-1]), cf.B * (name[-1] == "B")
    bench = cf.alone(k, stage)
    bench.turn({cf.LEVEL + stage: 0.25, cf.POST + stage: 0.0})
    half, turns = 40, 3000
    # Larger by the same share each time, as the steps grow with the sound. No filter rings, as each turn takes 12 samples.
    sizes = 0.003 * (400.0 ** (np.arange(turns) / (turns - 1)))
    turn = np.r_[0.5 - 0.5 * np.cos(np.pi * (np.arange(12) + 0.5) / 12), np.ones(half - 12)] * 2 - 1
    x = np.repeat(sizes, 2 * half) * np.tile(np.r_[turn, -turn], turns)
    y = bench.raw(np.r_[x, np.zeros(LATE)])[0][LATE:].reshape(turns, 2 * half) * LOUDER
    # Where it stands still; and half of the way from top to bottom.
    heights = (y[:, 24:36].mean(1) - y[:, half + 24 : half + 36].mean(1)) / 2
    jumps = np.abs(np.diff(heights))
    print(f"{name}: sizes and heights where it jumps", flush=True)
    kept, last = [], -10
    for i in np.flatnonzero(jumps > 1e-4):
        if i - last > 2 and jumps[i : i + 3].max() > 0.3 * jumps[max(0, i - 40) : i + 40].max():
            kept.append((sizes[i + 1], heights[min(turns - 1, i + 4)]))
            last = i
    print(f"   {len(kept)}: {' '.join(f'{a:.5f}/{b:.5f}' for a, b in kept)}", flush=True)
    print(f"   heights at every 100th size: {' '.join(f'{a:.4f}/{b:.4f}' for a, b in zip(sizes[::100], heights[::100]))}", flush=True)
    for hz, turns in ((10, 1), (20, 2), (50, 5), (100, 10), (500, 50)):
        x = 0.9 * np.sin(2 * np.pi * turns * np.arange(4410 * 20) / 4410)
        y = bench.raw(np.r_[x, np.zeros(LATE)])[0][LATE:][4410 * 18 : 4410 * 19] * LOUDER
        h = np.fft.fft(y)[turns] / 4410 * 2 / 0.9 * 1j * np.exp(-1j * np.pi * hz / RATE)
        print(f"   {hz} Hz: {20 * np.log10(abs(h)):.3f} dB, {np.degrees(np.angle(h)):.2f} degrees", flush=True)
    bench.close()


def crush(p: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Steps that grow with the sound."""
    steps = np.round(np.log1p(np.minimum(np.abs(x), 1) / abs(p[0])) / abs(p[1]))
    return np.asarray(np.sign(x) * np.minimum(abs(p[0]) * np.expm1(abs(p[1]) * steps), 1.0))


def rise(p: np.ndarray, x: np.ndarray, hold: int, turn: int) -> np.ndarray:
    """Steps that grow with the sound and that has none at 0, each held for some samples."""
    step = np.floor(np.log1p(np.minimum(np.abs(x), 1) / abs(p[0])) / abs(p[1]))
    y = np.sign(x) * abs(p[0]) * np.expm1(abs(p[1]) * (step + 0.5))
    return np.asarray(y[np.maximum(0, (np.arange(len(y)) - turn) // hold * hold + turn)])


def fit_9b(data: Data) -> None:
    """The lows are cut, then each value becomes a step and is held for four samples of the fast rate."""

    def model(p: np.ndarray, x: np.ndarray) -> np.ndarray:
        ready = later(through(x, cut1(abs(p[2]))), abs(p[3]) / 4)
        return down(later(rise(p[:2], ready, 4, 0), abs(p[4]) / 4))

    def off(p: np.ndarray) -> float:
        return float(np.log((data.off(model(p, data.fast)) ** 2).sum()))

    # Where a step begins, a small change tells nothing. So walk with a simplex instead of a slope.
    p, size = np.array([0.062766, 0.115181, 10.48, 2.464, 0.959]), np.array([5e-5, 5e-5, 0.2, 0.05, 0.05])
    found = optimize.minimize(off, p, method="Nelder-Mead", options={"initial_simplex": np.vstack([p, p + np.diag(size)]), "maxfev": 200})
    p = found.x
    way = "steps, held 4 from 0"
    print(f"{way}: {data.told(model(p, data.fast))} | {' '.join(f'{v:.6g}' for v in p)}", flush=True)
    (FOLDER / f"found-{data.name}.json").write_text(json.dumps({way: {"p": p.tolist(), "off": float(np.exp(found.fun / 2) / np.sqrt(len(data.where)))}}))


def mean_of(knots: np.ndarray, values: np.ndarray, x: np.ndarray) -> np.ndarray:
    """The curve's mean on the way from each sample to the next."""
    curve = interpolate.PchipInterpolator(knots, values)
    area, slope = curve.antiderivative(), curve.derivative()

    def under(x: np.ndarray) -> np.ndarray:
        inside = np.clip(x, knots[0], knots[-1])
        past = x - inside
        return np.asarray(area(inside) + past * (curve(inside) + 0.5 * slope(inside) * past))

    before = np.r_[0.0, x[:-1]]
    step = x - before
    flat = np.abs(step) < 1e-6
    return np.where(flat, bent(knots, values, 0.5 * (x + before)), (under(x) - under(before)) / np.where(flat, 1.0, step))


def fit_12a(data: Data) -> None:
    first = knots_from(0.0002)
    fit(data, "waveshaper, the mean of a curve", lambda p, x: mean_of(first, p, x), list(0.17 * np.tanh(44 / 0.17 * first)), 25)
    curved(data, "waveshaper, a curve", 44.0, 0.0002, None, [40000.0], lambda p: [low1(abs(p[0]))], 0.17)
    for name in ("clip", "tanh", "1-exp"):
        fit(data, f"waveshaper {name}", lambda p, x, f=SATS[name]: later(through(p[0] * f(p[1] * x), low1(abs(p[2]))), p[3]), [0.17, 250.0, 40000.0, 0.01], 30)


def fit_12b(data: Data) -> None:
    curved(
        data, "tube, a curve, four filters", 7.7, 0.002, None, [11.0, 0.72, 0.737, 6384.0, 21350.0, 0.72],
        lambda p: [cut2(abs(p[0]), abs(p[1])), shelf(1, abs(p[2]), abs(p[3])), low2(abs(p[4]), abs(p[5]))], 0.21,
    )  # fmt: skip
    curved(data, "tube, a curve, filters", 7.7, 0.002, None, [16.0, 0.7, 6000.0], lambda p: [cut1(abs(p[0])), shelf(1, abs(p[1]), abs(p[2]))], 0.21)
    curved(data, "tube, a shelf, a curve, a cut", 7.7, 0.002, lambda p: [shelf(1, abs(p[1]), abs(p[2]))], [16.0, 0.7, 6000.0], lambda p: [cut1(abs(p[0]))], 0.21)
    curved(data, "tube, a cut, a curve, filters", 7.7, 0.002, lambda p: [cut1(abs(p[3]))], [16.0, 0.7, 6000.0, 5.0], lambda p: [cut1(abs(p[0])), shelf(1, abs(p[1]), abs(p[2]))], 0.21)


FITS: dict[str, Callable[[Data], None]] = {
    "0A": fit_0a, "1A": fit_1a, "2A": fit_2a, "2B": fit_2b, "7B": fit_7b, "4B": fit_4b, "9B": fit_9b, "12A": fit_12a, "12B": fit_12b,
    "3A.1": lambda data: force_ways(data, 0.0005, "dry beside it"), "3A.2": lambda data: force_ways(data, 0.0005, "slow"),
    "7A.1": lambda data: force_ways(data, 0.004, "dry beside it"), "7A.2": lambda data: force_ways(data, 0.004, "slow"),
    "3A.3": lambda data: force_squared(data, 12.3, 0.05, 0.0005), "7A.3": lambda data: force_squared(data, 2.68, 0.2, 0.004),
    "3A": lambda data: force(data, 12.3, 0.05, [], 0.0005), "7A": lambda data: force(data, 2.68, 0.2, [], 0.004),
    "9A": fit_9a,
}  # fmt: skip

if __name__ == "__main__":
    main()
