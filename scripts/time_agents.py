"""How long an agent takes from a message to the right edit in zpkt daw, for some models that are asked by API.

    .venv/bin/python -m scripts.time_agents plan                    # what it would ask, and what that costs. Asks nobody
    .venv/bin/python -m scripts.time_agents run --size small --most 1 --total 10
    .venv/bin/python -m scripts.time_agents run --size full --most 5 --total 10     # and vague, hard, ladder, climb, hosts
    .venv/bin/python -m scripts.time_agents table FILE              # the tables of a run once more. `plans`: the vague ones
    .venv/bin/python -m scripts.time_agents sheet FILE              # the plans for vague messages, on the page /daw/sheet

An edit is heard in under a second, so the agent is most of the wait. This measures that wait, and where it goes. **It costs
money.** `--most` is the hard stop of this run in dollars, and `--total` that of all runs together. A request that could go over
either is not sent (scripts/agent_doors.py).

**Everything it sends is invented**: the songs, the messages, the rules (scripts/data/agent_asks.json, planner_asks.json). It
reads no song, no log and no transcript of a person's. zpkt daw itself stays as it is, and nothing is rendered.

**The loop is our own, and small.** The model gets short rules, the song's tracks and sections, and the message. It has one
tool, `edit_song`, which takes all edits in one call. Each edit is made as soon as it has arrived, while the rest is still being
written. The model is asked again only when an edit could not be made. What it writes is only ever read as an edit of zpkt daw,
and nothing of it is run. These are other ways, each beside the first:

    lines    no tool: the model writes one edit on each line
    reads    the song is not in the prompt, so the model has to ask for it first
    cold     nothing of the prompt is in the maker's cache
    picks    as lines, and an edit may say which tracks it is for: "every clap that plays in the drop"
    split    as lines, but each sentence is a request of its own, and all of them leave at once
    splitr   split and picks together
    pair     a quick model answers, and may hand a vague message to a smarter one

**Right or wrong is checked on the song**, by code (scripts/agent_asks.py): the right tracks, places and values, and no more. A vague
message has no one right answer. There it is checked that every edit can be made, that none is too big, and that they go in a
direction that makes sense. Which plan is good only a person can say, on the blind sheet.

The times start when the request leaves, on a connection that is open already. How long opening one takes is told by itself.
Models are asked in turns, in a shuffled order, so that a slow minute hits all of them. The first request of each model for a
song isn't counted, because it fills the cache.
"""

from __future__ import annotations

import argparse
import copy
import json
import queue
import random
import re
import shutil
import statistics
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

from scripts.agent_asks import after, fits, is_part, ladder, many, riddles, spread_out
from scripts.agent_doors import DOORS, Asked, Enough, Line, Price, Purse, Refused, StandIn, key_of, tokens_in

from zpkt.daw import edits as daw_edits
from zpkt.daw import orders, runs, say, sheet
from zpkt.daw.model import VERSION, Project, ProjectError

DATA = Path(__file__).parent / "data"
Row = dict[str, Any]
Edit = dict[str, Any]
ROUNDS = 3  # times a model is asked for one message, at most
BIG = 6.0  # dB: more than this for a vague message is too much
SHOWN = 6  # messages on the blind sheet at a time


# ---- who is asked --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Agent:
    name: str
    door: str
    model: str
    think: Row
    price: Price
    hosts: tuple[str, ...] = ("",)  # who can run it, the likeliest quickest one first
    guess: tuple[int, int] = (150, 300)  # tokens it writes for a clear message and for a vague one, thoughts too
    marks: bool = False
    best: str = ""  # the host that runs it whenever it answers, so that a run tells about the model and not about hosts


# Prices and hosts as openrouter.ai listed them on December 28, 2026. What a request did cost is what the router says.
HAIKU = Price(0.10, 0.50, 0.01, 0.125)
SONNET = Price(2.0, 10.0, 0.10, 2.50)
HELIUM = Price(1.50, 7.50, 0.075)
FLASH = Price(0.90, 3.65, 0.085)  # the dearest of its hosts here
CLAUDES = ("anthropic", "azure/global", "google-vertex/global")
FLASHES = (
    "morph/fast", "inferact-vllm/fast", "particle-ai/us/fast", "baseten/fast", "together/us", "together/spot", "wafer/us",
    "wafer/mxfp4", "fireworks/ultrafast", "modal/fast",
)  # fmt: skip
OFF: Row = {"enabled": False}
AGENTS = (
    Agent("Haiku, no thinking", "openrouter", "anthropic/claude-haiku-5.5", OFF, HAIKU, CLAUDES, marks=True),
    Agent("Haiku, low", "openrouter", "anthropic/claude-haiku-5.5", {"effort": "low"}, HAIKU, CLAUDES, (400, 800), True),
    Agent("Helium, minimal", "openrouter", "google/gemini-helium", {"effort": "minimal"}, HELIUM,
          ("google-ai-studio", "google-vertex/global")),
    Agent("Helium, low", "openrouter", "google/gemini-helium", {"effort": "low"}, HELIUM,
          ("google-ai-studio", "google-vertex/global"), (400, 800)),
    Agent("Helium, minimal, at Google", "google", "gemini-helium", {"thinkingLevel": "minimal"}, HELIUM),
    Agent("DeepSeek Flash, no thinking", "openrouter", "deepseek/deepseek-v4.1-flash-1214", OFF, FLASH, FLASHES, best="morph/fast"),
    Agent("DeepSeek Flash, low", "openrouter", "deepseek/deepseek-v4.1-flash-1214", {"effort": "low"}, FLASH, FLASHES,
          (500, 1000), best="morph/fast"),
    Agent("DeepSeek Flash, high", "openrouter", "deepseek/deepseek-v4.1-flash-1214", {"effort": "high"}, FLASH, FLASHES,
          (1000, 2000), best="morph/fast"),
    Agent("Sonnet, low", "openrouter", "anthropic/claude-sonnet-5.6", {"effort": "low"}, SONNET, CLAUDES, (300, 700), True),
)  # fmt: skip
WAYS = ("tool", "lines", "reads", "cold", "pair", "host", "again", "picks", "split", "splitr")
BESIDE = (
    "Haiku, no thinking",
    "Helium, minimal",
    "DeepSeek Flash, no thinking",
    "Sonnet, low",
)  # who shows the other ways
APART = ("split", "splitr")
KINDS_OF_ASK = (
    "clear",
    "several",
    "many",
    "loose",
    "hard",
    "whole",
    "whole, new",
    "follow",
    "follow, shown",
    "none",
    "vague",
)
STEPS = (
    (1, 50),
    (3, 50),
    (5, 50),
    (8, 50),
    (12, 50),
    (20, 50),
    (5, 12),
    (5, 150),
    (5, 400),
)  # edits asked for, tracks in the song
EDGE = ((30, 150), (40, 150), (60, 150), (80, 150), (5, 800), (5, 1600))  # where a second might not be enough
NEW_RULES = ((1, 30), (2, 50), (4, 60), (5, 120), (6, 200))  # the same, with rules in other words
HARDER = ((1, 30), (2, 50), (4, 60), (5, 120))  # the same, with what a rule for picking tracks can't say in one go
RULES_OF = ((1, 30), (2, 30), (3, 50), (4, 50), (5, 60), (5, 120), (6, 200))  # rules in a message, tracks in the song
SIZES: dict[str, Row] = {
    # how often each clear message is asked, how many of each kind, how many for a look at the hosts, and the other ways.
    # `ladder`: messages for each of the STEPS, `riddles`: for each of RULES_OF. `again`: how often the smart agent gets those
    # that the quick one's best try got wrong. `pair`: also ask a quick agent that may hand the message to a smarter one
    "small": {"turns": 1, "clear": 5, "several": 5, "look": 2},
    "full": {"turns": 3, "clear": 10, "several": 10, "look": 3, "ways": 10},
    "vague": {"turns": 1, "vague": 10},
    "hard": {"turns": 2, "clear": 4, "several": 4, "many": 9, "loose": 9, "hard": 99, "none": 99, "vague": 10, "look": 2, "pair": 1},
    "lines": {"turns": 2, "clear": 3, "several": 4, "many": 9, "loose": 9, "hard": 99, "none": 99, "look": 2, "pair": 1, "beside": ("lines", "picks")},
    "ladder": {"turns": 1, "clear": 3, "ladder": 6, "look": 2},
    "edge": {"turns": 1, "clear": 3, "edge": 5, "look": 2, "beside": ("lines",)},
    "rules": {"turns": 1, "clear": 3, "loose": 9, "hard": 99, "riddles": 8, "look": 2, "again": 2, "beside": ("lines", "picks"), "no_tool": 1},
    "climb": {"turns": 1, "clear": 3, "riddles": 8, "look": 2, "again": 2, "beside": ("lines", "picks")},
    "talk": {"turns": 2, "clear": 3, "whole": 99, "follow": 99, "beside": ("lines", "picks"), "no_tool": 1},
    "daily": {"turns": 2, "clear": 3, "several": 4, "many": 9, "loose": 9, "hard": 99, "none": 99, "vague": 10, "beside": ("lines", "picks"),
              "no_tool": 1},
    "split": {"turns": 1, "clear": 3, "many": 9, "loose": 9, "hard": 99, "riddles": 8, "edge": 5, "beside": ("picks", "split", "splitr"), "no_tool": 1},
    "fresh": {"turns": 1, "clear": 3, "loose": 9, "hard": 99, "whole": 99, "riddles": 8, "fresh": 8, "beside": ("picks", "splitr"), "no_tool": 1},
    "again": {"turns": 1, "clear": 3, "whole": 99, "whole, new": 99, "hard": 99, "riddles": 3, "fresh": 8, "from": 8, "beside": ("picks", "splitr"), "no_tool": 1},
    "own": {"turns": 2, "clear": 3, "whole, new": 99, "beside": ("lines", "picks"), "no_tool": 1},
    "harder": {"turns": 1, "clear": 3, "harder": 8, "look": 1, "beside": ("picks", "splitr"), "no_tool": 1},
    "harder, once": {"turns": 1, "clear": 3, "harder": 8, "look": 1, "beside": ("picks",), "no_tool": 1},
    "unseen": {"turns": 1, "clear": 3, "fresh": 8, "beside": ("picks",), "no_tool": 1},
    "hosts": {"turns": 1, "clear": 2, "several": 6, "many": 6, "loose": 4, "hard": 9, "none": 3, "hosts": 10},
}  # fmt: skip
QUICK, SMART = "DeepSeek Flash, no thinking", "Sonnet, low"  # the pair
SOON = 1.0  # seconds: with a second to render, an edit is heard within a bar at 120 BPM


# ---- what a model reads ----------------------------------------------------------------------------------------------------

FORMS = """The edits, each a JSON object ("by" is a change in dB, "to" a new value in dB; "bars" is [first, last], both included):
{"do":"level","track":T,"by":-2,"bars":[33,64]}  the fader. Or "to"
{"do":"pan","track":T,"side":"left","far":30}  far in %. side: left, right, center
{"do":"send","track":T,"return":R,"by":3}  more or less of an effect. Or "to"
{"do":"send_off","track":T,"return":R}
{"do":"eq","track":T,"band":"hp","hz":150}  band: hp, lp (no db); bell, ls, hs (low and high shelf) with "db"
{"do":"mute","track":T,"bars":[31,32]}  also "unmute"
{"do":"cut","track":T,"bars":[31,32]}  takes the clips out
{"do":"fade_in","track":T,"bars":[25,32]}  also "fade_out"
{"do":"fade","track":T,"from":-20,"to":-6,"bars":[25,32]}
{"do":"copy","track":T,"bars":[1,8],"goal":17}  goal: the bar it goes to. Also "move"
Leave "bars" out when an edit is for the whole song. eq is always for the whole song."""
RULES = """You edit a song for the person who makes it. {how}
Use the song's own names for tracks and returns. When the message names a section, use that section's bars.
If the message says what to change, make exactly those edits, in its order, with its numbers, and no others.
If it is vague, choose 1 to 5 small edits that do what the person wants, the most important first. Small is 1 to 4 dB.
If it is a question, or these edits can't do it, make no edit and answer in one short sentence.{more}

{forms}"""
CALLS = "Call edit_song once, with every edit in it. Write no words beside the call."
READS = (
    "The song is not shown here: call read_song first. Then call edit_song once, with every edit in it. Write no words."
)
HANDS = """
If the message is vague, so that you would have to choose what to change or by how much, call hand_over instead. Someone with
better ears takes it from there. A message that says what to change, even in loose words, is yours."""
TALK = """
Edits that you have made stay made. To take one back or to correct it, send the edit that gets from the song as it is now to
what the person wants. "by" counts from now."""
LINES = """Answer with the edits alone, one JSON object on each line. Write nothing else, except your one sentence when
there is no edit to make."""
PARTS = """
When a message ends with "YOUR PART:", others do the other parts of it at this moment. Make only the edits of your part. Read the
whole message first: when another part corrects yours or takes it back, make what is right in the end, or nothing."""
NAMES = ("do", "track", "return", "by", "to", "from", "side", "far", "hz", "db", "band", "goal", "bars")
PICKS = """
A track that the message names goes by "track". For a group ("all hats", "whatever is loud") write "tracks" in place of it. The program
finds the tracks, so never list them yourself. "tracks" holds one or more of these, and a track has to fit them all:
"role":"clap"  "not_role":["kick","bass"]  (either takes one or a list)  "plays_in":[33,64]  "silent_in":[1,16]  "sends_to":"Reverb"  "not_sent_to":"Reverb"
"louder_than":-9.5  "quieter_than":"Sub"  (dB, or a track)  "left_over":30  "right_over":30  (more % to that side than this)
"but_not":["Kick","Sub"]  (names)  "leave_out":"quietest"  "only":"2 quietest"  (or loudest, of those that fit the rest)
Examples: {"do":"mute","tracks":{"role":"hats","plays_in":[33,64],"leave_out":"loudest"},"bars":[33,64]}
{"do":"pan","tracks":{"left_over":0,"silent_in":[1,16],"not_role":"vocal"},"side":"left","far":10}
"to" may be {"halfway":["Kick","Sub"]} or {"same_as":"Kick"}. pan may have "far_by":10, for further out on its own side, and no "side"."""
KINDS = {
    "level",
    "pan",
    "send",
    "send_off",
    "eq",
    "mute",
    "unmute",
    "cut",
    "fade",
    "fade_in",
    "fade_out",
    "copy",
    "move",
}


def tools(way: str) -> list[Row]:
    text, number = {"type": "string"}, {"type": "number"}
    one = {
        "do": {**text, "enum": sorted(KINDS)}, "track": text, "return": text, "by": number, "to": number, "from": number,
        "side": {**text, "enum": ["left", "right", "center"]}, "far": number, "hz": number, "db": number,
        "band": {**text, "enum": list(orders.BANDS)}, "goal": {"type": "integer"},
        "bars": {"type": "array", "items": {"type": "integer"}},
    }  # fmt: skip
    many = {"type": "array", "items": {"type": "object", "properties": one, "required": ["do", "track"]}}
    edit = {"name": "edit_song", "description": "Makes these edits in the song, in this order.",
            "parameters": {"type": "object", "properties": {"edits": many}, "required": ["edits"]}}  # fmt: skip
    read = {"name": "read_song", "description": "Gives the song's sections, tracks and returns.",
            "parameters": {"type": "object", "properties": {}}}  # fmt: skip
    hand = {"name": "hand_over", "description": "Gives a vague message to someone with better ears.",
            "parameters": {"type": "object", "properties": {}}}  # fmt: skip
    return {"lines": [], "picks": [], "split": [], "splitr": [], "reads": [read, edit], "pair": [edit, hand]}.get(
        way, [edit]
    )


def told(mix: Row) -> str:
    """The song in one line a track, so that no request is needed to look at it."""
    names = [t["name"] for t in mix["tracks"] if t["kind"] == "return"]
    out = [f"SONG: {mix['tempo']:g} BPM, {mix['bars']} bars",
           "SECTIONS: " + ", ".join(f"{name} {a}-{b}" for name, (a, b) in mix["sections"].items()),
           f"RETURNS: {', '.join(names)}. The master is Main.", "TRACKS:"]  # fmt: skip
    for t in mix["tracks"]:
        if t["kind"] in ("return", "main"):
            continue
        side = f", pan {abs(t['pan']) * 100:.0f}% {'left' if t['pan'] < 0 else 'right'}" if t["pan"] else ""
        sent = "".join(f", {name} {db:g}" for name, db in zip(names, t["sends"], strict=False) if db > -60)
        bars = " ".join(f"{a}-{b}" for a, b in t["plays"])
        out.append(f"{t['name']} ({t['role']}): {t['db']:g} dB{side}{sent}, bars {bars}")
    return "\n".join(out)


def turns_of(ask: Row, mix: Row) -> list[tuple[str, str]]:
    """The messages before this one with their edits, and then this one. The song above them is the one that they began with, so
    that it can stay in the cache. For "follow, shown" the tracks that were changed are told again, as they are now."""
    out = list[tuple[str, str]]()
    for row in ask.get("before", []):
        out += [("user", row["ask"]), ("assistant", "\n".join(json.dumps(edit) for edit in row["made"]))]
    now = ""
    if ask["kind"].endswith("shown"):
        changed = {edit["track"] for row in ask["before"] for edit in row["made"]}
        tracks = [t for t in after(mix, ask["before"])["tracks"] if t["name"] in changed or t["kind"] == "return"]
        now = "NOW:\n" + "\n".join(told({**mix, "tracks": tracks}).split("\n")[4:]) + "\n\n"
    return [*out, ("user", now + ask["ask"])]


def request(agent: Agent, way: str, mix: Row, ask: Row, host: str) -> Asked:
    how = {"lines": LINES, "picks": LINES, "split": LINES, "splitr": LINES, "reads": READS}.get(way, CALLS)
    rules = RULES.format(
        how=how,
        forms=FORMS + (PICKS if way in ("picks", "splitr") else ""),
        more=TALK if "before" in ask else HANDS if way == "pair" else "",
    )
    if way == "cold":  # the cache goes by how a prompt begins
        rules = f"Request {random.getrandbits(64):016x}.\n{rules}"
    song = "" if way == "reads" else told(mix)
    return Asked(
        agent.model, rules, song, turns_of(ask, mix), agent.think, tools(way), host, agent.marks and way != "cold"
    )


# ---- what it says ----------------------------------------------------------------------------------------------------------


def both(pairs: list[tuple[str, Any]]) -> Row:
    """A rule that says "not_role" twice means both of them."""
    out = Row()
    for key, value in pairs:
        twice = key in out and key in ("role", "not_role", "but_not", "sends_to", "not_sent_to")
        out[key] = [*many(out[key]), *many(value)] if twice else value
    return out


class Objects:
    """Finds each edit in a text that is still coming, as soon as its last bracket is there."""

    def __init__(self) -> None:
        self._text, self._starts, self._in_words, self._after = "", list[int](), False, False

    def feed(self, more: str) -> list[Edit]:
        out, at = list[Edit](), len(self._text)
        self._text += more
        for n in range(at, len(self._text)):
            letter = self._text[n]
            if self._after:
                self._after = False
            elif self._in_words:
                self._after, self._in_words = letter == "\\", letter != '"'
            elif letter == '"':
                self._in_words = bool(self._starts)  # words around the JSON may hold a lone one
            elif letter == "{":
                self._starts.append(n)
            elif letter == "}" and self._starts:
                begin = self._starts.pop()
                try:
                    found = json.loads(self._text[begin : n + 1], object_pairs_hook=both)
                except ValueError:
                    continue
                if isinstance(found, dict) and "do" in found:
                    out.append(found)
        return out


class Desk:
    """The song that is being edited: a folder that only this test knows."""

    def __init__(self, mix: Row, folder: Path) -> None:
        self.mix, self.was = mix, orders.song_of(mix)
        self.was.dir = folder
        self.was.data["version"] = VERSION
        folder.mkdir(parents=True, exist_ok=True)
        self.now = Project(
            folder, copy.deepcopy(self.was.data)
        )  # each edit changes it in place, which takes a millisecond
        self.lines, self.made, self.not_made = list[str](), list[Edit](), list[str]()
        self.said = ""  # in words, when it made no edit
        self.mended = 0

    def mend(self, raw: Edit) -> Edit:
        """Some hosts of a model break the names of fields: "hz drum" for "hz", "goal:" for "goal". A name that only begins with
        that of a field is taken for it, when that field isn't there."""
        out = Edit()
        for key, value in raw.items():
            close = max((name for name in NAMES if key.startswith(name)), key=len, default=key)
            broken = key not in NAMES and close not in raw
            self.mended += broken
            out[close if broken else key] = value
        return out

    def edit(self, raw: Edit) -> bool:
        """Makes one edit and saves the song, or writes down why it can't."""
        try:
            if raw.get("do") not in KINDS:
                raise ProjectError(f"there is no edit {raw.get('do')!r}")
            must, may = orders.FIELDS[raw["do"]]  # some models fill every field in, those of other edits too
            raw = self.mend(raw)
            one = {k: v for k, v in raw.items() if k in {"do"} | must | may and v is not None and v not in ("", [])}
            if one["do"] == "pan" and isinstance(one.get("far"), int | float):
                one |= {"far": abs(one["far"]), "unit": "%"} if one["far"] else {"side": "center"}
            if one["do"] == "pan" and one.get("side") == "center":
                one = {k: v for k, v in one.items() if k not in ("far", "unit")}
            if one["do"] == "send":
                one["unit"] = "db"
            one = orders.checked(one, self.mix)
            lines = say.lines(self.now, [orders.step_of(one)])
        except (ProjectError, KeyError, ValueError, TypeError, IndexError) as why:
            self.not_made.append(f"{json.dumps(raw, ensure_ascii=False)[:200]}: {why}")
            return False
        try:
            for line in lines:
                daw_edits.change(self.now, line)
        except (ProjectError, KeyError, ValueError, TypeError, IndexError) as why:
            self.now = daw_edits.apply(self.was, self.lines)  # without what was done of this one
            self.not_made.append(f"{json.dumps(raw, ensure_ascii=False)[:200]}: {why}")
            return False
        self.now.save()
        self.lines += lines
        self.made.append(one)
        return True


# ---- right or wrong --------------------------------------------------------------------------------------------------------


def wanted(desk: Desk, ask: Row) -> list[list[str]]:
    out = list[list[str]]()
    for right in ([entry[0] if isinstance(entry, list) else entry for entry in ask["want"]], *ask.get("also", [])):
        other = Desk(desk.mix, desk.was.dir)
        if not all(other.edit(edit) for edit in right):
            raise SystemExit(f"{ask['id']}: the right answer can't be made: {other.not_made}")
        out.append(other.lines)
    return out


def ways_of(edit: Edit, mix: Row) -> list[str]:
    """Where an edit goes, in words: "Kick up", "Pad wetter"."""
    was: Row = next((t for t in mix["tracks"] if t["name"] == edit["track"]), {"db": 0.0, "sends": []})
    do, by = edit["do"], 0.0
    if do == "level":
        by = edit["by"] if "by" in edit else edit["to"] - was["db"]
        return [f"{edit['track']} {'up' if by > 0 else 'down'}"]
    if do == "send":
        names = [t["name"] for t in mix["tracks"] if t["kind"] == "return"]
        by = edit["by"] if "by" in edit else edit["to"] - was["sends"][names.index(edit["return"])]
        return [f"{edit['track']} {'wetter' if by > 0 else 'drier'}"]
    if do == "eq":
        up = edit.get("db", -1.0) > 0
        return [f"{edit['track']} {'brighter' if up and edit['hz'] >= 1000 else 'fuller' if up else 'thinner'}"]
    if do in ("mute", "cut", "fade_out"):
        return [f"{edit['track']} down"]
    if do == "fade":
        return [f"{edit['track']} {'up' if edit['to'] > edit.get('from', was['db']) else 'down'}"]
    return [f"{edit['track']} {'drier' if do == 'send_off' else do}"]


def of_vague(desk: Desk, ask: Row) -> str:
    """ "sensible", or what is wrong with it. Whether it is good only a person can hear."""
    if not desk.made:
        return "nothing"
    if desk.not_made:
        return "not possible"
    where, went = ask.get("bars"), [way for edit in desk.made for way in ways_of(edit, desk.mix)]
    for edit in desk.made:
        size = edit.get("by", 0.0)
        if edit["do"] == "level" and "to" in edit:
            size = edit["to"] - next(t["db"] for t in desk.mix["tracks"] if t["name"] == edit["track"])
        if abs(size) > (2 * BIG if edit["do"] == "send" else BIG):
            return "too much"
        held = edit.get("bars")
        if where and edit["do"] != "eq" and not (held and where[0] <= held[0] and held[1] <= where[1]):
            return "wrong place"
    if any(way in ask["bad"] for way in went):
        return "wrong way"
    return "sensible" if "any" in ask["good"] or any(way in ask["good"] for way in went) else "beside it"


def verdict(desk: Desk, ask: Row) -> str:
    if ask["kind"] == "vague":
        return of_vague(desk, ask)
    if ask["kind"] == "none":
        said = desk.said.strip()
        return "WRONG" if desk.made else "right" if said and re.search(ask.get("says", ""), said) else "nothing"
    if not desk.made:
        return "nothing"
    others = [{**ask, "want": want} for want in ask.get("also", [])]
    if any(fits(desk.made, one, desk.mix) for one in (ask, *others)) or any(
        orders.same(desk.was, desk.lines, lines) for lines in wanted(desk, ask)
    ):
        return "right"
    return "WRONG" if any(not is_part(edit, ask, desk.mix) for edit in desk.made) else "missing"


# ---- one message, from the request to the edits ------------------------------------------------------------------------------


@dataclass
class Took:
    """Seconds from the moment the first request left."""

    first: float | None = None  # anything came at all, a thought too
    answer: float | None = None  # the first letter of an edit
    edit: float | None = None  # the first edit is made
    right: float | None = None  # the first right one is made
    made: float | None = None  # the last one is
    end: float = 0.0  # the model has nothing more to say
    handed: float | None = None  # the quick agent gave it to the smart one
    ours: float = 0.0  # of all that: reading, making and saving the edits
    rounds: int = 0


@dataclass
class Told:
    read: int = 0
    again: int = 0
    kept: int = 0
    written: int = 0
    thought: int = 0
    cost: float = 0.0
    by: str = ""


@dataclass
class Bench:
    """What a run holds: open lines, what may be spent, and who runs each model."""

    lines: dict[str, Line]
    purse: Purse
    host: dict[str, str] = field(default_factory=dict)  # model -> who runs it
    folder: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="zpkt-agents-")))
    n: int = 0
    beside: list[Line] = field(default_factory=list)  # more connections, for the parts of a message

    def desk(self, mix: Row) -> Desk:
        self.n += 1
        return Desk(mix, self.folder / str(self.n))


def worst(agent: Agent, asked: Asked) -> float:
    """The most that a request can cost: nothing is in the cache, and it writes until it is stopped."""
    held = json.dumps(asked.tools) + asked.rules + asked.song + "".join(said for _who, said in asked.turns)
    return (tokens_in(held) * max(agent.price.read, agent.price.keep) + asked.most_tokens * agent.price.write) / 1e6


def cost(agent: Agent, counts: Row) -> float:
    if counts["cost"] is not None:
        return float(counts["cost"])
    p, fresh = agent.price, counts["read"] - counts["again"] - counts["kept"]
    return float(fresh * p.read + counts["again"] * p.again + counts["kept"] * (p.keep or p.read) + counts["written"] * p.write) / 1e6  # fmt: skip


def parts_of(ask: str, most: int = 8) -> list[str]:
    """The sentences of a message, or what semicolons part. When there are too many, neighbours stay together."""
    some, n = [part for part in re.split(r"(?<=[.!?])\s+|;\s+", ask) if part], 0
    n = len(some)
    return some if n <= most else ["; ".join(some[n * i // most : n * (i + 1) // most]) for i in range(most)]


def apart(bench: Bench, agent: Agent, way: str, ask: Row, mix: Row) -> Row:
    """Asks for every part of a message at once, each on a connection of its own. There is no second round: an edit that can't be
    made is left out."""
    took, used, base = Took(rounds=1), Told(), bench.lines[agent.door]
    first = bench.host.get(agent.model, agent.hosts[0])
    hosts = [first, *(host for host in agent.hosts if host != first)]
    whole = request(agent, way, mix, ask, first)
    mix = after(mix, ask.get("before", []))
    desk, parts = bench.desk(mix), parts_of(ask["ask"])
    said = [ask["ask"]] if len(parts) == 1 else [f"{ask['ask']}\n\nYOUR PART: {part}" for part in parts]
    each_asked = [replace(whole, turns=[*whole.turns[:-1], ("user", text)]) for text in said]
    while len(bench.beside) < len(parts):
        bench.beside.append(base.another())
    for line in bench.beside[: len(parts)]:
        line.warm()
    most = [worst(agent, asked) for asked in each_asked]
    bench.purse.ahead(sum(most))
    came: queue.Queue[tuple[int, Any]] = queue.Queue()

    def ask_for(n: int, asked: Asked) -> None:
        for host in hosts:
            try:
                for piece in bench.beside[n].ask(replace(asked, host=host), lambda _at: None):
                    came.put((n, piece))
                return came.put((n, None))
            except Refused as why:
                came.put((n, why))
                if why.status not in (429, 503):
                    return came.put((n, None))
            except Exception as why:  # else the others would wait for it forever
                came.put((n, Refused(f"{type(why).__name__}: {why}")))
                return came.put((n, None))
        return came.put((n, None))

    began, found, heard = time.perf_counter(), dict[tuple[int, int], Objects](), [""] * len(parts)
    threads = [threading.Thread(target=ask_for, args=(n, asked), daemon=True) for n, asked in enumerate(each_asked)]
    for thread in threads:
        thread.start()
    left, dollars, failed, moved, made_at = len(parts), [0.0] * len(parts), "", 0, list[float]()
    answered = [False] * len(parts)
    while left:
        n, piece = came.get()
        if piece is None:
            left -= 1
            failed = failed if answered[n] else failed or "a part got no answer"
            continue
        if isinstance(piece, Refused):
            moved += piece.status in (429, 503)
            dollars[n] += 0.0 if piece.status else most[n]
            failed = failed if piece.status in (429, 503) else str(piece)
            continue
        since = piece.at - began
        if piece.kind == "end":
            answered[n] = True
            dollars[n] += cost(agent, piece.counts)
            for name in ("read", "again", "kept", "written", "thought"):
                setattr(used, name, getattr(used, name) + piece.counts[name])
            used.by = piece.counts["by"] or used.by
            continue
        took.first = since if took.first is None else took.first
        if piece.kind == "thought":
            continue
        heard[n] += piece.text
        if took.answer is None and "{" in piece.text:
            took.answer = since
        for edit in found.setdefault((n, piece.which), Objects()).feed(piece.text):
            before = time.perf_counter()
            for one_edit in meant(edit, way, mix, desk):
                if desk.edit(one_edit):
                    made_at.append(time.perf_counter() - began)
            took.ours += time.perf_counter() - before
    took.end = time.perf_counter() - began
    used.cost = bench.purse.paid(sum(dollars))
    return told_of(
        desk, ask, mix, took, used, made_at, agent.name, way, first, failed, moved, [text[:2000] for text in heard]
    )


def meant(edit: Edit, way: str, mix: Row, desk: Desk) -> list[Edit]:
    """What an edit asks for: itself, or one for each track that fits its rule."""
    if way not in ("picks", "splitr"):
        return [edit]
    try:
        return spread_out(edit, mix)
    except (ValueError, KeyError, TypeError, StopIteration) as why:
        desk.not_made.append(f"{json.dumps(edit, ensure_ascii=False)[:200]}: {why}")
        return []


def told_of(desk: Desk, ask: Row, mix: Row, took: Took, used: Told, made_at: Sequence[float], who: str, way: str, host: str,
            failed: str, moved: int, heard: Sequence[str]) -> Row:  # fmt: skip
    """What came of one message, as it is written down."""
    if made_at:
        took.edit, took.made = made_at[0], made_at[-1]
    if ask["kind"] != "vague":  # checked now, so that it is no part of the wait
        took.right = next((at for at, edit in zip(made_at, desk.made, strict=True) if is_part(edit, ask, mix)), None)
    desk.said = "" if desk.made else heard[-1]
    result = "failed" if failed and not desk.made else verdict(desk, ask)
    if ask["kind"] == "none" and result == "right":  # its answer is all there is to wait for
        took.right = took.made = took.end
    return {"who": who, "way": way, "ask": ask["id"], "kind": ask["kind"], "verdict": result, "took": asdict(took),
            "used": asdict(used), "host": host, "edits": desk.made, "not_made": desk.not_made, "failed": failed,
            "mended": desk.mended, "moved": moved, "heard": list(heard)}  # fmt: skip


def one(bench: Bench, agent: Agent, way: str, ask: Row, mix: Row, host: str = "", smart: Agent | None = None) -> Row:
    """Asks one model for one message, and makes its edits as they come. `smart` is who gets what the first one hands over."""
    if way in APART:
        return apart(bench, agent, way, ask, mix)
    first = agent
    took, used = Took(), Told()
    shape = "lines" if way == "host" and agent.think != OFF else way  # the hosts are asked in both ways
    asked = request(agent, shape, mix, ask, host or bench.host.get(agent.model, agent.hosts[0]))
    mix = after(mix, ask.get("before", []))
    desk = bench.desk(mix)
    began, failed, heard, made_at = 0.0, "", list[str](), list[float]()
    moved, spare = 0, [host for host in agent.hosts if host != asked.host] if way not in ("host", "look") else []

    def start(at: float) -> None:
        nonlocal began
        began = began or at

    while took.rounds < ROUNDS:
        bench.purse.ahead(worst(agent, asked))
        took.rounds += 1
        found, calls, refused, said, dollars = dict[int, Objects](), Counter[str](), len(desk.not_made), "", None
        busy = False
        try:
            for piece in bench.lines[agent.door].ask(asked, start):
                since = piece.at - began
                if piece.kind == "end":
                    dollars = cost(agent, piece.counts)
                    for name in ("read", "again", "kept", "written", "thought"):
                        setattr(used, name, getattr(used, name) + piece.counts[name])
                    used.by = piece.counts["by"] or used.by
                    continue
                took.first = since if took.first is None else took.first
                if piece.kind == "thought":
                    continue
                calls[piece.name] += bool(piece.name)
                said += piece.text
                if took.answer is None and "{" in piece.text and not calls["read_song"]:
                    took.answer = since
                for edit in found.setdefault(piece.which, Objects()).feed(piece.text):
                    before = time.perf_counter()
                    for one_edit in meant(edit, way, mix, desk):
                        if desk.edit(one_edit):
                            made_at.append(time.perf_counter() - began)
                    took.ours += time.perf_counter() - before
        except Refused as why:
            failed, dollars, busy = str(why), 0.0 if why.status else None, why.status in (429, 503)
        took.end = time.perf_counter() - began
        used.cost += bench.purse.paid(dollars)
        heard.append(said[:2000])
        if busy and spare:  # the clock runs on
            asked.host, moved, failed = spare.pop(0), moved + 1, ""
            took.rounds -= 1
            continue
        if failed:
            break
        if smart and calls["hand_over"] and not desk.made:
            took.handed, agent, way = took.end, smart, "tool"
            asked, smart = request(agent, way, mix, ask, bench.host.get(agent.model, agent.hosts[0])), None
        elif way == "reads" and calls["read_song"] and not desk.made:
            asked.turns += [("assistant", "read_song()"), ("user", f"read_song gave this:\n{told(mix)}")]
        elif len(desk.not_made) > refused:
            why_not = "\n".join(desk.not_made[refused:])
            asked.turns += [("assistant", said[:4000] or "(no words)"),
                            ("user", f"These edits could not be made:\n{why_not}\nThe others are made. Send only what is still missing.")]  # fmt: skip
        else:
            desk.not_made = []  # what was refused has been put right
            break
    shown = "pair" if first is not agent or way == "pair" else way
    return told_of(desk, ask, mix, took, used, made_at, first.name, shown, asked.host, failed, moved, heard)


# ---- a whole run -------------------------------------------------------------------------------------------------------------


def asks_of(size: Row) -> tuple[dict[str, Row], list[Row]]:
    """The songs, and the messages of a run of this size."""
    own, others = (json.loads((DATA / f"{name}.json").read_text()) for name in ("agent_asks", "planner_asks"))
    songs, some = {**others["songs"], **own["songs"]}, list[Row]()
    for kind in KINDS_OF_ASK:
        some += [ask for ask in own["asks"] if ask["kind"] == kind][: size.get(kind, 0)]
    some += [{**ask, "id": f"{ask['id']}, shown", "kind": "follow, shown"} for ask in some if ask["kind"] == "follow"]
    for name, make, steps in (
        ("ladder", ladder, STEPS),
        ("edge", ladder, EDGE),
        ("riddles", riddles, RULES_OF),
        ("fresh", partial(riddles, kind="N", begin=size.get("from", 0)), NEW_RULES),
        ("harder", partial(riddles, kind="H"), HARDER),
    ):
        if size.get(name):
            more, asks = make(steps, size[name])
            songs, some = {**songs, **more}, some + asks
    return songs, some


@dataclass(frozen=True)
class Job:
    agent: Agent
    way: str
    ask: Row
    counted: bool = True
    host: str = ""


def jobs(who: Sequence[Agent], size: Row, asks: Sequence[Row], seed: int = 1) -> Iterator[Job]:
    """Every request of a run in its order. A song's messages come together, so that its cache stays filled."""
    dice = random.Random(seed)
    clear = [ask for ask in asks if ask["kind"] in ("clear", "several")]
    ways = size.get("ways", 0)
    every_other = clear[:: max(1, len(clear) // ways)][:ways] if ways else []
    aside = [agent for agent in who if agent.name in BESIDE]
    pair = (
        [agent for agent in who if agent.name == QUICK] if size.get("pair") and SMART in {a.name for a in who} else []
    )
    if size.get("hosts"):
        for agent in who:
            some = [Job(agent, "host", ask, True, host) for host in agent.hosts for ask in asks]
            yield from (Job(agent, "host", asks[0], False, host) for host in agent.hosts)
            yield from dice.sample(some, len(some))
        return
    for song in dict.fromkeys(ask["song"] for ask in asks):
        mine = [ask for ask in asks if ask["song"] == song]
        usual = () if size.get("no_tool") else ("tool",)
        ways_now = (*usual, *size.get("beside", ()))
        yield from (Job(agent, way, mine[0], False) for agent in who for way in ways_now)
        yield from (Job(agent, "pair", mine[0], False) for agent in pair)
        if every_other:
            yield from (Job(agent, way, mine[0], False) for agent in aside for way in ("lines", "reads"))
        for turn in range(size["turns"]):
            for ask in dice.sample(mine, len(mine)):
                now = [Job(agent, way, ask) for agent in who for way in ways_now]
                now += [Job(agent, "pair", ask) for agent in pair]
                if not turn and ask in every_other:
                    now += [Job(agent, way, ask) for agent in aside for way in ("lines", "reads", "cold")]
                yield from dice.sample(now, len(now))


def hosts_now(line: Line, agent: Agent, most: int = 4, every: bool = False) -> tuple[str, ...]:
    """Who runs this model now, takes tools, doesn't run a shortened form of it and costs no more than was counted with. The
    quickest ones first, by what the router measured in the last half hour. `every`: the shortened ones too, and those that
    serve what others leave."""
    got = line.get(f"/api/v1/models/{agent.model}/endpoints").get("data") or {}
    waits, notes, left_out = dict[str, float](), dict[str, str](), list[str]()
    for end in got.get("endpoints") or []:
        price, shortened = end.get("pricing") or {}, "4" in str(end.get("quantization") or "")
        dear = any(
            float(price.get(k) or 0) * 1e6 > p * 1.001
            for k, p in (("prompt", agent.price.read), ("completion", agent.price.write))
        )
        waiting = str(end.get("tag")).endswith(("/flex", "/spot"))  # cheaper, and served when nobody else wants to be
        tag = str(end.get("tag"))
        costs = "/".join(f"{float(price.get(k) or 0) * 1e6:.3g}" for k in ("prompt", "completion"))
        notes[tag] = f"{end.get('quantization') or '?'}, ${costs}"
        if "tools" not in (end.get("supported_parameters") or []):
            continue
        if dear or (not every and (shortened or waiting)):
            left_out += [f"{tag} ({notes[tag]})"] if dear else []
            continue
        first = (end.get("latency_last_30m") or {}).get("p50")
        pace = (end.get("throughput_last_30m") or {}).get("p50")
        waits[tag] = first / 1000 + agent.guess[0] / pace if first and pace else float("inf")
    order = sorted(waits, key=lambda tag: waits[tag])
    print(
        f"{agent.model}: " + (", ".join(f"{tag} {waits[tag]:.2f} s" for tag in order[:10]) or "no hosts listed"),
        flush=True,
    )
    known = [tag for tag in agent.hosts if tag in waits]
    quick = [tag for tag in order if waits[tag] < float("inf")]
    if not waits:
        return agent.hosts
    if every:  # the same ones each time, so that the runs of a night can be held side by side
        out = tuple(dict.fromkeys([*known, *quick]))[:most]
        print("  " + ", ".join(f"{tag} ({notes[tag]})" for tag in out), flush=True)
        print(f"  dearer than counted with, so not asked: {', '.join(left_out) or 'none'}", flush=True)
        return out
    return tuple(dict.fromkeys([*quick[: most - 1], *known, *quick]))[:most]


def there(line: Line, who: Sequence[Agent], every: int = 0) -> list[Agent]:
    """The agents that the router can ask now, each with its hosts of today. One cheap request comes first, so that an account
    without money is told at once."""
    out, seen = list[Agent](), dict[str, tuple[str, tuple[str, ...]] | None]()
    for agent in who:
        if agent.door != "openrouter":
            out.append(agent)
            continue
        if agent.model not in seen:
            name = agent.model
            try:
                seen[agent.model] = (name, hosts_now(line, agent, every or 4, bool(every)))
            except Refused as why:
                word = name.rsplit("-", 1)[-1]
                close = [
                    str(m.get("id")) for m in line.get("/api/v1/models").get("data") or [] if word in str(m.get("id"))
                ]
                print(f"{name}: {str(why)[:120]}. Names with {word!r}: {', '.join(close) or 'none'}", flush=True)
                plain = [
                    found for found in close if ":" not in found and found.startswith(name.split("/")[0] + "/")
                ]  # not `~name`
                seen[agent.model] = None
                if len(plain) == 1 and plain[0] != name:
                    seen[agent.model] = (plain[0], hosts_now(line, replace(agent, model=plain[0])))
        if found := seen[agent.model]:
            out.append(replace(agent, model=found[0], hosts=found[1]))
    return out


def first_word(bench: Bench, agent: Agent) -> None:
    """The one cheap request: does the account have money?"""
    asked = Asked(
        agent.model,
        "Answer with one word.",
        "",
        [("user", "Are you there?")],
        agent.think,
        host=agent.hosts[0],
        most_tokens=300,
    )
    dollars = None
    bench.purse.ahead(worst(agent, asked))
    try:
        for piece in bench.lines[agent.door].ask(asked, lambda _at: None):
            dollars = cost(agent, piece.counts) if piece.kind == "end" else dollars
    except Refused as why:
        dollars = 0.0 if why.status else None
        if why.status == 402:
            raise SystemExit(f"the router's account has no money on it, so nothing was asked. It said {why}") from None
        if why.status in (401, 403):
            raise SystemExit(f"the router does not take this key. It said {why}") from None
        print(f"the first request failed: {why}", flush=True)
    finally:
        bench.purse.paid(dollars)


def look(bench: Bench, who: Sequence[Agent], asks: Sequence[Row], songs: dict[str, Row], times: int) -> list[Row]:
    """Which host answers this machine soonest? Each gets the same few messages, and the best one runs the model from then on.
    A model's first agent in the list, which thinks the least, asks for it."""
    rows, firsts = list[Row](), {agent.model: agent for agent in reversed(who) if len(agent.hosts) > 1}
    some = [ask for ask in asks if ask["kind"] == "clear"][: times + 1]
    for n, ask in enumerate(some):
        for agent in firsts.values():
            for host in agent.hosts:
                row = one(bench, agent, "tool", ask, songs[ask["song"]], host)
                rows += [{**row, "way": "look"}] if n or row["verdict"] == "failed" else []
    for model, agent in firsts.items():
        waits = dict[str, float]()
        for host in agent.hosts:
            mine = [row for row in rows if row["who"] == agent.name and row["host"] == host]
            made = [row["took"]["made"] for row in mine if row["took"]["made"] is not None]
            waits[host] = statistics.median(made) if len(made) == len(mine) and made else float("inf")
        bench.host[model] = min(agent.hosts, key=lambda host: waits[host])
        if waits.get(agent.best, float("inf")) < float("inf"):
            bench.host[model] = agent.best
        told_all = ", ".join(
            f"{host} {'did not work' if s == float('inf') else f'{s:.2f} s'}" for host, s in waits.items()
        )
        print(f"{model}: {told_all}. {bench.host[model]} runs it", flush=True)
        for why in {row["failed"] for row in rows if row["who"] == agent.name and row["failed"]}:
            print(f"  {why[:160]}", flush=True)
    return rows


def run(bench: Bench, who: Sequence[Agent], size: Row, out: Path, minutes: float) -> list[Row]:
    songs, asks = asks_of(size)
    rows, until = list[Row](), time.monotonic() + minutes * 60
    out.parent.mkdir(parents=True, exist_ok=True)
    left = [*jobs(who, size, asks)]
    with out.open("a") as file:

        def keep(some: Sequence[Row]) -> None:
            rows.extend(some)
            file.write("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in some))
            file.flush()

        try:
            smart = next((agent for agent in who if agent.name == SMART), None)
            if size.get("look"):
                keep(look(bench, who, asks, songs, size["look"]))
            broken = Counter[str]()
            for n, job in enumerate(left, 1):
                if time.monotonic() > until:
                    print(f"{minutes:g} minutes are over: {len(left) - n + 1} requests were not asked", flush=True)
                    break
                name = f"{job.agent.name} {job.host}"
                if broken[name] >= 3:
                    continue  # it fails every time, and each try may cost
                row = one(
                    bench,
                    job.agent,
                    job.way,
                    job.ask,
                    songs[job.ask["song"]],
                    job.host,
                    smart if job.way == "pair" else None,
                )
                broken[name] = broken[name] + 1 if row["verdict"] == "failed" else 0
                if row["failed"]:
                    print(f"  {job.agent.name}, {job.way}, {job.ask['id']}: {row['failed'][:160]}", flush=True)
                keep([row] if job.counted else [])
                if n % 200 == 0:
                    print(f"  {n} of {len(left)}, ${bench.purse.spent:.2f}", flush=True)
            if size.get("again") and smart:
                quick = [
                    row
                    for row in rows
                    if row["who"].startswith("DeepSeek") and row["way"] in ("tool", "lines", "picks")
                ]
                solved = {row["ask"] for row in quick if row["verdict"] == "right"}
                hard = [ask for ask in asks if ask["id"] in {row["ask"] for row in quick} - solved]
                for ask in hard * size["again"]:
                    if time.monotonic() < until:
                        keep(
                            [
                                {
                                    **one(
                                        bench,
                                        smart,
                                        "lines" if size.get("no_tool") else "tool",
                                        ask,
                                        songs[ask["song"]],
                                    ),
                                    "way": "again",
                                }
                            ]
                        )
        except Enough as why:
            print(why, flush=True)
    print(f"spent ${bench.purse.spent:.3f} in this run, ${bench.purse.all_runs:.3f} in all runs together", flush=True)
    for name, line in bench.lines.items():
        if line.opening:
            print(
                f"opening a connection to {name}: {statistics.median(line.opening):.2f} s ({len(line.opening)} times)"
            )
    return rows


# ---- the tables --------------------------------------------------------------------------------------------------------------


def spread(values: Sequence[float]) -> str:
    """The middle one, and the one that 9 of 10 stay under."""
    if not values:
        return f"{'-':>6} {'-':>6}"
    some = sorted(values)
    return f"{statistics.median(some):6.2f} {some[min(len(some) - 1, int(0.9 * len(some)))]:6.2f}"


def soon(rows: Sequence[Row]) -> str:
    """How many are right, all of them made, within a second."""
    n = sum(row["verdict"] == "right" and row["took"]["made"] <= SOON for row in rows)
    return f"{n / len(rows):.0%}"


def of_hosts(rows: Sequence[Row]) -> str:
    """The hosts of a model side by side."""
    some = [row for row in rows if row["way"] == "host"]
    out = [f"The hosts at {time.strftime('%H:%M')}, quickest first. Seconds until all is made: the middle one, what 9 of 10 stay under, the longest",
           f"{'':36}{'right':>9}{'wrong':>6}{'no answer':>10}{'mended':>9}{f'in {SOON:g} s':>8}  {'all made':>20}   $ for 100"]  # fmt: skip
    lines = list[tuple[float, str]]()
    for host, who in dict.fromkeys((row["host"], row["who"]) for row in some):
        mine = [row for row in some if (row["host"], row["who"]) == (host, who)]
        name = f"{host}, {'a tool' if who.endswith('no thinking') else 'lines, low'}"
        made, n = [row["took"]["made"] for row in mine if row["took"]["made"]], Counter(row["verdict"] for row in mine)
        cost = statistics.mean(row["used"]["cost"] for row in mine) * 100
        lines.append((statistics.median(made) if made else 99.0,
                      f"{name:36}{n['right']:>4} of {len(mine):<3}{n['WRONG'] + n['missing']:>4}{n['failed'] + n['nothing']:>10}"
                      f"{sum(bool(row.get('mended')) for row in mine):>9}{soon(mine):>8}  {spread(made)} {max(made, default=0):6.2f}   {cost:9.3f}"))  # fmt: skip
        lines += [(lines[-1][0] + 1e-6, f"    {why[:200]}") for why in {row["failed"] for row in mine if row["failed"]}]
    return "\n".join([*out, *(line for _s, line in sorted(lines))])


def table(rows: Sequence[Row]) -> str:
    """One line for each model and way. Seconds: the middle one, and what 9 of 10 stay under."""
    out = ["Messages with a right answer. Seconds from the request: the middle one, and what 9 of 10 stay under",
           f"{'':29}{'way':6}{'right':>9}{'wrong':>6}{f'in {SOON:g} s':>8}  {'first right':>13}  {'all made':>13}  {'model done':>13}  {'rounds':>6}"]  # fmt: skip
    clear = [row for row in rows if row["kind"] != "vague" and row["way"] not in ("look", "host", "again")]
    out = out if clear else []
    groups = list(
        dict.fromkeys((row["who"], row["way"]) for row in rows if row["way"] not in ("look", "host", "again"))
    )
    order = {agent.name: n for n, agent in enumerate(AGENTS)}
    groups.sort(key=lambda g: (order.get(g[0], 99), WAYS.index(g[1])))

    def of(some: Sequence[Row], name: str) -> list[float]:
        return [row["took"][name] for row in some if row["took"][name] is not None]

    def some_of(who: str, way: str) -> list[Row]:
        return [row for row in clear if (row["who"], row["way"]) == (who, way)]

    for who, way in groups:
        if not (some := some_of(who, way)):
            continue
        n = Counter(row["verdict"] for row in some)
        good = [row for row in some if row["verdict"] == "right"]
        out.append(f"{who:29}{way:6}{n['right']:>4} of {len(some):<3}{n['WRONG']:>4}{soon(some):>10}  {spread(of(some, 'right'))}  "
                   f"{spread(of(good, 'made'))}  {spread(of(some, 'end'))}  {statistics.mean(r['took']['rounds'] for r in some):6.2f}")  # fmt: skip
    kinds = list(dict.fromkeys(row["kind"] for row in clear))
    kinds.sort(key=lambda kind: KINDS_OF_ASK.index(kind) if kind in KINDS_OF_ASK else 99)
    for kind in kinds:
        out += ["", {"clear": "One edit", "several": "Two to five edits", "many": "Six to eight edits, in one message",
                     "loose": "Loose words: the answer is in the song", "hard": "Hard ones: arithmetic, a change of mind, typos",
                     "none": "Questions, and what no edit can do", "whole": "About the whole song, in a person's words", "whole, new": "Twelve more of these",
                     "follow": "It goes on from the message before", "follow, shown": "The same, and it is told what is so now"}.get(kind, kind)
                + f". Right, right in {SOON:g} s, first right edit, all made, and that without our own work"]  # fmt: skip
        for who, way in groups:
            some = [row for row in some_of(who, way) if row["kind"] == kind]
            if some and way in ("tool", "pair", "lines", "picks", *APART):
                good = [row for row in some if row["verdict"] == "right"]
                out.append(f"{who:29}{way:6}{len(good):>4} of {len(some):<3}{soon(some):>8}  {spread(of(some, 'right'))}  {spread(of(good, 'made'))}  {spread([row['took']['made'] - row['took']['ours'] for row in good])}")  # fmt: skip
    out += ["", "Where the time goes until all is made, on average, and what a request costs",
            f"{'':29}{'way':6}{'waiting':>8}{'thinking':>9}{'writing':>8}{'ours':>6}   {'read':>6}{'cached':>7}{'written':>8}"
            f"{'thought':>8}   $ for 100"]  # fmt: skip
    for who, way in groups:
        some = [row for row in some_of(who, way) if None not in (row["took"][k] for k in ("first", "answer", "made"))]
        if not some:
            continue
        mean = {k: statistics.mean(row["took"][k] for row in some) for k in ("first", "answer", "made", "ours")}
        used = {
            k: statistics.mean(row["used"][k] for row in some) for k in ("read", "again", "written", "thought", "cost")
        }
        out.append(f"{who:29}{way:6}{mean['first']:8.2f}{mean['answer'] - mean['first']:9.2f}"
                   f"{mean['made'] - mean['answer'] - mean['ours']:8.2f}{mean['ours']:6.2f}   {used['read']:6.0f}"
                   f"{used['again'] / max(1, used['read']):7.0%}{used['written']:8.0f}{used['thought']:8.0f}   {used['cost'] * 100:9.3f}")  # fmt: skip
    vague = [row for row in rows if row["kind"] == "vague" and row["way"] not in ("look", "host", "again")]
    if vague:
        out += ["", "Vague messages. Sensible: all can be made, none is too big, and the direction makes sense",
                f"{'':29}{'sensible':>13}  {'first edit':>13}  {'all made':>13}  {'edits':>5}   not sensible"]  # fmt: skip
        for who, way in groups:
            some = [row for row in vague if (row["who"], row["way"]) == (who, way)]
            if some:
                n = Counter(row["verdict"] for row in some)
                rest = ", ".join(f"{k} {v}" for k, v in n.most_common() if k != "sensible")
                name = {"tool": who, "pair": "the pair"}.get(way, f"{who}, {way}")
                out.append(f"{name:29}{n['sensible']:>7} of {len(some):<3}  {spread(of(some, 'edit'))}  {spread(of(some, 'made'))}  "
                           f"{statistics.mean(len(r['edits']) for r in some):5.1f}   {rest}")  # fmt: skip
    if again := [row for row in rows if row["way"] == "again"]:
        n = Counter(row["ask"] for row in again if row["verdict"] == "right")
        out += ["", f"{len({row['ask'] for row in again})} messages that DeepSeek never got right, given to {SMART} again: "
                    f"{sum(row['verdict'] == 'right' for row in again)} of {len(again)} answers right, "
                    f"{len(n)} messages right at least once. All made after {spread(of(again, 'made'))}"]  # fmt: skip
    if pair := [row for row in rows if row["way"] == "pair"]:
        out += ["", "The pair: how often the quick one handed a message over, and after how many seconds"]
        for kind in dict.fromkeys(row["kind"] for row in pair):
            some = [row for row in pair if row["kind"] == kind]
            gone = [row for row in some if row["took"]["handed"] is not None]
            alone = [
                max(row["took"]["handed"], row["took"]["made"] - row["took"]["handed"])
                for row in gone
                if row["took"]["made"]
            ]
            out.append(f"  {kind:9}{len(gone):>3} of {len(some):<3} after {spread(of(gone, 'handed'))}, all made {spread(of(gone, 'made'))}. "
                       f"Had both been asked at once: {spread(alone)}")  # fmt: skip
    broken, moved = (
        Counter(row["host"] for row in rows if row.get("mended")),
        Counter(row["who"] for row in rows if row.get("moved")),
    )
    if broken or moved:
        out += ["", f"Answers with a broken field name, which was mended, by host: {dict(broken) or 'none'}",
                f"Messages that went to a second host, since the first was too busy: {dict(moved) or 'none'}"]  # fmt: skip
    out += ["", "Each other way against the first one, on the same messages: seconds until all is made"]
    out += [
        line
        for who, way in groups
        if way not in ("tool", "pair") and (line := beside(some_of(who, "tool"), some_of(who, way), who, way))
    ]
    routed, own = "Helium, minimal", "Helium, minimal, at Google"
    if some_of(own, "tool"):
        out.append(beside(some_of(own, "tool"), some_of(routed, "tool"), routed, "through the router, not at Google"))
    missed = [row for row in clear if row["verdict"] not in ("right", "failed") and row["way"] == "tool"]
    if missed:
        out += ["", "Not right, by message: " + ", ".join(f"{ask} {n}" for ask, n in Counter(r["ask"] for r in missed).most_common())]  # fmt: skip
    return "\n".join(out)


def each(rows: Sequence[Row], most: int = 45) -> str:
    """What was made where it was not right, the commonest first."""
    missed = dict[tuple[str, str], Counter[str]]()
    for row in rows:
        if row["verdict"] in ("WRONG", "missing", "nothing") and row["kind"] != "vague":
            said = "; ".join(orders.plain(edit) for edit in row["edits"]) or f"no edit, but {' '.join(row['heard'])!r}"
            who = (
                row["host"]
                if row["way"] == "host"
                else row["who"] + ("" if row["way"] == "tool" else f", {row['way']}")
            )
            refused = f" (not made: {row['not_made'][0]})" if row["not_made"] else ""
            missed.setdefault((row["ask"], f"{said[:230]}{refused[:120]}"), Counter())[who] += 1
    lines = sorted(missed.items(), key=lambda item: (-item[1].total(), item[0]))
    out = [f"What was made where it was not right: {sum(n.total() for n in missed.values())} answers"]
    out += [
        f"{ask}: {said}   [{', '.join(f'{who} x{n}' for who, n in by.items())}]" for (ask, said), by in lines[:most]
    ]
    return "\n".join([*out, f"and {len(lines) - most} more kinds"] if len(lines) > most else out)


def plans(rows: Sequence[Row]) -> str:
    """The first plan of each for the vague messages, in words."""
    out = list[str]()
    for ask in (a for a in asks_of(SIZES["vague"])[1]):
        out += ["", f"{ask['id']}, {ask['song']}: {ask['ask']}"]
        first = dict[str, Row]()
        for row in rows:
            if row["ask"] == ask["id"]:
                first.setdefault(
                    {"tool": row["who"], "pair": "the pair"}.get(row["way"], f"{row['who']}, {row['way']}"), row
                )
        out += [
            f"  {who}: {'; '.join(orders.plain(e) for e in row['edits'])}   ({row['verdict']})"
            for who, row in first.items()
        ]
    return "\n".join(out)


def beside(first: Sequence[Row], other: Sequence[Row], who: str, what: str) -> str:
    """The middle difference over the same messages, and how sure it is (a bootstrap over the messages)."""

    def middle(rows: Sequence[Row]) -> dict[str, float]:
        out = dict[str, list[float]]()
        for row in rows:
            if row["took"]["made"] is not None:
                out.setdefault(row["ask"], []).append(row["took"]["made"])
        return {ask: statistics.median(some) for ask, some in out.items()}

    a, b = middle(first), middle(other)
    apart = [b[ask] - a[ask] for ask in b if ask in a]
    if len(apart) < 4:
        return ""
    dice = random.Random(1)
    many = sorted(statistics.median(dice.choices(apart, k=len(apart))) for _ in range(2000))
    low, high = many[50], many[1949]
    sure = "can't tell" if low <= 0 <= high else "slower" if low > 0 else "quicker"
    return f"{who:29}{what:6} {statistics.median(apart):+.2f} s, 95% between {low:+.2f} and {high:+.2f}: {sure}"


def expected(who: Sequence[Agent], size: Row) -> tuple[int, float, float]:
    """How many requests, and dollars: what is likely with a cache that never helps, and if each wrote all it may."""
    songs, asks = asks_of(size)
    likely, most, n = 0.0, 0.0, 0
    clear = [ask for ask in asks if ask["kind"] == "clear"]
    looks = [Job(agent, "tool", ask) for agent in {a.model: a for a in reversed(who) if len(a.hosts) > 1}.values()
             for _host in agent.hosts[:4] for ask in clear[: size.get("look", -1) + 1]]  # fmt: skip
    smart = next((agent for agent in who if agent.name == SMART), None)
    every = [*looks, *jobs(who, size, asks)]
    for job in [*every, *(Job(smart, "tool", job.ask) for job in every if smart and job.way == "pair")]:
        asked = request(job.agent, job.way, songs[job.ask["song"]], job.ask, "")
        twice = 2 if job.way == "reads" else 1
        held = tokens_in(json.dumps(asked.tools) + asked.rules + told(songs[job.ask["song"]]) + job.ask["ask"])
        p, writes = job.agent.price, job.agent.guess[job.ask["kind"] == "vague"]
        n += twice
        likely += twice * (held * p.read + writes * p.write) / 1e6
        most += twice * worst(job.agent, asked)
    return n, likely, most


# ---- the blind sheet -----------------------------------------------------------------------------------------------------------


def sheet_of(rows: Sequence[Row], seed: int = 1) -> list[Row]:
    """The plans for each vague message side by side. Equal ones are one, and nobody is told whose it is."""
    dice, out = random.Random(seed), list[Row]()
    _songs, asks = asks_of(SIZES["vague"])
    for ask in (a for a in asks if a["kind"] == "vague"):
        by_plan = dict[tuple[str, ...], list[str]]()
        for row in rows:
            if row["ask"] == ask["id"] and row["edits"]:
                by_plan.setdefault(tuple(orders.plain(edit) for edit in row["edits"]), []).append(row["who"])
        options = [{"steps": list(steps), "whose": whose} for steps, whose in by_plan.items()]
        dice.shuffle(options)
        if len(options) > 1:
            out.append({"id": ask["id"], "ask": ask["ask"], "song": ask["song"], "options": options})
    return out


# ---- the commands ----------------------------------------------------------------------------------------------------------------


def stand_in(songs: dict[str, Row], asks: Sequence[Row]) -> StandIn:
    """A door on this machine. It gives each message its right answer, and a vague one an edit that can be made."""

    def says(_model: str, body: Row) -> tuple[str, str]:
        turns = body.get("messages") or body["contents"]
        texts = [t["content"] if "content" in t and isinstance(t["content"], str) else json.dumps(t) for t in turns]
        in_each = ([a for a in asks if a["ask"] in t or json.dumps(a["ask"])[1:-1] in t] for t in reversed(texts))
        named_in = next((some for some in in_each if some), [])  # the last message is the one to answer
        ask = max(named_in, key=lambda a: len(a["ask"]), default=None)  # a short message can stand in a long one
        if ask is None:
            return "words", "Yes"  # the first word
        named = [t.get("function", t).get("name") for t in body.get("tools") or []]
        if "read_song" in named and not any("read_song gave" in text for text in texts):
            return "call:read_song", "{}"
        if ask["kind"] == "none":
            return "words", f"No edit does that. {ask.get('says', '').split('|')[0]}"
        if "hand_over" in named and ask["kind"] == "vague":
            return "call:hand_over", "{}"
        part = texts[-1].split("YOUR PART: ")[1:]
        if part and not ask["ask"].startswith(part[0][:20]):
            return "words", ""  # the first part has made them all
        edits = [entry[0] if isinstance(entry, list) else entry for entry in ask.get("want", [])] or [
            {"do": "level", "track": songs[ask["song"]]["tracks"][0]["name"], "by": 1}
        ]
        if not named and "contents" not in body:
            return "words", "\n".join(json.dumps(edit) for edit in edits)
        return "call:edit_song", json.dumps({"edits": edits})

    return StandIn(says)


def read_rows(file: Path) -> list[Row]:
    return [json.loads(line) for line in file.read_text().splitlines()]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="what", required=True)
    for name in ("plan", "run"):
        c = sub.add_parser(name)
        c.add_argument("--size", choices=SIZES, default="small")
        c.add_argument("--only", action="append", help="the agents whose names have this in them")
        c.add_argument(
            "--google", action="store_true", help="ask Gemini at Google too, with the Gemini key of the Keychain"
        )
    c.add_argument("--most", type=float, required=True, help="dollars that this run may cost")
    c.add_argument("--total", type=float, required=True, help="dollars that all runs together may cost")
    c.add_argument("--spent", type=Path, help="the file with what all runs have cost so far")
    c.add_argument("--minutes", type=float, default=25, help="stop asking after so long")
    c.add_argument("--out", type=Path, help="where each answer is written down")
    c.add_argument("--stand-in", action="store_true", help="ask nobody: a stand-in on this machine answers")
    for name in ("table", "plans", "sheet"):
        c = sub.add_parser(name)
        c.add_argument("file", type=Path)
    args = p.parse_args()
    if args.what == "table":
        return print(f"{table(read_rows(args.file))}\n\n{each(read_rows(args.file))}")
    if args.what == "plans":
        return print(plans(read_rows(args.file)))
    if args.what == "sheet":
        sheet.make("agents", "Which of these would you want to hear?", sheet_of(read_rows(args.file)), SHOWN)
        return print("the blind sheet is at /daw/sheet of the app")
    usual = [
        a for a in AGENTS if (args.google or a.door != "google") and (args.only or a.name != "DeepSeek Flash, high")
    ]
    who = [a for a in usual if any(w in a.name for w in args.only or [""])]
    size = SIZES[args.size]
    n, likely, most = expected(who, size)
    print(
        f"{args.size}: {n} requests to {len(who)} agents, likely under ${likely:.2f}, at the very most ${most:.2f}",
        flush=True,
    )
    if args.what == "plan":
        return None
    home, stand = runs.home() / "agent-speed", None
    ledger = args.spent or home / "spent.json"
    if args.stand_in:
        ledger = Path(tempfile.mkdtemp(prefix="zpkt-agents-")) / "spent.json"  # none of it is money
    keys = {agent.door: "stand-in" if args.stand_in else key_of(agent.door) for agent in who}
    for door, key in keys.items():
        if not key:
            raise SystemExit(f"no key for {door}: it belongs in {DOORS[door].key_in}")
    if args.stand_in:
        stand = stand_in(*asks_of(size))
    doors = {name: stand.door(name) if stand else DOORS[name] for name in keys}
    bench = Bench({name: Line(door, keys[name]) for name, door in doors.items()},
                  Purse(args.most, args.total, ledger))  # fmt: skip
    out = args.out or home / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    try:
        if router := bench.lines.get("openrouter"):
            who = there(router, who, size.get("hosts", 0))
            first_word(bench, next(agent for agent in who if agent.door == "openrouter"))
        rows = run(bench, who, size, out, args.minutes)
    finally:
        shutil.rmtree(bench.folder, ignore_errors=True)
        if stand:
            stand.close()
    print(f"\n{of_hosts(rows) if size.get('hosts') else table(rows)}\n\n{each(rows)}\n\nall of it is in {out}")
    return None


if __name__ == "__main__":
    main()
