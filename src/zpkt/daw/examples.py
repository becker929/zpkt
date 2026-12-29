"""Examples for the edit model's training, which a person approves one at a time: the page at /daw/examples of the app.

A model learns from pairs: an order in plain words, and the edit that it means. Real orders are on this machine already:

    <data_dir>/daw/shadow.jsonl        what agents asked in shadow mode, with their edit and the model's (zpkt.daw.shadow)
    <data_dir>/daw/transcripts.jsonl   what a person asked agents before that (scripts/compile_transcripts.py)

An agent's edit can be wrong, and so can the model's. So nothing goes into the data until a person says so. This module
picks the example whose answer teaches the most (`queue`), lists what its words can mean (`readings`), and keeps the
answers (`decide`, `undo`). It trains nothing.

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
import itertools
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import adapters, runs, say, say_daw, words
from zpkt.daw.model import MAIN_ID, Project, ProjectError
from zpkt.daw.say import CannotYet, Unclear
from zpkt.daw.words import BAR, Said

HOLD_OUT = 5  # one session in so many is for testing, and is never trained on
AT_RANDOM = 5  # one example in so many is picked at random, from those sessions, and not for what it teaches
ENOUGH = 100  # so many new examples to train on, and it is time to ask whether to train
IN_A_ROW = 100  # so many right edits one after the other, of one kind: the bar to apply that kind without an agent
WHOSE = ("yours", "agents")  # whose words go into the data

Row = dict[str, Any]
Op = dict[str, Any]
ASK_AMOUNT: Op = {"do": "ask", "for": "amount"}
ASK_MEANING: Op = {"do": "ask", "for": "meaning"}
CANNOT: Op = {"do": "cannot"}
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


# ---- the song an order was said about ----------------------------------------------------------------------------------


def song_of(mix: Row) -> Project:
    """A project with this mix (`say.mix_of`) and a clip on each track over the whole song: enough to try edits on."""
    names = [t["name"] for t in mix["tracks"] if t["kind"] == "return"]

    def gain(db: float | None) -> float:
        return 0.0 if db is None else 10.0 ** (db / 20.0)

    tracks = []
    for n, t in enumerate(mix["tracks"], 1):
        end = mix["bars"] * BAR
        clip = {"kind": "midi", "name": t["name"], "start": 0.0, "end": end, "loop_start": 0.0, "loop_end": end,
                "start_rel": 0.0, "loop_on": False, "notes": []}  # fmt: skip
        sends = [gain(db) for db in t.get("sends") or []]
        tracks.append(
            {"id": MAIN_ID if t["kind"] == "main" else n, "name": t["name"], "kind": t["kind"], "group": -1,
             "out": "main", "volume": gain(t["db"]), "pan": t["pan"], "on": True, "xml": "", "flags": [], "devices": [],
             "sends": [] if t["kind"] in ("main", "return") else (sends + [0.0] * len(names))[: len(names)],
             "clips": [clip] if t["kind"] in ("audio", "midi") else []}
        )  # fmt: skip
    data = {"version": 1, "name": "", "tempo": mix["tempo"], "tracks": tracks, "source": {}}
    return Project(home() / "song", data)  # the folder is only for what a new EQ writes


SOUNDS = re.compile(
    r"\b(?:kicks?|(?:hi-?)?hats?|claps?|snares?|rides?|crash(?:es)?|cymbals?|percs?|percussion|toms?|rumble|bass(?:line)?"
    r"|sub|leads?|pads?|synths?|arps?|acid|vocals?|vox|risers?|stabs?|drums?|melody|chords?|plucks?|fx)\b", re.I,
)  # fmt: skip
EFFECTS = re.compile(r"\b(?:reverb|delay|echo)\b", re.I)


def stand_in(text: str) -> Row:
    """A mix with the sounds that the words name, for an order whose song is not known. The model reads only those
    names of a song, so the example is as good. What it cannot show is how loud they were."""
    named = dict.fromkeys(m[0].capitalize() for m in SOUNDS.finditer(text))
    back = dict.fromkeys(m[0].capitalize() for m in EFFECTS.finditer(text))
    tracks = [{"name": n, "kind": "midi", "db": -6.0, "pan": 0.0, "sends": [-24.0] * len(back)} for n in named]
    tracks += [{"name": n, "kind": "return", "db": 0.0, "pan": 0.0, "sends": []} for n in back]
    tracks += [{"name": "Main", "kind": "main", "db": 0.0, "pan": 0.0, "sends": []}]
    return {"tempo": 130.0, "bars": 256, "tracks": tracks, "stand_in": True}


# ---- the orders there are ----------------------------------------------------------------------------------------------

PIECE = re.compile(r"(?<=[.!?;])\s+|\n+")
ORDER = re.compile(
    r"\d|\b(?:lower|raise|drop|cut|boost|loud\w*|quiet\w*|soft\w*|mute|unmute|remove|take|bring|push|pull|pan|send|fade"
    r"|copy|move|repeat|turn|more|less|too|up|down|left|right|high-?pass|low-?pass)\b", re.I,
)  # fmt: skip
LONGEST = 240  # letters: a longer sentence is no order for one edit


def _item(source: str, whose: str, session: str, text: str, song: str, **more: Any) -> Row:
    ident = f"{_hash(source, ' '.join(text.lower().split()), song):012x}"
    held = _hash("side", source, session) % HOLD_OUT == 0
    return {"id": ident, "source": source, "whose": whose, "session": session, "words": text, "song": song,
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
                  agent=did[0] if did and row.get("worked") else [], model=model, model_name=row.get("model") or "")
        )  # fmt: skip
    return out


def _about(text: str, mix: Row, lines: list[str]) -> list[str]:
    """Those of an agent's lines that a prompt is about: of the tracks that it names."""
    try:
        said = words.read(song_of(mix), text)
    except ProjectError:
        return lines
    names = [*said.tracks, *itertools.chain(*said.alike.values())]
    return [line for line in lines if any(re.match(rf"{re.escape(name)}\s*[./:]", line) for name in names)] or lines


def of_transcript(row: Row, known: Callable[[str], Row | None]) -> list[Row]:
    """The orders in what a person typed: each sentence that names a sound and says what to do with it."""
    if not row.get("sound"):
        return []
    out, song = list[Row](), str(row.get("song") or "")
    pieces = [piece.strip() for piece in PIECE.split(str(row.get("asked") or ""))]
    for text in pieces:
        if not text or len(text) > LONGEST or not ORDER.search(text):
            continue
        mix = known(song) if song else None
        if not (mix and _reads(mix, text)):
            mix = stand_in(text)
        good = [e for e in row.get("edits") or [] if not e.get("failed")]
        lines = [str(x) for e in good if e.get("way") == "zpkt daw" for x in e.get("did") or []]
        live = [str(x) for e in good if e.get("way") == "live" for x in e.get("did") or []]
        rest = str(row.get("asked")) if len(pieces) > 1 else ""
        out.append(
            _item("transcript", "yours", str(row.get("session")), text, song, t=row.get("t"), mix=mix, model={},
                  agent=lines if len(pieces) == 1 else [], live=live[:3], all=rest, back=row.get("kept") == "taken back")
        )  # fmt: skip
    return out


def _known(song: str) -> Row | None:
    book = runs.projects()
    name = next((n for n in (song, f"song_{song}") if n in book), None)
    if name is None:
        return None
    try:
        return say.mix_of(runs.find(name))
    except (OSError, ProjectError, KeyError, ValueError):
        return None


_HELD: dict[str, Any] = {"key": None, "items": [], "left": 0, "unclear": 0}


def items() -> list[Row]:
    """Every order once, the oldest first. Read again only when one of the files has changed."""
    files = [runs.home() / "shadow.jsonl", runs.home() / "transcripts.jsonl"]
    key = tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) if f.exists() else (str(f),) for f in files)
    with _LOCK:
        if _HELD["key"] != key:
            seen: dict[str, Row | None] = {}

            def known(song: str) -> Row | None:
                if song not in seen:
                    seen[song] = _known(song)
                return seen[song]

            found: dict[str, Row] = {}
            calls, left = _lines(files[0]), 0
            back = _taken_back(calls)
            shadow = [{**item, "back": n in back} for n, row in enumerate(calls) for item in of_shadow(row)]
            for item in [*shadow, *(item for row in _lines(files[1]) for item in of_transcript(row, known))]:
                if item["whose"] in WHOSE and item["id"] not in found:
                    item["reads"] = _reads(item["mix"], item["words"])
                    if item["reads"] is None:
                        left += 1  # it names no track, so the code asks before the model does
                    else:
                        found[item["id"]] = item
            unclear = sum(not item["reads"] for item in found.values())
            _HELD.update(key=key, items=list(found.values()), left=left, unclear=unclear)
        return list(_HELD["items"])


def _reads(mix: Row, text: str) -> bool | None:
    """Does the model get to read this? None: no, it names no track. False: not before the words are clearer."""
    try:
        said = words.read(song_of(mix), text)
    except ProjectError:
        return False
    return True if said.tracks or _tempo(said) else None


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


# ---- what the words can mean -------------------------------------------------------------------------------------------

SAID = {  # words that speak for an edit, or for one kind of EQ
    "mute": r"\b(?:muted?|silen\w+|kill|off|no|without|out)\b", "unmute": r"\b(?:unmute|back (?:in|on))\b",
    "cut": r"\b(?:cut|remove|take|delete)\b", "move": r"\bmove\b", "copy": r"\b(?:copy|repeat|duplicate)\b",
    "fade": r"\b(?:fade|slowly|gradual\w*|automate|ramp|sweep|glide)\b", "fade_in": r"\bfade\b.*\bin\b",
    "fade_out": r"\bfade\b.*\b(?:out|silence)\b", "send_off": r"\b(?:no|off|remove|without)\b",
    "fade_pan": r"\bpan\w*\b", "hp": r"\b(?:high-? ?pass|hpf?|below|under|roll off)\b",
    "lp": r"\b(?:low-? ?pass|lpf?|above|over)\b", "ls": r"\blow shelf\b", "hs": r"\bhigh shelf\b",
}  # fmt: skip
MOST_SHOWN = 8  # readings of one sentence on the page
MOST_TRIED = 6000  # combinations of edits for one sentence


def _whole(value: float) -> float:
    """3 and not 3.0: an answer copies the number as the sentence has it."""
    return int(value) if float(value).is_integer() else value


def _alone(said: Said, track: str) -> list[Op]:
    """Every single edit of this track that the sentence's numbers and bars allow, right or not."""
    values = list(dict.fromkeys(_whole(n.value) for n in said.numbers if n.unit not in ("bpm", "bars", "beats")))
    hz = list(dict.fromkeys(_whole(n.value) for n in said.numbers if n.unit == "hz"))
    out: list[Op] = []
    for v in values:
        out += [{"do": "level", "track": track, by: x} for by, x in itertools.product(("by", "to"), (-v, v))]
        out += [{"do": "pan", "track": track, "side": side, "far": v} for side in ("left", "right")]
        for name in said.returns:
            out += [{"do": "send", "track": track, "return": name, by: x} for by in ("by", "to") for x in (-v, v)]
    for f in hz:
        out += [{"do": "eq", "track": track, "band": band, "hz": f} for band in ("hp", "lp")]
        out += [{"do": "eq", "track": track, "band": band, "hz": f, "db": x}
                for band in ("bell", "ls", "hs") for v in values if v != f for x in (-v, v)]  # fmt: skip
    if said.words & say.PANS:
        out += [{"do": "pan", "track": track, "side": side} for side in ("left", "right", "center")]
    out += [{"do": "send_off", "track": track, "return": name} for name in said.returns]
    out += [{"do": do, "track": track} for do in ("mute", "unmute")]
    if said.places:
        signed = [x for v in values for x in (-v, v)]
        out += [{"do": "fade", "track": track, "to": x} for x in signed]
        out += [{"do": "fade", "track": track, "from": a, "to": b} for a in signed for b in signed if a != b]
        out += [{"do": "fade_in", "track": track}, *({"do": "fade_in", "track": track, "to": x} for x in signed)]
        out += [{"do": "fade_out", "track": track}, {"do": "cut", "track": track}]
        out += [{"do": "fade_pan", "track": track, "from": a, "to": b} for a in signed for b in signed if a != b]
        out += [{"do": do, "track": track} for do in ("move", "copy") if said.goal is not None]
    return out


def _tempo(said: Said) -> list[Op]:
    if not said.words & {"tempo", "bpm", "faster", "slower", "speed"} and not any(
        n.unit == "bpm" for n in said.numbers
    ):
        return []
    out = list[Op]()
    for n in said.numbers:
        value = _whole(n.value)
        steps: list[Op] = [{"do": "tempo", "by": x} for x in sorted((-value, value), key=lambda x: x * n.way < 0)]
        level: list[Op] = [{"do": "tempo", "to": value}]
        out += steps + level if n.step else level + steps
    return out


def _fits(said: Said, ops: list[Op]) -> bool:
    kinds = [op["do"] for op in ops if said.places and op["do"] in ("mute", "cut")]
    if any(adapters.muted_or_cut(said, do) != do for do in kinds):
        return False  # the words say the other one, so a model should learn that one
    try:
        say_daw.meant(said, ops)
    except (Unclear, CannotYet, KeyError, ValueError):
        return False
    return True


def lines_of(project: Project, said: Said, ops: list[Op]) -> list[str] | None:
    """The edit lines of an answer, or None: the code would not take it."""
    try:
        return say.lines(project, say_daw.steps(said, json.dumps({"edits": ops}), project.tempo))
    except (ProjectError, KeyError, ValueError):
        return None


def readings(project: Project, said: Said) -> list[Row]:
    """What the sentence can mean, as answers that the model may give and that the code takes: {"edits", "lines"}."""
    tracks = say_daw._shown(said) or (["Main"] if "Main" in said.tracks else [])
    single = [op for track in tracks for op in _alone(said, track) if _fits(said, [op])]
    parts = max(1, len(tracks))
    sizes = range(parts, min(3, max(parts, len(said.numbers))) + 1)
    tries = itertools.chain.from_iterable(itertools.combinations(single, size) for size in sizes)
    out, seen = list[Row](), set[tuple[str, ...]]()
    for ops in itertools.islice(tries, MOST_TRIED):
        made = lines_of(project, said, list(ops))
        if made is not None and tuple(made) not in seen:
            seen.add(tuple(made))
            out.append({"edits": list(ops), "lines": made})

    for row in out:
        row["speaks"] = sum(_speaks(said, op) for op in row["edits"])
    out.sort(key=lambda row: (-row["speaks"], len(row["edits"])))
    return [*out, *({"edits": [op], "lines": [], "speaks": 1} for op in _tempo(said))]


def _speaks(said: Said, op: Op) -> int:
    """How much the words speak for this edit: so the likeliest reading is offered first."""
    kind = str(op.get("band") or op["do"])
    points = (3 if kind.startswith("fade_") else 2) * bool(kind in SAID and re.search(SAID[kind], said.text, re.I))
    value = op.get("far", op.get("db", op.get("by")))
    told = [n for n in said.numbers if value is not None and n.value == abs(value)]
    way = next((n.way for n in sorted(told, key=lambda n: op["track"] not in n.about)), 0)
    if op["do"] == "pan":
        side = {"left": -1, "center": 0, "right": 1}[op["side"]]
        named = {-1: {"left"}, 0: {"center", "centre", "middle", "centered", "centred"}, 1: {"right"}}[side]
        points += (way == side) if "far" in op else 2 * bool(said.words & named)
    elif value and way:
        points += (value > 0) == (way > 0)
    return points + (op["do"] in ("level", "send", "bell") or "far" in op or op.get("band") == "bell")


def same(project: Project, one: Sequence[str], other: Sequence[str]) -> bool:
    if list(one) == list(other):
        return True
    try:
        return say.alike(say.heard_as(project, list(one)), say.heard_as(project, list(other)))
    except (ProjectError, KeyError, ValueError):
        return False


# ---- in plain words ----------------------------------------------------------------------------------------------------

BANDS = {"hp": "high-pass", "lp": "low-pass", "bell": "EQ", "ls": "low shelf", "hs": "high shelf"}


def plain(ops: Sequence[Op], said: Said) -> str:
    """An answer as a person would say it."""
    first, last = said.places[0] if said.places else (0, 0)
    place = "" if not first else f" in bar {first}" if first == last else f" in bars {first} to {last}"

    def one(op: Op) -> str:
        do = op["do"]
        if do == "ask":
            return "Ask by how much" if op.get("for") == "amount" else "Ask what is meant"
        if do == "cannot":
            return "Say that zpkt daw can't do this"
        if do == "tempo":
            return (
                f"Tempo to {op['to']:g} BPM"
                if "to" in op
                else f"Tempo {abs(op['by']):g} BPM {'up' if op['by'] > 0 else 'down'}"
            )
        who = " and ".join([op["track"], *said.alike.get(op["track"], [])])
        size = abs(float(op.get("far") or op.get("to") or 0))
        percent = any(n.unit == "%" and n.value == size for n in said.numbers)
        if do == "level":
            if "by" in op:
                return f"{who} {abs(op['by']):g} dB {'louder' if op['by'] > 0 else 'quieter'}{place}"
            return f"{who} level at {op['to']:g} dB{place}"
        if do == "pan":
            if op["side"] == "center":
                return f"{who} panned to the middle{place}"
            far = "hard" if "far" not in op else f"{op['far']:g}{'%' if percent else ''}"
            return f"{who} panned {far} {op['side']}{place}"
        if do == "send":
            unit = "%" if percent else " dB" if any(n.unit == "db" for n in said.numbers) else ""
            if "by" in op:
                return f"{who} into {op['return']}: {abs(op['by']):g}{unit} {'more' if op['by'] > 0 else 'less'}{place}"
            return f"{who} into {op['return']} at {op['to']:g}{unit}{place}"
        if do == "send_off":
            return f"{who} no longer into {op['return']}{place}"
        if do == "eq":
            return f"{who} {BANDS[op['band']]} at {op['hz']:g} Hz" + (f", {op['db']:+g} dB" if "db" in op else "")
        if do == "fade":
            return f"Fade {who}" + (f" from {op['from']:g}" if "from" in op else "") + f" to {op['to']:g} dB{place}"
        if do == "fade_in":
            return f"Fade {who} in" + (f" to {op['to']:g} dB" if "to" in op else "") + place
        if do == "fade_out":
            return f"Fade {who} out{place}"
        if do == "fade_pan":
            return f"Move the pan of {who} from {op['from']:g} to {op['to']:g}{place}"
        done = {"mute": "muted", "unmute": "on again", "cut": "taken out", "move": "moved", "copy": "copied"}[do]
        return f"{who} {done}{place}" + (f" to bar {said.goal}" if do in ("move", "copy") else "")

    return ", and ".join(one(op) for op in ops)


def plain_line(line: str, mix: Row) -> str:
    """An edit line of zpkt daw as a person would say it; one that is not of the usual kinds stays as it is."""
    was = {t["name"]: t for t in mix["tracks"]}
    if m := re.fullmatch(r"(.+)\.volume=(-?[\d.]+)\s*dB", line):
        now = None if mix.get("stand_in") else was.get(m[1], {}).get("db")
        return f"{m[1]} level {'' if now is None else f'from {now:g} '}to {float(m[2]):g} dB"
    if m := re.match(r"(.+)\.(volume|pan|send\d)@", line):
        return f"{m[1]} {m[2].replace('volume', 'level')} drawn over the song"
    if m := re.fullmatch(r"(.+)\.pan=(-?[\d.]+)", line):
        far = float(m[2])
        return f"{m[1]} panned " + (f"{abs(far):g} {'left' if far < 0 else 'right'}" if far else "to the middle")
    if m := re.fullmatch(r"(.+)\.on=(true|false)", line):
        return f"{m[1]} {'on again' if m[2] == 'true' else 'muted'}"
    if m := re.fullmatch(r"(.+): (cut|move|copy) ([\d.]+) ([\d.]+)(?: to ([\d.]+))?", line):
        bars = f"bars {float(m[3]) / BAR + 1:g} to {float(m[4]) / BAR:g}"
        done = {"cut": "taken out", "move": "moved", "copy": "copied"}[m[2]]
        return f"{m[1]} {done} in {bars}" + (f" to bar {float(m[5]) / BAR + 1:g}" if m[5] else "")
    return line


# ---- which one comes next ----------------------------------------------------------------------------------------------

REASONS = {
    "differ": "The model and the agent did different things.",
    "gap": "The model gave no edit, but the agent made one.",
    "back": "This edit was taken back.",
    "alone": "There is no agent's edit to hold the model's against.",
    "waiting": "The model wasn't asked this one yet.",
    "agree": "The model and the agent agree.",
    "random": "Picked at random, for a fair test.",
}
ORDER_OF = {"differ": 0, "gap": 1, "back": 2, "alone": 3, "waiting": 4, "agree": 5}


def wording(text: str, names: Iterable[str]) -> set[str]:
    """The words of an order without its tracks and numbers."""
    text = text.lower()
    for name in sorted(names, key=len, reverse=True):
        text = text.replace(name.lower(), " ")
    return set(re.findall(r"[^\W\d_]+", text))


def _reason(item: Row) -> str:
    model, agent = item["model"], item["agent"]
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


def queue() -> list[Row]:
    """The orders that wait for an answer, the one that teaches the most first. Of the sessions that are held out for the
    test none is picked for what it teaches, because that would make an unfair test: they come up at random instead."""
    decided = _standing(_lines(home() / "decisions.jsonl"))
    asked_now = _answers()
    known = [wording(d["words"], d.get("names") or []) for d in decided.values()]
    teach, test = list[tuple[Any, Row]](), list[tuple[Any, Row]]()
    for item in items():
        if item["id"] in decided or not item["reads"]:
            continue  # what zpkt cannot read ("in the break") has no edit that a person could judge
        if item["id"] in asked_now:
            item = {**item, "model": asked_now[item["id"]]}
        why = _reason(item)
        if item["held_out"]:
            test.append((_hash("turn", item["id"]), {**item, "why": "random"}))
            continue
        mine = wording(item["words"], _names(item))
        close = max((len(mine & w) / max(1, len(mine | w)) for w in known), default=0.0)
        teach.append(((ORDER_OF[why], round(close, 3), _hash(item["id"])), {**item, "why": why}))
    first = [item for _key, item in sorted(teach, key=lambda pair: pair[0])]
    rest = [item for _key, item in sorted(test, key=lambda pair: pair[0])]
    out = list[Row]()
    turn = len(decided)  # so the one in five goes on from where the person stopped
    while first or rest:
        turn += 1
        out.append(rest.pop(0) if rest and (turn % AT_RANDOM == 0 or not first) else first.pop(0))
    return out


def shown(item: Row, text: str | None = None) -> Row:
    """An example as the page shows it. `text`: with these words instead of its own."""
    project, own = song_of(item["mix"]), item["words"]
    text = own if text is None else " ".join(text.split())
    agent, model = item["agent"], item["model"]
    comparable = [] if item["mix"].get("stand_in") else agent
    out: Row = {
        "id": item["id"], "words": text, "asked": own, "whose": item["whose"], "song": item["song"], "t": item.get("t"),
        "why": REASONS[item.get("why", "alone")], "all": item.get("all") or "", "live": item.get("live") or [],
        "test": item["held_out"], "agent": [plain_line(line, item["mix"]) for line in agent],
        "model": [plain_line(line, item["mix"]) for line in model.get("lines") or []], "model_said": model.get("said"),
    }  # fmt: skip
    try:
        said = words.read(project, text)
        if not said.tracks and not _tempo(said):
            raise Unclear("The words name no track of this song")
    except ProjectError as why:
        return {**out, "problem": f"{why}", "choices": [], "first": None, "from": None}
    choices = readings(project, said)
    first, by = _likely(project, said, choices, comparable, model)
    for who, lines in (("agent", comparable), ("model", model.get("lines") or [])):
        hit = next((c for c in choices if lines and same(project, c["lines"], lines)), None)
        if hit:
            out[who] = [plain(hit["edits"], said)]
    spoken = [c for c in choices if c["speaks"] > 0 or c["edits"] == first]
    choices = (spoken or choices)[:MOST_SHOWN]
    choices += [{"edits": [op], "lines": []} for op in (ASK_AMOUNT, ASK_MEANING, CANNOT)]
    if first not in [c["edits"] for c in choices]:
        choices.insert(0, {"edits": first, "lines": []})
    rows = [{"edits": c["edits"], "plain": plain(c["edits"], said)} for c in choices]
    return {**out, "choices": rows, "first": next(i for i, r in enumerate(rows) if r["edits"] == first), "from": by}


def _likely(project: Project, said: Said, choices: list[Row], agent: list[str], model: Row) -> tuple[list[Op], str]:
    """The answer to offer first, and whose it is."""
    for by, lines in (("agent", agent), ("model", model.get("lines") or [])):
        hit = next((c for c in choices if lines and same(project, c["lines"], lines)), None)
        if hit:
            return hit["edits"], by
    if choices and choices[0]["speaks"] > 0:
        return choices[0]["edits"], "words"
    return [ASK_AMOUNT if not said.numbers else ASK_MEANING], "words"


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


def decide(ident: str, answer: str, edits: list[Op] | None = None, text: str | None = None) -> Row:
    """One answer of the person's: "approved" with `edits`, and `text` when the words were corrected; or "rejected"."""
    with _LOCK:
        item = next((i for i in queue() if i["id"] == ident), None)
        if item is None:
            raise ProjectError("this example has an answer already: reload the page")
        row: Row = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "id": ident, "answer": answer, "whose": item["whose"],
                    "source": item["source"], "session": item["session"], "held_out": item["held_out"],
                    "picked": item["why"], "words": item["words"], "names": _names(item)}  # fmt: skip
        if answer == "approved":
            text = " ".join((text or item["words"]).split())
            project = song_of(item["mix"])
            said = words.read(project, text)
            made = _checked(project, said, edits or [])
            edits = [{k: _whole(v) if isinstance(v, float) else v for k, v in op.items()} for op in edits or []]
            reply = json.dumps({"edits": edits}, separators=(",", ":"), ensure_ascii=False)
            before = shown(item)
            offered = before["choices"][before["first"]]["edits"] if before["choices"] else None
            model = item["model"]
            row |= {
                "words": text, "asked": item["words"], "edits": edits, "lines": made,
                "fixed": text != item["words"] or edits != offered,
                "model_right": bool(made and same(project, model["lines"], made)) if model.get("lines") else None,
                "model_kind": _kind(model["lines"][0]) if model.get("lines") else None,
                "messages": [*say_daw.messages(said), {"role": "assistant", "content": reply}],
            }  # fmt: skip
        elif answer != "rejected":
            raise ProjectError(f"an answer is 'approved' or 'rejected', not {answer!r}")
        _add(home() / "decisions.jsonl", row)
        write()
        return row


def _kind(line: str) -> str:
    hit = re.search(r"\.(volume|pan|send|on)\d*[=@]|: (cut|move|copy) |\+device (eq)\b", line)
    return next((part for part in hit.groups() if part), "other") if hit else "other"


def _checked(project: Project, said: Said, edits: list[Op]) -> list[str]:
    """The lines of an answer that the model could give: what the code would refuse is not taught."""
    if not said.tracks and not _tempo(said):
        raise ProjectError("the words name no track of this song")
    if edits in ([ASK_AMOUNT], [ASK_MEANING], [CANNOT]) or (len(edits) == 1 and edits[0] in _tempo(said)):
        return []
    made = lines_of(project, said, edits) if edits else None
    if made is None:
        raise ProjectError("these words do not say that edit: change the words, or pick another one")
    return made


def undo() -> str | None:
    """Take the last answer back. Answers the example's id, or None when there is none."""
    with _LOCK:
        decisions = _lines(home() / "decisions.jsonl")
        kept = list(_standing(decisions))
        if not kept:
            return None
        _add(
            home() / "decisions.jsonl", {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "answer": "undone", "id": kept[-1]}
        )
        write()
        return kept[-1]


def write() -> dict[str, int]:
    """The files that a training and a test read, made anew from the answers. An order that is worded like one of the
    test is not trained on, whatever session it is from."""
    good = [d for d in _standing(_lines(home() / "decisions.jsonl")).values() if d["answer"] == "approved"]
    tested = [d for d in good if d["held_out"]]
    asked = {(frozenset(wording(d["words"], d["names"])), d["edits"][0]["do"]) for d in tested}
    learnt = [
        d for d in good
        if not d["held_out"] and (frozenset(wording(d["words"], d["names"])), d["edits"][0]["do"]) not in asked
    ]  # fmt: skip
    files = {"train": learnt} | {f"test_{whose}": [d for d in tested if d["whose"] == whose] for whose in WHOSE}
    for name, rows in files.items():
        _put(home() / f"{name}.jsonl", ({"messages": d["messages"]} for d in rows))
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
    return {"approved": sum(d["answer"] == "approved" for d in standing), "rejected": sum(d["answer"] == "rejected" for d in standing),
            **counts, "left_out": _HELD["left"], "unclear": _HELD["unclear"], "trouble": next(iter(_TROUBLE), ""), "enough": ENOUGH, "in_a_row": row, "bar": IN_A_ROW}  # fmt: skip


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
            try:
                out: Row = {"lines": say.understood(song_of(item["mix"]), item["words"], model, first)}
            except (Unclear, CannotYet) as no:
                out = {"said": str(no)}
            _add(home() / "answers.jsonl", {"id": item["id"], "model": name, **out})
            n += 1
        return n
    except ProjectError as why:  # nobody is there, or a model that reads something else
        _TROUBLE[:] = [str(why)]
        return 0
    finally:
        _ASKING.release()
