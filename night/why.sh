#!/bin/bash
# What the kept answers of a run got wrong on the 200 choosing messages, in kinds and numbers, and the numbers of its
# training log. Used by night/NN-*.sh:
#     bash night/why.sh night-1 [night-2-short ...]
# It asks no model. It prints no message, no name of a track and no training example.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(dirname "$HERE")"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
export PATH="$PATH:/opt/homebrew/bin" PYTHONPATH="$ROOT/src:$ROOT"
umask 077; PLAIN="$(mktemp /tmp/zpkt-night-set.XXXXXX)"
trap 'rm -f "$PLAIN"' EXIT
trap 'exit 1' TERM INT
openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 -md sha256 -pass "file:/tmp/zpkt-night-keys/choose" -in "$HERE/choose.bin" -out "$PLAIN" || exit 1
for NAME in "$@"; do
  LOG="$MAIN/.metal_bridge/logs/$NAME.log" KEPT="/tmp/zpkt-night-answers/$NAME-choose.json"
  echo "== $NAME: its training log"
  [ -f "$LOG" ] && grep -aE "^Step|val_exact|val_loss" "$LOG" | grep -avE "MSG:|GOLD:|PRED:" | cut -c1-110
  echo "== $NAME: not right on the 200, after the checks"
  [ -f "$KEPT" ] && "$MAIN/.venv/bin/python" "$HERE/why_wrong.py" "$PLAIN" "$KEPT"
done
exit 0
