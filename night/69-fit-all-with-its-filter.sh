#!/bin/bash
# at most 9 minutes
# Our own distortion now goes up to four times the rate and back by the same steep filter as COLDFIRE. So each part is
# fitted again, and ours is played beside the real one for each setting: how far apart are they, and how long do both take?
# It builds ours from night/drive (Rust, no packages to fetch) into /tmp/zpkt-coldfire, plays the copies of the songs'
# sounds and test sounds through both, not aloud, and prints numbers. It changes no song, project or preset, and uses no
# graphics processor.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 25 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:$PATH" CARGO_TARGET_DIR="$WORK/target"
command -v cargo >/dev/null || { echo "there is no cargo here"; exit 1; }
(cd "$HERE/drive" && cargo build --release --offline --locked --examples 2>&1 | tail -3)
sysctl -n machdep.cpu.brand_string; uptime
export OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
"$PY" "$HERE/coldfire_fit.py" staircase 9B 2>&1 | cut -c1-2500
mkdir -p "$WORK/found-before"; mv "$WORK"/found-*.json "$WORK/found-before/"
PARTS="0A 1A 2A 2B 3A.3 7A.3 7B 4B 9A 9B 12A 12B"
for part in $PARTS; do nice -n 10 "$PY" "$HERE/coldfire_fit.py" fit $part > "$WORK/fit-$part.txt" 2>&1 & done
for _ in $(seq 1 36); do [ -z "$(jobs -r)" ] && break; sleep 10; done
for part in $PARTS; do cut -c1-330 "$WORK/fit-$part.txt" | head -c 2200; done
for k in 0 1 2 3 7 4 11 9 12; do "$PY" "$HERE/coldfire_beside.py" "$WORK/target/release/examples/play" $k 2>&1 | tail -12; done | cut -c1-420 | head -c 9000
"$PY" "$HERE/coldfire_beside.py" chain "$WORK/target/release/examples/play" 2 3 2>&1 | tail -4
echo "done"
