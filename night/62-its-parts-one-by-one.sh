#!/bin/bash
# at most 6 minutes
# What does each part of Dist COLDFIRE do, at the settings that HW003 and lab_hw002_orig_short have? Test tones go
# through one part of it at a time, with the others switched off for this run only. It works on the copies of night/60
# in /tmp/zpkt-coldfire, plays nothing aloud, and changes no song, project or preset.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/coldfire-common.sh"
"$PY" "$HERE/coldfire.py" parts > "$WORK/parts.txt" 2>&1; cut -c1-700 "$WORK/parts.txt" | head -c 26000
