"""The monkey test's own tools: when it may run, its lab copy of a project, its record, and its progress page.

Anthony, 8 December 2026: "Have a subagent monkey around (do real gui testing while also making random mistakes).
... You should be doing that pretty much whenever I'm not working on my computer." Then, on trading off control:
test on a lab copy, stop at once when he comes back, and show progress on a tailnet page.

  .venv/bin/python contrib/monkey/monkey.py away            # exit 0 and {"away": true} only when he is away
  .venv/bin/python contrib/monkey/monkey.py labcopy HW003   # clone project HW003 as lab_monkey_HW003; prints its set
  .venv/bin/python contrib/monkey/monkey.py cleanup         # take the lab copies away (Live must be off them)
  .venv/bin/python contrib/monkey/monkey.py note PHASE TEXT # the record: the phase now, and a log line
  .venv/bin/python contrib/monkey/monkey.py serve [PORT]    # the read-only progress page (8932)

Away means all of: no keyboard, click, scroll or cursor move on the Mac for IDLE_S (Caffeine's fake moves do not count); no "working on music" flag; no page used through the
tailnet (his phone) for PHONE_S; no agent run going; the app attached to Live. The monkey asks before every action
and stops at once when the answer is no.

The app shows the run as a strip across the top of every page (zpkt.app.monkey): `note` tells it, and so does every
`away --running` (a heartbeat; when that check fails, the run is stopping from then on).
"""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

APP = "http://127.0.0.1:8985"
HOME = Path("/Volumes/my_awesome_disk/internal-offload-2026-11-28/_agent_scratch/monkey")
STATE, LOG, LOCK, REPORTS = HOME / "state.json", HOME / "monkey.log", HOME / "LOCK", HOME / "reports"
MUSIC_FLAG = Path("~/.config/zpkt/working-on-music").expanduser()
IDLE_S = 30  # to start: this long with no keyboard or mouse (Anthony, 8 December 2026: "30s idle for now"; was 45 min)
BACK_S = 60  # while running with no LOCK to date the run: input this recent means he is back
PHONE_S = 15 * 60  # a page used from the phone this recently: he is around
LAB = "lab_monkey_"
PORT = 8932


# ---- away --------------------------------------------------------------------------------------------------------
# Caffeine (the keep-awake app) fakes a mouse move every 2 minutes so the Mac never idles, and that resets IOHIDSystem's
# HIDIdleTime (seen 8 December 2026: 0 at 16:56:02, 16:58:04, 17:00:05). Its fake moves never move the cursor. So
# idle is: since the last key, modifier, click, drag or scroll (Quartz's own clocks per kind, which the fake does not
# touch), or since the cursor last changed place, whichever is sooner. The page server watches the cursor every few
# seconds (CURSOR), so a move between two checks is not missed.
REAL_INPUT = (10, 11, 12, 1, 2, 3, 4, 6, 7, 25, 26, 27, 22)  # key down/up, flags, clicks, drags, other button, scroll
CURSOR = HOME / "cursor.json"
_cg: Any = None


def _quartz() -> Any:
    global _cg
    if _cg is None:
        import ctypes

        class Point(ctypes.Structure):
            _fields_ = (("x", ctypes.c_double), ("y", ctypes.c_double))

        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGEventSourceSecondsSinceLastEventType.argtypes = [ctypes.c_int32, ctypes.c_uint32]
        cg.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double
        cg.CGEventCreate.argtypes = [ctypes.c_void_p]
        cg.CGEventCreate.restype = ctypes.c_void_p
        cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
        cg.CGEventGetLocation.restype = Point
        cg.CFRelease.argtypes = [ctypes.c_void_p]
        _cg = cg
    return _cg


def cursor_still_s() -> float:
    """Seconds since the cursor last changed place, as watched (CURSOR); its place now is noted."""
    cg = _quartz()
    ev = cg.CGEventCreate(None)
    p = cg.CGEventGetLocation(ev)
    cg.CFRelease(ev)
    here, now = [round(p.x), round(p.y)], time.time()
    seen = json.loads(CURSOR.read_text()) if CURSOR.exists() else {}
    if seen.get("at") != here:
        seen = {"at": here, "since": now}
        HOME.mkdir(parents=True, exist_ok=True)
        CURSOR.write_text(json.dumps(seen))
    return now - float(seen["since"])


def idle_s() -> float:
    """Seconds since a person last touched the Mac (keys, clicks, scrolls, drags or a real cursor move)."""
    cg = _quartz()
    typed = min(cg.CGEventSourceSecondsSinceLastEventType(0, t) for t in REAL_INPUT)  # 0: the combined session
    return min(typed, cursor_still_s())


def app_state() -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(APP + "/api/state", timeout=5) as r:
            got: dict[str, Any] = json.load(r)
            return got
    except OSError:
        return None


def agent_running() -> bool:
    from zpkt.ableton_live import config

    sessions = sorted((config.rig().ask_dir / "sessions").glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    if not sessions:
        return False
    lines = sessions[-1].read_text().strip().splitlines()
    return bool(lines) and json.loads(lines[-1]).get("type") != "run_end"


def away(running: bool = False) -> dict[str, Any]:
    """{"away", "why", ...}. `running`: a run is under way, so input in the last BACK_S means he is back (to start,
    IDLE_S of quiet is needed)."""
    idle = idle_s()
    state = app_state()
    phone = time.time() - float((state or {}).get("person_at") or 0.0)
    # while running: any input since the run began (the LOCK's age) means he is back
    need = (time.time() - LOCK.stat().st_mtime if LOCK.exists() else BACK_S) if running else IDLE_S
    checks = [
        (idle >= need, f"the Mac was used {idle:.0f} s ago"),
        (not MUSIC_FLAG.exists(), "he is working on music (the flag is on)"),
        (state is not None and bool(state.get("attached")), "the app is not attached to Live"),
        (phone >= PHONE_S, f"a page was used from the phone {phone:.0f} s ago"),
        (running or not agent_running(), "an agent run is going"),
    ]
    why = [w for ok, w in checks if not ok]
    return {"away": not why, "why": why, "idle_s": round(idle), "phone_s": round(phone)}


# ---- the lab copy ------------------------------------------------------------------------------------------------
def projects_dir() -> Path:
    from zpkt.app import projects

    return Path(next(p for p in projects.every())["folder"]).parent


def labcopy(project_id: str) -> str:
    """Clone a project's folder as lab_monkey_<id> (APFS clones: instant, no space until something changes), its
    sets renamed lab_monkey_<set>, so Live finds the copied samples and the lanes their copied clips. The new name
    of the project's current step's set."""
    src = projects_dir() / project_id
    meta = tomllib.loads((src / "project.toml").read_text())
    if meta.get("state", "open") != "open":
        raise SystemExit(f"{project_id} is {meta.get('state')}: the monkey copies open projects only")
    dst = projects_dir() / f"{LAB}{project_id}"
    if dst.exists():
        shutil.rmtree(dst)
    subprocess.run(["cp", "-cR", str(src), str(dst)], check=True)
    for junk in ("Backup", "AbletonTmp-0000"):
        shutil.rmtree(dst / junk, ignore_errors=True)
    steps = {k: v["set"] for k, v in meta.get("steps", {}).items()}
    for set_name in steps.values():
        old = dst / f"{set_name}.als"
        if old.exists():
            old.rename(dst / f"{LAB}{set_name}.als")
        for line in dst.glob(f"steps/*/line-{set_name}.json"):
            line.rename(line.with_name(f"line-{LAB}{set_name}.json"))
    lines = [
        f'title = "lab monkey {meta.get("title", project_id)}"',
        'state = "open"',
        f'step = "{meta.get("step", "")}"',
    ]
    for key, set_name in steps.items():
        lines += ["", f"[steps.{key}]", f'set = "{LAB}{set_name}"']
    (dst / "project.toml").write_text("\n".join(lines) + "\n")
    return f"{LAB}{steps[meta['step']]}"


def cleanup() -> list[str]:
    """Take every lab copy away, and their lines in the songs' index. Refused while Live has one open."""
    from zpkt.app import songs

    front = (app_state() or {}).get("open_set") or ""
    if front.startswith(LAB):
        raise SystemExit(f"Live has {front} open: open another set first")
    gone = []
    for folder in projects_dir().glob(f"{LAB}*"):
        shutil.rmtree(folder)
        gone.append(folder.name)
    data = songs.read_index()
    data["songs"] = [s for s in data["songs"] if not str(s.get("name", "")).startswith(LAB)]
    songs.write_index(data)
    return gone


# ---- the record ----------------------------------------------------------------------------------------------------
STOPPING, STOPPED = ("stopping",), ("done", "stopped")  # every other phase is running


def app_state_of(phase: str) -> str:
    return "stopping" if phase in STOPPING else "stopped" if phase in STOPPED else "running"


def tell_app(state: dict[str, Any]) -> None:
    """The app's strip (zpkt.app.monkey): what this run is doing. The app being down stops nothing here."""
    if not state.get("started"):
        return
    try:
        from zpkt.app.client import AppClient

        AppClient().submit(
            "monkey.say",
            {
                "state": app_state_of(str(state.get("phase", ""))),
                "what": str(state.get("last", "")),
                "run": str(state["started"]),
                "page_port": PORT,
            },
        )
    except Exception as exc:  # AppDown, a refused token: the run goes on, the page still has the record
        print(f"(the app did not hear it: {type(exc).__name__})", file=sys.stderr)


def note(phase: str, text: str) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    if phase == "start":
        state = {"started": now, "found": [], "fixed": []}
    state.update(phase=phase, at=now, last=text)
    if phase in ("found", "fixed"):
        state.setdefault(phase, []).append(text)
    STATE.write_text(json.dumps(state, indent=1))
    with LOG.open("a") as f:
        f.write(f"{now} {phase}: {text}\n")
    tell_app(state)


# ---- the page ------------------------------------------------------------------------------------------------------
PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>zpkt monkey</title><meta http-equiv=refresh content=10>
<style>body{font:15px/1.45 -apple-system,system-ui,sans-serif;margin:0 auto;max-width:760px;padding:14px;color:#222}
h1{font-size:19px;margin:4px 0}h2{font-size:15px;margin:18px 0 6px}.now{padding:10px 12px;border-radius:8px;
background:#f2f2f2}.now b{text-transform:capitalize}ul{padding-left:18px;margin:4px 0}pre{white-space:pre-wrap;
font:12px/1.4 ui-monospace,monospace;background:#f7f7f7;padding:8px;border-radius:6px}small{color:#777}
a{color:#0b5cad}</style>
<h1>zpkt monkey</h1><div class=now>{now}</div>
<h2>Found this run</h2>{found}<h2>Fixed this run</h2>{fixed}<h2>Reports</h2>{reports}<h2>Log</h2><pre>{log}</pre>"""


def page() -> str:
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    gate = away(running=LOCK.exists())
    if LOCK.exists():
        now = f"<b>{html.escape(state.get('phase', 'running'))}</b> since {html.escape(state.get('started', '?'))}"
        now += f"<br><small>{html.escape(state.get('last', ''))}</small>"
    else:
        last = state.get("at") if state.get("started") else None
        now = "<b>Not running.</b> " + (f"Last run ended {html.escape(last)}." if last else "No run yet.")
        now += "<br><small>" + html.escape("Would start now." if gate["away"] else "Waits: " + "; ".join(gate["why"]))
        now += "</small>"

    def items(xs: list[str]) -> str:
        return "<ul>" + "".join(f"<li>{linked(x)}</li>" for x in xs) + "</ul>" if xs else "<small>None.</small>"

    reports = sorted(REPORTS.glob("*.md"), reverse=True)[:10] if REPORTS.exists() else []
    tail = LOG.read_text().splitlines()[-40:] if LOG.exists() else []
    return (
        PAGE.replace("{now}", now)
        .replace("{found}", items(state.get("found", [])))
        .replace("{fixed}", items(state.get("fixed", [])))
        .replace("{reports}", items([f"[report] {r.name}" for r in reports]))
        .replace("{log}", html.escape("\n".join(reversed(tail))) or "Empty.")
    )


def linked(text: str) -> str:
    if text.startswith("[report] "):
        name = text.removeprefix("[report] ")
        return f'<a href="/report/{html.escape(name)}">{html.escape(name)}</a>'
    out = html.escape(text)
    return re.sub(r"(https://github\.com/[\w./-]+)", r'<a href="\1">\1</a>', out)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/report/"):
            name = Path(self.path.removeprefix("/report/")).name
            f = REPORTS / name
            if not name.endswith(".md") or not f.is_file():
                return self._send(404, "not found", "text/plain")
            return self._send(200, f.read_text(), "text/plain; charset=utf-8")
        if self.path in ("/", "/index.html"):
            return self._send(200, page(), "text/html; charset=utf-8")
        return self._send(404, "not found", "text/plain")

    def _send(self, code: int, body: str, ctype: str) -> None:
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: Any) -> None:
        pass


def watch_cursor() -> None:
    """While the page serves: note every change of the cursor's place, so `idle_s` sees moves between checks."""
    while True:
        try:
            cursor_still_s()
        except Exception as exc:  # the page goes on without it; idle_s still reads the cursor when asked
            print(f"cursor: {type(exc).__name__}: {exc}", file=sys.stderr)
        time.sleep(3)


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "away":
        running = "--running" in argv
        got = away(running=running)
        print(json.dumps(got))
        if running and LOCK.exists():
            state = json.loads(STATE.read_text()) if STATE.exists() else {}
            if not got["away"] and app_state_of(str(state.get("phase", ""))) == "running":
                note(
                    "stopping", "He came back (" + "; ".join(got["why"]) + "): undoing its edits, putting his set back"
                )
            else:
                tell_app(state)  # the heartbeat: the strip goes silent without it
        return 0 if got["away"] else 1
    if cmd == "labcopy":
        print(labcopy(argv[2]))
        return 0
    if cmd == "cleanup":
        print(json.dumps(cleanup()))
        return 0
    if cmd == "note":
        note(argv[2], " ".join(argv[3:]))
        return 0
    if cmd == "serve":
        port = int(argv[2]) if len(argv) > 2 else PORT
        threading.Thread(target=watch_cursor, daemon=True, name="cursor").start()
        ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
