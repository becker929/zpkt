#!/bin/bash
# at most 15 minutes, likely 7
# Our trained LFM3 (models/night-3-more.gguf, on this Mac) against DeepSeek V4.1 Flash (openrouter.ai) on the same invented messages:
# the 100 that chose between LFM3 models, 75 open ones and 78 everyday ones. Those 253 messages and the invented songs they are
# about go to OpenRouter and to one of three hosts. Nothing of the user's does.
# It should cost about $0.50 and stops itself before $0.80. All agent runs together stay under $26.90, by the kept total.
# HEAD_KEY opens night/head.bin. The OpenRouter key is read from its file by the program itself and is never shown.
# About 12 KB of output: counts, message numbers and edits. Please show all of it.
set -u
: "${HEAD_KEY:?the key for night/head.bin is missing}"
. "$(dirname "$0")/agents-common.sh"
export PATH="$PATH:/opt/homebrew/bin"
MODEL="$MAIN/models/night-3-more.gguf"
[ -n "${STAND_IN:-}" ] || [ -f "$MODEL" ] || { echo "no model at $MODEL: nothing was asked"; exit 3; }
umask 077
"$PY" - "$WORK/spent.json" <<'PYTHON' || exit 1
import json, sys
from pathlib import Path

file = Path(sys.argv[1])  # the night ended with $25.38, also if its folder is gone since
held = json.loads(file.read_text())["dollars"] if file.is_file() else 0.0
file.write_text(json.dumps({"dollars": max(held, 25.383495)}))
print(f"spent before this run: ${max(held, 25.383495):.2f}")
PYTHON
PLAIN="$(mktemp "$WORK/set.XXXXXX")"
trap 'rm -f "$PLAIN"' EXIT
trap 'exit 1' TERM INT
openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 -md sha256 -pass env:HEAD_KEY -in "$NIGHT/night/head.bin" -out "$PLAIN" || exit 1
now start
"$PY" -m scripts.head_to_head --hidden "$PLAIN" --lfm3 "$MODEL" --most 0.8 --total 26.9 --spent "$WORK/spent.json" \
  --out "$WORK/head-to-head.json" ${STAND_IN:+--stand-in} 2>&1 | cut -c1-420
now end
