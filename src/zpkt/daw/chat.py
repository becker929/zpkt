"""`zpkt daw chat`: a message in plain words becomes edits in the song, and the changed bars play.

    zpkt daw chat SONG                                 a conversation: type, and hear it. ctrl-D ends it
    zpkt daw chat SONG "hats down 2 dB in the drop"    one message. The next one goes on from it
    zpkt daw chat SONG --undo                          the song as it was before the last message
    zpkt daw chat SONG --show "hats down 2 dB"         what would leave this machine, and nothing is sent

**It is off until `daw_chat = true` is in `rig.toml`**, because it sends words of yours away. A quick model answers
(zpkt.daw.openrouter: which one, and who runs it). A slower and stronger one is asked in three cases: nobody else answers, an
edit of the quick one can't be made, or the message begins with "careful:". Without internet a small model on this machine can take
the simple messages, once `daw_chat_offline` names one (zpkt.daw.offline).

**What leaves this machine** is `openrouter.body_of`, and nothing else: rules that are always the same, the song in one line a
track (`chat_words.told`), up to `BEFORE` earlier messages of this conversation with their edits, and the message. `--show`
prints it. No path, no sound and not the song's name is in it.

**A message is one step.** The model's edits are tried on a copy of the song first. They are kept all at once by `zpkt daw
set`, or none is. An edit that can't be made is named, with why. An answer that breaks off changes nothing.

**Each step can be heard against the one before.** `Turn.before` and `Turn.after` are two files with the same bars, old and new.
`undo` keeps the old one: the project's file is put back as it was, to the last letter.

**A vague message gets several versions** (`chat_checks.vague`: "make the drop bigger"). They are asked for side by side, each
to go about it in its own way, and rendered with `zpkt daw render --variant`, so the song stays as it is. `keep` makes one.
It also goes back and forth between the old song and the new one, or between versions, as often as the person likes.

**A message that can mean several things** ("unmute the kick", in a song with two) gets a version for each meaning, two to four, in
one answer. Each is named by what it does, the best guess first (`chat_words.readings`, `Chat._meanings`). Those that sound the same
are one. Where one meaning is left, it is made as ever.

**More kinds of edits** (notes, and what else zpkt.daw.chat_kinds names) are told to the model only when a message needs them.

**A question about the sound** ("does the bass mask the kick?") is answered by measuring, with no model (zpkt.daw.chat_hears).

**An edit that the message doesn't back up is made, and said to be doubtful** (zpkt.daw.chat_checks).

**The edits and the sound are made by commands**: `zpkt daw set` and `zpkt daw render`. So another `zpkt` can make them too:
`daw_chat_program`, or the program in Rust, if that is there (zpkt.program). And an edit goes through shadow mode like any agent's, with your own words as its
prompts.

**A page can use it as it is**: `Chat.say` takes a message and answers a `Turn`, which is plain data (`asdict`). `tell` hears of
each thing as soon as it is there: "edits", "playing", "whole", "options", and for versions "versions" and "version".

The conversation, what it cost and the songs of before are in `<data_dir>/daw/chat`, on this machine only, for its owner alone.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from zpkt import program as programs
from zpkt.ableton_live import config
from zpkt.daw import (
    chat_beats,
    chat_checks,
    chat_ears,
    chat_heard,
    chat_hears,
    chat_kinds,
    chat_order,
    chat_play,
    chat_sees,
    chat_solo,
    chat_tracks,
    chat_words,  # fmt: skip
    offline,
    openrouter,
    runs,
)
from zpkt.daw import versions as on_the_shelf
from zpkt.daw.model import PROJECT, Project, ProjectError
from zpkt.daw.words import BAR

Row = dict[str, Any]
Tell = Callable[[str, Row], object]
BEFORE = 8  # earlier messages that go along
REST_S = 6 * 3600.0  # after so long a conversation is another one
UNDOS = 20  # songs of before that are kept
SESSION = "ZPKT_CHAT_SESSION"  # names the conversation for shadow mode's log (zpkt.daw.asked)
CAREFUL = re.compile(r"\s*careful(?:ly)?\s*[:,]\s*", re.I)
FIRST = re.compile(r"first, beats (?P<begin>[\d.]+) to (?P<end>[\d.]+) of (?P<name>.+?): (?P<file>.+) \(in [\d.]+ s")
ALONE = re.compile(r": (?P<file>[^:]+\.wav)$")  # and what `zpkt daw render --track` says
GATE = re.compile(r"\bgate\b|\bexpander\b", re.I)  # a device that may let nothing through
ROUND = 8  # bars that a kind's versions play, where the edited tracks are heard for so long
VERSION = re.compile(r"Main \[.*\]: (?P<file>.+\.wav)")  # what `zpkt daw render --variant` says
LOOKED = r"(?:track|sounds|find|knobs|notes|measure|history)\b"  # how the head of a look's answer begins
NAMES = "ABCDEFGH"  # of the versions, as many as a message may get
USUAL = 3  # versions, where nothing says how many
OLD = ("now", "before")  # the names of the song as it was, beside versions and beside a clear edit
MADE = re.compile(r".*: \d+ edit\(s\)")  # what `zpkt daw set` says once the song is saved
STOPPED = "zpkt was stopped before this could be played"
UNDONE = "no edit was made for this part, and the model didn't say why"
RATE = 44100


def _nobody(_what: str, _row: Row) -> None:
    """Nobody listens."""


class Off(ProjectError):
    """The switch is off."""


@dataclass
class Turn:
    """What came of one message."""

    message: str
    id: int = 0
    edits: list[Row] = field(default_factory=list)  # those that were made, complete (zpkt.daw.orders)
    lines: list[str] = field(default_factory=list)  # and as lines of `zpkt daw set`
    changed: list[str] = field(default_factory=list)  # in words, a line for each thing
    short: dict[str, str] = field(default_factory=dict)  # one line for a field that is long: {field: line}
    left_out: list[Row] = field(default_factory=list)  # {"edit", "why"}: what could not be made
    doubts: list[Row] = field(default_factory=list)  # {"edit", "why"}: made, but the message doesn't say so
    silent: str = ""  # why nobody can hear this edit, where that is so. To be shown at the A/B
    missing: list[str] = field(
        default_factory=list
    )  # a line for each track that the sound goes without: it can't be played yet
    without: list[Row] = field(default_factory=list)  # {"track", "what", "heard"}: the same (zpkt.daw.chat_ears.gone)
    said: str = ""  # the model's own words: an answer, a question back, or which part is not done
    failed: str = ""  # why nothing was changed, where that is a fault
    model: str = ""
    host: str = ""
    asked_before: list[Row] = field(default_factory=list)  # hosts that did not do: {"model", "host", "why"}
    dollars: float = 0.0
    bars: list[int] = field(default_factory=list)  # that `before` and `after` play, first and last
    before: str = ""  # two sound files with the same bars
    after: str = ""
    louder: float | None = None  # dB that `after` is louder: the louder one always seems better
    song: str = ""  # the whole song's file
    song_before: str = ""  # and as it was
    versions: list[Row] = field(default_factory=list)  # several to choose from, and none is made: see `Chat._offer`
    kept: str = ""  # which is in the song: "after" or "before", and with versions "A", "now" ... See `Chat.keep`
    no_sound: str = ""  # why there is nothing to hear, though the edits are made
    here: bool = False  # answered by measuring, on this machine: `said` and the edits' sizes go to no model later
    offer: list[Row] = field(default_factory=list)  # edits that a "yes" to `said` makes
    again: Row = field(default_factory=dict)  # what to measure once the edits are made (zpkt.daw.chat_hears)
    solos: list[Row] = field(default_factory=list)  # {"name", "file", "bars"}: tracks alone (zpkt.daw.chat_solo)
    in_order: bool = False  # the person wants to hear them one after another
    listed: list[str] = field(
        default_factory=list
    )  # the tracks that this answer counts: "the third" (zpkt.daw.chat_order)
    typed: str = ""  # the message as it was typed, where "the third" stands as a name in `message`
    plays: Row = field(default_factory=dict)  # {"from", "to"}: bars that the person asked to hear (zpkt.daw.chat_play)
    looked: list[str] = field(default_factory=list)  # what the model looked up in the song (zpkt.daw.chat_sees)
    options: str = ""  # the small edit model's own edits (zpkt.daw.shadow)
    seconds: Row = field(default_factory=dict)  # since the message: "answer", "edits", "playing", "whole"

    @property
    def ok(self) -> bool:
        return not self.failed


def stands(turn: Row) -> bool:
    """Is what this message did in the song now?"""
    return bool(turn["lines"]) and turn["kept"] not in OLD


# ---- the commands --------------------------------------------------------------------------------------------------------

Hears = Callable[[str], object]


def another(program: str, session: str = "") -> Callable[[Sequence[str], Hears], int]:
    """Runs `PROGRAM daw ...`, and gives each line that it prints to who listens, as it comes. `session` names the
    conversation, so that shadow mode finds the message behind an edit."""
    env = {**os.environ, "PYTHONUNBUFFERED": "1", **({SESSION: session} if session else {})}

    def run(argv: Sequence[str], hears: Hears) -> int:
        try:
            made = subprocess.Popen([program, "daw", *argv], env=env, text=True,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)  # fmt: skip
        except OSError as why:
            hears(f"{program} does not start: {why.strerror}")
            return 1
        assert made.stdout is not None
        for line in made.stdout:
            hears(line.rstrip("\n"))
        return made.wait()

    return run


def program_of(rig: config.Rig) -> str:
    """The `zpkt` that makes the edits and the sound, "" for this process. Two of them would close each other's plug-ins, so it
    is the one that the person uses."""
    if rig.daw_chat_program:
        return rig.daw_chat_program
    return str(programs.in_rust() or "")


class _Ears(io.TextIOBase):
    """Standard output while commands run in this process, several at once: each thread's words go to who listens to it."""

    def __init__(self, was: Any) -> None:
        self.was, self.to = was, dict[int, Hears]()
        self._rest = dict[int, str]()

    def writable(self) -> bool:
        return True

    def flush(self) -> None:
        with contextlib.suppress(ValueError):  # it is closed already
            self.was.flush()

    def isatty(self) -> bool:
        return bool(self.was.isatty())

    def fileno(self) -> int:
        return int(self.was.fileno())

    def write(self, text: str) -> int:
        me = threading.get_ident()
        if me not in self.to:
            self.was.write(text)
            return len(text)
        *lines, self._rest[me] = (self._rest.get(me, "") + text).split("\n")
        for line in lines:
            self._give(me, line)
        return len(text)

    def _give(self, me: int, line: str) -> None:
        """Who listens may print too, and that is for the person."""
        hears = self.to.pop(me)
        try:
            hears(line)
        finally:
            self.to[me] = hears

    def end(self) -> None:
        me = threading.get_ident()
        if rest := self._rest.pop(me, ""):
            self._give(me, rest)
        self.to.pop(me, None)


_lock = threading.Lock()


def _ears(name: str) -> _Ears:
    with _lock:
        now = getattr(sys, name)
        if not isinstance(now, _Ears):
            now = _Ears(now)
            setattr(sys, name, now)
        return now


def _deaf() -> None:
    """Puts the real outputs back once nobody listens."""
    with _lock:
        for name in ("stdout", "stderr"):
            now = getattr(sys, name)
            if isinstance(now, _Ears) and not now.to:
                setattr(sys, name, now.was)


def here(argv: Sequence[str], hears: Hears) -> int:
    """The same in this process, which saves starting a Python for each command."""
    from zpkt.daw import cli

    ears = [_ears("stdout"), _ears("stderr")]
    for ear in ears:
        ear.to[threading.get_ident()] = hears
    try:
        cli.main(argv)
    except SystemExit as end:
        if isinstance(end.code, str):
            hears(end.code)
            return 1
        return int(end.code or 0)
    except Exception as why:
        hears(f"{type(why).__name__}: {why}")
        return 1
    finally:
        for ear in ears:
            ear.end()
        _deaf()
    return 0


# ---- what is kept ----------------------------------------------------------------------------------------------------------


class Book:
    """A song's conversation on this machine: `<data_dir>/daw/chat/<name>.jsonl`, a line for each thing that happened."""

    def __init__(self, project: Project) -> None:
        name = re.sub(r"[^\w-]+", "-", str(project.data["name"]))[:40]
        self.id = f"{name}-{hashlib.sha256(str(project.dir.resolve()).encode()).hexdigest()[:8]}"
        self.home = runs.home() / "chat"
        self.home.mkdir(parents=True, exist_ok=True)
        self.home.chmod(0o700)
        self.file, self.sounds = self.home / f"{self.id}.jsonl", self.home / f"{self.id}.sounds"
        self.songs = self.home / f"{self.id}.before"
        for folder in (self.sounds, self.songs):
            folder.mkdir(exist_ok=True)
        self._parts: tuple[tuple[int, int], dict[str, tuple[int, int]]] = (0, 0), {}  # for a file of this size

    def rows(self) -> list[Row]:
        out = list[Row]()
        with contextlib.suppress(OSError):
            for line in self.file.read_text().splitlines():
                with contextlib.suppress(ValueError):  # the last line of a file that is being written
                    out.append(json.loads(line))
        return out

    def add(self, **row: Any) -> None:
        with os.fdopen(os.open(self.file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
            f.write(json.dumps({"t": time.time(), **row}, ensure_ascii=False) + "\n")

    def turns(self) -> list[Row]:
        """The steps that stand, the oldest first: those that were undone are gone."""
        out = list[Row]()
        for row in self.rows():
            if row["type"] == "turn":  # once more when one of its versions is kept
                out = [*(turn for turn in out if turn["id"] != row["id"]), row]
            elif row["type"] == "undo":
                out = [turn for turn in out if turn["id"] != row["of"]]
        return out

    def parts_named(self, bars: int) -> dict[str, tuple[int, int]]:
        """The bars of the song's parts, as the person said them last: "the drop is bars 33 to 64"."""
        size = self.file.stat().st_size if self.file.is_file() else 0
        if (size, bars) != self._parts[0]:
            out = dict[str, tuple[int, int]]()
            for row in self.rows():
                if row["type"] == "prompt":
                    out |= chat_words.parts_named(str(row["text"]), bars)
            self._parts = (size, bars), out
        return self._parts[1]

    def since_new(self) -> list[Row]:
        since = max((row["t"] for row in self.rows() if row["type"] == "new"), default=0.0)
        return [turn for turn in self.turns() if turn["t"] > since]

    def conversation(self) -> list[Row]:
        """What was said lately, for the next message to go on from."""
        now, out = time.time(), list[Row]()
        for turn in reversed([t for t in self.since_new() if not t["failed"] and not t.get("plays")]):
            if now - turn["t"] > REST_S or len(out) == BEFORE:
                break
            now = turn["t"]
            out.insert(0, turn)
        return out


_spends = threading.Lock()


class Spent:
    """What the chat has cost today, all songs together. It stops at `daw_chat_dollars`."""

    def __init__(self) -> None:
        self.file = runs.home() / "chat" / "spent.json"

    def today(self) -> float:
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            held = json.loads(self.file.read_text())
            if held["day"] == time.strftime("%Y-%m-%d"):
                return float(held["dollars"])
        return 0.0

    def add(self, dollars: float) -> None:
        with _spends:  # two songs may be worked on at once
            tmp = self.file.with_name(f".{self.file.name}.{os.getpid()}")
            tmp.write_text(json.dumps({"day": time.strftime("%Y-%m-%d"), "dollars": round(self.today() + dollars, 6)}))
            os.replace(tmp, self.file)


def _mark(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


# ---- the conversation --------------------------------------------------------------------------------------------------------


class Chat:
    """A conversation about one song."""

    def __init__(
        self, load: Callable[[], Project], run: Callable[[Sequence[str], Hears], int] | None = None,
        door: openrouter.Door | None = None, rig: config.Rig | None = None,
    ) -> None:  # fmt: skip
        """`load` reads the project as it is now. `run` runs a command of `zpkt daw`, and says each line that it prints."""
        self.rig = rig or config.rig()
        self._load, project = load, load()
        self.dir, self.book, self.spent = project.dir, Book(project), Spent()
        program = program_of(self.rig)
        self.run = run or (another(program, self.book.id) if program else here)
        self._door = door
        self._one = threading.RLock()  # a message at a time
        self._listens: tuple[int, int] | None = None  # the bars that the person hears, where that is known
        self._alone_now = ""  # the track that the person hears alone
        self._here_told: Any = None  # what the page said of it
        self._plays: tuple[str, list[Row]] | None = None  # what each track plays, and the song that it was measured in
        self._measures: threading.Thread | None = None
        small = self.rig.daw_chat_offline
        self._here = offline.Server(small, self.rig.edit_model_runner) if small else None
        self._ready: threading.Thread | None = None
        self.at_work = 0  # the turn whose edits are made and whose sound is on its way
        self._heard_alone = dict[tuple[str, str, tuple[str, ...]], chat_kinds.Sound | None]()  # what `_alone` gave

    @property
    def on(self) -> bool:
        return self.rig.daw_chat

    def history(self) -> list[Row]:
        """The turns of this conversation that stand, the oldest first, without the one that is worked on."""
        return [turn for turn in self.book.since_new() if turn["id"] != self.at_work]

    @property
    def door(self) -> openrouter.Door:
        """The only way out, and only with the switch on."""
        if not self.rig.daw_chat:
            raise Off(
                "zpkt daw chat is off. It sends your words and the song's track list to OpenRouter, and from there to the "
                'company that runs the model.\nTo see exactly what: zpkt daw chat SONG --show "hats down 2 dB"\n'
                "To turn it on: put daw_chat = true in ~/.config/zpkt/rig.toml"
            )
        if self._door is None:
            self._door = openrouter.Door(self.rig.daw_chat_key)
        return self._door

    def question(
        self, message: str, project: Project | None = None, needs: chat_kinds.Needed | None = None
    ) -> tuple[str, str, list[list[tuple[str, str]]]]:
        """What is asked: the rules, the song, and the messages of each question that this message becomes."""
        project = project or self._load()
        state = self._state(project)
        tells, plays = self.rig.daw_chat_tells, self._what_plays()
        song = chat_words.told(state) + chat_sees.song(project, state, plays, tells)
        *earlier, (_who, now) = chat_words.question(message, self._before(state), state)
        parts = chat_words.parts_of(message)
        its = self._where(message, state) if "here" in tells and self._listens else (1, state["bars"])
        now += chat_heard.also_asked(message, state, its)
        now += chat_sees.now(self._hears(state), state, plays, tells)
        now += (needs or self._needed(message, state)).forms(message, project, state)
        asked = [now] if len(parts) == 1 else [f"{now}\n\nYOUR PART: {part}" for part in parts]
        return chat_words.RULES + chat_sees.rules(tells), song, [[*earlier, ("user", text)] for text in asked]

    def _state(self, project: Project) -> Row:
        """The song as the model and the checks take it, with the bars of its parts as far as the person told them."""
        state = chat_words.state(project)
        before = self._before(state)
        edits: list[Row] = next((t["edits"] for t in reversed(before) if t["edits"]), [])
        lately = list(dict.fromkeys(edit["track"] for edit in edits))
        moved = chat_beats.last_moved([turn for turn in self.book.turns() if stands(turn)])
        return {
            **state,
            "sections": self.book.parts_named(state["bars"]),
            "lately": lately,  # for "those clips" (zpkt.daw.chat_beats)
            "put": chat_beats.put_there([turn for turn in before if stands(turn)], lately),
            "moved": moved and chat_tracks.with_names_of_now([moved], state)[0],
        }

    def _before(self, state: Row) -> list[Row]:
        """The conversation so far, with each track by the name that it has now."""
        return chat_tracks.with_names_of_now(self.book.conversation(), state)

    def _needed(self, message: str, state: Row) -> chat_kinds.Needed:
        """The kinds of edits beside the plain ones that this message needs, mostly none."""
        return chat_kinds.needed(message, state, self.book.conversation(), self.rig.daw_chat_tells)

    @staticmethod
    def _ways_for(message: str, state: Row, needs: chat_kinds.Needed, versions: int | None) -> tuple[str, ...]:
        """How each version that this message gets should go about it. One is none: the message is just done."""
        ways, asked = needs.ways(message, state), 0
        if not ways and not versions and (asked := chat_checks.options(message)):
            asked = min(asked, len(NAMES))
            ways = tuple(chat_words.OPTION.format(n=n, many=asked) for n in range(1, asked + 1))
        many = versions or len(ways) or (chat_checks.vague(chat_checks.song_of(state), message) and USUAL) or 1
        return (ways if len(ways) >= many else chat_words.WAYS)[: min(many, len(NAMES))] if many > 1 else ()

    def shown(self, message: str, versions: int | None = None) -> list[Row]:
        """The bodies of the requests that this message would send. It sends nothing, and works with the switch off."""
        message, minds = _minds(message)
        project = self._load()
        needs = self._needed(message, state := self._state(project))
        minds = needs.minds(minds)
        rules, song, each = self.question(message, project, needs)
        if ways := self._ways_for(message, state, needs, versions):
            each = self._ways_of(each, ways)
        elif minds[0] is not openrouter.QUICK:
            each = [self._whole(each)]
        return [openrouter.body_of(minds[0], minds[0].hosts[0], rules, song, turns) for turns in each]

    @staticmethod
    def _whole(each: Sequence[list[tuple[str, str]]]) -> list[tuple[str, str]]:
        """The message in one question."""
        return [*each[0][:-1], ("user", each[0][-1][1].partition("\n\nYOUR PART:")[0])]

    def _ways_of(self, each: Sequence[list[tuple[str, str]]], ways: Sequence[str]) -> list[list[tuple[str, str]]]:
        *earlier, (_who, now) = self._whole(each)
        return [[*earlier, ("user", f"{now}\n\nYOUR WAY: {way}")] for way in ways]

    # ---- one message ---------------------------------------------------------------------------------------------------

    def say(self, message: str, tell: Tell = _nobody, versions: int | None = None, here: Any = None) -> Turn:
        """Asks for the edits, makes them, and has the changed bars rendered. It comes back when the song is whole.

        `here`: what the person listens to (zpkt.daw.chat_words.listened). An edit that is heard there is played there, so
        nobody is taken to another place of the song. It stays on this machine.
        `versions`: how many to choose from. None: three for a vague message, and one for any other, which is made."""
        began = time.perf_counter()
        with self._one:
            self._listens = chat_words.listened(here, -int(-self._load().end_beat() // BAR)) if here else None
            self._alone_now, self._here_told = self._solo_of(here), here
            return self._say(message, tell, versions, began)

    def _say(self, message: str, tell: Tell, versions: int | None, began: float) -> Turn:
        door, words = self.door, " ".join(message.split())
        if not words:
            raise ProjectError("say what to change")
        words, minds = _minds(words)
        turn = Turn(words, id=1 + max((row["id"] for row in self.book.rows() if row["type"] == "turn"), default=0))
        self.book.add(type="prompt", text=words, seq=turn.id)
        try:
            state = self._state(self._load())
            words = self._in_names(turn, state)
            if what := chat_heard.wanted(words, state, self.book.conversation()):
                self._who(turn, what, state, began)
                return turn
            if (place := chat_play.wanted(words, state)) is not None:
                self._play(turn, *place, began)
                return turn
            if versions is None and chat_solo.wanted(words, state):
                self._solo(turn, state, tell, began)
                return turn
            if versions is None and (measured := self._measured(turn)) is not None:
                turn.seconds["answer"] = round(time.perf_counter() - began, 3)
                if measured:
                    self._make(turn, measured, self._load(), tell, began)
                    self._measure_again(turn, tell)
                return turn
            if self.spent.today() >= self.rig.daw_chat_dollars:
                raise openrouter.Failed(
                    f"it has spent ${self.spent.today():.2f} today, and may spend ${self.rig.daw_chat_dollars:g} "
                    "(daw_chat_dollars in rig.toml)"
                )
            if self._ready is None:  # the song as it is now is rendered while the model thinks: mostly it is there
                self._ready = threading.Thread(target=self._old_sound, name="daw-chat-ready", daemon=True)
                self._ready.start()
            project = self._load()
            needs = self._needed(words, state := self._state(project))
            minds = needs.minds(minds)
            offered, edits = list[Row](), list[Row]()
            try:
                if ways := self._ways_for(words, state, needs, versions):
                    offered = self._ways(turn, door, minds, project, needs, ways, began)
                else:
                    edits, offered = self._answer(turn, door, minds, project, needs, began, versions != 1)
                    if versions != 1 and not offered:
                        offered = self._choices(turn, edits, project)
            except openrouter.Failed as why:
                if self._here is None or not why.offline or minds[0] is not openrouter.QUICK:
                    raise
                turn.asked_before, turn.dollars = turn.asked_before + why.tried, turn.dollars + why.dollars
                edits = self._offline(turn, project, tell, began)
            if offered:
                edits = self._offer(turn, offered, project, tell, began, ROUND if needs.ways(words, state) else 4)
            if edits:
                self._make(turn, edits, project, tell, began)
        except openrouter.Failed as why:
            turn.failed, turn.asked_before = f"{why}. Nothing was changed", turn.asked_before + why.tried
            turn.dollars += why.dollars
        except ProjectError as why:
            turn.failed = f"{why}. Nothing was changed"
        finally:
            self.book.add(type="turn", **asdict(turn))
            if turn.dollars:
                self.spent.add(turn.dollars)
            self.at_work = 0
            if (self.dir / PROJECT).is_file():
                self._begin_plays()  # for the next message
        return turn

    def _play(self, turn: Turn, first: int, last: int | None, began: float) -> None:
        """Bars of the song as it is. A page plays them itself, and `before` has them for who can't."""
        project = self._load()
        end = max(1, -int(-project.end_beat() // BAR))
        if first < 1 or first > end or (last is not None and last < first):
            turn.failed = f"The song has bars 1 to {end}, so I can't play that."
            return
        turn.plays = {"from": first, "to": last and min(last, end, first - 1 + chat_play.MOST)}
        turn.bars = [first, turn.plays["to"] or min(end, first - 1 + chat_play.LONG)]
        turn.said = f"{_named(turn.bars).capitalize()}, round and round." if last else f"From bar {first}."
        self._get_old()
        turn.song_before = self._old_sound()
        if (now := _cut(turn.song_before, (first - 1) * BAR, turn.bars[1] * BAR, project.tempo)) is None:
            turn.said, turn.plays = "", {}
            turn.failed = "The song can't be rendered now, so there is nothing to play."
            return
        _write(self.book.sounds / f"{turn.id}-before.wav", *now)
        turn.before = str(self.book.sounds / f"{turn.id}-before.wav")
        turn.seconds["playing"] = round(time.perf_counter() - began, 3)

    def _where(self, message: str, song: Row) -> tuple[int, int]:
        """The bars that a message is about when nothing is edited: its own, those that are heard, or the last ones."""
        last = next((t["bars"] for t in reversed(self.book.turns()) if t["bars"]), None)
        bars = chat_solo.bars_of(message, song, chat_words.MOST_LISTENED) or self._listens or tuple(last or ())
        first = chat_words.busiest(song) or 1
        return (bars[0], bars[1]) if bars else (first, min(first + 3, song["bars"]))

    def _solo_of(self, here: Any) -> str:
        """The track whose key plays on the page, "" when none does."""
        if not isinstance(here, dict) or not (key := re.fullmatch(r"solo(\d+)", str(here.get("key")))):
            return ""
        turn = next((t for t in self.book.turns() if t["id"] == here.get("id")), {})
        some = turn.get("solos", [])
        return str(some[int(key[1]) - 1]["name"]) if 0 < int(key[1]) <= len(some) else ""

    def _in_names(self, turn: Turn, song: Row) -> str:
        """The message with names where it counts in a list, such as "the third" (zpkt.daw.chat_order)."""
        names = [t["name"] for t in song["tracks"]]
        listed = chat_order.given(self.book.conversation(), names)
        try:
            words = chat_order.in_names(chat_tracks.now_called(turn.message, song), listed, self._alone_now, names)
        except chat_order.NotThere as why:
            raise ProjectError(str(why)) from None
        if words != turn.message:
            turn.typed, turn.message = turn.message, words
        return words

    def _who(self, turn: Turn, what: str, song: Row, began: float) -> None:
        """Which tracks are heard, or are not, without a model."""
        whole = re.search(r"\bsong\b", turn.message, re.I) or not (self._listens or self.book.turns())
        whole = whole or (what == "muted" and not chat_heard.HERE.search(turn.message))  # "list muted tracks"
        named = chat_words.SPAN.search(turn.message)
        bars = (1, song["bars"]) if whole and not named else self._where(turn.message, song)
        shut = self._shut(song, bars) if what == "heard" and bars != (1, song["bars"]) else []
        turn.here, (turn.listed, turn.said) = True, chat_heard.answer(what, song, bars, shut)
        turn.seconds["answer"] = round(time.perf_counter() - began, 3)

    def _shut(self, song: Row, bars: tuple[int, int]) -> list[str]:
        """The tracks with a gate that lets nothing through in these bars. Only the sound tells that, so these are rendered alone."""
        project, heard = self._load(), chat_ears.at(song, *bars)
        names = [t["name"] for t in project.tracks if t["name"] in heard and any(d.get("on", True) and GATE.search(f"{d.get('tag', '')} {d['name']}") for d in t["devices"])]  # fmt: skip
        if not names:
            return []
        with tempfile.TemporaryDirectory(prefix="zpkt-gate-") as folder:
            _code, sounds = self._each_alone(names, bars, project, folder, lambda _line: None)
        return [n for n, s in sounds.items() if s and float(np.abs(s[0]).max(initial=0.0)) < chat_ears.FAINT]

    def _each_alone(self, names: Sequence[str], bars: tuple[int, int], project: Project, folder: str, hears: Hears) -> tuple[int, dict[str, Any]]:  # fmt: skip
        """The sound of each of these tracks alone in these bars, or None where there is none."""
        found = dict[str, str]()

        def names_its_file(line: str) -> None:
            hears(line)
            if (name := max((n for n in names if line.startswith(f"{n}: ")), key=len, default="")) and (
                file := ALONE.search(line)
            ):
                found[name] = file["file"]

        begin, end, _beat = self._span(bars, project, stays=True)
        code = self.run(["render", str(self.dir), "--rest", *(f"--track={n}" for n in names),
                         "--start", f"{begin:g}", "--end", f"{end:g}", "--into", folder], names_its_file)  # fmt: skip
        return code, {name: _cut(found.get(name, ""), 0.0, None, project.tempo) for name in names}

    def _solo(self, turn: Turn, song: Row, tell: Tell, began: float) -> None:
        """Tracks alone, each for itself, in the bars that the person hears. The song stays as it is."""
        project, before = self._load(), self.book.conversation()
        edited = list(dict.fromkeys(edit["track"] for edit in (before[-1]["edits"] if before else [])))
        meant = edited or chat_order.given(before, [t["name"] for t in song["tracks"]])
        here = self._where(turn.message, song)
        each, turn.said = chat_solo.tracks_of(turn.message, song, here, meant)
        if not each:
            turn.said = turn.said or f"Nothing plays in {_named(here)}."
            return
        names, here = [name for name, _place in each], here if any(at == here for _n, at in each) else each[0][1]
        begin, end, _beat = self._span(here, project, stays=True)
        self._get_old()
        was = turn.song_before = self._old_sound()
        sounds, without = dict[str, Any](), list[Row]()

        def hears(line: str) -> None:
            if row := chat_ears.gone(line):
                without.append(row)

        with tempfile.TemporaryDirectory(prefix="zpkt-solo-") as folder:
            code = 0
            for at in dict.fromkeys(place for _name, place in each):
                bad, some = self._each_alone([n for n, place in each if place == at], at, project, folder, hears)
                code, sounds = code | bad, sounds | some
        sounds = {name: sounds[name] for name in names}
        heard = {n: s for n, s in sounds.items() if s and len(s[0]) and float(np.abs(s[0]).max()) >= chat_ears.FAINT}
        self._goes_without(turn, without, set(names))
        if code or not heard:
            turn.said = f"{turn.said} {'These tracks can' if code else 'Nothing of it sounds, so it can'}'t be heard alone.".strip()
            return
        turn.bars = _bars(begin, end)
        for old in self.book.sounds.glob("*-solo*.wav"):  # they are many, and quickly made again
            if int(old.name.split("-")[0]) < turn.id - 1:
                old.unlink(missing_ok=True)
        loudest = max(1.0, *(float(np.abs(part).max()) for part, _rate in heard.values()))
        for n, (name, (part, rate)) in enumerate(heard.items(), 1):
            file = self.book.sounds / f"{turn.id}-solo{n}.wav"
            _write(file, part / loudest, rate)
            turn.solos.append({"name": name, "file": str(file), "bars": list(dict(each)[name])})
        turn.listed, turn.in_order = list(heard), len(heard) > 1 and bool(chat_solo.IN_ORDER.search(turn.message))
        if turn.in_order:
            turn.said = f"{chat_order.numbered(turn.listed)}. {turn.said}".strip()
        if (now := _cut(was, begin, end, project.tempo)) is not None:
            _write(self.book.sounds / f"{turn.id}-before.wav", *now)
            turn.before = str(self.book.sounds / f"{turn.id}-before.wav")
        many = f"{len(heard)} tracks, each alone" if len(heard) > 1 else f"{next(iter(heard))} alone"
        where = f", in {_named(turn.bars)}" if len({at for _name, at in each}) == 1 else ""
        turn.changed = [f"{many}{where}. The song stays as it is"]
        turn.seconds["playing"] = turn.seconds["whole"] = round(time.perf_counter() - began, 3)
        tell("whole", asdict(turn))

    def _measured(self, turn: Turn) -> list[Row] | None:
        """The edits of a message that only the sound can answer, mostly none, with the answer in `turn`. None: it is a
        message for the model."""
        last = next(iter(self.book.conversation()[-1:]), {})
        if last.get("offer") and chat_hears.YES.fullmatch(turn.message):
            turn.here, turn.again = True, last["again"]
            return list(last["offer"])
        said = [str(row["text"]) for row in self.book.rows() if row["type"] == "prompt"][:-1]
        got = chat_hears.ask(self.run, self.dir, turn.message, chat_hears.said_before(said), bool(last.get("here")))
        if got is None:
            return None
        turn.here, turn.said = True, str(got.get("text") or "")
        if why := got.get("failed"):
            raise ProjectError(f"This could not be measured: {why}")
        turn.offer, turn.again = got["offer"], got["again"] or {}
        return list(got["edits"])

    def _measure_again(self, turn: Turn, tell: Tell) -> None:
        """What came out of an edit whose size was measured."""
        if turn.edits and turn.again and (now := chat_hears.again(self.run, self.dir, turn.again)):
            turn.said = f"{turn.said} {now}".strip()
            tell("measured", asdict(turn))

    def _answer(self, turn: Turn, door: openrouter.Door, minds: Sequence[openrouter.Mind], project: Project,
                needs: chat_kinds.Needed, began: float, several: bool) -> tuple[list[Row], list[Row]]:  # fmt: skip
        """The edits that can be made, all of them, and in `turn` why the others can't. Or, when it is `several` and the message
        has more than one meaning, no edits and a version for each."""
        rules, song, each = self.question(turn.message, project, needs)
        each = each if minds[0] is openrouter.QUICK else [self._whole(each)]
        texts = self._ask(turn, door, minds, rules, song, each)
        turn.seconds["answer"] = round(time.perf_counter() - began, 3)
        wrote, said, wrong, seen = self._read(texts, project, needs)
        asked, rounds = self._whole(each), 0
        while (
            seen and rounds < chat_sees.MOST_LOOKS
        ):  # the model asked something of the song, and gets the answer to go on with
            rounds += 1
            last = " Look up nothing more." if rounds == chat_sees.MOST_LOOKS else ""
            asked += [
                ("assistant", "\n".join(texts)[:8000]),
                ("user", f"THE SONG SAYS:\n{seen}\nNow answer the message.{last}"),
            ]
            turn.looked += [line.rstrip(":") for line in seen.splitlines() if re.match(rf"{LOOKED}.*:$", line)]
            texts = self._ask(turn, door, minds, rules, song, [asked])
            wrote, said, wrong, seen = self._read(texts, project, needs)
        own = chat_words.readings(texts)
        meant, far = needs.readings(turn.message, own, project, self._state(project)), list[Row]()
        texts = meant[0][1]
        if texts != own[0][1]:  # a kind has put the answer right
            wrote, said, wrong, seen = self._read(texts, project, needs)
        one = chat_checks.of_all(turn.message) or chat_checks.kinds_muted(turn.message, self._state(project))
        if several and len(meant) > 1 and not one:
            offered, best, far = self._meanings(turn, meant, project, needs)
            if offered:
                return [], offered
            if best != texts:
                texts = best
                wrote, said, wrong, seen = self._read(texts, project, needs)
        if wrote and not said and not wrong:  # half a message, dropped in silence
            wrong = _undone(turn.message, [edit for _raw, edit in wrote], project)
            if wrong and any(row["why"] != UNDONE for row in self._left_out(turn.message, [e for _r, e in wrote], "", [], project)):  # fmt: skip
                wrong = []  # there is a reason, and the person gets it
        if (
            any(not row["never"] for row in wrong) and minds[0] is openrouter.QUICK
        ):  # the stronger one puts it right, once
            its_own = "\n".join(texts) or "(no words)"
            why = "\n".join(f"{row['edit']}: {row['why']}" for row in wrong if not row["never"])
            again = [*asked, ("assistant", its_own[:8000]),
                     ("user", f"These edits could not be made:\n{why}\nThe others are made. Send only what is still missing.")]  # fmt: skip
            with contextlib.suppress(openrouter.Failed):
                more = self._ask(turn, door, (openrouter.CAREFUL,), rules, song, [again])
                now, ahead = chat_words.tried(project, [edit for _raw, edit in wrote])
                new, its_words, still, _seen = self._read(more, now, needs, ahead)
                made = [edit for _raw, edit in wrote]  # it may send those again
                new = [(raw, edit) for raw, edit in new if not (wrong[0].get("silent") and edit in made)]
                wrote, said = [*wrote, *new], its_words or said
                wrong = [
                    *(row for row in wrong if row["never"]),
                    *(still or ([] if new else [r for r in wrong if not r["never"]])),
                ]
        wrong = [row for row in wrong if not row.get("silent")]  # `_left_out` looks once more, at all that is made
        wrote = self._as_said(turn.message, wrote, project)
        if off := chat_checks.all_on(turn.message, project, [edit for _raw, edit in wrote]):
            wrote, said = [*wrote, *(({"do": "unmute", "tracks": "all"}, edit) for edit in off)], ""
        if missing := self._all_off(turn.message, project, [edit for _raw, edit in wrote]) or self._all_of_them(
            turn.message, project, [edit for _raw, edit in wrote]
        ):
            wrote, said = [*wrote, *(({"do": "mute", "tracks": "all"}, edit) for edit in missing)], ""
        wrote, alone = self._left_alone(turn, wrote, project)
        edits = [edit for _raw, edit in wrote]
        turn.said, turn.doubts = said, self._doubts(turn.message, wrote, project)
        turn.left_out = [*far, *self._left_out(turn.message, edits, said, wrong, project)]
        if needs.shut:
            turn.said = f"{turn.said} {needs.notice}".strip()
        if wrong and not edits and not said:
            turn.failed = "Nothing was changed: " + "; ".join(row["why"] for row in wrong)
        elif alone:
            turn.said = f"{turn.said} {alone}".strip()
        elif said and not edits:
            turn.said = chat_heard.put_right(turn.said, self._state(project))
        elif not edits and not said:
            turn.failed = "Nothing was changed: the model gave no edit and no answer. Say it in other words"
        return edits, []

    def _offline(self, turn: Turn, project: Project, tell: Tell, began: float) -> list[Row]:
        """The edits of the small model on this machine, for a simple message."""
        assert self._here is not None
        state = self._state(project)
        song, needs = chat_checks.song_of(state), self._needed(turn.message, state)
        if needs.told or needs.shut:
            raise ProjectError("No internet, and the small model on this Mac can't do this")
        if why := offline.why_not(song, turn.message):
            raise ProjectError(
                f"No internet, and {why}. The small model on this Mac takes only messages that name each track and its amount"
            )
        if not self._here.open:
            tell("starting", asdict(turn))
        try:
            edits, left = offline.edits(project, song, turn.message, self._here)
            edits = [chat_words.whole(edit, project) for edit in edits]
            chat_words.tried(project, edits)
        except (ProjectError, KeyError, ValueError, TypeError, IndexError) as why:
            raise ProjectError(f"No internet, and {why}") from None
        turn.model, turn.host = self._here.model.stem, "this Mac"
        turn.said = "No internet, so the small model on this Mac did this."
        turn.left_out = [{"edit": part, "why": "the small model left this open"} for part in left]
        turn.seconds["answer"] = round(time.perf_counter() - began, 3)
        return edits

    def _ask(self, turn: Turn, door: openrouter.Door, minds: Sequence[openrouter.Mind], rules: str, song: str,
             each: Sequence[Sequence[tuple[str, str]]]) -> list[str]:  # fmt: skip
        """An answer to each question. When one has none, all are thrown away: the message is one step."""
        texts, failed = list[str](), list[openrouter.Failed]()
        for got in door.ask_all(minds, rules, song, each):
            turn.dollars += got.dollars
            if isinstance(got, openrouter.Failed):
                failed.append(got)
                continue
            turn.asked_before += got.tried
            if got.mind not in turn.model:
                turn.model += f"{', ' * bool(turn.model)}{got.mind}"
                turn.host += f"{', ' * bool(turn.host)}{got.host}"
            texts.append(got.text)
        if failed:
            worst = next((one for one in failed if one.offline), failed[0])
            worst.dollars = 0.0  # it is counted above
            raise worst
        if self._here is not None and self._here.open:  # the internet is back
            threading.Thread(target=self._here.close, daemon=True).start()
        return texts

    def _all_off(self, message: str, project: Project, edits: list[Row]) -> list[Row]:
        if not (chat_checks.ALL_OFF.search(message) or chat_checks.ALL_MUTED.fullmatch(message)):
            return []
        with contextlib.suppress(ProjectError):
            now = chat_words.state(chat_words.tried(project, edits)[0])
            return chat_checks.all_off(message, self._state(project), now, edits)
        return []

    def _all_of_them(self, message: str, project: Project, edits: list[Row]) -> list[Row]:
        with contextlib.suppress(ProjectError):
            now = chat_words.state(chat_words.tried(project, edits)[0])
            return chat_checks.all_of_them(message, self._state(project), now, edits)
        return []

    def _as_said(self, message: str, wrote: Sequence[tuple[Row, Row]], project: Project) -> list[tuple[Row, Row]]:
        song = chat_checks.song_of(self._state(project))
        if "here" in self.rig.daw_chat_tells:
            edits = chat_checks.not_only_here(song, message, [edit for _raw, edit in wrote], self._listens, self.book.conversation())  # fmt: skip
            if edits != [edit for _raw, edit in wrote]:  # two of them may be the same now
                pairs = zip(wrote, edits, strict=True)
                wrote = [(raw if edit == was else edit, edit) for n, ((raw, was), edit) in enumerate(pairs) if edit not in edits[:n]]  # fmt: skip
        edits = chat_checks.as_said(song, message, [edit for _raw, edit in wrote])
        out = [(raw if edit == was else edit, edit) for (raw, was), edit in zip(wrote, edits, strict=True)]
        try:
            chat_words.tried(project, edits)
        except ProjectError:  # such as a fader above its top
            return list(wrote)
        return out

    @staticmethod
    def _left_alone(
        turn: Turn, wrote: Sequence[tuple[Row, Row]], project: Project
    ) -> tuple[list[tuple[Row, Row]], str]:
        """What "all tracks" doesn't mean goes out again, and is told (zpkt.daw.chat_checks.left_alone)."""
        on = {t["name"] for t in project.tracks if t["on"] and not (t.get("moves") or {}).get("on")}
        new = [(raw, edit) for raw, edit in wrote if not (edit["do"] == "unmute" and edit["track"] in on)]
        wrote = new or wrote  # "all tracks on" is about those that are off
        edits = [edit for _raw, edit in wrote]
        helpers, empty = chat_checks.left_alone(chat_words.state(project), turn.message, edits)
        if not helpers and not empty:
            return list(wrote), ""
        alone, count = {*helpers, *empty}, f"{len(empty)} empty track{'s' * (len(empty) != 1)}"
        as_ = "as it was" if len(helpers or empty) == 1 else "as they were"
        said = f"I left {chat_ears.some(helpers) or count} {as_}{f', and {count}' if helpers and empty else ''}."
        return [(raw, edit) for raw, edit in wrote if edit["track"] not in alone], said

    @staticmethod
    def _left_out(message: str, edits: Sequence[Row], said: str, wrong: Sequence[Row], project: Project) -> list[Row]:
        """The parts that are not done, each with why: those that could not be made, and those that nobody spoke of."""
        state = chat_words.state(project)
        out = list[Row]()
        for row in wrong:
            if (one := {"edit": row["edit"], "why": row["why"]}) not in out:
                out.append(one)
        spoken = f"{said} {json.dumps(out)} {' '.join(chat_kinds.plain(edit) or '' for edit in edits)}".lower()
        for name in chat_checks.left_out(chat_checks.song_of(state), message, edits, {t["role"] for t in state["tracks"] if "role" in t}):  # fmt: skip
            if name.rstrip("s") not in spoken:
                out.append({"edit": name, "why": "this song has no such track"})
        if edits and not said and not out:
            out = [{"edit": row["edit"], "why": UNDONE} for row in _undone(message, edits, project)]
        return out

    def _doubts(
        self, message: str, wrote: Sequence[tuple[Row, Row]], project: Project, one_of: bool = False
    ) -> list[Row]:
        state = self._state(project)
        into = {t["name"]: t.get("into") for t in state["tracks"]}
        plain = [  # a new track has a name of its own
            (raw, kind.checked(raw, edit) if (kind := chat_kinds.of(edit)) else edit)
            for raw, edit in wrote
            if edit["track"] in into
        ]
        state["bars"] = chat_words.state(chat_words.tried(project, [edit for _raw, edit in wrote])[0])[
            "bars"
        ]  # it may be longer
        its, before = chat_checks.song_of(state), self.book.conversation()
        found = chat_checks.doubts(its, message, plain, before, into, one_of=one_of)
        for raw, edit in wrote:
            kind = chat_kinds.of(edit)
            if kind and all(one["track"] != edit["track"] for one, _why in found):
                found += [(edit, why)] if (why := kind.doubt(message, raw, edit, project)) else []
        return [{"edit": chat_words.in_plain(edit), "why": why} for edit, why in found]

    def _read(
        self, texts: Sequence[str], project: Project, needs: chat_kinds.Needed, ahead: Sequence[str] = ()
    ) -> tuple[list[tuple[Row, Row]], str, list[Row], str]:
        """The answers as edits that can be made one after the other, their other words, what can't be made, and what the song
        said to questions that the model has to go on with. Each edit has what the model wrote before it: a rule is one, and
        becomes an edit for each track. `ahead`: the lines of edits that `project` has already, and the song doesn't. Of an
        answer with several meanings it is the first one."""
        texts = chat_words.readings(texts)[0][1]
        out, words, wrong, seen = list[tuple[Row, Row]](), list[str](), list[Row](), list[str]()
        song, now, lines = self._state(project), project, list(ahead)
        for text in texts:
            found, said, broken = chat_words.read(text)
            words += [said] if said else []
            wrong += [{"edit": piece, "why": "this could not be read", "never": False} for piece in broken]
            for raw in found:
                kind = needs.takes(raw)
                if raw.get("do") == "look" and "looks" in self.rig.daw_chat_tells:
                    turns = self.book.conversation()
                    seen.append(chat_sees.look(raw, now, song, self._what_plays(), turns, self.run))
                    continue
                try:
                    if kind and raw["do"] in kind.looks:
                        found_out = kind.look(raw, now, self._sound_of_now)
                        (seen if found_out.again else words).append(found_out.text)
                        continue
                    some = _by(kind, raw, now, song) if kind else chat_words.edits_of(raw, song)
                except ProjectError as why:
                    never = isinstance(why, chat_words.Never)
                    wrong.append({"edit": json.dumps(raw, ensure_ascii=False)[:300], "why": f"{why}", "never": never})
                    continue
                was = now
                for edit in some:
                    try:
                        if kind:
                            edit = kind.fits(edit, functools.partial(self._alone, lines=tuple(lines), song=song))
                        now, its = chat_words.tried(now, [edit])
                        lines += its
                        out.append((raw, edit))
                    except (ProjectError, KeyError, ValueError, TypeError, IndexError) as why:
                        plain = json.dumps(chat_words.plainly(edit), ensure_ascii=False)[:300]
                        wrong.append({"edit": plain, "why": f"{why}", "never": isinstance(why, chat_words.Never)})
                if kind or now.end_beat() != was.end_beat():  # there may be a new track now, or more bars
                    song = self._state(now)
        return out, " ".join(words), wrong, "\n".join(seen)

    def _alone(self, track: str, lines: tuple[str, ...], song: Row) -> chat_kinds.Sound | None:
        """A track by itself before its fader, where it is heard the longest, with edits that aren't made yet."""
        self._get_old()
        what = (_mark((self.dir / PROJECT).read_bytes()), track, lines)
        if what in self._heard_alone or any(";" in line for line in lines):
            return self._heard_alone.get(what)
        spans = [span for t in song["tracks"] if t["name"] == track for span in t["heard"]] or [[1, song["bars"]]]
        first, last = max(spans, key=lambda span: span[1] - span[0])
        begin, end = (first - 1) * BAR, min(last, first - 1 + ROUND) * BAR
        file = list[str]()

        def hears(line: str) -> None:
            if line.startswith((f"{track}: ", f"{track} [")) and (found := ALONE.search(line)):
                file.append(found["file"])

        with tempfile.TemporaryDirectory(prefix="zpkt-alone-") as folder:  # nobody's render: it is measured and gone
            self.run(["render", str(self.dir), "--rest", f"--track={track}", "--pre", "--start", f"{begin:g}", "--end", f"{end:g}",
                      "--into", folder, *([f"--variant={'; '.join(lines)}"] if lines else [])], hears)  # fmt: skip
            sound = _cut(file[-1] if file else "", 0.0, None, song["tempo"])
        self._heard_alone[what] = (np.ascontiguousarray(sound[0].T), float(sound[1])) if sound else None
        return self._heard_alone[what]

    def _sound_of_now(self) -> str:
        self._get_old()
        return self._old_sound()

    def _choices(self, turn: Turn, edits: Sequence[Row], project: Project) -> list[Row]:
        """The versions that zpkt itself finds for an edit, such as three samples that fit the words. [] when there is one."""
        some = [
            (kind.choices(edit, project, turn.message) if (kind := chat_kinds.of(edit)) else [edit]) for edit in edits
        ]
        many = min(max(map(len, some), default=1), USUAL)
        if many < 2:
            return []
        then, out = self._state(project), list[Row]()
        for n in range(many):
            its = [ways[min(n, len(ways) - 1)] for ways in some]
            with contextlib.suppress(ProjectError):
                out.append(self._version(NAMES[len(out)], its, project, then, turn.doubts))
        turn.doubts = [] if out else turn.doubts
        return out

    def _meanings(
        self, turn: Turn, meant: Sequence[tuple[str, list[str]]], project: Project, needs: chat_kinds.Needed
    ) -> tuple[list[Row], list[str], list[Row]]:
        """A version for each meaning of a message, named by what it does. Two that make the same are one, and one that nobody would
        hear is none. Fewer than two are no choice: then it is [], the answer that is left, and what is told of the others."""
        then, tracks, words = self._state(project), [project.data["tracks"]], list[str]()
        found = list[tuple[Row, Row, str]]()  # with the song after it, and what the model said
        best = meant[0][1]
        for says, texts in meant:
            wrote, said, wrong, _seen = self._read(texts, project, needs)
            wrote = self._as_said(turn.message, wrote, project)
            edits = [edit for _raw, edit in wrote if edit.get("by") != 0]
            after, _lines = chat_words.tried(project, edits)
            if wrong or not edits or after.data["tracks"] in tracks:
                continue
            its = chat_words.state(after)
            if len(chat_ears.unheard(edits, then, its)) == len({edit["track"] for edit in edits}):
                continue
            tracks.append(after.data["tracks"])
            best = best if found else texts
            doubts = self._doubts(turn.message, wrote, project, one_of=True)
            row = self._version(NAMES[len(found)], edits, project, then, doubts)
            found.append(({**row, "says": says or "; ".join(row["changed"])}, its, said))
        songs = [then, *(its for _row, its, _said in found)]
        out, far, bars = [row for row, _its, _said in found], list[Row](), None
        while len(out) > 1 and not (bars := chat_words.for_all([row["edits"] for row in out], songs, self._listens)):
            row = out.pop()  # it is never heard near the better guesses
            where = _named(chat_words.place_of(row["edits"], found[len(out)][1], None))
            far.append({"edit": row["says"], "why": f"this is heard in {where}, far from the first meaning"})
        if len(out) < 2 or not bars:
            return [], best, far
        if bars != self._listens:
            turn.bars = list(bars)
            words += (
                [f"This plays {_named(bars)}, where you hear the difference between them."] if self._listens else []
            )
        words = [*dict.fromkeys(said for _row, _its, said in found if said), *words]
        every = [edit for row in out for edit in row["edits"]]
        turn.left_out = [*far, *self._left_out(turn.message, every, " ".join(words), [], project)]
        turn.said = " ".join([*words, needs.notice] if needs.shut else words)
        return out, best, far

    @staticmethod
    def _version(name: str, edits: list[Row], project: Project, then: Row, doubts: list[Row]) -> Row:
        after, lines = chat_words.tried(project, edits)
        return {"name": name, "edits": edits, "lines": lines, "changed": chat_words.in_words(edits, then, chat_words.state(after), short=True),
                "doubts": doubts, "after": "", "louder": None, "no_sound": ""}  # fmt: skip

    # ---- several versions -----------------------------------------------------------------------------------------------

    def _ways(self, turn: Turn, door: openrouter.Door, minds: Sequence[openrouter.Mind], project: Project,
              needs: chat_kinds.Needed, ways: Sequence[str], began: float) -> list[Row]:  # fmt: skip
        """The versions, thought out side by side. One that can't be made whole is none. The song stays as it is."""
        rules, song, each = self.question(turn.message, project, needs)
        texts = self._ask(turn, door, minds, rules, song, self._ways_of(each, ways))
        turn.seconds["answer"] = round(time.perf_counter() - began, 3)
        out, then, deaf = list[Row](), self._state(project), list[str]()
        for text in texts:
            wrote, said, wrong, _seen = self._read([text], project, needs)
            edits = [edit for _raw, edit in wrote]
            turn.said = turn.said or ("" if edits else said)
            if not edits or wrong or any(row["edits"] == edits for row in out):
                turn.left_out += [{"edit": row["edit"], "why": row["why"]} for row in wrong]
                continue
            after, _lines = chat_words.tried(project, edits)
            if len(hush := chat_ears.unheard(edits, then, chat_words.state(after))) == len({e["track"] for e in edits}):
                deaf += [f"{name}: {why}" for name, why in hush]
                continue
            if after.data["tracks"] != project.data["tracks"]:
                doubts = self._doubts(turn.message, wrote, project, one_of=True)
                out.append(self._version(NAMES[len(out)], edits, project, then, doubts))
        if out:
            turn.said, turn.left_out = "", []  # of a version that isn't offered nobody has to hear
        elif deaf:
            turn.said = f"Nobody could hear what I came up with, so I offer nothing ({'; '.join(dict.fromkeys(deaf))})."
        elif not turn.said:
            why = (
                "; ".join(dict.fromkeys(row["why"] for row in turn.left_out)) or "the model gave no edit and no answer"
            )
            turn.failed = f"Nothing was changed: {why}"
        if needs.shut:
            turn.said = f"{turn.said} {needs.notice}".strip()
        return out

    def _offer(
        self, turn: Turn, versions: list[Row], project: Project, tell: Tell, began: float, most: int
    ) -> list[Row]:
        """Each version's sound at the same bars, `most` of them, and the song's own. Of several meanings of a message those go that
        sound like an earlier one or change nothing. Where one is left, it is no choice: these are its edits, to be made."""
        turn.versions = versions
        tell("versions", asdict(turn))
        self._get_old()
        was = turn.song_before = self._old_sound()
        every = [edit for row in versions for edit in row["edits"]]
        then = self._state(project)
        songs = [then, *(chat_words.state(chat_words.tried(project, row["edits"])[0]) for row in versions)]
        place, stays = self._place(turn, every, songs, then)
        place = chat_words.for_a_round(every, then, place, most) if most > 4 and not stays else place
        begin, end, beat = self._span(place, project, most, stays)
        turn.bars = _bars(begin, end)
        old, before = _cut(was, begin, end, project.tempo), self.book.sounds / f"{turn.id}-before.wav"
        if old is not None:
            _write(before, *old)
            turn.before = str(before)
            old = _cut(turn.before, 0.0, None, project.tempo)  # written and read again, as each version is
        gone, edited, sounds = list[Row](), {edit["track"] for edit in every}, [old[0]] if old else []
        best = versions[0]["edits"]
        for row in list(versions):
            row["name"] = NAMES[versions.index(row)]  # one before it may be gone
            file = self.book.sounds / f"{turn.id}-{row['name']}.wav"
            row["no_sound"], without = self._variant(
                row["lines"], beat, turn.message, (begin, end, project.tempo), file
            )
            gone += [one for one in without if one not in gone]
            self._goes_without(turn, gone, edited)
            if not row["no_sound"]:
                row["after"] = str(file)
                new = _cut(str(file), 0.0, None, project.tempo)
                if new and row.get("says") and any(chat_ears.compared(one, new[0]) for one in sounds):
                    versions.remove(row)
                    continue
                sounds += [new[0]] if new else []
                if new and chat_ears.compared(old[0] if old else None, new[0]):
                    row["after"], row["no_sound"] = "", f"it changes nothing that is heard in {_named(turn.bars)}"
                    its = {edit["track"] for edit in row["edits"]}
                    if mute := [one["track"] for one in without if one["track"] in its]:
                        row["no_sound"] = f"zpkt daw can't play {chat_ears.some(mute)} yet"
                row["louder"] = _louder(old[0], new[0]) if old and new else None
                turn.seconds.setdefault("playing", round(time.perf_counter() - began, 3))
            tell("version", asdict(turn))
        if len(versions) < 2 and "says" in row:
            turn.versions = []
            return list(versions[0]["edits"] if versions else best)
        turn.seconds["whole"] = round(time.perf_counter() - began, 3)
        tell("whole", asdict(turn))
        return []

    def _variant(
        self, lines: Sequence[str], beat: float, message: str, span: tuple[float, float, float], to: Path
    ) -> tuple[str, list[Row]]:
        """Renders the song with these edits, without making them, and writes the bars of `span`. Answers why it can't, and
        what the sound goes without."""
        if any(";" in line for line in lines):
            return "a track with ';' in its name can't be rendered with an edit that isn't made", []
        heard, there, file, without = list[str](), threading.Event(), list[str](), list[Row]()

        def hears(line: str) -> None:
            heard.append(line)
            if row := chat_ears.gone(line):
                without.append(row)
            if found := VERSION.fullmatch(line):
                file.append(found["file"])
                there.set()

        def work() -> None:  # in shadow mode it waits for the small model after the sound is there
            self.run(["render", str(self.dir), "--rest", f"--variant={'; '.join(lines)}", "--hear", f"{beat:g}", *self._prompts(message)], hears)  # fmt: skip
            there.set()

        threading.Thread(target=work, name="daw-chat-version", daemon=True).start()
        there.wait()
        if (sound := _cut(file[0] if file else "", *span)) is None:
            return chat_ears.short("\n".join(heard)), without
        _write(to, *sound)
        return "", without

    def keep(self, ident: int, name: str, tell: Tell = _nobody) -> Turn:
        """Puts another version of a message into the song, as often as the person likes: "before" or "after" its edit, or
        "now", "A", "B" or "C" where versions were offered. Only while no later message has changed the song."""
        began = time.perf_counter()
        with self._one:
            turns = self.book.turns()
            at = next((n for n, row in enumerate(turns) if row["id"] == ident), None)
            row = turns[at] if at is not None else None
            if row is None or not (row["versions"] or row["lines"]):
                raise ProjectError("this message changed nothing")
            name = name.upper() if len(name) == 1 else name.lower()
            held = {v["name"]: v for v in row["versions"]}
            names = [OLD[0], *held] if held else [OLD[1], "after"]
            if name not in names:
                raise ProjectError(f"there is no version {name}, only {', '.join(names)}")
            turn = _turn(row)
            if name == (row["kept"] or OLD[0]):
                return turn
            if any(stands(later) for later in turns[at:] if later["id"] != ident):
                raise ProjectError("a later message changed the song. undo takes that one back first")
            was = (self.dir / PROJECT).read_bytes()
            if stands(row):
                self._take_out(row)
                self.at_work = ident
                self.book.add(type="turn", **{**asdict(turn), "kept": names[0]})  # as it is until the new one is in
            out = (self.dir / PROJECT).read_bytes()
            version, made = held.get(name), False
            if name in OLD:
                turn.song = self._known() or turn.song_before
                if held:
                    turn.edits, turn.lines, turn.changed, turn.after, turn.doubts = [], [], [], "", []
            elif not self._again(turn, name, version):
                try:
                    self._make(turn, version["edits"] if version else row["edits"], self._load(), tell, began, version)
                except Exception:  # then the one that was in the song stays there
                    self.at_work = 0
                    with runs.alone(self.dir):
                        if (self.dir / PROJECT).read_bytes() == out:
                            self._put_back(was)
                            self.book.add(type="turn", **asdict(_turn(row)))
                    raise
                made = True
            turn.kept = name
            if not made:
                turn.seconds["edits"] = turn.seconds["whole"] = round(time.perf_counter() - began, 3)
                tell("whole", asdict(turn))
            self.book.add(type="turn", **asdict(turn))
            self.at_work = 0
            return turn

    def _again(self, turn: Turn, name: str, version: Row | None) -> bool:
        """What was made once is put back as it was, without a word to anybody, if the song before it is the same."""
        base, made = self.book.songs / f"{turn.id:06d}.json", self.book.songs / f"{turn.id:06d}-{name}.json"
        if not (made.is_file() and base.is_file() and base.read_bytes() == (self.dir / PROJECT).read_bytes()):
            return False
        self._put_back(made.read_bytes())
        if not (song := self._known()):
            self._put_back(base.read_bytes())
            return False
        turn.song = song
        if version:
            self._take_from(turn, version)
        return True

    @staticmethod
    def _take_from(turn: Turn, version: Row) -> None:
        turn.edits, turn.lines, turn.changed = version["edits"], version["lines"], version["changed"]
        turn.after, turn.louder, turn.doubts = version["after"], version["louder"], version["doubts"]

    # ---- the edits, and their sound ------------------------------------------------------------------------------------

    def _make(self, turn: Turn, edits: list[Row], project: Project, tell: Tell, began: float,
              version: Row | None = None) -> None:  # fmt: skip
        """`version`: one that can be heard already, at the bars that all the versions have."""
        edits = [edit for edit in edits if edit.get("by") != 0]  # "up 0 dB" would only leave a line in the song
        after, lines = chat_words.tried(project, edits)
        if after.data["tracks"] == project.data["tracks"]:
            turn.said = turn.said or (
                "It is like that already, so nothing was changed."
                if edits
                else "That changes nothing, so I wrote nothing."
            )
            return
        if not (version or turn.here or turn.kept) and (first := chat_kinds.asks(project, edits)):
            turn.said, turn.offer = f"{turn.said} {first}".strip(), edits  # a "yes" makes them (`_measured`)
            return
        turn.edits, turn.lines = edits, lines
        now, then = self._state(project), chat_words.state(after)
        turn.changed = chat_words.in_words(edits, now, then)
        turn.kept, turn.no_sound = version["name"] if version else "after", ""
        turn.short = {}
        _short(turn, "changed", "; ".join(chat_words.in_words(edits, now, then, short=True)), "; ".join(turn.changed))
        hush = chat_ears.unheard(edits, now, then)
        turn.silent, line = self._hush(turn, hush)
        _short(turn, "silent", line)
        self._get_old()
        was = turn.song_before = self._old_sound()
        old = (self.dir / PROJECT).read_bytes()
        self._remember(turn.id, old)
        saved, heard = threading.Event(), list[str]()

        def hears(line: str) -> None:
            heard.append(line)
            if MADE.match(line):
                saved.set()

        # In shadow mode the command waits for the small model after the song is saved. Nobody else has to.
        code = list[int]()

        def work() -> None:
            code.append(self.run(self._set(lines, turn.message), hears))
            saved.set()

        setting = threading.Thread(target=work, name="daw-chat-set", daemon=True)
        setting.start()
        saved.wait()
        new = (self.dir / PROJECT).read_bytes()
        held, now_held = (json.loads(data).get("edits", []) for data in (old, new))
        if (code and code[0]) or not _among(lines, held, now_held):
            setting.join()
            turn.edits, turn.lines, turn.changed, turn.kept = [], [], [], ""
            with runs.alone(self.dir):  # never half of a message. What another program did meanwhile stays
                if json.loads((self.dir / PROJECT).read_bytes()).get("edits", []) == [*held, *lines]:
                    self._put_back(old)
            raise ProjectError("zpkt daw set did not make the edits: " + (" ".join(heard[-3:]) or "it said nothing"))
        (self.book.songs / f"{turn.id:06d}-{turn.kept}.json").write_bytes(new)
        turn.seconds["edits"] = round(time.perf_counter() - began, 3)
        if version:
            self._take_from(turn, {**version, "edits": edits, "lines": lines, "changed": turn.changed})
        # The edit is in the song, so the book says so now. The sound takes seconds, and the app may be stopped meanwhile.
        self.at_work = turn.id
        self.book.add(type="turn", **{**asdict(turn), "no_sound": STOPPED})
        tell("edits", asdict(turn))
        place, stays = self._place(turn, edits, [now, then], then)
        if version and version["after"]:
            self._whole_song(turn, place, tell, began)
        else:
            self._sound(turn, self._span(place, after, stays=stays), after, was, hush, tell, began)
        setting.join()
        turn.options = "\n".join(_after(heard, "the edit model"))
        if turn.options:
            tell("options", asdict(turn))

    def _place(
        self, turn: Turn, edits: Sequence[Row], songs: Sequence[Row], after: Row
    ) -> tuple[tuple[int, int], bool]:
        """The bars to hear edits in, and whether they are those that the person listens to. It is there, as long as one of
        these edits is heard there. If none is, it says where it went."""
        before = (
            (turn.bars[0], turn.bars[1]) if turn.bars else None
        )  # it was heard already, and another version is picked
        here = before or self._listens
        if here and chat_words.heard_in(edits, songs, here):
            return here, True
        last = next((t["bars"] for t in reversed(self.book.turns()) if t["bars"]), None)
        place = chat_words.place_of(edits, after, last)
        if here and not before and not any(edit.get("bars") for edit in edits):
            names = list(dict.fromkeys(edit["track"] for edit in edits))
            there = chat_words.heard_in(edits, songs, place)
            more = f", so this plays from bar {place[0]}" if there else ""
            turn.said = f"{turn.said} {chat_ears.some(names)} {'does' if len(names) == 1 else 'do'}n't sound in {_named(here)}{more}.".strip()
        return place, False

    def _prompts(self, message: str) -> list[str]:
        """An edit of an agent needs the words behind it in shadow mode (zpkt.daw.shadow)."""
        return [f"--prompt={part}" for part in chat_words.sentences(message)] if self.rig.edit_model_shadow else []

    def _set(self, lines: Sequence[str], message: str) -> list[str]:
        prompts = self._prompts(message)
        if any(line.startswith("-") for line in lines):  # a track's name that looks like an option
            return ["set", *prompts, "--", str(self.dir), *lines]
        return ["set", str(self.dir), *lines, *prompts]

    @staticmethod
    def _hush(turn: Turn, hush: Sequence[tuple[str, str]]) -> tuple[str, str]:
        """Which of the edited tracks nobody hears there, and why, and in one line. Of those that the sound goes without `missing`
        tells."""
        out = {row["track"] for row in turn.without if not row["heard"]}
        tracks = {edit["track"] for edit in turn.edits}
        return chat_ears.hushed([row for row in hush if row[0] not in out], len(tracks))

    def _goes_without(self, turn: Turn, rows: list[Row], edited: set[str]) -> None:
        """Tells which tracks the sound goes without."""
        turn.without = rows
        last = next((t for t in reversed(self.book.turns()) if t["bars"]), {})
        turn.missing, line = chat_ears.missing(rows, last.get("without", []), edited)
        _short(turn, "missing", line)

    def _render(self, beat: float | None, hears: Hears, until: float = 0.0) -> tuple[str, str]:
        """The whole song's file, or why there is none. `beat`: the bars around it are heard first, `until` a beat. A track that can't be
        played yet is left out, and the conversation's book notes it with the sound. Where the song was changed meanwhile, nobody
        knows which one was heard, so nothing is noted."""
        said, file, without = list[str](), "", list[Row]()
        of = _mark((self.dir / PROJECT).read_bytes())

        def hears_too(line: str) -> None:
            nonlocal file
            said.append(line)
            if row := chat_ears.gone(line):
                without.append(row)
            if (found := re.fullmatch(r"Main: (.+\.wav)", line)) is not None:
                file = found[1]
            hears(line)

        code = self.run(
            [
                "render",
                str(self.dir),
                "--rest",
                *(["--hear", f"{beat:g}"] if beat is not None else []),
                *(["--until", f"{until:g}"] if until else []),
            ],
            hears_too,
        )
        if code or not file:
            return "", chat_ears.short("\n".join(said))
        if of == _mark((self.dir / PROJECT).read_bytes()):
            self.book.add(type="sound", of=of, file=file, without=without)
        return file, ""

    def _get_old(self) -> None:
        """Waits for the render of the old song, which began with the message."""
        if self._ready is not None:
            self._ready.join()
        self._ready = None

    def _what_plays(self) -> list[Row]:
        """What each track plays, measured from its sound (`zpkt daw parts`). It is begun after each answer, so mostly it is
        there. The first time a message waits for it for long, later shortly, and goes by the older one then."""
        until = time.monotonic() + (3.0 if self._plays else 8.0)
        while not self._begin_plays() and (left := until - time.monotonic()) > 0 and self._measures is not None:
            self._measures.join(left)
        return self._plays[1] if self._plays else []

    def _begin_plays(self) -> bool:
        """Is what plays in the song as it is known, or not asked for? If not, it is being measured now."""
        if not {"here", "sounds", "looks"} & self.rig.daw_chat_tells:
            return True
        if self._plays is not None and self._plays[0] == _mark((self.dir / PROJECT).read_bytes()):
            return True
        if self._measures is None or not self._measures.is_alive():
            self._measures = threading.Thread(target=self._measure_plays, name="daw-chat-parts", daemon=True)
            self._measures.start()
        return False

    def _measure_plays(self) -> None:
        self._get_old()
        mark, lines = _mark((self.dir / PROJECT).read_bytes()), list[str]()
        code = self.run(["parts", str(self.dir), "--json"], lines.append)
        found = next((json.loads(line)["parts"] for line in reversed(lines) if line.startswith('{"parts"')), None)
        self._plays = mark, [] if code or found is None else found

    def _hears(self, state: Row) -> chat_sees.Hears | None:
        """What plays for the person, as the page told it."""
        if self._listens is None or "here" not in self.rig.daw_chat_tells:
            return None
        its, key = self._here_told if isinstance(self._here_told, dict) else {}, ""
        turn = next((t for t in self.book.turns() if t["id"] == its.get("id")), None)
        out, key = chat_sees.Hears(self._listens), str(its.get("key") or "")
        if self._alone_now:
            out.version = f"the song, but only {self._alone_now}, alone"
        elif turn and key and key != (turn["kept"] or (OLD[0] if turn["versions"] else key)):
            out.version = (
                f'the song without your edit "{turn["message"]}", to compare'
                if key in OLD
                else f"your version {key}, which is not in the song"
                if turn["versions"]
                else f'your edit "{turn["message"]}", which was taken back'
            )
        last = next((t for t in reversed(self.book.conversation()) if stands(t)), None)
        file = self.book.songs / f"{last['id']:06d}.json" if last else None
        if last and file and file.is_file():
            old = chat_ears.at(chat_words.state(Project(self.dir, json.loads(file.read_text()))), *out.bars)
            new = chat_ears.at(state, *out.bars)
            out.last = chat_words.in_words(last["edits"], state, state, short=True)
            out.came, out.went = [n for n in new if n not in old], [n for n in old if n not in new]
        return out

    def _known(self) -> str:
        """The file of the whole song as it is now, if it was rendered here already."""
        mark = _mark((self.dir / PROJECT).read_bytes())
        found = (row["file"] for row in reversed(self.book.rows()) if row["type"] == "sound" and row["of"] == mark)
        return next((file for file in found if Path(file).is_file()), "")

    def _old_sound(self) -> str:
        """The whole song as it is now, to be heard against the next one: the last render's, if the song is still that one."""
        if known := self._known():
            return known
        return self._render(None, lambda _line: None)[0]

    def get_ready(self) -> None:
        """Before the first message: the connection is opened and the song rendered, so its plug-ins are open too."""
        threading.Thread(target=self.door.warm, name="daw-chat-warm", daemon=True).start()
        ready = threading.Thread(target=self._old_sound, name="daw-chat-ready", daemon=True)
        ready.start()
        self._ready = ready  # a message that is worked on may wait for it, and only one that runs can be waited for
        self._begin_plays()

    def now(self) -> str:
        """The file of the whole song as it is now. It is rendered first, if it wasn't yet."""
        with self._one:
            self._get_old()
            return self._old_sound()

    @staticmethod
    def _span(
        bars: tuple[int, int], project: Project, most: int = 4, stays: bool = False
    ) -> tuple[float, float, float]:
        """The beats to hear, from the place's first bar to a bar after it, and what `--hear` takes for that: a first
        listen begins a bar before the beat that it is told (zpkt.daw.first.stretch). `stays`: just these bars."""
        if stays:
            begin = (bars[0] - 1) * BAR
            return begin, max(begin + BAR, min(bars[1] * BAR, project.end_beat())), begin + BAR
        long = min(max(bars[1] - bars[0] + 1, 2), most)
        begin, long = (bars[0] - 1) * BAR, long + (long <= 4)  # a longer stretch goes round without the bar after it
        return begin, max(begin + BAR, min(begin + long * BAR, project.end_beat())), begin + BAR

    def _whole_song(self, turn: Turn, bars: tuple[int, int], tell: Tell, began: float) -> None:
        """The whole song, where the changed bars are heard already."""
        turn.seconds["playing"] = round(time.perf_counter() - began, 3)
        tell("playing", asdict(turn))
        turn.song, turn.no_sound = self._render((bars[0] - 1) * BAR, lambda _line: None)
        if turn.song:
            turn.seconds["whole"] = round(time.perf_counter() - began, 3)
        tell("whole", asdict(turn))

    def _sound(self, turn: Turn, span: tuple[float, float, float], project: Project, was: str, hush: Sequence[tuple[str, str]],
               tell: Tell, began: float) -> None:  # fmt: skip
        tempo, (begin, end, beat) = project.tempo, span
        turn.bars = _bars(begin, end)
        before, after = (self.book.sounds / f"{turn.id}-{name}.wav" for name in ("before", "after"))

        old, edited = _cut(was, begin, end, tempo), {edit["track"] for edit in turn.edits}
        without = list[Row]()

        def there(part: np.ndarray, rate: int) -> None:
            _write(after, part, rate)
            turn.after = str(after)
            turn.seconds.setdefault("playing", round(time.perf_counter() - began, 3))
            if old is not None and old[0].shape == part.shape:
                _write(before, *old)
                turn.before, turn.louder = str(before), _louder(old[0], part)
            self._goes_without(turn, list(without), edited)
            (reason, line), verdict = self._hush(turn, hush), chat_ears.compared(old[0] if old else None, part)
            if verdict:
                what = "are silent, before and after" if verdict == "silent" else "sound the same as before"
                heard = f"{_named(turn.bars).capitalize()} {what}."
                turn.silent, line = f"{heard} {reason}".strip(), f"{heard} {line}" if line else ""
            elif old is not None and old[0].shape == part.shape:  # the sound knows better than the project
                turn.silent, line = (reason, line) if len(hush) < len(edited) else ("", "")
            _short(turn, "silent", line)

        def hears(line: str) -> None:
            if row := chat_ears.gone(line):
                without.append(row)
            if not turn.after and (first := FIRST.match(line)) and first["name"] == "Main":
                a, b = float(first["begin"]), float(first["end"])
                part = _cut(first["file"], begin - a, end - a, tempo) if a <= begin and end <= b else None
                if part is not None:
                    there(*_as_long(part, old))
                    tell("playing", asdict(turn))

        song, why = self._render(beat, hears, end)
        if not song:
            turn.no_sound = why
            return
        turn.song, turn.seconds["whole"] = song, round(time.perf_counter() - began, 3)
        whole, told = _cut(song, begin, end, tempo), bool(turn.after)
        if whole is not None:  # the whole song's is the one that counts: the first bars were joined in a hurry
            there(*whole)
            if not told:
                tell("playing", asdict(turn))
        tell("whole", asdict(turn))

    # ---- back ----------------------------------------------------------------------------------------------------------

    def _remember(self, ident: int, data: bytes) -> None:
        file = self.book.songs / f"{ident:06d}.json"
        with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(data)
        for old in [*self.book.songs.glob("*.json"), *self.book.sounds.glob("*.wav")]:
            if int(re.split(r"[-.]", old.name)[0]) <= ident - UNDOS:
                old.unlink(missing_ok=True)

    def _put_back(self, data: bytes) -> None:
        file = self.dir / PROJECT
        tmp = file.with_suffix(".chat.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, file)

    def undo(self) -> Turn:
        """The song as it was before the last step that changed it. What was edited since by anything else stays."""
        with self._one:
            return self._undo()

    def _undo(self) -> Turn:
        done = [turn for turn in self.book.turns() if stands(turn)]
        if not done:
            raise ProjectError("there is nothing to take back in this conversation")
        last = done[-1]
        self._take_out(last)
        self.book.add(type="undo", of=last["id"])
        turn = _turn(last)
        turn.before, turn.after, turn.song = last["after"], last["before"], last["song_before"]
        turn.song_before = last["song"]
        return turn

    def _take_out(self, last: Row) -> None:
        """The song as it was before this step, and with what was changed since by anything else."""
        file = self.book.songs / f"{last['id']:06d}.json"
        if not file.is_file():
            raise ProjectError(f"only the last {UNDOS} steps can be taken back")
        with runs.alone(self.dir):
            data, now = file.read_bytes(), self._load().data
            old = json.loads(data)
            held, mine = list(old.get("edits", [])), list(last["lines"])
            edits = list(now.get("edits", []))
            same_set = all(old.get(k) == now.get(k) for k in ("source", "version"))
            if not same_set or edits[: len(held) + len(mine)] != held + mine:
                raise ProjectError(
                    "the song was changed in another way since, so this step can't be taken out alone. "
                    "Say in words what should be as before"
                )
            since = edits[len(held) + len(mine) :]
            before = (self.dir / PROJECT).read_bytes()
            self._put_back(data)
        if since:  # what came after it, by another way, is made again
            heard = list[str]()
            if self.run(self._set(since, "make again what was changed since"), heard.append):
                self._put_back(before)
                raise ProjectError("a later edit needs this step, so it stays: " + " ".join(heard[-2:]))

    # ---- saved versions ------------------------------------------------------------------------------------------

    def saved(self) -> list[Row]:
        """The saved versions of the song, the oldest first (zpkt.daw.versions)."""
        return on_the_shelf.listed(self._load())

    def save(self, name: str = "") -> Row:
        """The song as it is, as a version."""
        with self._one:
            return on_the_shelf.save(self._load(), name)

    def open(self, key: str | int) -> Row:
        """A saved version into the song. It waits for a message that is worked on. An earlier message can still be taken
        back where the version has it."""
        with self._one:
            self._get_old()
            with runs.alone(self.dir):
                return on_the_shelf.put_back(self._load(), key)

    def new(self) -> None:
        """The next message begins a conversation of its own. What was changed can still be undone."""
        self.book.add(type="new")


def _minds(message: str) -> tuple[str, tuple[openrouter.Mind, ...]]:
    """The message, and who gets it, the first one first."""
    found = CAREFUL.match(message)
    if found and message[found.end() :]:
        return message[found.end() :], (openrouter.CAREFUL,)
    return message, (openrouter.QUICK, openrouter.CAREFUL)


def _undone(message: str, edits: Sequence[Row], project: Project) -> list[Row]:
    """The parts of a message that no edit does, though the model said nothing of them."""
    song = chat_checks.song_of(chat_words.state(project))
    why = "you sent no edit for this part of the message, and no word about it. Send its edits, or say in one sentence why not"
    return [{"edit": part, "why": why, "never": False, "silent": True} for part in chat_checks.undone(song, message, edits)]  # fmt: skip


def _among(lines: Sequence[str], held: Sequence[str], now: Sequence[str]) -> bool:
    """Are these edits in the song, behind those that it held? Another program may have made some before or after them."""
    new = now[len(held) :] if list(now[: len(held)]) == list(held) else []
    return any(list(new[at : at + len(lines)]) == list(lines) for at in range(len(new) - len(lines) + 1))


def _by(kind: chat_kinds.Kind, raw: Row, project: Project, song: Row) -> list[Row]:
    """What the model wrote as whole edits of this kind. A field that is missing or of the wrong sort is told, too."""
    try:
        return kind.edits(raw, project, song)
    except (KeyError, ValueError, TypeError, IndexError, AttributeError) as why:
        raise ProjectError(f"{type(why).__name__} {why}") from None


def _after(lines: Sequence[str], start: str) -> Iterator[str]:
    at = next((n for n, line in enumerate(lines) if line.startswith(start)), len(lines))
    yield from (line for line in lines[at:] if line.strip())


# ---- sound -------------------------------------------------------------------------------------------------------------------


def _named(bars: Sequence[int]) -> str:
    return f"bar {bars[0]}" if bars[0] == bars[1] else f"bars {bars[0]} to {bars[1]}"


def _short(turn: Turn, name: str, line: str, whole: str = "") -> None:
    """One line for a field that is long, or none."""
    turn.short.pop(name, None)
    if line and line != whole:
        turn.short[name] = line


def _turn(row: Row) -> Turn:
    return Turn(**{k: v for k, v in row.items() if k not in ("t", "type")})


def _bars(begin: float, end: float) -> list[int]:
    first = int(begin // BAR) + 1
    return [first, max(first, int(-(-end // BAR)))]


def _cut(file: str, begin: float, end: float | None, tempo: float) -> tuple[np.ndarray, int] | None:
    """These beats of a sound file, which begins at the song's start. None where there is no such file."""
    import soundfile as sf

    if not file:
        return None
    try:
        with sf.SoundFile(file) as held:
            rate = int(held.samplerate)
            first, last = (None if b is None else min(round(b * 60.0 / tempo * rate), len(held)) for b in (begin, end))
            held.seek(first or 0)
            return held.read(-1 if last is None else last - (first or 0), dtype="float32", always_2d=True), rate
    except (OSError, RuntimeError):
        return None


def _as_long(part: tuple[np.ndarray, int], old: tuple[np.ndarray, int] | None) -> tuple[np.ndarray, int]:
    """The two are to be switched between, so they have the same length: a sample more or less comes from rounding."""
    if old is not None and 0 < abs(len(part[0]) - len(old[0])) <= 2:
        n = len(old[0])
        return np.pad(part[0][:n], ((0, max(0, n - len(part[0]))), (0, 0))), part[1]
    return part


def _write(file: Path, sound: np.ndarray, rate: int) -> None:
    import soundfile as sf

    sound, n = np.array(sound), min(len(sound), int(0.02 * rate))
    if n:  # it ends in the middle of the song
        sound[-n:] *= np.linspace(1.0, 0.0, n, dtype=sound.dtype)[:, None]
    tmp = file.with_name(f".{file.name}.{os.getpid()}.wav")
    sf.write(tmp, sound, rate, subtype="FLOAT")
    os.replace(tmp, file)


def _louder(old: np.ndarray, new: np.ndarray) -> float | None:
    one, other = (float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) for x in (old, new))
    return round(20.0 * float(np.log10(other / one)), 2) if one > 1e-6 and other > 1e-6 else None
