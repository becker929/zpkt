"""Can a small model plan? Four ways to turn a vague message into edits, each asked the same 30 invented messages.

    .venv/bin/python scripts/try_planners.py ask --small LFM.gguf --large Qwen.gguf      # about the models
    .venv/bin/python scripts/try_planners.py edits SONG TRACK --late TRACK --large Qwen.gguf    # about zpkt daw's speed
    .venv/bin/python scripts/try_planners.py score                                        # after the page is answered

    small          the small model plans, the rig's edit model turns each step into an edit
    large          the large one plans, the same edit model follows
    large alone    the large one writes the whole list of edits, with nobody after it
    no stats       as `large`, and it isn't told how loud, sharp and bright each track is

**It downloads nothing, trains nothing and sends nothing off this machine.** The songs, messages and past examples are
invented (scripts/data/planner_asks.json), and no log of a person's is read. It starts a llama-server of its own for each
planner, on PORT, and ends it. The one at the rig's `edit_model_url` is only asked.

`ask` counts what a program can judge: is each step an edit that this song can take, how long did it take, how much memory
was used. Whether a plan is a good idea needs ears and a person, so it also writes a blind sheet for the page /daw/sheet.
It holds SHEET messages at a time, those where the four differ most, and shows equal plans once.

`edits` runs scripts/time_edits.py three times on a real song: with no planner, with one that sits in memory, and with one
that is asked all the time. The question is whether zpkt daw's edits get slower or its warm plug-ins are let go.

What it cannot say: how good the models are once they have learned from a person. And what the stats are worth is only
hinted at, because these were made up.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import random
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from math import comb
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import by_agent, examples, memory, orders, say, sheet
from zpkt.daw import edits as daw_edits
from zpkt.daw.model import ProjectError

DATA = Path(__file__).parent / "data/planner_asks.json"
PORT = 8093  # not 8080: that is the edit model's
SHEET = 12  # messages on a sheet
SHOTS = 3  # past examples in a prompt
MOST = 6  # steps
BIG = 6.0  # dB: a change of more than this from a vague message is counted as too much
Row = dict[str, Any]

ARMS: dict[str, Row] = {
    "small": {"model": "small", "stats": True, "whole": False},
    "large": {"model": "large", "stats": True, "whole": False},
    "large alone": {"model": "large", "stats": True, "whole": True},
    "no stats": {"model": "large", "stats": False, "whole": False},
}
STEPS = f"""You plan edits of a song for a person who makes music. They say what is wrong or what they want, often vaguely.
Answer with the edits that would do it, one a line, the most important first, at most {MOST}. Fewer is better.
Each line is one order for one track, with its number, in one of these forms:
Lower the Hats by 2 dB in bars 33 to 64
Raise the Kick by 1 dB
Pan the Keys 30% left
Mute the Bass in bars 31 to 32
Fade the Pad out in bars 25 to 32
3 dB more Reverb on the Clap in bars 33 to 64
Cut 3 dB at 300 Hz on the Vocal
Boost 2 dB at 9000 Hz with a high shelf on the Vocal
High-pass the Pad at 150 Hz
Add a riser in bars 29 to 32
Write other notes for the Bass in bars 33 to 64
The last two forms are for new parts, other notes and effects: say in a few words what it should be.
Use only tracks and bars of this song. Small changes: 1 to 4 dB is much. Write bars only if it is not for the whole song.
If they ask for no change of the sound, answer: nothing"""
WHOLE = f"""You edit a song for a person who makes music. They say what is wrong or what they want, often vaguely.
Answer with the edits that would do it as JSON, one object a line, the most important first, at most {MOST}. Fewer is better.
{{"do":"level","track":"Hats","by":-2,"bars":[33,64]}}
{{"do":"pan","track":"Keys","side":"left","far":30,"unit":"%"}}
{{"do":"mute","track":"Bass","bars":[31,32]}}
{{"do":"fade_out","track":"Pad","bars":[25,32]}}   and fade_in
{{"do":"send","track":"Clap","return":"Reverb","by":3,"unit":"db","bars":[33,64]}}
{{"do":"eq","track":"Vocal","band":"bell","hz":300,"db":-3}}   band: bell, ls (low shelf), hs (high shelf)
{{"do":"eq","track":"Pad","band":"hp","hz":150}}   hp and lp have no db
{{"do":"agent","part":"add a riser in bars 29 to 32"}}   for new parts, other notes and effects, in a few words
Use only tracks and bars of this song. Small changes: 1 to 4 dB is much. Leave "bars" out if it is for the whole song.
If they ask for no change of the sound, answer: nothing"""


# ---- what a planner reads ------------------------------------------------------------------------------------------------


def told(name: str, song: Row, stats: bool) -> str:
    """The song in a few hundred words."""
    out = [f"SONG: {song['tempo']:g} BPM, {song['bars']} bars",
           "SECTIONS: " + ", ".join(f"{what} {a} to {b}" for what, (a, b) in song["sections"].items())]  # fmt: skip
    for t in song["tracks"]:
        if t["kind"] in ("return", "main"):
            continue
        side = f", pan {abs(t['pan']) * 100:.0f}% {'left' if t['pan'] < 0 else 'right'}" if t["pan"] else ""
        bars = ", ".join(f"{a} to {b}" for a, b in t["plays"])
        heard = t["heard"]
        line = f"{t['name']}: {t['role']}, fader {t['db']:g} dB{side}, plays in bars {bars}"
        if stats:
            line += f"; sounds at {heard['lufs']} LUFS, crest {heard['crest']} dB, centre {heard['khz']:g} kHz"
        out.append(line)
    out.append("RETURNS: " + ", ".join(t["name"] for t in song["tracks"] if t["kind"] == "return"))
    return "\n".join(out)


def nearest(ask: str, past: Sequence[Row], most: int = SHOTS) -> list[Row]:
    """The past examples whose words are closest. Of real ones, only `planlog.to_learn_from()` may be asked for here."""
    mine = examples.wording(ask, ())

    def close(row: Row) -> float:
        other = examples.wording(row["ask"], ())
        return len(mine & other) / max(1, len(mine | other))

    return sorted(past, key=close, reverse=True)[:most]


def as_edits(steps: Sequence[str], songs: dict[str, Row]) -> list[str]:
    """Steps as the JSON that `large alone` writes, so that its examples are the same ones."""
    out = list[str]()
    for text in steps:
        for mix in songs.values():
            rows = orders.taken(orders.song_of(mix), text, all_of_it=True)
            if rows and all(row["edits"] for row in rows):
                out += [json.dumps(edit, separators=(",", ":")) for row in rows for edit in row["edits"]]
                break
    return out


def messages(arm: Row, ask: Row, data: Row) -> list[Row]:
    out = [{"role": "system", "content": WHOLE if arm["whole"] else STEPS}]
    for row in nearest(ask["ask"], data["past"]):
        lines = as_edits(row["steps"], data["songs"]) if arm["whole"] else row["steps"]
        out += [{"role": "user", "content": f"(another song) MESSAGE: {row['ask']}"},
                {"role": "assistant", "content": "\n".join(lines) or "nothing"}]  # fmt: skip
    song = told(ask["song"], data["songs"][ask["song"]], arm["stats"])
    return [*out, {"role": "user", "content": f"{song}\nMESSAGE: {ask['ask']}"}]


# ---- what it says ----------------------------------------------------------------------------------------------------------


def lines_of(answer: str) -> list[str]:
    """The lines of an answer, without what the model thought before it and without its numbering."""
    text = answer.rsplit("</think>", 1)[-1]
    if "<think>" in text:
        return []  # it never got to the end of its thoughts
    lines = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+|[`]", "", line).strip() for line in text.splitlines()]
    return [line for line in lines if line and not line.lower().startswith(("nothing", "here", "```"))]


def translated(step: str, song: Row, model: Any, first: str) -> Row:
    """A step as the edit model has it: its edit lines, or why there are none."""
    try:
        made = say.understood(orders.song_of(song), step, model, first)
        return {"text": step, "lines": made}
    except (say.Unclear, say.CannotYet, ProjectError) as why:
        if any(orders.for_an_agent(piece) for piece in orders.taken(orders.song_of(song), step, all_of_it=True)):
            return {"text": step, "lines": []}  # a right step, which an agent makes
        return {"text": step, "why": str(why)}


def direct(line: str, song: Row) -> Row:
    """A line of JSON as an edit, held against the song."""
    try:
        edit = orders.checked(json.loads(line), song)
        if by_agent.who(edit) == "agent":
            return {"text": orders.sentence(edit), "lines": []}
        made = orders.lines(orders.song_of(song), [edit])
        if not made:
            raise ProjectError("this song can't take it")
        return {"text": orders.plain(edit), "lines": made}
    except (ValueError, KeyError, TypeError, ProjectError) as why:
        return {"text": line[:200], "why": str(why)}


def takes(steps: Sequence[Row], song: Row) -> bool:
    """Can the song take all of these edits, one after the other?"""
    made = [line for step in steps for line in step.get("lines") or [] if "device eq" not in line]
    try:
        daw_edits.apply(orders.song_of(song), made)
    except (ProjectError, KeyError, ValueError, IndexError):
        return False
    return True


def too_much(steps: Sequence[Row], song: Row) -> bool:
    """A fader that ends up more than BIG away from where it was."""
    was = {t["name"]: t["db"] for t in song["tracks"]}
    for step in steps:
        for line in step.get("lines") or []:
            hit = re.fullmatch(r"(.+)\.volume=(-?[\d.]+)\s*dB", line)
            if hit and abs(float(hit[2]) - was.get(hit[1], 0.0)) > BIG:
                return True
    return False


# ---- a llama-server of our own -----------------------------------------------------------------------------------------------


class Planner:
    """llama-server with one model, for as long as this is open."""

    def __init__(self, model: Path, port: int = PORT) -> None:
        program = os.environ.get("ZPKT_LLAMA_SERVER") or shutil.which("llama-server")
        if program is None:
            sys.exit("llama-server is not there: it comes with llama.cpp")
        if not model.is_file():
            sys.exit(f"no model at {model}. This script downloads nothing")
        self.url, self.model = f"http://127.0.0.1:{port}", model
        self._door = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with contextlib.suppress(OSError):
            self._get("/health")
            sys.exit(f"something answers on port {port} already: it isn't this script's, so it is left alone")
        self.unused_before = memory.unused()
        # one slot and 8,192 tokens: the longest prompt here has about 1,500
        self._ran = subprocess.Popen(
            [program, "-m", str(model), "--port", str(port), "--host", "127.0.0.1", "-c", "8192", "-np", "1", "--jinja",
             *shlex.split(os.environ.get("ZPKT_LLAMA_MORE", ""))],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.least_unused = self.unused_before
        self._open = threading.Event()
        try:
            self._wait()
        except BaseException:
            self.close()
            raise
        threading.Thread(target=self._look, daemon=True).start()

    def _get(self, path: str) -> Any:
        with self._door.open(self.url + path, timeout=2) as answer:
            return json.loads(answer.read())

    def _wait(self) -> None:
        for _ in range(240):
            if self._ran.poll() is not None:
                sys.exit(f"llama-server can't open {self.model.name}. An older llama.cpp may not know this model")
            with contextlib.suppress(OSError, ValueError):
                if self._get("/health").get("status") == "ok":
                    return
            time.sleep(0.5)
        sys.exit("llama-server was not ready within two minutes")

    def _look(self) -> None:
        while not self._open.wait(0.5):
            self.least_unused = min(self.least_unused, memory.unused())

    def ask(self, said: list[Row]) -> Row:
        """Its answer and how long it took. The small one thinks first, as it was made to. The large one doesn't: it
        would think for longer than anybody waits."""
        body = {"messages": said, "temperature": 0, "seed": 1, "max_tokens": 1200, "cache_prompt": True,
                "chat_template_kwargs": {"enable_thinking": False}}  # fmt: skip
        asked = urllib.request.Request(
            self.url + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        began = time.perf_counter()
        try:
            with self._door.open(asked, timeout=120) as answer:
                got = json.loads(answer.read())
            text = str(got["choices"][0]["message"].get("content") or "")
            return {"answer": text, "seconds": time.perf_counter() - began, "tokens": got.get("usage", {})}
        except (OSError, ValueError, KeyError, IndexError) as why:
            return {"answer": "", "seconds": time.perf_counter() - began, "tokens": {}, "failed": str(why)}

    def close(self) -> None:
        self._open.set()
        self._ran.terminate()
        self._ran.wait(20)


@contextlib.contextmanager
def planner(model: Path) -> Iterator[Planner]:
    one = Planner(model)
    try:
        yield one
    finally:
        one.close()


# ---- the four ways, asked ------------------------------------------------------------------------------------------------


def one_plan(arm: Row, ask: Row, data: Row, plans: Callable[[list[Row]], Row], model: Any, first: str) -> Row:
    song = data["songs"][ask["song"]]
    got = plans(messages(arm, ask, data))
    lines, began = lines_of(got["answer"])[: 2 * MOST], time.perf_counter()
    steps = [direct(line, song) if arm["whole"] else translated(line, song, model, first) for line in lines]
    right = [step for step in steps if "lines" in step]
    return {
        **got, "steps": steps, "edits_s": time.perf_counter() - began, "said_nothing": not lines,
        "all_right": bool(steps) and len(right) == len(steps) and takes(steps, song), "too_much": too_much(steps, song),
    }  # fmt: skip


def table(plans: dict[str, list[Row]]) -> str:
    out = [f"{'':12} plans of valid edits   valid steps   no plan   too much   seconds, usual / worst   steps"]
    for arm, rows in plans.items():
        steps = [step for row in rows for step in row["steps"]]
        took = sorted(row["seconds"] + row["edits_s"] for row in rows)
        out.append(
            f"{arm:12} {sum(r['all_right'] for r in rows):>8} of {len(rows)}   "
            f"{sum('lines' in s for s in steps):>10} of {len(steps)}   {sum(r['said_nothing'] for r in rows):>5}   "
            f"{sum(r['too_much'] for r in rows):>6}   {statistics.median(took):>12.1f} / {took[-1]:.1f}   "
            f"{len(steps) / len(rows):>10.1f} each"
        )
    return "\n".join(out)


def sheet_of(plans: dict[str, list[Row]], data: Row, seed: int = 1) -> list[Row]:
    """The messages for the page, those with the most different plans first, and in turns from each song. A plan that has a
    step without an edit is shown without that step, because that is what the person would get."""
    dice, rows = random.Random(seed), list[Row]()
    for n, ask in enumerate(data["asks"]):
        by_plan = dict[tuple[str, ...], list[str]]()
        for arm, made in plans.items():
            shown = tuple(step["text"] for step in made[n]["steps"] if "lines" in step)
            by_plan.setdefault(shown, []).append(arm)
        options = [{"steps": list(steps), "whose": arms} for steps, arms in by_plan.items()]
        dice.shuffle(options)
        rows.append({"id": f"a{n}", "ask": ask["ask"], "song": ask["song"], "options": options})
    songs = list(data["songs"])
    dice.shuffle(rows)
    rows.sort(key=lambda row: -len(row["options"]))
    turns = {song: [row for row in rows if row["song"] == song] for song in songs}
    out = list[Row]()
    while any(turns.values()):
        out += [turns[song].pop(0) for song in songs if turns[song]]
    return [row for row in out if len(row["options"]) > 1]


def better(rows: Sequence[Row], one: str, other: str) -> tuple[int, int, float]:
    """How often only the one had a good plan, how often only the other, and how likely that is by chance alone."""
    wins = Counter((one in row["good"], other in row["good"]) for row in rows)
    a, b = wins[True, False], wins[False, True]
    tail = sum(comb(a + b, k) for k in range(min(a, b) + 1)) / 2 ** (a + b)
    return a, b, min(1.0, 2 * tail)


def scored(rows: Sequence[Row]) -> str:
    out = [f"{len(rows)} messages answered"]
    out += [f"  {arm:12} a good plan for {sum(arm in row['good'] for row in rows)}" for arm in ARMS]
    for one, other in (("large", "small"), ("large", "large alone"), ("large", "no stats")):
        a, b, chance = better(rows, one, other)
        out.append(f"  only {one}: {a}, only {other}: {b}. By chance alone this happens {chance:.0%} of the time")
    out.append("  Under 5% is a difference. Above it, this many messages can't tell the two apart.")
    return "\n".join(out)


# ---- the commands ------------------------------------------------------------------------------------------------------------


def ask_all(small: Path, large: Path, only: int = 0) -> None:
    data = json.loads(DATA.read_text())
    data["asks"] = data["asks"][: only or None]
    rig = config.rig()
    model = say.the_rigs(rig)
    first = say.form(rig, model)
    print(f"the edit model: {Path(say.whose(rig)).name}")
    plans: dict[str, list[Row]] = {}
    for size, file in (("small", small), ("large", large)):
        with planner(file) as one:
            for name, arm in ((n, a) for n, a in ARMS.items() if a["model"] == size):
                one.ask(messages(arm, data["asks"][0], data))  # the first one also opens the model: not timed
                plans[name] = [one_plan(arm, ask, data, one.ask, model, first) for ask in data["asks"]]
                print(f"{name}: done", flush=True)
            used = (one.unused_before - one.least_unused) / 2**30
            print(f"{file.name}: {file.stat().st_size / 1e9:.2f} GB on disk, {used:.1f} GB less memory unused at most")
    print(table(plans))
    where = sheet.home() / "planners.json"
    sheet.put(where, {"plans": plans})
    sheet.make("planners", "Which of these would you want to hear?", sheet_of(plans, data), SHEET)
    print(f"every answer is in {where}\nthe blind sheet is at /daw/sheet of the app, {SHEET} messages at a time")


def edits_beside(song: str, track: str, late: str, large: Path) -> None:
    """Does a planner in memory slow zpkt daw's edits down? The same edits three times."""

    def timed(what: str) -> None:
        print(f"\n######## {what}", flush=True)
        command = [sys.executable, str(Path(__file__).with_name("time_edits.py")), song, track, "--late", late, "--kept",
                   "--times-only", "--", "--substitutes"]  # fmt: skip
        subprocess.run(command, check=True)

    data = json.loads(DATA.read_text())
    timed("no planner")
    with planner(large) as one:
        one.ask(messages(ARMS["large"], data["asks"][0], data))
        timed("a planner in memory, asked nothing")
        over = threading.Event()

        def busy() -> None:
            while not over.is_set():
                for ask in data["asks"]:
                    if not over.is_set():
                        one.ask(messages(ARMS["large"], ask, data))

        asks = threading.Thread(target=busy, daemon=True)
        asks.start()
        try:
            timed("a planner that is asked all the time")
        finally:
            over.set()
            asks.join(130)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="what", required=True)
    c = sub.add_parser("ask")
    c.add_argument("--small", type=Path, required=True, help="the 1.2B model's GGUF file")
    c.add_argument("--large", type=Path, required=True, help="the 3B to 4B model's")
    c.add_argument("--only", type=int, default=0, help="the first so many messages, to see that it runs")
    c = sub.add_parser("edits")
    c.add_argument("song")
    c.add_argument("track")
    c.add_argument("--late", required=True)
    c.add_argument("--large", type=Path, required=True)
    sub.add_parser("score")
    args = p.parse_args()
    if args.what == "ask":
        ask_all(args.small.expanduser(), args.large.expanduser(), args.only)
    elif args.what == "edits":
        edits_beside(args.song, args.track, args.late, args.large.expanduser())
    else:
        print(scored(sheet.answers("planners")))


if __name__ == "__main__":
    main()
