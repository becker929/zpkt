"""Random edits on a song, each state rendered by Rust and by Python: both have to say and sound the same.

    uv run python scripts/daw_monkey.py --seconds 60                  # made-up songs, from the seed of the clock
    uv run python scripts/daw_monkey.py --seed 7 --songs 1            # the same songs and edits again
    uv run python scripts/daw_monkey.py --project NAME --seconds 600  # a project of this rig, in a copy

An edit is one that somebody could type (`zpkt.daw.edits`), and now and then one that has to be refused. Where the two
differ, the row of edits is cut down to the few that still do it, and printed with its seed. The project itself is
never written: the script works in a folder of its own and deletes it. Ctrl-C ends it after the state it is at.

It needs the render in Rust: `cargo build --release -p zpkt-render --examples` in zpkt-daw/. It prints numbers and
seeds; `--names` adds the edits' own text, which has a song's names in it.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
PROGRAM = HERE / "zpkt-daw/target/release/examples/render"
CLOSE_DB = -130.0
Edits = list[str]


def beat(here: np.random.Generator, end: float) -> float:
    grid = float(here.choice([4.0, 1.0, 0.25, 0.01]))
    return round(float(here.integers(0, max(1, int(end / grid)))) * grid, 4)


def span(here: np.random.Generator, end: float) -> tuple[float, float]:
    a = beat(here, end)
    return a, round(a + float(here.choice([0.25, 1.0, 4.0, 3.3])), 4)


def points(here: np.random.Generator, end: float, value: Callable[[], str]) -> str:
    beats = sorted(beat(here, end) for _ in range(int(here.integers(1, 5))))
    return " ".join(f"{at:g}:{value()}" for at in beats)


def edit(here: np.random.Generator, song: Any, files: Sequence[str]) -> str:
    """One edit of this song."""
    end = max(8.0, song.end_beat())
    track = song.tracks[int(here.integers(len(song.tracks)))]
    name, devices = track["name"], track["devices"]
    db = lambda: f"{here.uniform(-24, 6):.2f}dB"  # noqa: E731
    pan, switch = (lambda: f"{here.uniform(-1, 1):.2f}"), (lambda: str(here.choice(["on", "off"])))
    kinds: dict[str, Callable[[], str]] = {
        "volume": lambda: f"{name}.volume={db() if here.random() < 0.9 else '-inf'}",
        "pan": lambda: f"{name}.pan={pan()}",
        "on": lambda: f"{name}.on={switch()}",
        "send": lambda: f"{name}.send{here.integers(1, 4)}={db()}",
        "cut": lambda: "{}: cut {:g} {:g}".format(name, *span(here, end)),
        "move": lambda: "{}: {} {:g} {:g} to {:g}".format(name, here.choice(["move", "copy"]), *span(here, end), beat(here, end)),
        "draw volume": lambda: f"{name}.volume@ {points(here, end, db)}",
        "draw pan": lambda: f"{name}.pan@ {points(here, end, pan)}",
        "draw on": lambda: f"{name}.on@ {points(here, end, switch)}",
        "draw send": lambda: f"{name}.send1@ {points(here, end, db)}",
        "undraw": lambda: f"{name}.{here.choice(['volume', 'pan', 'on', 'send1'])}@",
        "utility": lambda: f"{name}/+device utility gain={here.uniform(-9, 3):.1f}dB",
        "eq": lambda: f"{name}/+device eq hp={here.integers(20, 400)} bell={here.integers(200, 9000)},{here.uniform(-9, 9):.1f},2",
        "track": lambda: f"+track New{here.integers(100)} {here.choice(['audio', 'midi'])}",
        "nonsense": lambda: str(here.choice([f"{name}.width=3", f"{name}: cut 4", "Nobody.volume=0dB", f"{name}.pan=3", ""])),
    }  # fmt: skip
    if track["kind"] == "midi":
        kinds["notes"] = lambda: "{}: notes {:g} {:g} {}".format(
            name, *span(here, end), " ".join(f"{here.integers(36, 72)}@{here.uniform(0, 3):.2f}+0.5v{here.integers(1, 128)}"
                                             for _ in range(here.integers(1, 5))))  # fmt: skip
    if track["kind"] == "audio" and files:
        kinds["audio"] = lambda: f"{name}: audio {beat(here, end):g} {here.choice(list(files))} gain={db()}"
    if devices:
        device = devices[int(here.integers(len(devices)))]
        kinds["device on"] = lambda: f"{name}/{device['index']}.on={switch()}"
        kinds["draw device on"] = lambda: f"{name}/{device['index']}.on@ {points(here, end, switch)}"
        kinds["draw param"] = lambda: (
            f"{name}/{device['index']}.param{here.integers(0, 3)}@ "
            + points(here, end, lambda: f"{here.uniform(0, 1):.3f}")
        )
        kinds["copy device"] = lambda: (
            f"{here.choice([t['name'] for t in song.tracks])}/+device from={name}/{device['index']}"
        )
    return kinds[str(here.choice(sorted(kinds)))]()


def python(song: Any, edits: Edits, tracks: list[str]) -> dict[str, Any]:
    from zpkt.daw import edits as made
    from zpkt.daw.model import Project
    from zpkt.daw.render import Render

    fresh = Project.load(song.dir)
    try:
        state = made.apply(fresh, edits)
    except Exception as exc:
        return {"refused": str(exc.args[0]) if exc.args else str(exc)}
    try:
        files = Render(state, whole=True).run(tracks)["files"]
        return {"data": state.data, "files": {name: str(file) for name, file in files.items()}}
    except Exception as exc:
        return {"data": state.data, "error": str(exc)}


def rust(song: Any, folder: Path, edits: Edits, tracks: list[str], program: Path) -> dict[str, Any]:
    env = {**os.environ, "EDITS": json.dumps(edits)}
    ran = subprocess.run([program, folder, "0", "end", *tracks], env=env, capture_output=True, text=True)
    if ran.returncode:
        return {"crashed": ran.stderr[-600:]}
    return dict(json.loads(ran.stdout))


def apart(one: str, other: str) -> float:
    """How far two files are from each other against their peak, in dB. A sound that hardly is one counts as -20 dB."""
    import soundfile as sf

    (a, rate), (b, its) = sf.read(one), sf.read(other)
    if rate != its or a.shape != b.shape:
        return 0.0
    left, loud = float(np.abs(a - b).max(initial=0.0)), float(np.abs(b).max(initial=0.0))
    return -999.0 if not left else 20 * float(np.log10(left / max(loud, 0.1)))


def differs(song: Any, folder: Path, edits: Edits, tracks: list[str], program: Path, seen: Counter[str]) -> str:
    """What is not the same in the two renders of this state ("" when all is)."""
    theirs, ours = python(song, edits, tracks), rust(song, folder, edits, tracks, program)
    if "crashed" in ours:
        return f"Rust crashed: {ours['crashed']}"
    if "refused" in theirs or ours.get("refused"):
        seen["refused"] += 1
        same = theirs.get("refused") == ours.get("refused")
        return "" if same else f"refused: Python says {theirs.get('refused')!r}, Rust {ours.get('refused')!r}"
    if json.dumps(theirs["data"], sort_keys=True) != json.dumps(ours["data"], sort_keys=True):
        return f"the edited project: {first_apart(json.loads(json.dumps(theirs['data'])), ours['data'])}"
    if theirs.get("error") or ours.get("error"):
        seen["cannot be rendered"] += 1
        same = theirs.get("error", "") == ours.get("error", "")
        return "" if same else f"error: Python says {theirs.get('error')!r}, Rust {ours.get('error')!r}"
    for name, file in theirs["files"].items():
        other = ours["files"].get(name, "")
        if Path(file).name != Path(other).name:
            return f"{tracks.index(name)}: the files' names, {Path(file).name[-13:]} and {Path(other).name[-13:]}"
        db = apart(other, file)
        seen["the same samples" if db < -900 else "within -130 dB"] += 1
        if db > CLOSE_DB:
            return f"{tracks.index(name)}: {db:.0f} dB apart"
    return ""


def first_apart(one: Any, other: Any, at: str = "") -> str:
    if type(one) is not type(other):
        return f"{at}: {one!r} and {other!r}"
    pairs: list[tuple[str, Any, Any]] = []
    if isinstance(one, dict):
        if one.keys() != other.keys():
            return f"{at}: keys {sorted(one.keys() ^ other.keys())}"
        pairs = [(key, one[key], other[key]) for key in one]
    elif isinstance(one, list) and len(one) == len(other):
        pairs = [(str(n), a, b) for n, (a, b) in enumerate(zip(one, other, strict=True))]
    elif one != other:
        return f"{at}: {one!r} and {other!r}"[:300]
    return next((found for key, a, b in pairs if (found := first_apart(a, b, f"{at}/{key}"))), "")


def shrunk(edits: Edits, fails: Callable[[Edits], str], until: float) -> tuple[Edits, str]:
    """The fewest of these edits that still fail, found by leaving out one after another."""
    said, at = fails(edits), 0
    while at < len(edits) and time.time() < until:
        fewer = edits[:at] + edits[at + 1 :]
        found = fails(fewer)
        if found:
            edits, said = fewer, found
        else:
            at += 1
    return edits, said


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--seed", type=int, default=int(time.time()) % 100000)
    p.add_argument("--seconds", type=float, default=60.0)
    p.add_argument("--songs", type=int, default=10**6, help="so many made-up songs at most")
    p.add_argument("--edits", type=int, default=6, help="edits in a row on one song")
    p.add_argument("--project", help="a project of this rig instead of made-up songs")
    p.add_argument("--program", type=Path, default=PROGRAM)
    p.add_argument("--names", action="store_true", help="print the edits too: they have a song's names in them")
    args = p.parse_args()
    from tests.daw import songs, toy

    from zpkt.daw import edits as made
    from zpkt.daw import runs
    from zpkt.daw.model import Project

    given = runs.find(args.project) if args.project else None
    until, seen, failed, states = time.time() + args.seconds, Counter[str](), 0, 0
    with tempfile.TemporaryDirectory(prefix="zpkt-monkey-") as tmp:
        os.environ["ZPKT_DATA_DIR"] = f"{tmp}/data"
        toys = None
        if sys.platform == "linux" and shutil.which("cc"):
            both = [Path(tmp) / kind for kind in ("effect", "synth")]
            [folder.mkdir() for folder in both]
            toys = toy.build(both[0]), toy.build(both[1], instrument=True)
        try:
            for seed in range(args.seed, args.seed + args.songs):
                if time.time() > until:
                    break
                here, home = np.random.default_rng(seed), Path(tmp) / f"song {seed}"
                if given is None:
                    song = songs.song(home, seed, toys=toys if seed % 2 else None)
                else:
                    shutil.copytree(given.dir, home / "song", ignore=shutil.ignore_patterns("renders", "refs", "patch", "lab", "runs", "cache"))  # fmt: skip
                    song = Project.load(home / "song")
                files = sorted(str(file) for file in home.glob("sound *"))
                twin = home / "rust"
                shutil.copytree(song.dir, twin)
                row: Edits = []
                state = song
                while len(row) < args.edits and time.time() < until:
                    row.append(edit(here, state, files))
                    others = [t["name"] for t in state.tracks if t["kind"] != "main"]
                    tracks = ["Main", str(here.choice(others))] if given is None else ["Main"]
                    tracks = [t for t in tracks if t in {x["name"] for x in song.tracks}]
                    states += 1
                    found = differs(song, twin, row, tracks, args.program, seen)
                    if found:
                        failed += 1
                        few, said = shrunk(row, lambda some: differs(song, twin, some, tracks, args.program, Counter()), until + 60)  # noqa: B023  # fmt: skip
                        print(f"seed {seed}, after {len(row)} edits, {len(few)} are enough: {said if args.names or given is None else said[:60]}", flush=True)  # fmt: skip
                        if args.names or given is None:
                            print("".join(f"    {line}\n" for line in few), end="", flush=True)
                        if not few:
                            break  # the song itself is what fails
                        row.pop()
                    try:
                        state = made.apply(Project.load(song.dir), row)
                    except Exception:
                        row.pop()  # it was refused, by both
                shutil.rmtree(home)
        except KeyboardInterrupt:
            print("ended by hand")
    counted = ", ".join(f"{count} {what}" for what, count in seen.most_common())
    print(f"seeds from {args.seed}: {states} states, {failed} failed; {counted}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
