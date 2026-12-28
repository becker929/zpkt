"""How fast each hosted plug-in renders here, as a multiple of real time: `zpkt daw speed`.

    speed.measure(devices, blobs, rate=44100)   # [{"name": "Dist COLDFIRE", "music_x": 38.2, "quiet_x": 9.1, ...}]

Each plug-in gets a process of its own, one after another, so nothing else is rendering while it is timed and one
that crashes ends only its own line. It is opened the way a render opens it (zpkt.daw.host), then timed on a probe:

- `open_s`, `warm_s`: loading it with its state, and its two seconds of silence. The fixed wait between the two
  (`host.SETTLE_S`) is in neither.
- `music_x`: how many times faster than real time it renders a beat (an instrument: notes).
- `quiet_x`: the same over the silence after the beat. Much lower than `music_x` means its tails run into numbers
  so small that the processor handles each one in a slow way.
- `quiet_plain_x`: `quiet_x` without the host's cure for that (zpkt.daw.fpu), as it was before 28 December 2026.
- `live_mode_x`: a VST2 told that it plays live and not offline. Much higher than `music_x` means it switches to
  a costlier quality when it renders offline.
- `hot`: on a Mac, where the time goes inside it: the functions and libraries at the top of the stack (`sample`).

The answers are the rig's (`<data_dir>/daw/speed.json`), the latest for each plug-in under its name in the trust list.
"""

from __future__ import annotations

import json
import os
import platform
import re
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, cast

import numpy as np

from zpkt.daw import fpu, host, runs, trust
from zpkt.daw.model import Device

TEMPO = 160.0
MUSIC_S = 16.0
QUIET_S = 60.0  # a long reverb needs most of a minute to fall that far
PROFILE_S = 3
TIMEOUT_S = 300.0
HOT, SAID = 8, 3  # so many functions of a profile are kept, and so many printed
CPUS = {0x01000007: "x86_64", 0x0100000C: "arm64"}
KINDS = ("vst2", "vst3")


def probe(rate: int, seconds: float = MUSIC_S) -> np.ndarray:
    """A beat to feed an effect: a falling bass note on each beat and noise on each half beat, stereo."""
    t = np.arange(int(seconds * rate)) / rate
    beat = t * TEMPO / 60.0
    noise = np.random.default_rng(1).standard_normal((2, len(t)))
    bass = 0.4 * np.exp(-(beat % 1.0) * 6.0) * np.sin(2 * np.pi * 55.0 * t)
    return np.asarray(bass + 0.1 * noise * np.exp(-((2 * beat) % 1.0) * 20.0), dtype=np.float32)


def line(seconds: float = MUSIC_S) -> list[list[float]]:
    """Notes to feed an instrument: one each half beat, over two octaves, with a chord every fourth beat."""
    beats = int(seconds * TEMPO / 60.0)
    single = [[36.0 + (7 * k) % 24, k / 2, 0.4, 100.0] for k in range(2 * beats)]
    chords = [[pitch, float(k), 1.5, 80.0] for k in range(0, beats, 4) for pitch in (48.0, 51.0, 55.0)]
    return sorted(single + chords, key=lambda n: (n[1], n[0]))


def architectures(bundle: Path) -> list[str]:
    """The processors a Mac plug-in is built for, from its binary's first bytes ([] when it is no Mac binary)."""
    folder = bundle / "Contents" / "MacOS"
    file = next((f for f in sorted(folder.iterdir()) if f.is_file()), None) if folder.is_dir() else None
    if file is None:
        return []
    with file.open("rb") as f:
        head = f.read(4096)
    if len(head) < 8:
        return []
    fat = struct.unpack(">I", head[:4])[0]
    if fat in (0xCAFEBABE, 0xCAFEBABF):
        size = 20 if fat == 0xCAFEBABE else 32
        count = min(struct.unpack(">I", head[4:8])[0], (len(head) - 8) // size)
        kinds = [struct.unpack(">I", head[8 + i * size : 12 + i * size])[0] for i in range(count)]
    elif struct.unpack("<I", head[:4])[0] == 0xFEEDFACF:
        kinds = [struct.unpack("<I", head[4:8])[0]]
    else:
        return []
    return [CPUS.get(kind, hex(kind)) for kind in kinds]


def _sysctl(name: str) -> str:
    try:
        return subprocess.run(["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True).stdout.strip()
    except OSError:
        return ""


def _flushes() -> bool:
    """Does the host's cure for slow tails (zpkt.daw.fpu) work on this processor?"""
    with fpu.flushing():
        return fpu.is_on()


def machine() -> dict[str, Any]:
    """What the timings were made on. `translated`: this Python runs under Rosetta, and every plug-in with it."""
    mac = sys.platform == "darwin"
    return {
        "chip": (_sysctl("machdep.cpu.brand_string") if mac else "") or platform.processor() or platform.machine(),
        "cores": os.cpu_count() or 1,
        "process": platform.machine(),
        "flushes": _flushes(),
        "translated": mac and _sysctl("sysctl.proc_translated") == "1",
    }


def hottest(report: str, most: int = HOT) -> list[dict[str, Any]]:
    """Where the main thread was, from a report of the Mac's `sample`: the functions it was in itself (not in one
    they called), with the library each is in and its share of the samples. That is the thread the plug-in renders
    on. A plug-in's own threads are left out: most of them only wait, and `sample` counts waiting like work."""
    _before, _head, graph = report.partition("Call graph:")
    own: dict[tuple[str, str], int] = {}
    above: list[tuple[int, tuple[str, str] | None]] = []  # the calls that led here: the column of each, and what it is
    inside = False
    for row in graph.splitlines()[1:]:
        hit = re.match(r"^([\s+!:|]*)(\d+)\s+(.+)$", row)
        if hit is None or row.startswith("Total number"):
            if above:
                break
            continue
        column, count, rest = len(hit[1]), int(hit[2]), hit[3]
        if rest.startswith("Thread_"):
            if inside:
                break
            inside = "main-thread" in rest
            above = [(column, None)]
            continue
        if not inside:
            continue
        named = re.match(r"^(.+?)\s+\(in ([^)]+)\)", rest)
        what = (named[1], named[2]) if named else (rest.split("  ")[0], "")
        while len(above) > 1 and above[-1][0] >= column:
            above.pop()
        caller = above[-1][1]
        if caller is not None:
            own[caller] -= count
        own[what] = own.get(what, 0) + count
        above.append((column, what))
    total = sum(own.values()) or 1
    rows = sorted(own.items(), key=lambda row: -row[1])[:most]
    return [{"function": what[0], "in": what[1], "share": round(count / total, 3)} for what, count in rows if count]


def _profile(work: Callable[[], object]) -> list[dict[str, Any]]:
    """Where the time goes while `work` runs over and over (on a Mac; nothing elsewhere)."""
    tool = Path("/usr/bin/sample")
    if not tool.exists():
        return []
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "sample.txt"
        watcher = subprocess.Popen(
            [str(tool), str(os.getpid()), str(PROFILE_S), "-mayDie", "-file", str(out)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        end = time.monotonic() + PROFILE_S + 20
        while watcher.poll() is None and time.monotonic() < end:
            work()
        if watcher.poll() is None:
            watcher.kill()
        return hottest(out.read_text(errors="replace")) if out.exists() else []


def _times(seconds: float, work: Callable[[], object]) -> float:
    """How many times faster than real time `work` made `seconds` of sound."""
    began = time.perf_counter()
    work()
    return round(seconds / max(time.perf_counter() - began, 1e-9), 1)


def one(device: Device, blobs: Path, rate: int, profile: bool = True) -> dict[str, Any]:
    """Time one plug-in in this process."""
    notes = line()
    music, quiet = probe(rate), np.zeros((2, int(QUIET_S * rate)), dtype=np.float32)

    def play(fx: host.Hosted) -> np.ndarray:
        sound = None if fx.is_instrument else music
        return fx.run(
            sound, frames=music.shape[1], tempo=TEMPO, start_beat=0.0, notes=notes if fx.is_instrument else ()
        )

    def rest(fx: host.Hosted) -> np.ndarray:
        after = MUSIC_S * TEMPO / 60.0
        return fx.run(None if fx.is_instrument else quiet, frames=quiet.shape[1], tempo=TEMPO, start_beat=after)

    began = time.perf_counter()
    with host.load_device(device, blobs, rate) as fx:
        opened = time.perf_counter()
        host.settle([fx])
        answer: dict[str, Any] = {
            "open_s": round(opened - began, 3),
            "warm_s": round(time.perf_counter() - opened - host.SETTLE_S, 3),
            "instrument": fx.is_instrument,
            "music_x": _times(MUSIC_S, lambda: play(fx)),
            "quiet_x": _times(QUIET_S, lambda: rest(fx)),
        }
        if profile:
            answer["hot"] = _profile(lambda: play(fx))
    with host.open_device(device, blobs, rate) as fx:
        fpu.wanted = False
        play(fx)
        answer["quiet_plain_x"] = _times(QUIET_S, lambda: rest(fx))
        fpu.wanted = True
    if device["kind"] == "vst2":
        with host.open_device(device, blobs, rate) as fx:
            assert isinstance(fx, host.HostedVst2)
            fx.fx.offline = False
            answer["live_mode_x"] = _times(MUSIC_S, lambda: play(fx))
    return answer


def as_it_opens(path: Path) -> Device:
    """A bundle as a device, with no state of a project."""
    kind = "vst3" if path.suffix == ".vst3" else "vst2"
    return cast(Device, {"kind": kind, "name": path.stem, "path": str(path)})


def unique(devices: Iterable[Device]) -> list[Device]:
    """The plug-ins our own hosts can open, each once (with the state it is first met with)."""
    found: dict[str, Device] = {}
    for device in devices:
        if device.get("kind") in KINDS and device.get("path") and device.get("on", True):
            found.setdefault(trust.key(device), device)
    return list(found.values())


def _apart(task: dict[str, Any]) -> dict[str, Any]:
    """`one` in a process of its own."""
    try:
        done = subprocess.run(
            [sys.executable, "-m", "zpkt.daw.speed"],
            input=json.dumps(task), capture_output=True, text=True, timeout=TIMEOUT_S,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return {"error": f"gave no answer in {TIMEOUT_S:.0f} s"}
    for row in reversed(done.stdout.splitlines()):  # a plug-in may print lines of its own
        if row.startswith('{"speed": '):
            return dict(json.loads(row)["speed"])
    last = done.stderr.strip().splitlines()[-1:] or [f"its process ended with {done.returncode}"]
    return {"error": last[0]}


def measure(
    jobs: Sequence[tuple[Device, Path]],
    *,
    rate: int = 44100,
    profile: bool = True,
    log: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """Time each (device, folder of its blobs), one after another."""
    rows = []
    for device, blobs in jobs:
        said = _apart({"device": device, "blobs": str(blobs), "rate": rate, "profile": profile})
        row = {
            "name": trust.key(device),
            "built_for": architectures(Path(device["path"])),
            "rate": rate,
            "at": time.strftime("%Y-%m-%d %H:%M"),
            **said,
        }
        rows.append(row)
        if log:
            log(said_of(row))
            for hot in row.get("hot", [])[:SAID]:
                log(f"    {hot['share']:4.0%} in {hot['function'][:60]} ({hot['in']})")
    return rows


def said_of(row: dict[str, Any]) -> str:
    """A row as one line for a person."""
    if row.get("error"):
        return f"{row['name'][:34]:34} {row['error']}"
    live = f", {row['live_mode_x']:.0f}x in live mode" if "live_mode_x" in row else ""
    return (
        f"{row['name'][:34]:34} {row['music_x']:6.0f}x real time, {row['quiet_x']:6.0f}x on silence "
        f"(was {row['quiet_plain_x']:.0f}x){live}; "
        f"opens in {row['open_s']:.2f} s, warms in {row['warm_s']:.2f} s"
    )


def file() -> Path:
    return runs.home() / "speed.json"


def load() -> dict[str, Any]:
    try:
        held = json.loads(file().read_text())
    except (OSError, ValueError):
        return {}
    return held if isinstance(held, dict) else {}


def keep(rows: Sequence[dict[str, Any]]) -> Path:
    """Write the rows down, over what was known of the same plug-ins."""
    held = load()
    held["machine"] = machine()
    held["plugins"] = {**held.get("plugins", {}), **{row["name"]: row for row in rows}}
    file().parent.mkdir(parents=True, exist_ok=True)
    tmp = file().with_name(f"speed.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(held, indent=1, sort_keys=True))
    tmp.replace(file())
    return file()


if __name__ == "__main__":
    asked = json.loads(sys.stdin.read())
    answer = one(asked["device"], Path(asked["blobs"]), int(asked["rate"]), bool(asked["profile"]))
    print("\n" + json.dumps({"speed": answer}), flush=True)
    os._exit(0)  # some plug-ins crash while a process that held them is taken down; the answer is out
