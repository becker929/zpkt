"""Keeping a project's folder from growing without end.

    tidy.tidy(project)            # what runs left behind: old patch folders, old references, the oldest of the cache
    tidy.trim(project)            # only the caches, down to their budgets, and old renders; done after every render

A song-length array is 46 MB and a cold render makes thirty of them, so a night of renders is tens of GB. What goes:

- `patch/<stamp>/`: the files of a trip to Live. Its audio moved into the cache; the rest was only for the trip. A
  folder that holds a set Live refused keeps the set.
- `refs/<stamp>/`: Live's own exports of a whole-song check. The newest stays, to look at.
- `lab/<stamp>/`: Live's exports of a device lab (zpkt.daw.lab). The newest stays.
- `cache/`: until the cache is under its budget, the file not used for the longest first, Live's or ours.

`renders/` is not touched here. Where the rig says how many renders of a song stay, `trim` sees to that
(zpkt.daw.renders). `exports/` and `versions/` are never touched: those are what somebody meant to keep.
"""

from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path
from typing import Any

from zpkt.daw import places
from zpkt.daw.model import Project

CACHE_GB = 12.0


def size(folder: Path) -> int:
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) if folder.is_dir() else 0


def trim(project: Project) -> None:
    """Bring the project's cache and the fast folder under their budgets, and let old renders go (zpkt.daw.renders). That takes a while where a cache is large or
    its disk is slow: while plug-ins are kept open it waits until nobody does (`keep.Prover`)."""
    from zpkt.daw import renders

    trim_cache(project)
    trim_fast()
    renders.trim(project)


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
    # The file not used for the longest goes first, whoever made it (a file's time is set anew each time it is
    # read). Live's files used to outrank ours; then a cache full of Live's old variants deleted everything the
    # renderer made the moment it was written, and every render of ours began from nothing.
    files = list[tuple[float, int, Path]]()
    for held in (held for c in caches if c.is_dir() for held in os.scandir(c)):
        with contextlib.suppress(FileNotFoundError):  # a render that runs beside this gave it its real name just now
            if held.is_file():
                files.append((held.stat().st_mtime, held.stat().st_size, Path(held)))
    files.sort()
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
