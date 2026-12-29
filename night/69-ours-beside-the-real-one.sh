#!/bin/bash
# at most 9 minutes
# Our own distortion beside COLDFIRE, for each setting: how far apart they are, and how long both take. It builds ours
# from night/drive (Rust, no packages to fetch) into /tmp/zpkt-coldfire, plays the copies of the songs' sounds and test
# sounds through both, not aloud, and prints numbers. Three parts are fitted again first. It changes no song, project or preset, and uses no graphics processor.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 25 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:$PATH" CARGO_TARGET_DIR="$WORK/target"
command -v cargo >/dev/null || { echo "there is no cargo here"; exit 1; }
(cd "$HERE/drive" && cargo build --release --offline --locked --examples 2>&1 | tail -3)
sysctl -n machdep.cpu.brand_string; uptime
export OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
rm -f "$WORK"/found-2B.json "$WORK"/found-7B.json "$WORK"/found-9A.json
for part in 2B 7B 9A; do "$PY" "$HERE/coldfire_fit.py" fit $part > "$WORK/fit-$part.txt" 2>&1 & done; wait
cut -c1-600 "$WORK/fit-2B.txt" "$WORK/fit-7B.txt" "$WORK/fit-9A.txt"
for k in 0 1 2 3 7 4 11 9 12; do "$PY" "$HERE/coldfire_beside.py" "$WORK/target/release/examples/play" $k 2>&1 | cut -c1-900 | tail -14; done | head -c 25000
echo "done"
