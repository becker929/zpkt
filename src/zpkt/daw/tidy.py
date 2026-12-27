"""Keeping a project's folder from growing without end.

    tidy.tidy(project)            # what runs left behind: old patch folders, old references, the oldest of the cache
    tidy.trim_cache(project)      # only the cache, down to its budget; the CLI does this after every render

A song-length array is 46 MB and a cold render makes thirty of them, so a night of renders is tens of GB. What goes:

- `patch/<stamp>/`: the files of a trip to Live. Its audio moved into the cache; the rest was only for the trip. A
  folder that holds a set Live refused keeps the set.
- `refs/<stamp>/`: Live's own exports of a whole-song check. The newest stays, to look at.
- `lab/<stamp>/`: Live's exports of a device lab (zpkt.daw.lab). The newest stays.
- `cache/`: until the cache is under its budget, first what the engine made itself (made again in a moment), the
  file not used for the longest first; what Live made (a trip each) only when none of ours is left.

`renders/` is never touched: those are the files somebody asked for.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from zpkt.daw import places
from zpkt.daw.model import Project

CACHE_GB = 12.0


def size(folder: Path) -> int:
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) if folder.is_dir() else 0


def trim_cache(project: Project, budget_gb: float = CACHE_GB) -> int:
    """Delete the cache's least recently used files until it is under `budget_gb`. Answers the bytes freed."""
    return _trim([places.cache(project)], budget_gb)


def trim_fast(budget_gb: float | None = None) -> int:
    """The same for the rig's fast folder as a whole (zpkt.daw.places): every project's cache there shares one
    budget, and the file not used for the longest goes first, whichever project it belongs to."""
    home = places.fast()
    if home is None or not home.is_dir():
        return 0
    return _trim(
        [d / "cache" for d in home.iterdir() if d.is_dir()], places.fast_gb() if budget_gb is None else budget_gb
    )


def _trim(caches: list[Path], budget_gb: float) -> int:
    # What Live made (.wav) cost a trip of ten seconds and more; what the engine made itself (.npy) is made again
    # in a moment. So ours goes first, the oldest first, and Live's only when none of ours is left.
    files = sorted(
        ((f.stat().st_mtime, f.stat().st_size, f) for c in caches if c.is_dir() for f in c.iterdir() if f.is_file()),
        key=lambda x: (x[2].suffix == ".wav", x[0]),
    )
    total, freed = sum(n for _t, n, _f in files), 0
    for _t, n, f in files:
        if total - freed <= budget_gb * 1e9:
            break
        f.unlink(missing_ok=True)
        freed += n
    return freed


def tidy(project: Project, cache_gb: float = CACHE_GB) -> dict[str, Any]:
    freed = {"patch": 0, "refs": 0, "lab": 0, "cache": 0}
    homes = {project.dir / "patch", places.trips(project)}  # also what was left where trips used to be kept
    for folder in sorted(f for patch in homes if patch.is_dir() for f in patch.iterdir()):
        if not folder.is_dir():
            continue  # a set kept at the top (one that made Live quit) stays
        before = size(folder)
        if any(folder.glob("*.als")):
            for f in folder.iterdir():
                if f.suffix != ".als":
                    shutil.rmtree(f) if f.is_dir() else f.unlink()
        else:
            shutil.rmtree(folder)
        freed["patch"] += before - size(folder)
    for kept in ("refs", "lab"):  # Live's own exports of a check, and of a lab: the newest stays, to look at
        home = project.dir / kept
        stamps = sorted(d for d in home.iterdir() if d.is_dir()) if home.is_dir() else []
        newest = max((d for d in stamps if d.name[:1].isdigit()), default=None, key=lambda d: d.name)
        for folder in stamps:
            if folder != newest:
                freed[kept] += size(folder)
                shutil.rmtree(folder)
    freed["cache"] = trim_cache(project, cache_gb) + trim_fast()
    left = {name: size(project.dir / name) for name in ("refs", "renders")}
    left = {"cache": size(places.cache(project)), "patch": size(places.trips(project)), **left}
    return {"freed": freed, "left": left}
