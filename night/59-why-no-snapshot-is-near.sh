#!/bin/bash
# at most 12 minutes
# On HW003 the second session's cuts take 3 to 5 s in place of 1, in Python and in Rust alike: a reverb and a distortion "had to
# run in". Why has no snapshot of theirs been near? Today's Python from main, with one line more in the copy: it notes, at each
# first listen that starts cold, which snapshots the plug-in had. Two sessions of three edits. It works on copies with a data
# folder of its own in /tmp, and deletes them. It installs nothing, plays no sound, opens no Live, and names no track.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-look-59 SONG="${SONG:-song_HW003_drums}" TRACK="${TRACK:-kick}" LATE="${LATE:-Kick bus}"
PY="${PY:-$MAIN/.venv/bin/python}"
ended() { [ -x "$WORK/python-zpkt" ] && ZPKT_DATA_DIR="$WORK/data" "$WORK/python-zpkt" daw keep --stop >/dev/null 2>&1; rm -rf "$WORK"; }
load() { echo "load $(uptime | sed "s/.*averages*: *//")"; }
trap ended EXIT
trap 'exit 1' TERM INT
rm -rf "$WORK" && mkdir -p "$WORK/code" "$WORK/data/daw"
export ZPKT_EDIT_MODEL_SHADOW=false; unset ZPKT_DAW_RUST ZPKT_PYTHON
git -C "$MAIN" fetch -q origin main rust-night
git -C "$MAIN" archive origin/main | tar -x -C "$WORK/code"
git -C "$MAIN" archive origin/rust-night scripts/time_edits.py | tar -x -C "$WORK/code"
ln -s "$MAIN/.venv" "$WORK/code/.venv"
cd "$WORK/code" || exit 1
export PYTHONPATH="$WORK/code/src:$WORK/code:$WORK/code/scripts"
"$PY" - "$SONG" "$WORK" <<'PY' || exit 1
import shutil, sys
from pathlib import Path
from zpkt.daw import memory, runs

song, work = runs.find(sys.argv[1]), Path(sys.argv[2])
print(f"memory: {memory.unused() / 2**30:.1f} GB free")
if memory.unused() < 4 * 2**30:
    sys.exit("too little: something else needs it now")
shutil.copytree(song.dir, work / "song", ignore=shutil.ignore_patterns("renders", "refs", "patch", "lab", "runs", "cache"))
for name in ("trust.json", "plugins.json"):
    if (runs.home() / name).exists():
        shutil.copy(runs.home() / name, work / "data" / "daw" / name)
kept = work / "code/src/zpkt/daw/kept.py"
text = kept.read_text()
line = "        right = marked or start == 0\n"
assert text.count(line) == 1
notes = """        with open(os.environ["ZPKT_LOOK"], "a") as file:
            every = sorted((round(at / song.rate, 1), good) for at, (_line, good) in self.marks.items())
            file.write(f"{self.name.rsplit(' ', 1)[0]}: edit at {first / song.rate:.1f} of {song.total / song.rate:.0f} s, marked {marked}, near {near}, pace {self.pace:.0f}, "
                       f"grid {song.grid / song.rate:.1f} s, jumps {self.jumps}, lost {self.lost}, proofs {self.proofs}, meets {self.meets:.1f}, marks {' '.join(str(at) + ('' if good else '-') for at, good in every)}\\n")
"""
kept.write_text(text.replace(line, notes + line))
keep = work / "code/src/zpkt/daw/keep.py"
text = keep.read_text()
line = "        self._most |= {name:"
assert text.count(line) == 1
keep.write_text(text.replace(line, """        with open(os.environ["ZPKT_LOOK"], "a") as file:
            file.write("plan: " + "; ".join(f"{n.rsplit(' ', 1)[0]} {max(LEAST, int(marks * by / sum(slow)))}" for n, by in zip(new, slow, strict=True)) + f" of {marks}\\n")
""" + line))
PY
printf '#!/bin/bash\nunset ZPKT_DAW_RUST ZPKT_PYTHON\nexec "%s" -m zpkt.cli "$@"\n' "$PY" > "$WORK/python-zpkt"; chmod +x "$WORK/python-zpkt"
export ZPKT_DATA_DIR="$WORK/data" ZPKT_PROGRAM="$WORK/python-zpkt" ZPKT_LOOK="$WORK/look.txt"
SEEDED='import random, runpy, sys; random.seed(int(sys.argv[1])); sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name="__main__")'
for seed in 1 2; do
  echo "######## session $seed, $(date +%T), $(load)"
  rm -rf "$WORK/kept" "$WORK/look.txt"; cp -R "$WORK/song" "$WORK/kept"
  "$PY" -c "$SEEDED" "$seed" scripts/time_edits.py "$WORK/kept" "$TRACK" --late "$LATE" --kept --steps 3 -- --substitutes > "$WORK/kept.txt" 2>&1
  echo "ended with $?"
  grep -E "^->|had to run in|^warm|Error" "$WORK/kept.txt" | sed "s#$WORK##g" | cut -c1-180
  grep "^plan" "$WORK/look.txt" | cut -c1-500
  echo "first listens, those without a snapshot last:"
  grep -v "^plan" "$WORK/look.txt" | grep "marked True" | cut -c1-190 | head -12
  grep -v "^plan" "$WORK/look.txt" | grep "marked False" | cut -c1-420 | head -24
done
echo "done, $(date +%T)"
