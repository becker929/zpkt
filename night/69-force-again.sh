#!/bin/bash
# at most 9 minutes
# The kick groups' force and wavefolder parts, fitted again with what the last run showed. And the harmonics of each part. Our own distortion beside COLDFIRE, for each setting: how far apart they are, and how long both take. It builds ours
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
"$PY" "$HERE/coldfire_fit.py" record 2B 7B
PARTS="3A.3 7A.3 2B 7B"
rm -f "$WORK/found-2B.json" "$WORK/found-7B.json"
for part in $PARTS; do nice -n 10 "$PY" "$HERE/coldfire_fit.py" fit $part > "$WORK/fit-$part.txt" 2>&1 & done
"$PY" "$HERE/coldfire_fit.py" spectra 2B 7B 12A 12B 9A 9B 4B 1A 2>&1 | cut -c1-190 | head -c 17500
wait
for part in $PARTS; do cut -c1-420 "$WORK/fit-$part.txt"; done
for k in 2 3 7; do "$PY" "$HERE/coldfire_beside.py" "$WORK/target/release/examples/play" $k 2>&1 | cut -c1-700 | tail -12; done | cut -c1-420 | head -c 6000
"$PY" "$HERE/coldfire_beside.py" chain "$WORK/target/release/examples/play" 2 3 2>&1 | tail -4
echo "done"
