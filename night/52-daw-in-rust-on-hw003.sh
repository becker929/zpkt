#!/bin/bash
# at most 60 minutes
# zpkt daw as one Rust program, on HW003 with the installed plug-ins: first the same edits timed with Python and with
# Rust, then random edits by Rust, each held against Python's render. It needs about 5 GB of memory and 8 GB of disk
# free, and asks for both itself (it waits up to 20 minutes for the memory). It works on copies of the project, with data folders of its own, all in /tmp, and
# deletes them. It plays no sound, opens no Live, and names no track.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-rust-52 SONG="${SONG:-song_HW003_drums}" TRACK="${TRACK:-kick}" LATE="${LATE:-Kick bus}"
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
import shutil, sys
from pathlib import Path
from zpkt.daw import memory, runs

song, work = runs.find(sys.argv[1]), Path(sys.argv[2])
import time
until = time.time() + 1200
while memory.unused() < 5 * 2**30 and time.time() < until:
    time.sleep(20)  # something else, such as a training, may be near its end
print(f"memory: {memory.unused() / 2**30:.1f} GB free of {memory.total() / 2**30:.0f}")
if memory.unused() < 3.5 * 2**30:
    sys.exit("too little: something else needs it now")
for who in ("python", "rust", "monkey"):
    skip = shutil.ignore_patterns("renders", "refs", "patch", "lab", "runs", "cache")
    shutil.copytree(song.dir, work / who, ignore=skip)
    home = work / f"data-{who}" / "daw"
    home.mkdir(parents=True)
    for name in ("trust.json", "plugins.json"):
        if (runs.home() / name).exists():
            shutil.copy(runs.home() / name, home / name)
PY
for who in python rust; do
  echo "######## the same edits, by $who, $(date +%T), $(load)"
  if [ $who = rust ]; then export ZPKT_DAW_RUST=on ZPKT_PROGRAM="$WORK/target/release/zpkt"; fi
  ZPKT_DATA_DIR="$WORK/data-$who" "$PY" scripts/time_edits.py "$WORK/$who" "$TRACK" --late "$LATE" --kept --check -- --substitutes > "$WORK/$who.txt" 2>&1
  echo "ended with $?"
  grep -E "^->|from a render in one piece|^the keeper has|slower|at fault|^warm|Error" "$WORK/$who.txt" | sed "s#$WORK##g" | cut -c1-220
  sed -n '/^ the song   the place/,$p' "$WORK/$who.txt" | sed "s#$WORK##g" | cut -c1-200
  rm -rf "$WORK/$who/cache" "$WORK/$who/renders"
done
unset ZPKT_DAW_RUST ZPKT_PROGRAM
for seed in 1 2; do
  echo "######## random edits, seed $seed, $(date +%T), $(load)"
  ZPKT_DATA_DIR="$WORK/data-monkey" TMPDIR="$WORK" "$PY" scripts/daw_monkey.py --kept --project "$WORK/monkey" --songs 1 \
    --edits 60 --seed $seed --seconds "${SECONDS_EACH:-540}" --program "$WORK/target/release/zpkt" 2>&1 | tail -30 | cut -c1-260
done
echo "done, $(date +%T)"
