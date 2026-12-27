"""Where a project keeps what is read and written most: its cache and the files of its trips to Live.

By default both are in the project's own folder (`<dir>/cache`, `<dir>/patch`). A rig whose projects are on a slow
disk can name a folder on a fast one (`zpkt daw fast DIR`); each project then has a folder of its own there
(`<name>-<8 letters from its path>/cache` and `/patch`), and the project's folder keeps the rest: the project
itself, its blobs, the renders somebody asked for, Live's reference exports and the run records.

Why (measured 27 December 2026 on a rig whose projects are on a USB disk that reads and writes 80 MB a second,
where the internal disk does 400 and more): a trip to Live for one stage of a 72 s song took 14.3 s with everything
on the USB disk and 8.5 s with the cache and the trip's files on the internal disk. Live reads the stages' inputs
from the cache and writes a file a track (25 MB each), the engine reads the inputs of its own sums (2.5 s for eight
of them) and moves Live's files into the cache, which is a rename only when both are on one disk.

The setting is the rig's, not a project's: `<data_dir>/daw/settings.json`, `{"fast_dir": ..., "fast_gb": ...}`.
Everything in the fast folder can be made again, so it has one budget for all projects (`fast_gb`, 10 if not
named): `tidy.trim_fast` deletes the files not used for the longest time, whichever project they belong to.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zpkt.daw import runs
from zpkt.daw.model import Project, sha

FAST_GB = 10.0


def _file() -> Path:
    return runs.home() / "settings.json"


def settings() -> dict[str, Any]:
    try:
        held = json.loads(_file().read_text())
    except (OSError, ValueError):
        return {}
    return held if isinstance(held, dict) else {}


def fast() -> Path | None:
    """The folder on a fast disk, if the rig names one."""
    named = settings().get("fast_dir")
    return Path(str(named)).expanduser() if named else None


def fast_gb() -> float:
    return float(settings().get("fast_gb") or FAST_GB)


def set_fast(folder: Path | None, gb: float | None = None) -> None:
    """Name the fast folder (None: none; the caches go back to being each project's own)."""
    held = settings()
    if folder is None:
        held.pop("fast_dir", None)
    else:
        folder.mkdir(parents=True, exist_ok=True)
        held["fast_dir"] = str(folder)
    if gb is not None:
        held["fast_gb"] = gb
    _file().parent.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps(held, indent=1, sort_keys=True))


def _home(project: Project) -> Path:
    base = fast()
    if base is None:
        return project.dir
    return base / f"{project.data['name']}-{sha(str(project.dir.resolve()).encode())[:8]}"


def cache(project: Project) -> Path:
    """The folder of the project's rendered audio, each file named by its fingerprint."""
    return _home(project) / "cache"


def trips(project: Project) -> Path:
    """The folder that holds a folder for each trip to Live while it lasts."""
    return _home(project) / "patch"


def move_in(project: Project, log: Callable[[str], None] | None = None) -> int:
    """Bring the cache the project kept in its own folder to where it belongs now, once. Answers the bytes moved.
    Only into a cache that is not there yet: one that is there is newer."""
    here, old = cache(project), project.dir / "cache"
    if here == old or here.exists() or not old.is_dir():
        return 0
    files = [f for f in old.iterdir() if f.is_file()]
    moved = sum(f.stat().st_size for f in files)
    if not files:
        return 0
    if log:
        log(f"moving the cache ({moved / 1e9:.1f} GB) to {here}")
    # A move that is cut short leaves no half cache to be taken for a whole one, and two renders that start at once
    # do not write into each other's: each fills a folder of its own and the first to finish names it the cache.
    tmp = here.with_name(f"{here.name}.moving-{os.getpid()}")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        for f in files:
            shutil.copy2(f, tmp / f.name)  # with its time: the cache gives up what was not used for the longest
        tmp.rename(here)
    except OSError:  # the other render was first (or took the files away): its cache is the one
        shutil.rmtree(tmp, ignore_errors=True)
        return 0
    for f in files:
        f.unlink(missing_ok=True)
    return moved
