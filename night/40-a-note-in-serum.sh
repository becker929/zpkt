#!/bin/bash
# at most 12 minutes
# How soon is one changed note in Serum 2 heard, and the whole song? About 3 minutes, and up to 5 of waiting while a
# training runs. It copies one project that has Serum 2 into a folder of its own in /tmp and edits the copy: the song is
# only read. It plays nothing, prints no song's or track's name, and removes its two folders at the end.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
A=/tmp/zpkt-night-40 HOME_40=/tmp/zpkt-night-serum
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin" ZPKT_EDIT_MODEL_SHADOW=false SERUM_HOME="$HOME_40"
busy() { [ -n "$(ls "$MAIN/.metal_bridge/running" 2>/dev/null)" ]; }
for _ in $(seq 1 20); do busy || break; sleep 15; done
busy && { echo "a training still runs: nothing was timed"; exit 1; }
[ -e "$A" ] || [ -e "$HOME_40" ] && { echo "$A or $HOME_40 is there already: nothing was done"; exit 1; }
cd "$MAIN" || exit 1
ended() {
  pkill -f "zpkt daw keep" && sleep 2
  cd "$MAIN" && git worktree remove --force "$A"
  rm -rf /tmp/zpkt-night-serum
  pgrep -fl "zpkt daw keep" || echo "no keeper left"
}
trap ended EXIT
trap 'exit 1' TERM INT
git fetch -q origin main
git worktree add -q --detach "$A" origin/main || exit 1
cd "$A" && uv sync --all-extras -q && git log -1 --oneline || exit 1
pkill -f "zpkt daw keep" && sleep 2
.venv/bin/python scripts/yardstick.py || { echo "ended: the Mac is not free"; exit 1; }
busy && { echo "a training began: nothing was timed"; exit 1; }
.venv/bin/python "$HERE/serum_note.py" "$A"
