"""Try zpkt-project against Python on many made-up songs and edits: `python -m tests.daw.fuzz_rust_project 0 500`.

It prints each song where the two differ, and ends with a count. ZPKT_RUST_PROJECT names the program, as for
test_rust_project.py, which runs a few of the same songs.
"""

from __future__ import annotations

import copy
import json
import random
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from tests.daw import made_up_sets
from tests.daw.rust_project import Rust, files, python
from zpkt.daw import edits, importer, plan, substitute
from zpkt.daw.model import Project
from zpkt.daw.render import expand_notes

PATHS = ["Gain", "StereoWidth", "Threshold", "Ratio", "Bands.0/ParameterA/Freq", "Bands.3/ParameterA/Gain", "Mode", "Mute",
         "GlobalGain", "LookAhead", "Model", "Balance", "DryWet", "param0", "param1", "param48", "on", "LomId", "Bands.1/",
         "Bands.2//Gain", "./Gain", "Gain/..", "Bands.1/ParameterA/IsOn", "Precision", "/Gain", "param", "ünï"]  # fmt: skip


class Lines:
    """Lines of edits for a song, by chance: most of them make sense."""

    def __init__(self, project: Project, dice: random.Random, wav: str) -> None:
        self.project, self.dice, self.wav = project, dice, wav

    def beat(self) -> str:
        return self.dice.choice(
            ["0", "1", "2.5", "4", "8", "3.3333", "16", "12", "-1", "x", "1e1", "0.1"][: self.dice.choice([9, 12])]
        )

    def level(self) -> str:
        return self.dice.choice(
            ["-6dB", "0.5", "-inf", "0dB", " -3 dB ", "1", "2.5", "+3DB", "off", "abc", "", "-0.3", "1e-3"]
        )

    def flag(self) -> str:
        return self.dice.choice(["on", "off", "true", "False", "1", "0", "yes", "maybe"])

    def points(self) -> str:
        d = self.dice
        beats = sorted(d.choice([0, 1, 2, 2, 4, 4.005, 8.5]) for _ in range(d.randrange(5)))
        if d.random() < 0.05:
            beats.reverse()
        style = d.choice([self.level, self.flag, lambda: d.choice(["0", "1", "0.5", "0.25", "-6dB", "1000", "3"])])
        return " ".join(f"{b:g}:{style().replace(' ', '')}" for b in beats)

    def one(self) -> str:
        d = self.dice
        tracks = self.project.data["tracks"]
        track = d.choice(tracks)
        name = track["name"] if d.random() < 0.98 else "Nobody"
        rack = [
            (p["name"], x) for v in track["devices"] if "rack" in v for p in v["rack"]["pads"] for x in p["devices"]
        ]
        device = "0"
        if rack and d.random() < 0.4:
            pad, inner = d.choice(rack)
            device = d.choice([f"{pad}/{inner['name']}", inner["name"]])
        elif track["devices"]:
            one = d.choice(track["devices"])
            device = d.choice([str(one["index"]), one["name"], edits.SHOWN.get(one["tag"], one["name"])])
        b = self.beat
        kind = d.randrange(16)
        if kind == 0:
            return f"{name}.volume={self.level()}"
        if kind == 1:
            return f"{name}.{d.choice(['pan', 'send1', 'send2', 'send0', 'mute'])}={self.level()}"
        if kind == 2:
            return f" {name}.on = {self.flag()}"
        if kind == 3:
            return f"{name}/{device}.on={self.flag()}"
        if kind == 4:
            return f"{name}: cut {b()} {b()}"
        if kind in (5, 6):
            more = d.choice(
                [
                    "",
                    "",
                    f" until {b()}",
                    f" until {b()} on {d.choice(tracks)['name']}",
                    f" on {name}",
                    " until",
                    " on Nobody",
                ]
            )
            return f"{name}: {d.choice(['move', 'copy'])} {b()} {b()} {d.choice(['to', 'to', 'to', 'at'])} {b()}{more}"
        if kind == 7:
            more = d.choice(["", " length=2", " gain=-3dB pitch=-2", " length=99", " pitch=x"])
            return f"{name}: audio {b()} {d.choice([self.wav, self.wav, '/not/there.wav'])}{more}"
        if kind == 8:
            notes = " ".join(
                d.choice(["36@0+0.5", "43@1+0.25v90", "60@0.5+1v1.5", "bad", "1@1.2.3+1"][: d.choice([3, 3, 5])])
                for _ in range(d.randrange(4))
            )
            return f"{name}: notes {b()} {b()} {notes}"
        if kind == 9:
            return f"{name}: clips"
        if kind in (10, 11):
            return f"{name}.{d.choice(['volume', 'pan', 'on', 'send1', 'send2', 'width'])}@ {self.points()}"
        if kind in (12, 13):
            # Python would write Infinity, which is no JSON; Rust refuses it.
            return f"{name}/{device}.{d.choice(PATHS)}@ {self.points().replace(':-inf', ':-60')}"
        other = d.choice(tracks)["name"]
        if kind == 14:
            options = d.choice(
                [
                    "",
                    f" after={other}",
                    f" out={other}",
                    f" out=main after={other}",
                    f" after={other} out={other}",
                    " out=Main",
                ]
            )
            return f"+track {d.choice(['New one', 'New', other])} {d.choice(['audio', 'midi'])}{options}"
        source = d.choice(["utility gain=-6dB width=0.5", "utility mono=on dc=x", "eq hp=80 bell=1000,-3,2", "eq bell=1,2,3,4", "eq bell=300,-4 beats=4-8.5",
                           "eq beats=0-4 hp=80", "eq hp=80 beats=8-4", "utility beats=1-2", f"from={other}/0 beats=1-2", "eq beats=1.2.3-4", "beats=1-2 eq hp=90",
                           "eq ls=5 gain=-1dB adaptive=on scale=0.5", f"from={other}/0", f"from={name}/{device}", "utility", "eq8 lp48=30000",
                           "chorus", "eq gain=3 hs=8000,3", "comp threshold=-18dB ratio=4 attack=10 release=80 gain=3dB", "comp wet=0.5 knee=0 peak=on makeup=on", "comp",
                           "comp ratio=0.5", "comp threshold=0.25 look=1", "comp gain=2 beats=1-2",
                           "drive drive=9dB out=-6dB", "drive drive=12.5 type=hard wet=0.4 out=-3", "drive", "drive type=warm", "drive out=1"])  # fmt: skip
        return f"{name}/+device {source}{d.choice(['', '', ' at=0', ' at=1', ' at=77'])}"


def whole(value: Any, dice: random.Random) -> Any:
    """Some of the numbers without their ".0", as a song made by hand has them."""
    if isinstance(value, dict):
        return {
            k: whole(v, dice)
            if k in ("start", "end", "loop_start", "loop_end", "start_rel", "notes", "from_s", "to_s", "rel")
            else v
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [whole(v, dice) for v in value]
    return int(value) if isinstance(value, float) and value.is_integer() and dice.random() < 0.5 else value


def table(project: Project, dice: random.Random, folder: Path) -> list[dict[str, Any]]:
    (folder / "a.state").write_bytes(b"processor")
    (folder / "b.state").write_bytes(
        b"VC2!\x00\x00\x00\x00<x><IComponent>5.LqLXsVC</IComponent><IEditController>2.LDC</IEditController></x>"
    )
    eq = {"name": "EQ Eight", "native": {"device": "Eq8", "gain_db": -1.5, "bands": []}}
    plug = {"name": "kHs Limiter", "path": "/x/kHs Limiter.vst3", "state": str(folder / "a.state")}
    other = {**plug, "name": "Other", "state": str(folder / "b.state")}
    gone = {**plug, "state": str(folder / "gone.state")}
    ways = [[plug], [other, eq], [], [{"name": "Rack", "parallel": [[plug, eq], [other]]}], [gone]]
    rows = [{"track": t["name"], "index": d["index"], "tag": d["tag"], "with": dice.choice(ways)}
            for t in project.data["tracks"] for d in t["devices"] if dice.random() < 0.4]  # fmt: skip
    if rows and dice.random() < 0.2:
        rows[0]["tag"] = "Gone"
    return rows


def same(ours: dict[str, Any], theirs: dict[str, Any]) -> bool:
    """The same answer with its keys in the same order, or the same refusal. What Python does not say in words of its own
    (a ValueError, a KeyError) only has to be refused."""
    if "ok" in ours:
        return json.dumps(ours["ok"]) == json.dumps(theirs.get("ok"))
    if ours["why"] == "ProjectError" and "is not a sound file" not in ours["no"]:
        return bool(ours["no"] == theirs.get("no"))
    return "no" in theirs


def looked(project: Project) -> list[dict[str, Any]]:
    def saved(track: Any) -> Any:
        return python(lambda: importer.mixer_as_saved(project, track)).get("ok")

    return [
        {"listed": edits.listed(t), "notes": expand_notes(t["clips"], 1.0, 9.5),
         "saved": saved(t)}
        for t in project.tracks
    ]  # fmt: skip


def differences(rust: Rust, seed: int, folder: Path, odd: float = 0.0, lines: int = 40) -> list[Any]:
    """What the two do not agree on with the song of this number."""
    dice = random.Random(seed)
    als = made_up_sets.write(folder / "song.als", seed, odd)
    ours, theirs = python(lambda: importer.from_als(als, folder / "py").data), rust("import", als=als, to=folder / "rs")
    if not same(ours, theirs):
        return [("import", ours if "no" in ours else "read", theirs if "no" in theirs else "read")]
    if "no" in ours:
        return []
    out: list[Any] = []
    if files(folder / "py") != files(folder / "rs"):
        out.append("the files of the import")
    data = ours["ok"]
    for track in data["tracks"] if dice.random() < 0.3 else []:
        track["clips"] = whole(track["clips"], dice)
    song = Project(folder / "py", data)
    at = {"dir": folder / "rs", "data": data}
    wav = str(Path(__file__).parents[2] / "audio/mlab/calibration/fixtures/x.wav")
    made = Lines(song, dice, next(iter(map(str, folder.glob("*.wav"))), wav))

    def ask(what: Any, do: str, work: Any, **given: Any) -> dict[str, Any]:
        one, other = python(work), rust(do, **{**at, **given})
        if not same(one, other):
            out.append((what, *(json.dumps(x)[:300] if "no" in x else "made" for x in (one, other))))
        return one

    if data["tracks"]:
        for _ in range(lines):
            some = [made.one() for _ in range(dice.choice([1, 1, 2, 4]))]
            ask(some, "apply", lambda some=some: edits.apply(song, some).data, lines=some)
        done = []  # one edit on another
        for _ in range(lines // 4):
            more = [*done, made.one()]
            if "ok" in ask(more, "apply", lambda more=more: edits.apply(song, more).data, lines=more):
                done = more
        kept = python(lambda: edits.apply(song, done).data)["ok"]
        ask(
            done,
            "keep",
            lambda: (lambda p: (edits.keep(p, done), p.data)[1])(Project(folder / "py", copy.deepcopy(data))),
            lines=done,
        )
        for name, held in (("plain", data), ("edited", kept)):
            one = Project(folder / "py", held)
            now = {**at, "data": held}
            coverage = lambda one=one: {  # noqa: E731
                "coverage": plan.coverage(one), "heard": sorted(plan.heard(one)), "stages": [plan.stages(t) for t in one.tracks]
            }  # fmt: skip
            ask((name, "plan"), "plan", coverage, **now)
            ask((name, "track"), "track", lambda one=one: looked(one), **now)
        rows = json.dumps(table(song, dice, folder))
        for name in ("py", "rs"):
            (folder / name / "substitutes.json").write_text(rows)

        def stood_in(work: Any) -> Any:
            said: list[str] = []
            variant = work(said.append)
            return {"data": variant.data if variant is not song else None, "said": said}

        ask("substitutes", "applied", lambda: stood_in(lambda log: substitute.applied(song, log)))
        for _ in range(4):
            some = [made.one()]
            ask(
                ("with substitutes", some),
                "edited",
                lambda some=some: stood_in(lambda log: substitute.edited(song, some, log)),
                lines=some,
            )
        texts = [made.one() + dice.choice(["", ";" + made.one(), "; "]) for _ in range(3)] + [
            "As is ",
            "a.b=1,2, 3",
            "nothing",
        ][: dice.randrange(4)]
        ask(
            texts,
            "variants",
            lambda: [list(v) for v in edits.variants(texts[:2], texts[2:])],
            vary=texts[:2],
            variant=texts[2:],
        )
    if files(folder / "py") != files(folder / "rs"):
        a, b = files(folder / "py"), files(folder / "rs")
        out.append(
            (
                "the files after the edits",
                [(k[:20], k in a, k in b) for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)][:5],
            )
        )
    return out


def main() -> None:
    first, last = int(sys.argv[1]), int(sys.argv[2])
    odd = float(sys.argv[3]) if len(sys.argv) > 3 else 0.0
    rust, bad = Rust(), 0
    for seed in range(first, last):
        with tempfile.TemporaryDirectory() as folder:
            wav = Path(folder) / "ramp.wav"
            sf.write(wav, np.linspace(0.1, 0.9, 30000, dtype=np.float32), 44100, subtype="FLOAT")
            found = differences(rust, seed, Path(folder), odd)
        if found:
            bad += 1
            print(seed, *found[:3], sep="\n  ", flush=True)
        if bad >= 5:
            break
    print(f"songs {first} to {seed}: {bad} differ")


if __name__ == "__main__":
    main()
