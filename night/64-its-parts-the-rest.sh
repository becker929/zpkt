#!/bin/bash
# at most 1 minutes
# The second half of the numbers of night/62. It only reads a file in /tmp/zpkt-coldfire.
# Please show all of its output in one go here, on its own, from its first line to its last: it is at most 25 KB, and
# the task that wrote this can read only what is shown here, not an attached file.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
tail -c +11001 "$WORK/parts.txt" | head -c 25000
