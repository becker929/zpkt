#!/bin/bash
# at most 15 minutes
# Does a small model that guesses ahead (DFlash2, models/night-dflash2) make the trained one quicker? The same model, the
# same 200 invented messages, with and without it. Prints the server's times, how many guesses were right, and in how many
# messages the answer is the same. Counts only.
set -u
N="$(cd "$(dirname "$0")" && pwd)"; M="$(cd "$N" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")/models"
export PATH="$PATH:/opt/homebrew/bin"
D="$M/night-dflash2/LFM3-1.7B-DFlash2-BF16.gguf"
S="${ZPKT_LLAMA_SERVER:-$(command -v llama-server)}"
for one in /tmp/zpkt-llama*/build/bin/llama-server; do [ -x "$one" ] && S="$one"; done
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
