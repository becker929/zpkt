"""Whole sessions with `zpkt daw chat`, one message after another, each checked by code. For after a change to the chat.

    uv run python -m scripts.sessions replay                              # the made-up sessions and song, with recorded answers: free
    uv run python -m scripts.sessions replay --ask --most 0.10            # the same, and the real model answers
    uv run python -m scripts.sessions replay --project NAME --file FILE --ask --most 0.10     # a person's own, on this machine
    uv run python -m scripts.sessions goals --ask --most 0.10             # a second model has a goal, and chats until it is there

A single message on a tidy song passes where a conversation fails: each answer rests on the one before, and a mistake leads to the
next. So these are conversations, on a song whose names don't say what everything is.

**A session** is a list of steps (scripts/data/sessions.json). What has to hold after a message is in `must`
(scripts/session_judge.py): whether a track is heard is measured, not read. The other fields of a message:

    "say"       the words, as typed
    "right"     {"edits", "said", "listed"}: what a right answer does, in the model's own form
    "only_if"   {"wrong": ID}: it was typed only because that message was answered wrongly
    "here"      what the person listens to. Left out: the bars of the last card, as on the page. {"solo": NAME}: a key of it
    "answers"   what the model wrote, for a replay that asks nobody. Left out where it was right

Other steps: {"open": "4", "lines": [...]} is a saved version and a new conversation, and `lines` make the same of a song that has
no versions. {"lines": [...]} alone are edits by hand. {"new": true} and {"undo": true} are what they say.

**scripts/data/hw003-dec29.json** is a real session: 34 messages that Anthony typed on December 29, 2026, with what the model wrote
then. Its song is HW003 in plain tones, with the same names and bars. With `--project` it runs on the song itself.

**A replay soon leaves the person's path**, since a later message rests on the answer before it. So:

- A message that they typed only because of a wrong answer is left out, where the answer is right now.
- After a wrong answer the song and the conversation are put back, and the right edits are made. So the next message is judged on
  its own, and a mistake counts once.
- A session is right when each of its messages was right without that.

**A person's song is never written to.** `--project` copies it without its renders, and the copy is deleted. The copy has a data
folder of its own, so its plug-ins, its costs and its conversation are apart from the person's. It waits until nothing was edited or
rendered for `--quiet` minutes, and stops when that begins again. A session of
yours is yours: keep its file outside this repository.

**`--names`** is for a song whose tracks were renamed since its sessions were typed (scripts/session_names.py).

**What it costs.** It stops before a message once `--most` dollars are spent. What leaves the machine is what the chat sends.

It can't tell whether anything sounds good.
"""

from __future__ import annotations

import argparse
import contextlib
import inspect
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from scripts import session_judge as judge
from scripts import session_names

from zpkt.daw import chat, edits, openrouter, places, renders, runs, tidy
from zpkt.daw.model import MAIN_ID, PROJECT, VERSION, Project, ProjectError
from zpkt.daw.words import BAR

Row = dict[str, Any]
FILE = Path(__file__).parent / "data/sessions.json"
LEFT_BEHIND = (
    "renders",
    "refs",
    "patch",
    "lab",
    "runs",
    "cache",
)  # of a song's folder: gigabytes, and all of it is made again
RATE = 44100
MOST_GB = 2.0  # that a copy of a song may take
CACHE_GB = 6.0  # that its cache may take. A whole song of 60 tracks takes two or three
FREE_GB = 6.0  # on each disk that a run writes to. With less it stops


# ---- a made-up song ----------------------------------------------------------------------------------------------------


def made_up(folder: Path, song: Row) -> Project:
    """A song of tones, one for each track, that zpkt daw plays without any plug-in. Its faults are those of a real one: a
    beat whose names don't say so, a muted group, a track that is muted in some bars, and one that is ducked by another."""
    import soundfile as sf

    sounds = folder / "sounds"
    sounds.mkdir(parents=True)
    project = Project.new(folder / "project", song["name"], song["tempo"])
    ids = {name: n for n, name in enumerate(song["tracks"], 1)}
    project.data["version"] = VERSION
    project.data["tracks"] = [
        {
            "id": ids[name], "name": name, "kind": row.get("kind", "audio"), "group": ids.get(row.get("in"), -1), "pan": 0.0, "on": True,
            "xml": "", "flags": [], "devices": [], "clips": [], "out": "group" if row.get("in") else "main",
            "volume": 10 ** (row.get("db", 0) / 20), "sends": [],
        }
        for name, row in song["tracks"].items()
    ]  # fmt: skip
    main = {"id": MAIN_ID, "name": "Main", "kind": "main", "group": -1, "out": "none", "volume": 1.0, "sends": []}
    project.data["tracks"].append({"pan": 0.0, "on": True, "xml": "", "flags": [], "devices": [], "clips": [], **main})
    long = 60 / song["tempo"] * BAR
    for track, row in zip(project.data["tracks"], song["tracks"].values(), strict=False):
        if by := row.get("ducked_by"):  # a compressor that listens to another track
            squeeze = {"device": "Compressor2", "threshold": 0.02, "ratio": 8.0, "attack": 1.0, "release": 60.0, "knee": 6.0, "peak": True,
                       "look": 0, "gain": 0.0, "makeup": False, "wet": 1.0, "key_cut": None, "keyed": True}  # fmt: skip
            xml = project.put(b"<Compressor2/>")
            track["devices"] = [{"kind": "live", "tag": "Compressor2", "name": "Duck", "on": True, "index": 0, "xml": xml, "print": xml[:40],
                                 "automated": False, "role": "audio", "native": squeeze, "key": {"track": ids[by], "tap": "TrackOut"}}]  # fmt: skip
    for name, row in song["tracks"].items():
        for a, b in row.get("bars", []):
            at = np.arange(round((b - a + 1) * long * RATE)) / RATE
            file = sounds / f"{ids[name]}-{a}.wav"
            sf.write(file, 0.2 * np.sin(2 * np.pi * row["hz"] * at) * np.exp(-6 * (at % (long / BAR))), RATE)
            edits.change(project, f"{name}: audio {BAR * (a - 1):g} {file}")
    for line in song.get("lines", []):
        edits.change(project, line)
    project.data["edits"] = []
    project.save()
    runs.register(project)
    return project


# ---- who answers -------------------------------------------------------------------------------------------------------


class Recorded:
    """A door that asks nobody: it gives the answers of a recording, each question the next one, and the last one again.

    They answer the message as it was typed. A chat that puts a name in place of "the third" asks something else, which the
    recording can't answer. Then a right answer is given, so that the chat is judged by its own part."""

    def __init__(self) -> None:
        self.words, self.answers, self.right, self.at = "", list[str](), "", 0

    def begin(self, words: str, answers: Sequence[str], right: str = "") -> None:
        self.words, self.answers, self.right, self.at = " ".join(words.split()), list(answers), right, 0

    def warm(self) -> None:
        pass

    def ask(self, turns: Sequence[tuple[str, str]]) -> openrouter.Answer:
        self.at += 1
        text = self.answers[min(self.at, len(self.answers)) - 1] if self.answers else ""
        if self.right and not any(who == "user" and said.startswith(self.words) for who, said in turns[-3:]):
            text = self.right
        if not text:
            raise openrouter.Failed("this message has no recorded answer")
        return openrouter.Answer(text, "recorded", "nobody", 0.0, 0.0, 0.0)

    def ask_all(self, minds: Any, rules: str, song: str, each: Sequence[Any]) -> list[openrouter.Answer | openrouter.Failed]:  # fmt: skip
        out = list[openrouter.Answer | openrouter.Failed]()
        for turns in each:
            try:
                out.append(self.ask(turns))
            except openrouter.Failed as why:
                out.append(why)
        return out

    def close(self) -> None:
        pass


def _with_names(edits: Sequence[Row], listed: Sequence[str]) -> list[Row]:
    """{"track": {"listed": 3}} is the third track of the list that the chat gave."""
    out = list[Row]()
    for one in edits:
        if isinstance(track := one.get("track"), dict):
            if track["listed"] > len(listed):
                continue
            one = {**one, "track": listed[track["listed"] - 1]}
        out.append(one)
    return out


def written(step: Row, listed: Sequence[str]) -> str:
    """A right answer to a message, as the model writes it."""
    right = step.get("right") or {}
    lines = [json.dumps(one) for one in _with_names(right.get("edits", []), listed)]
    return "\n".join([*lines, *([right["said"]] if right.get("said") else [])]) or "There is nothing to change."


# ---- one session -------------------------------------------------------------------------------------------------------


class Stopped(RuntimeError):
    """The run ends here: the money is spent, a disk has little room, or the person works on the song."""


@dataclass
class Told:
    """What came of a message."""

    id: str
    say: str
    verdict: str  # "right", "wrong", "skipped"
    why: list[str] = field(default_factory=list)
    said: str = ""
    model: str = ""
    dollars: float = 0.0
    seconds: Row = field(default_factory=dict)
    judged_s: float = 0.0
    versions: list[str] = field(
        default_factory=list
    )  # what each does, where it offered several. The first one was judged


class Session:
    """A song and a conversation about it, as the page has it."""

    def __init__(self, load: Callable[[], Project], door: Any, may: Callable[[], object] = lambda: None) -> None:
        self.talk = chat.Chat(load, door=door)
        self.load, self.door, self.may = load, door, may
        self.first = self.held  # what a conversation of a song without versions begins with
        self.right = False  # with a recording: its answers are left aside, and each one is right
        self.here: Row | None = None  # what the person listens to
        self.listed = list[str]()  # the tracks of the list that the chat gave last
        self._sounds = dict[bytes, dict[tuple[str, ...], np.ndarray]]()  # of the last song: it is often asked for twice
        self.names = session_names.Names()  # what the song's tracks are called now, where that is something else
        self.needs = 0.0  # GB that have to be free. A made-up song needs next to nothing
        self._takes_here = "here" in inspect.signature(self.talk.say).parameters  # an older chat doesn't

    def end(self) -> None:
        """Closes the plug-ins that this data folder's program holds open."""
        self.talk._get_old()
        if self.talk._measures is not None:
            self.talk._measures.join(60)
        self.talk.run(["keep", "--stop"], lambda _line: None)

    def ready(self, most: float = 60.0) -> None:
        """What each track plays is measured before a message, as it is while a person types (zpkt.daw.chat_sees)."""
        if not self.talk._begin_plays() and self.talk._measures is not None:
            self.talk._measures.join(most)

    def song(self, data: bytes | None = None) -> Project:
        project = self.load()
        return Project(project.dir, json.loads(data)) if data is not None else project

    @property
    def held(self) -> bytes:
        return (self.talk.dir / PROJECT).read_bytes()

    def run(self, argv: Sequence[str], hears: Callable[[str], object]) -> int:
        """A command for the judge, which renders the whole song many times."""
        code = self.talk.run(argv, hears)
        make_room(self.load(), self.needs)
        return code

    def say(self, words: str, here: Row | None = None) -> tuple[Row, judge.After]:
        """The card, and the song before and after."""
        self.may()
        make_room(self.load(), self.needs)
        self.ready()
        was, listed, more = self.held, self.listed, {"here": here or self.here} if self._takes_here else {}
        bars = (more.get("here") or self.here or {}).get("bars") or ()
        turn = asdict(self.talk.say(words, **more))
        if turn["versions"] and not turn["kept"]:  # nobody can say which one a person would take
            turn = asdict(self.talk.keep(turn["id"], "A"))
        self.listens(turn)
        now = self.held
        if now not in self._sounds:
            self._sounds = {now: {}}
        return turn, judge.After(turn, self.song(was), self.song(), self.run, listed, bars, self._sounds[now])

    def listens(self, turn: Row) -> None:
        """The page plays the new card, so that is what the person hears now."""
        if bars := judge.plays_bars(turn):
            key = "A" if turn["versions"] else "before" if turn.get("solos") else "after"
            self.here = {"bars": bars, "at": bars[0], "id": turn["id"], "key": key}
        self.listed = [row["name"] for row in turn.get("solos") or []] or list(turn.get("listed") or []) or self.listed

    def place(self, asked: Row | None) -> Row | None:
        """What a step says that the person listens to."""
        if asked and "solo" in asked:
            for turn in reversed(self.talk.book.turns()):
                keys = [row["name"] for row in turn.get("solos") or []]
                if asked["solo"] in keys:
                    return {**(self.here or {}), "id": turn["id"], "key": f"solo{keys.index(asked['solo']) + 1}"}
            return self.here  # there is no such key, so they still hear the last card
        return asked or self.here

    def put_right(self, was: bytes, last: int, step: Row) -> None:
        """Takes back all since the turn `last`, and does what a right answer to this message does."""
        self.talk._get_old()
        for turn in reversed([turn for turn in self.talk.book.turns() if turn["id"] > last]):
            self.talk.book.add(type="undo", of=turn["id"])
        self.talk._put_back(was)
        right = step.get("right") or {}
        self.listed = list(right.get("listed", self.listed))
        turn = chat.Turn(step["say"], id=self.last + 1, said=right.get("said", ""))
        if "listed" in right and hasattr(turn, "listed"):
            turn.listed = list(right["listed"])
        project = self.song()
        if some := judge.whole(_with_names(right.get("edits", []), self.listed), project):
            self.talk._make(turn, some, project, lambda *_: None, time.perf_counter())
        if some or turn.said:
            self.talk.book.add(type="turn", **asdict(turn))
            self.listens(asdict(turn))

    @property
    def last(self) -> int:
        return max((row["id"] for row in self.talk.book.rows() if row["type"] == "turn"), default=0)

    def replay(self, steps: Sequence[Row], tell: Callable[[Told], object] = lambda _row: None) -> list[Told]:
        """Each message of a session, and whether it was answered right."""
        out, wrong = list[Told](), set[str]()
        open_: tuple[bytes, int, Row] | None = None  # the song before a message that was answered wrongly

        def close() -> None:
            nonlocal open_
            if open_ is not None:
                self.put_right(*open_)
            open_ = None

        for n, step in enumerate(steps):
            if "say" not in step:
                close()
                self._by_hand(step)
                continue
            its, only = str(step.get("id", n + 1)), step.get("only_if") or {}
            if only and str(only["wrong"]) not in wrong:
                out.append(Told(its, step["say"], "skipped"))
                tell(out[-1])
                continue
            if not only:
                close()
            was, last = (self.held, self.last) if open_ is None else open_[:2]
            if isinstance(self.door, Recorded):
                right = written(step, self.listed)
                self.door.begin(step["say"], [right] if self.right else step.get("answers") or [right], right)
            turn, after = self.say(step["say"], self.place(step.get("here")))
            began = time.perf_counter()
            why = judge.wrong(step.get("must", []), after)
            out.append(Told(its, step["say"], "wrong" if why else "right", why, judge.answer(turn), turn["model"], turn["dollars"],
                            turn["seconds"], round(time.perf_counter() - began, 2),
                            [v.get("says") or "; ".join(v["changed"]) for v in turn["versions"]]))  # fmt: skip
            tell(out[-1])
            if why:
                wrong.add(its)
                open_ = open_ or (was, last, step)
            else:
                open_ = None
        return out

    def _by_hand(self, step: Row) -> None:
        self.talk._get_old()
        if "open" in step:
            if self.talk.saved():
                self.talk.open(step["open"])
            else:  # the song in tones has no versions, but the lines that make the same of it
                self.talk._put_back(self.first)
                self._by_hand({"lines": step["lines"]})
            if lines := self.names.lines(self.load()):
                self._by_hand({"lines": lines})
            self.talk.new()
            self.here = None
        elif step.get("new"):
            self.talk.new()
            self.here = None
        elif step.get("undo"):
            self.talk.undo()
        elif step.get("lines") == []:
            pass
        elif "lines" in step:
            said = list[str]()
            if self.talk.run(["set", str(self.talk.dir), *step["lines"]], said.append):
                raise ProjectError(" ".join(said[-2:]))
        else:
            raise ValueError(f"no such step: {step}")


def with_names(args: argparse.Namespace, session: Session, held: Row) -> tuple[Row, session_names.Names]:
    """The sessions and goals of the file with the names that the song has now, and those names."""
    if not args.names:
        return held, session.names
    held = session_names.marked(held, args.names)
    names = session_names.of_file(args.names)
    if args.project:  # its versions have the old ones
        now, old = session.song(session.held), list[Project]()
        for key in sorted({str(step["open"]) for some in ("sessions", "goals") for row in held[some] for step in row.get("steps", []) if "open" in step}):  # fmt: skip
            session.talk.open(key)
            old.append(session.song(session.held))
        session.talk._put_back(json.dumps(now.data).encode())
        names = session_names.Names.between(old, now)
        if not names.new:
            raise Stopped("this song still has its old names")
    return {**held, **{some: session_names.put(held[some], names) for some in ("sessions", "goals")}}, names


# ---- a second model that wants something -------------------------------------------------------------------------------

PERSON = """You make music. You are in a chat that edits your song. You want to reach a goal, and you type one message at a time.
You see only what the chat answers, and what you hear is told to you in words. You hear it right: when it tells that something isn't
there, it isn't, whatever the chat says.
Write as a person types on a phone: short, plain and lower case, one thing at a time. Say what you hear and what you want. You don't know how
the chat works inside, and you know a track's name only once the chat has said it.
When an answer goes wrong, say so, or try it in other words. Never repeat a message word for word.
Answer with the message alone. When you have what you want, answer DONE. When it leads nowhere, answer GIVE UP."""


def hears(goal: Row, after: judge.After) -> tuple[bool, str]:
    """Is the goal reached, and what a person hears of it. Never which tracks are meant: they'd have to find out."""
    told, all_ = list[str](), True
    for part in goal["must"]:
        fine = not judge.wrong([part], after)
        all_ = all_ and fine
        if words := part.get("then" if fine else "else"):
            told.append(words)
    return all_, " ".join(told)


def chats(session: Session, goal: Row, most: int = 8) -> tuple[bool, list[Row]]:
    """A second model chats until the goal is there. How it ended, and the messages."""
    begin, spent = session.song(session.held), session.talk.spent
    nothing = asdict(chat.Turn(""))
    _there, sound = hears(goal, judge.After(nothing, begin, begin, session.run))
    talked, out = [("user", f"WHAT YOU HEAR NOW: {sound}\nYour first message:")], list[Row]()
    want = f"YOUR GOAL: {goal['goal']}"
    for n in range(most):
        session.may()
        if isinstance(session.door, Recorded):
            words = goal["messages"][n] if n < len(goal.get("messages", [])) else "GIVE UP"
        else:
            got = session.talk.door.ask((openrouter.QUICK,), PERSON, want, talked)
            spent.add(got.dollars)
            words = got.text.strip().strip('"')
        if re.match(r"\W*(done|give up)\b", words, re.I):
            out.append({"say": words, "said": "", "hears": sound})
            break
        if isinstance(session.door, Recorded):
            session.door.begin(words, goal["answers"][n])
        turn, after = session.say(words)
        after.before = begin  # what was changed on the way counts as well
        there, sound = hears(goal, after)
        out.append({"say": words, "said": judge.answer(turn), "hears": sound, "seconds": turn["seconds"], "model": turn["model"]})  # fmt: skip
        if there:
            return True, out
        plays = judge.plays_bars(turn)
        what = f"\nYou now listen to bars {plays[0]} to {plays[1]} of the song." if plays else ""
        talked += [("assistant", words), ("user", f"THE CHAT: {judge.answer(turn) or '(nothing)'}{what}\nWHAT YOU HEAR NOW: {sound}\nYour next message:")]  # fmt: skip
    return False, out


# ---- room on the disk --------------------------------------------------------------------------------------------------


def make_room(project: Project, needs: float) -> None:
    """Lets go of what a run made and nobody needs any more. Raises `Stopped` when a disk still has less than `needs` GB."""
    tidy.trim_cache(project, CACHE_GB)
    tidy.trim_fast()
    renders.trim(project)
    for folder in (project.dir, places.cache(project), Path(tempfile.gettempdir())):
        there = next(one for one in (folder, *folder.parents) if one.is_dir())
        if (free := shutil.disk_usage(there).free / 1e9) < needs:
            raise Stopped(f"only {free:.1f} GB are free on the disk of {there}, and a run needs {needs:g}")


@contextlib.contextmanager
def quick_folder() -> Iterator[Path | None]:
    """A folder for the copy's cache on the fast disk that the rig names, if there is room on it. So a run is as quick as the
    person's own work."""
    home = places.fast()
    if home is None or not home.is_dir() or shutil.disk_usage(home).free / 1e9 < FREE_GB + 2 * CACHE_GB:
        yield None
        return
    with tempfile.TemporaryDirectory(prefix=".zpkt-sessions-", dir=home.parent, ignore_cleanup_errors=True) as folder:
        yield Path(folder)


# ---- a person's song, in a copy ----------------------------------------------------------------------------------------


def touched(song: Path, home: Path) -> float:
    """When the person last edited this song, rendered it or typed to its chat."""
    seen = [song / PROJECT, song / "runs", *(home / "chat").glob("*.jsonl")]
    return max((file.stat().st_mtime for file in seen if file.exists()), default=0.0)


@contextlib.contextmanager
def copied(name: str, folder: Path, quiet: float, most: float) -> Iterator[tuple[Path, Callable[[], None]]]:
    """The person's song without its renders, as a project of its own, and what says whether the work may go on. The copy is
    gone at the end, and the song has to be as it was."""
    song, home, began = runs.find(name).dir, runs.home(), time.time()
    if (ago := began - touched(song, home)) < quiet * 60:
        raise Stopped(f"this song was used {ago / 60:.0f} minutes ago, so nothing was started")
    some = [file for part in song.iterdir() if part.name not in LEFT_BEHIND for file in (part, *part.rglob("*"))]
    if (size := sum(file.lstat().st_size for file in some) / 1e9) > MOST_GB:
        raise Stopped(f"a copy of this song would take {size:.1f} GB")
    was, to = (song / PROJECT).read_bytes(), folder / "song"
    shutil.copytree(song, to, ignore=shutil.ignore_patterns(*LEFT_BEHIND), symlinks=True)
    settings(folder, most)
    runs.register(Project.load(to))

    def may() -> None:
        if touched(song, home) > began:
            raise Stopped("the song is in use")

    try:
        yield to, may
    finally:
        shutil.rmtree(to, ignore_errors=True)
        same = (song / PROJECT).read_bytes() == was
        print("The song itself is as it was." if same else "THE SONG ITSELF CHANGED MEANWHILE.", flush=True)


@contextlib.contextmanager
def a_song(args: argparse.Namespace, folder: Path, most: float) -> Iterator[tuple[Path, Callable[[], None]]]:
    """The song that these arguments mean: a copy of a person's, or the file's made-up one."""
    if args.project:
        with quick_folder() as quick, copied(args.project, folder, args.quiet, most) as held:
            if quick is not None:
                places.set_fast(quick, CACHE_GB)
            yield held
        return
    settings(folder, most)
    yield made_up(folder, json.loads(args.file.read_text())["song"]).dir, lambda: None


@contextlib.contextmanager
def a_folder(args: argparse.Namespace) -> Iterator[Path]:
    """A folder for the time of a run: the one that is named, or beside the person's song, on its disk. The program that holds the
    plug-ins may still write into it while it ends."""
    home = args.tmp or (runs.find(args.project).dir.parent if args.project else None)
    folder = Path(tempfile.mkdtemp(prefix=".zpkt-sessions-" if home else "zpkt-sessions-", dir=home))
    try:
        yield folder
    finally:
        for _ in range(4):  # it writes its log last, and makes the folder again for that
            time.sleep(0.5)
            shutil.rmtree(folder, ignore_errors=True)


def settings(folder: Path, most: float) -> None:
    """A data folder of its own: other plug-ins, other costs, another conversation."""
    from zpkt.ableton_live import config

    os.environ |= {"ZPKT_DATA_DIR": str(folder / "data"), "ZPKT_DAW_CHAT": "true", "ZPKT_EDIT_MODEL_SHADOW": "false",
                   "ZPKT_DAW_CHAT_DOLLARS": f"{most:g}", "ZPKT_DAW_CHAT_OFFLINE": "",
                   "ZPKT_DAW_CHAT_PROGRAM": os.environ.get("ZPKT_PROGRAM", "")}  # fmt: skip
    config.rig.cache_clear()
    places.set_renders(2)


# ---- the command -------------------------------------------------------------------------------------------------------


def report(rows: Sequence[tuple[str, list[Told]]], spent: float, cut: int = 0) -> str:
    """`spent`: all of it, also for a message that an error broke off. `cut`: sessions that a limit ended before their last message, which are not counted as whole."""
    every = [row for _name, some in rows for row in some if row.verdict != "skipped"]
    right = sum(row.verdict == "right" for row in every)
    whole = sum(all(row.verdict != "wrong" for row in some) for _name, some in rows)
    first = sorted(row.seconds["playing"] for row in every if row.seconds.get("playing"))
    if cut and all(row.verdict != "wrong" for row in rows[-1][1]):
        whole -= 1
    out = f"{right} of {len(every)} messages right, {whole} of {len(rows) - cut} sessions right from the first message to the last"
    out += ". 1 was cut short" if cut else ""
    left = sum(len(some) for _name, some in rows) - len(every)
    out += f". {left} left out: they were typed only because of a wrong answer" if left else ""
    out += f"\n${spent:.4f}"
    return out + (f", heard after {first[len(first) // 2]:.1f} s (median), {first[-1]:.1f} s at most" if first else "")


def shown(row: Told) -> str:
    mark = {"right": "right  ", "wrong": "WRONG  ", "skipped": "left out"}[row.verdict]
    lines = [f"{mark} {row.id}: {row.say}"]
    lines += [f"          - {why}" for why in row.why]
    if row.versions:
        lines += [f"          offered {len(row.versions)} versions, the first is judged: {' | '.join(row.versions)}"]
    if row.said:
        lines += [f"          the chat: {' | '.join(row.said.splitlines())[: 300 if row.verdict == 'wrong' else 140]}"]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=("replay", "goals"))
    p.add_argument("--file", type=Path, default=FILE, help="the sessions and the goals")
    p.add_argument("--project", help="a project of this rig, in a copy. Without it: the file's made-up song")
    p.add_argument(
        "--names", type=Path, help="the song's tracks have new names since: a file for scripts/session_names.py"
    )
    p.add_argument("--only", help="sessions and goals with this in their name")
    p.add_argument("--ask", action="store_true", help="ask the real model, which costs money")
    p.add_argument("--right", action="store_true", help="without --ask: a model that always answers right")
    p.add_argument("--most", type=float, default=0.10, help="dollars, at which it stops")
    p.add_argument("--minutes", type=float, default=15.0, help="after which it asks nothing more")
    p.add_argument("--times", type=int, default=1)
    p.add_argument("--quiet", type=float, default=5.0, help="minutes without a change by the person before it begins")
    p.add_argument("--json", type=Path, help="write all of it into this file, after each message anew")
    p.add_argument("--tmp", type=Path, help="where it works. Without it: beside the person's song")
    args = p.parse_args(argv)
    held = json.loads(args.file.read_text())
    began = time.time()
    with a_folder(args) as folder, contextlib.ExitStack() as last:
        try:
            song, quiet = last.enter_context(a_song(args, folder, args.most))
            session = Session(lambda: Project.load(song), Recorded())
            held, names = with_names(args, session, held)
            session.end()
        except Stopped as why:
            print(f"Stopped: {why}")
            return 2
        some = [
            row for row in held["sessions" if args.what == "replay" else "goals"] if (args.only or "") in row["name"]
        ]
        rows, goals = list[tuple[str, list[Told]]](), list[Row]()

        def may() -> None:
            quiet()
            if chat.Spent().today() >= args.most:
                raise Stopped(f"${args.most:g} is spent")
            if time.time() - began > args.minutes * 60:
                raise Stopped(f"{args.minutes:g} minutes are up")

        def keep() -> None:
            if args.json:
                told = [{"name": name, "steps": [asdict(one) for one in some]} for name, some in rows] or goals
                args.json.write_text(json.dumps(told, ensure_ascii=False, indent=1))

        def came(one: Told) -> None:
            rows[-1][1].append(one)
            print(shown(one), flush=True)
            keep()

        first, cut, code = (song / PROJECT).read_bytes(), 0, 0
        try:
            for row in some * args.times:
                session = Session(lambda: Project.load(song), None if args.ask else Recorded(), may)
                session.right, session.first = args.right, first
                session.names = names
                session.needs = FREE_GB if args.project else 0.0
                session.talk._get_old()
                session.talk._put_back(first)
                session.talk.new()
                print(f"\n# {row['name']}", flush=True)
                if args.what == "replay":
                    rows.append((row["name"], []))
                    session.replay(row["steps"], came)
                    continue
                for step in row.get("steps", []):
                    session._by_hand(step)
                there, talked = chats(session, row)
                goals.append({"name": row["name"], "there": there, "talked": talked})
                for one in talked:
                    print(f"  > {one['say']}\n    {' | '.join(one['said'].splitlines())[:300]}\n    [{one['hears']}]")
                print(f"  {'THERE' if there else 'NOT THERE'} after {len(talked)} messages", flush=True)
        except Stopped as why:
            print(f"\nStopped: {why}")
            cut = int(bool(rows))
        except Exception:  # what it cost and what came of it so far is told all the same
            print(f"\nBROKEN OFF by an error:\n{traceback.format_exc()}", flush=True)
            cut, code = int(bool(rows)), 1
        finally:
            spent = chat.Spent().today()
            session.end()
        if args.what == "replay":
            print(f"\n{report(rows, spent, cut)}, {time.time() - began:.0f} s in all")
        else:
            there = [row for row in goals if row["there"]]
            many = sorted(len(row["talked"]) for row in there)
            print(f"\n{len(there)} of {len(goals)} goals reached" + (f", in {', '.join(map(str, many))} messages" if many else ""))  # fmt: skip
            print(f"${spent:.4f}, {time.time() - began:.0f} s in all")
        keep()
    return code


if __name__ == "__main__":
    sys.exit(main())
