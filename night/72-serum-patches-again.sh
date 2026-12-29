#!/bin/bash
# at most 15 minutes
# Again, since every patch ended Serum the first time: now each is opened as a render opens it.
# How fast is Serum 2 with the patches that Anthony's own songs have, and is it the unison, the filters or the effects that
# make it slow? He asked for this on December 28, 11:48 PM ("Time them"). It reads the saved Serum settings of the songs and
# opens copies of them in Serum. Made-up notes play into them, not aloud. It changes no song, project or preset, writes no
# file, and prints no name of a song, a track or a preset. It installs nothing and uses no graphics processor.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
PY="${PY:-$MAIN/.venv/bin/python}"
cd "$MAIN" || exit 1
echo "load $(sysctl -n vm.loadavg), $(date +%T)"
ZPKT_EDIT_MODEL_SHADOW=false PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$HERE/../src" "$PY" "$HERE/synths/song_serum.py" 2>&1 | cut -c1-300
echo "done, $(date +%T), load $(sysctl -n vm.loadavg)"
