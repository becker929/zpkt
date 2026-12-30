"""Is a stretched vocal in time? Measured against its warp markers and against what Live played. Live stays closed.

    .venv/bin/python mac/vocal-time.py SONG TRACK --was VERSION --sets SET.als [...] [--save NAME]

zpkt starts a clip too early when its warp markers put the file's beginning later than the clip's. This says how much, by
ear's measure: where each stretch of the vocal lands in zpkt's own render, now and with that empty beginning cut off.
--was names the version whose clips stand where they belong. With --save the mended song becomes a version. The song itself
is never written: not project.json, not its cache, not its renders.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import soundfile as sf

from zpkt.daw import edits, importer, runs, substitute, versions
from zpkt.daw.model import Project, sha

WORK = Path("/tmp/zpkt-vocal-time")
RATE, HOP, SIZE = 44100, 220, 1024
STEP = HOP / RATE
REACH = 1.5  # seconds that a stretch may be off
SPAN = 1.4  # seconds of a stretch

ask = argparse.ArgumentParser()
ask.add_argument("song")
ask.add_argument("track")
ask.add_argument("--was")
ask.add_argument("--sets", nargs="*", default=[], type=Path)
ask.add_argument("--save")
asked = ask.parse_args()

song = runs.find(asked.song)
before = sha((song.dir / "project.json").read_bytes())
tempo = song.tempo
beat = 60 / tempo


def the(tracks: list, name: str) -> dict:
    return next(t for t in tracks if t["name"] == name)


def marks_in(track: ET.Element, file: str) -> list[list[tuple[float, float]]]:
    """The warp markers of each clip of this file."""
    out = []
    for clip in track.iter("AudioClip"):
        path = clip.find("SampleRef/FileRef/Path")
        if path is not None and path.get("Value") == file:
            rows = [(float(m.get("SecTime")), float(m.get("BeatTime"))) for m in clip.iter("WarpMarker")]  # type: ignore[arg-type]
            out.append(sorted(rows, key=lambda row: row[1]))
    return out


vocal = the(song.tracks, asked.track)
clips = [c for c in vocal["clips"] if c["kind"] == "audio" and c["warped"] and c["bpm"] is None]
file = max(clips, key=lambda c: c["end"] - c["start"])["file"]
clips = sorted((c for c in clips if c["file"] == file), key=lambda c: c["start"])
found = marks_in(ET.fromstring(song.blob(vocal["xml"])), file)
marks = found[0]
second, at = np.array(marks).T
print(f"{len(clips)} clips of {Path(file).name[-24:]}, {len(marks)} markers, {len({str(m) for m in found})} set(s) of them here")
print("   second:beat ", *(f"{s:.3f}:{b:.3f}" for s, b in marks))
speeds = np.diff(at) / np.diff(second) * beat
print(f"   it plays {1 / speeds.max():.2f} to {1 / speeds.min():.2f} times as fast as it was sung")
for als in asked.sets:
    there = marks_in(importer.read_xml(als), file)
    print(f"   {als.parent.parent.name}/{als.parent.name}: {len(there)} clips, "
          f"{'the same markers' if there and all(m == marks for m in there) else 'OTHER MARKERS'}")  # fmt: skip

# Where the file begins, in the clip's own beats: markers go on past their ends as they were.
begins = float(at[0] - second[0] * (at[1] - at[0]) / (second[1] - second[0]))
print(f"the file begins {begins:.3f} beats ({begins * beat * 1000:.0f} ms) into the clip")


def heard(x: np.ndarray, rate: int) -> np.ndarray:
    """Log level by band and step, without what lasts: what starts and stops is left."""
    if rate != RATE:
        x = np.interp(np.arange(int(len(x) * RATE / rate)) * rate / RATE, np.arange(len(x)), x)
    x = np.concatenate([np.zeros(SIZE // 2), x, np.zeros(SIZE)])
    rows = np.lib.stride_tricks.sliding_window_view(x, SIZE)[::HOP] * np.hanning(SIZE)
    power = np.abs(np.fft.rfft(rows, axis=1)) ** 2
    edges = np.unique((np.geomspace(250, 9000, 33) / RATE * SIZE).astype(int))
    level = np.log(np.add.reduceat(power, edges, axis=1)[:, :-1] + 1e-4)
    wide = 80
    sums = np.cumsum(np.vstack([np.zeros((1, level.shape[1])), np.pad(level, ((wide, wide), (0, 0)), "edge")]), axis=0)
    return level - (sums[2 * wide :][: len(level)] - sums[: len(level)]) / (2 * wide)


def lands(want: np.ndarray, got: np.ndarray, start: float) -> list[tuple[float, float, float]]:
    """(second of the clip, ms late, how alike) for each stretch of `want`, looked for in `got`, where the clip begins at
    `start`."""
    out, n, reach = [], round(SPAN / STEP), round(REACH / STEP)
    for begin in range(0, len(want) - n // 2, n):
        piece = want[begin : begin + n]
        if np.abs(piece).mean() < 0.15:
            continue  # nobody sings
        best = (-1.0, 0)
        for lag in range(-reach, reach + 1):
            here = begin + lag + round(start / STEP)
            there = got[max(here, 0) : here + len(piece)]
            if here < 0 or len(there) < len(piece):
                continue
            alike = float((piece * there).sum() / np.sqrt((piece**2).sum() * (there**2).sum() + 1e-9))
            best = max(best, (alike, lag))
        out.append((begin * STEP, best[1] * STEP * 1000, best[0]))
    return out


def told(name: str, rows: list[tuple[float, float, float]]) -> float:
    print(f"   {name}: " + "  ".join(f"{s:.0f}s {ms:+.0f}({alike:.2f})" for s, ms, alike in rows))
    sure = [ms for _, ms, alike in rows if alike > 0.3]
    middle = float(np.median(sure)) if sure else float("nan")
    print(f"      the middle: {middle:+.0f} ms, {len(sure)} of {len(rows)} stretches found")
    return middle


# What the markers ask for: the file's levels, laid along them.
x, rate = sf.read(file, always_2d=True)
levels = heard(x.mean(1), rate)
long = clips[0]["end"] - clips[0]["start"]
beats = clips[0]["from_s"] + np.arange(int(long * beat / STEP)) * STEP / beat
where = np.interp(beats, at, second)
where = np.where(beats < at[0], second[0] + (beats - at[0]) * (second[1] - second[0]) / (at[1] - at[0]), where)
rows = np.round(where / STEP).astype(int)
want = np.where(((rows >= 0) & (rows < len(levels)))[:, None], levels[np.clip(rows, 0, len(levels) - 1)], 0.0)

shutil.rmtree(WORK, ignore_errors=True)
(WORK / "data").mkdir(parents=True)
os.environ["ZPKT_DATA_DIR"] = str(WORK / "data")  # for the renders only: nothing of theirs is written down


def copied(key: str) -> Project:
    """The song in a folder of its own, which shares its blobs and versions."""
    there = WORK / key
    there.mkdir()
    for shared in ("blobs", "versions"):
        (song.dir / shared).mkdir(exist_ok=True)
        (there / shared).symlink_to(song.dir / shared)
    for name in ("project.json", substitute.FILE):
        if (song.dir / name).is_file():
            shutil.copy2(song.dir / name, there)
    return Project.load(there)


def rendered(project: Project, name: str) -> np.ndarray | None:
    out, last = WORK / f"{name}.wav", max(c["end"] for c in the(project.tracks, asked.track)["clips"])
    line = [".venv/bin/zpkt", "daw", "render", str(project.dir), "--track", asked.track, "--pre", "--on-its-own"]
    began = time.time()
    ran = subprocess.run([*line, "--start", "0", "--end", str(last), "--to", str(out)], capture_output=True, text=True)
    if ran.returncode or not out.is_file():
        print(f"   {name}: no sound", *(ran.stdout + ran.stderr).strip().splitlines()[-8:], sep="\n   ")
        return None
    sound, rate = sf.read(out, always_2d=True)
    print(f"   {name}: rendered in {time.time() - began:.1f} s")
    return heard(sound.mean(1), rate)


print("\nhow late zpkt sings each stretch, against the markers (ms; how alike in brackets)")
now = rendered(copied("now"), "now")
if now is not None:
    told("now", lands(want, now, clips[0]["start"] * beat))

starts = [c["start"] for c in clips]
if asked.was:
    old = the(versions.taken(song, asked.was)[1].tracks, asked.track)["clips"]
    starts = sorted(c["start"] for c in old if c.get("file") == file)
print("the clips go from beats", [c["start"] for c in clips], "to", starts)
if len(starts) != len(clips):
    sys.exit("another number of clips there: nothing is made")
mended = copied("mended")
lines = [
    f"{asked.track}: move {c['start']!r} {c['end']!r} to {to!r}"
    for c, to in zip(clips, starts, strict=True)
    if c["start"] != to
]
head = begins - clips[0]["from_s"]
if head > 0:
    lines += [f"{asked.track}: cut {to!r} {to + head!r}" for to in starts]
print("the edits:", *lines, sep="\n   ")
edits.keep(mended, lines)
good = False
for c in the(mended.tracks, asked.track)["clips"]:
    print(f"   {c['start']:.3f} to {c['end']:.3f}, from beat {c['from_s']:.3f} of the clip")
after = rendered(mended, "mended")
if after is not None:
    offs = [told(f"beat {to:g}", lands(want, after, to * beat)) for to in starts]
    good = all(abs(off) < 15 for off in offs)

unlike = False
print("\nhow late Live sang them in its own renders")
for als in asked.sets:
    sounds = [f for f in sorted(als.parent.iterdir()) if f.suffix.lower() in (".wav", ".flac", ".aif", ".aiff")]
    print(f"   {als.parent.parent.name}/{als.parent.name}: files", *(f.name for f in sorted(als.parent.iterdir())))
    about = als.parent.parent / "round.json"
    print("     ", about.read_text()[:200].replace("\n", " ") if about.is_file() else "no round.json")
    for sound in sounds:
        y, rate = sf.read(sound, always_2d=True)
        if len(y) / rate > 6:
            rows = lands(want, heard(y.mean(1), rate), 0.0)
            off = told(f"{sound.name}, {len(y) / rate:.1f} s", rows)
            unlike |= abs(off) > 25 and sum(alike > 0.3 for *_, alike in rows) > len(rows) / 2

if head * beat < 0.06:
    print("\nNOT SAVED: the file begins where the clip does, so this is not the fault")
elif asked.save and unlike:
    print("\nNOT SAVED: Live sang it elsewhere than the markers say")
elif asked.save and good:
    kept = versions.save(song, "Before collage vocals")
    row = versions.save(mended, asked.save)
    print(f"\nsaved: {versions.label(kept)} and {versions.label(row)}")
elif asked.save:
    print("\nNOT SAVED: the mended vocal is not where its markers put it")
shutil.rmtree(WORK)
same = sha((song.dir / "project.json").read_bytes()) == before
print("the song is as it was" if same else "THE SONG CHANGED while this ran")
