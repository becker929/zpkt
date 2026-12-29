"""How fast is Serum 2 with the patches of the songs, and what in a patch makes it slow? Used by night/72-*.sh.

    python song_serum.py            # every different patch, each in a process of its own
    python song_serum.py one FILE   # the patch in this file

It only reads the projects. It opens a copy of each patch in Serum, plays made-up notes into it without a sound, and
prints numbers: speeds, which parts are on, how many unison voices. It prints no name of a song, a track or a preset.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from serum_time import RATE, SERUM, Knobs, cpu
from serum_time import notes as made_up

from zpkt.daw.vst3 import Vst3

SECONDS, MOST = 12.0, 14
PARTS = ["A Enable", "B Enable", "C Enable", "Noise Enable", "Sub Enable", "Filter 1 On", "Filter 2 On"]
UNISON = ["A Unison", "B Unison", "C Unison"]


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


def patches() -> list[tuple[Path, int, int]]:
    """(file, on how many tracks, in how many songs) of each different patch, the most used first."""
    from zpkt.daw import runs

    where: dict[str, Path] = {}
    tracks: Counter[str] = Counter()
    songs: dict[str, set[str]] = {}
    held = 0
    for name in runs.projects():
        try:
            project = runs.find(name)
            for track in project.tracks:
                for d in inside(track["devices"]):
                    if "serum" not in str(d.get("path") or "").lower() or not d.get("on", True) or not d.get("state"):
                        continue
                    file = project.dir / "blobs" / str(d["state"])
                    mark = hashlib.sha256(file.read_bytes()).hexdigest()
                    where[mark] = file
                    tracks[mark] += 1
                    songs.setdefault(mark, set()).add(name)
                    held += 1
        except Exception as exc:  # one that cannot be read must not hide the others
            print(f"a song that could not be read: {type(exc).__name__}")
    print(f"{held} tracks have Serum 2 on, with {len(where)} different patches", flush=True)
    return [(where[m], n, len(songs[m])) for m, n in tracks.most_common()]


def speed_line() -> list[tuple[int, int, float, bool]]:
    """The notes of `zpkt daw speed`, which gave 7.5 to 12 times real time."""
    from zpkt.daw import speed

    out = []
    for pitch, at, length, loud in speed.line(SECONDS):
        begin, end = (round(b * 60 / speed.TEMPO * RATE) for b in (at, at + length))
        out += [(begin, int(pitch), loud, True), (end, int(pitch), 0.0, False)]
    return sorted(out, key=lambda n: (n[0], n[3]))


def pace(state: bytes, wanted: list[str], moves: list[tuple[str, float]] | None = None) -> str:
    fx = Vst3(SERUM, rate=RATE, block=512)
    if state:
        fx.set_state(state)
    knobs = Knobs(fx)
    fx.idle(1.0)
    fx.process(frames=RATE, changes=[(0, knobs.ids[n], v) for n, v in moves or [] if n in knobs.ids])
    said = []
    for what in wanted:
        played = speed_line() if what == "mixed" else made_up(what, SECONDS)
        used = []
        for _ in range(2):
            before = cpu()
            x = fx.process(frames=int(SECONDS * RATE), notes=played)
            used.append(cpu() - before)
        level = 20 * np.log10(max(float(np.abs(x).max()), 1e-9))
        said.append(f"{what} {SECONDS / min(used):.1f} ({level:.0f} dB)")
    return ", ".join(said)


def one(file: Path | None) -> None:
    state = file.read_bytes() if file else b""
    fx = Vst3(SERUM, rate=RATE, block=512)
    if state:
        fx.set_state(state)
    knobs = Knobs(fx)
    on = [n.replace(" Enable", "").replace(" On", "") for n in PARTS if n in knobs.ids and knobs.value(n) >= 0.5]
    print(f"  on: {', '.join(on)}; unison " + " ".join(knobs.said(n).strip() for n in UNISON if n in knobs.ids))
    print(f"  as it is: {pace(state, ['mixed', 'plain', 'chord'])}", flush=True)
    single = [(n, 0.0) for n in UNISON]
    print(f"  unison 1: {pace(state, ['mixed'], single)}", flush=True)
    filters = [("Filter 1 On", 0.0), ("Filter 2 On", 0.0)]
    print(f"  no filters: {pace(state, ['mixed'], filters)}", flush=True)
    if state:
        bare(state)


def bare(state: bytes) -> None:
    """The patch without its effects, by its own saved form."""
    from zpkt.ableton_live.serum2 import state as st

    blob = st.decode(state)
    kinds = {number: name for name, number in st.FX_TYPES.items()}
    found: list[str] = []
    racks = [k for k in blob.data if str(k).startswith("FXRack")]
    for key in racks:
        rack = blob.data[key]
        if not isinstance(rack, dict):
            continue
        for part, held in list(rack.items()):
            if isinstance(held, list) and held and all(isinstance(f, dict) for f in held):
                found += [kinds.get(f.get("type"), "?") for f in held]
                rack[part] = []
    print(f"  effects: {', '.join(found) or 'none found'} ({len(racks)} racks)")
    if found:
        print(f"  no effects: {pace(st.encode(blob), ['mixed'])}", flush=True)


def main() -> None:
    if sys.argv[1:2] == ["one"]:
        one(Path(sys.argv[2]) if len(sys.argv) > 2 else None)
        return
    began = time.perf_counter()
    rows: list[tuple[Path | None, str]] = [(None, "Serum's own first patch")]
    rows += [(f, f"patch {k + 1}, on {n} tracks in {s} songs") for k, (f, n, s) in enumerate(patches()[:MOST])]
    for file, title in rows:
        print(f"{title}, times real time by processor time, after {time.perf_counter() - began:.0f} s", flush=True)
        try:
            ran = subprocess.run(
                [sys.executable, __file__, "one", *([str(file)] if file else [])],
                capture_output=True, text=True, timeout=120,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            print("  no answer in 120 s")
            continue
        print("\n".join(line for line in ran.stdout.splitlines() if line.startswith("  ")))
        if ran.returncode:
            last = (ran.stderr.strip().splitlines() or ["?"])[-1]
            print(f"  ended with {ran.returncode}: {last.split(':')[0][:80]}")


if __name__ == "__main__":
    main()
