#!/bin/bash
# at most 8 minutes
# How do the numbers of our own models go with COLDFIRE's drive? For the rectifier, the transformer and the wavefolder it turns
# the drive of a copy from 0 to 1, plays made-up test sounds and a second of its song's sound through it, not aloud, and fits
# our models. It works in /tmp/zpkt-coldfire only, changes no song, project or preset, and uses no graphics processor.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 10 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
export OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
trap 'kill $(jobs -p) 2>/dev/null' EXIT
trap 'exit 1' TERM INT
PARTS="0A 1A 2B"
for part in $PARTS; do nice -n 10 "$PY" "$HERE/coldfire_fit.py" laws $part > "$WORK/laws-$part.txt" 2>&1 & done
for _ in $(seq 1 42); do [ -z "$(jobs -r)" ] && break; sleep 10; done
for part in $PARTS; do cut -c1-300 "$WORK/laws-$part.txt" | tail -13; done
echo "done"
