"""Examples for the edit model's training, which a person approves one at a time: the page at /daw/examples of the app.

A model learns from pairs: an order in plain words, and the edit that it means. Real orders are on this machine already:

    <data_dir>/daw/shadow.jsonl        what agents asked in shadow mode, with their edit and the model's (zpkt.daw.shadow)
    <data_dir>/daw/transcripts.jsonl   what a person asked agents before that (scripts/compile_transcripts.py)

An agent's edit can be wrong, and so can the model's. So nothing goes into the data until a person says so. This module
picks the example whose answer teaches the most (`queue`), offers every edit that its words ask for (`shown`, with
zpkt.daw.orders), reads what a person writes instead (`written`), and keeps the answers (`decide`, `undo`). It trains
nothing.

An example is a whole message, and its answer is a list of edits. The model reads one sentence at a time, so an approved
example becomes a pair for each piece of the message whose words say its edit in full (`orders.examples_of`). What a
person wrote as the answer makes pairs of its own. An answer that makes none is kept all the same.

What it writes is in <data_dir>/daw/examples, readable by its owner alone:

    decisions.jsonl     every answer, in order. Lines are only ever added: `undone` takes the one before it back
    train.jsonl         the approved examples to train on, in the form of the model that reads them (zpkt.daw.say_daw)
    test_yours.jsonl    approved ones that are never trained on, in the person's own words
    test_agents.jsonl   the same in an agent's words
    answers.jsonl       what the model said to orders that it was not asked at the time

The three with examples are made anew from the decisions each time. The numbers below are choices, not measurements.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import by_agent, from_live, locked, orders, runs, say, words
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.orders import Edit, Row, plain, same, song_of, stand_in
from zpkt.daw.say import CannotYet, Unclear

HOLD_OUT = 5  # one session in so many is for testing, and is never trained on. So are the locked songs (locked.py)
AT_RANDOM = 5  # one example in so many is picked at random, from those sessions, and not for what it teaches
ENOUGH = 100  # so many new examples to train on, and it is time to ask whether to train
IN_A_ROW = 100  # so many right edits one after the other, of one kind: the bar to apply that kind without an agent
WHOSE = ("yours", "agents")  # whose words go into the data

_LOCK = threading.RLock()


def home() -> Path:
    return runs.home() / "examples"


def _lines(file: Path) -> list[Row]:
    out = []
    with contextlib.suppress(OSError):
        for line in file.read_text().splitlines():
            with contextlib.suppress(ValueError):  # the last line of a file that is being written
                out.append(json.loads(line))
    return [row for row in out if isinstance(row, dict)]


def _folder() -> None:
    """Its folder, which nobody else may look into either."""
    home().mkdir(parents=True, exist_ok=True, mode=0o700)
    home().chmod(0o700)


def _add(file: Path, row: Row) -> None:
    _folder()
    with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _put(file: Path, rows: Iterable[Row]) -> None:
    _folder()
    tmp = file.with_name(f".{file.name}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    os.replace(tmp, file)


def _hash(*parts: object) -> int:
    return int(hashlib.sha256("\n".join(map(str, parts)).encode()).hexdigest()[:12], 16)


# ---- the orders there are ----------------------------------------------------------------------------------------------

PIECE = re.compile(r"(?<=[.!?;])\s+|\n+")
ORDER = re.compile(
    r"\d|\b(?:lower|raise|drop|cut|boost|loud\w*|quiet\w*|soft\w*|mute|unmute|remove|take|bring|push|pull|pan|send|fade"
    r"|copy|move|repeat|turn|more|less|too|up|down|left|right|high-?pass|low-?pass)\b", re.I,
)  # fmt: skip


def _ident(source: str, text: str, song: str) -> str:
    return f"{_hash(source, ' '.join(text.lower().split()), song):012x}"


def _sentences(message: str, song: str) -> dict[str, str]:
    """The examples that this message once was, one for each sentence, by their ids. Those answers still count."""
    pieces = (piece.strip() for piece in PIECE.split(message))
    return {_ident("transcript", s, song): s for s in pieces if s and len(s) <= 240 and ORDER.search(s)}


def _item(source: str, whose: str, session: str, text: str, song: str, **more: Any) -> Row:
    held = _hash("side", source, session) % HOLD_OUT == 0
    return {"id": _ident(source, text, song), "source": source, "whose": whose, "session": session, "words": text, "song": song,
            "held_out": held, **more}  # fmt: skip


def of_shadow(row: Row) -> list[Row]:
    """The orders of a call in shadow mode, one for each prompt. Its session is a song's day of work."""
    out, song = list[Row](), str(row.get("project") or "")
    if not row.get("mix"):
        return out  # from before the mix was written down
    options = row.get("options") or []
    for option in options:
        text = str(option.get("prompt") or "")
        did = [[str(line) for line in lines] for lines in row.get("did") or [] if lines]
        did = did[:1] if len(options) > 1 or len(did) == 1 else []  # one prompt for several variants: which is it?
        if did and len(options) > 1:
            did = [_about(text, row["mix"], did[0])]
        # without a form it is no answer: the model there did not read what it was given (`say.form`)
        model = {k: option[k] for k in ("lines", "said") if k in option} if row.get("form") else {}
        out.append(
            _item("shadow", "agents", f"{song}/{str(row.get('t'))[:10]}", text, song, t=row.get("t"), mix=row["mix"],
                  agent=did[0] if did and row.get("worked") else [], model=model, model_name=row.get("model") or "",
                  others=[str(o.get("prompt")) for o in options if o is not option])
        )  # fmt: skip
    return out


def _about(text: str, mix: Row, lines: list[str]) -> list[str]:
    """Those of an agent's lines that a prompt is about: of the tracks that it names."""
    try:
        said = words.read(song_of(mix), text)
    except ProjectError:
        return lines
    names = orders.names_of(said)
    return [line for line in lines if any(re.match(rf"{re.escape(name)}\s*[./:]", line) for name in names)] or lines


def of_transcript(row: Row, known: Callable[[str], Row | None]) -> list[Row]:
    """What a person typed, when it asks for an edit of a sound: the whole message, with all that the agent then did."""
    asked, song = str(row.get("asked") or "").strip(), str(row.get("song") or "")
    if not row.get("sound") or not asked:
        return []
    good = [e for e in row.get("edits") or [] if not e.get("failed")]
    lines = [str(x) for e in good if e.get("way") == "zpkt daw" for x in e.get("did") or []]
    live = [(str(x), e.get("tracks") or {}) for e in good if e.get("way") == "live" for x in e.get("did") or []]
    if not lines:  # what was only rendered, and the last of it
        tried = [e["tried"] for e in good if e.get("way") == "zpkt daw" and e.get("tried")]
        lines = [line.strip() for line in str(tried[-1][-1]).split(";") if line.strip()] if tried else []
    calls, left = [from_live.read(text, tracks) for text, tracks in live], set[str]()
    did = from_live.last(edit for edits, _left in calls for edit in edits)
    left.update(*(rest for _edits, rest in calls))
    mix = known(song) if song else None
    if not (mix and _pieces(mix, asked)):
        mix = stand_in(asked, [*_tracks_of(lines), *_named_in(did)])
    return [
        _item("transcript", "yours", str(row.get("session")), asked, song, t=row.get("t"), mix=mix, model={},
              agent=lines, live=[text[:LIVE_SHOWN] for text, _tracks in live[:3]], did=did, left=sorted(left), was=_sentences(asked, song), back=row.get("kept") == "taken back")
    ]  # fmt: skip


def _tracks_of(lines: Iterable[str]) -> list[str]:
    found = (re.match(r"([^./:=@]+?)\s*(?:\.(?:volume|pan|on|send\d+)[=@]|/|: )", line) for line in lines)
    return [m[1] for m in found if m]


def _named_in(edits: Iterable[Edit]) -> list[str]:
    return [str(e["track"]) for e in edits if e.get("track")]


def _known(song: str) -> Row | None:
    book = runs.projects()
    name = next((n for n in (song, f"song_{song}") if n in book), None)
    if name is None:
        return None
    try:
        return say.mix_of(runs.find(name))
    except (OSError, ProjectError, KeyError, ValueError):
        return None


_HELD: dict[str, Any] = {"key": None, "items": [], "left": 0, "passed": []}


def items() -> list[Row]:
    """Every order once, the oldest first. Read again only when one of the files has changed."""
    files = [runs.home() / "shadow.jsonl", runs.home() / "transcripts.jsonl", locked.home() / "locked.json"]
    key = tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) if f.exists() else (str(f),) for f in files)
    with _LOCK:
        if _HELD["key"] != key:
            seen: dict[str, Row | None] = {}

            def known(song: str) -> Row | None:
                if song not in seen:
                    seen[song] = _known(song)
                return seen[song]

            found: dict[str, Row] = {}
            calls, passed = _lines(files[0]), list[str]()
            back = _taken_back(calls)
            shadow = [{**item, "back": n in back} for n, row in enumerate(calls) for item in of_shadow(row)]
            for item in [*shadow, *(item for row in _lines(files[1]) for item in of_transcript(row, known))]:
                if item["whose"] in WHOSE and item["id"] not in found:
                    item["pieces"] = _pieces(item["mix"], item["words"])
                    item["reads"] = any(row["edits"] for row in item["pieces"])
                    asks = {orders.wants(row) for row in item["pieces"]}
                    item["aside"] = asks <= orders.FOR_AN_AGENT and not item["agent"] and not item.get("did")
                    if any(row["said"] is None or row["said"].tracks or row["edits"] for row in item["pieces"]):
                        found[item["id"]] = item
                    else:
                        passed.append(item["words"])  # no order for a sound in it, or one that names no track
            _lock(found.values())
            _WORTH.clear()
            _HELD.update(key=key, items=list(found.values()), left=len(passed), passed=passed)
        return list(_HELD["items"])


def _lock(found: Iterable[Row]) -> None:
    """What was asked about a locked song is held out, whatever session it is from (zpkt.daw.locked). So is what was asked
    about nobody knows which: that is `for_neither`, because it is no fair test either."""
    kept = locked._list()
    for item in found:
        side = locked.side(item["song"], kept)
        item["held_out"], item["for_neither"] = item["held_out"] or side != "learn", side == "neither"


def _held_out(decisions: list[Row]) -> set[str]:
    """The answers that are for testing alone: as they were picked then, or because their song is locked since."""
    now = {ident for item in items() if item["held_out"] for ident in (item["id"], *(item.get("was") or {}))}
    kept = locked._list()
    return {d["id"] for d in decisions if d["held_out"] or d["id"] in now or locked.is_locked(d.get("song"), kept)}


def _for_neither(decisions: list[Row]) -> set[str]:
    """The answers about a song that nobody knows. They are kept, and count as soon as somebody does."""
    now = {ident: item["for_neither"] for item in items() for ident in (item["id"], *(item.get("was") or {}))}
    return {d["id"] for d in decisions if now.get(d["id"], locked.side(d.get("song")) == "neither")}


def _pieces(mix: Row, text: str) -> list[Row]:
    """The pieces of a message that ask for something, each as the model gets to read it (`orders.taken`)."""
    return orders.taken(song_of(mix), text)


def _taken_back(calls: list[Row]) -> set[int]:
    """Which calls kept an edit that the song no longer had at its next call."""
    out, last = set[int](), dict[str, int]()
    for n, row in enumerate(calls):
        folder = str(row.get("folder") or row.get("project") or "")
        before = last.get(folder)
        if before is not None and "edits_before" in row:
            made = [line for lines in calls[before].get("did") or [] for line in lines]
            if any(line not in row["edits_before"] for line in made):
                out.add(before)
            del last[folder]
        if row.get("kept") and folder:
            last[folder] = n
    return out


# ---- which one comes next ----------------------------------------------------------------------------------------------

REASONS = {
    "differ": "The model and the agent did different things.",
    "gap": "The model gave no edit, but the agent made one.",
    "back": "This edit was taken back.",
    "miss": "The model didn't make the edit that the words ask for, as zpkt reads them.",
    "alone": "There is no agent's edit to hold the model's against.",
    "waiting": "The model wasn't asked this one yet.",
    "agree": "The model has this one right, as far as anybody can tell.",
    "random": "Picked at random, for a fair test.",
    "nobody": "zpkt doesn't know which song this is about. Your answer is kept, but it can't teach or test yet.",
    "unread": "zpkt can't read this one. Your own words would help most.",
}
LIVE_SHOWN = 2000  # letters of a call to Live on the page
ORDER_OF = {"differ": 0, "gap": 1, "miss": 1, "back": 2, "alone": 3, "waiting": 4, "agree": 5, "unread": 6, "nobody": 7}


def wording(text: str, names: Iterable[str]) -> set[str]:
    """The words of an order without its tracks and numbers."""
    text = text.lower()
    for name in sorted(names, key=len, reverse=True):
        text = text.replace(name.lower(), " ")
    return set(re.findall(r"[^\W\d_]+", text))


def _reason(item: Row) -> str:
    model, agent = item["model"], item["agent"]
    if not item["reads"] and not agent:
        return "unread"
    if item.get("back"):
        return "back"
    if not model:
        return "waiting"
    if not agent or item["mix"].get("stand_in"):  # a new level says nothing without the old one
        return "alone"
    if "lines" not in model:
        return "gap"
    key = (item["id"], tuple(model["lines"]), tuple(agent))
    if key not in _SAME:
        _SAME[key] = same(song_of(item["mix"]), model["lines"], agent)
    return "agree" if _SAME[key] else "differ"


_SAME: dict[tuple[Any, ...], bool] = {}  # trying two edits on a big song takes a moment, and the page asks each time


def _names(item: Row) -> list[str]:
    return [t["name"] for t in item["mix"]["tracks"]]


def _worth(item: Row) -> tuple[int, bool]:
    """How far down the line an example is, by what one tap on it teaches: (0 to 5, does the model have it right?)

    0: all its edits are read, and the model did not make them. 1: a few words of the person's make it whole. 2: nothing
    is read but the agent's own edit is there. 3: the model has it right already. 4: it can be answered in words only.
    5: the words ask how something should sound, which is no edit yet."""
    model = item["model"]
    key = (item["id"], tuple(model.get("lines") or []), model.get("said"))
    if key not in _WORTH:
        project = song_of(_mix(item))
        agent = [*orders.of_lines(project, item["agent"], item["mix"]), *(item.get("did") or [])]
        edits, _by, missing = _offer(item, project, agent, [], {})
        asks = [orders.wants(row) for row in item["pieces"]]
        right = False
        if edits and not missing and orders.examples_of(project, item["words"], edits):
            made = orders.lines(project, edits)
            if edits[0]["do"] == "ask":
                right = bool(model) and "lines" not in model
            elif model.get("lines") and made:
                right = same(project, model["lines"], made)
            tier = 3 if right else 0
        elif "an edit" in asks:
            tier = 1
        elif any(by_agent.who(edit) == "model" for edit in edits):
            tier = 2
        else:
            tier = 5 if {*asks} <= {"how it sounds", "something else", *orders.FOR_AN_AGENT} else 4
        _WORTH[key] = tier, right
    return _WORTH[key]


_WORTH: dict[tuple[Any, ...], tuple[int, bool]] = {}


def queue(aside: bool = False) -> list[Row]:
    """The orders that wait for an answer, the one that teaches the most first. Of the sessions that are held out for the
    test none is picked for what it teaches, because that would make an unfair test: they come up at random instead. Those
    about a song that nobody knows come last.
    `aside`: those that ask only for what an agent can make, such as a new part. They wait on their own."""
    decided = _standing(_lines(home() / "decisions.jsonl"))
    asked_now = _answers()
    known = [wording(d["words"], d.get("names") or []) for d in decided.values()]
    teach, test, last = list[tuple[Any, Row]](), list[tuple[Any, Row]](), list[tuple[Any, Row]]()
    for item in items():
        was = item.get("was") or {}
        if item["id"] in decided or (was and all(ident in decided for ident in was)):
            continue
        if item["id"] in asked_now:
            item = {**item, "model": asked_now[item["id"]]}
        if item["aside"] != aside:
            continue
        why, (tier, right) = _reason(item), _worth(item)
        if why == "alone" and item["reads"]:
            why = "agree" if right else "miss" if tier == 0 else why
        if item["for_neither"]:
            last.append(((tier, _hash(item["id"])), {**item, "why": "nobody"}))
            continue
        if item["held_out"]:
            test.append(((tier > 3, _hash("turn", item["id"])), {**item, "why": "random"}))
            continue
        mine = wording(item["words"], _names(item))
        close = max((len(mine & w) / max(1, len(mine | w)) for w in known), default=0.0)
        teach.append(((tier, ORDER_OF[why], round(close, 3), _hash(item["id"])), {**item, "why": why}))
    first = [item for _key, item in sorted(teach, key=lambda pair: pair[0])]
    rest = [item for _key, item in sorted(test, key=lambda pair: pair[0])]
    out = list[Row]()
    turn = len(decided)  # so the one in five goes on from where the person stopped
    while first or rest:
        turn += 1
        out.append(rest.pop(0) if rest and (turn % AT_RANDOM == 0 or not first) else first.pop(0))
    return out + [item for _key, item in sorted(last, key=lambda pair: pair[0])]


# ---- an example on the page --------------------------------------------------------------------------------------------


def _rows(edits: Iterable[Edit]) -> list[Row]:
    return [{"edit": edit, "plain": plain(edit), "who": by_agent.who(edit)} for edit in edits]


def shown(item: Row, answer: Row | None = None) -> Row:
    """An example as the page shows it, with every edit that its words ask for. `answer`: one that was taken back, whose
    edits and words are there again."""
    mix = _mix(item, (answer or {}).get("written") or "", (answer or {}).get("edits") or [])
    project, model = song_of(mix), item["model"]
    pieces = item["pieces"]
    done = _standing(_lines(home() / "decisions.jsonl"))
    was = {s: done[ident] for ident, s in (item.get("was") or {}).items() if ident in done}
    agent = [*orders.of_lines(project, item["agent"], mix), *(item.get("did") or [])]
    said = orders.of_lines(project, model.get("lines") or [], mix)
    edits, by, missing = _offer(item, project, agent, said, was)
    read = [edit for row in pieces for edit in row["edits"]]
    if answer and "pairs" in answer:  # an older one left its bars to the sentence, and is offered anew
        edits, by, missing = answer["edits"], "yours", []
    return {
        "id": item["id"], "asked": item["words"], "whose": item["whose"], "song": item["song"], "t": item.get("t"),
        "why": REASONS[item.get("why", "alone")], "test": item["held_out"] and not item["for_neither"], "live": item.get("live") or [],
        "about": next((name for row in pieces for name in orders.names_of(row["said"])), None),
        "parts": _parts(pieces), "others": item.get("others") or [],
        "edits": [{**row, "by": "agent"} if by == "words" and row["edit"] in agent and row["edit"] not in read else row for row in _rows(edits)], "from": by, "missing": [{"text": row["was"], "why": row["why"], "tracks": orders.names_of(row["said"])} for row in missing],
        "agent": _rows(agent), "agent_left": item.get("left") or [], "model": _rows(said), "model_said": model.get("said"),
        "written": (answer or {}).get("written") or "",
        "tracks": [t["name"] for t in mix["tracks"] if t["kind"] != "return"] + (SOUNDS if mix.get("stand_in") else []),
        "returns": [t["name"] for t in mix["tracks"] if t["kind"] == "return"] + (["Reverb", "Delay"] if mix.get("stand_in") else []),
    }  # fmt: skip


def _parts(pieces: list[Row]) -> list[Row]:
    """The parts of the message that ask for an edit, in its order: {"text", "tracks", "edits"}. The page numbers them, and
    puts the number on each edit that belongs to it."""
    out = dict[str, Row]()
    for row in pieces:
        part = out.setdefault(row["was"], {"text": row["was"], "tracks": [], "edits": []})
        part["tracks"] += [name for name in orders.names_of(row["said"]) if name not in part["tracks"]]
        part["edits"] += [plain(edit) for edit in row["edits"]]
    return list(out.values())


SOUNDS = ["Kick", "Hats", "Clap", "Snare", "Ride", "Percussion", "Bass", "Sub", "Lead", "Pad", "Synth", "Vocal"]


def _mix(item: Row, text: str = "", edits: Iterable[Edit] = ()) -> Row:
    """The song's mix. A stand-in gets the tracks of an answer too, because its own were taken from the message."""
    mix: Row = item["mix"]
    if not mix.get("stand_in"):
        return mix
    given = [e for e in edits if isinstance(e, dict)]
    more = [*_named_in(given), *_tracks_of(item["agent"]), *_named_in(item.get("did") or [])]
    back = " ".join(str(e["return"]) for e in given if e.get("return"))
    return stand_in(f"{item['words']}\n{text}\n{back}", more)


def _offer(
    item: Row, project: Project, agent: list[Edit], model: list[Edit], was: dict[str, Row]
) -> tuple[list[Edit], str, list[Row]]:
    """The edits to offer first, whose they are, and the pieces of the message that they leave out. An offer that covers
    only a part says so: nobody should approve half an order for a whole one."""
    pieces, comparable = item["pieces"], [] if item["mix"].get("stand_in") else item["agent"]
    lines = item["model"].get("lines") or []
    if len(pieces) == 1:  # the words can mean what the agent or the model did: told as the words have it
        for by, made in (("agent", comparable), ("model", lines)):
            hit = next((row for row in pieces[0]["rows"] if made and same(project, row["lines"], made)), None)
            if hit:
                return hit["whole"], by, []
    edits, missing, used, by = list[Edit](), list[Row](), set[str](), "words"
    for row in pieces:
        whole = next((s for s in was if row["was"] in s), "")
        if whole and whole not in used and was[whole]["answer"] == "approved":
            edits += _earlier(project, was[whole])
        elif not whole:
            edits += row["edits"]
            missing += [] if row["edits"] else [row]
        used.add(whole)
    if missing and not item.get("back"):  # what the agent did for a piece that the words leave open
        for row in list(missing):
            about = set(orders.names_of(row["said"])) - {e.get("track") for e in edits}
            fill = [e for e in agent if e.get("track") in about]
            edits += fill
            if fill:
                missing.remove(row)
                by = "agent" if len(edits) == len(fill) or by == "agent" else by
        if agent and (not edits or (missing and len(agent) >= max(len(pieces), len(edits)))):
            return agent, "agent", missing if item.get("left") else []
    if missing and not edits and model and not item["model"].get("said"):
        return model, "model", []
    for row in list(missing):  # "add a riser" is a right step, though the small model cannot take it
        if step := orders.for_an_agent(row):
            edits.append(step)
            missing.remove(row)
    if len(pieces) == 1 and not edits and pieces[0]["why"] == orders.HOW_MUCH:
        return [orders.ASK_AMOUNT], "words", []  # "make the hats quieter": the model is right to ask
    return edits, by, missing


def _earlier(project: Project, decision: Row) -> list[Edit]:
    """The edits of an answer from when an example was one sentence, and its edits left the bars to that."""
    try:
        return orders.explicit(decision["edits"], words.read(project, decision["words"]))
    except ProjectError:
        return []


def _tidy(text: str) -> str:
    """Without spare spaces. A new line stays, since it ends a sentence as a full stop does."""
    return "\n".join(line for line in (" ".join(line.split()) for line in text.splitlines()) if line)


def written(ident: str, text: str) -> list[Row]:
    """What a person wrote as the right answer, as edits. What zpkt cannot read is in the list too, in their words."""
    item, text = _waiting(ident), _tidy(text)
    project = song_of(_mix(item, text))
    about = [name for row in item["pieces"] for name in orders.names_of(row["said"])]
    out = list[Edit]()
    for row in orders.taken(project, text, list(dict.fromkeys(about)), all_of_it=True):
        out += row["edits"] or [orders.for_an_agent(row) or {"do": "other", "text": row["was"]}]
    return _rows(out or [{"do": "other", "text": text}])


def worded(ident: str, edit: Any) -> list[Row]:
    """An edit that a person put together on the page, checked and in plain words."""
    return _rows([orders.checked(edit, _mix(_waiting(ident), "", [edit]))])


def _waiting(ident: str) -> Row:
    item = next((i for i in (*queue(), *queue(aside=True)) if i["id"] == ident), None)
    if item is None:
        raise ProjectError("this example has an answer already: reload the page")
    return item


# ---- the answers -------------------------------------------------------------------------------------------------------


def _standing(decisions: list[Row]) -> dict[str, Row]:
    """The answers that count: each `undone` takes the last one back that still stood."""
    kept = list[Row]()
    for row in decisions:
        if row.get("answer") == "undone":
            del kept[-1:]
        else:
            kept.append(row)
    return {row["id"]: row for row in kept}


def decide(ident: str, answer: str, edits: list[Edit] | None = None, text: str = "") -> Row:
    """One answer of the person's: "approved" with all the `edits` that are right, and `text`, what they wrote in their
    own words; or "no edit", when the message asks for none."""
    with _LOCK:
        item = _waiting(ident)
        text = _tidy(text)
        row: Row = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "id": ident, "answer": answer, "whose": item["whose"],
                    "source": item["source"], "session": item["session"], "held_out": item["held_out"],
                    "picked": item["why"], "song": item["song"], "words": item["words"], "names": _names(item), "written": text}  # fmt: skip
        if answer == "approved":
            mix = _mix(item, text, edits or [])
            edits = [orders.checked(edit, mix) for edit in edits or []]
            if not edits:
                raise ProjectError("the list is empty: add an edit, or say in your own words what should have happened")
            project, model = song_of(mix), item["model"].get("lines")
            made = orders.lines(project, edits)
            pairs = [{**pair, "whose": item["whose"]} for pair in orders.examples_of(project, item["words"], edits)]
            about = [name for piece in item["pieces"] for name in orders.names_of(piece["said"])]
            if text:
                pairs += [{**pair, "whose": "yours"} for pair in orders.examples_of(project, text, edits, about)]
            unread = any(by_agent.who(edit) != "model" for edit in edits)  # not all of it was the model's to do
            row |= {
                "edits": edits, "lines": made, "pairs": pairs,
                "model_right": bool(made and same(project, model, made)) if model and not unread else None,
                "model_kind": _kind(model[0]) if model else None,
            }  # fmt: skip
        elif answer != "no edit":
            raise ProjectError(f"an answer is 'approved' or 'no edit', not {answer!r}")
        _add(home() / "decisions.jsonl", row)
        write()
        return row


def _kind(line: str) -> str:
    hit = re.search(r"\.(volume|pan|send|on)\d*[=@]|: (cut|move|copy) |\+device (eq)\b", line)
    return next((part for part in hit.groups() if part), "other") if hit else "other"


def undo() -> Row | None:
    """Take the last answer back. Answers it, or None when there is none."""
    with _LOCK:
        kept = _standing(_lines(home() / "decisions.jsonl"))
        if not kept:
            return None
        ident = list(kept)[-1]
        _add(home() / "decisions.jsonl", {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "answer": "undone", "id": ident})
        write()
        return kept[ident]


def _pairs(decision: Row) -> list[Row]:
    """What an approved answer teaches. One from when an example was a sentence is a pair itself."""
    if "pairs" in decision:
        return list(decision["pairs"])
    return [{"text": decision["words"], "names": decision["names"], "messages": decision["messages"],
             "do": decision["edits"][0]["do"], "whose": decision["whose"]}]  # fmt: skip


def write() -> dict[str, int]:
    """The files that a training and a test read, made anew from the answers. An order that is worded like one of the
    test is not trained on, whatever session it is from."""
    good = [d for d in _standing(_lines(home() / "decisions.jsonl")).values() if d["answer"] == "approved"]
    neither = _for_neither(good)
    good = [d for d in good if d["id"] not in neither]
    out = _held_out(good)

    def pairs(held_out: bool) -> list[Row]:
        found = (pair for d in good if (d["id"] in out) == held_out for pair in _pairs(d))
        return list({json.dumps(pair["messages"][:2]): pair for pair in found}.values())  # the newest answer counts

    def worded_like(pair: Row) -> tuple[Any, ...]:
        return frozenset(wording(pair["text"], pair["names"])), pair["do"]

    tested = pairs(True)
    asked = {worded_like(pair) for pair in tested}
    files = {"train": [pair for pair in pairs(False) if worded_like(pair) not in asked]}
    files |= {f"test_{whose}": [pair for pair in tested if pair["whose"] == whose] for whose in WHOSE}
    for name, rows in files.items():
        _put(home() / f"{name}.jsonl", ({"messages": pair["messages"]} for pair in rows))
    return {name: len(rows) for name, rows in files.items()}


def progress() -> Row:
    """What the page says about how far this is."""
    standing = list(_standing(_lines(home() / "decisions.jsonl")).values())
    counts = {name: len(_lines(home() / f"{name}.jsonl")) for name in ("train", *(f"test_{w}" for w in WHOSE))}
    row = dict[str, int]()
    for d in standing:  # on the ones picked at random: was the model's own edit right?
        if d["picked"] == "random" and d.get("model_right") is not None:
            kind = d["model_kind"]
            row[kind] = row.get(kind, 0) + 1 if d["model_right"] else 0
    good = [d for d in standing if d["answer"] == "approved"]
    return {"approved": len(good), "no_edit": len(standing) - len(good), "kept": sum(not _pairs(d) for d in good),
            **counts, "left_out": _HELD["left"], "aside": len(queue(aside=True)), "trouble": next(iter(_TROUBLE), ""), "enough": ENOUGH, "in_a_row": row, "bar": IN_A_ROW}  # fmt: skip


def shape() -> dict[str, dict[str, int]]:
    """Counts about the waiting messages, to see from afar how good the page's offers are. It names kinds, and words of a
    list that stands here in the code. Nothing that anybody wrote is in it."""
    out = {name: Counter[str]() for name in (
        "messages", "one edit", "more edits", "in full: who can make it", "not in full: what is missing", "words of what is missing",
        "messages set aside", "what agents did in Live", "messages left out: their words",
    )}  # fmt: skip
    for item in queue():
        got = shown(item)
        many = "more edits" if max(len(item["pieces"]), len(got["edits"])) > 1 else "one edit"
        full = bool(got["edits"]) and not got["missing"]
        out[many]["in full" if full else "in part" if got["edits"] else "nothing"] += 1
        if full:
            able = {row["who"] for row in got["edits"]}
            out["in full: who can make it"][" and ".join(sorted(able))] += 1
        out["messages"][f"why: {item['why']}"] += 1
        out["messages"][f"offered from: {got['from']}"] += bool(got["edits"])
        out["messages"]["of a song that nobody knows"] += item["for_neither"]
        out["messages"]["the agent's edits are there"] += bool(got["agent"])
        texts = {m["text"] for m in got["missing"]}
        for row in item["pieces"]:
            if row["was"] in texts:
                out["not in full: what is missing"][orders.wants(row)] += 1
                out["words of what is missing"].update(orders.known_words(row["was"]))
    for item in queue(aside=True):
        out["messages set aside"].update({orders.wants(row) for row in item["pieces"]})
    for item in items():
        if item["source"] == "transcript" and item.get("live"):
            did, left = item["did"], item["left"]
            out["what agents did in Live"]["messages"] += 1
            out["what agents did in Live"][f"read {'in part' if left else 'in full'}" if did else "nothing read"] += 1
            out["what agents did in Live"].update(
                {f"{by_agent.who(e)}: {e['do']}" for e in did} | {f"left: {name}" for name in left}
            )
    for text in _HELD["passed"]:
        out["messages left out: their words"].update(orders.known_words(text))
    return {name: dict(counts.most_common(40)) for name, counts in out.items()}


# ---- the model's own answer, where it was not asked at the time --------------------------------------------------------


def _answers() -> dict[str, Row]:
    """The newest model's answers, by example."""
    rig = config.rig()
    name = _MODEL.get(rig.edit_model_url or rig.edit_model, "")
    return {row["id"]: row for row in _lines(home() / "answers.jsonl") if name in ("", row.get("model"))}


_MODEL: dict[str, str] = {}  # which model a setting stands for, as it was last looked up
_ASKING = threading.Lock()
_TROUBLE: list[str] = []  # why the model could not be asked, the last time


def ask_the_model() -> int:
    """Ask the rig's model every waiting order that this model has not answered yet. Answers how many it did; it stops
    at the first that gets no answer, because then nobody is there."""
    rig = config.rig()
    if not (rig.edit_model_url or rig.edit_model) or not _ASKING.acquire(blocking=False):
        return 0
    _TROUBLE.clear()
    _folder()
    try:
        name = _MODEL[rig.edit_model_url or rig.edit_model] = say.whose(rig)
        model = say.the_rigs(rig)
        done = {row["id"] for row in _lines(home() / "answers.jsonl") if row.get("model") == name}
        first = say.form(rig, model, name)
        n = 0
        for item in queue():
            if item["id"] in done or (item["model"] and item.get("model_name") == name):
                continue
            out, lines = Row(), list[str]()
            for piece in item["pieces"]:  # it reads one sentence at a time
                try:
                    lines += say.understood(song_of(item["mix"]), piece["text"], model, first)
                except (Unclear, CannotYet) as no:
                    out.setdefault("said", str(no))
            if lines:
                out["lines"] = lines
            _add(home() / "answers.jsonl", {"id": item["id"], "model": name, **out})
            n += 1
        return n
    except ProjectError as why:  # nobody is there, or a model that reads something else
        _TROUBLE[:] = [str(why)]
        return 0
    finally:
        _ASKING.release()
