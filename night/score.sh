#!/bin/bash
# Score one model on an encrypted set of invented messages. Used by night/NN-*.sh:
#     bash night/score.sh choose|hidden NAME MODEL [--short]
# It starts a llama-server of its own on port 8093 and ends it. It prints counts and message numbers, never a message. The
# answers stay in /tmp/zpkt-night-answers, for this user alone.
set -u
SET=$1 NAME=$2 MODEL=$3; shift 3
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(dirname "$HERE")"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
KEY=/tmp/zpkt-night-keys/$SET ANSWERS=/tmp/zpkt-night-answers
export PATH="$PATH:/opt/homebrew/bin" PYTHONPATH="$ROOT/src:$ROOT"
[ -s "$KEY" ] || { echo "no key for $SET yet: not scored"; exit 3; }
[ -f "$MODEL" ] || { echo "no model $MODEL: not scored"; exit 3; }
umask 077; mkdir -p "$ANSWERS"
PLAIN="$(mktemp /tmp/zpkt-night-set.XXXXXX)"
trap 'rm -f "$PLAIN"' EXIT
trap 'exit 1' TERM INT
openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 -md sha256 -pass "file:$KEY" -in "$HERE/$SET.bin" -out "$PLAIN" || exit 1
cd "$ROOT" || exit 1
echo "######## $NAME on $SET, $(date +%T)"
"$MAIN/.venv/bin/python" -m scripts.score_several "$PLAIN" --trained "$MODEL" --out "$ANSWERS/$NAME-$SET.json" "$@" | grep -vE "^ +[0-9]+ asked"
