#!/bin/bash
# at most 15 minutes
# What would Vital or Surge XT gain on patches like those of the songs? First it takes the effects out of copies of the
# songs' Serum 2 patches, to see what the effects cost and what the voices cost. Then Serum's own first patch, Vital and
# Surge XT render the same made-up notes with as many oscillators, filters and voices. Nothing sounds aloud. It changes no
# song, project or preset and prints no name of a song, a track or a preset. It builds in /tmp/zpkt-synths, from the two
# synths' source that scripts 70 and 71 put there. It installs nothing and uses no graphics processor.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-synths PY="${PY:-$MAIN/.venv/bin/python}" S="$HERE/synths" B=/tmp/zpkt-synths/build
export PATH="$PATH:/opt/homebrew/bin"
echo "load $(sysctl -n vm.loadavg), $(date +%T)"
(cd "$MAIN" && ZPKT_EDIT_MODEL_SHADOW=false PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$HERE/../src" "$PY" "$S/serum_parts.py" 2>&1 | cut -c1-800)
[ -d "$WORK/vital" ] && [ -d "$WORK/surge" ] || { echo "the synths' source is not there: scripts 70 and 71 put it there"; exit 1; }
echo "######## Vital and Surge XT, $(date +%T)"
rm -rf "$WORK/build-73" && cp -R "$S" "$WORK/build-73" && cd "$WORK/build-73" && chmod +x ./*.sh || exit 1
./vital.sh "$WORK/vital" "$B/vital-fast" "-O3 -mcpu=native -flto=thin -ffast-math" "-framework Accelerate" 2>&1 | head -12 | cut -c1-300
./surge.sh "$WORK/surge" "$B/surge-fast" "-mcpu=native -ffast-math"
for c in "oscs=1 unison=1 filters=0" "oscs=1 unison=1 filters=2" "oscs=3 unison=1 filters=0" "oscs=3 unison=1 filters=2" "oscs=3 unison=2 filters=2" "oscs=3 unison=2 filters=2 poly=16"; do
  ./best.sh "$B/vital-fast/vital-bench" 3 mixed $c --seconds=12
  ./best.sh "$B/surge-fast/surge-bench" 3 mixed $c --seconds=12
  ./best.sh "$B/surge-fast/surge-bench" 3 mixed osc=8 $c --seconds=12
done
echo "done, $(date +%T), load $(sysctl -n vm.loadavg)"
