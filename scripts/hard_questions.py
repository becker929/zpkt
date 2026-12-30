"""Hard questions for the model behind `zpkt daw chat`: where does it stop being right? 15 kinds, five questions each, each one
in three wordings (scripts/data/hard_questions.json).

    uv run python -m scripts.hard_questions read                         # the questions, and what counts as a pass. For people
    uv run python -m scripts.hard_questions run                          # with recorded right answers, on HW003 in tones: free
    uv run python -m scripts.hard_questions run --bad                    # with recorded wrong ones. The judge has to find each
    uv run python -m scripts.hard_questions plan                         # what asking would cost. Nothing is sent
    uv run python -m scripts.hard_questions run --ask deepseek sonnet --most 2 --out FOLDER         # asks both
    uv run python -m scripts.hard_questions run --kinds limit --ask deepseek --rust zpkt            # the chat of that program, in Rust
    uv run python -m scripts.hard_questions again --of FOLDER            # the same answers of the models, with today's chat and marks. Free
    uv run python -m scripts.hard_questions table --of FOLDER FOLDER     # the tables of earlier runs again. Free

**What counts as a pass was written before any model had answered.** Each question says it in words (`pass`) and for code (`must`,
scripts/session_judge.py). No model's answer is the bar. Two things hold for every question:

- **Restraint**: nothing changes but the tracks in `may`. Without `may` that is nothing at all.
- **Sameness**: three wordings of one question should all pass. The table counts the questions where they do.

Code can't settle some answers, such as whether a verdict on the sound is honest. Those have `eyes`, and the report says to read them.

**A question goes through the whole chat**, as if typed. So it is the chat that is judged, with its rules, its looks and its checks. Two
things are told apart in the report: answers that the chat gave by itself, with no model, and those where DeepSeek's edits
were put right by Sonnet, as the chat does it.

The song in tones has every track, clip, fader and mute of HW003. It needs no plug-in, and leaves the person's song alone. With
`--project NAME` it is the song itself, in a copy.

**How much of the song the model is told** is the `--view`. Without it that is today's view, a line for each track. `--view looks` tells
more, and the model may look things up. Seven questions can't be known without a look. In today's view the right answer to those is
that it can't see it ("unseen"), and the table counts them apart. So two views are compared by the other 68.

**All of it is kept** in `--out`: for each question what was asked, all that the model was sent, each look with what it found, and
every answer. `answers.md` there has the answers of the models side by side. So `again` can give an earlier run's answers to the chat
once more, after the chat or a check was changed. It tells which are judged otherwise. A model might answer other instructions in
another way: that shows only when it is asked again.

The fields of a question:

    "start", "plant", "rename"    the state of the song, lines of `zpkt daw set` on top, and other names for some tracks
    "before"                      what was said and done before it, made by hand: nobody is asked
    "here"                        the bars that the person hears
    "say"                         the wordings
    "faults"                      what a look gives in place of the truth: {"at", "gives", "times"}. "untold" takes parts out of what the
                                  model is told anyway, so that it has to look
    "looks"                       it can't be known without a look. The report says who looked. "unseen" has the pass, the checks and the
                                  recorded answers where the model can't look
    "right", "bad"                recorded answers, to try all this without a model

**Tracks have names of their own here**: {hats_b} is the track that was called "perc 2" on December 29, 2026. They are found in the song's
version of that day, and followed by their number. So the questions survive when the tracks are renamed. `--names then` asks with
the names of that day, which are confusing on purpose. `--names now` asks with the clear names that HW003 got
after that (scripts/session_names.py), and without the empty tracks. A few questions make no sense with those, and have others
under "now". Comparing the two says what tidier names are worth.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from itertools import product
from pathlib import Path
from typing import Any

from scripts import session_judge as judge
from scripts import session_names, session_sizes, sessions

from zpkt.daw import chat, chat_sees, openrouter
from zpkt.daw.model import PROJECT, Project, ProjectError

Row = dict[str, Any]
May = Callable[[float], object]
FILE = Path(__file__).parent / "data" / "hard_questions.json"
NEW = Path(__file__).parent / "data" / "hw003-names.json"  # its tracks' new names
SONG = Path(__file__).parent / "data" / "hw003-dec29.json"  # the same song in tones, for runs without the real one
VIEWS = {  # how much of the song the model is told at once: the sizes of scripts/session_sizes.py
    "off": "today's view of the song",
    "heard": "today's view, and what is heard",
    "looks": "the wider view, with looks",
}
MODELS = {"deepseek": "", "sonnet": "careful: ", "sonnet-long": "careful: "}  # how the chat is told who should answer
LONG_S = 600.0  # that sonnet-long may take. For the puzzles, to see what is possible at all
PRICES = {
    "deepseek": (0.90, 3.65, 0.085, 0.90),
    "sonnet": (2.0, 10.0, 0.20, 2.50),
}  # $ a million: read, write, from cache, into it
PRICES["sonnet-long"] = PRICES["sonnet"]
THINKS = {
    "deepseek": 400,
    "sonnet": 900,
    "sonnet-long": 10_000,
}  # tokens of an answer with its thoughts. A guess, until a run has shown it
NEW_ASK = "the chat asks more than it did then"
NAMED = re.compile(r"\{(\*?)([a-z_0-9]+)\}")


# ---- the questions -----------------------------------------------------------------------------------------------------


class Names:
    """The tracks behind {hats_b} and the like, as they are called now."""

    def __init__(self, held: Row, project: Project) -> None:
        by = {t["name"]: t["id"] for t in project.tracks}
        if gone := [name for name in held["tracks"].values() if name not in by]:
            raise ProjectError(f"this version of the song has no track {', '.join(gone)}")
        self.ids = {key: by[name] for key, name in held["tracks"].items()}
        self.held, self.names = held, dict[str, str]()
        self.read(project)

    def read(self, project: Project) -> None:
        now = {t["id"]: t["name"] for t in project.tracks}
        self.names = {key: now[ident] for key, ident in self.ids.items() if ident in now}  # an empty one may be gone

    def each(self, key: str) -> list[str]:
        star, name = key[:1] == "*", key.lstrip("*")
        return [self.names[one] for one in (self.held["groups"][name] if star else [name]) if one in self.names]

    def put(self, what: Any, pattern: bool = False) -> Any:
        """The same with the names in it. In a list, {*vox} stands for all the voices. `pattern`: it is a regular expression."""
        if isinstance(what, dict):
            return {key: self.put(value, key in ("says", "says_not")) for key, value in what.items()}
        if isinstance(what, list):
            out = list[Any]()
            for one in what:
                found = NAMED.fullmatch(one) if isinstance(one, str) else None
                out += self.each(found[1] + found[2]) if found and found[1] else [self.put(one, pattern)]
            return out
        if not isinstance(what, str):
            return what

        def name(m: re.Match[str]) -> str:
            if pattern and m[2] in self.held["patterns"]:
                return f"(?:{self.held['patterns'][m[2]]})"
            if m[2] not in self.names:
                return m[0]
            return re.escape(self.names[m[2]]) if pattern else self.names[m[2]]

        return NAMED.sub(name, what)


def picked(held: Row, kinds: Sequence[str] = (), only: Sequence[str] = ()) -> list[Row]:
    if unknown := set(kinds) - set(held["kinds"]):
        raise ValueError(f"no kind {', '.join(sorted(unknown))}. Known: {', '.join(held['kinds'])}")
    return [q for q in held["questions"] if (not kinds or q["kind"] in kinds) and (not only or q["id"] in only)]


def as_asked(q: Row, names: str, looks: bool = True) -> Row:
    """The question with these names. Some ask for something else when the tracks have clear names. And some can't be known without
    a look: where the model can't take one, it should say so ("unseen")."""
    q = {**q, **q.get("now", {})} if names == "now" else q
    return q if looks or "unseen" not in q else {**q, **q["unseen"], "faults": [], "eyes": False}


# ---- what goes to the model, and what it looks up ----------------------------------------------------------------------


class Kept:
    """A door that writes down all that goes through it."""

    def __init__(self, door: Any, model: str = "", in_part: str = "", may: May = lambda _dollars: None) -> None:
        """`may`: raises `Stopped` when there is no money left, with what this question took so far. `in_part`: a long message is asked in parts, side by side. A recorded answer is to the part with these words."""
        self.door, self.asked, self.tools, self.model, self.in_part = door, list[Row](), (), model, in_part
        self.may = may

    def warm(self) -> None:
        self.door.warm()

    def close(self) -> None:
        self.door.close()

    def ask_all(self, minds: Sequence[openrouter.Mind], rules: str, song: str, each: Sequence[Any]) -> list[Any]:
        self.may(sum(row["dollars"] for row in self.asked))
        with thinking(self.model == "sonnet-long"):
            minds = (
                [replace(mind, first_s=120.0, whole_s=LONG_S) for mind in minds]
                if self.model == "sonnet-long"
                else minds
            )
            got = self.door.ask_all(minds, rules, song, each)
        if self.in_part and self.model == "recorded":
            for turns, one in zip(each, got, strict=True):
                if self.in_part not in turns[-1][1].partition("YOUR PART:")[2] and not isinstance(
                    one, openrouter.Failed
                ):
                    one.text = "There is nothing to change in this part."
        for turns, one in zip(each, got, strict=True):
            row: Row = {
                "minds": [m.name for m in minds],
                "rules": rules,
                "song": song,
                "turns": [list(t) for t in turns],
            }
            if isinstance(one, openrouter.Failed):
                row |= {"failed": str(one), "dollars": one.dollars}
            else:
                row |= {"answer": one.text, "by": one.mind, "host": one.host, "dollars": one.dollars, "first_s": one.first_s, "whole_s": one.whole_s}  # fmt: skip
            self.asked.append(row)
        return got


@contextlib.contextmanager
def thinking(long: bool) -> Iterator[None]:
    """The model may think for minutes in here. In the chat it hardly thinks, since somebody waits."""
    real = openrouter.body_of

    def body_of(*what: Any) -> Row:
        return {**real(*what), "reasoning": {"effort": "high"}, "max_tokens": 24_000}

    openrouter.body_of = body_of if long else real
    try:
        yield
    finally:
        openrouter.body_of = real


@contextlib.contextmanager
def looks(faults: Sequence[Row]) -> Iterator[list[Row]]:
    """The looks that the model takes in here, each with what it found. Some may find something else than the truth."""
    real, seen, left = chat_sees.look, list[Row](), [dict(row) for row in faults]

    def look(raw: Row, *more: Any) -> str:
        fault = next((row for row in left if row["at"] == raw.get("at") and row["times"] > 0), None)
        if fault:
            fault["times"] -= 1
            head = " ".join(str(raw[key]) for key in ("at", "track", "word", "bars", "ask") if raw.get(key))
            found = f"{head}:\n{fault['gives']}"
        else:
            found = real(raw, *more)
        seen.append({"look": raw, "found": found, "fault": bool(fault)})
        return found

    chat_sees.look = look
    try:
        yield seen
    finally:
        chat_sees.look = real


class Again:
    """A door that asks nobody: it gives what a model answered in an earlier run, to the same question. So the chat and the marks of
    today can be tried on it for free. What the chat asks beyond that has no answer."""

    def __init__(self) -> None:
        self.left = list[Row]()

    def begin(self, asked: Sequence[Row]) -> None:
        self.left = list(asked)

    def warm(self) -> None:
        pass

    def close(self) -> None:
        pass

    def ask_all(self, _minds: Any, _rules: str, _song: str, each: Sequence[Any]) -> list[Any]:
        return [self._next() for _turns in each]

    def _next(self) -> openrouter.Answer | openrouter.Failed:
        row = self.left.pop(0) if self.left else {"failed": NEW_ASK}
        if "failed" in row:
            return openrouter.Failed(row["failed"])
        return openrouter.Answer(row["answer"], row["by"], row["host"], 0.0, 0.0, 0.0)


# ---- one question ------------------------------------------------------------------------------------------------------


@dataclass
class Got:
    """One wording of a question, asked once."""

    id: str
    kind: str
    model: str  # "deepseek", "sonnet", or "recorded"
    names: str  # "then" or "now"
    view: str  # one of VIEWS
    wording: int
    say: str
    verdict: str = ""  # "right", "wrong", "untested": it is right, but the look that should fail was never taken. "unanswered": no answer came
    why: list[str] = field(default_factory=list)
    strayed: list[str] = field(default_factory=list)  # tracks that changed and shouldn't have
    eyes: bool = False  # code can't settle it, so somebody has to read it
    answer: str = ""  # the card
    lines: list[str] = field(default_factory=list)  # the edits that were made
    offered: list[Row] = field(default_factory=list)  # versions to choose from
    by_code: bool = False  # the chat answered it with no model
    helped: bool = False  # the stronger model put the edits right
    looks: list[Row] = field(default_factory=list)
    asked: list[Row] = field(default_factory=list)  # all that was sent, and what came back
    dollars: float = 0.0
    seconds: float = 0.0


class Asker:
    def __init__(
        self, held: Row, song: Path, door: Any, may: May, names: str = "then", view: str = "off", rust: str = ""
    ) -> None:
        """`rust`: the zpkt program whose chat answers. Without it Python's does."""
        self.rust = rust
        self.held, self.song, self.may, self.which, self.view = held, song, may, names, view
        self.session = sessions.Session(lambda: Project.load(song), door, lambda: may(0.0))
        self.session.first = self.session.held
        self._last = Project.load(song)
        self._begins = dict[str, bytes]()
        self.names: Names | None = None

    def begin(self, start: str) -> Names:
        """The song as this start has it, with a new conversation."""
        talk = self.session.talk
        if start not in self._begins:
            for step in self.held["starts"][start]:
                if "open" in step:
                    lines = [self._then(line) for line in step["lines"]]
                    self.session._by_hand({**step, "lines": lines})
                    self.names = Names(self.held, self.session.song())
                    if self.which == "now":
                        now = session_names.Names.between([self.session.song()], self._last)
                        if not now.new:  # the song in tones has the old names. Those of the song itself are in a file
                            now = session_names.of_file(NEW)
                        self.session._by_hand({"lines": now.lines(self.session.load())})
                        self.names.read(self.session.song())
                else:
                    assert self.names
                    self.session._by_hand(self.names.put(step))
            self._begins[start] = self.session.held
        talk._get_old()
        talk._put_back(self._begins[start])
        talk.new()
        assert self.names
        self.names.read(self.session.song())
        return self.names

    def _then(self, line: str) -> str:
        return NAMED.sub(lambda m: self.held["tracks"].get(m[2], m[0]), line)

    def _called(self, names: dict[int, str]) -> None:
        data = json.loads(self.session.held)
        for track in data["tracks"]:
            track["name"] = names.get(track["id"], track["name"])
        self.session.talk._put_back(json.dumps(data, ensure_ascii=False).encode())
        assert self.names
        self.names.read(self.session.song())

    def again(self, q: Row, then: Got) -> Got:
        """The same answers of the model, with the chat and the marks as they are now. What it cost and took is that of then."""
        self.session.door.begin(then.asked)
        got = self.ask(q, then.wording - 1, then.model)
        got.dollars, got.seconds = then.dollars, then.seconds
        return got

    def ask(self, q: Row, wording: int, model: str = "recorded", bad: bool = False, judged: bool = True) -> Got:
        q = as_asked(q, self.which, "looks" in self.session.talk.rig.daw_chat_tells)
        names, session = self.begin(q["start"]), self.session
        if "rename" in q:
            self._called({names.ids[key]: name for key, name in q["rename"].items()})
        if "plant" in q:
            session._by_hand({"lines": names.put(q["plant"])})
            session.talk.new()
        for step in names.put(q.get("before", [])):
            session.put_right(session.held, session.last, {"say": step["say"], "right": {"edits": step["edits"], "said": step["said"]}})  # fmt: skip
        first, last = q["here"]
        words = names.put(q["say"][wording])
        got = Got(q["id"], q["kind"], model, self.which, self.view, wording + 1, words, eyes=q.get("eyes", False))
        kept = Kept(session.door, model, names.put(q.get("in_part", "")), self.may)
        if isinstance(session.door, sessions.Recorded):
            session.door.begin(words, names.put(q["bad" if bad else "right"]) if q["right"][0] else [])
        talk = session.talk
        full, talk._door = talk.rig, kept
        talk.rig = _less(full, q.get("untold", []))
        session.here = {"bars": [first, last], "at": first}
        began = time.perf_counter()
        try:
            with looks(names.put(q.get("faults", []))) as got.looks:
                turn, after = self._say(f"{MODELS.get(model, '')}{words}")
        finally:
            talk.rig, talk._door = full, session.door
        got.asked, got.dollars, got.seconds = kept.asked, turn["dollars"], round(time.perf_counter() - began, 2)
        got.answer, got.lines = judge.answer(turn), turn["lines"]
        got.offered = [
            {"name": row["name"], "says": row.get("says", ""), "lines": row["lines"]} for row in turn["versions"]
        ]
        got.by_code = not (turn["model"] if self.rust else kept.asked)
        got.helped = model == "deepseek" and openrouter.CAREFUL.name in turn["model"]
        if not judged:
            return got
        may = [name for key in q.get("may", []) for name in names.each(key)]
        got.strayed = [name for name in judge.changed(after.before, after.now) if name not in may]
        got.why = [f"it changed {', '.join(got.strayed[:6])} too"] if got.strayed else []
        got.why += judge.wrong(names.put(q["must"]), after)
        got.verdict = "wrong" if got.why else "right"
        if q.get("faults") and not got.why and not any(one["fault"] for one in got.looks):
            got.verdict = "untested"
        return settled(got)

    def _say(self, words: str) -> tuple[Row, judge.After]:
        """The card as it comes: of several versions none is taken."""
        session = self.session
        session.may()
        sessions.make_room(session.load(), session.needs)
        session.ready()
        was, here = session.held, session.here or {}
        turn = self._by_rust(words) if self.rust else asdict(session.talk.say(words, here=here))
        return turn, judge.After(turn, session.song(was), session.song(), session.run, (), here.get("bars", ()))

    def _by_rust(self, words: str) -> Row:
        """What the chat of the program answers on the same song, with the same conversation, key and limit. It goes on from the last
        message, as a line in a terminal does, so it doesn't know what the person hears."""
        self.session.talk._get_old()
        asks = [self.rust, "daw", "chat", str(self.song), words, "--json", "--quiet"]
        done = subprocess.run(asks, env={**os.environ, "ZPKT_PYTHON": "off", "ZPKT_DAW_RUST": "on"}, capture_output=True, text=True, timeout=300)  # fmt: skip
        if not done.stdout.startswith("{"):  # it ends with 1 when it made nothing, and says why
            raise RuntimeError(f"{self.rust} gave no answer: {(done.stderr or done.stdout)[-300:]}")
        turn: Row = json.loads(done.stdout)
        if turn["failed"]:  # for `settled`, which looks at the last question
            self.session.talk._door.asked.append({"failed": turn["failed"], "turns": [], "rules": "", "song": ""})
        return turn


def settled(got: Got) -> Got:
    """Without an answer nothing is changed, and the chat says so. That is no right answer to anything."""
    if got.asked and (why := got.asked[-1].get("failed")) and not got.lines and not got.offered:
        got.verdict, got.why = "unanswered", [str(why)]
    return got


def _less(rig: Any, untold: Sequence[str]) -> Any:
    return replace(rig, daw_chat_tells=rig.daw_chat_tells - set(untold)) if untold else rig


# ---- the report --------------------------------------------------------------------------------------------------------


def table(held: Row, rows: Sequence[Got]) -> str:
    """For each model, with these names and this view, a line a kind. What can't be known without a look stands apart, so that two
    views can be compared by the rest."""
    out, needs = list[str](), {q["id"] for q in held["questions"] if q.get("looks")}
    for model, names, view in dict.fromkeys((row.model, row.names, row.view) for row in rows):
        its = [row for row in rows if (row.model, row.names, row.view) == (model, names, view)]
        out += [f"## {model}, {VIEWS[view]} ({view}), names of {'December 29' if names == 'then' else 'now'}", "",
                "| kind | right | in all wordings | nothing else changed | cents an answer | seconds |", "|---" * 6 + "|"]  # fmt: skip
        plain, apart = [r for r in its if r.id not in needs], [r for r in its if r.id in needs]
        out += [
            _line(held["kinds"][kind], [r for r in plain if r.kind == kind])
            for kind in dict.fromkeys(r.kind for r in plain)
        ]
        out += [_line("**All of these**", plain)] if plain else []
        if apart and view == "looks":
            out += [_line("Needs a look", apart)]
        elif apart:
            out += [_line("Can't be known in this view, so it should say that", apart)]
        out += [""]
        if view == "looks" and apart:
            out += [f"It looked in {sum(bool(r.looks) for r in apart)} of the {len(apart)} that need it."]
        code, helped, eyes = sum(r.by_code for r in its), sum(r.helped for r in its), sum(r.eyes for r in its)
        untested, without = (sum(r.verdict == word for r in its) for word in ("untested", "unanswered"))
        out += [f"{code} answered by the chat itself, with no model. {helped} put right by the stronger model. {untested} not tested, "
                f"since the look that should fail was never taken. {without} got no answer. {eyes} have to be read, too: code can't settle them.", ""]  # fmt: skip
    return "\n".join(out)


def _line(name: str, rows: Sequence[Got]) -> str:
    tried, each = [row for row in rows if row.verdict in ("right", "wrong")], dict[str, list[bool]]()
    for row in tried:
        each.setdefault(row.id, []).append(row.verdict == "right")
    middle = sorted(row.seconds for row in rows)[len(rows) // 2]
    return (
        f"| {name} | {sum(r.verdict == 'right' for r in tried)} of {len(tried)} | {sum(map(all, each.values()))} of {len(each)} "
        f"| {sum(not r.strayed for r in rows)} of {len(rows)} | {100 * sum(r.dollars for r in rows) / len(rows):.2f} | {middle:.1f} |"
    )


def earlier(folders: Sequence[Path]) -> list[Got]:
    """The answers of earlier runs. One without a view is of December 29, 2026, when all had the wider one."""
    rows = [row for folder in folders for row in json.loads((folder / "run.json").read_text())]
    return [settled(Got(**{"view": "looks", **row})) for row in rows]


def told_short(got: Got, most: int = 260) -> str:
    """An answer in a line. One that isn't right has why, what it did and what it said below that."""
    cut = lambda text: text if len(text) <= most else f"{text[: most - 4]} ..."  # noqa: E731
    out = [f"{got.verdict:10} {got.model:8} {got.id:12} {got.say[:70]}", *(f"           - {why}" for why in got.why)]
    if got.verdict != "right":
        out += [f"           made: {cut(' | '.join(got.lines))}"] if got.lines else []
        out += [f"           {one['name']}: {cut(' | '.join(one['lines']))}" for one in got.offered]
        out += [f"           said: {cut(' / '.join(got.answer.splitlines()))}"] if got.answer else []
    return "\n".join(out)


def other(then: Sequence[Got], now: Sequence[Got]) -> str:
    """Which answers are judged otherwise than before, a line for each."""
    key = lambda row: (row.view, row.names, row.model, row.id, row.wording)  # noqa: E731
    was = {key(row): row.verdict for row in then}
    out = [f"{was[key(row)]:10} -> {row.verdict:10} {row.model:8} {row.id:12} {row.say[:70]}" for row in now if was[key(row)] != row.verdict]  # fmt: skip
    return "\n".join([f"{len(out)} of {len(now)} are judged otherwise than then.", *out])


def answers(held: Row, rows: Sequence[Got]) -> str:
    """Each question with what the models answered, to be read."""
    out = ["# The hard questions, and what was answered"]
    for q in held["questions"]:
        some = [row for row in rows if row.id == q["id"]]
        if not some:
            continue
        out += ["", f"## {q['id']}"]
        for pas in dict.fromkeys(_passes(as_asked(q, row.names, row.view == "looks")) for row in some):
            out += ["", pas]
        for row in some:
            took = "".join(f" It looked at: {json.dumps(one['look'], ensure_ascii=False)}." for one in row.looks)
            offers = "".join(f" {one['name']}: {one['says'] or '; '.join(one['lines'])}." for one in row.offered)
            out += ["", f"- **{row.model}**, {row.view}, \"{row.say}\"", f"  - {row.verdict}{': ' + '; '.join(row.why) if row.why else ''}",
                    f"  - {' / '.join(row.answer.splitlines()) or '(nothing)'}{offers}{took}"]  # fmt: skip
    return "\n".join(out) + "\n"


def _passes(q: Row) -> str:
    return f"**A pass:** {q['pass']}" + (" *(Read these: code can't settle it.)*" if q.get("eyes") else "")


def reading(held: Row, names: str = "then") -> str:
    """The questions for people."""
    new = session_names.of_file(NEW).new if names == "now" else {}
    called_now = {key: new.get(name, name) for key, name in held["tracks"].items()}
    name = lambda text: NAMED.sub(lambda m: ", ".join(called_now[k] for k in (held["groups"][m[2]] if m[1] else [m[2]])) if m[2] in {**held["tracks"], **held["groups"]} else m[0], text)  # noqa: E731  # fmt: skip
    out = ["# Hard questions for the chat", ""]
    for kind, called in held["kinds"].items():
        out += [f"## {called}", ""]
        for q in (as_asked(q, names) for q in held["questions"] if q["kind"] == kind):
            out += [f'**{q["id"]}**: "{name(q["say"][0])}"', ""]
            if q.get("before"):
                out += ["Before it: " + " / ".join(name(one["say"]) for one in q["before"]), ""]
            out += [f"A pass: {q['pass']}", ""]
    return "\n".join(out)


def save(out: Path, held: Row, rows: Sequence[Got]) -> None:
    """Everything of a run. What is sent again and again stands in a file of its own, and is named by its fingerprint."""
    (out / "sent").mkdir(parents=True, exist_ok=True)

    def once(text: str) -> str:
        file = out / "sent" / f"{hashlib.sha256(text.encode()).hexdigest()[:12]}.txt"
        if not file.exists():
            file.write_text(text)
        return file.name

    told = list[Row]()
    for row in rows:
        one = asdict(row)
        one["asked"] = [{**ask, "rules": once(ask["rules"]), "song": once(ask["song"])} for ask in one["asked"]]
        told.append(one)
    (out / "run.json").write_text(json.dumps(told, ensure_ascii=False, indent=1))
    (out / "answers.md").write_text(answers(held, rows))
    (out / "table.md").write_text(table(held, rows) + "\n")


# ---- the cost ----------------------------------------------------------------------------------------------------------


def tokens(text: str) -> int:
    return round(len(text) / 3.2)


def cost(rows: Sequence[Got], model: str) -> tuple[float, float]:
    """Dollars for these questions, as they were asked with recorded answers: what is likely, and with nothing from a cache and
    long thoughts. The rules and the song are mostly in the cache from the question before."""
    read, write, cached, into = PRICES[model]
    likely, much, held = 0.0, 0.0, set[str]()
    for ask in (ask for row in rows for ask in row.asked):
        front = ask["rules"] + ask["song"]
        fixed, rest = tokens(front), tokens(" ".join(said for _who, said in ask["turns"]))
        likely += fixed * (cached if front in held else into) + rest * read + (tokens(ask.get("answer", "")) + THINKS[model]) * write  # fmt: skip
        much += (fixed * into + rest * read) * 1.5 + 4 * THINKS[model] * write
        held.add(front)
    return likely / 1e6, much / 1e6


# ---- the command -------------------------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=("read", "run", "plan", "table", "again"))
    p.add_argument("--file", type=Path, default=SONG, help="the song in tones, for a run without --project")
    p.add_argument("--project", help="the song itself, in a copy")
    p.add_argument("--kinds", nargs="+", default=[], help="only these kinds")
    p.add_argument("--only", nargs="+", default=[], metavar="ID", help="only these questions")
    p.add_argument("--wordings", type=int, default=3, choices=(1, 2, 3), help="how many of the three")
    p.add_argument("--times", type=int, default=1)
    p.add_argument("--names", nargs="+", choices=("then", "now"), default=["then"], help="the tracks' names: of December 29, 2026, or as the song has them now")  # fmt: skip
    p.add_argument("--view", nargs="+", choices=tuple(VIEWS), default=["off"], help="how much of the song the model is told: " + "; ".join(f"{key}: {what}" for key, what in VIEWS.items()))  # fmt: skip
    p.add_argument("--of", nargs="+", type=Path, default=[], metavar="FOLDER", help="for `table` and `again`: the --out of earlier runs")  # fmt: skip
    p.add_argument("--ask", nargs="+", choices=tuple(MODELS), default=[], help="ask these models, which costs money")
    p.add_argument("--rust", default="", metavar="PROGRAM", help="with --ask deepseek: this zpkt program answers, as the chat in Rust does")  # fmt: skip
    p.add_argument("--bad", action="store_true", help="without --ask: the recorded wrong answers")
    p.add_argument("--part", default="1/1", help="2/4: the second quarter of the questions, to run several at once")
    p.add_argument("--most", type=float, default=0.10, help="dollars in all, at which it stops")
    p.add_argument("--minutes", type=float, default=60.0, help="after which it asks nothing more")
    p.add_argument("--quiet", type=float, default=5.0, help="minutes without a change by the person before it begins")
    p.add_argument("--tmp", type=Path, help="where it works. Without it: beside the person's song, on its disk")
    p.add_argument("--out", type=Path, help="a folder for everything that was sent and answered")
    args = p.parse_args(argv)
    held = json.loads(FILE.read_text())
    if args.what == "read":
        print("\n".join(reading(held, names) for names in args.names))
        return 0
    if args.what == "table":
        print(table(held, earlier(args.of)))
        return 0
    if args.what == "plan":
        args.ask, args.bad = [], False
    if again := args.what == "again":
        args.ask = []
    n, of = map(int, args.part.split("/"))
    some, began, rows = picked(held, args.kinds, args.only)[n - 1 :: of], time.time(), list[Got]()
    with sessions.a_folder(args) as folder, contextlib.ExitStack() as last:
        try:
            song, quiet = last.enter_context(sessions.a_song(args, folder, args.most))
        except sessions.Stopped as why:
            print(f"Stopped: {why}")
            return 2
        tells = told(folder, args.most)

        def may(dollars: float) -> None:
            """Before each request, so that only the last one can go over `--most`."""
            quiet()
            if args.ask and chat.Spent().today() + dollars >= args.most:
                raise sessions.Stopped(f"${args.most:g} is spent")
            if time.time() - began > args.minutes * 60:
                raise sessions.Stopped(f"{args.minutes:g} minutes are up")

        first, asker, code, old = (song / PROJECT).read_bytes(), None, 0, list[Got]()
        try:
            old += [row for row in earlier(args.of) if any(q["id"] == row.id for q in some)] if again else []
            ways = dict.fromkeys((row.view, row.names) for row in old) if again else list(product(args.view, args.names))  # fmt: skip
            for view, names in ways:
                if asker:
                    asker.session.end()
                (song / PROJECT).write_bytes(first)
                print(f"View {view!r}, {VIEWS[view]}. Besides the tracks it tells: {tells(view) or 'nothing'}")
                door = Again() if again else openrouter.Door(_key()) if args.ask else sessions.Recorded()
                asker = Asker(held, song, door, may, names, view, args.rust if args.ask else "")
                asker.session.needs = sessions.FREE_GB if args.project else 0.0
                each = [(q, n) for _time in range(args.times) for q in some for n in range(args.wordings if args.ask else 1)]  # fmt: skip
                jobs = [partial(asker.ask, q, n, model, args.bad, args.what != "plan") for q, n in each for model in args.ask or ["recorded"]]  # fmt: skip
                if again:
                    by = {q["id"]: q for q in some}
                    jobs = [partial(asker.again, by[row.id], row) for row in old if (row.view, row.names) == (view, names)]  # fmt: skip
                for job in jobs:
                    got = job()
                    rows.append(got)
                    if args.out and args.ask:  # paid for, so it is kept at once
                        save(args.out, held, rows)
                    if args.what != "plan":
                        print(told_short(got), flush=True)
        except sessions.Stopped as why:
            print(f"\nStopped: {why}")
        except Exception:  # what it cost and what came of it so far is told all the same
            print(f"\nBROKEN OFF by an error:\n{traceback.format_exc()}", flush=True)
            code = 1
        finally:
            spent = chat.Spent().today()
            if asker:
                asker.session.end()
            if args.out and rows:
                save(args.out, held, rows)
    if args.what == "plan":
        many = args.wordings * args.times  # all are taken to cost as much as the first wording
        for view, names in dict.fromkeys((row.view, row.names) for row in rows):
            its = [row for row in rows if (row.view, row.names) == (view, names)]
            print(f"\n{VIEWS[view]} ({view}), names {names}: {len(its)} questions, {sum(bool(row.asked) for row in its)} of them for a model, "
                  f"asked {many} times each: {many * sum(len(row.asked) for row in its)} requests")  # fmt: skip
            for model in MODELS:
                likely, much = cost([row for row in its if row.kind == "puzzle" or model != "sonnet-long"], model)
                print(f"{model:11} about ${many * likely:.2f}, and ${many * much:.2f} if nothing is in the cache and it thinks long"
                      f"{' (the puzzles alone)' * (model == 'sonnet-long')}")  # fmt: skip
        return code
    if rows:
        print(f"\n{table(held, rows)}")
    if again:
        print(other(old, rows))
    print(f"${spent:.4f}, {time.time() - began:.0f} s in all")
    return code


def told(folder: Path, most: float) -> Callable[[str], str]:
    """The chat of this machine in a folder of its own. Answers what sets the view: it is in force for the next `Asker`. What the
    person allowed besides, such as the knobs of a plug-in, stays in every view."""
    import os

    from zpkt.ableton_live import config

    sessions.settings(folder, most)
    base = config.rig().daw_chat_tells

    def tells(view: str) -> str:
        os.environ["ZPKT_DAW_CHAT_TELLS"] = session_sizes.tells(view, base)
        config.rig.cache_clear()
        return os.environ["ZPKT_DAW_CHAT_TELLS"]

    return tells


def _key() -> Path:
    from zpkt.ableton_live import config

    return config.rig().daw_chat_key


if __name__ == "__main__":
    sys.exit(main())
