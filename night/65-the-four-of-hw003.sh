#!/bin/bash
# at most 5 minutes
# How each COLDFIRE is wired up, and what the parts that HW003 uses do to noise and to sines. It works on the copies in
# /tmp/zpkt-coldfire, plays nothing aloud, and changes no song, project or preset.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 27 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
"$PY" "$HERE/coldfire.py" facts 2>&1 | cut -c1-1700 | head -c 13000
"$PY" "$HERE/coldfire.py" shapes 0A 1A 2A 2B 3A 2>&1 | cut -c1-600 | head -c 14000
