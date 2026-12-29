#!/bin/bash
# at most 9 minutes
# The last three settings (crash, beatbox, and one spot in the kick group) looked at more closely: the steps of one part,
# measured with square waves, and three parts fitted again. Then ours beside the real one. It builds ours from night/drive
# (Rust, no packages to fetch) into /tmp/zpkt-coldfire, plays the copies of the songs' sounds and test sounds through both,
# not aloud, and prints numbers. It changes no song, project or preset, and uses no graphics processor.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 25 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:$PATH" CARGO_TARGET_DIR="$WORK/target"
command -v cargo >/dev/null || { echo "there is no cargo here"; exit 1; }
(cd "$HERE/drive" && cargo build --release --offline --locked --examples 2>&1 | tail -3)
sysctl -n machdep.cpu.brand_string; uptime
export OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
"$PY" "$HERE/coldfire_fit.py" staircase 9B 2>&1 | cut -c1-6000
PARTS="9A 12A 12B"
for part in $PARTS; do rm -f "$WORK/found-$part.json"; nice -n 10 "$PY" "$HERE/coldfire_fit.py" fit $part > "$WORK/fit-$part.txt" 2>&1 & done
for _ in $(seq 1 36); do [ -z "$(jobs -r)" ] && break; sleep 8; done
for part in $PARTS; do cut -c1-900 "$WORK/fit-$part.txt" | head -c 6000; done
for k in 9 12; do "$PY" "$HERE/coldfire_beside.py" "$WORK/target/release/examples/play" $k 2>&1 | tail -12; done | cut -c1-420 | head -c 5000
"$PY" "$HERE/coldfire_beside.py" chain "$WORK/target/release/examples/play" 2 3 2>&1 | tail -4
"$PY" "$HERE/coldfire_fit.py" spot 2 3 14
echo "done"
