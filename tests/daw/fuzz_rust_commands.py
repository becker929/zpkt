"""Made-up sessions of `zpkt daw` commands, each by Python and by Rust from the same folders: the same lines, the same
code and the same files.

    python -m tests.daw.fuzz_rust_commands 0 40 [0.01]     the seeds; needs ZPKT_RUST_DAW, the example `daw` of
                                                           zpkt-project; 0.01 of what is in a set is odd
    python -m tests.daw.fuzz_rust_commands 0 40 damaged    with files that something damaged
"""

from __future__ import annotations

import contextlib
import gzip
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest import mock

from tests.daw import made_up_sets
from tests.daw.fuzz_rust_project import Lines, table
from tests.daw.rust_project import files
from zpkt.ableton_live import config
from zpkt.daw import cli, plan, trust
from zpkt.daw.model import Project

DAW = os.environ.get("ZPKT_RUST_DAW", "")
PLUGINS = ["Serum 2 (vst3)", "Eq8 (native)", "kHs Limiter (vst3)", "Größe (vst2)"]


RENDERS = ["Main_0-32_{:08x}.wav", "Main_0-32_{:08x}.wav", "Kick 2_1.5-1e+06_{:08x}.wav", "Main_first_{:08x}.wav", "Main_first.wav",
           "Main_0-32_silent.wav"]  # fmt: skip


def timeless(found: dict[str, bytes]) -> dict[str, bytes]:
    """The same files without when they were made: a version is unpacked, and the two pack it in ways of their own."""
    out = dict(found)
    for name, held in found.items():
        if name.endswith(".gz"):
            head, _, song = gzip.decompress(held).partition(b"\n")
            out[name] = json.dumps({**json.loads(head), "saved": 0}).encode() + b"\n" + song
        elif name.endswith("daw/settings.json") and b"renders_since" in held:
            out[name] = json.dumps({**json.loads(held), "renders_since": 0}).encode()
    return out


class Session:
    def __init__(self, root: Path, seed: int, odd: float = 0.0) -> None:
        self.root, self.dice, self.odd = root, random.Random(seed), odd
        self.said: list[str] = []
        self.codes: tuple[int | None, int] = (0, 0)
        self.env = {
            "HOME": str(root / "home"), "ZPKT_DATA_DIR": str(root / "data"), "ZPKT_SETS_DIR": str(root / "sets"),
            "ZPKT_PROJECTS_DIR": str(root / "projects"), "ZPKT_RIG_CONFIG": str(root / "rig.toml"), "COLUMNS": "80",
        }  # fmt: skip
        for name in ("home", "data", "sets", "projects/zpkt_b"):
            (root / name).mkdir(parents=True)
        self.sets = [root / "sets/zpkt_a.als", root / "projects/zpkt_b/zpkt_b.als"]
        for n, als in enumerate(self.sets):
            made_up_sets.write(als, 2 * seed + n, odd)

    # ---- a line, by each ---------------------------------------------------------------------------------------------

    def python(self, argv: list[str]) -> dict[str, Any]:
        out, err, code = io.StringIO(), io.StringIO(), 0
        plan.use_trust(None)
        config.rig.cache_clear()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                cli.main(argv)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
                if isinstance(exc.code, str):
                    print(exc.code, file=err)
            except Exception:  # Python shows where in its code; the code it ends with is the same
                return {"code": 1, "out": out.getvalue(), "err": None}
        said = err.getvalue()  # "als": a KeyError, where Rust says what is missing
        return {"code": code, "out": out.getvalue(), "err": None if said == "als\n" else said}

    def rust(self, argv: list[str]) -> dict[str, Any]:
        done = subprocess.run([DAW, *argv], capture_output=True, text=True, env={**os.environ, **self.env})
        return {"code": done.returncode, "out": done.stdout, "err": done.stderr}

    def both(self, argv: list[str]) -> list[str]:
        """What is not the same after this line. Rust's files stay."""
        held = self.root.with_name("held")
        shutil.copytree(self.root, held, symlinks=True)
        one, ours = self.python(argv), timeless(files(self.root))
        shutil.rmtree(self.root)
        held.rename(self.root)
        other, theirs = self.rust(argv), timeless(files(self.root))
        # The disk fills by itself, and each says in its own words why a file is no sound. A version has its time.
        apart = re.compile(
            r"(?<= )\d+(?= GB free)|(?<=is not a sound file ).*|\d{4}-\d\d-\d\d \d\d:\d\d|(?<=\"saved\": )[\d.]+"
        )
        # What zpkt plays in place of Live's without a table is only in Rust, so a plan with it counts otherwise.
        own = argv[0] == "plan" and ("zpkt's own in place" in other["out"] or '"our_own"' in other["out"])
        out = [f"{key}: {one[key]!r} is not {other[key]!r}" for key in ("code", *([] if own else ["out"]), "err")
               if one[key] is not None and apart.sub('', str(one[key])) != apart.sub('', str(other[key]))]  # fmt: skip
        if ours != theirs:
            out.append(f"files: {[name for name in ours.keys() | theirs.keys() if ours.get(name) != theirs.get(name)]}")
        self.said += [other["out"], other["err"]]
        self.codes = (None if one["err"] is None else one["code"], other["code"])
        if one["err"] is None:
            return []  # Python stopped somewhere on the way
        return [f"{argv}: {line}" for line in out]

    # ---- what happens to the folders between the lines ----------------------------------------------------------------

    def projects(self) -> list[Path]:
        return sorted(f.parent for f in self.root.rglob("project.json"))

    def lived_in(self) -> None:
        """Runs, a cache, trips and references, as days of work leave them."""
        dice, now = self.dice, time.time()
        for home in [*self.projects(), *(d for d in (self.root / "fast").glob("*") if d.is_dir())]:
            for name in (
                "patch/1",
                "patch/2",
                "refs/20261201-1",
                "refs/20261202-1",
                "refs/x",
                "lab/2",
                "lab/1",
                "cache",
                "renders",
            ):
                if dice.random() < 0.5:
                    (home / name).mkdir(parents=True, exist_ok=True)
                    for _ in range(dice.randrange(4)):
                        file = home / name / f"{dice.randrange(99)}{dice.choice(['.npy', '.als', '.wav'])}"
                        if name == "renders" and dice.random() < 0.8:
                            file = home / name / dice.choice(RENDERS).format(dice.randrange(9))
                        file.write_bytes(
                            b"x" * dice.choice([0, 100, 60_000, 60_000_000 if dice.random() < 0.05 else 7])
                        )
                        os.utime(file, (now, now - dice.choice([0, 100, 1000.5, dice.random() * 1e6])))
            for n in range(dice.randrange(11)):
                if (home / "project.json").is_file():
                    self.record(home / "runs", n)

    def record(self, runs: Path, n: int) -> None:
        dice = self.dice
        runs.mkdir(exist_ok=True)
        state = dice.choice(["running", "done", "failed"])
        row = {"id": f"2026121{n}-101010-render", "what": "render", "asked": {}, "state": state, "began": 1e9 + n / 7,
               "pid": dice.choice([os.getpid(), 0, 2**22 + 5, None])}  # fmt: skip
        if state == "failed":
            row["error"] = "NeedsLive: 1 stage — “x”"
        if dice.random() < 0.5:
            some = [dice.choice(RENDERS).format(dice.randrange(9)) for _ in range(dice.choice([1, 1, 2]))]
            row["result"] = {"files": {file: {"file": str(runs.with_name("renders") / file)} for file in some}}
            row["began"] = time.time() - dice.random() * 1e6
        elif dice.random() < 0.3:
            row["result"] = {"null": float("-inf"), "db": [1e-7, 1e22, -0.0]}
        (runs / f"{row['id']}.json").write_text(json.dumps(row, indent=1) if dice.random() < 0.95 else "{")
        if dice.random() < 0.8:
            lines = "".join(
                f"10:10:{m:02} line {m} é{dice.choice([chr(10), chr(13), chr(0x2028), ' '])}"
                for m in range(dice.choice([0, 3, 60]))
            )
            (runs / f"{row['id']}.log").write_bytes(lines.encode() + dice.choice([b"", b"\xff\n"]))

    def checked(self) -> None:
        """Checks of plug-ins, as `zpkt daw check` leaves them."""
        dice = self.dice
        rows = [
            {"device": name.split(" (")[0], "kind": name.split("(")[1][:-1], "key": name, "track": dice.choice(["Kick", "Baß"]),
             "index": dice.randrange(3), "start": 0.0, "end": dice.choice([32.0, 7.5]), "at": 1.5, "band_max_db": None,
             "verdict": dice.choice(["exact", "inaudible", "same sound (by ear)", "close", "differs", "silent", "?"]),
             "residual_db": dice.choice([float("-inf"), -90.25, None])}
            for name in PLUGINS for _ in range(dice.randrange(3))]  # fmt: skip
        trust.update(rows, self.root / "data/daw/trust.json")

    def broken(self) -> None:
        """A file of the daw as a full disk or a hand leaves it."""
        dice = self.dice
        found = [f for f in self.root.rglob("*.json") if f.is_file()]
        if not found:
            return
        file = dice.choice(found)
        text = file.read_text()
        try:
            data = json.loads(text)
        except ValueError:
            return
        if dice.random() < 0.3:
            file.write_text(dice.choice(["", "[]", "3", "null", "{", text[: len(text) // 2], text + "x"]))
            return
        at = data  # somewhere in it, another kind of value, or one that is gone
        while at and isinstance(at, dict | list):
            key = dice.choice(list(at) if isinstance(at, dict) else range(len(at)))
            if isinstance(at[key], dict | list) and at[key] and dice.random() < 0.85:
                at = at[key]
                continue
            if dice.random() < 0.4:
                del at[key]
            else:
                at[key] = dice.choice([None, 0, -1, 1.5, "", "x", [], {}, True, 10**30, [1], {"a": 1}])
            break
        file.write_text(json.dumps(data, indent=1))

    # ---- a session ----------------------------------------------------------------------------------------------------

    def line(self) -> list[str]:
        dice = self.dice
        found = self.projects()
        names = [Project.load(folder).data["name"] for folder in found]
        key = dice.choice([*names, *names, *map(str, found)] or ["none"]) if dice.random() < 0.95 else "nobody's"
        kind = dice.choice(
            [
                "import",
                "list",
                "plan",
                "plan",
                "set",
                "set",
                "set",
                "set",
                "trust",
                "status",
                "clean",
                "fast",
                "save",
                "save",
                "versions",
                "open",
                "open",
                "renders",
                "renders",
            ]
        )
        if not found or kind == "import":
            return ["import", dice.choice(["zpkt_a", "zpkt_b", str(self.sets[0]), str(self.sets[1]), "none", "/no/x.als"]),
                    *dice.choice([[], [], ["--name", "Other"], ["--to", f"{self.root}/new//place/"]])]  # fmt: skip
        if kind == "plan":
            return [
                "plan",
                key,
                *dice.choice([[], ["--json"], ["--all"], ["--no-substitutes"], ["--json", "--no-substitutes"]]),
            ]
        if kind == "set":
            lines = Lines(Project.load(dice.choice(found)), dice, "/not/there.wav")
            some = [lines.one() for _ in range(dice.choice([0, 1, 1, 2, 3]))]
            some += [f"{dice.choice(lines.project.tracks)['name']}: clips"] * (dice.random() < 0.3)
            some = [line for line in some if not line.startswith("-")]  # it would be an option
            return ["set", key, *some, *(["--clear"] if dice.random() < 0.2 else [])]
        if kind == "trust":
            which = [
                dice.choice([*PLUGINS, "New (au)"]),
                *dice.choice([["--ours"], ["--ableton-live"], ["--auto"], []]),
            ]
            return ["trust", *dice.choice([[], which, which])]
        if kind in ("status", "clean"):
            more = {"status": ["--json"], "clean": ["--cache-gb", dice.choice(["0.0001", "0", "1e-5", "0.05"])]}[kind]
            return [kind, *dice.choice([[], [key]]), *dice.choice([[], more])]
        if kind == "save":
            called = dice.choice(["one", "one", " Größe  “x” ", "7", "now", "x" * 81, ""])
            return ["save", key, *dice.choice([[], [called], [called]]), *dice.choice([[], [], ["--json"]])]
        if kind == "versions":
            return ["versions", key, *dice.choice([[], ["--json"]])]
        if kind == "open":
            return [
                "open",
                key,
                dice.choice(["1", "1", "2", "3", "one", "Größe “x”", "now"]),
                *dice.choice([[], [], ["--json"]]),
            ]
        if kind == "renders":
            how = dice.choice(
                [[], [], ["--json"], ["--clear"], ["--clear"], ["--keep", "2"], ["--keep", "all"], ["--keep", "0"]]
            )
            return ["renders", *dice.choice([[], [key], [key]]), *how]
        if kind == "fast":
            folder = f"{self.root}/{dice.choice(['fast', 'fast/', 'sets/../fast', 'fast'])}"
            return [
                "fast",
                *dice.choice(
                    [[], [folder], [folder, "--gb", dice.choice(["2", "0.0001", "3.5"])], ["--gb", "5"], ["--off"]]
                ),
            ]
        return ["list"]

    def prepare(self) -> None:
        dice = self.dice
        if dice.random() < 0.15:  # somebody saved the set
            made_up_sets.write(dice.choice(self.sets), dice.randrange(10**6), self.odd)
        if dice.random() < 0.25:
            self.lived_in()
        if dice.random() < 0.15:
            self.checked()
        if (found := self.projects()) and dice.random() < 0.2:
            project = Project.load(dice.choice(found))
            change = dice.randrange(4)
            if change == 0:
                project.data["version"] = 9
            elif change == 1:
                project.data["late"] = {"-3": 64}
            elif change == 2:
                (project.dir / "substitutes.json").write_text(json.dumps(table(project, dice, project.dir)))
            else:
                project.data["source"].pop("als", None)
            project.save()

    def run(self, lines: int = 14) -> list[str]:
        out: list[str] = []
        with mock.patch.dict(os.environ, self.env):
            for _ in range(lines):
                self.prepare()
                out += self.both(self.line())
        return out


def damaged(seed: int, times: int = 6) -> list[str]:
    """After some damage to a file, the lines after which Rust crashed, wrote over a file that Python refuses, or refused
    what Python takes without saying that a file is damaged."""
    with tempfile.TemporaryDirectory() as folder:
        session, out = Session(Path(folder).resolve() / "rig", seed), []
        session.run(5)
        session.lived_in()
        session.checked()
        found = {Project.load(home).data["name"]: home for home in session.projects()}
        lines = [
            ["list"],
            ["trust"],
            ["trust", PLUGINS[0], "--auto"],
            ["fast"],
            ["fast", "--gb", "3"],
            ["status"],
            ["clean"],
        ]
        for name in [*found, *map(str, found.values())]:
            lines += [["plan", name], ["plan", name, "--json"], ["set", name, "Main.volume=-3dB"], ["set", name, "Main: clips"], ["set", name],
                      ["status", name, "--json"], ["set", name, "--clear"]]  # fmt: skip
        whole = session.root.with_name("whole")
        shutil.copytree(session.root, whole)
        with mock.patch.dict(os.environ, session.env):
            for _ in range(times):
                session.broken()
                for argv in session.dice.sample(lines, min(6, len(lines))):
                    was = {name: text for name, text in files(session.root).items() if name.endswith(".json")}
                    session.both(argv)
                    ours, theirs = session.codes
                    wrote = {n for n, t in files(session.root).items() if n.endswith(".json") and was.get(n) != t}
                    if (
                        theirs not in (0, 1)
                        or (ours == 0 and theirs and "is damaged" not in session.said[-1])
                        or (ours != 0 and not theirs and wrote)
                    ):
                        bad = [(n, was[n][:300]) for n, t in files(whole).items() if n in was and was[n] != t]
                        out.append(f"{argv} {session.codes} {sorted(wrote)} {session.said[-1]} {bad[:1]}")
                        break
                shutil.rmtree(session.root)
                shutil.copytree(whole, session.root)
    return out


def differences(seed: int, odd: float = 0.0, lines: int = 14, said: list[str] | None = None) -> list[str]:
    """`said` gets everything that Rust said."""
    with tempfile.TemporaryDirectory() as folder:
        session = Session(Path(folder).resolve() / "rig", seed, odd)
        found = session.run(lines)
    if said is not None:
        said += session.said
    return found


if __name__ == "__main__":
    first, last, bad = int(sys.argv[1]), int(sys.argv[2]), 0
    for seed in range(first, last):
        more = sys.argv[3] if len(sys.argv) > 3 else "0"
        if found := damaged(seed) if more == "damaged" else differences(seed, float(more)):
            bad += 1
            print(seed, *(line[:1200] for line in found[:3]), sep="\n   ")
    print(f"sessions {first} to {last - 1}: {bad} differ")
