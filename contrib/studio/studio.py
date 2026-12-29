"""Anthony's music studio on the app's one server (the `studio` adapter, zpkt.app.adapters.studio).

Each page below used to be a small server on its own port. Now each one's own handler runs under a prefix of the
app's server (zpkt.app.legacy.LegacyMount), reading its data where it always lived, and "/" is the studio's
homepage: the chat, the app, Ask, every page, and every project from the music inventory with its maturity.

    /              the homepage (this file)
    /inventory/    ~/music-inventory/server.py        was :8915
    /hw003/        ~/hw003/server.py                   was :8916
    /hw003/triage/ ~/hw003/triage_server.py            was :8917 (writes data/decisions.json)
    /klang/        ~/bookmark-top10/wiki/server.py     was :8971 (needs `markdown`: the zpkt[studio] extra)
    /hazard-cut/   ~/Desktop/hazard-cut/serve.py       was :8930 (files in ~/_agent_scratch/hazard-cut/serve)
    /monkey/       contrib/monkey/monkey.py            was :8932 (and it watches the cursor, as `serve` did)
    /walkthrough/  contrib/walkthrough/serve.py        was :8996

A page whose file is missing is left out; one that fails to load answers 503 with the reason. Scripts in these pages
fetch relative paths, so the same page works on its old port and here.
"""

from __future__ import annotations

import html
import importlib.util
import json
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from zpkt.ableton_live import config
from zpkt.app.legacy import LegacyMount
from zpkt.app.mounts import MountReply, Mounts, Request

HOME = Path.home()
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
INVENTORY = HOME / "music-inventory"


@dataclass(frozen=True)
class Site:
    prefix: str
    title: str
    about: str
    file: Path
    handler: str = "H"
    path: list[Path] = field(default_factory=list)  # folders its imports need on sys.path


# How each page is run. What the homepage says of it is in studio.json, which `zpkt pages` in Rust reads too.
RUNS: dict[str, dict[str, Any]] = {
    "/hw003/triage": {"path": [HOME / "hw003"]},
    "/hazard-cut": {"handler": "RangeHandler"},
    "/monkey": {"handler": "Handler"},
}


def listed() -> list[Site]:
    rows = json.loads((HERE / "studio.json").read_text())["sites"]
    return [
        Site(**{**row, "file": REPO / Path(row["file"]).expanduser()}, **RUNS.get(row["prefix"], {})) for row in rows
    ]


SITES = listed()


class AnyOrigin:
    """The triage server's own Origin list, for when the app has already turned away other sites' writes."""

    def __contains__(self, _: object) -> bool:
        return True


def load(site: Site) -> ModuleType:
    for p in site.path:
        if str(p) not in sys.path:
            sys.path.append(str(p))
    name = "studio_" + re.sub(r"\W", "_", site.prefix.strip("/"))
    spec = importlib.util.spec_from_file_location(name, site.file)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {site.file}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def mount_of(site: Site, module: ModuleType) -> LegacyMount:
    attrs: dict[str, Any] = {}
    if site.prefix == "/hazard-cut":
        attrs["directory"] = str(module.ROOT)
    if site.prefix == "/hw003/triage":
        module.ORIGINS = AnyOrigin()  # the app checks Host and Origin before any write reaches a mount
    if site.prefix == "/monkey" and sys.platform == "darwin" and module.HOME.exists():
        threading.Thread(target=module.watch_cursor, daemon=True, name="monkey-cursor").start()
    return LegacyMount(site.prefix, getattr(module, site.handler), **attrs)


class Broken:
    """A page that could not be loaded: it answers 503 with why."""

    def __init__(self, why: str) -> None:
        self.why = why

    def handle(self, request: Request) -> MountReply:
        return MountReply(503, f"this page could not be loaded: {self.why}".encode(), "text/plain; charset=utf-8")


def mount(mounts: Mounts) -> list[str]:
    added = []
    for site in SITES:
        if not site.file.is_file():
            continue
        try:
            m: Any = mount_of(site, load(site))
        except Exception as exc:
            print(f"studio: {site.prefix}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            m = Broken(f"{type(exc).__name__}: {exc}")
        mounts.add(site.prefix, m)
        added.append(site.prefix)

    def chat() -> bool:  # the page is served, and it is on
        return "/daw/chat" in mounts.prefixes() and config.rig().daw_chat

    mounts.set_home(Home([s for s in SITES if s.prefix in added], chat=chat))
    return added


# ---- the homepage ----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Project:
    name: str
    daw: str
    bpm: str
    saved: str
    what: str
    maturity: int | None
    fit: str
    note: str


def _text(cell: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", cell)).strip()


def projects(report: str) -> list[tuple[str, list[Project]]]:
    """The inventory report's project tables, by section: (heading, projects). Tables of another shape are left out."""
    out = []
    parts = re.split(r"<h2>(.*?)</h2>", report)
    for heading, body in zip(parts[1::2], parts[2::2], strict=False):
        rows = re.findall(r"<tr>(.*?)</tr>", body, re.S)
        if not rows:
            continue
        head = [_text(c) for c in re.findall(r"<th[^>]*>(.*?)</th>", rows[0], re.S)]
        if "Project" not in head or "Maturity" not in head:
            continue
        found = []
        for row in rows[1:]:
            cells = dict(zip(head, (_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)), strict=False))
            m = re.search(r"(\d+)%", cells.get("Maturity", ""))
            found.append(
                Project(
                    cells.get("Project", "?"),
                    cells.get("DAW", ""),
                    cells.get("BPM", ""),
                    cells.get("Last saved", ""),
                    cells.get("What is in it", cells.get("What", "")),
                    int(m[1]) if m else None,
                    cells.get("Fit", ""),
                    cells.get("Notes", ""),
                )
            )
        if found:
            out.append((_text(heading), found))
    return out


CSS = (HERE / "home.css").read_text()


class Home:
    """The studio's homepage, at "/"."""

    def __init__(
        self,
        sites: list[Site],
        report: Path = INVENTORY / "report.html",
        chat: Callable[[], bool] = lambda: False,  # whether the chat about a song is on: then its link comes first
    ) -> None:
        self.chat = chat
        self.sites = sites
        self.report = report

    def handle(self, request: Request) -> MountReply:
        if request.method not in ("GET", "HEAD"):
            return MountReply(405, b"not allowed", "text/plain")
        return MountReply(200, self.page().encode(), "text/html; charset=utf-8")

    def page(self) -> str:
        e = html.escape
        pages = "".join(f'<a href="{s.prefix}/">{e(s.title)}<span>{e(s.about)}</span></a>' for s in self.sites)
        chat = (
            '<a class=chat href="/daw/chat">Chat<span>Say a change, hear before and after</span></a>'
            if self.chat()
            else ""
        )
        try:
            sections = projects(self.report.read_text(errors="replace"))
        except OSError:
            sections = []
        blocks = ""
        for heading, items in sections:
            rows = ""
            for p in items:
                pct = "–" if p.maturity is None else f"{p.maturity}%"
                width = p.maturity or 0
                meta = " · ".join(x for x in (p.daw, p.bpm and f"{p.bpm} BPM", p.saved, p.fit and f"fit {p.fit}") if x)
                more = "".join(f"<div><b>{k}</b> {e(v)}</div>" for k, v in (("In it:", p.what), ("Note:", p.note)) if v)
                done = " done" if (p.maturity or 0) >= 100 else ""
                rows += (
                    f'<details class="p{done}"><summary><div><div class=nm>{e(p.name)}</div>'
                    f"<div class=mt>{e(meta)}</div></div>"
                    f'<div class=m>{pct}<div class=bar><i style="width:{width}%"></i></div></div></summary>'
                    f"<div class=more>{more}</div></details>"
                )
            blocks += f"<h2>{e(heading)}</h2><div class=list>{rows}</div>"
        if not blocks:
            blocks = "<h2>Projects</h2><p class=mt>The music inventory report is not there.</p>"
        built = time.strftime("%d %b %Y", time.localtime(self.report.stat().st_mtime)) if self.report.exists() else ""
        inv = '<a href="/inventory/report.html">full report</a>' if self.report.exists() else ""
        return f"""<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1,maximum-scale=1"><title>Studio · zpkt</title>
<style>{CSS}</style></head><body><main>
<h1>Studio <small>zpkt</small></h1>
<div class=go>{chat}<a href="/app/">App<span>Desk · Song · Monitor</span></a><a href="/app/ask/">Ask<span>Claude · Gemini</span></a></div>
<h2>Pages</h2><div class=pages>{pages}</div>
{blocks}
<footer>Projects from the music inventory{" (" + built + ")" if built else ""}. {inv}</footer>
</main></body></html>"""


def _main() -> None:  # print the homepage's projects (a quick look from a shell)
    for heading, items in projects((INVENTORY / "report.html").read_text()):
        print(heading)
        for p in items:
            print(f"  {p.maturity}%  {p.name}")
    print(json.dumps([s.prefix for s in SITES]))


if __name__ == "__main__":
    _main()
