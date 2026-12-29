#!/bin/bash
# at most 40 minutes
# Random edits on the heavier song by Rust, which night/54 could not go on with. The cause there: an MP3, which Rust reads
# -112 dB apart from Python, and a distortion after it. Here the copy has that file as a WAV, so both read the same. Each
# edit is held against Python's render of the whole song in one piece. Then the same by today's Python, a little. It builds
# with cargo in /tmp, works on copies with data folders of its own in /tmp, and deletes them. It installs nothing, plays no
# sound, opens no Live, and names no track. It needs 5 GB of memory (it waits up to 15 minutes for it) and 8 GB of disk.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-heavy-58 HEAVY="${HEAVY:-lab_hw002_orig_short}" PY="${PY:-$MAIN/.venv/bin/python}" EACH="${SECONDS_EACH:-420}"
ended() {
  [ -x "$WORK/python" ] && ZPKT_DATA_DIR="$WORK/data-python" "$WORK/python" daw keep --stop >/dev/null 2>&1
  [ -x "$WORK/target/release/zpkt" ] && ZPKT_DAW_RUST=on ZPKT_DATA_DIR="$WORK/data-rust" "$WORK/target/release/zpkt" daw keep --stop >/dev/null 2>&1
  rm -rf "$WORK"
}
load() { echo "load $(uptime | sed "s/.*averages*: *//"), $(ls "$MAIN/.metal_bridge/running" 2>/dev/null | wc -l | tr -d " ") trainings"; }
trap ended EXIT
trap 'exit 1' TERM INT
rm -rf "$WORK" && mkdir -p "$WORK/main" "$WORK/night" "$WORK/monkey" "$WORK/stretcher"
export PATH="$PATH:$HOME/.cargo/bin:/opt/homebrew/bin" CARGO_TARGET_DIR="$WORK/target" ZPKT_EDIT_MODEL_SHADOW=false
command -v cargo >/dev/null || { echo "cargo: not here"; exit 1; }
free=$(df -k /tmp | awk 'NR==2 {print int($4 / 1048576)}'); echo "disk: $free GB free"
[ "$free" -ge 8 ] || { echo "too little"; exit 1; }
git -C "$MAIN" fetch -q origin main rust-night || exit 1
git -C "$MAIN" archive origin/main | tar -x -C "$WORK/main"
git -C "$MAIN" archive origin/rust-night | tar -x -C "$WORK/night"
echo "main $(git -C "$MAIN" rev-parse --short origin/main), rust-night $(git -C "$MAIN" rev-parse --short origin/rust-night)"
cp "$WORK/night/scripts/daw_monkey.py" "$WORK/night/scripts/time_edits.py" "$WORK/main/scripts/"
cp "$WORK/night/tests/daw/songs.py" "$WORK/main/tests/daw/"
# Rubber Band as it was in this branch, so that the build fetches nothing from the network for it.
git -C "$MAIN" archive e6093cc2:zpkt-daw/crates/zpkt-rubberband/rubberband-3.3.0 | tar -x -C "$WORK/stretcher"
(cd "$WORK/night/zpkt-daw" && ZPKT_RUBBER_BAND="$WORK/stretcher" cargo build --release --locked -p zpkt-cli -p zpkt-dsp 2>&1 | tail -1)
[ -x "$WORK/target/release/zpkt" ] || { echo "it did not build"; exit 1; }
ln -s "$MAIN/.venv" "$WORK/main/.venv"; ln -s "$MAIN/.venv" "$WORK/night/.venv"
printf '#!/bin/bash\nunset ZPKT_DAW_RUST ZPKT_PYTHON\nexec "%s" -m zpkt.cli "$@"\n' "$PY" > "$WORK/python"; chmod +x "$WORK/python"
cd "$WORK/main" || exit 1
PYTHONPATH="$WORK/main/src:$WORK/main:$WORK/main/scripts" "$PY" - "$WORK" "$HEAVY" <<'PY' || exit 1
import shutil, sys, time
from pathlib import Path
import song_loads
from zpkt.daw import edits, memory, plan, runs, substitute
from zpkt.daw.model import Project

work = Path(sys.argv[1])
until = time.time() + 900
while memory.unused() < 5 * 2**30 and time.time() < until:
    time.sleep(20)  # something else, such as a training, may be near its end
print(f"memory: {memory.unused() / 2**30:.1f} GB free of {memory.total() / 2**30:.0f}")
if memory.unused() < 4 * 2**30:
    sys.exit("too little: something else needs it now")
plan.use_trust(None)
quiet = lambda _line: None
skip = shutil.ignore_patterns("renders", "refs", "patch", "lab", "runs", "cache")
shutil.copytree(runs.find(sys.argv[2]).dir, work / "song", ignore=skip)
song = Project.load(work / "song")
for _ in range(3):
    lines = song_loads.without_live(substitute.applied(song, quiet))
    if not lines:
        break
    song = edits.apply(song, lines)
    song.save()
    print(f"{len(lines)} parts that only Live plays are off")
import json
import soundfile

data, made = json.loads((work / "song" / "project.json").read_text()), {}
def as_wav(what):
    if isinstance(what, dict):
        file = what.get("file")
        if isinstance(file, str) and Path(file).suffix.lower() in (".mp3", ".ogg") and Path(file).exists():
            if file not in made:
                made[file] = str(work / f"decoded {len(made)}.wav")
                sound, rate = soundfile.read(file, dtype="float32", always_2d=True)
                soundfile.write(made[file], sound, rate, subtype="FLOAT")
            what["file"] = made[file]
        for inner in what.values():
            as_wav(inner)
    elif isinstance(what, list):
        for inner in what:
            as_wav(inner)
as_wav(data)
(work / "song" / "project.json").write_text(json.dumps(data))
print(f"{len(made)} files are read from a WAV copy")
ready = substitute.applied(Project.load(work / "song"), quiet)
print("still Live's:", len(song_loads.without_live(ready)))
print("the song:", song_loads.load(ready).splitlines()[0])
for who in ("python", "rust"):
    home = work / f"data-{who}" / "daw"
    home.mkdir(parents=True)
    for name in ("trust.json", "plugins.json"):
        if (runs.home() / name).exists():
            shutil.copy(runs.home() / name, home / name)
PY
for turn in rust:5 rust:31 rust:77 python:31; do
  who=${turn%:*} seed=${turn#*:}
  if [ $who = python ]; then CODE="$WORK/main" PROGRAM="$WORK/python"; unset ZPKT_DAW_RUST
  else CODE="$WORK/night" PROGRAM="$WORK/target/release/zpkt"; export ZPKT_DAW_RUST=on; fi
  export PYTHONPATH="$CODE/src:$CODE:$CODE/scripts" ZPKT_DATA_DIR="$WORK/data-$who"
  cd "$CODE" || exit 1
  echo "######## random edits, by $who, seed $seed, $(date +%T), $(load)"
  TMPDIR="$WORK/monkey" "$PY" scripts/daw_monkey.py --kept --project "$WORK/song" --songs 1 --edits 60 --seed $seed \
    --seconds "$EACH" --program "$PROGRAM" 2>&1 | grep -v "from a render in one piece\|nothing to compare" | tail -14 | cut -c1-330
  "$PROGRAM" daw keep --stop > /dev/null 2>&1
  rm -rf "$WORK/monkey"/*
done
echo "done, $(date +%T)"
