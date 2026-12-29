#!/bin/bash
# at most 45 minutes
# Today's zpkt daw, in Python as main has it, before a day of work in it: on HW003 and on a heavier song, with the
# installed plug-ins. First the usual edits, timed and proved. Then random edits, each held against a render of the
# whole song in one piece. It needs about 5 GB of memory and 8 GB of disk free, and asks for both itself
# (it waits up to 20 minutes for the memory). It works on copies of the projects, with a data folder of its own, all in /tmp, and deletes them. It installs and builds nothing,
# plays no sound, opens no Live, and names no track.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-today-53 SONG="${SONG:-song_HW003_drums}" TRACK="${TRACK:-kick}" LATE="${LATE:-Kick bus}"
HEAVY="${HEAVY:-lab_hw002_orig_short}" PY="${PY:-$MAIN/.venv/bin/python}" EACH="${SECONDS_EACH:-360}"
today() { ZPKT_DATA_DIR="$WORK/data" "$WORK/zpkt" daw "$@"; }
ended() { [ -x "$WORK/zpkt" ] && today keep --stop >/dev/null 2>&1; rm -rf "$WORK"; }
load() { echo "load $(uptime | sed "s/.*averages*: *//"), $(ls "$MAIN/.metal_bridge/running" 2>/dev/null | wc -l | tr -d " ") trainings"; }
trap ended EXIT
trap 'exit 1' TERM INT
rm -rf "$WORK" && mkdir -p "$WORK/code" "$WORK/monkey"
export ZPKT_EDIT_MODEL_SHADOW=false
free=$(df -k /tmp | awk 'NR==2 {print int($4 / 1048576)}'); echo "disk: $free GB free"
[ "$free" -ge 8 ] || { echo "too little"; exit 1; }
git -C "$MAIN" fetch -q origin main rust-night || exit 1
git -C "$MAIN" archive origin/main | tar -x -C "$WORK/code"
echo "main: $(git -C "$MAIN" rev-parse --short origin/main)"
# Only the tests come from the other branch: what they test is main's.
git -C "$MAIN" archive origin/rust-night scripts/daw_monkey.py scripts/time_edits.py tests/daw/songs.py | tar -x -C "$WORK/code"
cd "$WORK/code" || exit 1
ln -s "$MAIN/.venv" .venv
export PYTHONPATH="$WORK/code/src:$WORK/code:$WORK/code/scripts"
printf '#!/bin/bash\nunset ZPKT_DAW_RUST ZPKT_PYTHON\nexec "%s" -m zpkt.cli "$@"\n' "$PY" > "$WORK/zpkt"; chmod +x "$WORK/zpkt"
"$PY" - "$WORK" "$SONG" "$HEAVY" <<'PY' || exit 1
import shutil, sys
from pathlib import Path
import zpkt
from zpkt.daw import memory, runs

work = Path(sys.argv[1])
print("runs main's code:", Path(zpkt.__file__).is_relative_to(work.resolve()) or Path(zpkt.__file__).is_relative_to(work))
import time
until = time.time() + 1200
while memory.unused() < 5 * 2**30 and time.time() < until:
    time.sleep(20)  # something else, such as a training, may be near its end
print(f"memory: {memory.unused() / 2**30:.1f} GB free of {memory.total() / 2**30:.0f}")
if memory.unused() < 3.5 * 2**30:
    sys.exit("too little: something else needs it now")
home = work / "data" / "daw"
home.mkdir(parents=True)
for name in ("trust.json", "plugins.json"):
    if (runs.home() / name).exists():
        shutil.copy(runs.home() / name, home / name)
for name, to in ((sys.argv[2], "one"), (sys.argv[3], "two")):
    skip = shutil.ignore_patterns("renders", "refs", "patch", "lab", "runs", "cache")
    shutil.copytree(runs.find(name).dir, work / to, ignore=skip)
PY
echo "######## the usual edits on HW003, $(date +%T), $(load)"
ZPKT_PROGRAM="$WORK/zpkt" ZPKT_DATA_DIR="$WORK/data" "$PY" scripts/time_edits.py "$WORK/one" "$TRACK" --late "$LATE" --kept -- --substitutes > "$WORK/one.txt" 2>&1
echo "ended with $?"
grep -E "^->|from a render in one piece|^the keeper has|slower|at fault|Error" "$WORK/one.txt" | sed "s#$WORK##g" | cut -c1-220
sed -n '/^ the song   the place/,$p' "$WORK/one.txt" | sed "s#$WORK##g" | cut -c1-200
rm -rf "$WORK/one/cache" "$WORK/one/renders"
for which in one two; do
  if [ $which = two ]; then  # 49 plug-ins: this one filled the Mac's memory once
    "$PY" -c 'import sys; from zpkt.daw import memory; sys.exit(memory.unused() < 6 * 2**30)' || { echo "song two: skipped, under 6 GB of memory free"; break; }
  fi
  echo "######## random edits, song $which, $(date +%T), $(load)"
  ZPKT_DATA_DIR="$WORK/data" TMPDIR="$WORK/monkey" "$PY" scripts/daw_monkey.py --kept --project "$WORK/$which" --songs 1 \
    --edits 60 --seed 5 --seconds "$EACH" --program "$WORK/zpkt" 2>&1 | tail -30 | cut -c1-260
  rm -rf "$WORK/$which/cache" "$WORK/$which/renders" "$WORK/monkey"/*
done
echo "done, $(date +%T)"
