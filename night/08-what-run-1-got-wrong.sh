#!/bin/bash
# at most 3 minutes
# What the kept answers of run 1 got wrong on the 200 choosing messages, in kinds and numbers, and the numbers of its
# training log. It asks no model and uses no graphics processor, so it can run beside a training, right away.
# Please show all of its output (about 8 KB): the task that wrote this can read only what is shown.
# It prints no message, no name of a track and no training example.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(dirname "$HERE")"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
export PATH="$PATH:/opt/homebrew/bin" PYTHONPATH="$ROOT/src:$ROOT"
echo "== the log of run 1"
grep -aE "^Step|val_exact|val_loss" "$MAIN/.metal_bridge/logs/night-1.log" | grep -avE "MSG:|GOLD:|PRED:" | cut -c1-150
umask 077; PLAIN="$(mktemp /tmp/zpkt-night-set.XXXXXX)"
trap 'rm -f "$PLAIN"' EXIT
trap 'exit 1' TERM INT
openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 -md sha256 -pass "file:/tmp/zpkt-night-keys/choose" -in "$HERE/choose.bin" -out "$PLAIN" || exit 1
echo "== run 1 on the 200, after the checks"
"$MAIN/.venv/bin/python" "$HERE/why_wrong.py" "$PLAIN" /tmp/zpkt-night-answers/night-1-choose.json
