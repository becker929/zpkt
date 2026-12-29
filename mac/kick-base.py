"""A version of a `zpkt daw` song, made from another version and the kick of a listening round. Live stays closed.

    .venv/bin/python mac/kick-base.py SONG "Dec 29" STEP ROUND KEY "kick10-" "kick, round 16" [--save]

The round kept the Live set of its version KEY. That set is read into a folder in /tmp. What it says of the faders, of which
tracks and devices are on, and of the sound files called PREFIX..., is put on top of the version of the song, as edits.
Then the bars of the round are rendered with the program `zpkt`, and held against what the round played.
With --save it becomes a version of the song. The song that is open is never written: not its project.json, not its cache,
not its renders. Only edits, levels and names of zpkt's own are printed.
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
from zpkt.daw.model import PROJECT, Project, ProjectError, sha

WORK = Path("/tmp/zpkt-kick-base")
BANDS = (30, 60, 120, 250, 500, 1000, 2000, 4000, 8000, 16000)

ask = argparse.ArgumentParser()
for name in ("song", "version", "step", "round", "key", "prefix", "name"):
    ask.add_argument(name)
ask.add_argument("--zpkt", default="zpkt", help="the program that renders")
ask.add_argument("--save", action="store_true")
asked = ask.parse_args()

song = runs.find(asked.song)
before = sha((song.dir / PROJECT).read_bytes())
als = Path(song.data["source"]["als"])
here = next(up for up in als.parents if (up / "steps").is_dir())
folder = here / "steps" / asked.step / "rounds" / asked.round
if not (folder / asked.key / "set.als").is_file():
    sys.exit("that step has no such round, or the round kept no set")
first, last = json.loads((folder / "round.json").read_text())["bars"]
start, end = 4 * (first - 1), 4 * last
shutil.rmtree(WORK, ignore_errors=True)


def shared(name: str) -> Path:
    """A folder for a project of its own, which shares the song's blobs and versions."""
    at = WORK / name
    at.mkdir(parents=True)
    for part in ("blobs", "versions"):
        (at / part).symlink_to(song.dir / part)
    return at


def db(x: np.ndarray) -> float:
    return float(10 * np.log10(np.mean(np.square(x)) + 1e-12))


def bands(x: np.ndarray, rate: int) -> np.ndarray:
    power, hz = np.abs(np.fft.rfft(x)) ** 2, np.fft.rfftfreq(len(x), 1 / rate)
    return np.array(
        [10 * np.log10(power[(hz >= a) & (hz < b)].sum() + 1e-12) for a, b in zip(BANDS, BANDS[1:], strict=False)]
    )


def against(render: Path, played: Path) -> None:
    x, rate = sf.read(render, always_2d=True)
    y, other = sf.read(played, always_2d=True)
    if rate != other:
        print(f"   {rate} Hz against {other} Hz: not compared")
        return
    a, b = x.mean(1), y.mean(1)
    n = min(len(a), len(b))
    cross = np.fft.irfft(np.fft.rfft(b[:n], 2 * n) * np.conj(np.fft.rfft(a[:n], 2 * n)))
    reach = rate // 10
    lag = int(np.argmax(np.concatenate([cross[-reach:], cross[: reach + 1]]))) - reach  # the round's is so much later
    a, b = (a[: n - lag], b[lag:n]) if lag >= 0 else (a[-lag:n], b[: n + lag])
    print(
        f"   level {db(a):.2f} dB, the round's {db(b):.2f}; peak {20 * np.log10(np.abs(x).max()):.1f}, "
        f"{20 * np.log10(np.abs(y).max()):.1f}; {lag} samples apart; the difference {db(a - b) - db(b):.1f} dB"
    )
    off = bands(a, rate) - bands(b, rate)
    print("   off by band " + "  ".join(f"{hz}:{d:+.1f}" for hz, d in zip(BANDS, off, strict=False)))


# 1. the version, as a project of its own
_row, held, table, notes = versions.taken(song, asked.version)
at = shared("base")
(at / PROJECT).write_text(json.dumps(held.data, indent=1))
if table:
    (at / substitute.FILE).write_text(json.dumps(table, indent=1))
base = Project(at, held.data)
print(f"the version has {len(base.data.get('edits', []))} edits; {len(notes)} of its files changed since")

# 2. what the round's set says otherwise
theirs = importer.from_als(folder / asked.key / "set.als", shared("round"), song.data["name"])
lines, rest = [], []
for mine, its in zip(base.data["tracks"], theirs.data["tracks"], strict=False):
    if mine["id"] != its["id"] or mine["name"] != its["name"]:
        sys.exit("the set's tracks are not the version's, so nothing is made")
    name = mine["name"]
    if mine["on"] != its["on"]:
        lines.append(f"{name}.on={'true' if its['on'] else 'false'}")
    if abs(mine["volume"] - its["volume"]) > 1e-4:
        lines.append(f"{name}.volume={its['volume']:.6g}")
    of_kick = [c for c in its["clips"] if c["kind"] == "audio" and Path(c["file"]).name.startswith(asked.prefix)]
    for c in of_kick:
        if not Path(c["file"]).is_file():
            sys.exit(f"a layer of the kick is gone: {Path(c['file']).name}")
        lines.append(f"{name}: audio {c['start']:g} {c['file']} length={c['end'] - c['start']:g} gain={c['gain']:.6g}")
        if c["pitch"] or c["warped"] or c["from_s"]:
            rest.append(f"{name}: the round's clip is warped, pitched or starts inside its file")
    if not of_kick and len(mine["clips"]) != len(its["clips"]):
        rest.append(f"{name}: {len(mine['clips'])} clips, the round has {len(its['clips'])}")
    for a, b in zip(mine["devices"], its["devices"], strict=False):
        if a["tag"] != b["tag"]:
            rest.append(f"{name}: a {a['tag']} where the round has a {b['tag']}")
        elif a["on"] != b["on"]:
            lines.append(f"{name}/{a['name']}.on={'true' if b['on'] else 'false'}")
        elif a.get("print") != b.get("print"):
            rest.append(f"{name}/{a['name']}: set otherwise")
print("the edits:", *(line.replace(str(Path.home()), "~") for line in lines), sep="\n   ")
print("not taken over:", *(rest or ["nothing"]), sep="\n   ")
edits.keep(base, lines)
print("heard:", ", ".join(t["name"] for t in base.data["tracks"] if t["on"]))

for line in ("Kick bus/+device comp threshold=-18dB", "Kick bus/+device drive drive=6dB"):  # can a round use them?
    try:
        edits.apply(base, [line])
        print("this song can take:", line.partition("/")[2])
    except ProjectError as why:
        print("this song can't take:", why)

# 3. its sound, with nothing of the song's written
began, out = time.time(), WORK / "base.wav"
ran = subprocess.run(
    [asked.zpkt, "daw", "render", str(at), "--start", str(start), "--end", str(end), "--cold", "--on-its-own", "--to", str(out)],
    capture_output=True, text=True, env={**os.environ, "ZPKT_DATA_DIR": str(WORK / "data")}, check=False,
)  # fmt: skip
well = ran.returncode == 0 and out.is_file()
if well:
    print(f"rendered bars {first} to {last} in {time.time() - began:.1f} s")
    against(out, folder / asked.key / "mix.wav")
else:
    print("no sound:", *(ran.stdout + ran.stderr).strip().splitlines()[-12:], sep="\n   ")

# 4. a version of the song
if asked.save and well:
    row = versions.save(base, asked.name)
    print(f"{'saved' if row['new'] else 'was there already'}: version {versions.label(row)}")
shutil.rmtree(WORK)
same = sha((song.dir / PROJECT).read_bytes()) == before
print("the open song is as it was" if same else "THE OPEN SONG CHANGED while this ran")
