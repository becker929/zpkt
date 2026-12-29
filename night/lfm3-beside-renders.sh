#!/bin/bash
# at most 12 minutes, likely 6
# How much does LFM3 slow zpkt daw down? The same edits of HW003 by the Rust program: with LFM3 not loaded, loaded and
# asked nothing, and answering invented messages without a pause. Then the same three once more, the other way round.
# It builds nothing: it takes the program that is there. It works on copies with data folders of its own in /tmp, and
# deletes them. It installs nothing, sends nothing out, plays no sound, opens no Live, and names no track.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
CODE="$(cd "$(dirname "$0")/.." && pwd)" WORK=/tmp/zpkt-lfm3-load
PY="${PY:-$MAIN/.venv/bin/python}" MODEL="${MODEL:-$MAIN/models/night-3-more.gguf}"
PROGRAM="${PROGRAM:-$HOME/Desktop/zpkt-wt/rust-today/zpkt-daw/target/release/zpkt}"
SONG="${SONG:-song_HW003_drums}" TRACK="${TRACK:-kick}" LATE="${LATE:-Kick bus}"
export PATH="$PATH:/opt/homebrew/bin" PYTHONPATH="$CODE/src:$CODE:$CODE/scripts"
export ZPKT_DAW_RUST=on ZPKT_PROGRAM="$PROGRAM" ZPKT_EDIT_MODEL_SHADOW=false
for file in "$PY" "$PROGRAM" "$MODEL"; do [ -f "$file" ] || { echo "not there: $file"; exit 1; }; done
trap 'rm -rf "$WORK"' EXIT
trap 'exit 1' TERM INT
rm -rf "$WORK" && mkdir -p "$WORK"
cd "$CODE" || exit 1
"$PY" - "$SONG" "$TRACK" "$LATE" "$MODEL" "$WORK" <<'PY'
import contextlib, json, os, re, shutil, statistics, subprocess, sys, threading, time
from pathlib import Path

import score_several as marks
from try_planners import planner
from zpkt.daw import memory, runs, say_several

name, track, late, model, work = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4]), Path(sys.argv[5])
GB = 2**30
song, given = runs.find(name), json.loads(marks.OPEN.read_text())
print(f"{memory.unused() / GB:.1f} GB unused of {memory.total() / GB:.0f}; load {os.getloadavg()[0]:.1f}", flush=True)
if memory.unused() < 6 * GB:
    sys.exit("too little memory is unused: are zpkt's plug-ins open? Nothing was timed")
skip = shutil.ignore_patterns("renders", "refs", "patch", "lab", "runs", "cache")
shutil.copytree(song.dir, work / "song", ignore=skip)
SEEDED = "import random, runpy, sys; random.seed(1); sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
ROW = re.compile(r"^-> (.*?): (?:the place after ([\d.]+) s, )?the song after ([\d.]+) s; .*?([\d.]+) GB unused at least, ([\d.]+) GB swapped")
took: dict[str, list[list[tuple[str, float | None, float]]]] = {}


def timed(what: str) -> None:
    """The edits on a new copy and with a new data folder, so that no pass has more to go on than another."""
    here, home = work / "pass", work / "data"
    for old in (here, home):
        shutil.rmtree(old, ignore_errors=True)
    shutil.copytree(work / "song", here)
    (home / "daw").mkdir(parents=True)
    for file in ("trust.json", "plugins.json"):
        if (runs.home() / file).exists():
            shutil.copy(runs.home() / file, home / "daw" / file)
    argv = ["scripts/time_edits.py", str(here), track, "--late", late, "--kept", "--times-only", "--pause", "3", "--", "--substitutes"]
    ran = subprocess.run([sys.executable, "-c", SEEDED, *argv], env={**os.environ, "ZPKT_DATA_DIR": str(home)}, capture_output=True, text=True)
    rows = [m for m in map(ROW.match, ran.stdout.splitlines()) if m]
    if ran.returncode or not rows:
        sys.exit(f"{what}: it failed ({ran.returncode}). {(ran.stderr or ran.stdout)[-600:].replace(str(work), '')}")
    took.setdefault(what, []).append([(m[1], float(m[2]) if m[2] else None, float(m[3])) for m in rows])
    ran_in = ran.stdout.count("had to run in")
    print(f"{what}: {min(float(m[4]) for m in rows):.1f} GB unused at least, {max(float(m[5]) for m in rows):.1f} GB swapped"
          f"{f', {ran_in} edits where a plug-in had to run in' if ran_in else ''}", flush=True)


@contextlib.contextmanager
def answering(one):
    """LFM3 gets one invented message after the other."""
    over, answers = threading.Event(), []

    def ask() -> None:
        while not over.is_set():
            for a in given["asks"]:
                if over.is_set():
                    return
                whole = marks.song_of(given["songs"][a["song"]])
                answers.append(one.ask(say_several.messages(say_several.shown(whole, a["say"]), a["say"])))

    asks = threading.Thread(target=ask, daemon=True)
    asks.start()
    try:
        yield
    finally:
        over.set()
        asks.join(130)
        failed = sum("failed" in a for a in answers)
        each = statistics.median(a["seconds"] for a in answers) if answers else 0
        print(f"  LFM3 gave {len(answers)} answers meanwhile, {failed} failed, {each:.2f} s each", flush=True)


NONE, IDLE, BUSY = "not loaded", "loaded, idle", "answering all the time"
timed(NONE)
before = memory.unused()
with planner(model) as one:
    first = one.ask([{"role": "user", "content": "hello"}])
    if "failed" in first:
        sys.exit(f"LFM3 gave no answer: {first['failed']}")
    print(f"LFM3 is loaded: {(before - memory.unused()) / GB:.1f} GB less unused", flush=True)
    timed(IDLE)
    with answering(one):
        timed(BUSY)
    with answering(one):
        timed(BUSY)
    timed(IDLE)
timed(NONE)
print(f"\n{'seconds, first pass / second':32}" + "".join(f"{what:>34}" for what in (NONE, IDLE, BUSY)))
print(f"{'':32}" + "         place          song       " * 3)
for k, (edit, *_rest) in enumerate(took[NONE][0]):
    cells = []
    for what in (NONE, IDLE, BUSY):
        two = [run[k] for run in took[what]]
        place = " / ".join(f"{t[1]:.2f}" if t[1] is not None else "-" for t in two)
        cells.append(f"{place:>19}{' / '.join(f'{t[2]:.2f}' for t in two):>15}")
    print(f"{edit[:31]:32}" + "".join(cells))
for at, part in ((1, "place"), (2, "song")):
    sums = {what: [sum(row[at] or 0 for row in run) for run in took[what]] for what in (NONE, IDLE, BUSY)}
    free = statistics.mean(sums[NONE])
    print(f"all edits, {part}: " + "; ".join(f"{what} {statistics.mean(s):.2f} s ({100 * (statistics.mean(s) / free - 1):+.0f}%)" for what, s in sums.items()))
PY
echo "exit $?, $(date +%T)"
