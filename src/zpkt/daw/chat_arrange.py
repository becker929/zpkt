"""A part of the song over many bars at once: "repeat the kick of bars 69 to 76 through the whole song".

A kind of edit of `zpkt daw chat` (zpkt.daw.chat_kinds). A plain copy goes to one place. This one goes on until a bar, and it can
go onto another track: "let Kick 2 play what Kick plays". It tells the model nothing that a plain edit doesn't.

    {"do": "repeat", "track": "Kick", "bars": [69, 76], "into": [1, 128]}
    {"do": "repeat", "track": "Kick", "onto": "Kick 2", "bars": [1, 128], "into": [1, 128]}

As an edit that is whole, `track` is the one that is changed, `of` another one that it comes from, and `goal` the first bar
that sounds new.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from zpkt.daw import chat_checks, chat_words
from zpkt.daw.chat_kinds import Edit, Kind
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.words import BAR

Row = dict[str, Any]
LONGER = 512  # bars that a song may grow by at once
ON_AND_ON = (
    r"until|till|throughout|all the way|again and again|on and on|(?:to|through) the (?:very )?end"
    r"|(?:over|across|for|through|in) (?:the|my) (?:whole|entire|rest|full)|as long as"
)
SPAN = r"(?:over|across|into|through|in|to|on|for|from|at)\s+bars?\s+\d+\s*(?:-|–|to|through)\s*\d+"
ASKS = re.compile(
    rf"\b(?:repeat|loop|copy|duplicate|paste|extend|spread|continue|lay)\b[^.;!?]*?(?:\b(?:{ON_AND_ON}|everywhere|\d+ (?:more )?times)\b|{SPAN}[^.;!?]*{SPAN})"
    rf"|\b(?:play|plays|put|keep|bring|use|let|have|want|run|carry|need)\b[^.;,!?]*\b(?:{ON_AND_ON})\b"
    r"|\bplays? (?:what|the same|exactly what)\b|\bsame (?:pattern|notes|part|hits|rhythm|clips) as\b|\breplace\b[^.;!?]*\b(?:with|by)\b"
    r"|\b(?:instead|in place) of\b|\bswap\b[^.;!?]*\b(?:for|with)\b", re.I,
)  # fmt: skip


class Arrange(Kind):
    name = "arrange"
    does = frozenset({"repeat"})

    def wanted(self, message: str, song: Row, before: Sequence[Row]) -> bool:
        return bool(ASKS.search(chat_checks.without_names(chat_checks.song_of(song), message, main=False)))

    def forms(self, message: str, project: Project, song: Row) -> str:
        return f"""{{"do":"repeat","track":T,"bars":[17,24],"into":[25,96]}}  what T plays in "bars", again and again from the first to the last bar of "into". \
What was there makes room.
{{"do":"repeat","track":T,"onto":U,"bars":[1,64],"into":[1,64]}}  the notes or the audio of T on the track U, which has to be of the same kind
"tracks" may be there in place of "track". "tracks":{{}} is every track, so a whole part of the song is repeated. The song ends with bar {song["bars"]}, \
and gets longer when "into" goes on."""

    def edits(self, raw: Edit, project: Project, song: Row) -> list[Edit]:
        first, last = _span(raw["bars"], song["bars"], "bars")
        begin, end = _span(raw["into"], song["bars"] + LONGER, "into")
        by_rule, onto, out = "tracks" in raw, raw.get("onto"), list[Edit]()
        kinds = {t["name"]: t["kind"] for t in song["tracks"]}
        for one in chat_words.spread_out({k: v for k, v in raw.items() if k in ("do", "track", "tracks")}, song):
            goal = chat_words.spread_out({"do": "repeat", "track": onto}, song)[0]["track"] if onto else one["track"]
            if kinds[one["track"]] not in ("audio", "midi") or kinds[goal] != kinds[one["track"]]:
                what = f"{one['track']} is a {kinds[one['track']]} track"
                raise chat_words.Never(
                    f"{what}, and {goal} a {kinds[goal]} track" if onto else f"{what}: it has no clips"
                )
            empty = not _plays(project, one["track"], first, last)
            if empty and (not by_rule or not _plays(project, goal, begin, end)):
                if by_rule:
                    continue
                raise chat_words.Never(f"{one['track']} plays nothing in bars {first} to {last}")
            new = last + 1 if goal == one["track"] and begin == first else begin
            if new > end:
                raise ProjectError('"into" is where it already plays')
            out.append({"do": "repeat", "track": goal, **({"of": one["track"]} if onto else {}), "bars": [first, last], "into": [begin, end], "goal": new})  # fmt: skip
        if not out:
            raise chat_words.Never(f"nothing plays in bars {first} to {last}")
        return out

    def lines(self, edit: Edit, project: Project) -> list[str]:
        (first, last), (begin, end) = edit["bars"], edit["into"]
        onto = f" on {edit['track']}" if "of" in edit else ""
        return [
            f"{edit.get('of', edit['track'])}: copy {(first - 1) * BAR:g} {last * BAR:g} to {(begin - 1) * BAR:g} until {end * BAR:g}{onto}"
        ]

    def plain(self, edit: Edit) -> str:
        source, goal = _said(edit["bars"]), _said(edit["into"])
        if "of" in edit:
            same = f"plays what {edit['of']} plays"
            return (
                f"{edit['track']} {same}, {goal}"
                if edit["bars"] == edit["into"]
                else f"{edit['track']} {same} in {source}, over {goal}"
            )
        return f"{edit['track']}: {source} repeated over {goal}"

    def doubt(self, message: str, raw: Edit, edit: Edit, project: Project) -> str:
        """The bars that it goes over, where the message has bars of its own."""
        said = {int(n) for n in re.findall(r"\d+", message)}
        if len(said) < 2:
            return ""
        (first, last), (begin, end) = edit["bars"], edit["into"]
        song = -int(-project.end_beat() // BAR)
        ends = {song, last}
        if (begin in said or begin in (1, first, last + 1, song + 1)) and (
            end in said or end in ends or end + 1 in said
        ):
            return ""
        return f"you didn't say {_said(edit['into'])}"


def _span(bars: Any, most: int, name: str) -> tuple[int, int]:
    first, last = bars if isinstance(bars, list) and len(bars) == 2 else (0, 0)
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= most:
        raise ProjectError(f'"{name}" goes from a first to a last bar, up to {most}')
    return first, last


def _plays(project: Project, name: str, first: int, last: int) -> bool:
    track = next(t for t in project.tracks if t["name"] == name)
    begin, end = (first - 1) * BAR, last * BAR
    return any(c["start"] < end and c["end"] > begin and not c.get("off") for c in track["clips"])


def _said(bars: Sequence[int]) -> str:
    return f"bar {bars[0]}" if bars[0] == bars[1] else f"bars {bars[0]} to {bars[1]}"


KIND = Arrange()
