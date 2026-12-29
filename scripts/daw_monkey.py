"""Random edits on a song, each state rendered by Rust and by Python: both have to say and sound the same.

    uv run python scripts/daw_monkey.py --seconds 60                  # made-up songs, from the seed of the clock
    uv run python scripts/daw_monkey.py --seed 7 --songs 1            # the same songs and edits again
    uv run python scripts/daw_monkey.py --project NAME --seconds 600  # a project of this rig, in a copy
    uv run python scripts/daw_monkey.py --kept                        # by `zpkt daw render`, its plug-ins kept open

An edit is one that somebody could type (`zpkt.daw.edits`), and now and then one that has to be refused. Where the two
differ, the row of edits is cut down to the few that still do it, and printed with its seed. The project itself is
never written: the script works in a folder of its own and deletes it. Ctrl-C ends it after the state it is at.

With `--kept`, each edit is made by the program as a person would: heard at the edited place first, rendered quickly, and
proved a moment later. Each of the three is held to Python's render of the whole song: the first two may be -90 dB off.
The next edit comes at once, soon, or after the proof.

    uv run python scripts/daw_monkey.py --walk 300                    # what a person does with the chat: edits, undo, redo, versions
    uv run python scripts/daw_monkey.py --walk 300 --project NAME     # on a copy of a project of this rig

With `--walk`, one song goes through a long row of steps by `zpkt daw chat`: edits, undo, before and after, saving and opening
versions. No model is asked. After each step the song has to be what it was at that place, and it has to sound the same. An edit may
change only its own track. A track that was muted has to be silent, which is measured. At the end all of it is rendered from nothing.

It needs the render in Rust: `cargo build --release -p zpkt-render --examples` in zpkt-daw/. It prints numbers and
seeds; `--names` adds the edits' own text, which has a song's names in it.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import json
import math
import os
import re
import shutil
import signal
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
ZPKT = HERE / "zpkt-daw/target/release/zpkt"
CLOSE_DB = -130.0
QUICK_DB = -90.0  # `zpkt.daw.kept.SAME_DB`: so far a quick render may be off until it is proved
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


def python(song: Any, edits: Edits, tracks: list[str], stand_ins: bool = False, salt: str = "") -> dict[str, Any]:
    """`stand_ins`: as `zpkt daw render` has it, with stand-ins for what only Live plays."""
    from zpkt.daw import edits as made
    from zpkt.daw import substitute
    from zpkt.daw.model import Project
    from zpkt.daw.render import Render

    fresh = Project.load(song.dir)
    try:
        stood_in = stand_ins and substitute.applied(fresh, lambda _line: None) is not fresh
        state = substitute.edited(fresh, edits, lambda _line: None) if stood_in else made.apply(fresh, edits)
    except Exception as exc:
        return {"refused": str(exc.args[0]) if exc.args else str(exc)}
    try:
        render = Render(state, whole=True, merge=not stood_in, salt=salt)
        if stand_ins:  # a variant is as long as the song that it is one of
            song_itself = substitute.applied(Project.load(song.dir), lambda _line: None)
            render = Render(song_itself, whole=True, merge=not stood_in, salt=salt).fork(state)
        files = render.run(tracks)["files"]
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


class Kept:
    """`zpkt daw` in Rust with a data folder of its own, on a copy of the song."""

    def __init__(self, song: Any, home: Path, program: Path, here: np.random.Generator, seen: Counter[str], own: bool) -> None:  # fmt: skip
        """`own`: a project of this rig, with plug-ins that may play a song a little differently each time."""
        self.song, self.home, self.program, self.here, self.seen, self.own = song, home, program, here, seen, own
        self.folder = home / "rust"
        self.env = {
            **os.environ, "ZPKT_DATA_DIR": str(home / "kept"), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off",
            "ZPKT_EDIT_MODEL_SHADOW": "false", "ZPKT_DAW_KEEP": "on",
        }  # fmt: skip
        self.log = home / "kept" / "daw" / "keep.log"
        self.took = dict[str, list[float]]()
        self.worst = dict[str, float]()
        # The day's first render. A place that is heard before the plug-ins know the song may start a little off.
        self.run("render", str(self.folder))
        self.proved(0, 300.0 if own else 60.0)

    def run(self, *words: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([self.program, "daw", *words], env=self.env, capture_output=True, text=True, timeout=300)

    def proved(self, before: int, long: float) -> bool:
        """Wait so long for one more proof than there were `before`."""
        until = time.time() + long
        while time.time() < until and self.said().count("warm:") <= before:
            time.sleep(0.02)
        return self.said().count("warm:") > before

    def said(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def differs(self, edits: Edits, tracks: list[str]) -> str:
        theirs = python(self.song, edits, tracks, stand_ins=True)
        if "" in edits:
            return ""  # on a command line that is no edit at all
        before = self.said().count("warm:")
        words = ["render", str(self.folder), *(word for name in tracks for word in ("--track", name))]
        ran = self.run(*words, "--variant", "; ".join(edits) or "as is")
        wrong = theirs.get("refused") or theirs.get("error")
        if wrong or ran.returncode:
            self.seen["refused"] += 1
            if not wrong or not ran.returncode or str(wrong) not in ran.stderr:
                return f"one of them refuses: Python says {wrong!r}, Rust {ran.returncode} {ran.stderr[-300:]!r}"
            return ""
        for what, pattern in (("s to the first sound", r"its first piece in ([\d.]+) s"), ("s to the edited place", r" \(in ([\d.]+) s"), ("s to the song", r"^([\d.]+) s: ")):  # fmt: skip
            self.took.setdefault(what, []).extend(float(at) for at in re.findall(pattern, ran.stdout, re.MULTILINE))
        files = dict[str, str](re.findall(r"^(.*?) \[.*\]: (/.*\.wav)$", ran.stdout, re.MULTILINE))
        again = functools.cache(
            lambda: python(self.song, edits, tracks, stand_ins=True, salt=str(time.time()))["files"]
        )
        quick = -60.0 if self.own else QUICK_DB
        heard = r"^first, beats ([\d.]+) to .*? of (.*?): (/.*?\.wav) \(in"
        for beats, name, file in re.findall(heard, ran.stdout, re.MULTILINE):
            begin, song = float(beats), theirs["files"][name]
            far = place(file, song, begin, self.song.tempo)

            def itself() -> float:
                return place(again()[name], song, begin, self.song.tempo, like=file)  # noqa: B023

            if found := self.far("the edited place", far, quick, itself):
                return found
        for name, file in theirs["files"].items():
            if Path(file).name != Path(files.get(name, "")).name:
                return (
                    f"{tracks.index(name)}: the files' names, {Path(file).name[-13:]} and {files.get(name, '')[-13:]}"
                )
            if found := self.far("quick", apart(files[name], file), quick, lambda: apart(again()[name], file)):  # noqa: B023
                return f"{tracks.index(name)}, {found}"
        pause = float(self.here.choice([0.0, 0.0, 0.5, 60.0])) * (5 if self.own else 1)
        proved = self.proved(before, pause)
        if pause > 5:
            if not proved:
                return f"it was not proved in {pause:.0f} s"
            for name, file in theirs["files"].items():
                if found := self.far("proved", apart(files[name], file), CLOSE_DB, lambda: apart(again()[name], file)):  # noqa: B023
                    return f"{tracks.index(name)}, {found}"
        said = [line for line in self.said().splitlines() if "could not" in line or "not heard the last" in line]
        return f"the keeper: {said[0]}" if said else ""

    def far(self, what: str, db: float, most: float, again: Callable[[], float]) -> str:
        """`again`: how far Python is from itself there, when it renders the song a second time."""
        close = next((f"within {limit} dB" for limit in (-200, -130, -90, -60) if db <= limit), "further off")
        self.seen[f"{what} {close}"] += 1
        self.worst[what] = max(self.worst.get(what, -999.0), db)
        if db <= most:
            return ""
        itself = again()
        if itself > db - 6:
            self.seen[f"{what} as far as Python from itself"] += 1
            return ""
        return f"{what}: {db:.0f} dB apart, and Python {itself:.0f} dB from itself"

    def slim(self, most: float = 1.5e9) -> None:
        """Only the newest of what Python has in its cache. The one in Rust looks after its own."""
        files = sorted((self.song.dir / "cache").glob("*.npy"), key=lambda file: -file.stat().st_mtime)
        held = 0
        for file in files:
            held += file.stat().st_size
            if held > most:
                file.unlink()

    def end(self) -> str:
        checked = self.run("keep", "--check")
        self.run("keep", "--stop")
        said = self.said().splitlines()
        for word in ("corrected", "at fault", "no fault"):
            self.seen[f"times {word}"] += sum(line.startswith(word) for line in said)
        if self.own:
            for what, took in self.took.items():
                print(f"{what}: {', '.join(f'{at:g}' for at in sorted(took))}")
            print("worst:", ", ".join(f"{what} {db:.0f} dB" for what, db in self.worst.items()))
            print("\n".join(checked.stdout.splitlines()[:12]))
        left = subprocess.run(["pgrep", "-f", str(self.home)], capture_output=True, text=True).stdout.split()
        self.log.unlink(missing_ok=True)
        if checked.returncode:
            return f"keep --check: {checked.stderr[-300:]}"
        return f"{len(left)} processes are left" if left else ""


def place(file: str, song: str, beat: float, tempo: float, like: str = "") -> float:
    """How far a file with the edited place is from the same beats of the song, or, where `file` is a song too, that
    song's from there on for as long as `like`."""
    import soundfile as sf

    rate = sf.info(song).samplerate
    begin, long = round(beat * 60 / tempo * rate), sf.info(like or file).frames
    made = sf.read(file, start=begin if like else 0, frames=long)[0]
    right = sf.read(song, start=begin, frames=long)[0]
    long = min(len(made), len(right)) - int(0.021 * rate)  # it fades out
    left = float(np.abs(made[:long] - right[:long]).max(initial=0.0))
    loud = max(0.1, float(np.abs(right).max(initial=0.0)))
    return 20 * float(np.log10(max(left, 1e-15) / loud))


# ---- a long walk through one song by the chat -----------------------------------------------------------------------------


def asked(here: np.random.Generator, song: dict[str, Any]) -> dict[str, Any]:
    """An edit as the chat's model writes it."""
    rows = [t for t in song["tracks"] if t["kind"] in ("audio", "midi", "group")]
    track, end = rows[int(here.integers(len(rows)))]["name"], song["bars"]
    returns = [t["name"] for t in song["tracks"] if t["kind"] == "return"]
    first = int(here.integers(1, end + 1))
    bars = [first, min(end, first + int(here.integers(0, 8)))]
    part = {"bars": bars} if here.random() < 0.6 else {}
    some: list[dict[str, Any]] = [
        {"do": "level", "by": round(float(here.uniform(-9, 3)), 1), **part},
        {"do": "pan", "side": str(here.choice(["left", "right"])), "far": int(here.integers(5, 90)), **part},
        {"do": "eq", "band": "hp", "hz": int(here.integers(40, 900)), **part},
        {"do": "mute", **part}, {"do": "mute", **part}, {"do": "unmute", **part}, {"do": "cut", "bars": bars},
        {"do": str(here.choice(["fade_in", "fade_out"])), "bars": bars},
        {"do": str(here.choice(["copy", "move"])), "bars": bars, "goal": int(here.integers(1, end + 1))},
        *([{"do": "send", "return": str(here.choice(returns)), "to": round(float(here.uniform(-30, 0)), 1), **part}] if returns else []),
    ]  # fmt: skip
    return {**some[int(here.integers(len(some)))], "track": track}


def alone(song: Any) -> set[str]:
    """The tracks of which nothing is heard once they are muted. What is in a muted group still goes to the returns, and a muted
    track can still press a compressor on another one."""
    keys = set(re.findall(r'"key": \{"track": (\d+)', json.dumps(song.data["tracks"])))
    return {t["name"] for t in song.tracks if t["kind"] in ("audio", "midi") and str(t["id"]) not in keys}


def walk(folder: Path, steps: int, here: np.random.Generator, keep: Path, own: bool, may: Callable[[], object], end: float = math.inf) -> tuple[int, Counter[str]]:  # fmt: skip
    """How many steps went wrong, and what was done. `own`: a project of this rig, whose plug-ins may not play twice the same."""
    from scripts import session_judge as judge
    from scripts import sessions

    from zpkt.daw import chat_words
    from zpkt.daw.model import Project, ProjectError

    door = sessions.Recorded()
    one = sessions.Session(lambda: Project.load(folder), door, may)
    talk, most = one.talk, -60.0 if own else QUICK_DB
    did, failed, sounds = Counter[str](), 0, dict[str, Path]()  # what the song sounded like in each state
    was: dict[int, tuple[str, str]] = {}  # the song before and after each message
    shelf: dict[int, str] = {}  # and in each version

    def state() -> str:
        return json.dumps(json.loads(one.held)["tracks"], sort_keys=True)

    def heard() -> str:
        """The song sounds as it did when it was in this state before."""
        now, file = state(), talk.now()
        if not file:
            return "no sound"
        if now not in sounds or not sounds[now].exists():
            sounds.pop(now, None)
            did["states"] += 1
            sounds[now] = keep / f"{did['states']}.wav"
            shutil.copyfile(file, sounds[now])
            for old in list(sounds)[:-25]:
                sounds.pop(old).unlink()
            return ""
        did["times it was in a state again"] += 1
        db = apart(file, str(sounds[now]))
        return f"it sounds different than before, {db:.0f} dB" if db > most else ""

    heard()
    for n in range(1, steps + 1):
        may()
        if time.time() > end:
            print(f"The time is up after {n - 1} steps.")
            break
        before, song = state(), chat_words.state(one.song())
        last = next((row for row in reversed(talk.book.turns()) if row["lines"] and row["id"] in was), None)
        what, found = str(here.choice(["edit", "undo", "keep", "save", "open"], p=[0.55, 0.2, 0.15, 0.05, 0.05])), ""
        try:
            if what == "edit":
                raw = asked(here, song)
                door.begin("", [json.dumps(raw)])
                held = one.song()
                turn = talk.say("make change number " + str(n), versions=1)
                if not turn.lines:
                    did["refused or nothing to do"] += 1
                    found = "" if state() == before else "it was refused, and the song is another one"
                else:
                    was[turn.id] = before, state()
                    did[raw["do"]] += 1
                    after = judge.After({**vars(turn), "no_sound": turn.no_sound}, held, one.song(), talk.run)
                    musts: list[dict[str, Any]] = [{"only": [raw["track"]]}]
                    if raw["do"] == "mute" and raw["track"] in alone(held):
                        musts.append({"silent": [raw["track"]], "bars": raw.get("bars") or [1, song["bars"]]})
                    found = "; ".join(judge.wrong(musts, after))
            elif what == "undo":
                turn = talk.undo()
                found = "" if state() == was[turn.id][0] else "undo gives another song than the one before"
            elif what == "keep" and last:
                name = "after" if last["kept"] == "before" else "before"
                talk.keep(last["id"], name)
                if before in was[last["id"]]:
                    found = "" if state() == was[last["id"]][name == "after"] else f"{name} gives another song"
                else:  # a version was opened since, and the edit is made in that one
                    was[last["id"]] = before, state()
            elif what == "save":
                shelf[talk.save()["n"]] = before
            elif shelf:
                key = int(here.choice(sorted(shelf)))
                if (saved := talk.open(key)["saved"]) is not None:
                    shelf[saved["n"]] = before
                found = "" if state() == shelf[key] else "a version opens as another song"
            did[what] += what != "edit"
        except ProjectError:  # nothing to undo, or another edit is in the way
            did[f"{what} refused"] += 1
            found = "" if state() == before else f"{what} was refused, and the song is another one"
        if found := found or heard():
            failed += 1
            print(f"step {n}, {what}: {found if not own else re.sub(r':.*', '', found)}", flush=True)
    new = list[str]()
    heard()
    talk.run(["render", str(folder), "--rest", "--fresh"], new.append)
    again = next((line[6:] for line in new if re.fullmatch(r"Main: .+\.wav", line)), "")
    db = apart(again, str(sounds[state()])) if again else 0.0
    print(f"all of it rendered from nothing: {'the same samples' if db < -900 else f'{db:.0f} dB apart'}")
    one.end()
    return failed + (db > most), did


def walks(args: argparse.Namespace) -> int:
    from scripts import sessions

    if ZPKT.exists():
        os.environ.setdefault("ZPKT_PROGRAM", str(ZPKT))
    began, here = time.time(), np.random.default_rng(args.seed)
    with tempfile.TemporaryDirectory(prefix="zpkt-monkey-") as tmp, contextlib.ExitStack() as last:
        folder, may = Path(tmp), lambda: None
        try:
            if args.project:
                song, may = last.enter_context(sessions.copied(args.project, folder, 5.0, 0.01))
            else:
                from tests.daw import songs

                sessions.settings(folder, 0.01)
                song = songs.song(folder / "made up", args.seed).dir
            (folder / "sounds").mkdir()
            end = time.time() + args.minutes * 60
            failed, did = walk(song, args.walk, here, folder / "sounds", bool(args.project), may, end)
        except sessions.Stopped as why:
            print(f"Stopped: {why}")
            return 2
    counted = ", ".join(f"{count} {what}" for what, count in did.most_common())
    print(f"seed {args.seed}: {args.walk} steps, {failed} went wrong, {time.time() - began:.0f} s; {counted}")
    return 1 if failed else 0


def nameless(found: str) -> str:
    """What was found, without what could name something in the song."""
    known = re.match(r"(\d+, )?(quick|proved|the edited place): .* dB from itself$", found)
    return found if known else found.split(":")[0]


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
    p.add_argument("--kept", action="store_true", help="by `zpkt daw render`, with the plug-ins kept open")
    p.add_argument("--program", type=Path, help="the render in Rust, or with --kept the zpkt command")
    p.add_argument(
        "--walk", type=int, default=0, metavar="STEPS", help="a long row of steps by the chat, undo among them"
    )
    p.add_argument("--minutes", type=float, default=15.0, help="with --walk: when it takes no further step")
    p.add_argument("--names", action="store_true", help="print the edits too: they have a song's names in them")
    args = p.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: signal.raise_signal(signal.SIGINT))  # the plug-ins are closed all the same
    program = args.program or (ZPKT if args.kept else PROGRAM)
    if args.walk:
        return walks(args)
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
                kept = Kept(song, home, program, here, seen, given is not None) if args.kept else None
                try:
                    while len(row) < args.edits and time.time() < until:
                        row.append(edit(here, state, files))
                        others = [t["name"] for t in state.tracks if t["kind"] != "main"]
                        tracks = ["Main", str(here.choice(others))] if given is None else ["Main"]
                        tracks = [t for t in tracks if t in {x["name"] for x in song.tracks}]
                        states += 1
                        if kept is not None:
                            # What went before matters here, so nothing is left out: the seed makes all of it again.
                            found = kept.differs(row, tracks)
                            kept.slim()
                            if found:
                                failed += 1
                                said = found if args.names or given is None else nameless(found)
                                print(f"seed {seed}, edit {states}: {said}", flush=True)
                                print("".join(f"    {line}\n" for line in row) if args.names or given is None else "", end="", flush=True)  # fmt: skip
                                break
                        elif found := differs(song, twin, row, tracks, program, seen):
                            failed += 1
                            few, said = shrunk(row, lambda some: differs(song, twin, some, tracks, program, Counter()), until + 60)  # noqa: B023  # fmt: skip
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
                finally:
                    if kept is not None and (found := kept.end()):
                        failed += 1
                        print(f"seed {seed}: {nameless(found)}", flush=True)
                shutil.rmtree(home, ignore_errors=True)
        except KeyboardInterrupt:
            print("ended by hand")
    counted = ", ".join(f"{count} {what}" for what, count in seen.most_common())
    print(f"seeds from {args.seed}: {states} states, {failed} failed; {counted}")
    if states and set(seen) <= {"refused", "times corrected", "times at fault", "times no fault"}:
        print("nothing was compared: Python and Rust refused each of these, or the song itself (`zpkt daw plan`)")
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
