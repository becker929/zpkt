"""Our trained LFM3 on this Mac against DeepSeek V4.1 Flash by API: the same messages, marked by the same code.

    python -m scripts.head_to_head --hidden FILE --lfm3 models/night-3-more.gguf --most 0.8 --total 26.9 --spent FILE --out FILE

Three sets of invented messages:

    hidden     the 100 that chose between LFM3 models. FILE holds them, and this prints their numbers, never their words
    open       the 75 of scripts/data/several_asks.json. Their form taught me how to word DeepSeek's instructions
    everyday   those of scripts/data/agent_asks.json, on which DeepSeek's settings were chosen

The first two are marked by scripts/score_several.py as LFM3 was in the night of Dec 28: the model alone, with the adapters, and
with the checks. Beside it stands a kinder mark, "the same to the ear": -6 dB from -4 is "to -10", and a cut sounds like a
mute. The third is marked by scripts/time_agents.py, which goes by the ear anyway. LFM3 never sees levels, so it can't do sums there.

The clock stops when the last edit is there. LFM3 runs first, alone. Then DeepSeek is asked, on a line that is open already.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import shutil
import statistics
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from scripts import score_several as marks
from scripts import time_agents as ta
from scripts.agent_doors import DOORS, Asked, Enough, Line, Purse, Refused, StandIn, key_of
from scripts.try_planners import planner

from zpkt.daw import say, say_several
from zpkt.daw.model import ProjectError

Edit = dict[str, Any]
Row = dict[str, Any]
Ask = Callable[[Any, dict[str, Any]], str]
KNOWN = tuple(say_several.EDITS)  # a tuple, since a model may write a list where a word belongs
HOSTS = ("particle-ai/us/fast", "fireworks/ultrafast", "morph/fast")
EVERYDAY = ("clear", "several", "many", "loose", "hard", "whole", "whole, new", "none")
FORM = """You turn a message about a song into edits. Write one JSON object on each line and nothing else. Make exactly the edits that the
message asks for, in its order, with its numbers. Use the song's own names for tracks, returns, devices and knobs.
"by" is a change, "to" a new value, both in dB. Copy the one that the message says, and don't work out the other.
"bars" is [first, last], both included. Leave it out when an edit is for the whole song.
{"do":"level","track":T,"by":-2,"bars":[33,64]}  the fader, also of a return. The master is "Main"
{"do":"pan","track":T,"side":"left","far":30}  far in %. side: left, right, center. Hard left has no "far"
{"do":"send","track":T,"return":R,"to":-12}  and {"do":"send_off","track":T,"return":R} for no more of it at all
{"do":"eq","track":T,"band":"hp","hz":150}  hp, lp (no db); bell, ls, hs with "db". Never has bars
{"do":"mute","track":T,"bars":[31,32]}  also for "kill", "lose", "take out", "no hats there". And "unmute"
{"do":"cut","track":T,"bars":[31,32]}  only when the clips themselves are to be deleted
{"do":"fade","track":T,"from":-20,"to":-6,"bars":[25,32]}  "from" only when it is said
{"do":"fade_in","track":T,"bars":[25,32]}  with "to" when a level is said. And "fade_out"
{"do":"fade_pan","track":T,"from":-50,"to":50,"bars":[25,32]}  left is below 0
{"do":"copy","track":T,"bars":[1,8],"goal":17}  goal: the bar it goes to. And "move"
{"do":"tempo","by":2}  BPM, or "to"
{"do":"knob","track":T,"device":D,"knob":K,"to":30}  in %, or "by"
{"do":"ask","for":"amount","part":"a bit more reverb on the pad"}  a wish with no amount, such as "a bit" or "more": never choose one
yourself. "for" is "meaning" when it is unclear which track, place or edit is meant. "part" is copied from the message
{"do":"cannot","part":"add a choir"}  for what none of these does: new notes, sounds, tracks or devices, sidechain, a longer song
A message can take something back: then write only what is right in the end. No edit asked for: write nothing."""


# ---- marks that go by the ear --------------------------------------------------------------------------------------------


def by_ear(edits: Sequence[Edit], mix: Row) -> list[Edit]:
    """The edits in a form in which two that sound the same are the same."""
    tracks = {t["name"]: t for t in mix["tracks"]}
    returns = [t["name"] for t in mix["tracks"] if t["kind"] == "return"]
    out = list[Edit]()
    for one in edits:
        edit = dict(one)
        track = tracks.get(str(edit.get("track")))
        if edit["do"] in ("level", "send") and "to" in edit and track:
            was: Any = track["db"]
            if edit["do"] == "send":
                sends = track.get("sends") or []
                was = sends[returns.index(edit["return"])] if edit.get("return") in returns[: len(sends)] else None
            if was is not None and was > -60:
                edit["by"] = round(edit.pop("to") - was, 2)
        if edit["do"] == "tempo" and "to" in edit:
            edit["by"] = round(edit.pop("to") - mix["tempo"], 2)
        if edit["do"] == "cut" and edit.get("bars"):
            edit["do"] = "mute"
        before = next((o for o in out if o.get("bars") and edit.get("bars")
                       and {k: v for k, v in o.items() if k != "bars"} == {k: v for k, v in edit.items() if k != "bars"}
                       and (o["bars"][1] + 1 == edit["bars"][0] or edit["bars"][1] + 1 == o["bars"][0])), None)  # fmt: skip
        if before:  # bars 1 to 4 and 5 to 8 are bars 1 to 8
            both = [*before["bars"], *edit["bars"]]
            before["bars"] = [min(both), max(both)]
        elif edit not in out or edit["do"] in ("ask", "cannot"):
            out.append(edit)
    return out


def marked(answers: Sequence[Row], given: Row) -> list[Row]:
    out = list[Row]()
    for row, ask in zip(answers, given["asks"], strict=False):
        mix = given["songs"][ask["song"]]
        song = marks.song_of(mix)
        edits, _why = marks.three_times(song, ask, row)
        heard = {**ask, "want": by_ear(ask["want"], mix), "also": [by_ear(w, mix) for w in ask.get("also", [])]}
        out.append({**{way: marks.judged(edits[way], ask, song.bars)["verdict"] for way in marks.STAGES},
                    **{f"{way}, by ear": marks.judged(by_ear(edits[way], mix), heard, song.bars)["verdict"] for way in ("said", "kept")},
                    "edits": edits["said"]})  # fmt: skip
    return out


# ---- asking --------------------------------------------------------------------------------------------------------------


def of_lfm3(model: Ask, say_it: str, song: say_several.Song) -> Row:
    seen, began = say_several.shown(song, say_it), time.perf_counter()
    try:
        answer = model(say_several.messages(seen, say_it), say_several.schema(seen))
    except ProjectError as why:
        print(f"LFM3 gave no answer: {str(why)[:120]}", flush=True)
        answer = '{"edits":[]}'
    return {"answer": answer, "seconds": time.perf_counter() - began}


def song_told(mix: Row) -> str:
    """The song as DeepSeek is told it: with levels, which LFM3 doesn't get, and with the knobs, which both get."""
    returns = [t["name"] for t in mix["tracks"] if t["kind"] == "return"]
    out = [f"SONG: {mix['tempo']:g} BPM, {mix['bars']} bars",
           "SECTIONS: " + ", ".join(f"{name} {a}-{b}" for name, (a, b) in mix["sections"].items()),
           f"RETURNS: {', '.join(returns)}", "TRACKS:"]  # fmt: skip
    for t in mix["tracks"]:
        if t["kind"] in ("return", "main"):
            continue
        side = f", pan {abs(t['pan']) * 100:.0f}% {'left' if t['pan'] < 0 else 'right'}" if t.get("pan") else ""
        sent = "".join(f", {n} {db:g}" for n, db in zip(returns, t.get("sends") or [], strict=False) if db > -60)
        knobs = "".join(f"; {d}: {', '.join(k)}" for d, k in mix.get("devices", {}).get(t["name"], {}).items())
        out.append(f"{t['name']}: {t['db']:g} dB{side}{sent}{knobs}")
    return "\n".join(out)


def clean(edit: Edit) -> Edit:
    """No form holds DeepSeek to numbers where numbers belong, so what is none is left out: such an edit doesn't match."""
    out = Edit()
    for name, value in edit.items():
        if name in ("by", "to", "from", "far", "hz", "db", "goal"):
            with contextlib.suppress(ValueError, TypeError):
                number = float(value)
                out[name] = int(number) if number.is_integer() else number
        elif name == "bars":
            if isinstance(value, list) and len(value) == 2 and all(type(v) is int for v in value):
                out[name] = value
        elif value is not None:
            out[name] = str(value)
    return out


def of_deepseek(bench: ta.Bench, agent: ta.Agent, ask: Row, mix: Row) -> Row:
    """One request, its edits as they come. A busy host is left for the next one, and the clock runs on."""
    asked = Asked(agent.model, FORM, song_told(mix), [("user", ask["say"])], agent.think, [], agent.hosts[0])
    began, moved, why_not = 0.0, 0, ""

    def start(at: float) -> None:
        nonlocal began
        began = began or at

    for host in agent.hosts:
        asked.host, found, edits, said, made, dollars = host, ta.Objects(), list[Edit](), "", None, None
        bench.purse.ahead(ta.worst(agent, asked))
        end = 0.0
        try:
            for piece in bench.lines[agent.door].ask(asked, start):
                if piece.kind == "end":
                    dollars, end = ta.cost(agent, piece.counts), piece.at - began
                elif piece.kind != "thought":
                    said += piece.text
                    if some := found.feed(piece.text):
                        edits, made = edits + [clean(one) for one in some if one["do"] in KNOWN], piece.at - began
        except Refused as why:
            bench.purse.paid(0.0 if why.status else None)
            why_not = str(why)[:160]
            if why.status in (429, 503):
                moved += 1
                continue
            break
        bench.purse.paid(dollars)
        return {"answer": json.dumps({"edits": edits}, ensure_ascii=False), "seconds": made or end, "host": host, "moved": moved, "text": said[:3000]}  # fmt: skip
    return {"answer": '{"edits":[]}', "seconds": None, "failed": why_not or "every host was busy", "moved": moved}


def each(asks: Sequence[Row], ask_one: Callable[[Row], Row]) -> list[Row]:
    """All answers in the order of the messages. The first message about each song is asked once more before, uncounted."""
    out, seen = list[Row](), set[str]()
    for ask in asks:
        if ask["song"] not in seen:
            seen.add(ask["song"])
            ask_one(ask)
        out.append(ask_one(ask))
    return out


# ---- the everyday messages -------------------------------------------------------------------------------------------------


def everyday(limit: int | None) -> tuple[dict[str, Row], list[Row]]:
    songs, asks = ta.asks_of(dict.fromkeys(EVERYDAY, limit or 99))
    return songs, [ask for ask in asks if ask["kind"] in EVERYDAY]


def lfm3_every_day(model: Ask, bench: ta.Bench, ask: Row, mix: Row) -> dict[str, Row]:
    """What a person would get: the answer with its adapters and checks. And the model alone."""
    song = marks.song_of(mix)
    got = of_lfm3(model, ask["ask"], song)
    edits, _why = marks.three_times(song, {"say": ask["ask"]}, got)
    out = dict[str, Row]()
    for way in ("said", "kept"):
        desk = bench.desk(mix)
        for one in edits[way]:
            edit = {k: v for k, v in one.items() if k != "unit"}
            if edit["do"] in ("ask", "cannot"):
                continue
            if edit["do"] == "pan" and 0 < abs(edit.get("far", 0)) <= 1:
                edit["far"] *= 100
            if edit["do"] == "pan" and edit.get("side") != "center":
                edit.setdefault("far", 100)
            desk.edit(edit)
        verdict = ("WRONG" if desk.made else "right") if ask["kind"] == "none" else ta.verdict(desk, ask)
        out[way] = {"who": f"LFM3, {way}", "ask": ask["id"], "kind": ask["kind"], "verdict": verdict, "seconds": got["seconds"],
                    "edits": desk.made}  # fmt: skip
    return out


# ---- the tables ----------------------------------------------------------------------------------------------------------


def seconds(rows: Sequence[Row], good: Sequence[bool]) -> str:
    took = sorted(row["seconds"] for row in rows if row["seconds"] is not None)
    if not took:
        return "no times"
    quick = sum(
        ok and row["seconds"] is not None and row["seconds"] <= ta.SOON for ok, row in zip(good, rows, strict=True)
    )
    return f"{statistics.median(took):.2f} {took[int(len(took) * 0.9)]:.2f} {took[-1]:.2f}   {quick:3} of {len(rows)}"


def four(verdicts: Sequence[str]) -> str:
    n = Counter(verdicts)
    return " / ".join(f"{n[v]:2}" for v in marks.VERDICTS)


def set_table(name: str, given: Row, who: dict[str, list[Row]]) -> None:
    print(f"\n######## {name}, {len(given['asks'])} messages. right / missing / nothing / WRONG")
    titles = ("model alone", "with adapters", "and checks", "alone, by ear", "checks, by ear")
    print(f"{'':20}" + "".join(f"{t:>20}" for t in titles) + "   seconds: middle, 9 of 10, longest   right within 1 s")
    held = {one: marked(rows, given) for one, rows in who.items()}
    for one, rows in held.items():
        best = "kept" if one.startswith("LFM3") else "said, by ear"
        print(f"{one:20}" + "".join(f"{four([r[t] for r in rows]):>20}" for t in ("said", "adapted", "kept", "said, by ear", "kept, by ear"))
              + "   " + seconds(who[one], [r[best] == "right" for r in rows]))  # fmt: skip
    print("the last column counts LFM3 with its checks, and DeepSeek alone by ear")
    kinds = sorted({t for a in given["asks"] for t in a.get("about", [])})
    print(f"\nby kind, right and WRONG of all:{'':10}" + "".join(f"{one:>22}" for one in held))
    for kind in kinds:
        at = [n for n, a in enumerate(given["asks"]) if kind in a.get("about", [])]
        if len(at) < 4:
            continue
        cells = list[str]()
        for one, rows in held.items():
            way = "kept" if one.startswith("LFM3") else "said, by ear"
            got = Counter(rows[n][way] for n in at)
            cells.append(f"{got['right']:3} {got['WRONG']:3} of {len(at):3}")
        print(f"{kind:42}" + "".join(f"{cell:>22}" for cell in cells))
    for one, rows in held.items():
        way = "kept" if one.startswith("LFM3") else "said, by ear"
        for v in ("WRONG", "missing", "nothing"):
            print(
                f"{one}, {v}: "
                + " ".join(str(a["id"]) for r, a in zip(rows, given["asks"], strict=False) if r[way] == v)
            )
    print("\nwhat DeepSeek made too much, and what it left out, in the edits alone")
    for n in [n for n, r in enumerate(held.get("DeepSeek", [])) if r["said, by ear"] != "right"][:16]:
        ask, mix = given["asks"][n], given["songs"][given["asks"][n]["song"]]
        bars = mix["bars"]
        got, want = (Counter(marks.plain({k: v for k, v in e.items() if k != "part"}, bars) for e in by_ear(edits, mix))
                     for edits in (held["DeepSeek"][n]["edits"], ask["want"]))  # fmt: skip
        extra, less = (
            [" ".join(f"{k}={v}" for k, v in e) for e in (some).elements()][:3] for some in (got - want, want - got)
        )
        print(f"  {ask['id']} {held['DeepSeek'][n]['said, by ear']}: too much {extra}; left out {less}"[:420])
    first, second = [rows for one, rows in held.items() if one in ("LFM3", "DeepSeek")][:2] if {"LFM3", "DeepSeek"} <= held.keys() else ([], [])  # fmt: skip
    if first:
        pairs = Counter(
            (a["kept"] == "right", b["said, by ear"] == "right") for a, b in zip(first, second, strict=True)
        )
        print(f"right in both {pairs[True, True]}, LFM3 alone {pairs[True, False]}, DeepSeek alone {pairs[False, True]}, neither {pairs[False, False]}")  # fmt: skip


def everyday_table(rows: Sequence[Row]) -> None:
    whos = list(dict.fromkeys(row["who"] for row in rows))
    print("\n######## everyday messages, by ear: right, WRONG, of all, and the middle time of all")
    print(f"{'':14}" + "".join(f"{who:>30}" for who in whos))
    for kind in (*EVERYDAY, "all"):
        cells = list[str]()
        for who in whos:
            some = [r for r in rows if r["who"] == who and kind in ("all", r["kind"])]
            n, took = Counter(r["verdict"] for r in some), [r["seconds"] for r in some if r["seconds"] is not None]
            cells.append(
                f"{n['right']:3} {n['WRONG']:3} of {len(some):3}  {statistics.median(took) if took else 0:.2f} s"
            )
        print(f"{kind:14}" + "".join(f"{cell:>30}" for cell in cells))
    for who in whos:
        some = [r for r in rows if r["who"] == who]
        print(f"{who}: {seconds(some, [r['verdict'] == 'right' for r in some])} right within 1 s. Not right: "
              + " ".join(r["ask"] for r in some if r["verdict"] != "right"))  # fmt: skip


# ---- the run -------------------------------------------------------------------------------------------------------------


def stand_ins(sets: dict[str, Row], everyday_asks: Sequence[Row]) -> tuple[Ask, StandIn]:
    """Both models as right answers, so that the run can be tried with no model, no key and no money."""
    wants = {" ".join(a["say"].split()): a["want"] for s in sets.values() for a in s["asks"]}
    wants |= {" ".join(a["ask"].split()): [marks_first(e) for e in a.get("want", [])] for a in everyday_asks}

    def model(messages: Any, _form: dict[str, Any]) -> str:
        return json.dumps({"edits": wants[messages[-1]["content"]]})

    def says(_model: str, body: Row) -> tuple[str, str]:
        last = body["messages"][-1]["content"]
        return "words", "\n".join(json.dumps(e) for e in wants.get(" ".join(last.split()), [])) or "Yes"

    return model, StandIn(says)


def marks_first(entry: Any) -> Edit:
    return entry[0] if isinstance(entry, list) else entry


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--hidden", type=Path, required=True)
    p.add_argument("--lfm3", type=Path, help="the trained model, a .gguf")
    p.add_argument("--most", type=float, default=0.8, help="dollars that this run may cost")
    p.add_argument("--total", type=float, default=26.9, help="dollars that all runs together may cost")
    p.add_argument("--spent", type=Path, help="the file with what all runs have cost so far")
    p.add_argument("--out", type=Path, help="keep every answer here. It holds what the messages say")
    p.add_argument("--again", type=Path, help="mark the answers of such a file, and ask nobody")
    p.add_argument("--limit", type=int, help="only the first messages of each set")
    p.add_argument("--stand-in", action="store_true", help="ask nobody: both answers are the right ones")
    args = p.parse_args()
    sets = {"hidden": json.loads(args.hidden.read_text()), "open": json.loads(marks.OPEN.read_text())}
    for held in sets.values():
        held["asks"] = [{"id": f"O{n}", **a} for n, a in enumerate(held["asks"][: args.limit], 1)]
    songs, usual = everyday(args.limit)
    if args.again:
        kept = json.loads(args.again.read_text())
        for name, given in sets.items():
            set_table(name, given, kept["sets"][name])
        return everyday_table(kept["everyday"])
    agent = replace(next(a for a in ta.AGENTS if a.name == "DeepSeek Flash, low"), hosts=HOSTS)
    pretend, stand = stand_ins(sets, usual) if args.stand_in else (None, None)
    ledger = args.spent or Path(tempfile.mkdtemp(prefix="zpkt-head-")) / "spent.json"
    if not (key := "stand-in" if stand else key_of("openrouter")):
        raise SystemExit(f"no key: it belongs in {DOORS['openrouter'].key_in}")
    line = Line(stand.door("openrouter") if stand else DOORS["openrouter"], key)
    bench = ta.Bench({"openrouter": line}, Purse(args.most, args.total, ledger), {agent.model: HOSTS[0]})
    answers: dict[str, dict[str, list[Row]]] = {name: {} for name in sets}
    every = list[Row]()

    def keep() -> None:
        if args.out:
            args.out.write_text(json.dumps({"sets": answers, "everyday": every}, ensure_ascii=False))

    with contextlib.ExitStack() as held_open:
        if pretend is None:
            server = held_open.enter_context(planner(args.lfm3.expanduser()))
            model: Ask = say.served(server.url, 180)
        else:
            model = pretend
        for name, given in sets.items():
            answers[name]["LFM3"] = each(
                given["asks"], lambda a, given=given: of_lfm3(model, a["say"], marks.song_of(given["songs"][a["song"]]))
            )
            print(f"LFM3 has answered: {name}", flush=True)
        both = each(usual, lambda a: lfm3_every_day(model, bench, a, songs[a["song"]]))
        every += [row for way in ("said", "kept") for row in (one[way] for one in both)]
        keep()
    print("DeepSeek is asked now", flush=True)
    try:
        ta.first_word(bench, agent)
        for name, who in (("hidden", "DeepSeek"), ("open", "DeepSeek"), ("hidden", "DeepSeek again")):
            given = sets[name]
            answers[name][who] = each(
                given["asks"], lambda a, given=given: of_deepseek(bench, agent, a, given["songs"][a["song"]])
            )
            keep()
            print(f"  {name}, {who}: ${bench.purse.spent:.2f}", flush=True)
        for row in each(usual, lambda a: ta.one(bench, agent, "picks", a, songs[a["song"]])):
            took = row["took"]["made"] if row["took"]["made"] is not None else row["took"]["end"]
            every.append({**row, "who": "DeepSeek", "seconds": took})
    except (Enough, ProjectError) as why:
        print(why, flush=True)
    finally:
        keep()
        shutil.rmtree(bench.folder, ignore_errors=True)
        if stand:
            stand.close()
    print(f"spent ${bench.purse.spent:.3f} in this run, ${bench.purse.all_runs:.3f} in all runs together")
    asked = [row for some in answers.values() for who, rows in some.items() if who != "LFM3" for row in rows]
    print("hosts: ", dict(Counter(row.get("host", "none") for row in asked)), "too busy:", sum(r["moved"] for r in asked),
          "failed:", dict(Counter(row["failed"] for row in asked if row.get("failed"))))  # fmt: skip
    for name, given in sets.items():
        set_table(name, given, answers[name])
    everyday_table(every)


if __name__ == "__main__":
    main()
