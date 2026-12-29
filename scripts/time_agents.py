"""How long an agent takes from a message to the right edit in zpkt daw, for some models that are asked by API.

    .venv/bin/python -m scripts.time_agents plan                    # what it would ask, and what that costs. Asks nobody
    .venv/bin/python -m scripts.time_agents run --size small --most 1 --total 10
    .venv/bin/python -m scripts.time_agents run --size full --most 5 --total 10     # and --size vague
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

**Right or wrong is checked on the song**, by code: the right tracks, places and values, and nothing else changed. A vague
message has no one right answer. There it is checked that every edit can be made, that none is too big, and that they go in a
direction that makes sense. Which plan is good only a person can say, on the blind sheet.

The times start when the request leaves, on a connection that is open already. How long opening one takes is told by itself.
Models are asked in turns, in a shuffled order, so that a slow minute hits all of them. The first request of each model for a
song isn't counted, because it fills the cache.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import statistics
import tempfile
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from scripts.agent_doors import DOORS, Asked, Enough, Line, Price, Purse, Refused, StandIn, key_of, tokens_in

from zpkt.daw import edits as daw_edits
from zpkt.daw import orders, runs, sheet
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


# Prices and hosts as openrouter.ai listed them on December 28, 2026. What a request did cost is what the router says.
HAIKU = Price(0.10, 0.50, 0.01, 0.125)
SONNET = Price(2.0, 10.0, 0.10, 2.50)
HELIUM = Price(1.50, 7.50, 0.075)
FLASH = Price(0.90, 3.65, 0.085)  # the dearest of its hosts here
CLAUDES = ("anthropic", "azure/global", "google-vertex/global")
FLASHES = ("morph/fast", "inferact-vllm/fast", "baseten/fast", "fireworks/ultrafast")
OFF: Row = {"enabled": False}
AGENTS = (
    Agent("Haiku, no thinking", "openrouter", "anthropic/claude-haiku-5.5", OFF, HAIKU, CLAUDES, marks=True),
    Agent("Haiku, low", "openrouter", "anthropic/claude-haiku-5.5", {"effort": "low"}, HAIKU, CLAUDES, (400, 800), True),
    Agent("Helium, minimal", "openrouter", "google/gemini-helium", {"effort": "minimal"}, HELIUM,
          ("google-ai-studio", "google-vertex/global")),
    Agent("Helium, low", "openrouter", "google/gemini-helium", {"effort": "low"}, HELIUM,
          ("google-ai-studio", "google-vertex/global"), (400, 800)),
    Agent("Helium, minimal, at Google", "google", "gemini-helium", {"thinkingLevel": "minimal"}, HELIUM),
    Agent("DeepSeek Flash, no thinking", "openrouter", "deepseek/deepseek-v4.1-flash-1214", OFF, FLASH, FLASHES),
    Agent("DeepSeek Flash, low", "openrouter", "deepseek/deepseek-v4.1-flash-1214", {"effort": "low"}, FLASH, FLASHES,
          (500, 1000)),
    Agent("Sonnet, low", "openrouter", "anthropic/claude-sonnet-5.6", {"effort": "low"}, SONNET, CLAUDES, (300, 700), True),
)  # fmt: skip
WAYS = ("tool", "lines", "reads", "cold")
BESIDE = (
    "Haiku, no thinking",
    "Helium, minimal",
    "DeepSeek Flash, no thinking",
    "Sonnet, low",
)  # who shows the other ways
SIZES: dict[str, Row] = {
    # how often each clear message is asked, how many of each kind, how many for a look at the hosts, and the other ways
    "small": {"turns": 1, "clear": 5, "several": 5, "vague": 0, "look": 2, "ways": 0},
    "full": {"turns": 2, "clear": 10, "several": 10, "vague": 0, "look": 3, "ways": 10},
    "vague": {"turns": 0, "clear": 1, "several": 0, "vague": 10, "look": 0, "ways": 0},
}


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

{forms}"""
CALLS = "Call edit_song once, with every edit in it. Write no words beside the call."
READS = (
    "The song is not shown here: call read_song first. Then call edit_song once, with every edit in it. Write no words."
)
LINES = "Answer with the edits alone, one JSON object on each line. Write nothing else."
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
    return {"lines": [], "reads": [read, edit]}.get(way, [edit])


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


def request(agent: Agent, way: str, mix: Row, ask: str, host: str) -> Asked:
    how = {"lines": LINES, "reads": READS}.get(way, CALLS)
    rules = RULES.format(how=how, forms=FORMS)
    if way == "cold":  # the cache goes by how a prompt begins
        rules = f"Request {random.getrandbits(64):016x}.\n{rules}"
    song = "" if way == "reads" else told(mix)
    return Asked(
        agent.model, rules, song, [("user", ask)], agent.think, tools(way), host, agent.marks and way != "cold"
    )


# ---- what it says ----------------------------------------------------------------------------------------------------------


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
                    found = json.loads(self._text[begin : n + 1])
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
        self.now: Project = self.was
        self.lines, self.made, self.not_made = list[str](), list[Edit](), list[str]()

    def edit(self, raw: Edit) -> bool:
        """Makes one edit and saves the song, or writes down why it can't."""
        try:
            if raw.get("do") not in KINDS:
                raise ProjectError(f"there is no edit {raw.get('do')!r}")
            must, may = orders.FIELDS[raw["do"]]  # some models fill every field in, those of other edits too
            one = {k: v for k, v in raw.items() if k in {"do"} | must | may and v is not None and v not in ("", [])}
            if one["do"] == "pan" and isinstance(one.get("far"), int | float):
                one |= {"far": abs(one["far"]), "unit": "%"} if one["far"] else {"side": "center"}
            if one["do"] == "pan" and one.get("side") == "center":
                one = {k: v for k, v in one.items() if k not in ("far", "unit")}
            if one["do"] == "send":
                one["unit"] = "db"
            one = orders.checked(one, self.mix)
            lines = orders.lines(self.now, [one])
            if not lines:
                raise ProjectError("this song can't take it")
            after = daw_edits.apply(self.now, lines)
            after.save()
        except (ProjectError, KeyError, ValueError, TypeError, IndexError) as why:
            self.not_made.append(f"{json.dumps(raw, ensure_ascii=False)[:200]}: {why}")
            return False
        self.now = after
        self.lines += lines
        self.made.append(one)
        return True


# ---- right or wrong --------------------------------------------------------------------------------------------------------


def wanted(desk: Desk, ask: Row) -> list[list[str]]:
    out = list[list[str]]()
    for right in (ask["want"], *ask.get("also", [])):
        other = Desk(desk.mix, desk.was.dir)
        if not all(other.edit(edit) for edit in right):
            raise SystemExit(f"{ask['id']}: the right answer can't be made: {other.not_made}")
        out.append(other.lines)
    return out


def is_right_one(desk: Desk, made: Edit, ask: Row) -> bool:
    """Is this edit by itself one of those that were asked for?"""
    mine = orders.lines(desk.was, [made])
    for right in (edit for answer in (ask["want"], *ask.get("also", [])) for edit in answer):
        other = Desk(desk.mix, desk.was.dir)
        if other.edit(right) and mine and orders.same(desk.was, mine, other.lines):
            return True
    return False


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
    if not desk.made:
        return "nothing"
    right = wanted(desk, ask)
    if any(orders.same(desk.was, desk.lines, lines) for lines in right):
        return "right"
    return "WRONG" if any(not is_right_one(desk, edit, ask) for edit in desk.made) else "missing"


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


def one(bench: Bench, agent: Agent, way: str, ask: Row, mix: Row, host: str = "") -> Row:
    """Asks one model for one message, and makes its edits as they come."""
    desk, took, used = bench.desk(mix), Took(), Told()
    asked = request(agent, way, mix, ask["ask"], host or bench.host.get(agent.model, agent.hosts[0]))
    began, failed, heard, made_at = 0.0, "", list[str](), list[float]()

    def start(at: float) -> None:
        nonlocal began
        began = began or at

    while took.rounds < ROUNDS:
        bench.purse.ahead(worst(agent, asked))
        took.rounds += 1
        found, calls, refused, said, dollars = dict[int, Objects](), Counter[str](), len(desk.not_made), "", None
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
                    if desk.edit(edit):
                        made_at.append(time.perf_counter() - began)
                    took.ours += time.perf_counter() - before
        except Refused as why:
            failed, dollars = str(why), 0.0 if why.status else None
        took.end = time.perf_counter() - began
        used.cost += bench.purse.paid(dollars)
        heard.append(said[:2000])
        if failed:
            break
        if way == "reads" and calls["read_song"] and not desk.made:
            asked.turns += [("assistant", "read_song()"), ("user", f"read_song gave this:\n{told(mix)}")]
        elif len(desk.not_made) > refused:
            why_not = "\n".join(desk.not_made[refused:])
            asked.turns += [("assistant", said[:4000] or "(no words)"),
                            ("user", f"These edits could not be made:\n{why_not}\nThe others are made. Send only what is still missing.")]  # fmt: skip
        else:
            desk.not_made = []  # what was refused has been put right
            break
    if made_at:
        took.edit, took.made = made_at[0], made_at[-1]
    if ask["kind"] != "vague":  # checked now, so that it is no part of the wait
        good = (at for at, edit in zip(made_at, desk.made, strict=True) if is_right_one(desk, edit, ask))
        took.right = next(good, None)
    result = "failed" if failed and not desk.made else verdict(desk, ask)
    return {"who": agent.name, "way": way, "ask": ask["id"], "kind": ask["kind"], "verdict": result, "took": asdict(took),
            "used": asdict(used), "host": asked.host, "edits": desk.made, "not_made": desk.not_made, "failed": failed,
            "heard": heard}  # fmt: skip


# ---- a whole run -------------------------------------------------------------------------------------------------------------


def asks_of(size: Row) -> tuple[dict[str, Row], list[Row]]:
    """The songs, and the messages of a run of this size."""
    own, others = (json.loads((DATA / f"{name}.json").read_text()) for name in ("agent_asks", "planner_asks"))
    kinds = [[ask for ask in own["asks"] if ask["kind"] == kind] for kind in ("clear", "several", "vague")]
    some = [ask for rows, kind in zip(kinds, ("clear", "several", "vague"), strict=True) for ask in rows[: size[kind]]]
    return {**others["songs"], **own["songs"]}, some


@dataclass(frozen=True)
class Job:
    agent: Agent
    way: str
    ask: Row
    counted: bool = True


def jobs(who: Sequence[Agent], size: Row, asks: Sequence[Row], seed: int = 1) -> Iterator[Job]:
    """Every request of a run in its order. A song's messages come together, so that its cache stays filled."""
    dice = random.Random(seed)
    clear = [ask for ask in asks if ask["kind"] != "vague"]
    every_other = clear[:: max(1, len(clear) // size["ways"])][: size["ways"]] if size["ways"] else []
    beside = [agent for agent in who if agent.name in BESIDE]
    for agent in who:
        yield Job(agent, "tool", clear[0], False)
    if every_other:
        yield from (Job(agent, way, clear[0], False) for agent in beside for way in ("lines", "reads"))
    for turn in range(size["turns"]):
        for ask in dice.sample(clear, len(clear)):
            now = [Job(agent, "tool", ask) for agent in who]
            if not turn and ask in every_other:
                now += [Job(agent, way, ask) for agent in beside for way in WAYS[1:]]
            yield from dice.sample(now, len(now))
    vague = [ask for ask in asks if ask["kind"] == "vague"]
    for song in dict.fromkeys(ask["song"] for ask in vague):
        mine = [ask for ask in vague if ask["song"] == song]
        yield from (Job(agent, "tool", mine[0], False) for agent in who)
        for ask in mine:
            yield from dice.sample([Job(agent, "tool", ask) for agent in who], len(who))


def hosts_now(line: Line, agent: Agent, most: int = 4) -> tuple[str, ...]:
    """Who runs this model now, takes tools, doesn't run a shortened form of it and costs no more than was counted with. The
    quickest ones first, by what the router measured in the last half hour."""
    got = line.get(f"/api/v1/models/{agent.model}/endpoints").get("data") or {}
    waits = dict[str, float]()
    for end in got.get("endpoints") or []:
        price, shortened = end.get("pricing") or {}, "4" in str(end.get("quantization") or "")
        dear = any(
            float(price.get(k) or 0) * 1e6 > p * 1.001
            for k, p in (("prompt", agent.price.read), ("completion", agent.price.write))
        )
        waiting = str(end.get("tag")).endswith(("/flex", "/spot"))  # cheaper, and served when nobody else wants to be
        if shortened or dear or waiting or "tools" not in (end.get("supported_parameters") or []):
            continue
        first = (end.get("latency_last_30m") or {}).get("p50")
        pace = (end.get("throughput_last_30m") or {}).get("p50")
        waits[str(end.get("tag"))] = first / 1000 + agent.guess[0] / pace if first and pace else float("inf")
    print(f"{agent.model}: " + (", ".join(f"{tag} {s:.2f} s" for tag, s in sorted(waits.items(), key=lambda w: w[1])[:10]) or "no hosts listed"), flush=True)  # fmt: skip
    known = [tag for tag in agent.hosts if tag in waits]
    quick = [tag for tag in sorted(waits, key=lambda tag: waits[tag]) if waits[tag] < float("inf")]
    return tuple(dict.fromkeys([*quick[: most - 1], *known, *quick]))[:most] if waits else agent.hosts


def there(line: Line, who: Sequence[Agent]) -> list[Agent]:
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
                seen[agent.model] = (name, hosts_now(line, agent))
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
        told_all = ", ".join(
            f"{host} {'did not work' if s == float('inf') else f'{s:.2f} s'}" for host, s in waits.items()
        )
        print(f"{model}: {told_all}. {bench.host[model]} runs it", flush=True)
        for why in {row["failed"] for row in rows if row["who"] == agent.name and row["failed"]}:
            print(f"  {why}", flush=True)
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
            if size["look"]:
                keep(look(bench, who, asks, songs, size["look"]))
            broken = Counter[str]()
            for n, job in enumerate(left, 1):
                if time.monotonic() > until:
                    print(f"{minutes:g} minutes are over: {len(left) - n + 1} requests were not asked", flush=True)
                    break
                if broken[job.agent.name] >= 3:
                    continue  # it fails every time, and each try may cost
                row = one(bench, job.agent, job.way, job.ask, songs[job.ask["song"]])
                broken[job.agent.name] = broken[job.agent.name] + 1 if row["verdict"] == "failed" else 0
                if row["failed"]:
                    print(f"  {job.agent.name}, {job.way}, {job.ask['id']}: {row['failed']}", flush=True)
                keep([row] if job.counted else [])
                if n % 40 == 0:
                    print(f"  {n} of {len(left)}, ${bench.purse.spent:.2f}", flush=True)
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


def table(rows: Sequence[Row]) -> str:
    """One line for each model and way. Seconds: the middle one, and what 9 of 10 stay under."""
    out = ["Clear messages. Seconds from the request: the middle one, and what 9 of 10 stay under",
           f"{'':29}{'way':6}{'right':>9}{'wrong':>6}  {'first right':>13}  {'all made':>13}  {'model done':>13}  {'rounds':>6}"]  # fmt: skip
    clear = [row for row in rows if row["kind"] != "vague" and row["way"] != "look"]
    out = out if clear else []
    groups = list(dict.fromkeys((row["who"], row["way"]) for row in rows if row["way"] != "look"))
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
        out.append(f"{who:29}{way:6}{n['right']:>4} of {len(some):<3}{n['WRONG']:>4}  {spread(of(some, 'right'))}  "
                   f"{spread(of(good, 'made'))}  {spread(of(some, 'end'))}  {statistics.mean(r['took']['rounds'] for r in some):6.2f}")  # fmt: skip
    for kind in ("clear", "several") if clear else ():
        out += ["", f"Only the messages with {'one edit' if kind == 'clear' else 'two to five edits'}"]
        for who, way in groups:
            some = [row for row in some_of(who, way) if row["kind"] == kind]
            if some and way == "tool":
                good = [row for row in some if row["verdict"] == "right"]
                out.append(f"{who:29}{way:6}{len(good):>4} of {len(some):<3}      {spread(of(some, 'right'))}  {spread(of(good, 'made'))}")  # fmt: skip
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
    vague = [row for row in rows if row["kind"] == "vague" and row["way"] == "tool"]
    if vague:
        out += ["", "Vague messages. Sensible: all can be made, none is too big, and the direction makes sense",
                f"{'':29}{'sensible':>13}  {'first edit':>13}  {'all made':>13}  {'edits':>5}   not sensible"]  # fmt: skip
        for who in dict.fromkeys(g[0] for g in groups):
            some = [row for row in vague if row["who"] == who]
            if some:
                n = Counter(row["verdict"] for row in some)
                rest = ", ".join(f"{k} {v}" for k, v in n.most_common() if k != "sensible")
                out.append(f"{who:29}{n['sensible']:>7} of {len(some):<3}  {spread(of(some, 'edit'))}  {spread(of(some, 'made'))}  "
                           f"{statistics.mean(len(r['edits']) for r in some):5.1f}   {rest}")  # fmt: skip
    out += ["", "Each other way against the first one, on the same messages: seconds until all is made"]
    out += [
        line
        for who, way in groups
        if way != "tool" and (line := beside(some_of(who, "tool"), some_of(who, way), who, way))
    ]
    routed, own = "Helium, minimal", "Helium, minimal, at Google"
    if some_of(own, "tool"):
        out.append(beside(some_of(own, "tool"), some_of(routed, "tool"), routed, "through the router, not at Google"))
    missed = [row for row in clear if row["verdict"] not in ("right", "failed") and row["way"] == "tool"]
    if missed:
        out += ["", "Not right, by message: " + ", ".join(f"{ask} {n}" for ask, n in Counter(r["ask"] for r in missed).most_common())]  # fmt: skip
    return "\n".join(out)


def each(rows: Sequence[Row]) -> str:
    """Every answer in a few letters: the message, right or not, and the seconds until all was made."""
    out = ["Every answer. = right or sensible, ! wrong, ~ not all of it or not sensible, x no answer"]
    marks = {"right": "=", "sensible": "=", "WRONG": "!", "failed": "x", "nothing": "x"}
    groups = dict[tuple[str, str, str], list[str]]()
    for row in rows:
        made, mark = row["took"]["made"], marks.get(row["verdict"], "~")
        ask = row["ask"].replace("clear", "c").replace("several", "s").replace("vague", "v")
        host = row["host"] if row["way"] == "look" else ""
        groups.setdefault((row["who"], row["way"], host), []).append(
            f"{ask}{mark}{'' if made is None else f'{made:.2f}'}"
        )
    out += [f"{who}, {way}{f' {host}' if host else ''}: {' '.join(some)}" for (who, way, host), some in groups.items()]
    missed = dict[tuple[str, str], Counter[str]]()
    for row in rows:
        if row["verdict"] in ("WRONG", "missing", "nothing") and row["way"] != "look":
            said = (
                "; ".join(orders.plain(edit) for edit in row["edits"])
                or f"no edit. It said: {' '.join(row['heard'])[:200]!r}"
            )
            refused = f" (not made: {row['not_made'][0]})" if row["not_made"] else ""
            missed.setdefault((row["ask"], f"{said}{refused}"), Counter())[f"{row['who']}, {row['way']}"] += 1
    out += ["", "What was made where it was not right"]
    out += [
        f"{ask}: {said}   [{', '.join(f'{who} x{n}' for who, n in by.items())}]"
        for (ask, said), by in sorted(missed.items())
    ]
    return "\n".join(out)


def plans(rows: Sequence[Row]) -> str:
    """The plans for the vague messages in words."""
    out = list[str]()
    for ask in (a for a in asks_of(SIZES["vague"])[1]):
        out += ["", f"{ask['id']}, {ask['song']}: {ask['ask']}"]
        for row in rows:
            if row["ask"] == ask["id"]:
                out.append(f"  {row['who']}: {'; '.join(orders.plain(e) for e in row['edits'])}   ({row['verdict']})")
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
             for _host in agent.hosts for ask in clear[: size["look"] + 1]]  # fmt: skip
    for job in [*looks, *jobs(who, size, asks)]:
        asked = request(job.agent, job.way, songs[job.ask["song"]], job.ask["ask"], "")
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
        ask = next(
            (a for a in asks if any(a["ask"] in text or json.dumps(a["ask"])[1:-1] in text for text in texts)), None
        )
        if ask is None:
            return "words", "Yes"  # the first word
        named = [t.get("function", t).get("name") for t in body.get("tools") or []]
        if "read_song" in named and not any("read_song gave" in text for text in texts):
            return "call:read_song", "{}"
        edits = ask.get("want") or [{"do": "level", "track": songs[ask["song"]]["tracks"][0]["name"], "by": 1}]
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
    who = [a for a in AGENTS if (args.google or a.door != "google") and any(w in a.name for w in args.only or [""])]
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
            who = there(router, who)
            first_word(bench, next(agent for agent in who if agent.door == "openrouter"))
        rows = run(bench, who, size, out, args.minutes)
    finally:
        shutil.rmtree(bench.folder, ignore_errors=True)
        if stand:
            stand.close()
    print(f"\n{table(rows)}\n\n{each(rows)}\n\nall of it is in {out}")
    return None


if __name__ == "__main__":
    main()
