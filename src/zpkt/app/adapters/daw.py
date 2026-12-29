"""The DAW adapter: the pages of zpkt.daw, under /daw.

    /daw/              the page: what is running, done and failed (and why), the latest lines, coverage, verdicts
    /daw/state.json    the same, as data (strict JSON: a level of -inf dB, digital silence, is null there)

These only read the files zpkt.daw writes (zpkt.daw.runs, the validation ledger, the trust file), so they show a run
from any process and send no Command.

    /daw/examples             the page where a person approves examples for the edit model (zpkt.daw.examples)
    /daw/examples/next.json   the one that teaches the most, and how far this is; ?skip=ID,ID: not one of these. ?aside=1: of those set aside
    /daw/examples/read        POST {id, written}: the edits in what was typed. {id, edit}: one edit, checked and in words
    /daw/examples/answer      POST {id, answer: "approved" or "no edit", edits, written}
    /daw/examples/undo        POST: the last answer is taken back

    /daw/plans                the page where a person judges a plan of steps (zpkt.daw.plans), with invented messages so far
    /daw/plans/next.json      the next plan, with the edits of each step; ?skip=ID,ID: not one of these
    /daw/plans/step           POST {text, edits}: a step in new words, or with a changed number
    /daw/plans/answer         POST {id, answer: "keep", "neither" or "no edit", steps, words, heard}
    /daw/plans/undo, /again   POST: the last answer is taken back; the try-out starts over
    /daw/plans/judge.css, /hear.js    the look of both pages, and the sound of versions side by side
    /daw/sheet                the page of a blind test: plans side by side, and a person taps the good ones (zpkt.daw.sheet)
    /daw/sheet/next.json      the next message with its plans. Whose they are is not in it
    /daw/sheet/answer         POST {id, good: [0, 2], words}: the plans that are good, by their places
    /daw/sheet/undo           POST: the last answer is taken back

    /daw/chat                 the chat about a song: zpkt.app.chat_page has its routes

An example has a person's own words in it, so nobody else's request gets one. An answer has to come from the page itself:
no token will do, so no agent can approve what a model learns.
"""

from __future__ import annotations

import json
import math
import threading
from importlib import resources
from typing import Any

from zpkt.app.adapters import AdapterSpec, AppContext
from zpkt.app.chat_page import ChatMount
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


def _json(value: Any, code: int = 200) -> MountReply:
    return MountReply(code, json.dumps(value, ensure_ascii=False).encode())


class ExamplesMount:
    def handle(self, request: Request) -> MountReply:
        from zpkt.daw import examples
        from zpkt.daw.model import ProjectError

        door, rest = request.connection, request.rest.rstrip("/")
        if request.method in ("GET", "HEAD"):
            if rest == "":
                page = resources.files("zpkt.daw").joinpath("static/examples.html").read_bytes()
                return MountReply(200, page, "text/html; charset=utf-8")
            if rest != "/next.json":
                return MountReply(404, b"not found", "text/plain")
            if not door.yours():
                return _json({"error": "Open the page of examples in the app, or reload it"}, 401)
            threading.Thread(target=examples.ask_the_model, name="daw-examples", daemon=True).start()
            return _json(self._next(request.query.get("skip", "").split(","), request.query.get("aside") == "1"))
        if request.method != "POST" or rest not in ("/read", "/answer", "/undo"):
            return MountReply(404, b"not found", "text/plain")
        if not door.person():
            return _json({"error": "Only a tap on this page counts here. Reload it and try again"}, 401)
        try:
            asked = json.loads(request.read_body(20_000) or b"{}")
            if rest == "/undo":
                back = examples.undo() or {}
                item = next(
                    (i for i in (*examples.queue(), *examples.queue(aside=True)) if i["id"] == back.get("id")), None
                )
                return _json(
                    {
                        **self._next([]),
                        **({"example": examples.shown(item, back)} if item else {}),
                        "undone": bool(back),
                    }
                )
            ident, text = str(asked["id"]), str(asked.get("written") or "")[:5000]
            if rest == "/read":
                return _json(
                    {
                        "edits": (
                            examples.worded(ident, asked["edit"]) if "edit" in asked else examples.written(ident, text)
                        )
                    }
                )
            examples.decide(ident, str(asked["answer"]), asked.get("edits"), text)
            return _json(self._next([str(x) for x in asked.get("skip") or []], bool(asked.get("aside"))))
        except ProjectError as why:
            return _json({"error": str(why)}, 409)
        except (ValueError, KeyError, TypeError, AttributeError):
            return _json({"error": "This is no answer to an example"}, 400)

    def _next(self, skip: list[str], aside: bool = False) -> dict[str, Any]:
        from zpkt.daw import examples

        waiting = examples.queue(aside)
        item = next((i for i in waiting if i["id"] not in skip), waiting[0] if waiting else None)
        return {"example": examples.shown(item) if item else None, "waiting": len(waiting), "far": examples.progress()}


JUDGE = {"/judge.css": "text/css; charset=utf-8", "/hear.js": "text/javascript; charset=utf-8"}


class PlansMount:
    def handle(self, request: Request) -> MountReply:
        from zpkt.daw import plans
        from zpkt.daw.model import ProjectError

        door, rest = request.connection, request.rest.rstrip("/")
        if request.method in ("GET", "HEAD"):
            static = resources.files("zpkt.daw").joinpath("static")
            if rest == "":
                return MountReply(200, static.joinpath("plans.html").read_bytes(), "text/html; charset=utf-8")
            if rest in JUDGE:
                return MountReply(200, static.joinpath(rest[1:]).read_bytes(), JUDGE[rest])
            if rest != "/next.json":
                return MountReply(404, b"not found", "text/plain")
            if not door.yours():
                return _json({"error": "Open the page of plans in the app, or reload it"}, 401)
            return _json(plans.state(request.query.get("skip", "").split(",")))
        if request.method != "POST" or rest not in ("/step", "/answer", "/undo", "/again"):
            return MountReply(404, b"not found", "text/plain")
        if not door.person():
            return _json({"error": "Only a tap on this page counts here. Reload it and try again"}, 401)
        try:
            asked = json.loads(request.read_body(50_000) or b"{}")
            if rest == "/step":
                return _json({"step": plans.step(str(asked.get("text") or ""), asked.get("edits"))})
            if rest == "/undo":
                return _json(plans.state(back=plans.undo()))
            if rest == "/again":
                plans.again()
                return _json(plans.state())
            words = str(asked.get("words") or "")
            plans.decide(str(asked["id"]), str(asked["answer"]), asked.get("steps"), words, asked.get("heard"))
            return _json(plans.state([str(x) for x in asked.get("skip") or []]))
        except ProjectError as why:
            return _json({"error": str(why)}, 409)
        except (ValueError, KeyError, TypeError, AttributeError):
            return _json({"error": "This is no answer to a plan"}, 400)


class SheetMount:
    def handle(self, request: Request) -> MountReply:
        from zpkt.daw import sheet
        from zpkt.daw.model import ProjectError

        door, rest = request.connection, request.rest.rstrip("/")
        if request.method in ("GET", "HEAD"):
            if rest == "":
                page = resources.files("zpkt.daw").joinpath("static/sheet.html").read_bytes()
                return MountReply(200, page, "text/html; charset=utf-8")
            if rest != "/next.json":
                return MountReply(404, b"not found", "text/plain")
            if not door.yours():
                return _json({"error": "Open this page in the app, or reload it"}, 401)
            return _json(sheet.state())
        if request.method != "POST" or rest not in ("/answer", "/undo"):
            return MountReply(404, b"not found", "text/plain")
        if not door.person():
            return _json({"error": "Only a tap on this page counts here. Reload it and try again"}, 401)
        try:
            asked = json.loads(request.read_body(5_000) or b"{}")
            if rest == "/undo":
                sheet.undo()
            else:
                sheet.answer(str(asked["id"]), list(asked["good"]), str(asked.get("words") or ""))
            return _json(sheet.state())
        except ProjectError as why:
            return _json({"error": str(why)}, 409)
        except (ValueError, KeyError, TypeError, AttributeError):
            return _json({"error": "This is no answer to a sheet"}, 400)


class DawAdapter:
    name = "daw"

    def __init__(self, context: AppContext) -> None:
        self.context = context

    def start(self) -> None:
        self.context.desk.mounts.add(PREFIX, DawMount())
        self.context.desk.mounts.add(f"{PREFIX}/examples", ExamplesMount())
        self.context.desk.mounts.add(f"{PREFIX}/sheet", SheetMount())
        self.context.desk.mounts.add(f"{PREFIX}/plans", PlansMount())
        self.context.desk.mounts.add(f"{PREFIX}/chat", ChatMount())

    def stop(self) -> None:
        self.context.desk.mounts.remove(f"{PREFIX}/chat")
        self.context.desk.mounts.remove(f"{PREFIX}/plans")
        self.context.desk.mounts.remove(f"{PREFIX}/sheet")
        self.context.desk.mounts.remove(f"{PREFIX}/examples")
        self.context.desk.mounts.remove(PREFIX)


def make(context: AppContext) -> DawAdapter:
    return DawAdapter(context)


ADAPTER = AdapterSpec("daw", make)
