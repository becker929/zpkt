"""How well one model turns a message into several edits: three ways, each asked the same messages.

    .venv/bin/python -m scripts.score_several ASKS --trained LFM3-ours.gguf --untrained LFM3.gguf --small small.gguf --out FILE
    .venv/bin/python -m scripts.score_several ASKS --again FILE     # judge kept answers again, with no model

    trained      a model trained on the form of zpkt.daw.say_several. It reads the message alone
    untrained    the same model before training, with the form explained and SHOTS examples in its prompt
    small        the model for one sentence (zpkt.daw.say_daw) behind the sentence splitter (zpkt.daw.orders)

Each answer is judged three times: as the model gave it, with the adapters (zpkt.daw.adapters), and after the checks of
`say_several` too, which refuse what the message does not back up. The last is what a person would get. The adapters are for
two things that the first model was not taught: the master, and that "lose the hats" is a mute. How many messages they
change is counted. A message is

    right      every edit is there, nothing else, and each open part is asked about
    missing    some of it is there and nothing is wrong
    nothing    no edit was made, though some were asked for
    WRONG      an edit that nobody asked for. It counts much worse than a missing one: it changes the song

ASKS is a file like scripts/data/several_asks.json: songs, messages, wanted edits. It prints counts and message numbers, never
the words, so that a private test stays unread. It downloads nothing and trains nothing. It starts a llama-server of its own
for each model and ends it. It leaves every other server alone.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from scripts import short_form
from scripts.try_planners import planner

from zpkt.daw import adapters, orders, say, say_several, words
from zpkt.daw.model import ProjectError

Edit = dict[str, Any]
Row = dict[str, Any]
OPEN = Path(__file__).parent / "data/several_asks.json"
SHOTS = 5
STAGES = ("said", "adapted", "kept")
VERDICTS = ("right", "missing", "nothing", "WRONG")
FORM = """
Answer with one line of JSON and nothing else: {"edits":[...]}. The edits ("?" may be left out; "by" is a change, "to" a new value):
level: track, by or to (dB) | pan: track, side, far? | send: track, return, by or to | send_off: track, return
eq: track, band (hp, lp, bell, ls, hs), hz, db? | mute, unmute, cut: track
fade: track, from?, to | fade_in: track, to? | fade_out: track | fade_pan: track, from, to
move, copy: track, goal (a bar) | tempo: by or to | knob: track, device, knob, by or to (%)
ask: for (amount or meaning), part | cannot: part. "part" is copied from the message.
Every edit may have "bars":[first,last], except eq and tempo. No edit asked for: {"edits":[]}. A vague amount is "ask"."""


# ---- are two edits the same? ---------------------------------------------------------------------------------------------


def plain(edit: Edit, bars: int) -> tuple[Any, ...]:
    """An edit so that two ways to say the same are equal: 30% is 0.3, and a side alone is all the way."""
    out = {k: v for k, v in edit.items() if k != "unit"}
    share = 0.01 if edit.get("unit") == "%" else 1.0
    if out["do"] in ("pan", "fade_pan"):
        for name in ("far", "from", "to"):
            if name in out:
                size = float(out[name]) * share
                out[name] = size / 100 if abs(size) > 1 else size
        if out.get("side") == "center":
            out.pop("far", None)
        elif out["do"] == "pan":
            out.setdefault("far", 1.0)
    if out.get("bars") and list(out["bars"]) == [1, bars]:
        del out["bars"]
    return tuple(
        (k, round(float(v), 4) if isinstance(v, int | float) else tuple(v) if isinstance(v, list | tuple) else v)
        for k, v in sorted(out.items())
    )


def _tokens(text: str) -> set[str]:
    return {words._root(w) for w in re.findall(r"[a-z0-9]+", text.lower())} - words.PLAIN


def about_the_same(one: str, other: str) -> bool:
    mine, theirs = _tokens(one), _tokens(other)
    return not mine or not theirs or len(mine & theirs) * 2 >= min(len(mine), len(theirs))


def in_order(got: Sequence[tuple[Any, ...]], want: Sequence[tuple[Any, ...]]) -> bool:
    """The order counts where it changes the song: among the edits of one track."""

    def of(edits: Sequence[tuple[Any, ...]], track: Any) -> list[tuple[Any, ...]]:
        return [e for e in edits if dict(e).get("track") == track]

    def matters(edits: Sequence[tuple[Any, ...]]) -> bool:
        return any(dict(e)["do"] in ("move", "copy", "cut") for e in edits)

    tracks = {dict(e).get("track") for e in want}
    return all(of(got, t) == of(want, t) for t in tracks if matters(of(want, t)))


def compared(got: Sequence[Edit], want: Sequence[Edit], bars: int) -> Row:
    """One answer against one right answer."""
    opens = ("ask", "cannot")
    mine, theirs = ([plain(e, bars) for e in edits if e["do"] not in opens] for edits in (got, want))
    a, b = Counter(mine), Counter(theirs)
    extra, missing = sum((a - b).values()), sum((b - a).values())
    if not extra and not missing and not in_order(mine, theirs):
        extra = 1
    asked = [e for e in got if e["do"] in opens]
    parts = [e for e in want if e["do"] in opens]
    unasked = sum(not any(about_the_same(e.get("part", ""), p.get("part", "")) for e in asked) for p in parts)
    if extra:
        verdict = "WRONG"
    elif missing:
        verdict = "nothing" if not mine else "missing"
    else:
        verdict = "missing" if unasked or len(asked) > 2 * len(parts) else "right"
    return {"verdict": verdict, "right": sum((a & b).values()), "extra": extra, "missing": missing, "unasked": unasked}


def judged(got: Sequence[Edit], ask: Row, bars: int) -> Row:
    rows = [compared(got, want, bars) for want in (ask["want"], *ask.get("also", []))]
    return min(rows, key=lambda row: (VERDICTS.index(row["verdict"]), row["extra"], row["missing"]))


# ---- the three ways ------------------------------------------------------------------------------------------------------


def song_of(song: Row) -> say_several.Song:
    names = {kind: [t["name"] for t in song["tracks"] if t["kind"] == kind] for kind in ("return", "main")}
    tracks = [t["name"] for t in song["tracks"] if t["kind"] not in names]
    sections = {name: (a, b) for name, (a, b) in song.get("sections", {}).items()}
    return say_several.Song([*tracks, *names["main"]], names["return"], song["bars"], sections, song.get("devices", {}))


def without_master(song: say_several.Song) -> say_several.Song:
    """The song as the first model was trained on: the master is not among its tracks."""
    return replace(song, tracks=[name for name in song.tracks if name != say_several.MAIN])


def with_examples(ask: Row, song: say_several.Song) -> list[dict[str, str]]:
    held = json.loads(OPEN.read_text())
    out = [{"role": "system", "content": say_several.FIRST + FORM}]
    for shot in held["shots"][:SHOTS]:
        line = say_several.told(song_of(held["songs"][shot["song"]]))
        out += [{"role": "user", "content": f"{line}\n{shot['say']}"},
                {"role": "assistant", "content": json.dumps({"edits": shot["want"]}, separators=(",", ":"))}]  # fmt: skip
    return [*out, {"role": "user", "content": f"{say_several.told(song)}\n{ask['say']}"}]


def in_bars(text: str, song: say_several.Song) -> str:
    """The message with "the drop" as "bars 33 to 48": the model for one sentence knows no sections."""
    for name, (a, b) in sorted(song.sections.items(), key=lambda s: -len(s[0])):
        text = re.sub(rf"\b(?:the\s+)?(?:whole\s+)?{re.escape(name)}\b(?=[\s,.;!?]|$)", f"bars {a} to {b}", text)
        text = re.sub(rf"\bthe {re.escape(name.lower())}\b", f"bars {a} to {b}", text)
    return text


def split_up(ask: Row, mix: Row, song: say_several.Song, model: say.Model) -> tuple[list[Edit], list[Edit]]:
    """The message in pieces, each read by the model for one sentence: what it said, and what its checks let through."""
    project = orders.song_of({**mix, "tracks": [{**t, "sends": t.get("sends") or []} for t in mix["tracks"]]})
    raw, kept = list[Edit](), list[Edit]()
    for piece in orders.taken(project, in_bars(ask["say"], song), all_of_it=True):
        heard = [""]

        def ear(prompt: Any, form: dict[str, Any], heard: list[str] = heard) -> str:
            heard[0] = model(prompt, form)
            return heard[0]

        why = None
        try:
            say.understood(project, piece["text"], ear, "")
        except say.CannotYet:
            why = {"do": "cannot", "part": piece["text"]}
        except ProjectError:
            why = {"do": "ask", "for": "meaning", "part": piece["text"]}
        edits = list[Edit]()
        if heard[0]:
            try:
                edits = orders.explicit(json.loads(heard[0])["edits"], words.read(project, piece["text"]))
            except (ProjectError, ValueError, KeyError, TypeError):
                edits = []
        edits = [e for e in edits if e["do"] not in ("ask", "cannot")]
        raw += edits
        kept += [why] if why else [adapted(e, words.read(project, piece["text"])) for e in edits]
    return raw, kept


def adapted(edit: Edit, said: words.Said) -> Edit:
    return (
        {**edit, "do": adapters.muted_or_cut(said, edit["do"])}
        if edit["do"] in ("mute", "cut") and "bars" in edit
        else edit
    )


def known(edits: Sequence[Any]) -> list[Edit]:
    return [e for e in edits if isinstance(e, dict) and e.get("do") in say_several.EDITS]


def three_times(song: say_several.Song, ask: Row, row: Row) -> tuple[dict[str, list[Edit]], list[str]]:
    """What the model said, the same with the adapters, what is left after the checks, and why the rest is not. `plain`:
    its answer when the master was not among the tracks."""
    out: dict[str, list[Edit]] = {way: [] for way in STAGES}
    try:
        out["said"] = known(say_several.answered(str(row.get("plain", row["answer"]))))
        given = say_several.answered(row["answer"])
    except ProjectError as why:
        return out, [str(why)]
    out["adapted"] = known(say_several.adapted(say_several.Message(song, ask["say"]), given))
    got = say_several.checked(song, ask["say"], row["answer"])
    opened = [e for e in out["adapted"] if e["do"] in ("ask", "cannot")]
    out["kept"] = [*(m.edit for m in got.made if not m.why), *opened]
    return out, [m.why for m in got.refused]


def gaps(edits: dict[str, list[Edit]], ask: Row, bars: int) -> Counter[str]:
    """The two things that the first model was not taught: how many wanted edits of each kind are there, and how many are
    missing before the adapters and after them."""
    out = Counter[str]()
    for want in ask["want"]:
        kind = (
            "master"
            if want.get("track") == say_several.MAIN
            else "mute or cut"
            if want["do"] in ("mute", "cut")
            else ""
        )
        if kind:
            out[kind] += 1
            for way in ("said", "adapted"):
                out[f"{kind}, {way}"] += plain(want, bars) not in {plain(e, bars) for e in edits[way] if "track" in e}
    return out


# ---- the tables ----------------------------------------------------------------------------------------------------------


def size(ask: Row) -> str:
    n = sum(e["do"] not in ("ask", "cannot") for e in ask["want"])
    return f"{min(n, 5)}{' or more' if n >= 5 else ''} edit{'s' * (n != 1)}"


def table(rows: Sequence[Row], asks: Sequence[Row], which: str, short: bool = False) -> str:
    """`short`: by the number of edits only."""
    out = [f"{'':30}" + "".join(f"{v:>9}" for v in VERDICTS) + f"{'of':>6}"]
    groups = [
        *sorted({size(a) for a in asks}),
        *sorted({t for a in asks if not short for t in a.get("about", [])}),
        "all",
    ]
    for group in groups:
        some = [r[which] for r, a in zip(rows, asks, strict=True) if group in ("all", size(a), *a.get("about", []))]
        n = Counter(r["verdict"] for r in some)
        out.append(f"{group:30}" + "".join(f"{n[v]:>9}" for v in VERDICTS) + f"{len(some):>6}")
    total = {k: sum(r[which][k] for r in rows) for k in ("right", "extra", "missing")}
    out.append(f"single edits: {total['right']} right, {total['missing']} missing, {total['extra']} wrong or extra")
    return "\n".join(out)


def scored(name: str, rows: Sequence[Row], given: Row) -> list[Row]:
    out, missed = list[Row](), Counter[str]()
    for row, ask in zip(rows, given["asks"], strict=True):
        song = song_of(given["songs"][ask["song"]])
        if name == "small":
            edits, whys = {"said": row["raw"], "adapted": row["raw"], "kept": row["kept"]}, list[str]()
        else:
            edits, whys = three_times(song, ask, row)
        missed += gaps(edits, ask, song.bars)
        out.append({**{way: judged(edits[way], ask, song.bars) for way in STAGES}, "whys": whys, "held": edits["kept"]})
    titles = {"said": "the model alone", "adapted": "with the adapters", "kept": "with the adapters and the checks"}
    for way in STAGES if name != "small" else ("said", "kept"):
        print(f"\n######## {name}, {titles[way]}\n{table(out, given['asks'], way, short=way != 'kept')}")
    for kind in ("master", "mute or cut") if name != "small" else ():
        print(f"{kind}: {missed[kind]} wanted. Not right by the model alone: {missed[f'{kind}, said']}. "
              f"With the adapters: {missed[f'{kind}, adapted']}")  # fmt: skip
    print(passed_on(out, given["asks"]))
    better = Counter((r["said"]["verdict"], r["adapted"]["verdict"]) for r in out)
    print(
        "the adapters changed:",
        ", ".join(f"{n} from {a} to {b}" for (a, b), n in better.items() if a != b) or "nothing",
    )
    ids = {
        v: [
            a.get("id", n) for n, (r, a) in enumerate(zip(out, given["asks"], strict=True)) if r["kept"]["verdict"] == v
        ]
        for v in VERDICTS
    }
    print(f"wrong: messages {ids['WRONG']}\nnot all there: messages {sorted(ids['missing'] + ids['nothing'])}")
    refusals = Counter(re.sub(r"[-\d.]+|“.*?”", "#", re.sub(r"\b[A-Z][\w ]*", "_", w)) for r in out for w in r["whys"])
    print("refused most:", *(f"  {n} x {why}" for why, n in refusals.most_common(6)), sep="\n")
    took = sorted(row["seconds"] for row in rows)
    print(f"seconds a message: {statistics.median(took):.2f} in the middle, {took[-1]:.2f} at worst")
    return out


def passed_on(rows: Sequence[Row], asks: Sequence[Row]) -> str:
    """Did it know what is not for it? `rows` have the edits as "held". A part that has to stay open (a vague wish, no
    amount, no such track, or something zpkt cannot do) is known when an ask or a cannot is there for it."""
    lines = list[str]()
    for do, title in (("ask", "vague or unclear"), ("cannot", "zpkt can't do it")):
        parts = [(e, row) for row, a in zip(rows, asks, strict=True) for e in a["want"] if e["do"] == do]
        same = sum(
            any(g["do"] == do and about_the_same(str(g.get("part", "")), e["part"]) for g in r["held"])
            for e, r in parts
        )
        some = sum(
            any(g["do"] in ("ask", "cannot") and about_the_same(str(g.get("part", "")), e["part"]) for g in r["held"])
            for e, r in parts
        )
        lines.append(f"{title}: {some} of {len(parts)} passed on, {same} of them as {do!r}")
    clear = [
        (r, a) for r, a in zip(rows, asks, strict=True) if not any(e["do"] in ("ask", "cannot") for e in a["want"])
    ]
    more = sum(any(g["do"] in ("ask", "cannot") for g in r["held"]) for r, _a in clear)
    return "\n".join([*lines, f"clear messages: something was passed on in {more} of {len(clear)} for no reason"])


def times(timed: Sequence[dict[str, float]]) -> str:
    """Where the time goes, by the server's own clock."""
    if not (some := [t for t in timed if "predicted_ms" in t]):
        return "the server gave no times"

    def middle(name: str) -> float:
        return statistics.median(t.get(name, 0.0) for t in some)

    drafted, taken = sum(t.get("draft_n", 0) for t in some), sum(t.get("draft_n_accepted", 0) for t in some)
    more = f". The small model guessed {drafted:.0f} tokens and {taken:.0f} were right" if drafted else ""
    return (
        f"the server's times, in the middle: {middle('prompt_n'):.0f} tokens read in {middle('prompt_ms'):.0f} ms "
        f"({middle('cache_n'):.0f} more were kept), {middle('predicted_n'):.0f} written in {middle('predicted_ms'):.0f} ms{more}"
    )


def answers(given: Row, ask_one: Callable[[Row, Row, say_several.Song], Row]) -> list[Row]:
    out = list[Row]()
    for n, ask in enumerate(given["asks"]):
        mix = given["songs"][ask["song"]]
        began = time.perf_counter()
        got = ask_one(ask, mix, song_of(mix))
        out.append({**got, "seconds": time.perf_counter() - began})
        if n % 25 == 24:
            print(f"  {n + 1} asked", flush=True)
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("asks", type=Path)
    for way in ("trained", "untrained", "small"):
        p.add_argument(f"--{way}", type=Path)
    p.add_argument("--short", action="store_true", help="the trained model answers in scripts/short_form.py")
    p.add_argument("--sure", action="store_true", help="keep how sure the trained model was of each token, for night/surer.py")
    p.add_argument("--limit", type=int, help="only the first messages, to see that it runs and how long it takes")
    p.add_argument("--out", type=Path, help="keep every answer here (it holds what the messages say)")
    p.add_argument("--again", type=Path, help="judge the answers of such a file, with no model")
    args = p.parse_args()
    given = json.loads(args.asks.read_text())
    given["asks"] = given["asks"][: args.limit]
    kept: dict[str, list[Row]] = json.loads(args.again.read_text()) if args.again else {}
    for way in ("trained", "untrained", "small"):
        file: Path | None = getattr(args, way)
        if file is None or args.again:
            continue
        with planner(file.expanduser()) as server:
            timed, sure = list[dict[str, float]](), list[list[tuple[int, float]]]()
            model = say.served(server.url, 180, timed, sure if args.sure else None)

            def ask_one(ask: Row, mix: Row, song: say_several.Song, way: str = way, model: say.Model = model) -> Row:
                if way == "small":
                    said, passed = split_up(ask, mix, song, model)
                    return {"raw": said, "kept": passed}
                if way == "untrained":
                    return {"answer": model(with_examples(ask, song), say_several.schema(song))}
                seen, bare = say_several.shown(song, ask["say"]), without_master(song)
                if args.short:
                    form = {"grammar": short_form.grammar(seen)}
                    text = model(short_form.messages(seen, ask["say"]), form)
                    held = {"text": text, "sure": sure[-1]} if args.sure else {}
                    return {"answer": short_form.longer(text), **held}
                answer = model(say_several.messages(seen, ask["say"]), say_several.schema(seen))
                held = {"text": answer, "sure": sure[-1]} if args.sure else {}
                if seen == bare:
                    return {"answer": answer, **held}
                return {
                    **held,
                    "answer": answer,
                    "plain": model(say_several.messages(bare, ask["say"]), say_several.schema(bare)),
                }

            print(f"{way}: {file.name}", flush=True)
            ask_one(
                given["asks"][0],
                given["songs"][given["asks"][0]["song"]],
                song_of(given["songs"][given["asks"][0]["song"]]),
            )
            timed.clear()
            kept[way] = answers(given, ask_one)
            print(times(timed))
        if args.out:
            args.out.write_text(json.dumps(kept))
    for way, rows in kept.items():
        scored(way, rows, given)


if __name__ == "__main__":
    main()
