"""Gives HW003's tracks their clear names, and deletes the empty tracks and buses. Once, on December 29, 2026.

    PYTHONPATH= .venv/bin/python clear-names.py SONG --zpkt ~/.local/bin/zpkt [--save]

Without --save it only looks: the edits are tried in memory. With it, the song as it was stays as the version "Old names",
and the new one is saved as "Clear names". The song is rendered before and after. When the sound isn't the same (up to a
rounding of its last digit), or anything else fails, the song goes back to how it was. No sound is played.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import soundfile as sf

NAMES = {
    "HW003 kick": "4x4 kick", "Atmosphere 1": "Kick low", "Fills 4": "Kick mid", "Atmosphere 2": "Kick high",
    "kick": "Old kick", "kick group": "Old kick group", "Atmosphere 3": "Sidechain trigger",
    "perc 2": "Offbeat hat", "perc 1": "Clap", "hats group": "Hats group", "fx kit": "Closed hats",
    "Transitions bus": "Closed hats bus", "Bass warbles 2": "Bass warble", "Bass warbles 1": "Bass warble gated",
    "Fills 1": "Eggman and Subaru fills", "Fills 2": "Eggman cuts", "Fills 3": "Fill loop",
    "MonoSaw 9 MIDI": "Saw chord 2", "MonoSaw 5 MIDI": "Saw pulse", "Voices 1 full": "Vocals", "Voices 1 rest": "Vocals leftover",
    "Collage": "Music group", "mon A": "Reference A", "mon B": "Reference B", "mon C1": "Reference C1", "mon C2": "Reference C2",
    "mon C3": "Reference C3", "mon C4": "Reference C4",
}  # fmt: skip
EMPTY = {
    "rumble", "crash src", "splash src", "sfx spare", "chord src", "break hit src", "break stab src", "break horn src",
    "break chop src", "break beatbox src", "fx noise", "fx tone", "Voices 3", "MonoSaw 10 MIDI",
    "Perc bus", "Chord and splash bus", "SFX group", "Break bus", "Break group",
}  # fmt: skip
OUT = ["Kick high", "Kick low", "Kick mid"]  # they only lie in Collage, and play into the 4x4 kick. Each goes right behind it
GROUP = "References"  # a new group for these. They stay as muted as they are
IN = ["Reference A", "Reference B", "Reference C1", "Reference C2", "Reference C3", "Reference C4"]
LINES = ["-empty", f"+names {json.dumps(NAMES, separators=(',', ':'))}", *(f"{name}.group=none" for name in OUT),
         f"+group {GROUP}", *(f"{name}.group={GROUP}" for name in IN)]  # fmt: skip
OLD, NEW = "Old names", "Clear names"
SAID = "Give the tracks clear names, and delete the empty tracks and buses"


def run(*words: str, given: str | None = None) -> str:
    ran = subprocess.run([ZPKT, *words], input=given, capture_output=True, text=True)
    if ran.returncode:
        raise SystemExit(f"{' '.join(words)[:120]}\n{ran.stdout[-1500:]}{ran.stderr[-1500:]}")
    return ran.stdout


def plugins(tracks: list[dict]) -> dict[str, list[str]]:
    return {t["name"]: sorted({d["name"] for d in t["devices"] if d["kind"] in ("vst2", "vst3", "au")}) for t in tracks}


def wrong(was: dict, now: dict) -> list[str]:
    """What is not as it should be: only names, the group of nine tracks and the empty tracks may differ."""
    out, after = [], {t["id"]: t for t in now["tracks"]}
    gone = {t["name"] for t in was["tracks"] if t["id"] not in after}
    if gone != EMPTY:
        out.append(f"goes, but isn't on the list: {sorted(gone - EMPTY)}. On the list, but stays: {sorted(EMPTY - gone)}")
    new = [t for t in now["tracks"] if t["id"] not in {t["id"] for t in was["tracks"]}]
    plain = {"name": GROUP, "kind": "group", "out": "main", "volume": 1.0, "pan": 0.0, "on": True, "devices": [], "clips": []}
    if len(new) != 1 or any(new[0][key] != value for key, value in plain.items()):
        return [*out, f"the only new track is the group {GROUP}, and not {[t['name'] for t in new]}"]
    ids = {t["id"] for t in was["tracks"] if t["name"] in gone}
    for t in was["tracks"]:
        if t["name"] in gone:
            if any(c["kind"] == "audio" or c.get("notes") for c in t["clips"]):
                out.append(f"{t['name']} has a clip")
            continue
        its, name = after[t["id"]], NAMES.get(t["name"], t["name"])
        may = {"name", "was"} | ({"group"} if name in OUT else {"group", "out"} if name in IN else set())
        if name in IN and (t["out"], its["out"], its["group"]) != ("main", "group", new[0]["id"]):
            out.append(f"{name} plays into {its['out']}, and played into {t['out']}")
        if its["name"] != name:
            out.append(f"{t['name']} is called {its['name']}, not {name}")
        if other := [key for key in t.keys() | its.keys() if key not in may and t.get(key) != its.get(key)]:
            out.append(f"{t['name']} differs in {other}")
        if t["group"] in ids or t["out"] in {f"track:{i}" for i in ids}:
            out.append(f"{t['name']} plays into or lies in a track that goes")
        if any((d.get("key") or {}).get("track") in ids for d in t["devices"]):
            out.append(f"{t['name']} is ducked by a track that goes")
    return out


def rendered(song: str, folder: str) -> tuple[np.ndarray, dict]:
    said = json.loads(run("daw", "render", song, "--json", "--into", folder))
    return sf.read(said["files"]["Main"]["file"], dtype="float32")[0], said["counts"]


ask = argparse.ArgumentParser()
ask.add_argument("song")
ask.add_argument("--zpkt", required=True)
ask.add_argument("--save", action="store_true")
asked = ask.parse_args()
ZPKT = str(Path(asked.zpkt).expanduser())

folder = next((Path(row.split("\t")[1]) for row in run("daw", "list").splitlines() if row.split("\t")[0] == asked.song), None)
if folder is None:
    raise SystemExit(f"no song {asked.song}")
file = folder / "project.json"
held = file.read_bytes()
was = json.loads(held)
answer = json.loads(run("--edited", given=json.dumps({"dir": str(folder), "data": was, "lines": LINES})))
if "failed" in answer:
    raise SystemExit(f"it can't be done: {answer['failed']}")
now = answer["data"]
if why := wrong(was, now):
    raise SystemExit("nothing was changed:\n  " + "\n  ".join(why))
gone, stays = [t for t in was["tracks"] if t["name"] in EMPTY], [t for t in was["tracks"] if t["name"] not in EMPTY]
left = {name for names in plugins(stays).values() for name in names}
print(f"{len(gone)} go, {len(stays)} stay, {len(NAMES)} get another name. All others are as they were. New: the group {GROUP}.")
for name, names in plugins(gone).items():
    print(f"  goes: {name}{' with ' + ', '.join(n + (' (ONLY HERE)' if n not in left else '') for n in names) if names else ''}")
if not asked.save:
    raise SystemExit("only looked, nothing was changed")
if time.time() - file.stat().st_mtime < 300:
    raise SystemExit("the song was changed in the last 5 minutes, so somebody works on it. Nothing was changed")

print(run("daw", "save", asked.song, OLD).strip())
space = tempfile.mkdtemp(prefix="zpkt-names-", dir=folder.parent)
fine = False
try:
    before, _counts = rendered(asked.song, f"{space}/before")
    if file.read_bytes() != held:
        raise SystemExit("the song was changed meanwhile, so nothing was done")
    try:
        run("daw", "set", "--prompt", SAID, "--", asked.song, *LINES)
        if json.loads(file.read_bytes())["tracks"] != now["tracks"]:
            raise SystemExit("the song isn't what was tried")
        after, counts = rendered(asked.song, f"{space}/after")
        apart = float(np.abs(before - after).max()) if before.shape == after.shape else 9.0
        same = apart < 1e-6  # -120 dB: sums in another order round their last digit differently
        how = "the same to the sample" if not apart else f"apart by at most {20 * np.log10(apart):.0f} dB"
        print(f"the sound: {how}{'' if same else ', so NOT THE SAME'}, {len(after) / 44100:.0f} s long, "
              f"loudest {float(np.abs(after).max()):.3f}. {counts['jobs'] - counts['cached']} of {counts['jobs']} parts made again")
        fine = same
    finally:
        if not fine:
            print(run("daw", "open", asked.song, OLD).strip())
            print("the song is as it was", file=sys.stderr)
finally:
    shutil.rmtree(space)
if not fine:
    raise SystemExit(1)
print(run("daw", "save", asked.song, NEW).strip())
of = {t["id"]: t["name"] for t in now["tracks"]}
for t in now["tracks"]:
    into = {"main": "Main", "group": of.get(t["group"]), "none": "-"}.get(t["out"]) or of.get(int(t["out"].split(":")[1]))
    print(f"  {t['name']} ({t.get('was', 'as before')}) -> {into}{'' if t['on'] else ', off'}")
