"""Kinds of edits that `zpkt daw chat` knows beside levels, pans, mutes and the like (zpkt.daw.chat_words has those).

**A kind is one module with one object**: a class that extends `Kind`, and `KIND = Yours()` at its end. Its name goes into
`MODULES`, and nothing else is changed. A kind turns what the model writes into lines of `zpkt daw set`. From these lines come
undo, versions, before and after, and the sound, as for any other edit.

**The model hears of a kind only when a message needs it** (`Kind.wanted`, by words alone). What it is told then stands behind
the message. The rules and the song before it stay the same to the letter, so plain messages are as quick and as sure as ever.

**What a kind newly tells the model needs a word of the person.** `daw_chat_tells` in `rig.toml` names the kinds whose facts may
leave this machine: `daw_chat_tells = "notes"`. A kind that has something to tell (`Kind.leaves`) and isn't named there is not
told, and the chat says what it would have needed.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cache
from typing import Any, ClassVar

import numpy as np

from zpkt.ableton_live import config
from zpkt.daw import openrouter
from zpkt.daw.model import Project, ProjectError

Row = dict[str, Any]
Edit = dict[str, Any]
Sound = tuple[np.ndarray, float]  # sides x samples, and the rate
MODULES: tuple[str, ...] = (
    "chat_arrange",
    "chat_punch",
    "chat_knobs",
    "chat_tracks",
    "chat_beats",
)  # of zpkt.daw, one for each kind
MORE = "For this message there are more edits than those above. The same rules hold for them."


@dataclass(frozen=True)
class Look:
    """What the song itself says to a question. `again`: the model reads it and answers once more. Else the person does."""

    text: str
    again: bool = False


class Kind:
    """One kind of edit. What isn't marked as "may be left out" has to be there."""

    name: ClassVar[str]  # one word, for `daw_chat_tells` too
    does: ClassVar[frozenset[str]]  # the "do" words of its edits. No other kind has them
    leaves: ClassVar[str] = (
        ""  # what newly leaves this machine, for the person. "": nothing does, so it needs no switch
    )
    looks: ClassVar[frozenset[str]] = frozenset()  # "do" words that only ask something of the song
    careful: ClassVar[bool] = False  # is the stronger model asked first?
    clips: ClassVar[bool] = False  # does the model need to know where the clips begin and end?

    def wanted(self, message: str, song: Row, before: Sequence[Row]) -> bool:
        """Does this message need it? By words alone, and rather no. `song`: chat_words.state. `before`: earlier turns."""
        raise NotImplementedError

    def forms(self, message: str, project: Project, song: Row) -> str:
        """How the model writes these edits, and what it has to know for that. Only this and a `Look` leave the machine."""
        raise NotImplementedError

    def edits(self, raw: Edit, project: Project, song: Row) -> list[Edit]:
        """What the model wrote as edits that are whole. `ProjectError` says why not; chat_words.Never: nobody can."""
        raise NotImplementedError

    def lines(self, edit: Edit, project: Project) -> list[str]:
        """The lines of `zpkt daw set`, always the same ones for the same edit. No `;` is in them."""
        raise NotImplementedError

    def plain(self, edit: Edit) -> str:
        """The edit as a person would say it."""
        raise NotImplementedError

    # ---- these may be left out ---------------------------------------------------------------------------------------

    def fits(self, edit: Edit, hear: Callable[[str], Sound | None]) -> Edit:
        """The edit with what only the sound can say. `hear` gives a track by itself, before its fader and with the edits
        before this one, None where it can't be played. What comes of it stays here: `told` leaves it out."""
        return edit

    def doubt(self, message: str, raw: Edit, edit: Edit, project: Project) -> str:
        """Why the message doesn't say so, or "". Place, bars and names of tracks are held against it already."""
        return ""

    def checked(self, raw: Edit, edit: Edit) -> Edit:
        """The edit as zpkt.daw.chat_checks holds it against the message. "placed": the kind looks at the place itself."""
        return {k: v for k, v in edit.items() if k != "goal"}  # nobody has to say where it begins to sound

    def readings(self, message: str, meant: list[tuple[str, list[str]]], project: Project, song: Row) -> list[tuple[str, list[str]]]:  # fmt: skip
        """The meanings of a message (chat_words.readings), for a kind that knows better which ones there are."""
        return meant

    def asks(self, edit: Edit, project: Project) -> str:
        """What the person has to say yes to before it is made, or "". For what they would miss."""
        return ""

    def told(self, edit: Edit) -> Edit:
        """The edit as it stands in the conversation, for the messages after it. Short."""
        return edit

    def ways(self, message: str, song: Row) -> tuple[str, ...]:
        """How several versions should differ: the model is asked once for each. (): one version, or as chat_checks says."""
        return ()

    def choices(self, edit: Edit, project: Project, message: str) -> list[Edit]:
        """Several edits that this one can become, the best first, as when a search finds three. The person hears them."""
        return [edit]

    def look(self, raw: Edit, project: Project, sound: Callable[[], str]) -> Look:
        """The answer to one of `looks`. `sound` gives the file of the whole song as it is now, "" when there is none."""
        raise NotImplementedError


@cache
def every() -> tuple[Kind, ...]:
    """All kinds there are."""
    return tuple(importlib.import_module(f"zpkt.daw.{name}").KIND for name in MODULES)


def of(edit: Edit) -> Kind | None:
    """The kind that an edit is of, None for the plain ones."""
    return next((kind for kind in every() if edit.get("do") in kind.does), None)


@dataclass(frozen=True)
class Needed:
    """The kinds that a message needs. `shut`: those whose facts may not leave this machine."""

    told: list[Kind] = field(default_factory=list)
    shut: list[Kind] = field(default_factory=list)

    def forms(self, message: str, project: Project, song: Row) -> str:
        """What stands behind the message, "" for a plain one."""
        from zpkt.daw import chat_words

        clips = [chat_words.clips_of(message, project, song)] if any(kind.clips for kind in self.told) else []
        forms = [kind.forms(message, project, song) for kind in self.told]
        return "\n".join(["", "", MORE, *forms, *filter(None, clips)]) if self.told else ""

    def ways(self, message: str, song: Row) -> tuple[str, ...]:
        return next((ways for kind in self.told if (ways := kind.ways(message, song))), ())

    def readings(self, message: str, meant: list[tuple[str, list[str]]], project: Project, song: Row) -> list[tuple[str, list[str]]]:  # fmt: skip
        for kind in self.told:
            meant = kind.readings(message, meant, project, song)
        return meant

    def minds(self, minds: tuple[openrouter.Mind, ...]) -> tuple[openrouter.Mind, ...]:
        """Who is asked, the first one first. Some kinds are the stronger model's."""
        turn = any(kind.careful for kind in self.told) and minds[0] is openrouter.QUICK
        return (openrouter.CAREFUL, openrouter.QUICK) if turn else minds

    def takes(self, raw: Edit) -> Kind | None:
        return next((kind for kind in self.told if raw.get("do") in kind.does | kind.looks), None)

    @property
    def notice(self) -> str:
        """What the person hears of a kind that is shut."""
        return " ".join(
            f'zpkt can do more here once "{kind.name}" stands in daw_chat_tells in rig.toml. Then this goes to the model too: '
            f"{kind.leaves}."
            for kind in self.shut
        )


def needed(message: str, song: Row, before: Sequence[Row], tells: frozenset[str]) -> Needed:
    some = [kind for kind in every() if kind.wanted(message, song, before)]
    may = [not kind.leaves or kind.name in tells for kind in some]
    return Needed(
        [k for k, yes in zip(some, may, strict=True) if yes], [k for k, yes in zip(some, may, strict=True) if not yes]
    )


def lines(project: Project, edit: Edit) -> list[str] | None:
    """The lines of an edit of these kinds, None for a plain one."""
    kind = of(edit)
    if kind is None:
        return None
    made = kind.lines(edit, project)
    if wrong := next((line for line in made if ";" in line), None):
        raise ProjectError(f"an edit line can't have a ';' in it: {wrong[:80]!r}")
    return made


def asks(project: Project, edits: Sequence[Edit]) -> str:
    """What the person has to say yes to before these edits are made, or ""."""
    return " ".join(why for edit in edits if (kind := of(edit)) and (why := kind.asks(edit, project)))


def plain(edit: Edit) -> str | None:
    kind = of(edit)
    return kind.plain(edit) if kind else None


def told(edit: Edit) -> Edit:
    """The edit as it stands in the conversation. Of a kind that isn't to be told any more, only that there was one."""
    kind = of(edit)
    if kind is None:
        return edit
    may = not kind.leaves or kind.name in config.rig().daw_chat_tells
    return kind.told(edit) if may else {key: edit[key] for key in ("do", "track") if key in edit}
