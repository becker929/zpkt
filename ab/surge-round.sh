#!/bin/bash
# at most 20 minutes
# A listening round: one Serum 2 patch of Anthony's songs against a remake in Surge XT. It builds Surge XT's engine in
# /tmp/zpkt-synth-ab from github.com/surge-synthesizer/surge, with this Mac's clang and cmake. Then it opens copies of the
# songs' Serum 2 patches, plays the songs' own notes into them, not aloud, and turns Surge's knobs until it sounds alike.
# The nearest patch becomes one new round on the app's /rounds/ page, with a notification to the phone. It changes no
# song, project or preset, installs nothing, and prints numbers only: no name of a song, a track or a preset. It runs
# with low priority on three cores. The sounds and Surge's source go at the end; the round and the
# built engine (11 MB) stay.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-synth-ab PY="${PY:-$MAIN/.venv/bin/python}" AT=3e06b219456d36783dfb8d9a384735d9a1a2d806
export PATH="$PATH:/opt/homebrew/bin" JOBS=3 TARGET=surge-server
for t in clang++ cmake; do command -v $t >/dev/null || { echo "$t: not here"; exit 1; }; done
free=$(df -k /tmp | awk 'NR==2{print $4}')
[ "$free" -gt 4000000 ] || { echo "less than 4 GB of disk free: nothing was done"; exit 1; }
renice -n 15 $$ >/dev/null
mkdir -p "$WORK/sounds" && chmod 700 "$WORK" && cd "$WORK" || exit 1
trap 'rm -rf "$WORK/sounds"' EXIT
trap 'exit 1' TERM INT
echo "start $(date +%T), load $(sysctl -n vm.loadavg)"
if [ ! -x surge-server ]; then
  rm -rf surge build code && git init -q surge && git -C surge remote add origin https://github.com/surge-synthesizer/surge || exit 1
  git -C surge fetch -q --depth 1 origin "$AT" && git -C surge checkout -q FETCH_HEAD || exit 1
  git -C surge submodule update -q --init --recursive --depth 1 || exit 1
  git -C surge log -1 --format="surge %h, %cs"
  cp -R "$HERE/../night/synths" code && chmod +x code/*.sh
  code/surge.sh "$WORK/surge" "$WORK/build" "-mcpu=native -ffast-math" || exit 1
  mv build/surge-server surge-server && rm -rf surge build build.log code  # 1.3 GB
  echo "built, $(date +%T)"
fi
cd "$MAIN" || exit 1
ZPKT_EDIT_MODEL_SHADOW=false PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$HERE/../src" \
  "$PY" "$HERE/../night/synths/surge_ab.py" "$WORK/surge-server" "$WORK/sounds" 2>&1 | cut -c1-400
folder="$(cat "$WORK/sounds/round.txt" 2>/dev/null)"
if [ -n "$folder" ]; then
  # The check names the versions, so only its verdict is shown.
  "$PY" "$HERE/../agent/skills/listening-rounds/scripts/check_round.py" "$folder" >/dev/null 2>&1 \
    && echo "the round's check: passed" || echo "the round's check: FAILED"
fi
echo "end $(date +%T), load $(sysctl -n vm.loadavg)"
