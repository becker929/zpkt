#!/bin/bash
# at most 8 minutes
# How quickly an edit of HW003 is heard: main against the branch stretches-that-overlap. The edits are variants, so the
# project stays as it is. It works in two folders of its own in /tmp, plays nothing, and removes them at the end.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
A=/tmp/zpkt-night-main B=/tmp/zpkt-night-new S=song_HW003_drums L=""
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin" ZPKT_EDIT_MODEL_SHADOW=false
cd "$MAIN" || exit 1
ended() {
  cd "$MAIN" || return
  [ -n "$L" ] && [ -f "$L.aside" ] && mv "$L.aside" "$L"
  git worktree remove --force "$A" 2>/dev/null; git worktree remove --force "$B" 2>/dev/null
  pgrep -fl "zpkt daw keep" || echo "no keeper left"
}
trap ended EXIT
trap 'exit 1' TERM INT
git fetch -q origin main stretches-that-overlap
git worktree add -q --detach "$A" origin/main && git worktree add -q --detach "$B" origin/stretches-that-overlap || exit 1
for d in "$A" "$B"; do (cd "$d" && uv sync --all-extras -q && git log -1 --oneline); done
pkill -f "zpkt daw keep" && sleep 2
L=$("$A/.venv/bin/python" -c 'from zpkt.daw import keep; print(keep._last())')
[ -f "$L" ] && cp "$L" "$L.aside"
if "$B/.venv/bin/python" "$B/scripts/yardstick.py"; then
  for d in "$A" "$B"; do
    cd "$d" || exit 1
    echo "== $d"
    [ -f "$L.aside" ] && cp "$L.aside" "$L"
    .venv/bin/python "$B/scripts/time_edits.py" $S kick --late "Kick bus" --kept --only "first edit" --only "fader, early" \
      --only "knob, all" --knob "kick/SSL Native FlexVerb.param0" -- --substitutes | cut -c1-420
  done
else
  echo "ended: the Mac is not free"
fi
