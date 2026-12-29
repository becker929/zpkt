#!/bin/bash
# at most 9 minutes
# Once more, with what goes past a part taken into account. Our own distortion beside COLDFIRE, for each setting: how far apart they are, and how long both take. It builds ours
# from night/drive (Rust, no packages to fetch) into /tmp/zpkt-coldfire, plays the copies of the songs' sounds and test
# sounds through both, not aloud, and prints numbers. Most parts are fitted again first. It changes no song, project or preset, and uses no graphics processor.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 25 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:$PATH" CARGO_TARGET_DIR="$WORK/target"
command -v cargo >/dev/null || { echo "there is no cargo here"; exit 1; }
(cd "$HERE/drive" && cargo build --release --offline --locked --examples 2>&1 | tail -3)
sysctl -n machdep.cpu.brand_string; uptime
export OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
"$PY" "$HERE/coldfire_beside.py" gains 2>&1 | cut -c1-700
PARTS="2A 2B 3A 7A 7B 4B 9A"
"$PY" "$HERE/coldfire_fit.py" record $PARTS > "$WORK/record.txt" 2>&1 || tail -3 "$WORK/record.txt"
for part in $PARTS; do rm -f "$WORK/found-$part.json"; nice -n 10 "$PY" "$HERE/coldfire_fit.py" fit $part > "$WORK/fit-$part.txt" 2>&1 & done
for _ in $(seq 1 32); do [ -z "$(jobs -r)" ] && break; sleep 10; done
for part in $PARTS; do cut -c1-500 "$WORK/fit-$part.txt" | head -c 3000; done
for k in 0 1 2 3 7 4 11 9 12; do "$PY" "$HERE/coldfire_beside.py" "$WORK/target/release/examples/play" $k 2>&1 | cut -c1-700 | tail -12; done | head -c 12000
"$PY" "$HERE/coldfire_beside.py" chain "$WORK/target/release/examples/play" 2 3 2>&1 | tail -4
echo "done"
