#!/bin/bash
# at most 5 minutes
# What the parts that only lab_hw002_orig_short uses do to noise and to sines. It works on the copies in
# /tmp/zpkt-coldfire, plays nothing aloud, and changes no song, project or preset.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 27 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
"$PY" "$HERE/coldfire.py" shapes 7A 7B 4B 12A 12B 9A 9B 10A 10B 2>&1 | cut -c1-600 | head -c 27000
