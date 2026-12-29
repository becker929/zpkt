#!/bin/bash
# at most 20 minutes
# Do the installed plug-ins open in the Rust host and make the same sound as in Python's, and how fast are HW003's edits
# with each. It builds in a folder of its own in /tmp, and deletes it. It renders HW003 as `zpkt daw render` does, plays
# no sound, opens no Live, and ends `zpkt daw keep` before and after.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-rust-51
ended() { [ -x "$WORK/.venv/bin/zpkt" ] && (cd "$WORK" && .venv/bin/zpkt daw keep --stop >/dev/null 2>&1); rm -rf "$WORK"; }
trap ended EXIT
trap 'exit 1' TERM INT
rm -rf "$WORK" && mkdir -p "$WORK"
export PATH="$PATH:$HOME/.cargo/bin:/opt/homebrew/bin" CARGO_TARGET_DIR="$WORK/target" ZPKT_EDIT_MODEL_SHADOW=false
command -v cargo >/dev/null || { echo "cargo: not here"; exit 1; }
git -C "$MAIN" fetch -q origin rust-host && git -C "$MAIN" archive FETCH_HEAD | tar -x -C "$WORK"
git -C "$MAIN" rev-parse --short FETCH_HEAD
ln -s "$MAIN/.venv" "$WORK/.venv"
cd "$WORK" || exit 1
export PYTHONPATH="$WORK/src:$WORK:$WORK/scripts"
began=$(date +%s)
(cd zpkt-daw && cargo build --release --locked -p zpkt-host 2>&1 | tail -3)
RUST="$WORK/target/release/zpkt-seat"
[ -x "$RUST" ] || { echo "it did not build"; exit 1; }
echo "build: $(($(date +%s) - began)) s"
.venv/bin/zpkt daw keep --stop
echo "######## its own tests, with a toy plug-in made here"
(cd zpkt-daw && cargo test --release --locked -p zpkt-host 2>&1 | grep -E "^test result|FAILED|panicked" | head -20)
echo "######## each plug-in by itself, $(date +%T)"
ZPKT_RUST_HOST="$RUST" .venv/bin/python scripts/try_rust_host.py --minutes 7
for who in python rust; do
  echo "######## HW003's edits, plug-ins kept open by $who, $(date +%T)"
  if [ $who = rust ]; then export ZPKT_RUST_HOST="$RUST"; else unset ZPKT_RUST_HOST; fi
  .venv/bin/python scripts/time_edits.py song_HW003_drums kick --late "Kick bus" --kept --check -- --substitutes > "$WORK/$who.txt" 2>&1
  echo "ended with $?"
  grep -E "^->|from a render in one piece|^the keeper has|slower|at fault" "$WORK/$who.txt" | cut -c1-220
  sed -n '/^ the song   the place/,$p' "$WORK/$who.txt" | cut -c1-200
done
echo "done, $(date +%T)"
