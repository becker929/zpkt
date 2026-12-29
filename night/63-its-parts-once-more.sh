#!/bin/bash
# at most 3 minutes
# The settings of each COLDFIRE that no host is told (night/61 ended before it had printed them), and the first half of
# the numbers of night/62. It plays nothing, and changes nothing outside /tmp/zpkt-coldfire.
# Please show all of its output in one go here, from its first line to its last: it is at most 24 KB, and the task that
# wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
"$PY" "$HERE/coldfire.py" hidden 2>&1 | cut -c1-6000 | head -c 12500
echo; echo "######## parts, 1"
head -c 11000 "$WORK/parts.txt"
