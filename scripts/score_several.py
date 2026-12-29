"""How well one model turns a message into several edits: three ways, each asked the same messages.

    .venv/bin/python -m scripts.score_several ASKS --trained LFM3-ours.gguf --untrained LFM3.gguf --small small.gguf --out FILE
    .venv/bin/python -m scripts.score_several ASKS --again FILE     # judge kept answers again, with no model

    trained      a model trained on the form of zpkt.daw.say_several. It reads the message alone
    untrained    the same model before training, with the form explained and SHOTS examples in its prompt
    small        the model for one sentence (zpkt.daw.say_daw) behind the sentence splitter (zpkt.daw.orders)

Each answer is judged twice: as the model gave it, and after the checks of `say_several`, which refuse what the message does
not back up. The second is what a person would get. A message is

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
from pathlib import Path
from typing import Any

from scripts.try_planners import planner

from zpkt.daw import adapters, orders, say, say_several, words
from zpkt.daw.model import ProjectError

Edit = dict[str, Any]
Row = dict[str, Any]
OPEN = Path(__file__).parent / "data/several_asks.json"
SHOTS = 5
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


def alone(ask: Row, song: say_several.Song) -> list[dict[str, str]]:
    return say_several.messages(song, ask["say"])


def with_examples(ask: Row, song: say_several.Song) -> list[dict[str, str]]:
    held = json.loads(OPEN.read_text())
    out = [{"role": "system", "content": say_several.FIRST + FORM}]
    for shot in held["shots"][:SHOTS]:
        line = say_several.messages(song_of(held["songs"][shot["song"]]), shot["say"])
        out += [{"role": "user", "content": f"{line[0]['content'].split(chr(10))[-1]}\n{line[1]['content']}"},
                {"role": "assistant", "content": json.dumps({"edits": shot["want"]}, separators=(",", ":"))}]  # fmt: skip
    mine = say_several.messages(song, ask["say"])
    return [*out, {"role": "user", "content": f"{mine[0]['content'].split(chr(10))[-1]}\n{mine[1]['content']}"}]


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


def after_checks(song: say_several.Song, ask: Row, answer: str) -> tuple[list[Edit], list[Edit], list[str]]:
    """What the model said, what is left of it after the checks, and why the rest is not."""
    try:
        got = say_several.checked(song, ask["say"], answer)
        said = [e for e in json.loads(answer)["edits"] if isinstance(e, dict) and e.get("do") in say_several.EDITS]
    except ProjectError as why:
        return [], [], [str(why)]
    opened = [e for e in said if e["do"] in ("ask", "cannot")]
    return said, [*(m.edit for m in got.made if not m.why), *opened], [m.why for m in got.refused]


# ---- the tables ----------------------------------------------------------------------------------------------------------


def size(ask: Row) -> str:
    n = sum(e["do"] not in ("ask", "cannot") for e in ask["want"])
    return f"{min(n, 5)}{' or more' if n >= 5 else ''} edit{'s' * (n != 1)}"


def table(rows: Sequence[Row], asks: Sequence[Row], which: str) -> str:
    out = [f"{'':30}" + "".join(f"{v:>9}" for v in VERDICTS) + f"{'of':>6}"]
    groups = [*sorted({size(a) for a in asks}), *sorted({t for a in asks for t in a.get("about", [])}), "all"]
    for group in groups:
        some = [r[which] for r, a in zip(rows, asks, strict=True) if group in ("all", size(a), *a.get("about", []))]
        n = Counter(r["verdict"] for r in some)
        out.append(f"{group:30}" + "".join(f"{n[v]:>9}" for v in VERDICTS) + f"{len(some):>6}")
    total = {k: sum(r[which][k] for r in rows) for k in ("right", "extra", "missing")}
    out.append(f"single edits: {total['right']} right, {total['missing']} missing, {total['extra']} wrong or extra")
    return "\n".join(out)


def scored(name: str, rows: Sequence[Row], given: Row) -> list[Row]:
    out = list[Row]()
    for row, ask in zip(rows, given["asks"], strict=True):
        song = song_of(given["songs"][ask["song"]])
        said, kept, whys = (row["raw"], row["kept"], []) if name == "small" else after_checks(song, ask, row["answer"])
        out.append({"said": judged(said, ask, song.bars), "kept": judged(kept, ask, song.bars), "whys": whys})
    print(f"\n######## {name}: as the model said it\n{table(out, given['asks'], 'said')}")
    print(f"\n######## {name}: after the checks\n{table(out, given['asks'], 'kept')}")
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
            model = say.served(server.url, 180)

            def ask_one(ask: Row, mix: Row, song: say_several.Song, way: str = way, model: say.Model = model) -> Row:
                if way == "small":
                    said, passed = split_up(ask, mix, song, model)
                    return {"raw": said, "kept": passed}
                told = alone(ask, song) if way == "trained" else with_examples(ask, song)
                return {"answer": model(told, say_several.schema(song))}

            print(f"{way}: {file.name}", flush=True)
            ask_one(
                given["asks"][0],
                given["songs"][given["asks"][0]["song"]],
                song_of(given["songs"][given["asks"][0]["song"]]),
            )
            kept[way] = answers(given, ask_one)
        if args.out:
            args.out.write_text(json.dumps(kept))
    for way, rows in kept.items():
        scored(way, rows, given)


if __name__ == "__main__":
    main()
