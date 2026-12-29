"""The rig's own Live sets, read by Python and by Rust into a folder that is thrown away: are the files the same?

    ZPKT_RUST_PROJECT=.../examples/answer python -m tests.daw.try_rust_on_sets [MINUTES]

It only reads the sets and the projects, and it names none of them: a set is its number, by the time it was saved.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from tests.daw.fuzz_rust_project import same
from tests.daw.rust_project import Rust, files, python
from zpkt.ableton_live import config
from zpkt.daw import importer, plan, runs, substitute
from zpkt.daw.model import Project


def sets() -> list[Path]:
    """The newest first: they are the ones that are worked on."""
    rig = config.rig()
    homes = [rig.sets_dir, rig.projects_dir or rig.sets_dir.parent / "projects"]
    found = {f.resolve() for home in homes if home.is_dir() for f in home.rglob("*.als") if "Backup" not in f.parts}
    return sorted(found, key=lambda f: -f.stat().st_mtime)


def planned(project: Project) -> dict[str, Any]:
    stages = [plan.stages(track) for track in project.tracks]
    return {"coverage": plan.coverage(project), "heard": sorted(plan.heard(project)), "stages": stages}


def read(rust: Rust, als: Path, folder: Path) -> tuple[str, float, float]:
    """What came out, and the seconds that each took."""
    began = time.perf_counter()
    ours = python(lambda: importer.from_als(als, folder / "py").data)
    middle = time.perf_counter()
    theirs = rust("import", als=als, to=folder / "rs")
    took = middle - began, time.perf_counter() - middle
    if "no" in ours or "no" in theirs:
        both = "no" in ours and "no" in theirs
        return ("both refuse it" if both else f"one refuses it ({'Python' if 'no' in ours else 'Rust'})"), *took
    one, other = files(folder / "py"), files(folder / "rs")
    apart = [name for name in one.keys() | other.keys() if one.get(name) != other.get(name)]
    if apart:
        blobs = sum(name.startswith("blobs") for name in apart)
        where = first_apart(json.loads(one["project.json"]), json.loads(other["project.json"]))
        return f"DIFFERS: {len(apart)} files, {blobs} of them blobs; first at {where}", *took
    project = Project(folder / "py", ours["ok"])
    if not same(python(lambda: planned(project)), rust("plan", dir=folder / "rs")):
        return "DIFFERS: the plan", *took
    return "the same", *took


def first_apart(one: Any, other: Any, at: str = "") -> str:
    """Where two songs part, by keys and places and never by a name."""
    if type(one) is type(other) and isinstance(one, dict) and list(one) == list(other):
        return next((said for k in one if (said := first_apart(one[k], other[k], f"{at}/{k}"))), "")
    if isinstance(one, list) and isinstance(other, list) and len(one) == len(other):
        return next(
            (said for n, (a, b) in enumerate(zip(one, other, strict=True)) if (said := first_apart(a, b, f"{at}/{n}"))),
            "",
        )
    if isinstance(one, float) and isinstance(other, float) and one != other:
        return f"{at}: {one - other:g} apart"
    return "" if one == other and type(one) is type(other) else at


def stood_in(rust: Rust, folder: Path) -> bool:
    """Does a project of the rig get the same stand-ins from both?"""
    project, said = Project.load(folder), list[str]()
    ours = python(lambda: substitute.applied(project, said.append).data)
    theirs = rust("applied", dir=folder)
    if "no" in ours or "no" in theirs:
        return same(ours, theirs)
    data = theirs["ok"]["data"] or project.data  # null: it has none
    return same(ours, {"ok": data}) and theirs["ok"]["said"] == said


def main() -> None:
    until = time.monotonic() + 60 * float(sys.argv[1] if len(sys.argv) > 1 else 10)
    rust, found, counts, times = Rust(), sets(), dict[str, int](), [0.0, 0.0]
    for n, folder in enumerate(runs.projects().values()):
        print(f"project {n}: stand-ins {'the same' if stood_in(rust, folder) else 'DIFFER'}", flush=True)
    for n, als in enumerate(found):
        if time.monotonic() > until:
            print(f"out of time after {n} of {len(found)} sets")
            break
        with tempfile.TemporaryDirectory() as work:
            said, *took = read(rust, als, Path(work))
        counts[said.split(":")[0]] = counts.get(said.split(":")[0], 0) + 1
        times = [a + b for a, b in zip(times, took, strict=True)]
        if said != "the same":
            print(f"set {n}: {said}", flush=True)
    print(f"{len(found)} sets: {counts}; Python {times[0]:.1f} s, Rust {times[1]:.1f} s")


if __name__ == "__main__":
    main()
