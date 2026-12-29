#!/bin/bash
# at most 5 minutes
# The crash once more: its wrap now works at twice the rate, and the fit no longer stops on a missing number. Then ours beside
# the real one for that one setting, with the time both take. It builds ours from night/drive (Rust, no packages to fetch) into
# /tmp/zpkt-coldfire, plays the copies of the songs' sounds and test sounds through both, not aloud, and prints numbers. It
# keeps no clips, changes no song, project or preset, and uses no graphics processor.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 8 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:$PATH" CARGO_TARGET_DIR="$WORK/target"
command -v cargo >/dev/null || { echo "there is no cargo here"; exit 1; }
(cd "$HERE/drive" && cargo build --release --offline --locked --examples 2>&1 | tail -3)
uptime
export OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
for part in 9A 9B; do rm -f "$WORK/found-$part.json"; nice -n 10 "$PY" "$HERE/coldfire_fit.py" fit $part > "$WORK/fit-$part.txt" 2>&1 & done
for _ in $(seq 1 24); do [ -z "$(jobs -r)" ] && break; sleep 8; done
for part in 9A 9B; do cut -c1-900 "$WORK/fit-$part.txt" | head -c 2500; done
"$PY" "$HERE/coldfire_beside.py" "$WORK/target/release/examples/play" 9 2>&1 | tail -12 | cut -c1-420
echo "done"
