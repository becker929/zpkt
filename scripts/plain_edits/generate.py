"""Training data for a small model that reads edits in plain words (the second form, zpkt.daw.say_daw).

    .venv/bin/python scripts/plain_edits/generate.py --out ~/zpkt-plain-edits            # train.jsonl and valid.jsonl
    .venv/bin/python scripts/plain_edits/generate.py --check                             # which patterns the code misreads

`patterns.tsv` has over 1,300 ways to say an edit, each written by hand for what it means. A sentence is a pattern on a
made-up song, alone or two together, with bars before or behind it. It goes through `words.read` and `say_daw.messages`,
as a typed one does. So the model learns on exactly what it will be shown.

Every answer is tried first: `say_daw.steps` has to take it, and it has to give the edit lines that the pattern means. A
sentence that the code turns down by itself is left out, because the model never sees it.

A tenth of the patterns is only in valid.jsonl. So the loss there says how the model does on wording that is new to it,
and not only on new numbers. The sentences of tests/daw/data/plain_asks.json are in neither, not even with other tracks
and numbers in them (`wording`).
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from score_plain_edits import ASKS, made_up

from zpkt.daw import say, say_daw, words
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.say import Step

PATTERNS = Path(__file__).with_name("patterns.tsv")
NAMES = [
    "Kick",
    "Kick 2",
    "Kick top",
    "BD",
    "808",
    "Sub",
    "Sub bass",
    "Bass",
    "Bass DI",
    "Reese",
    "Acid",
    "Acid line",
    "303",
    "Hats",
    "Hats open",
    "Closed hat",
    "Hat loop",
    "HH 16",
    "Shaker",
    "Clap",
    "Clap 2",
    "Snare",
    "Snare rim",
    "Rim",
    "Ride",
    "Crash",
    "Toms",
    "Perc",
    "Perc loop",
    "Congas",
    "Tops",
    "Break",
    "Amen",
    "Drums",
    "Drum bus",
    "Low end",
    "Lead",
    "Lead 2",
    "Synth lead",
    "Pad",
    "Pad warm",
    "Strings",
    "Choir",
    "Keys",
    "Rhodes",
    "Piano",
    "Organ",
    "Stab",
    "Stabs",
    "Chords",
    "Pluck",
    "Arp",
    "Arp high",
    "Bell",
    "Vocal",
    "Vox",
    "Vox chop",
    "Lead vocal",
    "Backing vox",
    "Adlibs",
    "Guitar",
    "Gtr clean",
    "Brass",
    "FX",
    "Riser",
    "Downlifter",
    "Impact",
    "Noise",
    "Vinyl",
    "Texture",
    "Atmos",
    "Field rec",
    "Synths",
    "Music",
    "Drone",
    "Siren",
    "Fills 4",
    "Glitch",
    "Reverse",
    "Sample",
]
RETURNS = [
    ("Reverb", "Delay"),
    ("A-Reverb", "B-Delay"),
    ("Verb", "Echo"),
    ("A-Hall", "B-Ping Pong"),
    ("Plate", "Dub delay"),
]
# How often each kind is taken: levels and refusals matter most.
WEIGHT = {"level": 5.0, "ask": 3.0, "pan": 1.6, "send": 2.0, "eq": 2.4, "fade": 2.6, "mute": 2.0, "unmute": 0.7, "cut": 1.2,
          "move": 1.2, "copy": 1.4, "tempo": 0.8, "cannot": 1.6}  # fmt: skip
PLACED = ("level", "pan", "send", "mute", "unmute")  # these may be for some bars only
PAIRED = ("level", "pan", "send", "eq", "mute", "unmute")  # these may come two together


def load() -> dict[str, list[str]]:
    kinds = defaultdict(list)
    for line in PATTERNS.read_text().splitlines():
        kind, pattern = line.split("\t")
        kinds[kind].append(pattern)
    return dict(kinds)


def song(rng: random.Random, folder: Path) -> Project:
    names = rng.sample(NAMES, rng.randint(4, 14))
    tracks = [[name, "audio", round(rng.uniform(-18, 0), 1), rng.choice([0, 0, -0.2, 0.3])] for name in names]
    returns = rng.choice(RETURNS)
    tracks = [[*row, [round(rng.uniform(-30, -6), 1) for _ in returns]] for row in tracks]
    return made_up(
        {"tempo": rng.randint(80, 174), "bars": rng.randint(32, 200), "tracks": tracks, "returns": returns}, folder
    )


def number(rng: random.Random, low: float, high: float, step: float) -> str:
    return f"{round(rng.uniform(low, high) / step) * step:.2f}".rstrip("0").rstrip(".")


def spelled(rng: random.Random, sentence: str) -> str:
    """Now and then a number of dB in letters, as people dictate."""
    names = {
        n: word
        for word, n in words.COUNT.items()
        if isinstance(n, int) and " " not in word and word not in ("a", "another")
    }
    if rng.random() < 0.12:
        return re.sub(r"(?<![\d.\-])(\d+)(?=\s+(?:dB|decibels))", lambda m: names.get(int(m[1]), m[1]), sentence)
    return sentence


class Sentence:
    """A pattern on a song: what is typed, what the model should answer, and the steps that are meant."""

    def __init__(self, rng: random.Random, project: Project, kind: str, pattern: str, track: str) -> None:
        n, m = number(rng, 0.5, 9, rng.choice([1, 0.5, 0.1])), number(rng, 6, 30, 1)
        if kind in ("level.to", "fade.to", "fade.fromto", "fade.into"):
            n = number(rng, 1, 24, rng.choice([1, 0.5]))
        hz = rng.choice(
            [
                30,
                40,
                60,
                80,
                100,
                120,
                150,
                200,
                250,
                300,
                400,
                500,
                800,
                1000,
                1500,
                2000,
                3000,
                5000,
                8000,
                10000,
                12000,
            ]
        )
        far, percent = number(rng, 0.05, 1, 0.05), rng.random() < 0.5
        send_db = rng.random() < 0.6
        level = number(rng, 3, 30, 1) if send_db else number(rng, 0.05, 1, 0.05)
        back = rng.choice([t["name"] for t in project.returns])
        bars = say.BAR and int(project.end_beat() // say.BAR)
        first = rng.randint(1, bars - 9)
        last = min(bars, first + rng.choice([1, 2, 4, 8, 16]) - 1)
        goal = rng.randint(1, bars - 8)
        shown_hz = (f"{hz / 1000:g}{rng.choice(['k', ' kHz', 'k'])}" if hz >= 1000 and rng.random() < 0.7
                    else f"{hz}{rng.choice([' Hz', 'Hz', ' hz'])}")  # fmt: skip
        self.span, self.kind = (first, last), kind
        fill = {
            "t": rng.choice([track, track.lower(), track.lower()]), "n": n, "m": m, "h": shown_hz,
            "p": f"{float(far) * 100:g}%" if percent else far, "s": f"-{level} dB" if send_db else level,
            "r": rng.choice([back, back.lower(), re.sub(r"^[AB]-", "", back).lower()]), "g": f"bar {goal}",
            "b": place(rng, first, last, bars) if last > first else f"bar {first}",
            "v": str(rng.randint(80, 174) if kind == "tempo.to" else rng.randint(1, 12)),
        }  # fmt: skip
        self.text = pattern.format(**fill)
        v, w, side = float(n), float(m), float(far) * 100 if percent else float(far)
        pan, z = float(far), round(float(level) * (-1 if send_db else 1), 4)
        bands = dict.fromkeys(("bell", "ls", "hs"))
        head, _dot, tail = kind.partition(".")
        a: dict[str, Any] | None = None
        s = Step(head, track)
        if kind in ("level.down", "level.up"):
            v = -v if tail == "down" else v
            a, s = {"do": "level", "track": track, "by": v}, Step("volume", track, by=v)
        elif kind in ("level.to", "level.zero"):
            v = -v if tail == "to" else 0.0
            a, s = {"do": "level", "track": track, "to": v}, Step("volume", track, to=v)
        elif kind in ("pan.left", "pan.right"):
            a = {"do": "pan", "track": track, "side": tail, "far": side}
            s = Step("pan", track, to=-pan if tail == "left" else pan)
        elif head == "pan":
            a = {"do": "pan", "track": track, "side": tail.removeprefix("hard")}
            s = Step("pan", track, to={"hardleft": -1.0, "center": 0.0, "hardright": 1.0}[tail])
        elif kind == "send.to":
            a, s = (
                {"do": "send", "track": track, "return": back, "to": z},
                Step("send", track, to=z, db=send_db, back=back),
            )
        elif kind == "send.off":
            a, s = {"do": "send_off", "track": track, "return": back}, Step("send", track, to=0.0, db=False, back=back)
        elif head == "eq":
            band, _dot, way = tail.partition(".")
            db = {"db": -v if way == "down" else v} if band in bands else {}
            a = {"do": "eq", "track": track, "band": band, "hz": hz, **db}
            s = Step("eq", track, band=f"{band}={hz:g}" + (f",{db['db']:g}" if db else ""))
        elif head == "fade":
            low = -float("inf")
            a, s = {
                "out": ({"do": "fade_out", "track": track}, Step("fade", track, to=low)),
                "in": ({"do": "fade_in", "track": track}, Step("fade", track, by=0.0, begin=low)),
                "into": ({"do": "fade_in", "track": track, "to": -v}, Step("fade", track, to=-v, begin=low)),
                "to": ({"do": "fade", "track": track, "to": -v}, Step("fade", track, to=-v)),
                "fromto": ({"do": "fade", "track": track, "from": -w, "to": -v}, Step("fade", track, to=-v, begin=-w)),
                "pan": ({"do": "fade_pan", "track": track, "from": -side, "to": side},
                        Step("fade", track, to=pan, begin=-pan, db=False, what="pan")),
            }[tail]  # fmt: skip
        elif head in ("mute", "unmute", "cut", "move", "copy"):
            a, s.goal = {"do": head, "track": track}, goal if head in ("move", "copy") else None
        elif head == "tempo":
            value = float(fill["v"])
            a = (
                {"do": "tempo", "to": value}
                if tail == "to"
                else {"do": "tempo", "by": -value if tail == "down" else value}
            )
        elif head == "ask":
            a = {"do": "ask", "for": "amount" if tail == "amount" else "meaning"}
        else:
            a = {"do": "cannot"}
        if "{b}" in pattern:
            s.bars = self.span
        self.answer, self.step = {k: int(x) if isinstance(x, float) and x == int(x) else x for k, x in a.items()}, s
        self.edits = head not in ("ask", "cannot", "tempo")


def place(rng: random.Random, first: int, last: int, _bars: int) -> str:
    return rng.choice(
        [f"bars {first} to {last}", f"bars {first}-{last}", f"bar {first} to {last}", f"bars {first} through {last}"]
    )


def somewhere(rng: random.Random, first: int, last: int, bars: int) -> tuple[str, tuple[int, int]]:
    """Some bars as they are said beside an edit, and which they are."""
    long = last - first + 1
    span = place(rng, first, last, bars) if long > 1 else f"bar {first}"
    ways = [(f"{rng.choice(['in', 'for', 'during', 'over', 'from', 'on'])} {span}", (first, last))] * 5
    ways += [(f"from bar {first} {rng.choice(['on', 'onwards'])}", (first, bars)), (f"until bar {last + 1}", (1, last)),
             (f"in the first {max(2, long)} bars", (1, max(2, long))),
             (f"{rng.choice(['in', 'for'])} the last {max(2, long)} bars", (bars - max(2, long) + 1, bars))]  # fmt: skip
    return rng.choice(ways)


def whole(rng: random.Random, project: Project, kinds: dict[str, list[str]]) -> tuple[str, list[Sentence], str]:
    """One sentence as somebody would type it, the edits in it, and which patterns it is made of."""
    heads = sorted({kind.partition(".")[0] for kind in kinds})

    def pick(among: list[str]) -> str:
        head = rng.choices(among, [WEIGHT[h] for h in among])[0]
        some = [kind for kind in kinds if kind.partition(".")[0] == head]
        return rng.choices(some, [len(kinds[kind]) for kind in some])[0]

    names = [t["name"] for t in project.tracks if t["kind"] == "audio"]
    kind = pick(heads)
    one = Sentence(rng, project, kind, rng.choice(kinds[kind]), rng.choice([*names] * 6 + ["Main"] * 2) if kind.startswith("level")
                   else rng.choice(names))  # fmt: skip
    said, text = [one], one.text
    head = kind.partition(".")[0]
    bars = int(project.end_beat() // say.BAR)
    if head in PAIRED and rng.random() < 0.25:
        kind = pick([h for h in PAIRED if h in heads])
        two = Sentence(
            rng, project, kind, rng.choice(kinds[kind]), rng.choice([n for n in names if n != one.step.track])
        )
        if not {"mute", "unmute"} & {one.kind, two.kind} or rng.random() < 0.7:
            text = one.text.rstrip(".?!") + rng.choice([" and ", ", ", ", then ", " and ", ". "]) + two.text
            said.append(two)
    elif head in PLACED and one.step.bars is None and rng.random() < 0.35:
        words_, span = somewhere(rng, *one.span, bars)
        text = f"{words_}, {text}" if rng.random() < 0.3 else f"{text.rstrip('.?!')} {words_}"
        one.step.bars = span
    text = spelled(rng, text)
    if rng.random() < 0.15:
        text = rng.choice(["ok ", "hey, ", "please ", "can you ", "so ", "now ", "actually, "]) + text
    if rng.random() < 0.35:
        text = text[0].upper() + text[1:]
    if rng.random() < 0.2 and text[-1].isalnum():
        text += rng.choice([".", ".", "!", " please", " thanks"])
    return text, said, "+".join(s.kind for s in said)


def example(project: Project, text: str, said: list[Sentence]) -> tuple[dict[str, Any] | None, str]:
    """The example for the training file, or why the code would not come to ask the model, or not take its answer."""
    try:
        read = words.read(project, text)
    except words.Unclear as why:
        return None, f"not read: {why}"
    named = [s.step.track for s in said]
    if read.tracks and set(read.tracks) != set(named):
        return None, f"other tracks: {', '.join(sorted(set(read.tracks) ^ set(named)))}"
    if not read.tracks and said[0].kind.partition(".")[0] != "tempo":
        return None, "no track"
    answer = json.dumps({"edits": [s.answer for s in said]}, separators=(",", ":"), ensure_ascii=False)
    if any(s.edits for s in said):
        try:
            got = say.lines(project, say_daw.steps(read, answer, project.tempo))
            want = say.lines(project, [s.step for s in said])
        except ProjectError as why:
            return None, f"refused: {why}"
        if got != want:
            return None, f"other lines: {got} for {want}"
    return {"messages": [*say_daw.messages(read), {"role": "assistant", "content": answer}]}, ""


def wording(text: str, names: list[str]) -> str:
    """A sentence without its tracks and numbers: two that say it the same way give the same."""
    text = text.lower()
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(rf"\b{re.escape(name.lower())}\b", "T", text)
    return " ".join(re.findall(r"[^\W\d]+|#", re.sub(r"-?\d+(\.\d+)?k?\b", "#", text)))


def names(project: Project) -> list[str]:
    """How a song's tracks and returns may be said."""
    said = [t["name"] for t in project.tracks]
    return [*said, *(re.sub(r"^[AB]-", "", name) for name in said)]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--count", type=int, default=12000)
    p.add_argument("--valid", type=int, default=600)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out", type=Path)
    p.add_argument(
        "--check", action="store_true", help="try each pattern a few times and list what the code turns down"
    )
    args = p.parse_args()
    rng, kinds = random.Random(args.seed), load()
    tests = json.loads(ASKS.read_text())
    with tempfile.TemporaryDirectory() as folder:
        tested = names(made_up(tests["song"], Path(folder) / "tested"))
        known = {wording(row["say"], tested) for part in ("asks", "unseen") for row in tests[part]}
        if args.check:
            why = Counter[tuple[str, str, str]]()
            tried = 0
            for kind, patterns in kinds.items():
                for pattern in patterns:
                    for _ in range(4):
                        project = song(rng, Path(folder) / "song")
                        one = Sentence(rng, project, kind, pattern, rng.choice([t["name"] for t in project.tracks[:4]]))
                        _made, no = example(project, one.text, [one])
                        tried += 1
                        if no:
                            why[(kind, pattern, re.sub(r"[\d.]+", "#", no)[:110])] += 1
            for (kind, pattern, no), n in sorted(why.items()):
                print(f"{n} of 4  {kind:14} {pattern}\n        {no}")
            print(f"{sum(why.values())} of {tried} turned down")
            return
        held = {kind: set(rng.sample(patterns, max(1, len(patterns) // 10))) for kind, patterns in kinds.items()}
        parts = {
            "train": ({k: [x for x in v if x not in held[k]] for k, v in kinds.items()}, args.count),
            "valid": ({k: sorted(held[k]) for k in kinds}, args.valid),
        }
        for name, (some, count) in parts.items():
            made, down, seen, mix = list[dict[str, Any]](), 0, set[str](), Counter[str]()
            while len(made) < count:
                if len(made) % 5 == 0 or not made:
                    project = song(rng, Path(folder) / "song")
                text, said, kind = whole(rng, project, some)
                if wording(text, names(project)) in known or text in seen:
                    continue
                row, no = example(project, text, said)
                if row is None:
                    down += 1
                    continue
                seen.add(text)
                mix[kind.partition(".")[0] if "+" not in kind else "two edits"] += 1
                made.append(row)
            print(f"{name}: {len(made)} examples, {down} more turned down by the code; {dict(mix.most_common())}")
            if args.out:
                args.out.mkdir(parents=True, exist_ok=True)
                lines = (json.dumps(row, separators=(",", ":"), ensure_ascii=False) for row in made)
                (args.out / f"{name}.jsonl").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
