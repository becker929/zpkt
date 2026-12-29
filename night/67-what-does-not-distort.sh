#!/bin/bash
# at most 4 minutes
# The parts of COLDFIRE that do not distort: its filters, color, mix and split, as clicks through them show. It works on
# the copies in /tmp/zpkt-coldfire, plays nothing aloud, and changes no song, project or preset.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 22 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
"$PY" "$HERE/coldfire.py" straight 2>&1 | cut -c1-1200 | head -c 22000
