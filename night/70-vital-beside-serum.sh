#!/bin/bash
# at most 12 minutes
# How fast does Vital's engine render made-up notes on this Mac, without a plug-in host, and how fast is Serum 2 with the
# same notes? It clones github.com/mtytel/vital into /tmp/zpkt-synths and builds its engine there with this Mac's clang.
# It installs nothing, plays nothing aloud, reads no song and saves no preset. It uses no graphics processor. The folder
# stays for scripts 71 to 79 and goes at 7 AM.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-synths PY="${PY:-$MAIN/.venv/bin/python}" S="$HERE/synths"
command -v clang++ >/dev/null || { echo "clang++: not here"; exit 1; }
mkdir -p "$WORK" && cd "$WORK" || exit 1
echo "$(sysctl -n machdep.cpu.brand_string), $(clang++ --version | head -1), load $(sysctl -n vm.loadavg)"
[ -d vital ] || git clone -q --depth 1 https://github.com/mtytel/vital || exit 1
git -C vital log -1 --format='vital %h %cd'
rm -rf build-src && cp -R "$S" build-src && cd build-src && chmod +x ./*.sh || exit 1
B="$WORK/build"; mkdir -p "$B"
./vital.sh "$WORK/vital" "$B/vital-as-it-is" "-O3" "-framework Accelerate" 2>&1 | head -12 | cut -c1-300
echo "lines changed: $(./patch.sh "$WORK/vital")"
./vital.sh "$WORK/vital" "$B/vital-o3" "-O3" "-framework Accelerate" 2>&1 | head -12 | cut -c1-300
./vital.sh "$WORK/vital" "$B/vital-native" "-O3 -mcpu=native -flto=thin" "-framework Accelerate" 2>&1 | head -12 | cut -c1-300
./vital.sh "$WORK/vital" "$B/vital-fast" "-O3 -mcpu=native -flto=thin -ffast-math" "-framework Accelerate" 2>&1 | head -12 | cut -c1-300
echo "######## speed, $(date +%T)"
for v in as-it-is o3 native fast; do
  P="$B/vital-$v/vital-bench"; [ -x "$P" ] || continue
  echo "== $v"
  for c in "plain" "chord osc_1_unison_voices=1" "chord osc_1_unison_voices=8" "chord" "tail" "warp"; do ./best.sh "$P" 3 $c --seconds=20; done
done
P="$B/vital-fast/vital-bench"
echo "== fast, draft settings and blocks"
for c in "chord oversampling=0" "chord oversampling=0 osc_1_unison_voices=2" "tail reverb_on=0 delay_on=0" "chord --block=32" "chord --block=128"; do ./best.sh "$P" 3 $c --seconds=20; done
echo "######## copies and edits, $(date +%T)"
P="$B/vital-o3/vital-bench"
for c in plain chord tail; do
  "$P" $c --seconds=20 --test=snap --at=5.03
  "$P" $c --seconds=20 --test=edit --at=8
  "$P" $c --seconds=20 --test=edit --at=8 --seeded=1
done
echo "######## Serum 2, $(date +%T), load $(sysctl -n vm.loadavg)"
PYTHONPATH="$HERE/../src" "$PY" "$S/serum_time.py" 20 2>&1 | tail -20 | cut -c1-500
echo "done, $(date +%T), load $(sysctl -n vm.loadavg)"
