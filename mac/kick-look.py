"""What a project holds of a round of kicks, and which of the round's sound files are still there. It changes nothing.

    .venv/bin/python mac/kick-look.py PROJECT ROUND "kick10-" "TRACK" "TRACK" ...

It prints the tracks, their devices and clips, the sound files of the layers by the time they were written, and what
the Live sets that the round kept (one a version) differ in, read into memory. Names of other samples are left out.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import numpy as np
import soundfile as sf

from zpkt.daw import importer, runs
from zpkt.daw.model import Project, sha
from zpkt.daw.render import expand_notes

NAME, ROUND, PREFIX, *NAMES = sys.argv[1:]


def db(gain: float) -> str:
    return f"{20 * math.log10(gain):.3f} dB" if gain > 0 else "off"


def when(file: Path) -> str:
    return time.strftime("%m-%d %H:%M:%S", time.localtime(file.stat().st_mtime))


def mark(file: Path) -> str:
    x, _sr = sf.read(file, dtype="float32", always_2d=True)
    return hashlib.sha256(np.ascontiguousarray(x).tobytes()).hexdigest()[:10]


def where(track: dict, tracks: list[dict]) -> str:
    if track["out"].startswith("track:"):
        return next((t["name"] for t in tracks if str(t["id"]) == track["out"][6:]), track["out"])
    if track["out"] == "group":
        return "group " + next((t["name"] for t in tracks if t["id"] == track["group"]), "?")
    return track["out"]


p = runs.find(NAME)
folder = p.dir
tracks = p.data["tracks"]
print("tempo", p.tempo, "| source", json.dumps({k: v for k, v in p.data["source"].items() if k != "als"})[:300])
source = Path(str(p.data["source"].get("als", "")))
print("the set:", when(source) if source.is_file() else "not there", "| project.json:", when(folder / "project.json"))
print("edits kept in the project:", p.data.get("edits", []))

print("\n== every track: on, fader, plays into, clips from beat to beat")
for t in tracks:
    ends = [c["start"] for c in t["clips"]] + [c["end"] for c in t["clips"]]
    span = f"{len(t['clips'])} clips {min(ends):g} to {max(ends):g}" if ends else "no clips"
    print(f"{'on ' if t['on'] else 'OFF'} {t['kind']:6} {t['name']!r}: {db(t['volume'])} -> {where(t, tracks)}, {span}")

table = folder / "substitutes.json"
rows = json.loads(table.read_text()) if table.is_file() else []
files: set[Path] = set()
for name in NAMES:
    t = next((t for t in tracks if t["name"] == name), None)
    if t is None:
        print(f"\n== {name!r}: no such track")
        continue
    print(f"\n== {name!r}: {db(t['volume'])}, sends {[db(s) for s in t['sends']]}, moves {list(t.get('moves', {}))}")
    for d in t["devices"]:
        row = next((r for r in rows if r["track"] == name and r["index"] == d["index"]), None)
        stands = "" if row is None else f" | stand-in {json.dumps([{k: v for k, v in w.items() if k not in ('path', 'state')} for w in row['with']])[:900]}"
        own = json.dumps(d["native"])[:900] if d.get("native") else ""
        key = f" key {d['key']}" if d.get("key") else ""
        print(f"  {d['index']} {d['name']!r} {d['tag']} {'on' if d['on'] else 'off'}{' moves' if d.get('automated') else ''}{key} {own}{stands}")
    for c in t["clips"]:
        if c["kind"] == "midi":
            hits = Counter(n[0] for n in expand_notes([c], c["start"], c["end"]))
            print(f"  {c['start']:g}-{c['end']:g} notes {dict(hits)}")
            continue
        file = Path(c["file"])
        said = "another sample"
        if file.name.startswith(("kick", "beat")) or "HW003_drums" in str(file.parent):
            said = file.name
        if file.name.startswith(PREFIX):
            files.add(file.parent)
        print(f"  {c['start']:g}-{c['end']:g} {said} {'there' if file.is_file() else 'GONE'} gain {c['gain']:.4f} pitch {c['pitch']:g} from {c['from_s']:.4f} {'warped' if c['warped'] else ''}")

data = next((up for d in [source.parent, *files] for up in [d, *d.parents] if (up / "steps").is_dir()), None)
if data is None:
    sys.exit("no folder with the rounds found")
files |= {f.parent for f in data.glob(f"Samples/**/{PREFIX}*.wav")}
print(f"\n== the {PREFIX} files: written, length, peak, mark")
for one in sorted((f for d in files for f in d.glob(f"{PREFIX}*.wav")), key=lambda f: f.stat().st_mtime):
    x, sr = sf.read(one, always_2d=True)
    print(f"{when(one)} {one.name} {sr} Hz {len(x)} peak {np.abs(x).max():.4f} {mark(one)}")

print("\n== rounds")
rounds = [r for r in sorted(data.glob("steps/*/rounds/*")) if r.is_dir()]
for r in rounds:
    said = r / "verdict.json"
    if r.name >= "014":
        print(r.parent.parent.name, r.name, when(r), said.read_text()[:400] if said.is_file() else "no answer")
taken = sorted(f for r in rounds if r.name == ROUND for f in r.glob("*/set.als"))
print("sets of the round:", [(f.parent.name, when(f), (f.parent / "mix.wav").is_file()) for f in taken])

held: dict[str, bytes] = {}


class Memory(Project):
    """A project that writes nothing."""

    @classmethod
    def new(cls, folder: str | Path, name: str, tempo: float) -> Project:
        return cls(folder, {"version": 0, "name": name, "tempo": tempo, "tracks": [], "source": {}})

    def put(self, data: bytes) -> str:
        held[sha(data)] = data
        return sha(data)

    def save(self) -> Path:
        return self.dir


importer.Project = Memory  # type: ignore[misc]


def leaves(blob: str) -> dict[str, str]:
    """A device's settings by their place in the XML, without what Live only shows."""
    out: dict[str, str] = {}

    def walk(elem: ET.Element, at: str) -> None:
        for n, child in enumerate(elem):
            path = f"{at}/{child.tag}" if at else child.tag
            path = f"{path}[{n}]" if path in out or child.tag.isdigit() else path
            if child.get("Value") is not None and "Target" not in path and "LomId" not in path and "Pointee" not in path:
                out[path] = child.get("Value", "")[:40]
            walk(child, path)

    walk(ET.fromstring(held.get(blob) or p.blob(blob)), "")
    return out


def compare(a: list[dict], b: list[dict]) -> None:
    other = {t["id"]: t for t in a}
    for t in b:
        was = other.pop(t["id"], None)
        if was is None:
            print("  new track", t["name"])
            continue
        said = [f"{k} {was[k]} -> {t[k]}" for k in ("name", "on", "volume", "pan", "out", "group") if was[k] != t[k]]
        clips = [[{k: v for k, v in c.items() if k != "name"} for c in x["clips"]] for x in (was, t)]
        if clips[0] != clips[1]:
            only = [[c for c in clips[i] if c not in clips[1 - i]] for i in (0, 1)]
            text = [[f"{c['start']:g}-{c['end']:g} {c['kind']} {Path(c.get('file', '')).name if Path(c.get('file', '')).name.startswith(PREFIX) else ''}" for c in x] for x in only]
            said.append(f"clips {text[0][:12]} -> {text[1][:12]}")
        for k in ("moves", "send_moves", "sends"):
            if was.get(k) != t.get(k):
                said.append(f"{k} differ")
        devices = {d["index"]: d for d in was["devices"]}
        for d in t["devices"]:
            old = devices.pop(d["index"], None)
            if old is None or old["tag"] != d["tag"]:
                said.append(f"device {d['index']} is {d['name']}, was {old and old['name']}")
            elif old.get("print") != d.get("print") or old["on"] != d["on"]:
                x, y = leaves(old["xml"]), leaves(d["xml"])
                diff = [f"{k}={x.get(k)}->{y.get(k)}" for k in {**x, **y} if x.get(k) != y.get(k)]
                said.append(f"{d['index']} {d['name']}: {len(diff)} settings: {'; '.join(diff[:8])}")
        said += [f"device {d['name']} gone" for d in devices.values()]
        if said:
            print(f"  {t['name']!r}: " + " | ".join(said))
    for t in other.values():
        print("  track gone", t["name"])


base: list[dict] | None = None
for f in taken:
    made = importer.from_als(f, folder, "in memory").data["tracks"]
    print(f"\n== {f.parent.name}, against {'the project as it is' if base is None else taken[0].parent.name}")
    compare(tracks if base is None else base, made)
    base = made if base is None else base
