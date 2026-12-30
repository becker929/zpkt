"""`zpkt daw chat` on the command line: one message, or a conversation (zpkt.daw.chat does the work)."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict
from functools import partial
from typing import Any

from zpkt.daw import chat, versions
from zpkt.daw.model import Project, ProjectError

MANY = re.compile(r"\s*versions?\s*:\s*", re.I)
HELP = """  say what to change, as in: hats down 2 dB in bars 17 to 32
  a, b      hear the same bars before the last edit (a), and with it (b)
  undo      keep the song as it was before it
  now, a, b, c    after a vague message: the song as it is, and each version of it
  keep c    make that version. keep before, keep after, keep now: another one after all
  versions: ...   offers several versions of any message
  careful: ...   a slower and stronger model reads this message
  show ...  what this message would send away. Nothing is sent
  save, save as ...   keep the song as it is now, under a name if you like
  saved     what you saved. open 3 puts number 3 into the song
  new       forget the messages so far
  ctrl-D    the end"""


class Player:
    """Plays one file at a time, with the Mac's own player: the next one ends it."""

    def __init__(self, on: bool = True) -> None:
        self._with = shutil.which("afplay") if on else None
        self._now: subprocess.Popen[bytes] | None = None

    @property
    def there(self) -> bool:
        return self._with is not None

    def play(self, file: str) -> bool:
        self.stop()
        if self._with is None or not file:
            return False
        self._now = subprocess.Popen([self._with, file], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True

    def stop(self) -> None:
        if self._now is not None and self._now.poll() is None:
            self._now.terminate()
        self._now = None


def _say(line: str) -> None:
    print(line, flush=True)


def _bars(row: chat.Row) -> str:
    first, last = row["bars"]
    return f"bar {first}" if first == last else f"bars {first} to {last}"


def _wanted(message: str) -> tuple[str, int | None]:
    """The message, and how many versions it asks for."""
    forced = MANY.match(message)
    return (message[forced.end() :], 3) if forced else (message, None)


class Talk:
    """Tells what comes of a message while it happens."""

    def __init__(self, one: chat.Chat, player: Player) -> None:
        self.chat, self.player = one, player
        self.last: chat.Turn | None = None

    def tell(self, what: str, row: chat.Row) -> None:
        if what == "edits":
            _say(row["short"].get("changed") or "\n".join(row["changed"]))
            for doubt in row["doubts"]:
                _say(f"LOOK AT THIS: {doubt['edit']}\n  {doubt['why']}. Undo takes it back")
        elif what == "starting":
            _say("no internet. The small model on this Mac starts")
        elif what == "version":
            self._version(row)
        elif what == "whole" and row["solos"]:
            _say(row["changed"][0])
            for one in row["solos"]:
                _say(f"  {one['name']}: {one['file']}")
        elif what == "playing":
            if row["silent"]:
                _say(f"NOT HEARD: {row['short'].get('silent') or row['silent']}")
            if row["missing"]:
                _say(row["short"].get("missing") or "; ".join(row["missing"]))
            if self.player.play(row["after"]):
                _say(f"  {_bars(row)} play{'' if row['before'] else '. There is no sound of the song before'}")
                return
            _say(f"  {_bars(row)}, new: {row['after']}")
            _say(f"  {_bars(row)}, old: {row['before'] or 'there is none'}")

    def _version(self, row: chat.Row) -> None:
        """The newest of the versions that can be heard. The first one plays."""
        done = [v for v in row["versions"] if v["after"] or v["no_sound"]]
        if len(done) == 1:
            count = (
                "1 version, and it is not"
                if len(row["versions"]) == 1
                else f"{len(row['versions'])} versions, none of them"
            )
            _say(f"{count} made yet. {_bars(row).capitalize()} of each.")
            if not self.player.there:
                _say(f"  now: {row['before'] or 'there is no sound of the song as it is'}")
        one = done[-1]
        _say(f"{one['name']}: {f'{its}. ' if (its := one.get('says')) else ''}{'; '.join(one['changed'])}")
        for doubt in one["doubts"]:
            _say(f"  look at this: {doubt['edit']}, {doubt['why']}")
        if one["no_sound"]:
            _say(f"  there is no sound of it: {one['no_sound']}")
        elif not (len(done) == 1 and self.player.play(one["after"])) and not self.player.there:
            _say(f"  {one['after']}")

    def say(self, message: str) -> chat.Turn:
        self.player.stop()
        words, versions = _wanted(message)
        turn = self.chat.say(words, self.tell, versions)
        self._told(turn)
        return turn

    def keep(self, name: str, ident: int | None = None) -> chat.Turn:
        self.player.stop()
        if ident is None:
            offered = [t["id"] for t in self.chat.history() if t["versions"] or t["lines"]]
            if not offered:
                raise ProjectError("there is nothing to choose from in this conversation")
            ident = offered[-1]
        heard = list[str]()

        def tell(what: str, row: chat.Row) -> None:
            heard.append(what)
            self.tell(what, row)

        turn = self.chat.keep(ident, name, tell)
        if "edits" in heard:
            self._told(turn)
        else:  # it was made before, or it is the old song
            self.last = turn
            old = turn.kept in chat.OLD
            _say("the song is as it was before that message" if old else "\n".join(turn.changed))
            if self.player.play(turn.before if old else turn.after):
                _say(f"  {_bars(asdict(turn))} play")
        return turn

    def _told(self, turn: chat.Turn) -> None:
        self.last = turn if turn.edits or turn.versions else self.last
        for row in turn.left_out:
            _say(f"NOT done: {row['edit']}, {row['why']}")
        if turn.said:
            _say(turn.said)
        if turn.plays and not self.player.play(turn.before):
            _say(f"  {_bars(asdict(turn))}: {turn.before}")
        if turn.failed:
            _say(turn.failed)
        if turn.no_sound:
            _say(f"the edit is made, but there is no sound of it: {turn.no_sound}")
        took = ", ".join(f"{what} {turn.seconds[k]:.2f} s" for k, what in
                         (("edits", "made in"), ("playing", "heard after"), ("whole", "the whole song after")) if k in turn.seconds)  # fmt: skip
        by = turn.model + (f" at {turn.host}" if turn.host else "")
        if turn.model:
            _say(f"  {took + '. ' if took else ''}{by}, ${turn.dollars:.4f}")
        for row in turn.asked_before:
            _say(f"  asked before: {row['model']} at {row['host']}, {row['why']}")
        if turn.options:
            _say("\n".join(f"  {line}" for line in turn.options.splitlines()))

    def undo(self) -> None:
        turn = self.chat.undo()
        self.player.play(turn.after)
        _say("as before: " + "; ".join(turn.changed) + " is taken back")
        self.last = None

    def save(self, name: str = "") -> None:
        row = self.chat.save(name)
        _say(f"{'saved as' if row['new'] else 'it is saved already, as'} {versions.label(row)}")

    def saved(self) -> None:
        rows = self.chat.saved()
        _say(
            "\n".join(f"  {versions.label(row)}{', the song now' * row['now']}" for row in rows)
            or "nothing is saved yet"
        )

    def open(self, key: str) -> None:
        self.player.stop()
        done = self.chat.open(key)
        self.last = None
        _say(f"the song is {versions.label(done['opened'])} now")
        if done["saved"]:
            _say(f"  what was there is {versions.label(done['saved'])}")
        for note in done["notes"]:
            _say(f"  {note}")

    def ab(self, which: str) -> None:
        """Plays the last edit's bars, old (a) or new (b). Or the song and the versions that were offered."""
        last = self.last
        if last is None:
            _say("there is no edit to compare yet")
            return
        files = {"a": last.before, "b": last.after}
        if last.versions:
            files = {"now": last.before, **{v["name"].lower(): v["after"] for v in last.versions}}
        if which not in files:
            _say(f"there is no {which} here")
        elif not files[which]:
            _say(f"there is no sound of {which}")
        elif not self.player.play(files[which]):
            _say(f"{which}: {files[which]}")


def show(one: chat.Chat, message: str) -> None:
    """What would leave, as a person can read it."""
    bodies = one.shown(*_wanted(message))
    _say(f"This would go to OpenRouter, and from there to who runs {bodies[0]['model']}. Nothing was sent.")
    for n, body in enumerate(bodies, 1):
        head = {k: v for k, v in body.items() if k != "messages"}
        _say(f"\n---- question {n} of {len(bodies)}: {json.dumps(head)}")
        for said in body["messages"] if n == 1 else body["messages"][-1:]:
            text = said["content"]
            text = text if isinstance(text, str) else "\n\n".join(part["text"] for part in text)
            _say(f"[{said['role']}]\n{text}")


def run(args: argparse.Namespace, load: Callable[[], Project]) -> int:
    one, was = chat.Chat(load), os.environ.get(chat.SESSION)
    os.environ[chat.SESSION] = one.book.id  # so that shadow mode finds the message behind an edit
    try:
        return _run(args, one)
    finally:
        os.environ.pop(chat.SESSION)
        if was is not None:
            os.environ[chat.SESSION] = was


def _run(args: argparse.Namespace, one: chat.Chat) -> int:
    words = " ".join(args.words)
    talk = Talk(one, Player(not args.quiet and not args.as_json))
    if args.show:
        show(one, words or "hats down 2 dB")
        return 0
    if args.undo:
        talk.undo()
        return 0
    if args.keep:
        return 0 if talk.keep(args.keep).ok else 1
    if args.new:
        one.new()
        if not words:
            _say("the next message begins a new conversation")
            return 0
    if args.as_json:
        turn = one.say(_wanted(words)[0], versions=_wanted(words)[1])
        _say(json.dumps(asdict(turn), indent=1, ensure_ascii=False))
        return 0 if turn.ok else 1
    if words:
        turn = talk.say(words)
        if turn.edits:
            if talk.player.there:
                _say(f"  before: {turn.before or 'no sound'}\n  after:  {turn.after or 'no sound'}")
            _say(f"  to keep the old one: zpkt daw chat {args.project} --undo")
        elif turn.versions:
            _say(f"  to make one of them: zpkt daw chat {args.project} --keep A")
        return 0 if turn.ok else 1
    return converse(one, talk)


def converse(one: chat.Chat, talk: Talk) -> int:
    with contextlib.suppress(ImportError):
        import readline  # noqa: F401  (the arrow keys work then)
    one.new()  # words of yesterday are not meant any more. `undo` still goes back further
    one.get_ready()
    _say(f"{one.book.id.rpartition('-')[0]}: say what to change. help shows what else there is.")
    commands: dict[str, Callable[[], Any]] = {
        **{which: partial(talk.ab, which) for which in (*chat.NAMES.lower(), "now")}, "undo": talk.undo, "save": talk.save, "saved": talk.saved, "new": one.new, "help": lambda: _say(HELP),
    }  # fmt: skip
    while True:
        try:
            words = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            talk.player.stop()
            print()
            return 0
        try:
            if words.lower() in ("quit", "exit"):
                talk.player.stop()
                return 0
            if words.lower() in commands:
                commands[words.lower()]()
            elif words.startswith("show "):
                show(one, words[5:])
            elif found := re.fullmatch(r"keep ([a-h]|now|before|after)", words, re.I):
                talk.keep(found[1])
            elif found := re.fullmatch(r"save as (.+)", words, re.I):
                talk.save(found[1])
            elif found := re.fullmatch(r"open (\d+)", words, re.I):  # "open the filter" is a message
                talk.open(found[1])
            elif words:
                turn = talk.say(words)
                if turn.edits:
                    _say("  a: before, b: after, undo: keep the old one")
                elif turn.versions:
                    _say("  now: as it is, a, b, c: the versions, keep a: make that one")
        except ProjectError as why:
            print(why, file=sys.stderr, flush=True)
        except KeyboardInterrupt:
            _say("stopped waiting. See `zpkt daw set` for what the song has now")
