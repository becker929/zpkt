#!/bin/bash
# at most 5 minutes
# Keeps ten short clips of kicks to compare by ear: COLDFIRE and our own distortion, on the same eight seconds, equally loud.
# They go into ~/zpkt-listen/coldfire, with the fits' numbers beside them, and stay there after 7 AM (the card of 12:17 AM
# is about these files). The names hold no song. It plays nothing aloud, changes no song, project or
# preset, and uses no graphics processor.
# Please show all of its output in one go here, from its first line to its last: it is at most 20 KB, and the task that
# wrote this can read only what is shown here.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:$PATH" CARGO_TARGET_DIR="$WORK/target"
command -v cargo >/dev/null || { echo "there is no cargo here"; exit 1; }
(cd "$HERE/drive" && cargo build --release --offline --locked --examples 2>&1 | tail -3)
export OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
"$PY" "$HERE/coldfire_clips.py" "$WORK/target/release/examples/play" "$HOME/zpkt-listen/coldfire" 2>&1 | cut -c1-900
ls -l "$HOME/zpkt-listen/coldfire"
echo "done"
