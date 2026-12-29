#!/bin/bash
# at most 20 minutes
# How fast does Surge XT's engine render the made-up notes of script 70 on this Mac, without a plug-in host? It clones
# github.com/surge-synthesizer/surge with its submodules into /tmp/zpkt-synths and builds the engine there with this Mac's
# clang and cmake. It installs nothing, plays nothing aloud, reads no song, and uses no graphics processor. The folder
# goes at 7 AM.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK=/tmp/zpkt-synths S="$HERE/synths"
export PATH="$PATH:/opt/homebrew/bin"
for t in clang++ cmake; do command -v $t >/dev/null || { echo "$t: not here"; exit 1; }; done
mkdir -p "$WORK" && cd "$WORK" || exit 1
echo "$(sysctl -n machdep.cpu.brand_string), $(cmake --version | head -1), load $(sysctl -n vm.loadavg)"
[ -d surge ] || git clone -q --depth 1 https://github.com/surge-synthesizer/surge || exit 1
git -C surge submodule update -q --init --recursive --depth 1 2>&1 | tail -2
git -C surge log -1 --format='surge %h %cd'
rm -rf build-surge && cp -R "$S" build-surge && cd build-surge && chmod +x ./*.sh || exit 1
B="$WORK/build"; mkdir -p "$B"
run() {
  P="$B/surge-$1/surge-bench"; [ -x "$P" ] || return
  echo "== $1, $(date +%T), load $(sysctl -n vm.loadavg)"
  for c in "plain" "chord unison=1" "chord unison=8" "chord" "tail" "chord osc=8 unison=1" "chord osc=8 unison=8" "chord osc=8" "chord osc=0"; do
    ./best.sh "$P" 3 $c --seconds=20
  done
}
./surge.sh "$WORK/surge" "$B/surge-o3" "" && run o3
P="$B/surge-o3/surge-bench"
[ -x "$P" ] && for c in plain chord tail; do
  "$P" $c --seconds=20 --test=snap --at=5.03
  "$P" $c --seconds=20 --test=edit --at=8
  "$P" $c --seconds=20 --test=edit --at=8 --seeded=1
done
./surge.sh "$WORK/surge" "$B/surge-fast" "-mcpu=native -ffast-math" && run fast
echo "done, $(date +%T)"
