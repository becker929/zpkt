"""How well `zpkt daw say` understands edits in plain words: every ask of tests/daw/data/plain_asks.json, one by one.

    .venv/bin/python scripts/score_plain_edits.py                     # with the rig's edit_model
    .venv/bin/python scripts/score_plain_edits.py --model other.gguf --device none --out report.json
    .venv/bin/python scripts/score_plain_edits.py --raw answers.json  # score answers kept by --out again, no model

An ask is right when the project comes out as it should, or when it is turned down and should be. The two ways to be
wrong are told apart: "refused" costs another try, and "wrong edit" changes something that nobody asked for. The asks
stand on a made-up song without sound, so this needs the model and nothing else of the rig. The code was written with
`asks` in view and not with `unseen`, so the second table is the one to trust.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import edits, say
from zpkt.daw.model import MAIN_ID, Project, ProjectError, Track

ASKS = Path(__file__).resolve().parents[1] / "tests/daw/data/plain_asks.json"


def made_up(song: dict[str, Any], folder: Path) -> Project:
    """The song of the asks: its tracks with their faders, and a clip on each over the whole length."""
    project = Project.new(folder, "asks", song["tempo"])
    end = song["bars"] * 4.0

    def track(
        ident: int, name: str, kind: str, level: float = 0.0, pan: float = 0.0, sends: Sequence[float] = ()
    ) -> dict[str, Any]:
        clip: dict[str, Any] = {"name": name, "start": 0.0, "end": end}
        if kind == "midi":
            clip |= {"kind": kind, "loop_start": 0.0, "loop_end": end, "start_rel": 0.0, "loop_on": False, "notes": []}
        else:
            clip |= {"kind": "audio", "file": f"{name}.wav", "warped": False, "mode": 0, "from_s": 0.0, "plain": True,
                     "to_s": end * 60 / song["tempo"], "gain": 1.0, "pitch": 0.0, "fade_in": 0.0, "fade_out": 0.0,
                     "loop": False}  # fmt: skip
        return {
            "id": ident, "name": name, "kind": kind, "group": -1, "out": "main", "volume": 10 ** (level / 20),
            "pan": pan, "on": True, "xml": "", "flags": [],
            "sends": [] if kind in ("main", "return") else [10 ** (db / 20) for db in sends]
            + [0.0] * (len(song["returns"]) - len(sends)),
            "clips": [clip] if kind in ("audio", "midi") else [],
            "devices": [{"index": 0, "kind": "vst3", "name": "Synth", "tag": "PluginDevice", "on": True, "xml": "",
                         "automated": False, "role": "instrument"}] if kind == "midi" else [],
        }  # fmt: skip

    rows = [track(i, *row) for i, row in enumerate(song["tracks"], 1)]
    rows += [track(100 + i, name, "return") for i, name in enumerate(song["returns"])]
    project.data["tracks"] = [*rows, track(MAIN_ID, "Main", "main")]
    return project


def plainly(points: list[list[Any]]) -> list[list[Any]]:
    """An envelope without the points that change nothing: one that stands as high as both its neighbours."""
    out: list[list[Any]] = []
    for k, (beat, value) in enumerate(points):
        sides = [points[i][1] for i in (k - 1, k + 1) if 0 <= i < len(points)]
        if k == 0 or not all(alike(value, side) for side in sides):
            out.append([0.0 if k == 0 else beat, value])
    return out


def heard_as(project: Project, lines: list[str]) -> list[Track]:
    """The project's tracks with these edits, each envelope in its shortest form."""
    tracks = edits.apply(project, lines).tracks
    for track in tracks:
        for moves in (track.get("moves"), track.get("send_moves")):
            for what, points in (moves or {}).items():
                (moves or {})[what] = plainly(points)
    return tracks


def alike(one: Any, other: Any) -> bool:
    """The same project, up to the last bit of a sum."""
    if isinstance(one, dict) and isinstance(other, dict):
        skip = {"drawn", "name", "xml", "print"}
        return all(k in skip or alike(one.get(k), other.get(k)) for k in {*one, *other})
    if isinstance(one, list) and isinstance(other, list):
        return len(one) == len(other) and all(map(alike, one, other))
    if isinstance(one, float | int) and isinstance(other, float | int):
        return math.isclose(one, other, rel_tol=2e-3, abs_tol=1e-3)
    return bool(one == other)


def judged(project: Project, ask: dict[str, Any], model: say.Model, first: str) -> dict[str, Any]:
    """One ask: what came out, and whether that is right."""
    want, row = ask["want"], dict(ask)
    try:
        row["got"] = say.understood(project, ask["say"], model, first)
    except say.CannotYet as no:
        row |= {"got": "cannot", "said": str(no)}
    except ProjectError as no:
        row |= {"got": "ask", "said": str(no)}
    if isinstance(row["got"], str):
        row["verdict"] = "right" if isinstance(want, str) else "refused"
    elif isinstance(want, str):
        row["verdict"] = "wrong edit"
    else:
        same = alike(heard_as(project, row["got"]), heard_as(project, want))
        row["verdict"] = "right" if same else "wrong edit"
    return row


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--asks", type=Path, default=ASKS)
    p.add_argument("--model")
    p.add_argument("--device", default="")
    p.add_argument("--limit", type=int, help="only the first asks of each set, to time the model")
    p.add_argument("--out", type=Path, help="keep every answer here, as JSON")
    p.add_argument("--raw", type=Path, help="take the model's answers from such a file")
    args = p.parse_args()
    rig, given = config.rig(), json.loads(args.asks.read_text())
    kept = {row["say"]: row.get("raw", "") for row in json.loads(args.raw.read_text())} if args.raw else None
    real = None if kept is not None else say.local(args.model or rig.edit_model, rig.edit_model_runner, args.device)
    rows, took = [], []
    with tempfile.TemporaryDirectory() as folder:
        project = made_up(given["song"], Path(folder) / "asks")
        for ask in [{**ask, "set": name} for name in ("asks", "unseen") for ask in given.get(name, [])[: args.limit]]:
            raw = [""]

            def model(text: str, form: dict[str, Any], ask: dict[str, Any] = ask, raw: list[str] = raw) -> str:
                began = time.perf_counter()
                raw[0] = kept[ask["say"]] if kept is not None else real(text, form) if real else ""
                took.append(time.perf_counter() - began)
                return raw[0]

            row = {**judged(project, ask, model, rig.edit_model_prompt), "raw": raw[0]}
            rows.append(row)
            if row["verdict"] != "right":
                print(f"{row['verdict']:10}  {row['say']}\n            {row.get('said') or row['got']}")
                if raw[0]:
                    print(f"            the model: {raw[0]}")
    for name in dict.fromkeys(row["set"] for row in rows):
        here = [row for row in rows if row["set"] == name]
        print(f"\n{name:18}{'right':>7}{'refused':>9}{'wrong edit':>12}{'of':>5}")
        for kind in [*dict.fromkeys(row["about"] for row in here), None]:
            some = [row for row in here if kind in (None, row["about"])]
            n = Counter(row["verdict"] for row in some)
            print(f"{kind or 'all':18}{n['right']:7}{n['refused']:9}{n['wrong edit']:12}{len(some):5}")
    if real and took:
        quick = sorted(took)
        load = os.getloadavg()[0]
        print(f"\nthe model's answer: {statistics.median(took):.2f} s in the middle, {quick[int(len(quick) * 0.95)]:.2f} s "
              f"at worst but 5%; load {load:.1f}")  # fmt: skip
        if sys.platform == "darwin":
            print(subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout)
    if args.out:
        args.out.write_text(json.dumps(rows, indent=1))
        print(f"every answer: {args.out}")


if __name__ == "__main__":
    main()
