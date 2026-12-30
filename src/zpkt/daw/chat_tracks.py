"""The tracks themselves: "rename Fills 4 to Kick mid", "delete the empty tracks", "put the hats in a group called Tops".

A kind of edit of `zpkt daw chat` (zpkt.daw.chat_kinds). It tells the model nothing new: the names of the tracks, and which lies
in which group. The lines that it makes are those of zpkt-project/src/names.rs, which has the rules.

    {"do": "rename", "names": {"Fills 4": "Kick mid", "kick": "Old kick"}}
    {"do": "delete", "tracks": ["Pad", "Break bus"]}        {"do": "delete", "empty": true}
    {"do": "group", "tracks": ["Hats", "Clap"], "into": "Tops"}      into nothing: out of its group
    {"do": "ungroup", "track": "Tops"}

**A track that is heard isn't deleted at once.** The person is told what would be missing, and a "yes" deletes it (`asks`).
**The answer says what went**, and which plug-ins were nowhere else. `undo` brings all of it back.
**A track that got another name still answers to the old one** (`now_called`), where that can mean nothing else.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from zpkt.daw import chat_checks, chat_ears, chat_words, in_rust
from zpkt.daw.chat_kinds import Edit, Kind
from zpkt.daw.model import Project, ProjectError, Track

Row = dict[str, Any]
FOLDER = r"(?:sub-?)?(?:group|folder)s?"
TRACK = r"(?:tracks?|channels?|bus(?:es)?|groups?|folders?|ones?|lanes?)"
GOES = r"(?:delete|remove|erase|discard|get rid of|throw (?:out|away)|trash|clean ?(?:up|out)|clear out|tidy(?: up)?)"
ASKS = re.compile(
    r"\bre-?nam\w+|\b(?:call(?:ed)?|label)\b(?! (?:me|you))|\b(?:new|better|clear(?:er)?|other|different|proper|real|good) names?\b"
    r"|\bnam(?:e|es|ed|ing)\b|\bdelet\w+|\berase\b|\btrash\b|\bunused\b"
    rf"|\b{GOES}\b[^.;!?]*\b{TRACK}\b|\bempty\b[^.;!?]*\b{TRACK}\b|\b{TRACK}\b[^.;!?]*\bempty\b"
    r"|\b(?:un-?group|re-?group|group (?:up|together|them|these|those|all|the))\b"
    rf"|\b(?:put|move|take|pull|drag|get|bring|dissolve|bundle|gather|collect|new)\b[^.;!?]*\b{FOLDER}\b"
    rf"|\b(?:make|create|add|need|want)\b[^.;!?]*\b(?:an?|new|into|two|three)\s+(?:\w+\s+)?{FOLDER}\b", re.I,
)  # fmt: skip
INTO = r"\b(?:put|move|take|pull|drag|get|bring)\b[^.;!?]*\b(?:in|into|inside|to|out of|from)\s+(?:the\s+|my\s+)?"
RENAMES = re.compile(r"\bre-?nam\w+|\bcall(?:ed)?\b|\bnam(?:e|es|ed|ing)\b", re.I)
WHOLE = frozenset({"rename", "delete", "group", "ungroup"})


class Tracks(Kind):
    name = "tracks"
    does = WHOLE

    def wanted(self, message: str, song: Row, before: Sequence[Row]) -> bool:
        last = before[-1] if before else {}
        if any(edit["do"] in self.does for edit in [*(last.get("edits") or []), *(last.get("offer") or [])]):
            return True  # "and the crash too"
        groups = "|".join(re.escape(t["name"]) for t in song["tracks"] if t["kind"] == "group")
        if groups and re.search(rf"{INTO}(?:{groups})(?!\w)", message, re.I):
            return True
        return bool(ASKS.search(chat_checks.without_names(chat_checks.song_of(song), message, main=False)))

    def forms(self, message: str, project: Project, song: Row) -> str:
        groups = [
            f"{track['name']} ({', '.join(one['name'] for one in project.tracks if one['group'] == track['id']) or 'nothing in it'})"
            for track in project.tracks
            if track["kind"] == "group"
        ]
        return f"""{{"do":"rename","names":{{"Track 1":"Sub","Track 2":"Lead"}}}}  another name for a track, a bus, a group or a return: the name now, \
and the new one. All new names of the message in one edit. Two tracks can trade their names. No two have the same name, and none has / = @ : ; or " in it. \
When the message leaves the names to you, call each track by what it plays, in one to three words.
{{"do":"delete","tracks":["A","B"]}}  deletes whole tracks, buses, groups or returns by name. A group goes with all that is in it. {{"do":"delete","empty":true}} \
deletes all that hold nothing: the program finds them. Only for "delete" or "remove" of a track as a whole. For some bars write "cut", and to silence a track "mute".
{{"do":"group","tracks":["A","B"],"into":"Tops"}}  puts tracks into the group Tops. When there is no group of that name, it is made. "into":null takes them \
out of their group.
{{"do":"ungroup","track":"Tops"}}  the group goes, and its tracks stay
The groups now: {"; ".join(groups) or "none"}."""

    def edits(self, raw: Edit, project: Project, song: Row) -> list[Edit]:
        if raw.get("bars"):
            raise ProjectError(f'"{raw["do"]}" is for the whole song and has no "bars". Write "cut" for some bars')
        make = {"rename": _renamed, "delete": _deleted, "group": _grouped, "ungroup": _ungrouped}[raw["do"]]
        return [make(raw, project, song)]

    def lines(self, edit: Edit, project: Project) -> list[str]:
        do, short = edit["do"], {"ensure_ascii": False, "separators": (",", ":")}
        if do == "rename":
            return [f"+names {json.dumps(edit['names'], **short)}"]  # type: ignore[arg-type]
        if do == "delete":
            return [f"-tracks {json.dumps(edit['tracks'], **short)}"]  # type: ignore[arg-type]
        if do == "ungroup":
            return [f"-group {edit['track']}"]
        new = [f"+group {edit['into']}"] if edit.get("new") else []
        return [*new, *(f"{name}.group={edit['into'] or 'none'}" for name in edit["tracks"])]

    def plain(self, edit: Edit) -> str:
        do, some = edit["do"], edit.get("tracks", [])
        if do == "rename":
            return "; ".join(f"{old} is called {new} now" for old, new in edit["names"].items())
        if do == "ungroup":
            return f"The group {edit['track']} is gone, and its tracks stay"
        if do == "group":
            who = chat_ears.listed(some)
            if edit["into"] is None:
                return f"{who} taken out of {'its' if len(some) == 1 else 'their'} group"
            return f"{who} put into {'a new group, ' if edit.get('new') else ''}{edit['into']}"
        goes = edit.get("goes") or some
        count = f"{len(goes)} {'empty ' if edit.get('empty') else ''}tracks and buses: " if len(goes) > 2 else ""
        return " ".join([f"Deleted {count}{chat_ears.listed(goes)}.", *edit.get("notes", [])]).removesuffix(".")

    def told(self, edit: Edit) -> Edit:
        return {k: v for k, v in edit.items() if k in ("do", "names", "tracks", "into") or (k, edit["do"]) == ("track", "ungroup")}  # fmt: skip

    def asks(self, edit: Edit, project: Project) -> str:
        """What is heard now, and wouldn't be without these tracks."""
        if edit["do"] != "delete":
            return ""
        goes, song = set(edit.get("goes") or edit["tracks"]), chat_words.state(project)
        rows = [t for t in song["tracks"] if t["name"] in goes and t["heard"]]
        own = [t for t in rows if t.get("plays")] or rows
        out = (
            [f"{chat_ears.some([t['name'] for t in own])} {'is' if len(own) == 1 else 'are'} heard now"] if own else []
        )
        if len(own) == 1:
            out[0] += f", in {_bars(own[0]['heard'])}"
        heard = {t["name"] for t in song["tracks"] if t["heard"]} - goes
        ids = {track["id"] for track in project.tracks if track["name"] in goes}
        ducked = [t["name"] for t in project.tracks if t["name"] in heard and _listens(t, ids)]
        if ducked:
            out.append(f"{chat_ears.some(ducked)} {'is' if len(ducked) == 1 else 'are'} ducked by what would go")
        if not out:
            return ""
        what = (
            chat_ears.some(edit["tracks"])
            if len(goes) == len(edit["tracks"])
            else f"{chat_ears.some(edit['tracks'])}, {len(goes)} tracks in all"
        )
        return f"{'. '.join(out)}. Should I delete {what}?"


def now_called(message: str, song: Row) -> str:
    """The message with the new names of tracks that it calls by their old ones. Only for an old name that says for itself that it is
    one ("Fills 4", "perc loop"), and that is no part of a name now. Not when names are given: there an old one may be meant."""
    if RENAMES.search(message):
        return message
    now = [t["name"].lower() for t in song["tracks"]]
    old = {
        t["was"].lower(): t["name"] for t in song["tracks"]
        if t.get("was") and re.search(r"\d|\w\W+\w", t["was"]) and not any(t["was"].lower() in name for name in now)
    }  # fmt: skip
    if not old:
        return message
    some = "|".join(re.escape(name) for name in sorted(old, key=len, reverse=True))
    return re.sub(rf"(?<!\w)(?:{some})(?!\w)", lambda found: old[found[0].lower()], message, flags=re.I)


NAMING = ("track", "of", "return", "into")  # the fields of an edit that hold the name of a track


def with_names_of_now(turns: Sequence[Row], song: Row) -> list[Row]:
    """Earlier messages and their edits, with the names that the tracks have now. The model goes on from them, and once it edited
    a track by a name that was gone (December 29, 2026)."""
    now = {t["name"] for t in song["tracks"]}
    was = {t["was"]: t["name"] for t in song["tracks"] if t.get("was") and t["was"] not in now}
    out = list[Row]()
    for at, turn in enumerate(turns):
        names = dict(was)
        for later in turns[at + 1 :]:
            for edit in later["edits"]:
                if edit["do"] == "rename":
                    names = {**edit["names"], **{old: edit["names"].get(new, new) for old, new in names.items()}}
        names = {old: new for old, new in names.items() if old not in now and new in now}
        if not names:
            out.append(turn)
            continue

        def renamed(edits: Sequence[Edit], names: dict[str, str] = names) -> list[Edit]:
            return [
                {k: names.get(v, v) if k in NAMING and isinstance(v, str) else v for k, v in edit.items()}
                if edit["do"] not in WHOLE
                else edit
                for edit in edits
            ]

        row = {**turn, "edits": renamed(turn["edits"])}
        if turn.get("message"):
            row["message"] = now_called(turn["message"], song)
        if turn.get("versions"):
            row["versions"] = [{**v, "edits": renamed(v["edits"])} for v in turn["versions"]]
        out.append(row)
    return out


def _names(raw: Edit, song: Row) -> list[str]:
    """The tracks that an edit names, by "track", a list or a rule."""
    some = raw.get("tracks")
    each = [{"do": raw["do"], "track": name} for name in some] if isinstance(some, list) else [{k: v for k, v in raw.items() if k in ("do", "track", "tracks")}]  # fmt: skip
    found = [one["track"] for part in each for one in chat_words.spread_out(part, song)]
    if not found:
        raise ProjectError('"tracks" names no track')
    return list(dict.fromkeys(found))


def _renamed(raw: Edit, project: Project, song: Row) -> Edit:
    names = {
        _names({"do": "rename", "track": old}, song)[0]: " ".join(new.split()) for old, new in raw["names"].items()
    }
    names = {old: new for old, new in names.items() if old != new}
    if not names:
        raise chat_words.Never("they are called so already")
    return {"do": "rename", "track": next(iter(names)), "names": names}


def _deleted(raw: Edit, project: Project, song: Row) -> Edit:
    empty = raw.get("empty") is True and not raw.get("tracks") and not raw.get("track")
    if empty:
        try:
            _data, (kept,) = in_rust.edited(project.dir, project.data, ["-empty"])
        except ProjectError as why:
            raise chat_words.Never("no track, bus or group is empty" if "is empty" in f"{why}" else f"{why}") from None
        names = json.loads(kept.removeprefix("-tracks "))
    else:
        names = _names(raw, song)
    goes = _with_all_in_them(project, names)
    if any(t["name"] in goes and t["kind"] == "main" for t in project.tracks):
        raise chat_words.Never("the master can't be deleted")
    return {"do": "delete", "track": names[0], "tracks": names, "goes": goes, "notes": _lost(project, song, goes),
            **({"empty": True} if empty else {})}  # fmt: skip


def _grouped(raw: Edit, project: Project, song: Row) -> Edit:
    names, into = _names(raw, song), raw["into"]
    if into is None:
        return {"do": "group", "track": names[0], "tracks": names, "into": None}
    into = " ".join(str(into).split())
    row = next((t for t in song["tracks"] if t["name"].lower() == into.lower()), None)
    if row is not None and row["kind"] != "group":
        raise ProjectError(f"{row['name']} is a track and no group. A new group needs a name that no track has")
    into = row["name"] if row else into
    names = [name for name in names if name != into]
    return {"do": "group", "track": names[0], "tracks": names, "into": into, **({} if row else {"new": True})}


def _ungrouped(raw: Edit, project: Project, song: Row) -> Edit:
    return {"do": "ungroup", "track": _names(raw, song)[0]}


def _with_all_in_them(project: Project, names: Sequence[str]) -> list[str]:
    ids = {t["id"] for t in project.tracks if t["name"] in names}
    for _level in project.tracks:
        ids |= {t["id"] for t in project.tracks if t["group"] in ids}
    return [t["name"] for t in project.tracks if t["id"] in ids]


def _lost(project: Project, song: Row, goes: Sequence[str]) -> list[str]:
    """What a person has to know of what goes: clips that are only muted, and plug-ins that no other track has."""
    out, gone = list[str](), [t for t in song["tracks"] if t["name"] in goes]
    quiet = [t["name"] for t in gone if t.get("plays") and not t["heard"]]
    if quiet:
        out.append(
            f"{chat_ears.some(quiet)} had clips, and nobody heard them: {'it was' if len(quiet) == 1 else 'they were'} off."
        )
    left = {name for t in song["tracks"] if t["name"] not in goes for name in t["plugs"]}
    only = [f"{name} ({t['name']})" for t in gone for name in dict.fromkeys(t["plugs"]) if name not in left]
    if only:
        out.append(f"Plug-ins that no other track has: {chat_ears.listed(only)}.")
    return out


def _listens(track: Track, ids: set[int]) -> bool:
    return any(d["on"] and "key" in d and d["key"]["track"] in ids for d in track["devices"])


def _bars(spans: Sequence[Sequence[int]]) -> str:
    some = [f"{a}" if a == b else f"{a} to {b}" for a, b in spans[:3]]
    return f"bar{'s' * (len(some) > 1 or 'to' in some[0])} {chat_ears.listed(some)}{' and more' * (len(spans) > 3)}"


KIND = Tracks()
