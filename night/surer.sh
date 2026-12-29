#!/bin/bash
# Can wrong edits be told from right ones before they are made? night/surer.py on kept answers to the 200 choosing messages.
# Used by night/NN-*.sh:
#     bash night/surer.sh night-1-sure [night-2-short-sure ...]
# It asks no model. It prints counts only.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(dirname "$HERE")"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
export PATH="$PATH:/opt/homebrew/bin" PYTHONPATH="$ROOT/src:$ROOT"
umask 077; PLAIN="$(mktemp /tmp/zpkt-night-set.XXXXXX)"
trap 'rm -f "$PLAIN"' EXIT
trap 'exit 1' TERM INT
openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 -md sha256 -pass "file:/tmp/zpkt-night-keys/choose" -in "$HERE/choose.bin" -out "$PLAIN" || exit 1
FILES=(); for NAME in "$@"; do FILES+=("/tmp/zpkt-night-answers/$NAME-choose.json"); done
"$MAIN/.venv/bin/python" "$HERE/surer.py" "$PLAIN" "${FILES[@]}"
exit 0
