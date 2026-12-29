"""What the plug-in Dist COLDFIRE does to a sound, seen from the outside. Used by night/60-*.sh to 69-*.sh.

    python coldfire.py capture SONG...   # what goes into each one in these songs, and what comes out
    python coldfire.py settings          # the names and values of their settings
    python coldfire.py probe             # test tones through each, as numbers

It works on copies of the projects in FOLDER (/tmp/zpkt-coldfire) and with a data folder of its own there. It plays no
sound, changes no song, project or preset, and reads nothing of the plug-in's own files: only what a host can ask it.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

FOLDER = Path(os.environ.get("COLDFIRE_HOME", "/tmp/zpkt-coldfire"))
WANTED = os.environ.get("COLDFIRE_IS", "coldfire")  # in the plug-in's path
RATE = 44100


def db(x: Any) -> Any:
    return 20 * np.log10(np.maximum(np.abs(x), 1e-12))


def row(values: Any, digits: int = 1) -> str:
    return " ".join("-" if float(v) < -140 else f"{float(v):.{digits}f}" for v in np.atleast_1d(values))


# ---- the songs ------------------------------------------------------------------------------------------------------


def copied(name: str) -> Any:
    """A copy of the project in FOLDER, with its stand-ins, and with all that only Live plays switched off."""
    import song_loads

    from zpkt.daw import plan, runs, substitute

    home = FOLDER / f"song-{name}"
    if not home.exists():
        skip = shutil.ignore_patterns("renders", "refs", "patch", "lab", "runs", "cache")
        shutil.copytree(runs.projects(Path(os.environ["COLDFIRE_BOOK"]))[name], home, ignore=skip)
    plan.use_trust(None)
    project = runs.find(str(home))
    whole = substitute.applied(project)
    return substitute.edited(runs.find(str(home)), song_loads.without_live(whole), lambda _line: None)


def ours(devices: list[Any]) -> bool:
    from zpkt.daw import drumrack

    for d in devices:
        if WANTED in str(d.get("path") or "").lower() and d["on"]:
            return True
        inner = [x for chain in d.get("parallel") or [] for x in chain]
        if ours(inner) or (d.get("rack") and ours(list(drumrack.devices(d["rack"])))):
            return True
    return False


def capture(names: list[str]) -> None:
    from zpkt.daw import host, render

    taken: list[dict[str, Any]] = []
    now = {"song": "", "track": ""}  # empty: nothing is written down

    def listen(kind: Any) -> None:
        begin, run = kind.__init__, kind.run

        def begun(self: Any, device: Any, state: bytes, *rest: Any, **more: Any) -> None:
            begin(self, device, state, *rest, **more)
            self.asked = (device, state)

        def heard(self: Any, audio: Any, **how: Any) -> Any:
            out = run(self, audio, **how)
            device, state = self.asked
            if not now["song"] or WANTED not in str(device.get("path") or "").lower():
                return out
            k = len(taken)
            device = {key: value for key, value in device.items() if key not in ("automation", "xml")}
            taken.append({**now, "k": k, "device": device, "hash": hashlib.sha256(state).hexdigest()[:8],
                          "tempo": how["tempo"], "start_beat": how["start_beat"], "delay": int(self.delay)})  # fmt: skip
            np.save(FOLDER / f"{k}.in.npy", np.asarray(audio, dtype=np.float32))
            np.save(FOLDER / f"{k}.out.npy", np.asarray(out, dtype=np.float32))
            return out

        kind.__init__, kind.run = begun, heard

    listen(host.HostedVst2)
    listen(host.HostedVst3)
    for name in names:
        began = time.time()
        project = copied(name)
        one = render.Render(project, whole=True, merge=False)
        goal = one.post(project.track("Main"))
        jobs = [one.jobs[fp] for fp in one.needed([goal])]
        chains = [j for j in jobs if j["kind"] == "ours" and not render.arithmetic(j) and ours(j["devices"])]
        one.run(["Main"])
        one.settle()
        print(f"{name}: rendered in {time.time() - began:.0f} s; {len(chains)} chains have it", flush=True)
        for job in chains:
            now.update(song=name, track=job["track_name"])
            host.run_chain({**one.asks(job), "before": [], "output": str(FOLDER / "chain.npy")})
            now.update(song="")
    (FOLDER / "taken.json").write_text(json.dumps(taken, default=str))
    for t in taken:
        fed, out = np.load(FOLDER / f"{t['k']}.in.npy"), np.load(FOLDER / f"{t['k']}.out.npy")
        d = t["device"]
        moves = [m.get("name") or m.get("param") for m in d.get("moves") or []]
        print(
            f"#{t['k']} {t['song']}, {t['track']}: {d['kind']}, state {t['hash']}, tempo {t['tempo']}, {fed.shape[1] / RATE:.0f} s, "
            f"delay {t['delay']}, moves {moves}; in peak {db(np.abs(fed).max()):.1f} rms {db(fed.std()):.1f}, "
            f"out peak {db(np.abs(out).max()):.1f} rms {db(out.std()):.1f} dB; mono in {np.array_equal(fed[0], fed[-1])}, "
            f"out {np.array_equal(out[0], out[-1])}"
        )


def kinds() -> list[dict[str, Any]]:
    """One of each different one: the same plug-in with the same state counts once."""
    found: dict[Any, dict[str, Any]] = {}
    for t in json.loads((FOLDER / "taken.json").read_text()):
        found.setdefault((t["device"]["path"], t["hash"]), t)
    return list(found.values())


def opened(t: dict[str, Any]) -> Any:
    from zpkt.daw import host

    return host.open_device(t["device"], FOLDER / f"song-{t['song']}" / "blobs", RATE)


# ---- the settings ---------------------------------------------------------------------------------------------------


class ParameterInfo(ctypes.Structure):
    _fields_ = [
        ("id", ctypes.c_uint32), ("title", ctypes.c_uint16 * 128), ("short", ctypes.c_uint16 * 128),
        ("units", ctypes.c_uint16 * 128), ("steps", ctypes.c_int32), ("default", ctypes.c_double),
        ("unit", ctypes.c_int32), ("flags", ctypes.c_int32),
    ]  # fmt: skip


def words(text: Any) -> str:
    return bytes(text).decode("utf-16-le", "replace").split("\0")[0]


def parameters(fx: Any, state: bytes) -> list[tuple[int, str, float, str]]:
    """(number, name, value from 0 to 1, value in words) of every setting."""
    if hasattr(fx, "params"):  # a VST2
        return [
            (i, fx.param_name(i), fx.get(i), f"{fx._text(7, i)} {fx._text(6, i)}".strip()) for i in range(fx.params)
        ]
    from ctypes import POINTER, c_double, c_int32, c_uint32, c_void_p

    from zpkt.daw.vst3 import Stream, _method

    fx.normalized(0, 0.0)  # makes the controller
    ctl = fx.controller
    _method(ctl, 5, c_int32, c_void_p)(Stream(state).ptr)
    out = []
    for i in range(_method(ctl, 8, c_int32)()):
        info = ParameterInfo()
        _method(ctl, 9, c_int32, c_int32, POINTER(ParameterInfo))(i, ctypes.byref(info))
        value = float(_method(ctl, 14, c_double, c_uint32)(info.id))
        said = (ctypes.c_uint16 * 128)()
        _method(ctl, 10, c_int32, c_uint32, c_double, c_void_p)(info.id, value, ctypes.addressof(said))
        out.append((int(info.id), words(info.title), value, f"{words(said)} {words(info.units)}".strip()))
    return out


def settings() -> None:
    held: dict[str, dict[str, tuple[int, float, str]]] = {}
    for t in kinds():
        kind = t["device"]["kind"]
        try:
            fx = opened(t)
            state = (FOLDER / f"song-{t['song']}" / "blobs" / t["device"]["state"]).read_bytes()
            rows = parameters(fx.fx, state)
        except Exception as exc:
            print(f"== #{t['k']} {kind} failed: {type(exc).__name__}: {exc}")
            continue
        print(f"== #{t['k']} {kind}, {len(rows)} settings, {len(state)} bytes of state")
        first = held.setdefault(kind, {})
        shown = []
        for number, name, value, said in rows:
            if name in first and first[name][1:] == (round(value, 5), said):
                continue
            if name not in first:
                first[name] = (number, round(value, 5), said)
            shown.append(f"{number} {name}={value:.4f} ({said})")
        print(("all: " if len(shown) == len(rows) else "different from the first of its kind: ") + "; ".join(shown))
        fx.close()


def hidden() -> None:
    """The settings that a song keeps for it and no host is told, such as the routing: names and numbers only."""
    import re

    first: dict[str, str] = {}
    for t in kinds():
        data = (FOLDER / f"song-{t['song']}" / "blobs" / t["device"]["state"]).read_bytes()
        if data[1:400:2].count(0) > 150:
            data = data[::2]
        text = data.decode("latin-1")
        fx = opened(t)
        told = {re.sub(r"\W", "", name).lower() for _n, name, _v, _s in parameters(fx.fx, data)[:183]}
        fx.close()
        plain = re.sub(r"[^\x20-\x7e]+", " ", text)
        pairs = re.findall(r"([A-Za-z][\w.:\-]{2,60})[ =\"'>]+([-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?)(?![\w.])", plain)
        found: dict[str, str] = {}
        for name, value in pairs:
            key = name
            while key in found:
                key += "'"
            found[key] = f"{float(value):.6g}"
        print(f"== #{t['k']} {t['device']['kind']}: {len(plain)} characters, {len(pairs)} pairs")
        if not first:
            print(re.sub(r"/\S+|[\w.]+@[\w.]+", "(...)", plain[:260]))
        shown = [
            f"{key}={value}" for key, value in found.items()
            if first.get(key) != value and re.sub(r"\W", "", key).lower() not in told
        ]  # fmt: skip
        first = first or found
        print(" ".join(shown)[: 7000 if first is found else 2600])


# ---- test tones -----------------------------------------------------------------------------------------------------


def tone(freq: float, level: float, seconds: float = 0.6) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    ramp = np.minimum(1.0, t / 0.01)
    one = 10 ** (level / 20) * np.sin(2 * np.pi * freq * t) * ramp
    return np.asarray([one, one], dtype=np.float32)


def harmonics(out: np.ndarray, freq: float, most: int = 9) -> np.ndarray:
    """The peak level in dB of the steady part at 0, 1, 2 ... times the frequency."""
    tail = out[-int(0.4 * RATE) :].astype(np.float64)
    turn = np.exp(-2j * np.pi * freq * np.arange(len(tail))[None, :] / RATE * np.arange(most + 1)[:, None])
    window = np.hanning(len(tail) + 1)[:-1]
    found = (turn * window @ tail) / window.sum() * np.where(np.arange(most + 1) > 0, 2, 1)
    found[np.arange(most + 1) * freq > RATE / 2] = 0
    return np.asarray(db(np.abs(found)))


def bands(x: np.ndarray) -> np.ndarray:
    """The power in dB in each third of an octave from 31 Hz to 16 kHz."""
    from scipy import signal

    freqs, power = signal.welch(x, RATE, nperseg=8192)
    centres = 1000.0 * 2.0 ** (np.arange(-15, 13) / 3)
    total = [power[(freqs >= c * 2 ** (-1 / 6)) & (freqs < c * 2 ** (1 / 6))].sum() * freqs[1] for c in centres]
    return np.asarray(10 * np.log10(np.maximum(total, 1e-20)))


def probe() -> None:
    for t in kinds():
        print(f"== #{t['k']} {t['device']['kind']} {t['song']}, {t['track']}", flush=True)
        try:
            probe_one(t)
        except Exception as exc:
            print(f"failed: {type(exc).__name__}: {exc}")


def probe_one(t: dict[str, Any]) -> None:
    fx = opened(t)

    def play(x: np.ndarray) -> np.ndarray:
        fx.fx.reset()
        return np.asarray(fx.run(x, frames=x.shape[1], tempo=t["tempo"], start_beat=0.0), dtype=np.float64)

    noise = np.random.default_rng(1).standard_normal((2, 4 * RATE)).astype(np.float32) * 0.1
    a, b = play(noise), play(noise)
    print(f"twice the same: {np.array_equal(a, b)}, apart {db(np.abs(a - b).max()):.0f} dB; ", end="")
    nudged = noise.copy()
    nudged[:, 1000] = np.nextafter(nudged[:, 1000], 1)
    c = play(nudged)
    each = [db(np.abs(a - c)[:, int(s * RATE) : int((s + 0.5) * RATE)].max()) for s in (0, 1, 2, 3)]
    print(f"one last bit changed: {row(each, 0)} dB after 0 1 2 3 s")
    left = play(noise * np.array([[1.0], [0.0]], dtype=np.float32))
    print(f"left only: out {row(db(left.std(axis=1)))} dB; both: {row(db(a.std(axis=1)))}")
    quiet = play(np.zeros((2, 2 * RATE), dtype=np.float32))
    print(f"silence in: {row(db(quiet.std(axis=1)), 0)} dB")
    print("tones: Hz, level in dB, then the level out at 0 (a constant), 1, 2 ... 9 times the frequency")
    for freq in (50.0, 200.0, 1000.0, 5000.0):
        for level in (-60, -40, -30, -20, -12, -6, 0):
            print(f"{freq:.0f} {level}: {row(harmonics(play(tone(freq, level))[0], freq))}")
    x = np.zeros((2, RATE // 2), dtype=np.float32)
    x[:, 4410] = 10 ** (-50 / 20)
    y = play(x)[0]
    freqs = 20.0 * 2.0 ** (np.arange(0, 41) / 4)
    turn = np.exp(-2j * np.pi * freqs[:, None] * np.arange(len(y))[None, :] / RATE)
    print(f"a click at -50 dB, its gain from 20 Hz up, four an octave: {row(db((turn @ y) * 10 ** (50 / 20)))}")
    where = int(np.abs(y).argmax())
    print(f"its largest sample is {where - 4410} late; around it: {row(y[where - 8 : where + 24] * 10 ** (50 / 20), 4)}")
    burst = tone(1000.0, -40.0, 1.0)
    at = np.arange(burst.shape[1]) / RATE
    burst[:, (at > 0.3) & (at < 0.6)] *= 10 ** (34 / 20)
    out = play(burst)[0]
    steps = np.r_[np.arange(0.28, 0.4, 0.01), np.arange(0.4, 0.58, 0.05), np.arange(0.59, 0.72, 0.01), 0.8, 0.9, 0.99]
    print(f"1 kHz at -40, at -6 from 0.3 to 0.6 s; rms each 10 ms from 0.28: "
          f"{row([db(out[int(s * RATE) : int(s * RATE) + 441].std()) for s in steps])}")  # fmt: skip
    fed, real = np.load(FOLDER / f"{t['k']}.in.npy")[0], np.load(FOLDER / f"{t['k']}.out.npy")[0]
    print(f"the song's own sound, thirds of an octave from 31 Hz, in: {row(bands(fed))}\n  out: {row(bands(real))}")
    x = np.load(FOLDER / f"{t['k']}.in.npy")
    began = time.perf_counter()
    play(x)
    took = time.perf_counter() - began
    print(f"its song of {x.shape[1] / RATE:.0f} s took {took:.2f} s: {x.shape[1] / RATE / took:.0f} times real time")
    fx.close()


# ---- one part at a time ---------------------------------------------------------------------------------------------

IN, OUT, MIX, COLOR = 1, 2, 3, 4
LEVEL, WET, SLOT, PRE, POST, HP, LP, USED, KIND, DRIVE = 7, 8, 9, 10, 14, 15, 16, 17, 18, 19  # of stage A
B = 26  # so much further on is the same of stage B
PLAIN = {IN: 0.5, OUT: 0.5, MIX: 1.0, COLOR: 0.5}  # in and out at 0 dB, all wet, no color


class Bench:
    """One of the song's COLDFIREs with some of its settings turned, for this process only."""

    def __init__(self, k: int, turned: dict[int, float] | None = None) -> None:
        self.t = next(t for t in kinds() if t["k"] == k)
        self.fx = opened(self.t)
        self.turn(turned or {})

    def turn(self, turned: dict[int, float]) -> None:
        if hasattr(self.fx.fx, "params"):
            for number, value in turned.items():
                self.fx.fx.set(number, value)
            self.fx.fx.idle(0.1)
            self.fx.fx.process(frames=RATE // 2)
        else:
            self.fx.fx.process(frames=RATE // 2, changes=[(0, n, v) for n, v in turned.items()])

    def raw(self, x: np.ndarray) -> np.ndarray:
        """What comes out of it, with its delay left in, after half a second of silence."""
        x = np.atleast_2d(np.asarray(x, dtype=np.float32))
        x = x if len(x) == 2 else np.repeat(x, 2, axis=0)
        fed = np.concatenate([np.zeros((2, RATE // 2), dtype=np.float32), x], axis=1)
        return np.asarray(self.fx.fx.process(fed, tempo=self.t["tempo"])[:, RATE // 2 :], dtype=np.float64)

    def play(self, x: np.ndarray) -> np.ndarray:
        """What comes out of it, from a rest of half a second."""
        rest = np.zeros((2, RATE // 2), dtype=np.float32)
        x = np.atleast_2d(np.asarray(x, dtype=np.float32))
        fed = np.concatenate([rest, x if len(x) == 2 else np.repeat(x, 2, axis=0)], axis=1)
        out = self.fx.run(fed, frames=fed.shape[1], tempo=self.t["tempo"], start_beat=0.0)
        return np.asarray(out[:, RATE // 2 :], dtype=np.float64)

    def close(self) -> None:
        self.fx.close()


def response(bench: Bench, freqs: np.ndarray, level: float = -80.0) -> tuple[np.ndarray, float]:
    """The gain in dB at these frequencies for a quiet click, and how late the sound comes, in samples."""
    x = np.zeros(RATE)
    x[4410] = 10 ** (level / 20)
    y = bench.play(x)[0] / 10 ** (level / 20)
    turn = np.exp(-2j * np.pi * freqs[:, None] * (np.arange(len(y)) - 4410)[None, :] / RATE)
    found = turn @ y
    near = np.exp(-2j * np.pi * np.array([[4000.0], [4100.0]]) * (np.arange(len(y)) - 4410)[None, :] / RATE) @ y
    late = -float(np.angle(near[1] / near[0])) / (2 * np.pi * 100.0) * RATE
    return np.asarray(db(np.abs(found))), late


HALVES = 20.0 * 2.0 ** (np.arange(0, 21) / 2)


def curve(bench: Bench, freq: float, most: float, at: np.ndarray, late: float) -> tuple[np.ndarray, np.ndarray]:
    """What comes out where a sine of `most` passes `at` on its way up, and on its way down."""
    turns = 6 if freq < 100 else 40
    t = np.arange(int(turns * RATE / freq)) / RATE
    y = bench.play(most * np.sin(2 * np.pi * freq * t))[0]
    phase = np.arcsin(np.clip(at / most, -1, 1)) / (2 * np.pi)
    up = (turns - 2 + phase) / freq * RATE + late
    down = (turns - 2 + 0.5 - phase) / freq * RATE + late
    where = np.arange(len(y))
    return np.interp(up, where, y), np.interp(down, where, y)


def folded(bench: Bench, freq: float = 5000.0, level: float = 0.0) -> str:
    """Harmonics of a high tone, those above half the rate where they would fold to."""
    y = bench.play(tone(freq, level, 1.0))[0][-RATE // 2 :]
    window = np.hanning(len(y) + 1)[:-1]
    out = []
    for k in range(1, 24):
        there = (k * freq) % RATE
        there = min(there, RATE - there)
        out.append(db(2 * abs(np.exp(-2j * np.pi * there * np.arange(len(y)) / RATE) * window @ y) / window.sum()))
    return row(out, 0)


STAGES = [(0, 0), (1, 0), (2, 0), (2, B), (3, 0), (3, B), (4, B), (7, 0), (7, B), (9, 0), (9, B), (10, 0), (10, B),
          (12, 0), (12, B)]  # fmt: skip


def alone(k: int, stage: int) -> Bench:
    """With only this stage in use, at 0 dB in and out of it."""
    other = B - stage
    return Bench(k, {**PLAIN, SLOT + stage: 1.0, SLOT + other: 0.0, LEVEL + stage: 0.5, WET + stage: 1.0})


def parts() -> None:
    print("which way round are the switches? The harmonics 0 to 5 of 200 Hz at -12 dB, with a slot's switch at 0 and 1")
    for k, slot, used in ((0, SLOT, USED), (3, SLOT, USED), (3, SLOT + B, USED + B)):
        for one, two in ((0.0, 0.0), (0.0, 1.0), (1.0, 0.0), (1.0, 1.0)):
            bench = Bench(k, {**PLAIN, SLOT: 0.0, SLOT + B: 0.0, slot: one, used: two})
            print(f"#{k} setting {slot}={one:.0f} {used}={two:.0f}: {row(harmonics(bench.play(tone(200, -12))[0], 200, 5))}")
            bench.close()
    print("color alone, gain at 20 Hz and up, two an octave, for a click at -80 dB; how late the sound is in samples")
    for value in (0.5, 0.0, 0.072, 0.16, 0.256, 0.528, 0.7, 0.752, 1.0):
        bench = Bench(3, {**PLAIN, SLOT: 0.0, SLOT + B: 0.0, COLOR: value})
        gains, late = response(bench, HALVES)
        print(f"{value}: {row(gains, 2)}; {late:.2f}")
        bench.close()
    at = np.array([0.1, 0.5, 0.7, 0.8, 0.9, 1.0, 1.05, 1.1, 1.15, 1.2, 1.3, 1.5, 2.0, 3.0, 4.0])
    for k in (3, 2):
        bench = Bench(k, {**PLAIN, SLOT: 0.0, SLOT + B: 0.0})
        late = response(bench, HALVES)[1]
        for freq in (50.0, 1000.0):
            print(f"#{k}, no stage: what goes in {row(at, 2)}; out at {freq:.0f} Hz {row(curve(bench, freq, 4.2, at, late)[0], 3)}")
        bench.close()
    u = np.linspace(-1, 1, 49)
    for k, stage in STAGES:
        bench = alone(k, stage)
        print(f"== #{k} stage {'B' if stage else 'A'}, setting {KIND + stage}, alone", flush=True)
        gains, late = response(bench, HALVES)
        print(f"quiet gains {row(gains, 1)}; late {late:.2f}")
        at = 4.0 * np.sign(u) * u**2
        up, down = curve(bench, 40.0, 4.0, at, late)
        up2, down2 = curve(bench, 400.0, 4.0, at, late)
        print(f"40 Hz up: {row(up, 3)}")
        if np.abs(up - down).max() > 0.02:
            print(f"   down: {row(down, 3)}")
        if max(np.abs(up - up2).max(), np.abs(down - down2).max()) > 0.03:
            print(f"400 Hz up: {row(up2, 3)}\n   down: {row(down2, 3)}")
        print(f"5 kHz at 0 dB, its harmonics folded: {folded(bench)}")
        bench.close()


# ---- what a model of a part is fitted to -----------------------------------------------------------------------------


def transfer(bench: Bench, level: float, freqs: np.ndarray, side: int = 0) -> tuple[np.ndarray, float]:
    """Its gain at these frequencies for noise of `level` dB, as complex numbers with the delay taken out, and that delay
    in samples."""
    seconds, size = 6, 8192
    x = np.random.default_rng(2).standard_normal(seconds * RATE) * 10 ** (level / 20)
    y = bench.raw(x)[side]
    window, hop = np.hanning(size), size // 4
    at = range(RATE // 2, len(x) - size, hop)
    a = np.array([np.fft.rfft(window * x[i : i + size]) for i in at])
    b = np.array([np.fft.rfft(window * y[i : i + size]) for i in at])
    whole = (np.conj(a) * b).sum(0) / (np.abs(a) ** 2).sum(0)
    bins = np.arange(len(whole)) * RATE / size
    late = float(np.abs(np.fft.irfft(whole)).argmax())
    turned = whole * np.exp(2j * np.pi * bins * late / RATE)
    return np.interp(freqs, bins, turned.real) + 1j * np.interp(freqs, bins, turned.imag), late


def period(bench: Bench, samples: int, level: float, late: float) -> np.ndarray:
    """One turn of what comes out for a sine of this many samples a turn, once it has settled."""
    turns = int(np.ceil(1.5 * RATE / samples))
    x = level * np.sin(2 * np.pi * np.arange(turns * samples) / samples)
    y = bench.raw(np.r_[x, np.zeros(int(late))])[0][int(late) :]
    keep = max(1, int(0.3 * RATE / samples))
    return np.asarray(y[: turns * samples].reshape(turns, samples)[-keep:].mean(axis=0))


def whole(values: np.ndarray) -> str:
    """Numbers as whole ones, with what the largest stands for in front."""
    most = float(np.abs(values).max()) or 1.0
    return f"{most:.4g}: " + " ".join(str(round(v)) for v in values / most * 999)


def shapes(which: list[tuple[int, int]]) -> None:
    """Each part alone, its level at -12 dB so that the clip at the end is out of the way."""
    for k, stage in which:
        split = {2: 1.0, 7: 1.0}.get(k) if not stage else {2: 0.0, 7: 0.0}.get(k)
        bench = alone(k, stage)
        bench.turn({LEVEL + stage: 0.25, **({6: split} if split is not None else {})})
        print(f"== #{k} {'B' if stage else 'A'}", flush=True)
        for level in (-90.0, -60.0, -30.0):
            gains, late = transfer(bench, level, HALVES)
            print(f"noise at {level:.0f}: gains {row(db(gains), 2)}; turned by {row(np.degrees(np.angle(gains)), 0)}; late {late:.0f}")
        for samples in (441, 42):
            for level in (0.03, 0.1, 0.3, 1.0, 3.0):
                y = period(bench, samples, level, late)
                print(f"{samples} {level} {whole(y[:: max(1, samples // 63)])}")
        bench.close()


THIRDS = 20.0 * 2.0 ** (np.arange(0, 31) / 3)


def click(bench: Bench, size: float = 0.25) -> tuple[np.ndarray, int]:
    """Two seconds of what comes out for one sample of this size, for each unit of it, and where the largest is."""
    x = np.zeros(2 * RATE)
    x[0] = size
    y = bench.raw(x)[0] / size
    return y, int(np.abs(y).argmax())


def at_freqs(y: np.ndarray, late: float, freqs: np.ndarray = THIRDS) -> np.ndarray:
    return np.asarray(np.exp(-2j * np.pi * freqs[:, None] * (np.arange(len(y)) - late)[None, :] / RATE) @ y)


def said(gains: np.ndarray) -> str:
    return f"{row(db(gains), 3)}; turned {row(np.degrees(np.angle(gains)), 1)}"


def straight() -> None:
    """All that does not distort: the filters around its faster rate, the color, the mix, the split and the filter after."""
    none = {**PLAIN, SLOT: 0.0, SLOT + B: 0.0}
    for k in (3, 2):
        bench = Bench(k, none)
        y, late = click(bench)
        print(f"#{k} with nothing in use, a click: the largest is {late} late; from 60 before it, in 1e-6:")
        print(" ".join(str(round(v * 1e6)) for v in y[late - 60 : late + 61]))
        print("plain:", said(at_freqs(y, late)))
        for turned in ({COLOR: 0.0}, {COLOR: 1.0}, {COLOR: 0.256}, {COLOR: 1.0, MIX: 0.0}, {MIX: 0.0}, {MIX: 0.5}):
            if k == 2 and MIX not in turned:
                continue
            bench.turn({**none, **turned})
            print(f"{turned}: {said(at_freqs(click(bench)[0], late))}")
        bench.turn({**none, IN: 0.75, MIX: 0.0})
        print(f"in at 12 dB, mix 0: {row(db(at_freqs(click(bench)[0], late))[15:16], 3)}", end="; ")
        bench.turn({**none, OUT: 0.75, MIX: 0.0})
        print(f"out at 12 dB, mix 0: {row(db(at_freqs(click(bench)[0], late))[15:16], 3)}")
        bench.close()
    for k in (3, 0, 2, 7, 9, 10, 12):
        # Both stages in use and distorting nothing: each one's level says which way the sound goes.
        plain = {**PLAIN, SLOT: 1.0, SLOT + B: 1.0, USED: 0.0, USED + B: 0.0, WET: 1.0, WET + B: 1.0, POST: 0.0, POST + B: 0.0}
        bench = Bench(k, plain)
        for one, two in ((0.5, 0.5), (0.0, 0.5), (0.5, 0.0)):
            bench.turn({LEVEL: one, LEVEL + B: two})
            y, late = click(bench)
            print(f"#{k} levels {one} {two}, late {late}: {said(at_freqs(y, late))}")
        if k in (2, 7, 10):
            stage = B if k != 10 else 0
            bench.turn({LEVEL: 0.5, LEVEL + B: 0.5, POST + stage: 1.0})
            y, late = click(bench)
            print(f"#{k} with the filter after: {said(at_freqs(y, late))}")
        bench.close()


def facts() -> None:
    """The routing and the like of each, what its own rounding does, and how the clip at the end bends."""
    import re

    for t in kinds():
        data = (FOLDER / f"song-{t['song']}" / "blobs" / t["device"]["state"]).read_bytes()
        text = data[::2] if data[1:400:2].count(0) > 150 else data
        plain = re.sub(r"[^\x20-\x7e]+", " ", text.decode("latin-1"))
        named = r"(?:Routing|Dynamics|Feedback|Oversampl|Quality|Post|Pre|MultiDist|Transfo|Wavefolder|BusForce|Tape|Grampian|Rectifier|BitCrusher|Slot|Mode|Bypass|_On)"
        pairs = re.findall(rf"([A-Za-z]\w*{named}\w*) ([-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?)(?![\w.])", plain)
        found: dict[str, str] = {}
        for name, value in pairs:
            found.setdefault(name.replace("DistortionVariant_", "").replace("Bypass", "Byp"), f"{float(value):.4g}")
        print(f"#{t['k']} " + " ".join(f"{name}~{value}" for name, value in found.items())[:1500])
        x = np.load(FOLDER / f"{t['k']}.in.npy")[:, : 60 * RATE]
        bench = Bench(t["k"])
        one, two = bench.raw(x), bench.raw(x)
        bench.close()
        bench = Bench(t["k"])
        three = bench.raw(x)
        print(
            f"   its song's sound twice: rms {db(one.std()):.1f}, apart rms {db((one - two).std()):.1f} most "
            f"{db(np.abs(one - two).max()):.1f}; opened anew, apart rms {db((one - three).std()):.1f}"
        )
        bench.close()
    bench = Bench(3, {**PLAIN, SLOT: 0.0, SLOT + B: 0.0})
    x = np.repeat(np.arange(0.9, 1.52, 0.02), 400)
    y = bench.raw(x)[0]
    late = transfer(bench, -30.0, HALVES)[1]
    print("the clip at the end, from 0.9 in steps of 0.02:", row(y[np.arange(31) * 400 + 300 + int(late)], 5))
    bench.close()


if __name__ == "__main__":
    FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    {"capture": lambda: capture(sys.argv[2:]), "settings": settings, "hidden": hidden, "parts": parts, "facts": facts, "straight": straight,
     "shapes": lambda: shapes([(int(w[:-1]), B * (w[-1] == "B")) for w in sys.argv[2:]]), "probe": probe}[sys.argv[1]]()
