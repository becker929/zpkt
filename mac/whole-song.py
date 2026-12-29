"""A whole `zpkt daw` song with every track on, rendered with Live closed, and clips of it to judge by ear.

    .venv/bin/python mac/whole-song.py SONG OUT [--zpkt PROGRAM]

It works on a copy in /tmp: the project and its blobs, none of its renders and none of its cache. So nothing that Live made
earlier can help, and the song that is open is never written. Every track is switched on in the copy alone.
In OUT come the whole song, three stretches of it, and each track that plays with zpkt's own devices, by itself.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from hashlib import sha256
from pathlib import Path

import numpy as np
import soundfile as sf

WORK = Path("/tmp/zpkt-whole-song")
OURS = re.compile(r"^zpkt's own in place of Live's[^:]*: (.*)$", re.M)

ask = argparse.ArgumentParser()
ask.add_argument("song", help="the song's folder, or its name")
ask.add_argument("out", type=Path)
ask.add_argument("--zpkt", default="zpkt", help="the program that renders")
asked = ask.parse_args()


def zpkt(*argv: str, **more: str) -> tuple[bool, str, float]:
    began = time.time()
    done = subprocess.run([asked.zpkt, "daw", *argv], capture_output=True, text=True, env={**os.environ, **more})
    return done.returncode == 0, done.stdout + done.stderr, time.time() - began


def db(x: float) -> float:
    return float(20 * np.log10(x + 1e-9))


def files(said: str) -> dict[str, Path]:
    """What a render says of each track: "Main: FILE"."""
    rows = (line.rpartition(": ") for line in said.splitlines() if line.endswith(".wav") and "first, beats" not in line)
    return {name: Path(file) for name, _, file in rows}


def loudest(x: np.ndarray, frames: int, step: int) -> int:
    power = np.concatenate([[0.0], np.cumsum(np.square(x).mean(1))])
    places = range(0, max(1, len(x) - frames), step)
    return max(places, key=lambda at: power[min(at + frames, len(x))] - power[at])


def clip(name: str, x: np.ndarray, rate: int, at: int, frames: int) -> str:
    part = x[at : at + frames] * down
    fade = min(len(part), rate // 100)
    part[:fade] *= np.linspace(0, 1, fade)[:, None]
    part[-fade:] *= np.linspace(1, 0, fade)[:, None]
    sf.write(asked.out / f"{name}.wav", part, rate, subtype="FLOAT")
    return f"bars {at / bar + 1:.0f} to {(at + frames) / bar:.0f}"


if subprocess.run(["pgrep", "-x", "Live"], capture_output=True).returncode == 0:
    sys.exit("Live is open: close it first")
home = Path(asked.song)
if not (home / "project.json").is_file():
    listed = zpkt("list")[1].splitlines()
    home = next((Path(row.split("\t")[1]) for row in listed if row.split("\t")[0] == asked.song), home)
held = (home / "project.json").read_bytes()
song = json.loads(held)

# 1. a copy, with every track on
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir()
copy = WORK / "song"
shutil.copytree(home / "blobs", copy / "blobs")
if (home / "substitutes.json").is_file():
    shutil.copy(home / "substitutes.json", copy)
off = [track["name"] for track in song["tracks"] if not track["on"]]
for track in song["tracks"]:
    track["on"] = True
(copy / "project.json").write_text(json.dumps(song))
size = sum(file.stat().st_size for file in (copy / "blobs").iterdir()) / 1e6
print(f"{len(song['tracks'])} tracks, {len(off)} were off and are on in the copy; {size:.0f} MB of blobs copied")
if moved := [
    track["name"] for track in song["tracks"] if any(m.get("path") == "On" for m in track.get("automation") or [])
]:
    print("their switch is automated:", ", ".join(moved))

# 2. what is only known here of two of Live's devices
for track in song["tracks"]:
    for device in track["devices"]:
        if device.get("tag") not in ("InstrumentVector", "DrumGroupDevice") or not device.get("xml"):
            continue
        root = ET.fromstring((copy / "blobs" / device["xml"]).read_bytes())
        if device["tag"] == "InstrumentVector":
            kept = (e for e in root.iter() if "Sprite" in e.tag or "avetable" in e.tag)
            names = {e.tag: e.get("Value", "") for e in kept if re.search("[A-Za-z]{3}", e.get("Value", ""))}
            names = {tag: Path(name).stem for tag, name in names.items() if name not in ("true", "false")}
            print(f"{track['name']}: the wavetables are {names}")
        elif root.find("ReturnBranches") is not None and len(root.find("ReturnBranches")):  # type: ignore[arg-type]
            sends = [float(m.get("Value", 0)) for e in root.iter() if e.tag == "Send" for m in e.findall("Manual")]
            print(f"{track['name']}: its pads' sends are {sorted({round(one, 4) for one in sends})}")

# 3. the whole song, all from nothing
own = {"ZPKT_DATA_DIR": str(WORK / "data"), "ZPKT_DAW_KEEP": "off"}
way = ("render", str(copy), "--on-its-own", "--all-ours")
well, said, took = zpkt(*way, **own)
if not well:
    print("NOT EVERY TRACK PLAYS:", *said.strip().splitlines()[-15:], sep="\n   ")
    way = (*way, "--rest")
    well, said, took = zpkt(*way, **own)
print(f"the whole song took {took:.1f} s, with every sound made anew" if well else "no sound")
print(*(f"   {line}" for line in said.splitlines() if not line.startswith("ours ")), sep="\n")
if not well:
    sys.exit(1)
rows = "; ".join(OURS.findall(said)).split("; ")
stood = {row.split(": ")[0]: row.split(": ")[1] for row in rows if ": " in row}

# 4. levels and clips
asked.out.mkdir(parents=True, exist_ok=True)
names = list(stood)
well, said, _ = zpkt(*way, *(one for name in ["Main", *names] for one in ("--track", name)), **own)
if not well:
    sys.exit("the tracks by themselves: " + said[-1500:])
for name, file in files(said).items():
    x, rate = sf.read(file, always_2d=True)
    if name == "Main":
        down = min(1.0, 0.98 / max(float(np.abs(x).max()), 1e-9))  # all files by the same, so that none is cut off
    bar = 4 * 60 / song["tempo"] * rate
    loud = np.abs(x).max(1) > 1e-3
    level = np.sqrt(np.square(x[loud]).mean()) if loud.any() else 0.0
    print(f"{name}: peak {db(np.abs(x).max()):.1f} dB, {db(level):.1f} dB where it sounds, {loud.sum() / rate:.0f} s of sound"
          f"{'' if loud.any() else '  SILENT'}")  # fmt: skip
    if name == "Main":
        print(f"   every file in {asked.out.name} is {-db(down):.1f} dB down")
        sf.write(asked.out / "0 whole song.wav", x * down, rate, subtype="PCM_24")
        for n in range(3):
            at, long = int(round(len(x) / bar / 3 * n) * bar), len(x) // 3
            begin = at + loudest(x[at : at + long], round(16 * bar), round(4 * bar))
            print("   clip", n + 1, clip(f"{n + 1} song", x, rate, begin, round(16 * bar)))
    elif loud.any():
        begin = loudest(x, round(8 * bar), round(4 * bar))
        plain = re.sub(r"[^\w -]", "_", name)
        print("   clip", clip(f"{names.index(name) + 4:02} {plain} alone", x, rate, begin, round(8 * bar)))
shutil.rmtree(WORK)
same = sha256((home / "project.json").read_bytes()).digest() == sha256(held).digest()
print("the open song is as it was" if same else "THE OPEN SONG CHANGED while this ran")
