"""Set Surge XT's knobs so that it sounds like a given sound: the same notes, another synth. Used by surge_ab.py.

    servant = Servants(program, notes, seconds, cycle, how_many)
    found = fit(target, servant, start, tries=400)         # settings, and how far apart the two are in dB a band

The sound is judged by its levels in bands of a sixth of an octave, every 23 ms, and by coarser bands above 200 Hz every 6 ms for
the start of a note. Phases are not looked at: a synth with free phases never plays the same twice.
"""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

import numpy as np

RATE = 44100
CYCLE = 2048
Note = tuple[float, float, int, float]  # second, seconds, pitch, velocity


class Servants:
    """Surge XT, a few of it side by side, each with the same notes and the same cycle for its wavetable."""

    def __init__(
        self, program: Path, notes: Sequence[Note], seconds: float, cycle: np.ndarray | None, many: int
    ) -> None:
        self.frames = int(seconds * RATE)
        self.folder = tempfile.TemporaryDirectory()
        rows, table = Path(self.folder.name) / "notes.txt", Path(self.folder.name) / "cycle.f32"
        rows.write_text("".join(f"{a:.6f} {n:.6f} {int(p)} {v:.1f}\n" for a, n, p, v in notes))
        if cycle is not None:
            np.asarray(cycle, dtype=np.float32).tofile(table)
        call = [str(program), str(rows), f"{seconds:.6f}", str(table) if cycle is not None else "-"]
        self.each = [subprocess.Popen(call, stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in range(many)]

    def play(self, settings: Sequence[dict[str, float]]) -> list[tuple[np.ndarray, float]]:
        """(sound, processor seconds) of each."""
        out = []
        for k in range(0, len(settings), len(self.each)):
            some = list(zip(self.each, settings[k : k + len(self.each)], strict=False))
            for one, what in some:
                assert one.stdin
                one.stdin.write((" ".join(f"{n}={v:.6g}" for n, v in what.items()) + "\n").encode())
                one.stdin.flush()
            for one, _what in some:
                assert one.stdout
                took = np.frombuffer(one.stdout.read(8), dtype=np.float64)
                raw = np.frombuffer(one.stdout.read(8 * self.frames), dtype=np.float32)
                if len(took) != 1 or len(raw) != 2 * self.frames:
                    raise RuntimeError(f"Surge ended with {one.wait()}")
                out.append((np.nan_to_num(raw.reshape(-1, 2).T.copy()), float(took[0])))
        return out

    def close(self) -> None:
        for one in self.each:
            if one.stdin:
                one.stdin.close()
            one.wait()
        self.folder.cleanup()


def _bands(x: np.ndarray, size: int, hop: int, count: int, lowest: float = 30) -> np.ndarray:
    edges = np.geomspace(lowest, 18000, count + 1)
    at = np.arange(0, max(x.shape[1] - size, 1), hop)
    window = np.hanning(size).astype(np.float32)
    power = np.zeros((size // 2 + 1, len(at)))
    for side in x:
        padded = np.pad(side.astype(np.float32), (0, size))
        power += np.abs(np.fft.rfft(padded[at[:, None] + np.arange(size)] * window, axis=1).T) ** 2
    sums = np.vstack([np.zeros(len(at)), np.cumsum(power, axis=0)])
    bins = edges * size / RATE
    low = np.clip(np.floor(bins[:-1]).astype(int), 0, size // 2)
    high = np.clip(np.maximum(np.floor(bins[1:]).astype(int), low + 1), 1, size // 2 + 1)
    return np.asarray(sums[high] - sums[low] + 1e-12)


def heard(x: np.ndarray) -> list[np.ndarray]:
    return [_bands(x, 4096, 1024, 54), _bands(x, 1024, 256, 12, 200)]


def apart(goal: list[np.ndarray], other: list[np.ndarray]) -> float:
    """How far two sounds are apart, in dB a band, their loudness set aside. The loudest bands count most, and what is
    45 dB under the top counts no more."""
    far = []
    for a, b in zip(goal, other, strict=True):
        b = b * (a.sum() / max(b.sum(), 1e-12))
        floor = a.max() * 10**-4.5
        up, down = (10 * np.log10(np.maximum(x, floor) / floor) for x in (a, b))
        counts = np.maximum(up, down)
        far.append(float(np.sqrt((np.square(up - down) * counts).sum() / max(counts.sum(), 1e-9))))
    return (2 * far[0] + far[1]) / 3


def cycle_of(x: np.ndarray, pitch: float) -> tuple[np.ndarray, float, float]:
    """One cycle of a held note: (2048 samples, how many half tones its true pitch is from `pitch`, the share of the
    sound that the cycle explains). A note that wobbles or is noise is explained badly."""
    mono = x.mean(axis=0) if np.abs(x.mean(axis=0)).max() > 0.2 * np.abs(x).max() else x[0]
    n = 1 << 16
    y = mono[RATE // 4 :][:n]  # after the start of the note
    y = y * np.hanning(len(y))
    power = np.abs(np.fft.rfft(y, 4 * n)) ** 2
    hz = RATE / (4 * n)
    base = 440 * 2 ** ((pitch - 69) / 12)

    def explained(f: float) -> float:
        lines = np.arange(1, int(18000 / f) + 1) * f / hz
        near = np.round(lines).astype(int)[:, None] + np.arange(-10, 11)
        near = np.unique(near[(near > 0) & (near < len(power))])
        return float(power[near].sum() / max(power.sum(), 1e-20))

    best = (0.0, base)
    for steps in (0, -12, 12, -24, 24, 7, -5, 5, -7, 19):  # the higher of two that explain the same is the true one
        for cents in np.arange(-60, 61, 3):
            f = base * 2 ** ((steps + cents / 100) / 12)
            much = explained(f) * (1 - 0.1 * abs(steps) / 24)
            if much > best[0] + 0.01:
                best = (much, f)
    fine = [(explained(best[1] * 2 ** (c / 1200)), best[1] * 2 ** (c / 1200)) for c in np.arange(-4, 4.1, 0.25)]
    share, f = max(fine)
    t = np.arange(len(y)) / RATE
    many = min(int(18000 / f), CYCLE // 2 - 1)
    lines = np.zeros(CYCLE // 2 + 1, dtype=complex)
    for k in range(1, many + 1):
        lines[k] = np.dot(y, np.exp(-2j * np.pi * k * f * t))
    cycle = np.fft.irfft(lines, CYCLE)
    return (cycle / max(np.abs(cycle).max(), 1e-9)).astype(np.float32), 12 * np.log2(f / base), share


# What is searched: (Surge's name, start, step, least, most). Times are powers of two of a second.
KNOBS: list[tuple[str, float, float, float, float]] = [
    ("a_filter1_cutoff", 20, 20, -50, 70),
    ("a_filter1_resonance", 0.15, 0.2, 0, 0.95),
    ("a_filter1_envmod", 10, 20, -40, 80),
    ("a_filter1_keytrack", 0.3, 0.4, 0, 1),
    ("a_env2_attack", -7, 1.5, -8, 1),
    ("a_env2_decay", -2, 1.5, -8, 3),
    ("a_env2_sustain", 0.3, 0.3, 0, 1),
    ("a_env1_attack", -7.5, 1.0, -8, 1),
    ("a_env1_decay", -1, 1.5, -8, 4),
    ("a_env1_sustain", 0.8, 0.25, 0, 1),
    ("a_env1_release", -3, 1.2, -8, 3),
    ("a_lowcut", -60, 12, -72, 15),
    ("a_level_noise", 0.0, 0.08, 0, 0.6),
    ("a_vca_velsense", -6, 6, -48, 0),
    ("a_env2_decay_shape", 1, 0.7, 0, 2),
    ("a_env1_decay_shape", 1, 0.7, 0, 2),
    ("a_env1_release_shape", 1, 0.7, 0, 2),
]
MODERN = [("a_osc1_param0", 0.7, 0.4, -1, 1), ("a_osc1_param1", 0.0, 0.4, -1, 1), ("a_osc1_param2", 0.0, 0.3, -1, 1), ("a_osc1_param3", 0.5, 0.2, 0.02, 0.98)]  # fmt: skip
DETUNE = ("a_osc1_param5", 0.15, 0.12, 0, 0.8)
FILTERS = {"none": 0, "LP 12": 1, "LP 24": 2, "LP ladder": 10, "BP 12": 6, "HP 12": 4}


def fit(
    goal: list[np.ndarray], servants: Servants, fixed: dict[str, float], known: dict[str, float], tries: int, *,
    modern: bool, seed: int = 1, begin: dict[str, float] | None = None,
) -> tuple[float, dict[str, float]]:  # fmt: skip
    """A search by evolution (CMA-ES): it moves a cloud of tries to where the best ones were. `known` are places to start
    from, read from the patch; `begin` is a try to go on from."""
    knobs = [*KNOBS, *(MODERN if modern else []), *([DETUNE] if fixed.get("a_osc1_param6", 1) > 1 else [])]
    if not fixed.get("a_filter1_type"):
        knobs = [k for k in knobs if "filter1" not in k[0] and "env2" not in k[0]]
    names = [k[0] for k in knobs]
    step, low, high = (np.array([k[i] for k in knobs]) for i in (2, 3, 4))
    start = np.array([(begin or {}).get(k[0], known.get(k[0], k[1])) for k in knobs])
    rng, dim = np.random.default_rng(seed), len(knobs)
    many = 4 + int(3 * np.log(dim))
    many += -many % len(servants.each)
    half = many // 2
    weight = np.log(half + 0.5) - np.log(np.arange(1, half + 1))
    weight /= weight.sum()
    eff = 1 / np.square(weight).sum()
    cc, cs = 4 / (dim + 4), (eff + 2) / (dim + eff + 5)
    c1 = 2 / ((dim + 1.3) ** 2 + eff)
    cmu = min(1 - c1, 2 * (eff - 2 + 1 / eff) / ((dim + 2) ** 2 + eff))
    damp, usual = 1 + cs, np.sqrt(dim) * (1 - 1 / (4 * dim) + 1 / (21 * dim**2))
    mean, wide, cov = np.zeros(dim), 0.3 if begin else 0.6, np.eye(dim)
    pc, ps = np.zeros(dim), np.zeros(dim)

    def told(u: np.ndarray) -> dict[str, float]:
        return {**fixed, **dict(zip(names, np.clip(start + step * u, low, high).tolist(), strict=True))}

    def far(us: list[np.ndarray]) -> list[float]:
        return [apart(goal, heard(x)) for x, _took in servants.play([told(u) for u in us])]

    best = (far([mean])[0], told(mean))
    for _ in range(max(1, tries // many)):
        values, axes = np.linalg.eigh(cov)
        root = np.sqrt(np.maximum(values, 1e-12))
        z = rng.standard_normal((many, dim))
        steps = (z * root) @ axes.T
        us = [mean + wide * s for s in steps]
        # Past an end the sound stays the same: a small price leads back.
        over = [
            float(np.square(start + step * u - np.clip(start + step * u, low, high)).dot(1 / np.square(step)))
            for u in us
        ]
        costs = far(us)
        order = np.argsort([c + 0.1 * o for c, o in zip(costs, over, strict=True)])
        if costs[order[0]] < best[0]:
            best = (costs[order[0]], told(us[order[0]]))
        chosen = steps[order[:half]]
        move = weight @ chosen
        mean = mean + wide * move
        ps = (1 - cs) * ps + np.sqrt(cs * (2 - cs) * eff) * (axes @ ((axes.T @ move) / root))
        pc = (1 - cc) * pc + np.sqrt(cc * (2 - cc) * eff) * move
        cov = (1 - c1 - cmu) * cov + c1 * np.outer(pc, pc) + cmu * (chosen.T * weight) @ chosen
        wide *= float(np.exp(cs / damp * (np.linalg.norm(ps) / usual - 1)))
    return best


def loudness(x: np.ndarray) -> float:
    """In dB, as the ear weighs it (near the K curve of BS.1770), over what is not silence."""
    n = 1 << int(np.ceil(np.log2(x.shape[1])))
    f = np.fft.rfftfreq(n, 1 / RATE)
    shelf = 1 + (10 ** (4 / 20) - 1) / (1 + (1500 / np.maximum(f, 1)) ** 4)
    cut = 1 / np.sqrt(1 + (38 / np.maximum(f, 1)) ** 4)
    y = np.fft.irfft(np.fft.rfft(x, n, axis=1) * shelf * cut, n, axis=1)[:, : x.shape[1]]
    piece = RATE * 2 // 5
    parts = np.array(
        [np.square(y[:, k : k + piece]).mean(axis=1).sum() for k in range(0, max(1, y.shape[1] - piece), piece // 4)]
    )
    parts = parts[parts > parts.max() * 1e-2]
    return float(10 * np.log10(max(parts.mean(), 1e-12)))
