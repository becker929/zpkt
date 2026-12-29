#!/bin/bash
# at most 10 minutes
# What does the plug-in Dist COLDFIRE do at the settings that HW003 and lab_hw002_orig_short have? It copies the two
# projects to /tmp/zpkt-coldfire, renders the copies there, prints the settings of each COLDFIRE, and plays test tones
# through it. It plays nothing aloud and changes no song, project or preset. The folder stays for the next scripts (61
# to 69) and goes at 7 AM. It uses no graphics processor.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-coldfire PY="${PY:-$MAIN/.venv/bin/python}"
export ZPKT_EDIT_MODEL_SHADOW=false PYTHONPATH="$HERE/../src:$HERE/../scripts" COLDFIRE_HOME="$WORK"
(umask 077; mkdir -p "$WORK/data/daw")
cd "$MAIN" || exit 1
BOOK=$("$PY" -c 'from zpkt.daw import runs; print(runs.home())') || exit 1
export COLDFIRE_BOOK="$BOOK/projects.json" ZPKT_DATA_DIR="$WORK/data"
began=$(date +%s)
"$PY" "$HERE/coldfire.py" capture ${SONGS:-song_HW003_drums lab_hw002_orig_short} 2>&1 | tail -40 | cut -c1-600
echo "######## settings, after $(($(date +%s) - began)) s"
"$PY" "$HERE/coldfire.py" settings > "$WORK/settings.txt" 2>&1; cut -c1-9000 "$WORK/settings.txt"
echo "######## test tones, after $(($(date +%s) - began)) s"
"$PY" "$HERE/coldfire.py" probe > "$WORK/probe.txt" 2>&1; cut -c1-700 "$WORK/probe.txt" | head -c 24000
echo "done, after $(($(date +%s) - began)) s"
