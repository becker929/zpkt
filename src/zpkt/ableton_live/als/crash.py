"""The start of the latest crash report macOS wrote about Live: what went wrong, on which thread, and where.

    zpkt ableton_live als crash          # the newest report
    zpkt ableton_live als crash --all    # a line for each: when, and where in Live (the same place, the same crash)

A report (`.ips`) is two JSON documents: a line about the app, then the crash. Only the thread that failed is shown.
Nothing is sent anywhere.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REPORTS = Path("~/Library/Logs/DiagnosticReports")
FRAMES = 25


def reports(folder: Path | None = None) -> list[Path]:
    """Live's crash reports, the newest first."""
    home = (folder or REPORTS).expanduser()
    found = [f for f in home.glob("*.ips") if f.name.startswith(("Live-", "Live_", "Ableton"))]
    return sorted(found, key=lambda f: f.stat().st_mtime, reverse=True)


def _read(file: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    head, _line, rest = file.read_text(errors="replace").partition("\n")
    return json.loads(head), json.loads(rest)


def _thread(body: dict[str, Any]) -> dict[str, Any]:
    at, threads = body.get("faultingThread"), body.get("threads", [])
    return threads[at] if isinstance(at, int) and at < len(threads) else {}


def _where(body: dict[str, Any], frame: dict[str, Any]) -> tuple[str, str]:
    """(what the code is part of, the place in it)"""
    index, images = frame.get("imageIndex", -1), body.get("usedImages", [])
    image = images[index].get("name", "?") if 0 <= index < len(images) else "?"
    return image, frame.get("symbol") or hex(frame.get("imageOffset", 0))


def line(file: Path, frames: int = 4) -> str:
    """One report in a line. Two of the same version of Live with the same places are the same crash."""
    app, body = _read(file)
    places = " < ".join(" ".join(_where(body, f)) for f in _thread(body).get("frames", [])[:frames])
    return f"{file.name}: {app.get('app_version', '?')}, {places or 'no thread is named'}"


def top(file: Path, frames: int = FRAMES) -> list[str]:
    app, body = _read(file)
    out = [f"{file.name}: {app.get('app_name', '?')} {app.get('app_version', '?')}, {body.get('captureTime', '?')}"]
    if body.get("procLaunch"):
        out.append(f"started {body['procLaunch']}")
    exception, ended = body.get("exception", {}), body.get("termination", {})
    out.append(" ".join(str(exception[k]) for k in ("type", "signal", "subtype") if exception.get(k)) or "no exception")
    if ended.get("indicator"):
        out.append(f"ended by {ended.get('namespace', '?')}: {ended['indicator']}")
    for source, lines in body.get("asi", {}).items():  # what the program itself said last
        out += [f"{source}: {line}" for line in lines]
    thread = _thread(body)
    out.append(f"thread {body.get('faultingThread')} {thread.get('name') or thread.get('queue') or ''}".rstrip())
    stacks = [("thrown at", body.get("lastExceptionBacktrace", [])), ("", thread.get("frames", []))]
    for title, stack in stacks:
        if stack and title:
            out.append(title)
        for frame in stack[:frames]:
            out.append("  " + "  ".join(_where(body, frame))[:160])
    return out
