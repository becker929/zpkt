#!/bin/bash
# at most 3 minutes
# The settings of each Dist COLDFIRE in HW003 and lab_hw002_orig_short that no host is told, such as its routing: they
# are read from what the songs keep for it, in the copies that night/60 made in /tmp/zpkt-coldfire. Then the numbers of
# night/60 for the four in HW003 once more. It plays nothing, and changes nothing outside that folder.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
"$PY" "$HERE/coldfire.py" hidden 2>&1 | cut -c1-7000 | head -c 15000
echo; echo "######## tones of night/60, HW003"
sed -n '/^== #0/,/^== #4/p' "$WORK/probe.txt" | grep -Ev "^twice|^left|^silence|^(50|200|1000|5000) (-60|-40)|times real time" | cut -c1-420 | head -c 13000
