#!/bin/bash
# at most 30 minutes
# The end of the night's training. All runs are judged again by the same code from their kept answers to the 200 choosing
# messages. The best one by the rule in night/choose.py, and Gemini's version beside it, then take the hidden test of 100
# invented messages. That happens once: a second start of this script refuses. It prints counts and message numbers only.
# Please show all of its output (about 10 KB): the task that wrote this can read only what is shown.
set -u
N="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(dirname "$N")"; MAIN="$(cd "$N" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
export PATH="$PATH:/opt/homebrew/bin" PYTHONPATH="$ROOT/src:$ROOT"
K=/tmp/zpkt-night-answers; DONE="$MAIN/models/night-hidden-test-was-used"
[ -z "${ONLY_JUDGE:-}" ] && [ -e "$DONE" ] && { echo "the hidden test was used before: $(cat "$DONE")"; exit 3; }
umask 077
if [ -z "${ONLY_JUDGE:-}" ]; then
  # Our own form for the long answers kept a model from writing where a fade starts (fixed at 1:35 AM). So the three models
  # with long answers are asked the 200 once more. Their first answers stay beside the new ones.
  for NAME in v1 night-1 night-3-more; do
    MODEL="$MAIN/models/$NAME.gguf"; [ "$NAME" = v1 ] && MODEL="$MAIN/models/lfm3-zpkt-steps-v1-q4_k_m.gguf"
    [ -f "$K/$NAME-first.json" ] || cp "$K/$NAME-choose.json" "$K/$NAME-first.json"
    bash "$N/score.sh" choose "$NAME" "$MODEL" | grep -E "^####|^all |^seconds"
  done
fi
PLAIN="$(mktemp /tmp/zpkt-night-set.XXXXXX)"
trap 'rm -f "$PLAIN"' EXIT
trap 'exit 1' TERM INT
openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 -md sha256 -pass "file:/tmp/zpkt-night-keys/choose" -in "$N/choose.bin" -out "$PLAIN" || exit 1
echo "code: $(git rev-parse --short HEAD)"
"$MAIN/.venv/bin/python" "$N/choose.py" "$PLAIN" "$K" | tee /tmp/zpkt-night-choice || exit 1
[ -n "${ONLY_JUDGE:-}" ] && exit 0
W="$(sed -n 's/^winner: //p' /tmp/zpkt-night-choice)"
[ -f "$MAIN/models/$W.gguf" ] || { echo "no model for the winner “$W”: the hidden test isn't used"; exit 3; }
SHORT=""; case "$W" in *short*) SHORT=--short;; esac
date "+%F %T, $W and v1" > "$DONE"
bash "$N/score.sh" hidden v1 "$MAIN/models/lfm3-zpkt-steps-v1-q4_k_m.gguf"
bash "$N/score.sh" hidden "$W" "$MAIN/models/$W.gguf" $SHORT
