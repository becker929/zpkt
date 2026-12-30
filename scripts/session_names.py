"""The sessions of a song after its tracks got other names, and empty ones went (scripts/sessions.py, `--names`).

The sessions were typed with the old names, and begin with versions of the song that have them. So two things change. After a session
opens a version, that version gets the new names, and loses the same tracks. And the old names in the messages, in what is right
and in the recorded answers become the new ones.

**The new names are read from the song itself**, since each track keeps its number. So a late change needs nothing here. A song
in tones has no such version: for that one they stand in the file. In the file are also the messages whose right answer is another
one now (`marks`), and those that make no sense any more (`left_out`). All of it is written with the old names.

In a person's own words a name is only changed where nobody could take it for a word: "Fills 4", and never "kick".
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zpkt.daw.model import Project

Row = dict[str, Any]
TYPED = ("say", "messages")  # a person's own words
WRITTEN = ("said", "answers")  # the chat's and the model's
LEFT = ("goal", "then", "else", "says", "says_not", "name", "id", "open", "do")  # no name of a track is in these
LINE = re.compile(r"(?P<name>[^=@]+?)(?P<rest>\.(?:on|volume|pan)\b.*)")


@dataclass
class Names:
    new: dict[str, str] = field(default_factory=dict)  # {old: new}, those that changed
    gone: set[str] = field(default_factory=set)

    @classmethod
    def between(cls, then: Iterable[Project], now: Project) -> Names:
        """What versions of a song call their tracks, against what it calls the same ones now."""
        its, out = {track["id"]: track["name"] for track in now.tracks}, cls()
        for song in then:
            for track in song.tracks:
                old = track["name"]
                if track["id"] not in its:
                    out.gone.add(old)
                elif its[track["id"]] != old:
                    out.new[old] = its[track["id"]]
        return out

    def lines(self, song: Project) -> list[str]:
        """What gives this song the new names, as lines of `zpkt daw set`."""
        rows = {track["id"]: track for track in song.tracks}
        kept = set[int]()  # the groups that hold something that stays
        for track in song.tracks:
            while track["name"] not in self.gone and (track := rows.get(track.get("group", -1), {})):  # type: ignore[assignment]
                if track["id"] in kept:
                    break
                kept.add(track["id"])
                if track["name"] in self.gone:
                    track = {**track, "name": ""}  # what is around it is looked at too
        gone = [t for t in song.tracks if t["name"] in self.gone]
        out = [f"-group {t['name']}" for t in gone if t["id"] in kept]
        rest = [t["name"] for t in gone if t["id"] not in kept]
        new = {t["name"]: self.new[t["name"]] for t in song.tracks if t["name"] in self.new}
        out += [f"-tracks {json.dumps(rest, ensure_ascii=False)}"] if rest else []
        return out + ([f"+names {json.dumps(new, ensure_ascii=False)}"] if new else [])

    def _in(self, text: str, typed: bool) -> str:
        some = [name for name in self.new if not typed or re.search(r"\d", name)]
        if not some:
            return text
        any_ = "|".join(re.escape(name) for name in sorted(some, key=len, reverse=True))
        return re.sub(rf"(?<!\w)(?:{any_})(?!\w)", lambda m: self.new[m[0]], text)

    def put(self, what: Any, key: str = "") -> Any:
        """The same, with the new names, and without what is gone."""
        if key in LEFT:
            return what
        if isinstance(what, dict):
            return {name: self.put(one, name) for name, one in what.items()}
        if isinstance(what, list):
            return [self.put(one, key) for one in what if not self._lost(one)]
        if not isinstance(what, str):
            return what
        if key in TYPED or key in WRITTEN:
            return self._in(what, key in TYPED)
        if key == "lines":
            its = LINE.fullmatch(what)
            return f"{self.new.get(its['name'], its['name'])}{its['rest']}" if its else what
        return self.new.get(what, what)

    def _lost(self, one: Any) -> bool:
        return (
            one in self.gone if isinstance(one, str) else isinstance(one, dict) and str(one.get("track")) in self.gone
        )


def marked(held: Row, file: Path) -> Row:
    """The sessions and goals with the marks of the file, still with the old names."""
    more = json.loads(file.read_text())
    marks, out = more.get("marks", {}), more.get("left_out", {})
    sessions = [
        {**one, "steps": [{**step, **marks.get(str(step.get("id")), {})} for step in one["steps"] if str(step.get("id")) not in out]}
        for one in held["sessions"]
    ]  # fmt: skip
    return {**held, "sessions": sessions, "goals": [{**goal, **marks.get(goal["name"], {})} for goal in held["goals"]]}


def of_file(file: Path) -> Names:
    names = json.loads(file.read_text())["names"]
    return Names({old: new for old, new in names.items() if new}, {old for old, new in names.items() if not new})


def put(rows: Sequence[Row], names: Names) -> list[Row]:
    """The steps after a version is opened are written with the new names. What opens it isn't: that version has the old ones."""
    out = list[Row]()
    for row in rows:
        its = names.put(row)
        its["steps"] = [step if "open" in step else names.put(step) for step in row.get("steps", [])]
        out.append(its)
    return out
