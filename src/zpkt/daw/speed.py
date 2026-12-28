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
- `edits`: a song of `SONG_S` in seconds, in one piece (`whole`), and by a plug-in that is kept open between renders
  (zpkt.daw.kept): the first time, after a change of the whole input (`all`) and after one of two seconds (`edit`).
  `edit2` is the edit earlier in the song. `apart_db` is how far each is from a render in one piece (below -90: the same), `how` what was done, and `forks`
  why it could not be copied, if it could not.
- `forgets`: an instrument, after one note was changed: how many seconds until it sounds as before (`forgets`).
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
SONG_S = 60.0
SAME_DB = -90.0  # zpkt.daw.validate.EXACT_DB
SURE_S = 4.0  # two takes that are the same for less than this at the end may be so by luck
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


def one(device: Device, blobs: Path, rate: int, book: Path, profile: bool = True) -> dict[str, Any]:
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
    try:
        answer["edits"] = edits(device, blobs, rate, answer["instrument"], book)
    except (host.HostError, OSError) as exc:
        answer["edits"] = {"error": str(exc)}
    if answer["instrument"]:
        answer["forgets"] = forgets(device, blobs, rate)
    if device["kind"] == "vst2":
        with host.open_device(device, blobs, rate) as fx:
            assert isinstance(fx, host.HostedVst2)
            fx.fx.offline = False
            answer["live_mode_x"] = _times(MUSIC_S, lambda: play(fx))
    return answer


def apart_db(one: np.ndarray, other: np.ndarray) -> float:
    """The level of the difference of two takes against the first."""
    level = float(np.sqrt(np.mean(np.square(one, dtype=np.float64))))
    left = float(np.sqrt(np.mean(np.square(one - other, dtype=np.float64))))
    return round(20 * float(np.log10(max(left, 1e-15) / max(level, 1e-15))), 1)


def shifted_db(one: np.ndarray, other: np.ndarray, rate: int) -> tuple[int, float]:
    """The shift, in samples, at which two takes are most alike, and how far apart they are then: a delay that one
    of them took out and the other did not."""
    a, b = one[0, : 8 * rate].astype(np.float64), other[0, : 8 * rate].astype(np.float64)
    size = 2 * len(a)
    alike = np.fft.irfft(np.fft.rfft(a, size).conj() * np.fft.rfft(b, size), size)
    shift = int(np.argmax(alike))
    shift -= size if shift > size // 2 else 0
    first, second = (one[:, : -shift or None], other[:, shift:]) if shift >= 0 else (one[:, -shift:], other[:, :shift])
    return shift, apart_db(first, second)


def one_note(notes: Sequence[Sequence[float]], beat: float) -> dict[str, list[list[float]]]:
    """The notes with the first one from `beat` on changed, in each way a note can be."""
    k = next(k for k, note in enumerate(notes) if note[1] >= beat)
    pitch, start, length, vel = notes[k]
    ways: dict[str, list[list[float]]] = {
        "softer": [[pitch, start, length, vel * 0.6]],
        "higher": [[pitch + 1, start, length, vel]],
        "shorter": [[pitch, start, length / 2, vel]],
        "later": [[pitch, start + 0.05, length, vel]],
        "gone": [],
        "one more": [[pitch, start, length, vel], [pitch + 12, start + 0.05, length, vel]],
    }
    return {way: [list(n) for n in (*notes[:k], *new, *notes[k + 1 :])] for way, new in ways.items()}


def after(one: np.ndarray, other: np.ndarray, rate: int) -> float | None:
    """From how many seconds on two takes are the same to the end, and that for a while (None: never again, 0: all
    along)."""
    size = rate // 2
    count = one.shape[1] // size
    pieces = [(take[:, : count * size].reshape(2, count, size)) for take in (one, one - other)]
    level, left = (np.sqrt(np.mean(np.square(p, dtype=np.float64), axis=(0, 2))) for p in pieces)
    apart = np.flatnonzero(left > np.maximum(level, 1e-5) * 10 ** (SAME_DB / 20))
    if not len(apart):
        return 0.0
    till = float((apart[-1] + 1) * size / rate)
    return None if one.shape[1] / rate - till < SURE_S else till


def forgets(device: Device, blobs: Path, rate: int) -> dict[str, float | None]:
    """Whether an instrument sounds as before some time after one note was changed: how many seconds after it, for
    each way to change a note, or None where the song is another one from there to its end. Whole renders, so this is
    the plug-in's own doing. Where it is None no render of an edit can stop before the song's end."""
    frames, notes, at = int(SONG_S * rate), line(SONG_S), SONG_S / 3
    takes = {}
    for way, played in {"": notes, **one_note(notes, at * TEMPO / 60.0)}.items():
        with host.open_device(device, blobs, rate) as fx:
            takes[way] = fx.run(None, frames=frames, tempo=TEMPO, start_beat=0.0, notes=played)
    same = {way: after(takes[""], take, rate) for way, take in takes.items() if way}
    return {way: None if till is None else round(max(0.0, till - at), 1) for way, till in same.items()}


def edits(device: Device, blobs: Path, rate: int, instrument: bool, book: Path) -> dict[str, Any]:
    """The plug-in kept open (zpkt.daw.kept) against one opened for each render, over a song and edits of it. Two of
    those are compared as well (`repeat_db`): a plug-in that never sounds the same twice cannot be judged by them. One
    that can, and does not sound the same kept open, is noted: from then on it is never cut or joined, and it is
    timed once more like that."""
    from zpkt.daw import kept

    frames, at = int(SONG_S * rate), int(0.6 * SONG_S)
    song, notes = probe(rate, SONG_S), line(SONG_S)
    softer, fewer = song * np.float32(0.5), [[pitch, start, length, vel * 0.6] for pitch, start, length, vel in notes]
    takes = {"first": (song, notes), "all": (softer, fewer)}
    for name, second in (("edit", at), ("edit2", at // 3)):  # the second on top of the first
        touched, beat = takes[list(takes)[-1]][0].copy(), second * TEMPO / 60.0
        touched[:, second * rate : (second + 2) * rate] *= 0.5
        takes[name] = (touched, [n for n in takes[list(takes)[-1]][1] if not beat <= n[1] < beat + 2 * TEMPO / 60.0])

    def play(fx: host.Hosted, name: str) -> np.ndarray:
        sound, played = takes[name]
        return fx.run(
            None if instrument else sound, frames=frames, tempo=TEMPO, start_beat=0.0,
            notes=played if instrument else (),
        )  # fmt: skip

    right, whole = {}, 0.0
    for name in ["again", *takes]:
        with host.open_device(device, blobs, rate) as fresh:
            began = time.perf_counter()
            delays = [fresh.delay]
            right[name] = play(fresh, name.replace("again", "first"))
            if isinstance(fresh, host.HostedVst3):
                delays.append(fresh.fx.latency)
            whole = time.perf_counter() - began
    repeats = apart_db(right["first"], right["again"])

    def tried() -> dict[str, Any]:
        found: dict[str, Any] = {
            "whole": round(whole, 3),
            "repeat_db": repeats,
            "delays": delays,
            "apart_db": {},
            "how": {},
        }
        fx = kept.KeptPlugin(device, blobs, rate, max(1, (os.cpu_count() or 2) - 2), book)
        try:
            for name in takes:
                made = play(fx, name)
                found["apart_db"][name] = apart_db(right[name], made)
                if name == "first" and found["apart_db"][name] >= SAME_DB:
                    found["shift"], found["shifted_db"] = shifted_db(right[name], made, rate)
                    found["delays"] = [*delays, fx.delay]
                last = fx.last
                found[name] = last["seconds"]
                found["how"][name] = f"{last['how']}, {(last['to'] - last['from']) / rate:.0f} s, {last['stretches']}"
                found["how"][name] += f", met {last['met_s']} s, {last.get('kept_to_it')}" if "met_s" in last else ""
                if last.get("forks"):
                    found["forks"] = last["forks"]
        finally:
            fx.close()
        return found

    found = tried()
    worst = max(found["apart_db"].values())
    if repeats < SAME_DB <= worst:
        kept.note(book, kept.known_as(device), proofs=-1)
        found = {**tried(), "joined_db": worst}
    return found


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
        said = _apart({"device": device, "blobs": str(blobs), "rate": rate, "profile": profile, "book": str(book())})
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
    return rows


def said_of(row: dict[str, Any]) -> str:
    """A row as lines for a person: how fast it renders, how long an edit takes, and the rest."""
    if row.get("error"):
        return f"{row['name']}: {row['error']}"
    live = f"; told it plays live {row['live_mode_x']:.0f}x" if "live_mode_x" in row else ""
    lines = [
        f"{row['name']}: {row['music_x']:.0f}x real time, on silence {row['quiet_x']:.0f}x "
        f"(was {row['quiet_plain_x']:.0f}x)",
        f"opens in {row['open_s']:.2f} s, warms in {row['warm_s']:.2f} s{live}",
    ]
    done = row.get("edits", {})
    if "edit" in done:
        lines.append(
            f"{SONG_S:.0f} s of song: {done['whole']:.2f} s in one piece; kept open {done['first']:.2f} s, "
            f"{done['all']:.2f} s when all of it changed, {done['edit']:.2f} s when 2 s did "
            f"({max(done['apart_db'].values()):.0f} dB apart)"
        )
    if row.get("forgets"):
        each = (f"{way} {'never' if s is None else f'{s:g} s'}" for way, s in row["forgets"].items())
        lines.append(f"sounds as before after one note was changed: {', '.join(each)}")
    if done.get("error") or done.get("forks"):
        lines.append(f"kept open: {done.get('error') or done['forks']}")
    lines += [f"{h['share']:4.0%} in {h['function'][:60]} ({h['in']})" for h in (row.get("hot") or [])[:SAID]]
    return "\n    ".join(lines)


def book() -> Path:
    """Where zpkt.daw.kept notes what it learned of each plug-in."""
    return runs.home() / "plugins.json"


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
    answer = one(asked["device"], Path(asked["blobs"]), int(asked["rate"]), Path(asked["book"]), bool(asked["profile"]))
    print("\n" + json.dumps({"speed": answer}), flush=True)
    os._exit(0)  # some plug-ins crash while a process that held them is taken down; the answer is out
