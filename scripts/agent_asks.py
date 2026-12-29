"""Which answers to a message are right, and messages of any size that come with their right answer (scripts/time_agents.py).

Two edits are the same when they sound the same. "-2 dB in the second drop" and "-2 dB in the whole song" are one thing for a
track that only plays in the second drop. So an edit counts in the bars where its track plays.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from typing import Any

Row = dict[str, Any]
Edit = dict[str, Any]
Heard = dict[tuple[Any, ...], frozenset[int]]
EVERYWHERE = frozenset[int]()  # of an edit whose bars are part of what it is


def played(track: Row, bars: Sequence[int] | None) -> frozenset[int]:
    first, last = bars or (1, 9999)
    return frozenset(n for a, b in track["plays"] for n in range(max(a, first), min(b, last) + 1))


def heard(edits: Sequence[Edit], mix: Row) -> Heard:
    """What these edits do, and in which bars it is heard. Two that do the same in different bars are one here."""
    tracks, out = {t["name"]: t for t in mix["tracks"]}, Heard()
    returns = [t["name"] for t in mix["tracks"] if t["kind"] == "return"]
    for edit in edits:
        track, do, where = tracks[edit["track"]], edit["do"], EVERYWHERE
        what: tuple[Any, ...]
        if do == "level":
            what = ("level", round(edit["to"] - track["db"] if "to" in edit else edit["by"], 2))
        elif do == "send":
            was = track["sends"][returns.index(edit["return"])]
            if was <= -60 and edit.get("to", -60) <= -60 and edit.get("by", 0) <= 0:
                continue  # less of what it doesn't have
            what = ("send", edit["return"], round(edit["to"] - was if "to" in edit else edit["by"], 2))
        elif do == "pan":
            side = {"left": -1, "right": 1, "center": 0}[edit["side"]]
            what = ("pan", round(side * edit.get("far", 0), 1))
        elif do in ("mute", "cut"):
            what = ("silent",)
        elif do == "eq":
            what = ("eq", edit["band"], round(edit["hz"]), edit.get("db", 0))
        else:
            what = (do, *(str(edit.get(k)) for k in ("return", "from", "to", "goal", "bars")))
        if (do in ("level", "send") and not what[-1]) or (do == "pan" and what[1] == round(track["pan"] * 100, 1)):
            continue  # it is so already
        if do in ("level", "send", "pan", "mute", "cut"):
            where = played(track, edit.get("bars")) if track["kind"] == "audio" else EVERYWHERE
            if track["kind"] == "audio" and not where:
                continue  # nobody hears it
        out[(track["name"], *what)] = out.get((track["name"], *what), EVERYWHERE) | where
    return out


def each_way(entry: Edit | list[Edit]) -> list[Edit]:
    """An entry of `want` is one edit, or a list of edits that are all right."""
    return entry if isinstance(entry, list) else [entry]


def after_copies(mix: Row, ask: Row) -> Row:
    """The song as it is once the parts are copied that the message wants copied: they play there too."""
    copies = [edit for entry in ask["want"] for edit in each_way(entry) if edit["do"] in ("copy", "move")]
    if not copies:
        return mix
    tracks = list[Row]()
    for track in mix["tracks"]:
        new = [[c["goal"], c["goal"] + c["bars"][1] - c["bars"][0]] for c in copies if c["track"] == track["name"]]
        tracks.append({**track, "plays": [*track.get("plays", []), *new]})
    return {**mix, "tracks": tracks}


def fits(made: Sequence[Edit], ask: Row, mix: Row) -> bool:
    """Do these edits sound like what was asked for, nothing less and nothing more?"""
    mix = after_copies(mix, ask)
    left = heard(made, mix)
    for entry in ask["want"]:
        ways = [item for right in each_way(entry) for item in heard([right], mix).items()]
        for what, where in sorted(
            ways, key=lambda way: -len(way[1])
        ):  # the one that explains the most of what was made
            if what in left and where <= left[what]:
                rest = left.pop(what) - where
                if rest:
                    left[what] = rest
                break
        else:
            if ways:
                return False
    return not left


def after(mix: Row, before: Sequence[Row]) -> Row:
    """The song once the edits of the messages before this one are made: its levels, sends and places. What an edit did in some
    bars only is not in here, since a song is told without it."""
    out = {**mix, "tracks": [{**t, "sends": [*t["sends"]]} for t in mix["tracks"]]}
    tracks = {t["name"]: t for t in out["tracks"]}
    returns = [t["name"] for t in mix["tracks"] if t["kind"] == "return"]
    for edit in (edit for row in before for edit in row["made"] if "bars" not in edit):
        track = tracks[edit["track"]]
        if edit["do"] == "level":
            track["db"] = edit["to"] if "to" in edit else round(track["db"] + edit["by"], 2)
        elif edit["do"] == "send":
            n = returns.index(edit["return"])
            track["sends"][n] = edit["to"] if "to" in edit else round(track["sends"][n] + edit["by"], 2)
        elif edit["do"] == "pan":
            track["pan"] = {"left": -1, "right": 1, "center": 0}[edit["side"]] * edit.get("far", 0) / 100
    return out


def is_part(made: Edit, ask: Row, mix: Row) -> bool:
    """Is this edit by itself one of those that were asked for?"""
    mix = after_copies(mix, ask)
    mine = heard([made], mix)
    for entry in (entry for answer in (ask["want"], *ask.get("also", [])) for entry in answer):
        for right in each_way(entry):
            theirs = heard([right], mix)
            if mine and all(what in theirs and where <= theirs[what] for what, where in mine.items()):
                return True
    return False


# ---- edits that say which tracks, and not their names ----------------------------------------------------------------------------


def loud(what: Any, mix: Row) -> float:
    """A loudness: a number, or the name of the track that has it."""
    return next(float(t["db"]) for t in mix["tracks"] if t["name"] == what) if isinstance(what, str) else float(what)


RULE = {"role", "not_role", "plays_in", "silent_in", "left_over", "right_over", "louder_than", "quieter_than", "sends_to", "not_sent_to",
        "but_not", "leave_out", "only"}  # fmt: skip


def many(what: Any) -> list[Any]:
    return [] if what is None else what if isinstance(what, list) else [what]


def picked(who: Row, mix: Row) -> list[Row]:
    """The tracks that fit all that `who` says. Whoever writes it doesn't have to go through the song."""
    if wrong := who.keys() - RULE:
        raise ValueError(f"tracks can't be picked by {', '.join(sorted(wrong))}")
    returns = [t["name"] for t in mix["tracks"] if t["kind"] == "return"]
    but, ends = [*many(who.get("not_role"))], [*many(who.get("leave_out"))]
    for one in many(who.get("but_not")):  # some write an end or a role in here
        (ends if one in ("quietest", "loudest") else but).extend(
            many(one.get("role") if isinstance(one, dict) else one)
        )
    out = list[Row]()
    for t in mix["tracks"]:
        if (
            t["kind"] == "audio"
            and (not who.get("role") or t["role"] in many(who["role"]))
            and not {t["name"], t["role"]} & set(but)
            and ("plays_in" not in who or played(t, who["plays_in"]))
            and ("silent_in" not in who or not played(t, who["silent_in"]))
            and ("left_over" not in who or t["pan"] * 100 < -abs(who["left_over"]))
            and ("right_over" not in who or t["pan"] * 100 > abs(who["right_over"]))
            and ("louder_than" not in who or t["db"] > loud(who["louder_than"], mix))
            and ("quieter_than" not in who or t["db"] < loud(who["quieter_than"], mix))
            and all(t["sends"][returns.index(name)] > -60 for name in many(who.get("sends_to")))
            and all(t["sends"][returns.index(name)] <= -60 for name in many(who.get("not_sent_to")))
        ):
            out.append(t)
    for end in ends:
        out = ends_of(out, end, False)
    return ends_of(out, who["only"], True) if who.get("only") else out


def ends_of(tracks: list[Row], what: str, these: bool) -> list[Row]:
    """Only the "loudest" or "2 quietest" of some tracks, or all but `these`."""
    number, _, end = what.rpartition(" ")
    if end not in ("quietest", "loudest"):
        raise ValueError(f"{what!r} is neither quietest nor loudest")
    chosen = sorted(tracks, key=lambda t: float(t["db"]), reverse=end == "loudest")[: int(number or 1)]
    return [t for t in tracks if (t in chosen) == these]


def spread_out(edit: Edit, mix: Row) -> list[Edit]:
    """One edit for each track that is meant, with plain numbers."""
    plain = {k: v for k, v in edit.items() if k not in ("tracks", "far_by")}
    if isinstance(goal := plain.get("to"), dict):
        names = goal.get("halfway") or [goal.get("same_as")]
        plain["to"] = sum(loud(name, mix) for name in names) / len(names)
    who = (
        picked(edit["tracks"], mix)
        if "tracks" in edit
        else [t for t in mix["tracks"] if t["name"] == edit.get("track")]
    )
    if not who:
        raise ValueError(
            "no track is like that" if "tracks" in edit else f"this song has no track {edit.get('track')!r}"
        )
    out = list[Edit]()
    for t in who:
        far = (
            {"side": "left" if t["pan"] < 0 else "right", "far": round(abs(t["pan"]) * 100 + edit["far_by"], 1)}
            if "far_by" in edit
            else {}
        )
        out.append({**plain, "track": t["name"], **far})
    return out


# ---- songs and messages of any size --------------------------------------------------------------------------------------------

SECTIONS = ("Intro", "Verse 1", "Build 1", "Drop 1", "Break 1", "Verse 2", "Build 2", "Drop 2", "Break 2", "Build 3", "Drop 3", "Outro")  # fmt: skip
GROUPS = {
    "kick": ("Kick", "Kick Top", "Kick Sub"),
    "bass": ("Bass", "Bass Mid", "Bass Growl", "Acid"),
    "clap": ("Clap", "Snare", "Rim"),
    "hats": ("Hat Closed", "Hat Open", "Ride", "Shaker"),
    "percussion": ("Conga", "Tom", "Woodblock", "Tambourine"),
    "lead": ("Lead", "Pluck", "Arp", "Stab", "Bell"),
    "pad": ("Pad", "Strings", "Choir", "Drone"),
    "vocal": ("Vox", "Vox Double", "Adlib"),
    "effect": ("Riser", "Impact", "Noise", "Vinyl"),
}


def song_of_size(tracks: int) -> Row:
    """An invented song with so many tracks. Always the same one for a number."""
    dice, rows = random.Random(tracks), list[Row]()
    names = [(role, name) for role, group in GROUPS.items() for name in group]
    names = dice.sample(names, len(names)) if tracks <= len(names) else names  # a small song has some of each
    sections = {name: [1 + 16 * n, 16 + 16 * n] for n, name in enumerate(SECTIONS)}
    for n in range(tracks):
        role, name = names[n % len(names)]
        more = n // len(names)
        plays = [part for part in sections.values() if dice.random() < 0.6] or [sections["Drop 1"]]
        joined = [list(plays[0])]
        for a, b in plays[1:]:
            if a == joined[-1][1] + 1:
                joined[-1][1] = b
            else:
                joined.append([a, b])
        rows.append({"name": f"{name} {more + 1}" if tracks > len(names) else name, "kind": "audio", "role": role,
                     "db": -dice.randrange(10, 44) / 2, "pan": dice.choice([0.0, 0.0, 0.0, 0.2, -0.2, 0.4, -0.4]),
                     "sends": [dice.choice([-60.0, -60.0, -24.0, -18.0, -12.0]) for _ in range(2)], "plays": joined})  # fmt: skip
    for name in ("Reverb", "Delay"):
        rows.append({"name": name, "kind": "return", "role": "effect", "db": 0.0, "pan": 0.0, "sends": [], "plays": []})
    rows.append({"name": "Main", "kind": "main", "role": "main", "db": 0.0, "pan": 0.0, "sends": [], "plays": []})
    return {"tempo": 128.0, "bars": 16 * len(SECTIONS), "sections": sections, "tracks": rows}


def message(mix: Row, edits: int, seed: int) -> tuple[str, list[Edit]]:
    """A message that asks for so many edits, one for a track, and what is right."""
    dice, said, want = random.Random(f"{len(mix['tracks'])} {edits} {seed}"), list[str](), list[Edit]()
    sections = mix["sections"]
    for track in dice.sample([t for t in mix["tracks"] if t["kind"] == "audio"], edits):
        name, much = track["name"], dice.choice([1, 1.5, 2, 2.5, 3])
        where = dice.choice([s for s, (a, b) in sections.items() if any(x <= a and b <= y for x, y in track["plays"])])
        here, kind = {"bars": list(sections[where])}, dice.randrange(8)
        low = name.lower()
        if kind == 0:
            said.append(f"{low} down {much:g} dB")
            want.append({"do": "level", "track": name, "by": -much})
        elif kind == 1:
            said.append(f"bring {low} up {much:g} dB in {where.lower()}")
            want.append({"do": "level", "track": name, "by": much, **here})
        elif kind == 2:
            said.append(f"mute {low} in {where.lower()}")
            want.append({"do": "mute", "track": name, **here})
        elif kind == 3:
            side, far = dice.choice(["left", "right"]), dice.choice([15, 25, 35])
            said.append(f"{low} {far}% {side}")
            want.append({"do": "pan", "track": name, "side": side, "far": far})
        elif kind == 4:
            hz = dice.choice([80, 120, 200, 300])
            said.append(f"high-pass {low} at {hz} Hz")
            want.append({"do": "eq", "track": name, "band": "hp", "hz": hz})
        elif kind == 5:
            said.append(f"set {low} to {-2 * much - 8:g} dB")
            want.append({"do": "level", "track": name, "to": -2 * much - 8})
        elif kind == 6 and max(track["sends"]) > -60:
            n = track["sends"].index(max(track["sends"]))
            back = [t["name"] for t in mix["tracks"] if t["kind"] == "return"][n]
            said.append(f"{much:g} dB more {back.lower()} on {low}")
            want.append({"do": "send", "track": name, "return": back, "by": much})
        else:
            said.append(f"fade {low} out over {where.lower()}")
            want.append({"do": "fade_out", "track": name, **here})
    whole = "; ".join(said)
    return whole[0].upper() + whole[1:], want


def ladder(steps: Sequence[tuple[int, int]], each: int) -> tuple[dict[str, Row], list[Row]]:
    """Songs and messages for each step (edits in a message, tracks in the song), so many messages each."""
    songs = {f"of {tracks} tracks": song_of_size(tracks) for tracks in dict.fromkeys(t for _e, t in steps)}
    asks = list[Row]()
    for edits, tracks in steps:
        for seed in range(each):
            ask, want = message(songs[f"of {tracks} tracks"], edits, seed)
            asks.append({"id": f"L{edits}e{tracks}t-{seed + 1}", "kind": f"{edits} edits, {tracks} tracks",
                         "song": f"of {tracks} tracks", "ask": ask, "want": want})  # fmt: skip
    return songs, asks


def riddle(mix: Row, rules: int, seed: int) -> tuple[str, list[Edit]]:
    """A message of rules, each about all tracks that something is true of. Who that is stands in the song, not in the message."""
    dice = random.Random(f"{len(mix['tracks'])} {rules} {seed} rules")
    tracks = [t for t in mix["tracks"] if t["kind"] == "audio"]
    names, here = [t["name"] for t in mix["tracks"] if t["kind"] == "return"], dict[str, list[int]](mix["sections"])
    one, two, three = dice.sample(list(GROUPS), 3)
    where, other = dice.sample(list(here), 2)
    of = {role: [t for t in tracks if t["role"] == role] for role in GROUPS}

    def level() -> tuple[str, list[Edit]]:
        by = dice.choice([1, 1.5, 2])
        who = [t for t in of[one] if played(t, here[where])]
        return (f"Every {one} track that plays in {where} goes {by:g} dB down there",
                [{"do": "level", "track": t["name"], "by": -by, "bars": here[where]} for t in who])  # fmt: skip

    def pan() -> tuple[str, list[Edit]]:
        side = dice.choice(["left", "right"])
        who = [t for t in tracks if (t["pan"] < 0) == (side == "left") and abs(t["pan"]) > 0.3]
        return (f"Whatever is more than 30% {side} comes in to 25% {side}",
                [{"do": "pan", "track": t["name"], "side": side, "far": 25} for t in who])  # fmt: skip

    def thin() -> tuple[str, list[Edit]]:
        hz, low = dice.choice([100, 150, 250]), min((t["db"] for t in of[two]), default=0)
        if sum(t["db"] == low for t in of[two]) != 1:
            return "", []
        return (f"High-pass all {two} tracks at {hz} Hz, but not the quietest of them",
                [{"do": "eq", "track": t["name"], "band": "hp", "hz": hz} for t in of[two] if t["db"] > low])  # fmt: skip

    def wetter() -> tuple[str, list[Edit]]:
        by, n = dice.choice([2, 3]), dice.randrange(len(names))
        dry, wet = names[n], names[1 - n]
        who = [t for t in of[three] if t["sends"][n] > -60 and t["sends"][1 - n] <= -60]
        return (f"{by} dB more {dry.lower()} on the {three} tracks that have {dry.lower()} but no {wet.lower()}",
                [{"do": "send", "track": t["name"], "return": dry, "by": by} for t in who])  # fmt: skip

    def silent() -> tuple[str, list[Edit]]:
        rest = [t for t in tracks if t["role"] != one and played(t, here[other]) and not played(t, here[where])]
        limit = sorted(t["db"] for t in tracks)[len(tracks) // 5]
        return (f"Mute in {other} what is quieter than {limit:g} dB and doesn't play in {where}, {one} tracks aside",
                [{"do": "mute", "track": t["name"], "bars": here[other]} for t in rest if t["db"] < limit])  # fmt: skip

    def between() -> tuple[str, list[Edit]]:
        mine = [t for t in of[one] if not played(t, here[where])]  # no other rule here goes by how loud this one is
        if not mine:
            return "", []
        a, (b, c) = dice.choice(mine), dice.sample([t for t in tracks if t["role"] != one], 2)
        return (f"Set {a['name']} exactly halfway between {b['name']} and {c['name']}",
                [{"do": "level", "track": a["name"], "to": (b["db"] + c["db"]) / 2}])  # fmt: skip

    said, want = list[str](), list[Edit]()
    for rule in dice.sample([level, pan, thin, wetter, silent, between], 6):
        text, edits = rule()
        if edits and len(said) < rules:
            said.append(text)
            want += edits
    return ". ".join(said), want


def fresh(mix: Row, rules: int, seed: int) -> tuple[str, list[Edit]]:
    """Like `riddle`, with other rules in other words. They were written after the rules that a model may name, so that these are
    not made to fit them."""
    dice = random.Random(f"{len(mix['tracks'])} {rules} {seed} fresh")
    tracks = [t for t in mix["tracks"] if t["kind"] == "audio"]
    names, here = [t["name"] for t in mix["tracks"] if t["kind"] == "return"], dict[str, list[int]](mix["sections"])
    one, two, three = dice.sample([role for role in GROUPS if sum(t["role"] == role for t in tracks) > 1], 3)
    where, other = dice.sample(list(here), 2)
    of = {role: [t for t in tracks if t["role"] == role] for role in GROUPS}

    def lift() -> tuple[str, list[Edit]]:
        who = [t for t in of[one] if played(t, here[where])]
        return (f"I want to hear the {one} tracks better in {where}, 1 dB there will do",
                [{"do": "level", "track": t["name"], "by": 1, "bars": here[where]} for t in who])  # fmt: skip

    def aside() -> tuple[str, list[Edit]]:
        side, keep = dice.choice(["left", "right"]), dice.choice(of[two])
        return (f"Put all {two} tracks 15% {side}, only {keep['name']} stays where it is",
                [{"do": "pan", "track": t["name"], "side": side, "far": 15} for t in of[two] if t is not keep])  # fmt: skip

    def drier() -> tuple[str, list[Edit]]:
        n, by, mark = dice.randrange(len(names)), dice.choice([2, 4]), dice.choice(tracks)
        who = [t for t in tracks if t["db"] > mark["db"] and t["sends"][n] > -60]
        return (f"Too much {names[n].lower()} on the loud ones: {by} dB less of it on whatever is louder than {mark['name']}",
                [{"do": "send", "track": t["name"], "return": names[n], "by": -by} for t in who])  # fmt: skip

    def empty() -> tuple[str, list[Edit]]:
        roles = (one, three)
        who = [t for t in tracks if played(t, here[other]) and t["role"] not in roles]
        return (f"In {other} I only want the {one} and {three} tracks, everything else out",
                [{"do": "mute", "track": t["name"], "bars": here[other]} for t in who])  # fmt: skip

    def thin() -> tuple[str, list[Edit]]:
        who = [t for t in tracks if not played(t, here[where]) and t["role"] not in ("kick", "bass")]
        return (f"High-pass at 120 Hz on all that has a rest in {where}, but no kick and no bass",
                [{"do": "eq", "track": t["name"], "band": "hp", "hz": 120} for t in who])  # fmt: skip

    def one_of() -> tuple[str, list[Edit]]:
        most = max(t["db"] for t in of[three])
        who = [t for t in of[three] if t["db"] == most and played(t, here[other]) == frozenset()]
        return (f"The loudest {three} track goes down 2.5 dB", [{"do": "level", "track": who[0]["name"], "by": -2.5}]) if (
            len(who) == 1 and sum(t["db"] == most for t in of[three]) == 1) else ("", [])  # fmt: skip

    said, want = list[str](), list[Edit]()
    for rule in dice.sample([lift, aside, drier, empty, thin, one_of], 6):
        text, edits = rule()
        if edits and len(said) < rules:
            said.append(text)
            want += edits
    return ". ".join(said), want


def harder(mix: Row, rules: int, seed: int) -> tuple[str, list[Edit]]:
    """Like `riddle`, with things that a rule for picking tracks can't say in one go: sums with the levels of other tracks, two
    places at once, either of two effects. Each track gets a new level from one sentence at most, so the order doesn't matter."""
    dice = random.Random(f"{len(mix['tracks'])} {rules} {seed} harder")
    tracks = [t for t in mix["tracks"] if t["kind"] == "audio"]
    names, here = [t["name"] for t in mix["tracks"] if t["kind"] == "return"], dict[str, list[int]](mix["sections"])
    of = {role: [t for t in tracks if t["role"] == role] for role in GROUPS}
    one, two, three, four = dice.sample([role for role in GROUPS if len(of[role]) > 1], 4)
    first, last = sorted(dice.sample(range(1, len(here)), 2))
    where, other = list(here)[first], list(here)[last]
    n = dice.randrange(len(names))

    def swap() -> tuple[str, list[Edit]]:
        a, b = dice.sample(of[one], 2)
        edits = [{"do": "level", "track": t["name"], "to": u["db"]} for t, u in ((a, b), (b, a)) if a["db"] != b["db"]]
        return f"Swap the levels of {a['name']} and {b['name']}", edits

    def gap() -> tuple[str, list[Edit]]:
        a, b = dice.sample(of[two], 2)
        d, c = sorted(
            dice.sample([t for t in tracks if t["role"] not in (one, two, three)], 2), key=lambda t: float(t["db"])
        )
        to = b["db"] - (c["db"] - d["db"])
        if c["db"] == d["db"] or to == a["db"] or to < -40:
            return "", []
        return (f"Set {a['name']} as far below {b['name']} as {d['name']} is below {c['name']}",
                [{"do": "level", "track": a["name"], "to": to}])  # fmt: skip

    def even() -> tuple[str, list[Edit]]:
        most = max(t["db"] for t in of[three])
        return (f"Bring all {three} tracks up to the level of the loudest of them",
                [{"do": "level", "track": t["name"], "to": most} for t in of[three] if t["db"] < most])  # fmt: skip

    def fan() -> tuple[str, list[Edit]]:
        count = next((k for k in (11, 9, 6, 5, 3) if k <= len(of[four])), 0)
        if not count:
            return "", []
        step = 80 // (count - 1)
        far = [-40 + step * k for k in range(count)]
        sides = [("left" if x < 0 else "right" if x else "center", abs(x)) for x in far]
        return (f"Spread the first {count} {four} tracks evenly from 40% left to 40% right, in the order of the song",
                [{"do": "pan", "track": t["name"], "side": side, **({"far": x} if x else {})}
                 for (t, (side, x)), goal in zip(zip(of[four], sides, strict=False), far, strict=False) if t["pan"] * 100 != goal])  # fmt: skip

    def comes_in() -> tuple[str, list[Edit]]:
        who = [t for t in tracks if played(t, here[where]) and not played(t, [1, here[where][0] - 1])]
        return (f"Low-pass at 9000 Hz on every track that comes in for the first time in {where}",
                [{"do": "eq", "track": t["name"], "band": "lp", "hz": 9000} for t in who])  # fmt: skip

    def either() -> tuple[str, list[Edit]]:
        who = [t for t in tracks if (t["sends"][0] > -60) != (t["sends"][1] > -60)]
        return (f"High-pass at 90 Hz on every track that has {names[0].lower()} or {names[1].lower()}, but not both",
                [{"do": "eq", "track": t["name"], "band": "hp", "hz": 90} for t in who])  # fmt: skip

    def both_places() -> tuple[str, list[Edit]]:
        who = [t for t in tracks if played(t, here[where]) and played(t, here[other]) and t["sends"][n] > -60]
        return (f"2 dB more {names[n].lower()} on the tracks that have {names[n].lower()} and play in both {where} and {other}",
                [{"do": "send", "track": t["name"], "return": names[n], "by": 2} for t in who])  # fmt: skip

    said, want = list[str](), list[Edit]()
    for rule in dice.sample([swap, gap, even, fan, comes_in, either, both_places], 7):
        text, edits = rule()
        if edits and len(said) < rules:
            said.append(text)
            want += edits
    return ". ".join(said), want


KINDS_OF_RULE = {"R": (riddle, "rules"), "N": (fresh, "new rules"), "H": (harder, "harder rules")}


def riddles(
    steps: Sequence[tuple[int, int]], each: int, kind: str = "R", begin: int = 0
) -> tuple[dict[str, Row], list[Row]]:
    """Songs and messages for each step (rules in a message, tracks in the song), so many messages each."""
    songs = {f"of {tracks} tracks": song_of_size(tracks) for tracks in dict.fromkeys(t for _r, t in steps)}
    (make, name), asks = KINDS_OF_RULE[kind], list[Row]()
    for rules, tracks in steps:
        for seed in range(begin, begin + each):
            ask, want = make(songs[f"of {tracks} tracks"], rules, seed)
            asks.append({"id": f"{kind}{rules}r{tracks}t-{seed + 1}", "kind": f"{rules} {name}, {tracks} tracks",
                         "song": f"of {tracks} tracks", "ask": ask, "want": want})  # fmt: skip
    return songs, asks
