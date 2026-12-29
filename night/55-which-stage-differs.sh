#!/bin/bash
# at most 20 minutes
# In night/52 the song that Rust had proved on HW003 was -128.5 dB from its render from nothing. Python's was the same to
# the last bit. Which stage differs first? The usual edits by Rust with its plug-ins kept open, twice. Then the same song
# as it is after them, in copies that hold nothing: once by Python and three times by Rust. Then every stage of the
# render is compared. It builds with cargo in /tmp, works on copies with data folders of its own in /tmp, and deletes
# them. It installs nothing, plays no sound, opens no Live, and names no track. 5 GB of memory, 8 GB of disk.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-rust-55 SONG="${SONG:-song_HW003_drums}" TRACK="${TRACK:-kick}" LATE="${LATE:-Kick bus}"
PY="${PY:-$MAIN/.venv/bin/python}"
ended() {
  for home in "$WORK"/data-*; do [ -d "$home" ] && rust "$home" keep --stop >/dev/null 2>&1; done
  rm -rf "$WORK"
}
rust() { home="$1"; shift; ZPKT_DATA_DIR="$home" ZPKT_DAW_RUST=on "$WORK/target/release/zpkt" daw "$@"; }
load() { echo "load $(uptime | sed "s/.*averages*: *//"), $(ls "$MAIN/.metal_bridge/running" 2>/dev/null | wc -l | tr -d " ") trainings"; }
trap ended EXIT
trap 'exit 1' TERM INT
rm -rf "$WORK" && mkdir -p "$WORK/code" "$WORK/stretcher"
export PATH="$PATH:$HOME/.cargo/bin:/opt/homebrew/bin" CARGO_TARGET_DIR="$WORK/target" ZPKT_EDIT_MODEL_SHADOW=false
command -v cargo >/dev/null || { echo "cargo: not here"; exit 1; }
free=$(df -k /tmp | awk 'NR==2 {print int($4 / 1048576)}'); echo "disk: $free GB free"
[ "$free" -ge 8 ] || { echo "too little"; exit 1; }
git -C "$MAIN" fetch -q origin rust-night && git -C "$MAIN" archive FETCH_HEAD | tar -x -C "$WORK/code"
git -C "$MAIN" rev-parse --short FETCH_HEAD
# Rubber Band as it was in this branch, so that the build fetches nothing from the network for it.
git -C "$MAIN" archive e6093cc2:zpkt-daw/crates/zpkt-rubberband/rubberband-3.3.0 | tar -x -C "$WORK/stretcher"
export ZPKT_RUBBER_BAND="$WORK/stretcher"
cd "$WORK/code" || exit 1
began=$(date +%s)
(cd zpkt-daw && cargo build --release --locked -p zpkt-cli -p zpkt-dsp 2>&1 | tail -3)
[ -x "$WORK/target/release/zpkt" ] || { echo "it did not build"; exit 1; }
echo "build: $(($(date +%s) - began)) s"
ln -s "$MAIN/.venv" .venv
export PYTHONPATH="$WORK/code/src:$WORK/code:$WORK/code/scripts" ZPKT_DSP="$WORK/target/release/libzpkt_dsp.dylib"
[ -f "$ZPKT_DSP" ] || ZPKT_DSP="$WORK/target/release/libzpkt_dsp.so"
"$PY" - "$SONG" "$WORK" <<'PY' || exit 1
import shutil, sys, time
from pathlib import Path
from zpkt.daw import memory, runs

song, work = runs.find(sys.argv[1]), Path(sys.argv[2])
until = time.time() + 300
while memory.unused() < 5 * 2**30 and time.time() < until:
    time.sleep(20)
print(f"memory: {memory.unused() / 2**30:.1f} GB free of {memory.total() / 2**30:.0f}")
if memory.unused() < 3.5 * 2**30:
    sys.exit("too little: something else needs it now")
skip = shutil.ignore_patterns("renders", "refs", "patch", "lab", "runs", "cache")
shutil.copytree(song.dir, work / "song", ignore=skip)
home = work / "data-rust" / "daw"
home.mkdir(parents=True)
for name in ("trust.json", "plugins.json"):
    if (runs.home() / name).exists():
        shutil.copy(runs.home() / name, home / name)
PY
cat > "$WORK/stages.py" <<'PY'
"""Each stage of a render of this edit: is it the same in all these copies of the song?"""
import sys
from pathlib import Path

import numpy as np
import song_loads
from zpkt.daw import plan, substitute
from zpkt.daw.model import Project

plan.use_trust(None)
first, *others = map(Path, sys.argv[2:])
of = {}
for who in (first, *others):
    jobs, chains = song_loads.graph(substitute.edited(Project.load(who), [x.strip() for x in Path(sys.argv[1]).read_text().split(";")], lambda _line: None))
    of[who] = {job["fp"]: job for job in jobs}
heavy = {id(job) for job in chains}


def held(who, fp):
    for what in ("npy", "near.npy"):
        if (who / "cache" / f"{fp}.{what}").exists():
            return what[:4], np.load(who / "cache" / f"{fp}.{what}")
    return ("link" if (who / "cache" / f"{fp}.link").exists() else "none"), None


print("stages:", len(of[first]), " the same in each:", all(set(rows) == set(of[first]) for rows in of.values()))
same = 0
for fp, job in of[first].items():
    _how, right = held(first, fp)
    said = []
    for who in others:
        how, sound = held(who, fp)
        if right is None or sound is None or right.shape != sound.shape:
            said.append(f"{who.name} {how}")
        elif not np.array_equal(right, sound):
            apart = np.abs(right - sound).max(axis=0)
            at = np.flatnonzero(apart)
            said.append(f"{who.name} {how} {20 * np.log10(apart.max()):.0f} dB at most, {len(at)} frames from {at[0] / 44100:.1f} s on")
    if said:
        names = ", ".join(song_loads.plugins(job["devices"])) if job["kind"] == "ours" else ""
        print(f"  {job['kind']} [{names}] fed by {len(job['deps'])}: {'; '.join(said)}"[:420])
    else:
        same += 1
print(f"  {same} are the same to the last bit in all")
PY
for round in 1 2; do
  for who in kept python rust1 rust2 rust3; do cp -R "$WORK/song" "$WORK/$who"; done
  echo "######## round $round: the usual edits by Rust, $(date +%T), $(load)"
  export ZPKT_DATA_DIR="$WORK/data-rust"
  ZPKT_DAW_RUST=on ZPKT_PROGRAM="$WORK/target/release/zpkt" "$PY" scripts/time_edits.py "$WORK/kept" "$TRACK" --late "$LATE" --kept --steps 7 -- --substitutes > "$WORK/kept.txt" 2>&1
  echo "ended with $?"
  grep -E "^->|^proved|^warm|at fault|Error" "$WORK/kept.txt" | sed "s#$WORK##g" | cut -c1-200
  grep "Main \[" "$WORK/kept.txt" | tail -1 | sed "s/.*Main \[//; s/\]: .*//" > "$WORK/edit"
  [ -s "$WORK/edit" ] || { echo "no edit was read"; exit 1; }
  echo "the same song from nothing, $(date +%T), $(load)"
  (unset ZPKT_DAW_RUST ZPKT_PYTHON; "$PY" -m zpkt.cli daw render "$WORK/python" --substitutes --on-its-own --variant "$(cat "$WORK/edit")" > "$WORK/one.txt" 2>&1) || tail -2 "$WORK/one.txt" | cut -c1-300
  for who in rust1 rust2 rust3; do
    ZPKT_DAW_RUST=on "$WORK/target/release/zpkt" daw render "$WORK/$who" --substitutes --on-its-own --variant "$(cat "$WORK/edit")" > "$WORK/one.txt" 2>&1 || tail -2 "$WORK/one.txt" | cut -c1-300
  done
  "$PY" "$WORK/stages.py" "$WORK/edit" "$WORK/python" "$WORK/kept" "$WORK/rust1" "$WORK/rust2" "$WORK/rust3" 2>&1 | tail -45
  rm -rf "$WORK/kept" "$WORK/python" "$WORK"/rust[123]
done
echo "done, $(date +%T)"
