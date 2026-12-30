"""What the model behind `zpkt daw chat` reads, and what its answer means (zpkt.daw.chat).

**It reads three things**: rules that are always the same (`RULES`), the song in one line a track (`told`), and the messages.
The song has its tempo, its bars, the names of its tracks, returns and master, and for each track its part, level, pan, sends
and the bars where it plays. No path, no device, no note and no sound is in it, and not the song's own name.

**It answers with edits**, one JSON object on a line, in the form of zpkt.daw.orders. An edit may name a rule in place of a
track ("every clap that plays in bars 33 to 64"): then `spread_out` finds the tracks. A quick model makes mistakes when it has
to go through a long song itself.

The words are those that scripts/time_agents.py found best on December 29, 2026 (there: "picks").
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from zpkt.daw import chat_ears, chat_hears, chat_kinds, orders, planlog, say, say_several, substitute
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.words import BAR

Row = dict[str, Any]
Edit = dict[str, Any]
SILENT = -200.0  # dB: a fader that is all the way down, where levels are compared
MOST_PARTS = 8  # questions that one message becomes
MOST_READINGS = 4  # meanings of one message that are offered
LONGEST = 80  # letters of the name of one
APART_FROM = 3  # sentences: a message with fewer is as quick in one question

FORMS = """The edits, each a JSON object ("by" is a change in dB, "to" a new value in dB; "bars" is [first, last], both included):
{"do":"level","track":T,"by":-2,"bars":[33,64]}  the fader. Or "to"
{"do":"pan","track":T,"side":"left","far":30,"bars":[33,64]}  far in %. side: left, right, center
{"do":"send","track":T,"return":R,"by":3,"bars":[33,64]}  more or less of an effect. Or "to"
{"do":"send_off","track":T,"return":R}
{"do":"eq","track":T,"band":"hp","hz":150,"bars":[33,64]}  band: hp, lp (no db); bell, ls, hs (low and high shelf) with "db"
{"do":"mute","track":T,"bars":[31,32]}  also "unmute"
{"do":"cut","track":T,"bars":[31,32]}  takes the clips out
{"do":"fade_in","track":T,"bars":[25,32]}  also "fade_out"
{"do":"fade","track":T,"from":-20,"to":-6,"bars":[25,32]}
{"do":"copy","track":T,"bars":[1,8],"goal":17}  goal: the bar it goes to. Also "move"
When the message is about a part of the song, every edit has the "bars" of that part. Leave "bars" out only when an edit is for the whole song."""
PICKS = """
A track that the message names goes by "track". For a group ("all hats", "whatever is loud") write "tracks" in place of it. The program
finds the tracks, so never list them yourself. "tracks" holds one or more of these, and a track has to fit them all:
"role":"clap"  "not_role":["kick","bass"]  (either takes one or a list)  "plays_in":[33,64]  "silent_in":[1,16]  "sends_to":"Reverb"  "not_sent_to":"Reverb"
"louder_than":-9.5  "quieter_than":"Sub"  (dB, or a track)  "left_over":30  "right_over":30  (more % to that side than this)
"but_not":["Kick","Sub"]  (names)  "leave_out":"quietest"  "only":"2 quietest"  (or loudest, of those that fit the rest)
Examples: {"do":"mute","tracks":{"role":"hats","plays_in":[33,64],"leave_out":"loudest"},"bars":[33,64]}
{"do":"pan","tracks":{"left_over":0,"silent_in":[1,16],"not_role":"vocal"},"side":"left","far":10}
"to" may be {"halfway":["Kick","Sub"]} or {"same_as":"Kick"}. pan may have "far_by":10, for further out on its own side, and no "side"."""
RULES = f"""You edit a song for the person who makes it. Answer with the edits, one JSON object on each line. Write no other words, except one short sentence
when there is no edit to make, or when a part of the message can't be made.
Use the song's own names for tracks and returns. The song's sections have no names here. When the message names one, use the bars
that the person gave for it earlier. When they gave none, make no edit and ask which bars it has.
If the message says what to change, make exactly those edits, in its order, with its numbers, and no others. Make them also on a track that is not heard.
When a part of it can't be made, for example because the song has no such track, make the others, and then name that part in your sentence. Never leave a part
out without a word.
If it is vague, choose 1 to 5 small edits that do what the person wants, the most important first. Small is 1 to 4 dB.
If it is a question, or these edits can't do it, make no edit and answer in one short sentence.
Edits that you have made stay made. The song is shown as it is now, with them in it. To take one back or to correct it, send the edit that gets from
the song as it is now to what the person wants. "by" counts from now: "down 2 dB" is "by":-2, also when an earlier message said the same.
"bars" after a track are those where it is heard. NOT HEARD: it makes no sound now, for the reason that is given. When the message is vague, choose
tracks that are heard in the bars that it is about, and don't switch on what is muted. When nothing is heard there, make no edit and say so.
Now and then a message has two or more meanings here that sound different: "unmute the kick", when one track is named kick and three
others make the real kick, or "bring the vocals back", when they are muted and also turned down. Then choose nothing in silence. Send each
meaning, 2 to 4 of them, your best guess first. Before the edits of each, write one line that says in a few words what it does, with the
tracks: {{"do":"reading","says":"unmute the 4x4 kick, three tracks"}}. The person hears them and picks one. Where one meaning is plain, make only
its edits and write no such line. That is nearly always so. Another amount, or another way to get the same, is no other meaning.
When a message ends with "YOUR PART:", others do the other parts of it at this moment. Make only the edits of your part. Read the
whole message first: when another part corrects yours or takes it back, make what is right in the end, or nothing.
When a message ends with "YOUR WAY:", the person will hear several versions. Make one, and go about it in that way.

{FORMS}{PICKS}"""
WAYS = (  # how the versions of a vague message differ: each goes about it in another way
    "with levels, the plainest way to get what the person wants",
    "with effects, width or EQ more than with levels",
    "by what plays when: mutes, cuts and fades more than levels",
)
OPTION = (
    "make only option {n} of the {many} that the message asks for. Each option is another one, and others make those"
)
KINDS = {"level", "pan", "send", "send_off", "eq", "mute", "unmute", "cut", "fade", "fade_in", "fade_out", "copy", "move"}  # fmt: skip
NAMES = ("do", "track", "tracks", "return", "by", "to", "from", "side", "far", "far_by", "hz", "db", "band", "goal", "bars")  # fmt: skip


# ---- the song ----------------------------------------------------------------------------------------------------------


def state(project: Project) -> Row:
    """The song as `told` and `spread_out` take it. A track whose name doesn't say what it is has the part "other". "heard"
    are the bars where a track is heard, "hush" says why it never is, and "empty" that nothing could be (zpkt.daw.chat_ears)."""
    song = planlog.state(project)
    for t, ears in zip(song["tracks"], chat_ears.heard(project), strict=True):
        t["role"] = t.get("role") or "other"
        t["heard"], t["hush"], t["empty"] = chat_ears.spans(ears["bars"]), ears["why"], ears["empty"]
    for t, names in zip(song["tracks"], substitute.plugs(project), strict=True):
        t["plugs"] = names  # for zpkt.daw.chat_knobs. `told` leaves them out: they stay on this machine
    for t, track in zip(song["tracks"], project.tracks, strict=True):
        if "was" in track:
            t["was"] = track["was"]  # for zpkt.daw.chat_tracks
    return song


def told(song: Row) -> str:
    """The song in one line a track, so that no question is needed to look at it."""
    returns = [t["name"] for t in song["tracks"] if t["kind"] == "return"]
    main = next((t["name"] for t in song["tracks"] if t["kind"] == "main"), "Main")
    out = [f"SONG: {song['tempo']:g} BPM, {song['bars']} bars",
           f"RETURNS: {', '.join(returns) or 'none'}. The master is {main}.", "TRACKS:"]  # fmt: skip
    for t in song["tracks"]:
        if t["kind"] in ("return", "main"):
            continue
        level = "silent" if t["db"] is None else f"{t['db']:g} dB"
        side = f", pan {abs(t['pan']) * 100:.0f}% {'left' if t['pan'] < 0 else 'right'}" if t["pan"] else ""
        sent = "".join(f", {name} {db:g}" for name, db in zip(returns, t["sends"], strict=False) if _sent(db))
        part = "group of tracks" if t["kind"] == "group" else t["role"]
        into = f", in {t['into']}" if t.get("into") not in (None, "main", "none") else ""
        moves = "".join(f", {name}" for name in _moving(t))
        hush = f", NOT HEARD ({t['hush']})" if t["hush"] else ""
        there = t.get("plays") if hush else t["heard"]
        bars = ", bars " + " ".join(f"{a}-{b}" for a, b in there[: planlog.SPANS]) if there else ""
        out.append(f"{t['name']} ({part}): {level}{side}{sent}{into}{moves}{hush}{bars}")
    return "\n".join(out)


def _moving(track: Row) -> list[str]:
    what = {"volume": "its level moves", "pan": "its pan moves", "on": "muted in some bars"}
    return [what[name] for name in what if name in (track.get("moves") or [])]


SPAN = re.compile(r"\b(\d+)\s*(?:-|\u2013|to|through|until)\s*(\d+)\b")
MOST_NAMES = 24


def ears_of(message: str, song: Row, more: Sequence[tuple[int, int]] = ()) -> str:
    """What is heard in the bars that the message names: a quick model overlooks it in a long list."""
    out = list[str]()
    for a, b in [*SPAN.findall(message), *more]:
        first, last = int(a), int(b)
        if 1 <= first <= last <= song["bars"]:
            names = chat_ears.at(song, first, last)
            rest = f" and {len(names) - MOST_NAMES} more" if len(names) > MOST_NAMES else ""
            out.append(f"Heard in bars {first} to {last}: {', '.join(names[:MOST_NAMES]) or 'nothing'}{rest}.")
    return "\n".join(dict.fromkeys(out))


PART = (
    r"pre-?chorus|chorus|verse|bridge|break(?:down)?|drop|build(?:-?up)?|hook|intro|outro|interlude|solo|groove|ending"
)
NTH = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}
_PART = rf"(?:(?P<nth>{'|'.join(NTH)})\s+)?(?P<part>{PART})(?:\s+(?P<n>\d)(?!\s*(?:-|–|to|db)))?"
_BARS = r"(?P<a>\d+)\s*(?:-|–|to|through|until)\s*(?P<b>\d+)(?!\s*(?:\.\d|db|hz|k\b|%|ms|bpm))"
NAMED = (  # "the drop is bars 33 to 64", "intro 1-16, second drop: 97-128", "bars 33 to 64 are the drop"
    re.compile(
        rf"\b{_PART}\s*(?:(?:is|are|=|:|,|\(|runs?|goes|lasts)\s*)?(?:(?:from|in|at|over)\s+)?bars?\s+{_BARS}", re.I
    ),
    re.compile(rf"\b{_PART}\s*(?:(?:is|=|:|\()\s*)?{_BARS}", re.I),
    re.compile(rf"\bbars?\s+{_BARS}\s*(?:is|are|=|:|\()\s*(?:the\s+|my\s+)?{_PART}\b", re.I),
)


def parts_named(text: str, bars: int) -> dict[str, tuple[int, int]]:
    """The parts of the song whose bars this message tells: {"drop 2": (97, 128)}."""
    out = dict[str, tuple[int, int]]()
    for rule in NAMED:
        for m in rule.finditer(text):
            first, last, n = int(m["a"]), int(m["b"]), m["n"] or NTH.get((m["nth"] or "").lower())
            if 1 <= first < last <= bars:
                out.setdefault(f"{m['part'].lower()}{f' {n}' if n else ''}", (first, last))
    return out


def places_of(message: str, song: Row) -> list[tuple[str, tuple[int, int]]]:
    """The parts of the song that this message is about, each with the bars that the person gave for it some time ago."""
    from zpkt.daw import chat_checks

    held = {name: (a, b) for name, (a, b) in (song.get("sections") or {}).items()}
    if not held or parts_named(message, song["bars"]):
        return []
    meant = say_several.Message(chat_checks.song_of(song), message).sections
    return [(name, span) for name, span in held.items() if span in meant]


def question(message: str, before: Sequence[Row], song: Row | None = None) -> list[tuple[str, str]]:
    """The earlier messages with what came of them, and then this one. `before`: {"message", "edits", "said"} each."""
    out = list[tuple[str, str]]()
    for row in before:
        out += [
            ("user", row["message"]),
            ("assistant", _came_of(row)),
        ]
    places = places_of(message, song) if song else []
    heard = ears_of(message, song, [span for _name, span in places]) if song else ""
    ears = "\n".join([*(f"The {name} is bars {a} to {b}." for name, (a, b) in places), *([heard] if heard else [])])
    return [*out, ("user", f"{message}\n({ears})" if ears else message)]


MOST_CLIPS = 12  # clips that are told of one track
MOST_TRACKS = 8  # tracks whose clips are told


def short_beat(x: float) -> str:
    return f"{round(x, 3):g}"


def bar_and_beat(beat: float) -> tuple[int, float]:
    """A beat of the song as bar and beat, both from 1."""
    beat = round(beat, 3)
    bar = int(beat // BAR)
    return bar + 1, round(beat - bar * BAR + 1, 3)


def clips_told(project: Project, name: str) -> str:
    """Where the clips of a track begin and end: "Vox: [1,1] to [8,1.19], [69,1] to the end of bar 76". Of many the first and
    the last ones."""
    track = next(t for t in project.tracks if t["name"] == name)
    some = [
        (clip["start"], clip["end"])
        for clip in sorted(track["clips"], key=lambda clip: clip["start"])
        if not clip.get("off")
    ]

    def one(begin: float, end: float) -> str:
        (bar, beat), (to, its) = bar_and_beat(begin), bar_and_beat(end)
        until = f"the end of bar {to - 1}" if its == 1 else f"[{to},{short_beat(its)}]"
        return f"[{bar},{short_beat(beat)}] to {until}"

    if len(some) > MOST_CLIPS:
        few = MOST_CLIPS // 2
        told = [*(one(*c) for c in some[:few]), f"{len(some) - 2 * few} more", *(one(*c) for c in some[-few:])]
    else:
        told = [one(*c) for c in some]
    return f"{name}: {', '.join(told) or 'no clips'}"


def clips_of(message: str, project: Project, song: Row) -> str:
    """Where the clips are, for the tracks that the message is about: those that it names, or else those of the last edit. If there
    are neither, those that are heard with a clip in its bars."""
    from zpkt.daw import chat_checks

    kinds = {t["name"]: t["kind"] for t in song["tracks"]}
    said = say_several.Message(chat_checks.song_of(song), message)
    named = [  # "starting" is no slip for a track called Strings
        name
        for a, b, some in said.hits
        for name in some
        if kinds.get(name) in ("audio", "midi", "group") and not said.text[a:b].lower().startswith("start")
    ]
    names = list[str]()
    for name in named or [name for name in song.get("lately") or [] if name in kinds]:
        names += members(song, name) if kinds[name] == "group" else [name]
    if not names and not re.search(r"\bclips?\b|\bcopies\b", message, re.I):
        return ""  # all of a part of the song: the bars are enough for that
    if not names:
        spans = [(int(a), int(b)) for a, b in SPAN.findall(message)]
        spans += [(int(a), int(a)) for a in re.findall(r"\b(?:bar|measure) (\d+)\b", message, re.I)]
        first, last = next(((a, b) for a, b in spans if 1 <= a <= b), (1, song["bars"]))
        names = [
            t["name"] for t in song["tracks"] if t["heard"] and chat_ears.within(t.get("plays") or [], first, last)
        ]
    names = [name for name in dict.fromkeys(names) if kinds[name] in ("audio", "midi")]
    lines = [clips_told(project, name) for name in names[:MOST_TRACKS]]
    more = [f"and {len(names) - MOST_TRACKS} more tracks with clips"] if len(names) > MOST_TRACKS else []
    return "\n".join(["THE CLIPS now, each from [bar, beat] to where it ends:", *(lines or ["none"]), *more])


def _written(edits: Sequence[Edit]) -> str:
    return "\n".join(json.dumps(plainly(chat_kinds.told(edit)), ensure_ascii=False) for edit in edits)


NO_CHANGE = re.compile(  # what the sound said of an edit, which stays here
    r"Bars? \d+(?: to \d+)? (?:(?:is|are) silent, before and after|sounds? the same as before)\.", re.I
)


def _came_of(row: Row) -> str:
    """The answer to an earlier message, and which of it is in the song, so that "like C, but less" is understood."""
    kept = row.get("kept")
    if row.get("solos"):
        return "(The person listened to tracks alone. Nothing was changed.)"
    if row.get("here"):  # what was measured stays here
        back = "\n(The person took this back.)" if row["edits"] and kept == "before" else ""
        return chat_hears.left_here(row["edits"]) + back
    if versions := row.get("versions"):
        named = [f"Version {v['name']}{f' ({its})' if (its := v.get('says')) else ''}" for v in versions]
        each = "\n".join(f"{name}:\n{_written(v['edits'])}" for name, v in zip(named, versions, strict=True))
        made = f"The person took {kept}, and it is made." if kept not in ("", "now") else "None of them is made."
        return f"(Offered to choose from. {made})\n{each}"
    if row["edits"] and kept == "before":
        return f"{_written(row['edits'])}\n(The person took this back. The song is as it was before.)"
    why = NO_CHANGE.sub("", row.get("silent") or "").strip() if row["edits"] else ""
    told = f"\n(Nobody hears that. {why})" if why else ""
    return _written(row["edits"]) + told or row["said"] or "(nothing was changed)"


def plainly(edit: Edit) -> Edit:
    """An edit as the model writes it: it has no word for a unit."""
    return {k: v for k, v in edit.items() if k != "unit"}


def sentences(message: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+|;\s+|\n+", message) if part.strip()]


def parts_of(message: str) -> list[str]:
    """A long message as the parts that are asked about side by side, which halves the wait. Neighbours stay together where
    there are too many. A short message is one part."""
    some = sentences(message)
    if len(some) < APART_FROM:
        return [message]
    n, most = len(some), min(len(some), MOST_PARTS)
    return ["; ".join(some[n * i // most : n * (i + 1) // most]) for i in range(most)]


# ---- the answer --------------------------------------------------------------------------------------------------------


def _both(pairs: list[tuple[str, Any]]) -> Row:
    """A rule that says "not_role" twice means both of them."""
    out = Row()
    for key, value in pairs:
        twice = key in out and key in ("role", "not_role", "but_not", "sends_to", "not_sent_to")
        out[key] = [*_many(out[key]), *_many(value)] if twice else value
    return out


def read(answer: str) -> tuple[list[Edit], str, list[str]]:
    """The edits of an answer, its other words, and the pieces that look like an edit and can't be read. Those are told: an
    edit that is lost in silence is worse than none."""
    found, words, broken, at = list[Edit](), "", list[str](), 0
    decoder = json.JSONDecoder(object_pairs_hook=_both)
    while (start := answer.find("{", at)) >= 0:
        words += answer[at:start]
        try:
            value, at = decoder.raw_decode(answer, start)
        except ValueError:
            end = answer.find("\n", start)
            at = len(answer) if end < 0 else end
            broken.append(answer[start:at].strip()[:200])
            continue
        some = value.get("edits") if isinstance(value.get("edits"), list) else [value]
        for one in some or []:
            if isinstance(one, dict) and "do" in one:
                found.append(one)
            else:
                broken.append(json.dumps(one, ensure_ascii=False)[:200])
    words = re.sub(r"```\w*|(?<![^\s\[,])[\[\],]+(?![^\s\],])", " ", words + answer[at:])  # of a list or a code block
    return found, " ".join(words.split()), broken


READING = re.compile(r"""\{\s*"do"\s*:\s*"reading\"""")


def readings(texts: Sequence[str]) -> list[tuple[str, list[str]]]:
    """What a message can mean, the best guess first: what each does, in the model's words, and the answers with its edits
    alone. Mostly there is one, and it has no words. What stands before the first belongs to each. Where a long message was
    asked about in parts, only one part is taken in several ways."""
    each = [_apart(text) for text in texts]
    at = next((n for n, some in enumerate(each) if len(some) > 1), 0)
    first = [some[0][1] for some in each]
    return [(says, [*first[:at], text, *first[at + 1 :]]) for says, text in (each[at] if each else [])] or [("", [])]


def _apart(text: str) -> list[tuple[str, str]]:
    decoder, marks = json.JSONDecoder(), list[tuple[int, int, str, str]]()
    for found in READING.finditer(text):
        try:
            value, end = decoder.raw_decode(text, found.start())
        except ValueError:
            continue
        its = "\n".join(json.dumps(edit) for edit in _many(value.get("edits") or []))  # some put the edits into it
        marks.append((found.start(), end, " ".join(str(value.get("says") or "").split())[:LONGEST].rstrip(" ."), its))
    if not marks:
        return [("", text)]
    ends = [*(start for start, *_ in marks[1:]), len(text)]
    return [
        (says, f"{text[: marks[0][0]]}{its}\n{text[end:until]}")
        for (_start, end, says, its), until in zip(marks, ends, strict=True)
    ][:MOST_READINGS]


def _mended(raw: Edit) -> Edit:
    """Some hosts break the names of fields: "hz drum" for "hz", "goal:" for "goal". A name that only begins with that of a
    field is taken for it, when that field isn't there."""
    out = Edit()
    for key, value in raw.items():
        close = max((name for name in NAMES if key.startswith(name)), key=len, default=key)
        out[close if key not in NAMES and close not in raw else key] = value
    return out


class Never(ProjectError):
    """This song or zpkt daw doesn't have it, so asking another model is no use."""


def edits_of(raw: Edit, song: Row) -> list[Edit]:
    """What the model wrote as edits that are complete, one for each track that is meant. Raises `ProjectError` with what
    is wrong."""
    try:
        if raw.get("do") not in KINDS:
            raise Never(f"there is no edit {raw.get('do')!r}")
        if isinstance(names := raw.get("tracks"), list) and all(isinstance(name, str) for name in names):
            one = {k: v for k, v in raw.items() if k != "tracks"}  # it lists them, though it was told to give a rule
            return [edit for name in dict.fromkeys(names) for edit in edits_of({**one, "track": name}, song)]
        return [part for one in spread_out(_mended(raw), song) for part in _of_a_bus(_complete(one, song), song)]
    except Never:
        raise
    except (KeyError, ValueError, TypeError, IndexError, AttributeError) as why:
        raise ProjectError(f"{why}") from None


def members(song: Row, bus: str) -> list[str]:
    """The tracks that play into a bus, also by way of another one."""
    rows = {t["name"]: t for t in song["tracks"]}

    def inside(name: str | None) -> bool:
        seen = set[str]()
        while name and name in rows and name not in seen:
            seen.add(name)
            if (name := rows[name].get("into")) == bus:
                return True
        return False

    return [name for name in rows if inside(name)]


def _of_a_bus(edit: Edit, song: Row) -> list[Edit]:
    """A bus has no clips. So where one is to be copied, moved or cut, it is done with each track that plays into it there."""
    rows = {t["name"]: t for t in song["tracks"]}
    if edit["do"] not in ("copy", "move", "cut") or rows.get(edit["track"], {}).get("kind") != "group":
        return [edit]
    first, last = edit.get("bars") or (1, song["bars"])
    inside = members(song, edit["track"])
    some = [name for name in inside if chat_ears.within(rows[name].get("plays") or [], first, last)]
    return [{**edit, "track": name} for name in some] or [edit]


def _complete(raw: Edit, song: Row) -> Edit:
    must, may = orders.FIELDS[raw["do"]]  # some models fill every field in, those of other edits too
    one = {k: v for k, v in raw.items() if k in {"do"} | must | may and v is not None and v not in ("", [])}
    if one["do"] == "eq" and one.get("bars") == [1, song["bars"]]:
        del one["bars"]  # what rings on after the last bar has it too
    if one["do"] == "pan" and isinstance(one.get("far"), int | float):
        one |= {"far": abs(one["far"]), "unit": "%"} if one["far"] else {"side": "center"}
    if one["do"] == "pan" and one.get("side") == "center":
        one = {k: v for k, v in one.items() if k not in ("far", "unit")}
    if one["do"] == "send":
        one["unit"] = "db"
    if "track" in one and sum(t["name"] == one["track"] for t in song["tracks"]) > 1:
        raise ProjectError(f"two tracks are called {one['track']}, so nobody knows which one is meant")
    return orders.checked(one, song)


# ---- a rule in place of a track ------------------------------------------------------------------------------------------

RULE = {"role", "not_role", "plays_in", "silent_in", "left_over", "right_over", "louder_than", "quieter_than", "sends_to",
        "not_sent_to", "but_not", "leave_out", "only"}  # fmt: skip


def _many(what: Any) -> list[Any]:
    return [] if what is None else what if isinstance(what, list) else [what]


def _db(track: Row) -> float:
    return SILENT if track["db"] is None else float(track["db"])


def _sent(db: float | None) -> bool:
    return db is not None and db > -60  # what is lower nobody hears


def _loud(what: Any, song: Row) -> float:
    """A loudness: a number, or the name of the track that has it."""
    if not isinstance(what, str):
        return float(what)
    found = [t for t in song["tracks"] if t["name"] == what]
    if len(found) != 1:
        raise ProjectError(f"this song has {'no' if not found else 'more than one'} track {what!r}")
    return _db(found[0])


def _plays(track: Row, bars: Sequence[int]) -> bool:
    return chat_ears.within(track.get("plays") or track["heard"], bars[0], bars[1])


def picked(who: Row, song: Row) -> list[Row]:
    """The tracks that fit all that `who` says. A group is none of them: its members are, and it would count them twice."""
    if wrong := who.keys() - RULE:
        raise ProjectError(f"tracks can't be picked by {', '.join(sorted(wrong))}")
    returns = [t["name"] for t in song["tracks"] if t["kind"] == "return"]
    but, ends = _many(who.get("not_role"))[:], _many(who.get("leave_out"))[:]
    for one in _many(who.get("but_not")):  # some write an end or a role in here
        (ends if one in ("quietest", "loudest") else but).extend(
            _many(one.get("role") if isinstance(one, dict) else one)
        )

    def sent(track: Row, name: str) -> bool:
        return _sent(track["sends"][returns.index(name)])

    out = [
        t for t in song["tracks"]
        if t["kind"] in ("audio", "midi")
        and (not who.get("role") or t["role"] in _many(who["role"]))
        and not {t["name"], t["role"]} & set(but)
        and ("plays_in" not in who or _plays(t, who["plays_in"]))
        and ("silent_in" not in who or not _plays(t, who["silent_in"]))
        and ("left_over" not in who or t["pan"] * 100 < -abs(who["left_over"]))
        and ("right_over" not in who or t["pan"] * 100 > abs(who["right_over"]))
        and ("louder_than" not in who or _db(t) > _loud(who["louder_than"], song))
        and ("quieter_than" not in who or _db(t) < _loud(who["quieter_than"], song))
        and all(sent(t, name) for name in _many(who.get("sends_to")))
        and not any(sent(t, name) for name in _many(who.get("not_sent_to")))
    ]  # fmt: skip
    for end in ends:
        out = _ends_of(out, end, False)
    return _ends_of(out, who["only"], True) if who.get("only") else out


def _ends_of(tracks: list[Row], what: str, these: bool) -> list[Row]:
    """Only the "loudest" or "2 quietest" of some tracks, or all but `these`."""
    number, _, end = what.rpartition(" ")
    if end not in ("quietest", "loudest"):
        raise ProjectError(f"{what!r} is neither quietest nor loudest")
    chosen = sorted(tracks, key=_db, reverse=end == "loudest")[: int(number or 1)]
    return [t for t in tracks if (t in chosen) == these]


def _named(name: str, song: Row) -> list[Row]:
    exact = [t for t in song["tracks"] if t["name"] == name][:1]
    near = [t for t in song["tracks"] if t["name"].strip().lower() == name.strip().lower()]
    was = [t for t in song["tracks"] if str(t.get("was") or "").strip().lower() == name.strip().lower()]
    return exact or next((some for some in (near, was) if len(some) == 1), [])


def _nobody(who: Any) -> str:
    role = who.get("role") if isinstance(who, dict) else None
    if role and set(who) == {"role"}:
        return f"no track is called like {' or '.join(map(str, _many(role)))}"
    return "no track is like that"


def spread_out(edit: Edit, song: Row) -> list[Edit]:
    """One edit for each track that is meant, with plain numbers."""
    plain = {k: v for k, v in edit.items() if k not in ("tracks", "far_by")}
    if isinstance(goal := plain.get("to"), dict):
        names = goal.get("halfway") or [goal.get("same_as")]
        plain["to"] = round(sum(_loud(name, song) for name in names) / len(names), 2)
    who = picked(edit["tracks"], song) if "tracks" in edit else _named(str(edit.get("track")), song)
    if not who:
        raise Never(_nobody(edit["tracks"]) if "tracks" in edit else f"this song has no track {edit.get('track')!r}")
    out = list[Edit]()
    for t in who:
        one = {**plain, "track": t["name"]}
        if "far_by" in edit:
            one |= {"side": "left" if t["pan"] < 0 else "right", "far": round(abs(t["pan"]) * 100 + edit["far_by"], 1)}
        out.append(one)
    return out


# ---- in a person's words -------------------------------------------------------------------------------------------------


def in_words(made: Sequence[Edit], before: Row, after: Row, short: bool = False) -> list[str]:
    """What was changed, a line for each thing, told from the edits themselves and never from what the model says of them.
    The same thing done to several tracks is one line. A new level is told as it is in the song now. `short`: many tracks are only
    counted."""
    groups = dict[str, list[Edit]]()
    for edit in made:
        groups.setdefault(json.dumps({**edit, "track": ""}, sort_keys=True), []).append(edit)
    return [_line(some, before, after, short) for some in groups.values()]


def _line(some: Sequence[Edit], before: Row, after: Row, short: bool) -> str:
    names = list(dict.fromkeys(edit["track"] for edit in some))
    if len(names) > 1:
        who = chat_ears.listed(names) if len(names) <= chat_ears.FEW or not short else f"{len(names)} tracks"
        return in_plain({**some[0], "track": who})
    edit, then = some[0], ""
    if edit["do"] == "level" and "bars" not in edit and "by" in edit:
        was, now = (
            next((t for t in song["tracks"] if t["name"] == names[0]), {"db": None}) for song in (before, after)
        )
        if None not in (was["db"], now["db"]) and "volume" not in (now.get("moves") or []):
            then = f" ({was['db']:g} to {now['db']:g} dB)"
    return in_plain(edit) + then


def in_plain(edit: Edit) -> str:
    return chat_kinds.plain(edit) or orders.plain(edit)


def whole(edit: Edit, project: Project) -> Edit:
    """An edit of zpkt.daw.say_several, complete: clips are cut from a bar to a bar."""
    if edit["do"] != "cut" or edit.get("bars"):
        return edit
    return {**edit, "bars": [1, planlog.state(project)["bars"]]}


def place_of(made: Sequence[Edit], song: Row, last: Sequence[int] | None) -> tuple[int, int]:
    """The bars to listen to, first and last: from the first changed bar in which an edited track is heard. An edit of the
    whole song is heard where the last one was, if the track is heard there, so that a person hears "a bit less" at the
    same place. Else where it is heard for the longest."""
    ears = {t["name"]: t["heard"] for t in song["tracks"]}
    places = [
        (edit["track"], *((edit["goal"], edit["goal"] + edit["bars"][1] - edit["bars"][0]) if "goal" in edit else edit["bars"]))
        for edit in made if edit.get("bars")
    ]  # fmt: skip
    found = [
        (max(a, first), min(b, end)) for name, first, end in places for a, b in ears.get(name, []) if a <= end and first <= b
    ]  # fmt: skip
    if found:
        return min(found)
    whole = [span for edit in made if not edit.get("bars") for span in ears.get(edit["track"], [])]
    if last and any(a <= last[0] <= b for a, b in whole):
        return last[0], last[0] + 1
    if whole:
        first = busiest(song) if len(whole) == 1 and whole[0] == [1, song["bars"]] else 0
        first = first or max(whole, key=lambda span: span[1] - span[0])[0]
        return first, first + 1
    if places:  # nobody hears it, and that is said
        return places[0][1], places[0][2]
    return (last[0], last[0] + 1) if last else (busiest(song) or 1, (busiest(song) or 1) + 1)


MOST_LISTENED = 8  # bars that a card plays at most, where the person listens to so many


def listened(here: Any, song_bars: int) -> tuple[int, int] | None:
    """The bars that the person hears, as the page tells them: {"bars": [first, last] that go round, "at": the bar that plays}.
    Of a long stretch it is the four bars around the one that plays. None: nothing is played yet."""
    try:
        first, last = (int(bar) for bar in here["bars"])
        if last - first >= MOST_LISTENED:
            first = (int(here["at"]) - 1) // 4 * 4 + 1
            last = first + 3
    except (KeyError, TypeError, ValueError):
        return None
    last = min(last, song_bars)
    return (first, last) if 1 <= first <= last else None


def heard_in(made: Sequence[Edit], songs: Sequence[Row], here: tuple[int, int]) -> bool:
    """Does one of these edits change a track that is heard in these bars, in one of these songs (before and after)?"""
    for edit in made:
        first, last = edit.get("bars") or here
        if "goal" in edit:
            first, last = edit["goal"], edit["goal"] + last - first
        first, last = max(first, here[0]), min(last, here[1])
        its = [t["heard"] for song in songs for t in song["tracks"] if t["name"] == edit["track"]]
        if first <= last and any(chat_ears.within(heard, first, last) for heard in its):
            return True
    return False


def for_all(
    some: Sequence[Sequence[Edit]], songs: Sequence[Row], here: tuple[int, int] | None
) -> tuple[int, int] | None:
    """The bars in which each of these meanings is heard: those that the person hears, or else the four or eight in which each has
    the most. None: there are no such bars. `songs`: before, and after each."""
    if here and all(heard_in(edits, songs, here) for edits in some):
        return here
    last = max(song["bars"] for song in songs)
    each = [[heard_in(edits, songs, (bar, bar)) for bar in range(1, last + 1)] for edits in some]
    for long in (4, 8):
        least = [min(sum(bars[at : at + long]) for bars in each) for at in range(max(1, last - long + 1))]
        if (most := max(least)) >= long / 4:
            first = least.index(most) + 1
            return first, min(first + long - 1, last)
    return None


def for_a_round(made: Sequence[Edit], song: Row, place: tuple[int, int], most: int) -> tuple[int, int]:
    """`place` for several versions. An edit of the whole song is heard for longer, as far as its track goes on."""
    whole = {edit["track"] for edit in made if not edit.get("bars")}
    ends = [b for t in song["tracks"] if t["name"] in whole for a, b in t["heard"] if a <= place[0] <= b]
    return place[0], max(place[1], min(max(ends, default=0), place[0] + most - 1))


def busiest(song: Row) -> int:
    """The bar from which the most tracks are heard."""
    every = [span for t in song["tracks"] if t.get("plays") for span in t["heard"]]
    return max(sorted({a for a, _b in every}), key=lambda bar: sum(a <= bar <= b for a, b in every), default=0)


def tried(project: Project, made: Sequence[Edit]) -> tuple[Project, list[str]]:
    """The song with one more edit, and its lines. The song that was given stays as it is."""
    from zpkt.daw import edits

    lines = list[str]()
    for edit in made:
        some = chat_kinds.lines(project, edit)
        some = say.lines(project, [orders.step_of(edit)]) if some is None else some
        project = edits.apply(project, some)
        lines += some
    return project, lines
