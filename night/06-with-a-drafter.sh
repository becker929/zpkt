#!/bin/bash
# at most 40 minutes
# Does a small model that guesses ahead (DFlash2, models/night-dflash2) make the trained one quicker? The same model, the
# same 200 invented messages, with and without it. Prints the server's times, how many guesses were right, and in how many
# messages the answer is the same. Counts only. The llama-server that is installed doesn't know this drafter, so the
# official llama.cpp is built in /tmp/zpkt-llama, which stays for the next script and goes in the morning.
# First it shows what runs 1 and 2 got wrong on the 200, in kinds and numbers (night/why.sh).
# Please show all of its output (about 20 KB): the task that wrote this can read only what is shown.
set -u
N="$(cd "$(dirname "$0")" && pwd)"; M="$(cd "$N" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")/models"
bash "$N/why.sh" night-1 night-2-short
# Runs 1 and 2 answer once more, and this time how sure they were of each token is kept. Then: does that tell wrong edits
# from right ones? (Counts only.)
bash "$N/score.sh" choose night-1-sure "$M/night-1.gguf" --sure | grep -E "^####|server's times|^all "
bash "$N/score.sh" choose night-2-short-sure "$M/night-2-short.gguf" --short --sure | grep -E "^####|server's times|^all "
bash "$N/surer.sh" night-1-sure night-2-short-sure
export PATH="$PATH:/opt/homebrew/bin"
D="$M/night-dflash2/LFM3-1.7B-DFlash2-BF16.gguf"
S="${ZPKT_LLAMA_SERVER:-$(command -v llama-server)}"
L=/tmp/zpkt-llama
if ! "$S" --help 2>&1 | grep -q draft-dflash2; then
  command -v cmake >/dev/null || { echo "cmake is not here, so nothing was built"; exit 3; }
  if [ ! -x $L/build/bin/llama-server ]; then
    U=https://github.com/ggml-org/llama.cpp
    T=$(git ls-remote --tags $U | grep -oE 'refs/tags/v?1\.2\.[0-9]+$' | sed 's#refs/tags/##' | sort -V | tail -1)
    echo "llama.cpp ${T:-default branch}"
    rm -rf $L; git clone -q --depth 1 ${T:+--branch "$T"} $U $L || exit 1
    git -C $L log -1 --format='%h %cd'
    (cmake -S $L -B $L/build -DCMAKE_BUILD_TYPE=Release -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF && cmake --build $L/build --target llama-server -j 8) >$L/log 2>&1 \
      || { tail -15 $L/log; exit 1; }
  fi
  S=$L/build/bin/llama-server
fi
"$S" --version 2>&1 | head -2
[ -f "$D" ] || { echo "no drafter at $D"; exit 3; }
"$S" --help 2>&1 | grep -q draft-dflash2 || { echo "this llama-server doesn't know draft-dflash2"; exit 3; }
MODEL="$M/night-1.gguf"; [ -f "$MODEL" ] || MODEL="$M/lfm3-zpkt-steps-v1-q4_k_m.gguf"
export ZPKT_LLAMA_SERVER="$S"
only() { grep -E "^####|server's times|^seconds|^single|^all "; }
bash "$N/score.sh" choose without-drafter "$MODEL" | only
ZPKT_LLAMA_MORE="-md $D --spec-type draft-dflash2 --spec-draft-n-max 15" bash "$N/score.sh" choose with-drafter "$MODEL" | only
python3 - <<'PY'
import json
one, two = (json.load(open(f"/tmp/zpkt-night-answers/{n}-choose.json"))["trained"] for n in ("without-drafter", "with-drafter"))
print("the same answer in", sum(a["answer"] == b["answer"] for a, b in zip(one, two)), "of", len(one))
PY
