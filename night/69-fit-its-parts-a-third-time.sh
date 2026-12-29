#!/bin/bash
# at most 9 minutes
# A third time, since low passes had the wrong loudness: models of our own for the parts of COLDFIRE, fitted to what comes out of each for test sounds and one second of its
# song's sound. It works in /tmp/zpkt-coldfire only, plays nothing aloud, and changes no song, project or preset. The
# fits run side by side on the processor, politely, and use no graphics processor.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 25 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
export OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
trap 'kill $(jobs -p) 2>/dev/null' EXIT
trap 'exit 1' TERM INT
PARTS="0A 1A 2A 2B 3A 7A 7B 4B 9A 9B 12A 12B"
rm -f "$WORK"/found-*.json
"$PY" "$HERE/coldfire_fit.py" record $PARTS 2>&1 | cut -c1-300
for part in $PARTS; do nice -n 10 "$PY" "$HERE/coldfire_fit.py" fit $part > "$WORK/fit-$part.txt" 2>&1 & done
for _ in $(seq 1 47); do [ -z "$(jobs -r)" ] && break; sleep 10; done
for part in $PARTS; do cut -c1-1000 "$WORK/fit-$part.txt" | head -c 5000; done | head -c 25000
echo "done"
