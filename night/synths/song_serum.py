"""How fast is Serum 2 with the patches of the songs, and what in a patch makes it slow? Used by night/72-*.sh.

    python song_serum.py            # every different patch
    python song_serum.py one        # one run, asked for on the standard input: used by the first

It only reads the projects. It opens a copy of each patch the way a render does (zpkt.daw.host), in a process of its own
for each run, plays made-up notes into it without a sound, and prints numbers: speeds, which parts are on, how many
unison voices, which kinds of effects. It prints no name of a song, a track or a preset.
"""

from __future__ import annotations

import base64
import faulthandler
import hashlib
import json
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from serum_time import RATE, SERUM, Knobs, cpu

SECONDS, TEMPO, MOST = 6.0, 160.0, 14
SLOW, LATE = (
    100.0,
    780.0,
)  # times real time from which on it is not worth a closer look; seconds after which none is begun
UNISON = ["A Unison", "B Unison", "C Unison"]
WANTED = [*UNISON, "Filter 1 On", "Filter 2 On", "Env 1 Release"]
TOLD = re.compile(r"enable|unison|type|qual|oversamp|poly|voice", re.I)


def notes(what: str) -> list[list[float]]:
    """[pitch, beat, length in beats, velocity]. "mixed" is the line of `zpkt daw speed`."""
    from zpkt.daw import speed

    beats = SECONDS * TEMPO / 60
    if what == "none":  # after "mixed": its tails, and then what the effects cost by themselves
        return []
    if what == "held":
        return [[48.0, 0.0, beats, 100.0]]
    if what == "chord":
        return [[pitch, 0.0, beats, 100.0] for pitch in (48.0, 55.0, 60.0, 63.0)]
    return speed.line(SECONDS)


def one() -> None:
    from zpkt.daw import host

    faulthandler.enable()
    task = json.loads(sys.stdin.read())
    if task.get("ids"):
        from zpkt.daw.vst3 import Vst3

        knobs = Knobs(Vst3(SERUM, rate=RATE, block=512))
        aims = {n: knobs.aim(n, v) for n, v in (task.get("aims") or {}).items() if n in knobs.ids}
        names = [*WANTED, *(task.get("names") or [])]
        print("\n" + json.dumps({"ids": {n: knobs.ids[n] for n in names if n in knobs.ids}, "aims": aims}), flush=True)
        return
    device, state = task["device"], base64.b64decode(task["state"])
    kind: Any = host.HostedVst2 if device["kind"] == "vst2" else host.HostedVst3
    fx = kind(device, state, RATE)
    host.settle([fx])
    if task["moves"]:
        fx.fx.process(frames=RATE // 2, changes=[(0, i, v) for i, v in task["moves"]])
    for what in task["notes"]:
        used, took, level = [], [], 0.0
        for _ in range(2):
            began, before = time.perf_counter(), cpu()
            x = fx.run(None, frames=int(SECONDS * RATE), tempo=TEMPO, start_beat=0.0, notes=notes(what))
            used.append(cpu() - before)
            took.append(time.perf_counter() - began)
            level = 20 * float(np.log10(max(float(np.abs(x).max()), 1e-9)))
        row = {"what": what, "cpu": SECONDS / min(used), "clock": SECONDS / min(took), "peak": level}
        print("\n" + json.dumps(row), flush=True)


def ask(task: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """The rows of one run, and how it ended if not well: only names of functions, no text of a song."""
    try:
        ran = subprocess.run(
            [sys.executable, __file__, "one"], input=json.dumps(task), capture_output=True, text=True, timeout=60
        )
    except subprocess.TimeoutExpired:
        return [], "no answer in 60 s"
    rows = [json.loads(r) for r in ran.stdout.splitlines() if r.startswith(('{"what"', '{"ids"'))]
    if not ran.returncode:
        return rows, ""
    last = (ran.stderr.strip().splitlines() or ["?"])[-1].split(":")[0][:60]
    at = re.findall(r"line (\d+) in (\w+)", ran.stderr)[:5]
    return rows, f"ended with {ran.returncode} in {', '.join(f'{f} {n}' for n, f in at) or last}"


def inside(devices: list[Any]) -> list[Any]:
    from zpkt.daw import drumrack

    out = []
    for d in devices:
        out.append(d)
        for chain in d.get("parallel") or []:
            out += inside(chain)
        if d.get("rack"):
            out += inside(list(drumrack.devices(d["rack"])))
    return out


def patches() -> list[tuple[Any, bytes, int]]:
    """(device, its state, on how many tracks) of each different patch, the most used first."""
    from zpkt.daw import runs

    held: dict[str, tuple[Any, bytes]] = {}
    tracks: Counter[str] = Counter()
    sorts: Counter[str] = Counter()
    for name in runs.projects():
        try:
            project = runs.find(name)
            for track in project.tracks:
                for d in inside(track["devices"]):
                    if "serum" not in str(d.get("path") or "").lower() or not d.get("on", True) or not d.get("state"):
                        continue
                    state = (project.dir / "blobs" / str(d["state"])).read_bytes()
                    mark = hashlib.sha256(state).hexdigest()
                    few = ("kind", "name", "path", "state_kind", "program", "pdc_rate")
                    held[mark] = ({k: d[k] for k in few if k in d}, state)
                    tracks[mark] += 1
                    form = "Serum 2's own form" if state.startswith(b"XferJson") else "another form"
                    sorts[f"{Path(d['path']).name} as {d['kind']}, state in {form}"] += 1
        except Exception as exc:  # one that cannot be read must not hide the others
            print(f"a song that could not be read: {type(exc).__name__}")
    print("tracks: " + "; ".join(f"{n} with {what}" for what, n in sorts.most_common()), flush=True)
    return [(*held[m], n) for m, n in tracks.most_common()]


def looks(data: dict[str, Any]) -> None:
    """Numbers of the patch that may matter for its speed. What is not named is as in Serum's first patch."""
    for key in sorted(data, key=str):
        part = data[key]
        if not isinstance(part, dict) or not re.match(r"(Osc|VoiceFilter|Global|Voice)", str(key)):
            continue
        said = []
        for name, value in part.items():
            if isinstance(value, dict) and name != "plainParams":
                said.append(str(name))
            inner = value if name == "plainParams" else value.get("plainParams") if isinstance(value, dict) else None
            for knob, number in inner.items() if isinstance(inner, dict) else ():
                if TOLD.search(str(knob)) and isinstance(number, (int, float)):
                    said.append(f"{str(knob).removeprefix('kParam')} {number:g}")
        if said:
            print(f"  {key}: {', '.join(said)[:220]}")


def effects(data: dict[str, Any]) -> list[tuple[list[Any], int]]:
    """Each effect of the patch, as the list that it is in and its place there."""
    found = []
    for key, rack in data.items():
        if str(key).startswith("FXRack") and isinstance(rack, dict):
            for held in rack.values():
                if isinstance(held, list):
                    found += [(held, k) for k, f in enumerate(held) if isinstance(f, dict) and "type" in f]
    return found


def variants(state: bytes) -> list[tuple[str, bytes]]:
    """The patch without some of it, by its own saved form."""
    from zpkt.ableton_live.serum2 import state as st

    kinds = {number: name for name, number in st.FX_TYPES.items()}
    looks(st.decode(state).data)
    there = [kinds.get(held[k].get("type"), "?") for held, k in effects(st.decode(state).data)]
    print(f"  effects: {', '.join(there) or 'none'}")
    out = []
    for gone in [None, *dict.fromkeys(there)][: 7 if len(set(there)) > 1 else 1] if there else []:
        blob = st.decode(state)
        for held, k in reversed(effects(blob.data)):
            if gone in (None, kinds.get(held[k].get("type"), "?")):
                del held[k]
        out.append((f"without {gone or 'all effects'}", st.encode(blob)))
    blob = st.decode(state)
    slots = [k for k in blob.data if str(k).startswith("ModSlot")]
    for k in slots:
        del blob.data[k]
    if slots:
        out.append((f"without its {len(slots)} modulations", st.encode(blob)))
    return out


def main() -> None:
    if sys.argv[1:2] == ["one"]:
        one()
        return
    began = time.perf_counter()
    rows, wrong = ask({"ids": True})
    ids = rows[0]["ids"] if rows else {}
    print(f"Serum's knobs: {len(ids)} of {len(WANTED)} found {wrong}")
    print("times real time, by processor time (by the clock)")
    for k, (device, state, n) in enumerate(patches()[:MOST]):
        print(f"patch {k + 1}, on {n} tracks, after {time.perf_counter() - began:.0f} s", flush=True)

        def pace(
            title: str, state: bytes, wanted: list[str], moves: list[tuple[int, float]], device: Any = device
        ) -> float:
            task = {"device": device, "state": base64.b64encode(state).decode(), "notes": wanted, "moves": moves}
            rows, wrong = ask(task)
            said = [f"{r['what']} {r['cpu']:.1f} ({r['clock']:.1f}, {r['peak']:.0f} dB)" for r in rows]
            print(f"  {title}: {'; '.join([*said, wrong] if wrong else said)}", flush=True)
            return float(rows[0]["cpu"]) if rows else 0.0

        fast = pace("as it is", state, ["mixed", "chord", "held"], [])
        if not fast or fast >= SLOW or time.perf_counter() - began > LATE:
            continue
        turned = {
            "unison 1": [n for n in UNISON if n in ids],
            "no filters": [n for n in ("Filter 1 On", "Filter 2 On") if n in ids],
            "shortest release": [n for n in ("Env 1 Release",) if n in ids],
        }
        if device["kind"] == "vst3":
            for title, names in turned.items():
                pace(title, state, ["mixed"], [(ids[n], 0.0) for n in names])
        try:
            for title, other in variants(state):
                pace(title, other, ["mixed"], [])
        except Exception as exc:
            print(f"  its saved form could not be read: {type(exc).__name__}")


if __name__ == "__main__":
    main()
