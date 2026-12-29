#!/bin/bash
# at most 25 minutes
# In night/54 the first random edit of the heavier song came out -48 dB off in Rust. Where does that begin? The song without
# what only Live plays, from nothing: by Python, and twice by Rust. Then with that edit, by Python, by Rust from nothing and
# by Rust with its plug-ins kept open. Every stage of the render is compared, and a chain that is fed the same and sounds
# another way is played again, one plug-in at a time. It prints plug-ins' names, and no track's. It builds with cargo in
# /tmp, works on copies with data folders of its own in /tmp, and deletes them. It installs nothing, plays no sound,
# opens no Live, and names no track. It needs 5 GB of memory (it waits up to 15 minutes for it) and 8 GB of disk.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-heavy-56 HEAVY="${HEAVY:-lab_hw002_orig_short}" PY="${PY:-$MAIN/.venv/bin/python}" EACH="${SECONDS_EACH:-300}"
ended() {
  [ -x "$WORK/target/release/zpkt" ] && ZPKT_DAW_RUST=on ZPKT_DATA_DIR="$WORK/data-rust" "$WORK/target/release/zpkt" daw keep --stop >/dev/null 2>&1
  rm -rf "$WORK"
}
load() { echo "load $(uptime | sed "s/.*averages*: *//"), $(ls "$MAIN/.metal_bridge/running" 2>/dev/null | wc -l | tr -d " ") trainings"; }
trap ended EXIT
trap 'exit 1' TERM INT
rm -rf "$WORK" && mkdir -p "$WORK/main" "$WORK/night" "$WORK/monkey" "$WORK/stretcher"
export PATH="$PATH:$HOME/.cargo/bin:/opt/homebrew/bin" CARGO_TARGET_DIR="$WORK/target" ZPKT_EDIT_MODEL_SHADOW=false
command -v cargo >/dev/null || { echo "cargo: not here"; exit 1; }
free=$(df -k /tmp | awk 'NR==2 {print int($4 / 1048576)}'); echo "disk: $free GB free"
[ "$free" -ge 8 ] || { echo "too little"; exit 1; }
git -C "$MAIN" fetch -q origin main rust-night || exit 1
git -C "$MAIN" archive origin/main | tar -x -C "$WORK/main"
git -C "$MAIN" archive origin/rust-night | tar -x -C "$WORK/night"
echo "main $(git -C "$MAIN" rev-parse --short origin/main), rust-night $(git -C "$MAIN" rev-parse --short origin/rust-night)"
cp "$WORK/night/scripts/daw_monkey.py" "$WORK/night/scripts/time_edits.py" "$WORK/main/scripts/"
cp "$WORK/night/tests/daw/songs.py" "$WORK/main/tests/daw/"
# Rubber Band as it was in this branch, so that the build fetches nothing from the network for it.
git -C "$MAIN" archive e6093cc2:zpkt-daw/crates/zpkt-rubberband/rubberband-3.3.0 | tar -x -C "$WORK/stretcher"
(cd "$WORK/night/zpkt-daw" && ZPKT_RUBBER_BAND="$WORK/stretcher" cargo build --release --locked -p zpkt-cli -p zpkt-host -p zpkt-dsp 2>&1 | tail -1)
[ -x "$WORK/target/release/zpkt" ] || { echo "it did not build"; exit 1; }
ln -s "$MAIN/.venv" "$WORK/main/.venv"; ln -s "$MAIN/.venv" "$WORK/night/.venv"
printf '#!/bin/bash\nunset ZPKT_DAW_RUST ZPKT_PYTHON\nexec "%s" -m zpkt.cli "$@"\n' "$PY" > "$WORK/python"; chmod +x "$WORK/python"
cd "$WORK/main" || exit 1
PYTHONPATH="$WORK/main/src:$WORK/main:$WORK/main/scripts" "$PY" - "$WORK" "$HEAVY" <<'PY' || exit 1
import shutil, sys, time
from pathlib import Path
import song_loads
from zpkt.daw import edits, memory, plan, runs, substitute
from zpkt.daw.model import Project

work = Path(sys.argv[1])
until = time.time() + 900
while memory.unused() < 5 * 2**30 and time.time() < until:
    time.sleep(20)  # something else, such as a training, may be near its end
print(f"memory: {memory.unused() / 2**30:.1f} GB free of {memory.total() / 2**30:.0f}")
if memory.unused() < 4 * 2**30:
    sys.exit("too little: something else needs it now")
plan.use_trust(None)
quiet = lambda _line: None
skip = shutil.ignore_patterns("renders", "refs", "patch", "lab", "runs", "cache")
shutil.copytree(runs.find(sys.argv[2]).dir, work / "song", ignore=skip)
song = Project.load(work / "song")
for _ in range(3):
    lines = song_loads.without_live(substitute.applied(song, quiet))
    if not lines:
        break
    song = edits.apply(song, lines)
    song.save()
    print(f"{len(lines)} parts that only Live plays are off")
ready = substitute.applied(Project.load(work / "song"), quiet)
print("still Live's:", len(song_loads.without_live(ready)))
print("the song:", song_loads.load(ready).splitlines()[0])
for who in ("rust",):
    home = work / f"data-{who}" / "daw"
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

# A chain that is fed the same and sounds another way: from which plug-in on? Python's host and Rust's play it, first one
# device, then two, and so on. Python's plays it twice.
import json, tempfile
from zpkt.daw import render
sys.path.insert(0, str(Path(song_loads.__file__).parent))
import try_rust_host as hosts

import os
FORCE = bool(os.environ.get("STAGES_ALL"))
told = 0
variant = substitute.edited(Project.load(first), [x.strip() for x in Path(sys.argv[1]).read_text().split(";")], lambda _line: None)
one = render.Render(variant, whole=True, merge=False)
goal = one.post(variant.track("Main"))
for fp in one.needed([goal]):
    job = one.jobs[fp]
    right, other = held(first, fp)[1], held(others[0], fp)[1]
    if job["kind"] != "ours" or id(job) is None or render.arithmetic(job) or right is None or other is None or (np.array_equal(right, other) and not FORCE):
        continue
    if not all(np.array_equal(held(first, dep)[1], held(others[0], dep)[1]) for dep in job["deps"] if held(first, dep)[1] is not None):
        continue
    told += 1
    if told > 3:
        break
    asked = {**one.asks(job), "before": None}
    print(f"a chain fed the same: {len(job['devices'])} devices, {len(job['notes'] or [])} notes, {len(job['keys'])} keys")
    for k in range(1, len(job["devices"]) + 1):
        device = job["devices"][k - 1]
        with tempfile.TemporaryDirectory(prefix="stages-", dir=Path(sys.argv[1]).parent) as folder:
            took = [Path(folder) / f"{n}.npy" for n in range(3)]
            jobs = [{**asked, "devices": job["devices"][:k], "output": str(file)} for file in took]
            ends = [hosts.python(jobs[0]), hosts.python(jobs[1]), hosts.rust(jobs[2])]
            if bad := [str(end["failed"])[:120] for end in ends if "failed" in end]:
                print(f"  with {k}: {bad}")
                break
            itself, there = hosts.apart(took[0], took[1]), hosts.apart(took[0], took[2])
        about = [key for key in ("automated", "moves", "sidechain", "parallel", "rack", "mix", "switch") if device.get(key)]
        print(f"  with {k}, {device['name']} ({device['kind']}{', ' + ', '.join(about) if about else ''}): Python {itself:.0f} dB from itself, Rust {there:.0f} dB from it", flush=True)
PY
cd "$WORK/night" || exit 1
export PYTHONPATH="$WORK/night/src:$WORK/night:$WORK/night/scripts" ZPKT_RUST_HOST="$WORK/target/release/zpkt-seat"
export ZPKT_DATA_DIR="$WORK/data-rust"
ZPKT="$WORK/target/release/zpkt"
"$PY" - "$WORK" <<'PY'
import re, sys
from pathlib import Path
import numpy as np
import daw_monkey
from zpkt.daw.model import Project

work = Path(sys.argv[1])
song = Project.load(work / "song")
line = daw_monkey.edit(np.random.default_rng(5), song, [])
(work / "edit").write_text(line)
shown = line
for name in sorted((t["name"] for t in song.tracks), key=len, reverse=True):
    shown = shown.replace(name, "TRACK")
print("the edit:", re.sub(r"[^\x20-\x7e]", "?", shown)[:160])
print("tempo track:", bool(song.data.get("tempo_changes")), "; stretched clips:", sum(bool(c.get("stretch")) for t in song.tracks for c in t["clips"]))
PY
echo "Main.pan=0" > "$WORK/as-is"
one() { "$@" > "$WORK/one.txt" 2>&1 || { echo "it failed:"; tail -2 "$WORK/one.txt" | sed "s#$WORK##g" | cut -c1-300; }; }
for what in as-is edit; do
  echo "######## $what, $(date +%T), $(load)"
  for who in python python2 rust1 rust2 kept; do rm -rf "$WORK/$who"; cp -R "$WORK/song" "$WORK/$who"; done
  (unset ZPKT_DAW_RUST; one "$PY" -m zpkt.cli daw render "$WORK/python" --all-ours --on-its-own --variant "$(cat "$WORK/$what")")
  # python2: Python with Rust's own devices (EQ, compressor, stretched clips) in place of numpy's and scipy's.
  (unset ZPKT_DAW_RUST; export ZPKT_DSP="$(ls "$WORK"/target/release/libzpkt_dsp.dylib "$WORK"/target/release/libzpkt_dsp.so 2>/dev/null | head -1)"
   one "$PY" -m zpkt.cli daw render "$WORK/python2" --all-ours --on-its-own --variant "$(cat "$WORK/$what")")
  export ZPKT_DAW_RUST=on
  one "$ZPKT" daw render "$WORK/rust1" --all-ours --on-its-own --variant "$(cat "$WORK/$what")"
  one "$ZPKT" daw render "$WORK/rust2" --all-ours --on-its-own --variant "$(cat "$WORK/$what")"
  if [ $what = edit ]; then
    one env ZPKT_DAW_KEEP=on "$ZPKT" daw render "$WORK/kept" --all-ours
    log="$WORK/data-rust/daw/keep.log"
    for _ in $(seq 240); do grep -q "warm:" "$log" 2>/dev/null && break; sleep 1; done
    one env ZPKT_DAW_KEEP=on "$ZPKT" daw render "$WORK/kept" --all-ours --variant "$(cat "$WORK/$what")"
    "$ZPKT" daw keep --stop > /dev/null 2>&1
    copies="$WORK/kept"
  else copies=""; fi
  "$PY" "$WORK/stages.py" "$WORK/$what" "$WORK/python" "$WORK/rust1" "$WORK/rust2" "$WORK/python2" $copies 2>&1 | sed "s#$WORK##g" | tail -60
  [ -n "$copies" ] || { echo "against Python with Rust's own devices:"; "$PY" "$WORK/stages.py" "$WORK/$what" "$WORK/python2" "$WORK/rust1" 2>&1 | sed "s#$WORK##g" | tail -30; }
done
echo "done, $(date +%T)"
