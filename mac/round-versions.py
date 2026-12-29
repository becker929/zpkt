"""The versions of a listening round as versions of a `zpkt daw` song. Live stays closed.

    .venv/bin/python mac/round-versions.py SONG ROUND "Round 17" A B D --edit "Premaster/Limiter.on=false" [--save]

A round keeps the Live set of each of its versions. Each set is read into a folder in /tmp, with the song's own stand-ins.
Its bars are rendered there and held against what the round played. With --save each becomes a version of the song
(`zpkt daw versions`). The song itself is never written: not project.json, not its cache, not its renders.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from zpkt.daw import edits, importer, runs, substitute, versions
from zpkt.daw.model import Project, sha

WORK = Path("/tmp/zpkt-round-versions")
BANDS = (30, 60, 120, 250, 500, 1000, 2000, 4000, 8000, 16000)

ask = argparse.ArgumentParser()
ask.add_argument("song")
ask.add_argument("round")
ask.add_argument("name")
ask.add_argument("keys", nargs="+")
ask.add_argument("--edit", action="append", default=[], help="an edit that every version gets")
ask.add_argument("--save", action="store_true")
asked = ask.parse_args()

song = runs.find(asked.song)
before = sha((song.dir / "project.json").read_bytes())
als = Path(song.data["source"]["als"])
here = next(up for up in als.parents if (up / "steps").is_dir())
folder = next(iter(sorted(here.glob(f"steps/*/rounds/{asked.round}"))))
first, last = json.loads((folder / "round.json").read_text())["bars"]
start, end = 4 * (first - 1), 4 * last
rows = substitute.table(song)
fitted = {(t["name"], d["index"]): d for t in song.tracks for d in t["devices"]}
shutil.rmtree(WORK, ignore_errors=True)
(WORK / "data").mkdir(parents=True)
os.environ["ZPKT_DATA_DIR"] = str(WORK / "data")  # for the renders only: nothing of theirs is written down


def db(x: np.ndarray) -> float:
    return float(10 * np.log10(np.mean(np.square(x)) + 1e-12))


def bands(x: np.ndarray, rate: int) -> np.ndarray:
    power = np.abs(np.fft.rfft(x)) ** 2
    hz = np.fft.rfftfreq(len(x), 1 / rate)
    return np.array(
        [10 * np.log10(power[(hz >= a) & (hz < b)].sum() + 1e-12) for a, b in zip(BANDS, BANDS[1:], strict=False)]
    )


def made(key: str) -> Project:
    """The version as a project in a folder of its own, which shares the song's blobs and versions."""
    at = WORK / key
    at.mkdir()
    for shared in ("blobs", "versions"):
        (song.dir / shared).mkdir(exist_ok=True)
        (at / shared).symlink_to(song.dir / shared)
    if (song.dir / substitute.FILE).is_file():
        shutil.copy2(song.dir / substitute.FILE, at)
    project = importer.from_als(folder / key / "set.als", at, song.data["name"])
    if song.data.get("late"):
        project.data["late"] = song.data["late"]
    edits.keep(project, asked.edit)
    for t in project.tracks:  # a stand-in is fitted to a device as it was set in the song
        for d in t["devices"]:
            was = fitted.get((t["name"], d["index"]))
            row = next((r for r in rows if r["track"] == t["name"] and r["index"] == d["index"]), None)
            if row and d["on"] and (was is None or was.get("print") != d.get("print")):
                print(f"   {t['name']}/{d['name']}: the stand-in was fitted to other settings")
    return project


def against(render: Path, played: Path) -> None:
    x, rate = sf.read(render, always_2d=True)
    y, other = sf.read(played, always_2d=True)
    if rate != other:
        sys.exit(f"{rate} Hz against {other} Hz")
    a, b = x.mean(1), y.mean(1)
    n = min(len(a), len(b))
    size = 2 * n
    cross = np.fft.irfft(np.fft.rfft(b[:n], size) * np.conj(np.fft.rfft(a[:n], size)))
    reach = rate // 10
    lag = int(np.argmax(np.concatenate([cross[-reach:], cross[: reach + 1]]))) - reach  # the round's is so much later
    a, b = (a[: n - lag], b[lag:n]) if lag >= 0 else (a[-lag:n], b[: n + lag])
    off = bands(a, rate) - bands(b, rate)
    print(
        f"   level {db(a):.2f} dB, the round's {db(b):.2f}; peak {20 * np.log10(np.abs(x).max()):.1f}, "
        f"{20 * np.log10(np.abs(y).max()):.1f}; {lag} samples apart; the difference {db(a - b) - db(b):.1f} dB"
    )
    print("   off by band " + "  ".join(f"{hz}:{d:+.1f}" for hz, d in zip(BANDS, off, strict=False)))


for key in asked.keys:
    print(f"== {key}", flush=True)
    project = made(key)
    began, out = time.time(), WORK / f"{key}.wav"
    line = [".venv/bin/zpkt", "daw", "render", str(project.dir), "--start", str(start), "--end", str(end)]
    ran = subprocess.run([*line, "--cold", "--on-its-own", "--to", str(out)], capture_output=True, text=True)
    if ran.returncode or not out.is_file():
        print("   no sound:", *(ran.stdout + ran.stderr).strip().splitlines()[-12:], sep="\n   ", flush=True)
        continue
    print(f"   rendered in {time.time() - began:.1f} s")
    against(out, folder / key / "mix.wav")
    if asked.save:
        row = versions.save(project, f"{asked.name} {key}")
        print(f"   {'saved' if row['new'] else 'was there already'}: version {versions.label(row)}", flush=True)

shutil.rmtree(WORK)
same = sha((song.dir / "project.json").read_bytes()) == before
print("the song is as it was" if same else "THE SONG CHANGED while this ran")
