"""How much of a song should the chat's model see? The same sessions and goals (scripts/sessions.py) with more and more of it.

    uv run python -m scripts.session_sizes --file FILE --project NAME                 # sizes alone: free, nothing is sent
    uv run python -m scripts.session_sizes --file FILE --project NAME --ask --most 1  # asks, and stops at $1 for all of it

The sizes are names for `daw_chat_tells` (zpkt.daw.chat_sees), on top of what the rig has on already:

    off      as the chat is today
    heard    what the person hears, and what each track plays, measured, also of the muted ones
    looks    the same with the clips' names, and the model may look things up
    all      the same with all knobs and notes in every question, if that fits

They take turns, so that a stop halfway leaves whole sizes to compare. Every run is on a copy of the song, as scripts/sessions.py has it,
and all of them end when the person uses the song.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scripts import sessions

from zpkt.ableton_live import config
from zpkt.daw import chat_sees
from zpkt.daw.model import Project

Row = dict[str, Any]
SIZES = {
    "off": (),
    "heard": ("here", "sounds"),
    "looks": ("here", "sounds", "names", "looks"),
    "all": ("here", "sounds", "names", "all"),
}
MOST_TOKENS = 40_000  # in one question. More costs over 3 cents where a host holds none of it
SLOW_S = 5.0  # to put a question together: nobody waits longer than that before the model is even asked
ONE_RUN = 0.35  # dollars, for one replay or one round of goals
LEFT = 0.05  # with less than this nothing new is begun
SPENT = re.compile(r"^\$(\d+\.\d+)", re.M)
ENDS = ("the song is in use", "GB are free on the disk")  # of a run: then the next one would end in the same way
ASKS = "Mute vocals and kick"


def tells(size: str, base: frozenset[str]) -> str:
    return ",".join(sorted(base.difference(*SIZES.values()) | set(SIZES[size])))


def measured(args: argparse.Namespace, base: frozenset[str]) -> dict[str, tuple[int, float]]:
    """Tokens of one question, and the seconds to put it together, for each size. Nothing is sent."""
    out = dict[str, tuple[int, float]]()
    with sessions.a_folder(args) as folder, sessions.a_song(args, folder, 0.0) as (song, _may):
        for size in args.sizes:
            os.environ["ZPKT_DAW_CHAT_TELLS"] = tells(size, base)
            config.rig.cache_clear()
            one = sessions.Session(lambda: Project.load(song), sessions.Recorded())
            _held, names = sessions.with_names(args, one, json.loads(args.file.read_text()))
            began = time.perf_counter()
            one.ready(300)
            if (took := time.perf_counter() - began) > 0.5:
                print(f"what each track plays, measured for the first time: {took:.0f} s")
            if (
                args.kick
                and size == args.sizes[-1]
                and not one_kick(
                    rows := one.talk._what_plays(), kick := [names.new.get(name, name) for name in args.kick.split(",")]
                )
            ):
                print("\n".join(chat_sees.plays(row) for row in rows))
                one.end()
                raise sessions.Stopped(f"{', '.join(kick)} are not found as one kick on every beat")
            one.talk._listens = (1, 4)
            one.talk.shown(ASKS)  # the first time opens plug-ins
            began = time.perf_counter()
            bodies = one.talk.shown(ASKS)
            out[size] = max(len(json.dumps(body)) for body in bodies) // 3, time.perf_counter() - began
            one.end()
    return out


def one_kick(rows: Sequence[Row], names: Sequence[str]) -> bool:
    """Are these tracks known as the layers of one kick on every beat? Without that the wider view has nothing right to tell."""
    return any(
        set(names) <= set(row["tracks"]) and (row["kind"], row["beat"]) == ("kick", "on every beat") for row in rows
    )


def run(what: str, size: str, args: argparse.Namespace, base: frozenset[str], most: float, file: Path) -> tuple[str, float, Any]:  # fmt: skip
    """One replay or one round of goals: why nothing should follow it, mostly "", what it cost, and what came of it."""
    argv = [sys.executable, "-P", "-m", "scripts.sessions", what, "--file", str(args.file), "--ask", "--json", str(file),
            "--most", f"{min(most, ONE_RUN):.2f}", "--minutes", "12", "--quiet", f"{args.quiet:g}"]  # fmt: skip
    argv += ["--project", args.project] if args.project else []
    argv += ["--only", args.only] if args.only else []
    argv += ["--tmp", str(args.tmp)] if args.tmp else []
    argv += ["--names", str(args.names)] if args.names else []
    file.unlink(missing_ok=True)  # of an earlier test
    env = {**args.rig, "ZPKT_DAW_CHAT_TELLS": tells(size, base)}
    done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, check=False)
    print(f"\n===== {size}: {what}\n{done.stdout.strip()}", flush=True)
    told = json.loads(file.read_text()) if file.exists() else []
    if spent := SPENT.findall(done.stdout):
        cost = float(spent[-1])
    else:  # it ended without a word on that. So all that it was allowed counts, if it asked at all
        cost = 0.0 if done.returncode == 2 else min(most, ONE_RUN)
    ended = next((why for why in ENDS if why in done.stdout), "")
    return (f"a run ended with {done.returncode}" if done.returncode else ended), cost, told


def table(rows: dict[str, list[tuple[Any, Any, float]]]) -> str:
    """One line for each size, and then each message that went wrong somewhere, with how often it was right."""
    out = ["| size | messages right | sessions right | goals reached | first sound, middle | 9 of 10 under | dollars a run |", "|---" * 7 + "|"]  # fmt: skip
    each = dict[str, dict[str, list[bool]]]()
    for size, runs in rows.items():
        steps = [
            step
            for told, _goals, _cost in runs
            for one in told
            for step in one["steps"]
            if step["verdict"] != "skipped"
        ]
        whole = [all(s["verdict"] != "wrong" for s in one["steps"]) for told, _goals, _cost in runs for one in told]
        goals = [goal["there"] for _told, some, _cost in runs for goal in some]
        waits = sorted(s["seconds"]["playing"] for s in steps if s["seconds"].get("playing"))
        middle, most = (statistics.median(waits), waits[int(0.9 * (len(waits) - 1))]) if waits else (0.0, 0.0)
        out.append(f"| {size} | {sum(s['verdict'] == 'right' for s in steps)} of {len(steps)} | {sum(whole)} of {len(whole)} "
                   f"| {sum(goals)} of {len(goals)} | {middle:.1f} s | {most:.1f} s | {sum(cost for *_two, cost in runs) / len(runs):.3f} |")  # fmt: skip
        for step in steps:
            its = each.setdefault(f"{step['id']}: {step['say']}", {})
            its.setdefault(size, []).append(step["verdict"] == "right")
    out += ["", "| message | " + " | ".join(rows) + " |", "|---" * (len(rows) + 1) + "|"]
    for says, some in each.items():
        if not all(all(got) for got in some.values()):
            cells = [f"{sum(some[size])} of {len(some[size])}" if size in some else "" for size in rows]
            out.append(f"| {says} | {' | '.join(cells)} |")
    return "\n".join(out)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--file", type=Path, default=sessions.FILE)
    p.add_argument("--project", help="a project of this rig, in a copy. Without it: the file's made-up song")
    p.add_argument("--sizes", nargs="+", choices=tuple(SIZES), default=list(SIZES))
    p.add_argument(
        "--kick", help="tracks, with commas, that have to be found as one kick on every beat. Else nothing is asked"
    )
    p.add_argument("--names", type=Path, help="as in scripts/sessions.py: the song has new names since")
    p.add_argument("--only", help="sessions and goals with this in their name")
    p.add_argument("--ask", action="store_true", help="ask the real model, which costs money")
    p.add_argument("--most", type=float, default=1.0, help="dollars for all of it")
    p.add_argument("--spent", type=float, default=0.0, help="dollars of --most that an earlier run took")
    p.add_argument("--tmp", type=Path, help="where it works. Without it: beside the person's song, on its disk")
    p.add_argument("--times", type=int, default=2)
    p.add_argument("--no-goals", action="store_true", help="only the replays, for a small test")
    p.add_argument("--minutes", type=float, default=50.0, help="after which no new run begins")
    p.add_argument(
        "--quiet", type=float, default=5.0, help="minutes without a change by the person before a run begins"
    )
    p.add_argument("--out", type=Path, default=Path("/tmp/zpkt-tests"))
    args = p.parse_args()
    args.rig = dict(os.environ)  # `measured` works in a data folder of its own, where nobody's songs are listed
    base, began, spent = config.rig().daw_chat_tells, time.time(), args.spent
    try:
        sizes = measured(args, base)
    except sessions.Stopped as why:
        print(f"Stopped: {why}")
        return 2
    fits = [size for size, (tokens, took) in sizes.items() if tokens <= MOST_TOKENS and took <= SLOW_S]
    for size, (tokens, took) in sizes.items():
        print(f"{size:6} {tokens:7} tokens a question, put together in {took:.1f} s" + ("" if size in fits else ". TOO MUCH, left out"))  # fmt: skip
    if not args.ask:
        return 0
    args.out.mkdir(parents=True, exist_ok=True)
    rows = dict[str, list[tuple[Any, Any, float]]]()
    stop, broken = "", False
    for n, size in ((n, size) for n in range(args.times) for size in fits):
        got, cost = dict[str, Any](), 0.0
        for what in ("replay", "goals")[: 1 if args.no_goals else 2]:
            if args.most - spent < LEFT:
                stop = f"${spent:.2f} is spent"
            elif time.time() - began > 60 * args.minutes:
                stop = f"{args.minutes:g} minutes are up"
            if stop:
                break
            stop, one, told = run(what, size, args, base, args.most - spent, args.out / f"{size}-{what}-{n + 1}.json")
            spent, cost = spent + one, cost + one
            if stop:
                broken = stop.startswith("a run ended")
                break
            got[what] = told
        if "replay" in got:  # also where no time was left for its goals
            rows.setdefault(size, []).append((got["replay"], got.get("goals", []), cost))
        if stop:
            print(f"\nStopped: {stop}")
            break
    if rows:
        print(f"\n{table(rows)}")
    print(f"\n${spent:.2f} spent, {(time.time() - began) / 60:.0f} minutes. The answers of each run are in {args.out}")
    return int(broken)


if __name__ == "__main__":
    sys.exit(main())
