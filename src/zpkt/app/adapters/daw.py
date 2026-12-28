"""The DAW adapter: the progress page of zpkt.daw, under /daw.

    /daw/              the page: what is running, done and failed (and why), the latest lines, coverage, verdicts
    /daw/state.json    the same, as data (strict JSON: a level of -inf dB, digital silence, is null there)

It only reads the files zpkt.daw writes (zpkt.daw.runs, the validation ledger, the trust file), so it shows a run
from any process and sends no Command.
"""

from __future__ import annotations

import json
import math
from importlib import resources
from typing import Any

from zpkt.app.adapters import AdapterSpec, AppContext
from zpkt.app.mounts import MountReply, Request

PREFIX = "/daw"


def state() -> dict[str, Any]:
    from zpkt.daw import places, plan, returns, runs, substitute, tidy, trust, validate

    projects: list[dict[str, Any]] = []
    for name, folder in sorted(runs.projects().items()):
        try:
            project = runs.find(name)
            dressed = substitute.applied(project, lambda _line: None)  # as a render sees it
            plan.alone(dressed)
            cover = plan.coverage(dressed)
            book = validate.ledger(project)
        except Exception as exc:  # one unreadable project must not hide the others
            projects.append({"name": name, "folder": str(folder), "error": f"{type(exc).__name__}: {exc}"})
            continue
        checks = [
            {
                "what": v["track"] + (f" / {v['device']}" if v.get("device") else ""),
                "plugin": key.startswith("plugin|"),
                "song": key.startswith("song|"),
                "warm": key.startswith("warm|"),
                "cold_db": finite(v.get("cold_db")),
                "range": key.rsplit("|", 1)[-1],
                "verdict": v.get("verdict"),
                "residual_db": v.get("residual_db"),
                "at": v.get("at"),
            }
            for key, v in book.items()
        ]
        projects.append(
            {
                "name": name,
                "folder": str(folder),
                "totals": cover["totals"],
                "live_devices": cover["live_devices"],
                "late": [  # the returns that play into a track, and how late Live plays them there (None: not asked)
                    {
                        "name": ret["name"],
                        "into": returns.target(project, ret)["name"],
                        "samples": returns.known(project, ret, 44100),
                    }
                    for ret in returns.into_tracks(project)
                ],
                "runs": runs.recent(project, 12),
                "checks": checks,
            }
        )
    book = trust.load()
    plugins = [
        {
            "name": n,
            "ours": bool(r.get("ours")),
            "worst": r.get("worst", "unchecked"),
            "checks": len(r.get("checks", {})),
        }
        for n, r in sorted(book.items())
    ]
    fast = places.fast()  # where the caches are when the rig keeps them on a fast disk, and how full that is
    held = (
        {"dir": str(fast), "used_gb": round(tidy.size(fast) / 1e9, 1), "budget_gb": places.fast_gb()} if fast else None
    )
    from zpkt.daw import queue

    return {
        "projects": projects,
        "trust": plugins,
        "fast": held,
        "queue": queue.status(),
        "substitutes": _substitutes(),
    }


def _substitutes() -> list[dict[str, Any]]:
    """The substitute plug-ins being fitted to Live's devices, a folder a family: done once it has a result.json."""
    from zpkt.daw import runs

    families = []
    for folder in sorted((runs.home() / "substitutes").glob("*/")):
        try:
            found = json.loads((folder / "result.json").read_text())
        except (OSError, ValueError):
            found = None
        rows = (
            found if isinstance(found, list) else next((v for v in (found or {}).values() if isinstance(v, list)), [])
        )
        fitted = [f"{r.get('track')} #{r.get('index')}" for r in rows if isinstance(r, dict) and "track" in r]
        families.append({"family": folder.name, "done": found is not None, "fitted": fitted})
    return families


def _compare_file(rest: str) -> MountReply:
    """A file of a comparison (<data>/daw/compare/<name>/: data.json, speed.json and the excerpts to listen to)."""
    from zpkt.daw import runs

    parts = rest.split("/")
    types = {".json": "application/json", ".wav": "audio/wav"}
    kind = next((t for end, t in types.items() if rest.endswith(end)), None)
    if len(parts) != 2 or kind is None or any(p in ("", ".", "..") or "\\" in p for p in parts):
        return MountReply(404, b"not found", "text/plain")
    file = runs.home() / "compare" / parts[0] / parts[1]
    if not file.is_file():
        return MountReply(404, b"not found", "text/plain")
    return MountReply(200, file.read_bytes(), kind)


def finite(value: Any) -> Any:
    """The same data with None for every float JSON has no word for (inf, -inf, nan)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: finite(v) for key, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [finite(v) for v in value]
    return value


class DawMount:
    def handle(self, request: Request) -> MountReply:
        if request.method not in ("GET", "HEAD"):
            return MountReply(405, b"this page only reads", "text/plain")
        if request.rest in ("", "/"):
            page = resources.files("zpkt.daw").joinpath("static/progress.html").read_bytes()
            return MountReply(200, page, "text/html; charset=utf-8")
        if request.rest == "/state.json":
            # Python would write -Infinity and NaN, which no browser reads: the page then fails as a whole.
            return MountReply(200, json.dumps(finite(state()), default=str, allow_nan=False).encode())
        if request.rest in ("/compare", "/compare/"):
            page = resources.files("zpkt.daw").joinpath("static/compare.html").read_bytes()
            return MountReply(200, page, "text/html; charset=utf-8")
        if request.rest.startswith("/compare/"):
            return _compare_file(request.rest[len("/compare/") :])
        return MountReply(404, b"not found", "text/plain")


class DawAdapter:
    name = "daw"

    def __init__(self, context: AppContext) -> None:
        self.context = context

    def start(self) -> None:
        self.context.desk.mounts.add(PREFIX, DawMount())

    def stop(self) -> None:
        self.context.desk.mounts.remove(PREFIX)


def make(context: AppContext) -> DawAdapter:
    return DawAdapter(context)


ADAPTER = AdapterSpec("daw", make)
