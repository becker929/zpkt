#!/bin/bash
# at most 25 minutes
# Two things after night/55 and 56. In 55's second round on HW003, Rust's first listen after two cuts was -40 dB off, and
# the song took 3 s: the usual edits by Rust in three rounds with one data folder, then by Python in two, with the same
# random numbers, and the log around those cuts. Also: is Rust's proved song now the same as one from nothing? A fault that
# 55 found is mended. And of the heavier song: what kind of audio file do the clips have that Rust plays another way?
# It builds with cargo in /tmp, works on copies with data folders of its own in /tmp, and deletes them. It installs
# nothing, plays no sound, opens no Live, and names no track. 5 GB of memory, 8 GB of disk.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-rust-57 SONG="${SONG:-song_HW003_drums}" TRACK="${TRACK:-kick}" LATE="${LATE:-Kick bus}"
PY="${PY:-$MAIN/.venv/bin/python}" HERE="${ZPKT_DATA_DIR:-}"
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
git -C "$MAIN" fetch -q origin rust-night; git -C "$MAIN" archive origin/rust-night | tar -x -C "$WORK/code"
git -C "$MAIN" rev-parse --short origin/rust-night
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
        if job["kind"] == "clips":
            import soundfile
            of_what = set()
            for clip in Project.load(first).track(job["track_name"])["clips"]:
                if clip["kind"] == "audio":
                    try:
                        info = soundfile.info(clip["file"])
                        of_what.add(f"{info.format}/{info.subtype} {info.samplerate} Hz {info.channels} ch, pitch {clip['pitch']:g}, stretch {bool(clip.get('stretch'))}, fades {clip['fade_in']:.3g}/{clip['fade_out']:.3g}")
                    except Exception as exc:
                        of_what.add(type(exc).__name__)
            print("  its clips:", "; ".join(sorted(of_what))[:900])
        print(f"  {job['kind']} [{names}] fed by {len(job['deps'])}: {'; '.join(said)}"[:600])
    else:
        same += 1
print(f"  {same} are the same to the last bit in all")
PY
cat > "$WORK/hide.py" <<'PY'
"""The lines of a log without the song's names."""
import re, sys
from zpkt.daw import runs
song = runs.find(sys.argv[1])
names = sorted({t["name"] for t in song.tracks} | {c["name"] for t in song.tracks for c in t["clips"] if c.get("name")}, key=len, reverse=True)
hidden = {name: f"T{n}" for n, name in enumerate(names)}
for line in sys.stdin:
    if names:
        line = re.sub("|".join(rf"(?<!\w){re.escape(name)}(?!\w)" for name in names), lambda hit: hidden[hit[0]], line)
    print(re.sub(r"/[^ ;]*/", "", line.rstrip())[:int(sys.argv[2])])
PY
SEEDED='import random, runpy, sys; random.seed(int(sys.argv[1])); sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name="__main__")'
printf '#!/bin/bash\nunset ZPKT_DAW_RUST ZPKT_PYTHON\nexec "%s" -m zpkt.cli "$@"\n' "$PY" > "$WORK/python-zpkt"; chmod +x "$WORK/python-zpkt"
mkdir -p "$WORK/data-python"; cp -R "$WORK/data-rust/daw" "$WORK/data-python/daw"
usual() { # who, seed
  export ZPKT_DATA_DIR="$WORK/data-$1"
  rm -rf "$WORK/kept"; cp -R "$WORK/song" "$WORK/kept"
  if [ $1 = rust ]; then export ZPKT_DAW_RUST=on ZPKT_PROGRAM="$WORK/target/release/zpkt"; else unset ZPKT_DAW_RUST; export ZPKT_PROGRAM="$WORK/python-zpkt"; fi
  "$PY" -c "$SEEDED" "$2" scripts/time_edits.py "$WORK/kept" "$TRACK" --late "$LATE" --kept --steps 7 -- --substitutes > "$WORK/kept.txt" 2>&1
  echo "ended with $?"
  grep -E "^->|at fault|no fault|corrected" "$WORK/kept.txt" | sed "s#$WORK##g" | cut -c1-200
}
for seed in 1 2 3; do
  echo "######## the usual edits by Rust, seed $seed, $(date +%T), $(load)"
  usual rust $seed
  if grep -E "^-> cut" "$WORK/kept.txt" | grep -qv "joined" || [ -n "${SHOW:-}" ]; then
    echo "a cut was not joined. The log from the first edit to the last cut:"
    sed -n '/^== first edit/,/^-> cut a beat, middle/p' "$WORK/kept.txt" | "$PY" "$WORK/hide.py" "$WORK/song" 260 | head -75
  fi
done
sed "s/.*Main \[//; s/\]: .*//" <(grep "Main \[" "$WORK/kept.txt" | tail -1) > "$WORK/edit"
for who in python rust1; do rm -rf "$WORK/$who"; cp -R "$WORK/song" "$WORK/$who"; done
echo "the same song from nothing, $(date +%T), $(load)"
(unset ZPKT_DAW_RUST ZPKT_PYTHON; "$PY" -m zpkt.cli daw render "$WORK/python" --substitutes --on-its-own --variant "$(cat "$WORK/edit")" > "$WORK/one.txt" 2>&1) || tail -1 "$WORK/one.txt" | cut -c1-200
ZPKT_DAW_RUST=on "$WORK/target/release/zpkt" daw render "$WORK/rust1" --substitutes --on-its-own --variant "$(cat "$WORK/edit")" > "$WORK/one.txt" 2>&1 || tail -1 "$WORK/one.txt" | cut -c1-200
"$PY" "$WORK/stages.py" "$WORK/edit" "$WORK/python" "$WORK/rust1" "$WORK/kept" 2>&1 | sed "s#$WORK##g" | tail -30
for seed in 1 2; do
  echo "######## the usual edits by Python, seed $seed, $(date +%T), $(load)"
  usual python $seed
done
rm -rf "$WORK/kept" "$WORK/python" "$WORK/rust1" "$WORK/song"
echo "######## the heavier song from nothing, $(date +%T), $(load)"
unset ZPKT_DAW_RUST ZPKT_PROGRAM
export ZPKT_DATA_DIR="$HERE"; [ -n "$HERE" ] || unset ZPKT_DATA_DIR
"$PY" - "$WORK" "${HEAVY:-lab_hw002_orig_short}" <<'PY' || exit 1
import shutil, sys
from pathlib import Path
import song_loads
from zpkt.daw import edits, plan, runs, substitute
from zpkt.daw.model import Project

work = Path(sys.argv[1])
plan.use_trust(None)
skip = shutil.ignore_patterns("renders", "refs", "patch", "lab", "runs", "cache")
shutil.copytree(runs.find(sys.argv[2]).dir, work / "song", ignore=skip)
song = Project.load(work / "song")
for _ in range(3):
    if not (lines := song_loads.without_live(substitute.applied(song, lambda _line: None))):
        break
    song = edits.apply(song, lines)
    song.save()
for who in ("python", "rust1"):
    shutil.copytree(work / "song", work / who)
PY
export ZPKT_DATA_DIR="$WORK/data-rust"
echo "Main.pan=0" > "$WORK/edit"
"$PY" -m zpkt.cli daw render "$WORK/python" --all-ours --on-its-own --variant "$(cat "$WORK/edit")" > "$WORK/one.txt" 2>&1 || tail -1 "$WORK/one.txt" | cut -c1-200
ZPKT_DAW_RUST=on "$WORK/target/release/zpkt" daw render "$WORK/rust1" --all-ours --on-its-own --variant "$(cat "$WORK/edit")" > "$WORK/one.txt" 2>&1 || tail -1 "$WORK/one.txt" | cut -c1-200
"$PY" "$WORK/stages.py" "$WORK/edit" "$WORK/python" "$WORK/rust1" 2>&1 | sed "s#$WORK##g" | tail -30
echo "done, $(date +%T)"
