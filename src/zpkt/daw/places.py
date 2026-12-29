"""Where a project keeps what is read and written most: its cache and the files of its trips to Live.

By default both are in the project's own folder (`<dir>/cache`, `<dir>/patch`). A rig whose projects are on a slow
disk can name a folder on a fast one (`zpkt daw fast DIR`); each project then has a folder of its own there
(`<name>-<8 letters from its path>/cache` and `/patch`), and the project's folder keeps the rest: the project
itself, its blobs, the renders somebody asked for, Live's reference exports and the run records.

Why (measured 27 December 2026 on a rig whose projects are on a USB disk that reads and writes 80 MB a second,
where the internal disk does 400 and more): a trip to Live for one stage of a 72 s song took 14.3 s with everything
on the USB disk and 8.5 s with the cache and the trip's files on the internal disk. Live reads the stages' inputs
from the cache and writes a file a track (25 MB each), the renderer reads the inputs of its own sums (2.5 s for eight
of them) and moves Live's files into the cache, which is a rename only when both are on one disk.

The setting is the rig's, not a project's: `<data_dir>/daw/settings.json`, `{"fast_dir": ..., "fast_gb": ...}`. How many
renders of a song stay is there as well (`renders`).
Everything in the fast folder can be made again, so it has one budget for all projects (`fast_gb`, 10 if not
named): `tidy.trim_fast` deletes the files not used for the longest time, whichever project they belong to.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zpkt.daw import runs
from zpkt.daw.model import Project, sha

FAST_GB = 10.0
KEPT = "sound of plug-ins kept open is apart"  # in a cache's note: it holds none of it under a plain name
KEPT_SINCE = 1798484400.0  # 28 December 2026, 19:00 UTC: before then no render used plug-ins that were kept open


_versions: dict[Path, tuple[int, str]] = {}  # as they were read, each with the time of its file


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


def renders() -> tuple[int, float]:
    """How many renders of a song stay by themselves (0: all of them), and since when that holds (zpkt.daw.renders)."""
    held = settings()
    try:
        return max(0, int(held.get("renders_kept") or 0)), float(held.get("renders_since") or 0.0)
    except (TypeError, ValueError):
        return 0, 0.0


def set_renders(keep: int) -> None:
    """From now on so many renders of a song stay. 0: all of them. What is there already is not touched by itself."""
    held = settings()
    if not keep:
        held.pop("renders_kept", None), held.pop("renders_since", None)
    else:
        held["renders_since"] = held.get("renders_since") or time.time()
        held["renders_kept"] = keep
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


def near(project: Project) -> Path | None:
    """The folder on the fast disk where the project's renders are written first (zpkt.daw.wav), if there is one."""
    return _home(project) / "renders" if fast() is not None else None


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
    with contextlib.suppress(OSError):
        shutil.copy2(old.with_name("versions.json"), here.with_name("versions.json"))  # what made it goes with it
    for f in files:
        f.unlink(missing_ok=True)
    return moved


def elsewhere(project: Project) -> dict[str, Path]:
    """Every file in the caches of the rig's other projects, by name. A file is named by the fingerprint of what
    made it, and that does not know which project asked: a copy of a set finds what the original had made.

    Nor does it know which version of Live or of a plug-in made it. So a cache is left out when the note beside it
    names another version of one this project uses, or when it has no note."""
    here, now = cache(project), versions(project)
    base = fast()
    if base is None or not base.is_dir():
        return {}
    found: dict[str, Path] = {}
    for other in base.iterdir():
        folder = other / "cache"
        if folder != here and folder.is_dir():
            made_by = _noted(other)
            if made_by is None or any(made_by.get(name, version) != version for name, version in now.items()):
                continue
            for file in folder.iterdir():
                ours = file.suffix == ".npy" and KEPT in made_by  # else some of it may be from before `_sweep`
                if (ours or file.suffix in (".wav", ".link")) and not {".tmp", ".near"} & set(file.suffixes):
                    found.setdefault(file.name, file)
    return found


def _noted(home: Path) -> dict[str, str] | None:
    """The versions that filled the cache in `home`, as `current` wrote them down; None when nobody did."""
    try:
        held = json.loads((home / "versions.json").read_text())
    except (OSError, ValueError):
        return None
    return held if isinstance(held, dict) else None


def versions(project: Project) -> dict[str, str]:
    """What made the cache's audio and could change under it: Live, and each plug-in the project's tracks carry."""
    import plistlib

    from zpkt.ableton_live import config

    def version(bundle: Path) -> str:
        plist = bundle / "Contents" / "Info.plist"
        try:
            stamp = plist.stat().st_mtime_ns
            if (known := _versions.get(plist)) is not None and known[0] == stamp:
                return known[1]
            info = plistlib.loads(plist.read_bytes())
        except (OSError, ValueError):
            return ""
        _versions[plist] = stamp, said(info)
        return _versions[plist][1]

    def said(info: dict[str, Any]) -> str:
        return f"{info.get('CFBundleShortVersionString', '')} ({info.get('CFBundleVersion', '')})"

    found = {"Live": version(Path("/Applications") / f"{config.rig().live_app}.app")}
    for track in project.tracks:
        for device in track["devices"]:
            if device.get("path"):
                found[device["path"]] = version(Path(device["path"]))
    return found


def _sweep(folder: Path) -> int:
    """Take out what may have been made by plug-ins kept open while such sound was still kept like any other."""
    found = 0
    for file in folder.glob("*.npy") if folder.is_dir() else []:
        with contextlib.suppress(OSError):
            made = file.stat()
            if getattr(made, "st_birthtime", made.st_mtime) >= KEPT_SINCE:
                file.unlink()
                found += 1
    return found


def current(project: Project, log: Callable[[str], None] | None = None) -> bool:
    """Empty the project's cache when Live or one of its plug-ins is another version than the one that filled it
    (a note beside the cache says which did). Answers whether the cache was kept."""
    note, now, was = _home(project) / "versions.json", versions(project), _noted(_home(project))
    changed = [name for name in now if was is not None and name in was and was[name] != now[name]]
    if changed:
        folder = cache(project)
        for file in folder.iterdir() if folder.is_dir() else []:
            if file.is_file():
                file.unlink(missing_ok=True)
        if log:
            names = ", ".join(Path(name).stem for name in changed)
            log(f"cache emptied: {names} changed version since it was filled")
    if KEPT not in (was or {}):
        found = _sweep(cache(project))
        if found and log:
            log(f"{found} sounds taken out of the cache: plug-ins kept open may have made them (they are made anew)")
        now = {**now, KEPT: "1"}
    if was != {**(was or {}), **now}:
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(json.dumps({**(was or {}), **now}, indent=1, sort_keys=True))
    return not changed
