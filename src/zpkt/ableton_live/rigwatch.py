"""The rig's watchdog: one look at Live and its supervisors per run, and a phone page on a new problem.

`zpkt ableton_live rig watch` runs this once; a LaunchAgent runs it every 120 s (lib/rig/me.anthonybecker.zpkt-watch.plist).
Without it a Live crash or hang, a stuck Hammerspoon or osascript, a silent audio device or a dialog was found only
when someone next tried Live. Each run:

- skips, and says so in the status, while Anthony's "working on music" flag file exists (MUSIC_FLAG);
- runs `rig.check(play=False)`: it never moves the transport;
- lists foreign prompts (zpkt.ableton_live.sysprompts): macOS permission prompts and app alerts in front of Live;
- probes the supervisors: Hammerspoon answers `hs -c` and an osascript no-op returns, each under a hard timeout;
- reads Live's Log.txt since the last run for "Audio queue timeout" and audio-disabled lines;
- writes the status (STATUS_DIR/watch.json, and one line per run to watch.jsonl, rolled at 5 MB);
- pages through ntfy for each problem not already paged in the last hour, in the words of zpkt.ableton_live.alerts
  (what happened, what it breaks, the one thing to do), which also says what is not worth a page or waits for a
  second look. The topic is read from the Keychain
  (service KEYCHAIN_SERVICE) at send time and is never written, printed or logged.

It reports; it does not repair. It never restarts Live or anything else, kills nothing and presses nothing. The one
exception is opt-in (`answer_safe=True`, `--answer-safe-dialogs`): when Live shows a message box whose answer
`rig.answer_for` classifies as plain (Return for information, Escape to cancel a question; never the offer to
recover work), no foreign prompt is open and no command holds Live, it runs `rig.answer_dialogs` for one round.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from zpkt.ableton_live import alerts, rig, sysprompts

MUSIC_FLAG = Path("~/.config/zpkt/working-on-music")
STATUS_DIR = Path("~/Library/Logs/zpkt")
KEYCHAIN_SERVICE = "zpkt-ntfy-topic"
NTFY_URL = "https://ntfy.sh/"
REPAGE_S = 3600.0
PROBE_TIMEOUT_S = 10.0
JSONL_MAX_BYTES = 5 << 20
AUDIO_LOG_MARKS = ("Audio queue timeout", "Message Box: Audio is disabled", "Output Device: No Device")

Run = Callable[..., "subprocess.CompletedProcess[str]"]


# ---------------------------------------------------------------- the supervisors


@dataclass
class Probe:
    name: str
    ok: bool | None  # None: not installed, nothing to probe
    seconds: float = 0.0
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "seconds": round(self.seconds, 2), "detail": self.detail}


def _timed(name: str, argv: list[str], expect: str, timeout: float, run: Run) -> Probe:
    t0 = time.monotonic()
    try:
        done = run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return Probe(name, False, time.monotonic() - t0, f"no answer in {timeout:g} s (hung)")
    except OSError as exc:
        return Probe(name, False, time.monotonic() - t0, f"could not run ({exc})")
    took = time.monotonic() - t0
    out = (done.stdout or "") + (done.stderr or "")
    lines = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith("-- Loading extension")]
    if done.returncode != 0 or expect not in lines:
        return Probe(name, False, took, (" ".join(lines) or f"exit {done.returncode}")[-200:])
    return Probe(name, True, took)


def probe_supervisors(timeout: float = PROBE_TIMEOUT_S, run: Run = subprocess.run) -> list[Probe]:
    """Does Hammerspoon answer `hs -c`, and does an osascript no-op return, each within `timeout` s? Reports only:
    a hung process is left alone (killing Hammerspoon or System Events is a person's call)."""
    probes = []
    if shutil.which("hs"):
        probes.append(_timed("hammerspoon", ["hs", "-c", "return 7*6"], "42", timeout, run))
    else:
        probes.append(Probe("hammerspoon", None, detail="the hs command is not installed"))
    probes.append(_timed("osascript", ["osascript", "-e", "return 7*6"], "42", timeout, run))
    return probes


# ---------------------------------------------------------------- Live's log since the last run


def audio_log(offset: int | None) -> tuple[list[str], int]:
    """(audio trouble lines in Live's log after `offset`, the new offset). A log shorter than the offset was
    replaced (Live started again): read it from its start. With no offset (the first run), read since Live's launch."""
    size = rig.log_size()
    if offset is not None and offset > size:
        offset = 0
    lines = rig.log_since(offset)
    hits = [ln.strip() for ln in lines if any(mark in ln for mark in AUDIO_LOG_MARKS)]
    return hits, size


# ---------------------------------------------------------------- problems and paging


@dataclass
class Problem:
    kind: str  # rig | prompt | supervisor | audio-log | watch
    text: str  # for watch.json and the key; the phone gets zpkt.ableton_live.alerts' words instead

    @property
    def key(self) -> str:
        """The same problem says the same key run after run: counts and times do not make it new."""
        return f"{self.kind}:" + re.sub(r"\d+(?:[.:]\d+)*", "N", self.text)[:100]

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "text": self.text, "key": self.key}


def new_problems(problems: list[Problem], paged: dict[str, float], now: float) -> list[Problem]:
    """The problems not paged within REPAGE_S of `now` (one that lasts is paged again each hour)."""
    seen: set[str] = set()
    fresh = []
    for p in problems:
        if p.key in seen:
            continue
        seen.add(p.key)
        if now - paged.get(p.key, float("-inf")) >= REPAGE_S:
            fresh.append(p)
    return fresh


def keychain_topic(run: Run = subprocess.run) -> str | None:
    try:
        done = run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    topic = (done.stdout or "").strip()
    return topic if done.returncode == 0 and topic else None


def send_ntfy(
    topic: str, title: str, body: str, tags: str = "warning", priority: str = "high", click: str = ""
) -> None:
    headers = {"Title": title.encode("ascii", "replace").decode(), "Priority": priority, "Tags": tags}
    if click:
        headers["Click"] = click
    req = urllib.request.Request(NTFY_URL + topic, data=body.encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.status != 200:
            raise OSError(f"ntfy answered {resp.status}")


Sender = Callable[[str, str, str], None]


def page(problems: list[Problem], topic: str | None, send: Sender, look: alerts.Look) -> tuple[bool, str]:
    """(sent, note). The note never holds the topic, even when the sender's error quotes the URL."""
    if not topic:
        return False, f"no ntfy topic in the Keychain (service {KEYCHAIN_SERVICE}); nothing sent"
    title, body = alerts.message(problems, look)
    try:
        send(topic, title, body)
    except Exception as exc:
        return False, f"page failed: {type(exc).__name__}: {str(exc).replace(topic, '***')[:200]}"
    return True, "paged"


# ---------------------------------------------------------------- one run


@dataclass
class Paths:
    flag: Path = field(default_factory=lambda: MUSIC_FLAG.expanduser())
    status_dir: Path = field(default_factory=lambda: STATUS_DIR.expanduser())

    @property
    def status(self) -> Path:
        return self.status_dir / "watch.json"

    @property
    def history(self) -> Path:
        return self.status_dir / "watch.jsonl"

    @property
    def state(self) -> Path:
        return self.status_dir / "watch-state.json"


@dataclass
class Deps:
    """What a run touches outside itself; tests give fakes."""

    check: Callable[[], rig.Health] = field(default_factory=lambda: lambda: rig.check(play=False))
    prompts: Callable[[], list[sysprompts.Prompt]] = sysprompts.open_prompts
    supervisors: Callable[[], list[Probe]] = probe_supervisors
    audio_log: Callable[[int | None], tuple[list[str], int]] = audio_log
    topic: Callable[[], str | None] = keychain_topic
    send: Sender = send_ntfy
    answer: Callable[[rig.Report], None] = field(default_factory=lambda: lambda r: rig.answer_dialogs(r, rounds=1))
    holder: Callable[[], dict[str, Any]] = field(default_factory=lambda: _holder)
    repair_device: Callable[[rig.Report], bool] = rig.choose_device
    clock: Callable[[], float] = time.time


def _holder() -> dict[str, Any]:
    from zpkt.ableton_live import hold

    return hold.holder()


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(paths: Paths, status: dict[str, Any], state: dict[str, Any]) -> None:
    paths.status_dir.mkdir(parents=True, exist_ok=True)
    for path, data in ((paths.status, status), (paths.state, state)):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1) + "\n")
        os.replace(tmp, path)
    with suppress(OSError):
        if paths.history.exists() and paths.history.stat().st_size > JSONL_MAX_BYTES:
            os.replace(paths.history, paths.history.with_suffix(".jsonl.1"))
    with paths.history.open("a") as f:
        f.write(json.dumps(status) + "\n")


def _safe_to_answer(h: rig.Health, prompts: list[sysprompts.Prompt], busy: dict[str, Any]) -> str | None:
    """Why the opt-in answer must not run, or None when it may."""
    if not h.dialogs:
        return "no dialog in Live"
    if prompts:
        return "a foreign prompt is open: keys could answer it"
    if busy:
        return "a command holds Live"
    if not h.last_message:
        return "Live's log names no message box: nothing read, nothing pressed"
    if rig.answer_for(h.last_message) not in ("return", "escape"):
        return f"not a plain message ({h.last_message[:80]})"
    return None


def run_once(
    *, answer_safe: bool = False, repair: bool = True, paths: Paths | None = None, deps: Deps | None = None
) -> dict[str, Any]:
    """One look at the rig; returns the status it wrote. Never raises for what it finds.

    With `repair` (the default) it fixes the one fault it can fix safely by itself: Live with no audio output device
    ("Audio is disabled"), by choosing the last device that worked in Live's Settings (rig.choose_device, as a soft
    `rig reset` does). Not while a prompt is up or another job holds Live. A repair that works is recorded and not
    paged; one that fails is paged with the rest."""
    paths, deps = paths or Paths(), deps or Deps()
    now = deps.clock()
    state = _load(paths.state)
    status: dict[str, Any] = {"at": datetime.fromtimestamp(now).isoformat(timespec="seconds"), "pid": os.getpid()}
    if paths.flag.exists():
        status.update(skipped=f"working on music ({paths.flag} exists): no checks, no pages", ok=None)
        _write(paths, status, {**state, "waiting": []})
        return status

    problems: list[Problem] = []

    def guarded(name: str, fn: Callable[[], Any], default: Any) -> Any:
        try:
            return fn()
        except Exception as exc:
            problems.append(Problem("watch", f"the {name} look failed ({type(exc).__name__}: {str(exc)[:160]})"))
            return default

    prompts: list[sysprompts.Prompt] = guarded("prompt", deps.prompts, [])
    h: rig.Health = guarded("rig", deps.check, rig.Health())
    probes: list[Probe] = guarded("supervisor", deps.supervisors, [])
    offset = state.get("log_offset")
    hits, new_offset = guarded("log", lambda: deps.audio_log(offset if isinstance(offset, int) else None), ([], offset))

    repaired: dict[str, Any] = {"asked": repair}
    if repair and h.live_running and h.device == rig.NO_DEVICE:
        held = guarded("hold", deps.holder, {"what": "unknown"})
        if prompts:
            repaired["skipped"] = "a prompt is up: a person answers it first"
        elif held:
            repaired["skipped"] = f"Live is held ({held.get('what', 'unknown')})"
        else:
            report = rig.Report()
            ok = bool(guarded("repair", lambda: deps.repair_device(report), False))
            repaired.update(steps=report.steps, ok=ok)
            if ok:
                h = guarded("rig", deps.check, h)
                if h.device != rig.NO_DEVICE:
                    hits = [x for x in hits if "Audio is disabled" not in x and "No Device" not in x]

    # rig.check also lists the prompts (rig._foreign_prompts); the watchdog files them under their own kind
    problems += [Problem("prompt", f"foreign prompt: {p}") for p in prompts]
    problems += [Problem("rig", t) for t in h.problems if "foreign prompt" not in t]
    problems += [Problem("supervisor", f"{p.name} does not answer: {p.detail}") for p in probes if p.ok is False]
    if hits:
        problems.append(
            Problem("audio-log", f"Live's log since the last look: {len(hits)} audio line(s), latest {hits[-1][:160]}")
        )

    answered: dict[str, Any] = {"asked": answer_safe}
    if answer_safe and h.dialogs:
        why_not = _safe_to_answer(h, prompts, guarded("hold", deps.holder, {"what": "unknown"}))
        if why_not:
            answered["skipped"] = why_not
        else:
            report = rig.Report()
            guarded("answer", lambda: deps.answer(report), None)
            answered.update(steps=report.steps, needs_you=report.needs_you)

    paged: dict[str, float] = {k: float(v) for k, v in (state.get("paged") or {}).items() if isinstance(v, int | float)}
    look = alerts.Look(
        health=h,
        app_prompts=frozenset(p.owner for p in prompts if p.kind == "app"),
        asking=bool(prompts),
        busy=bool(problems and guarded("hold", deps.holder, {})),
        repair=repaired,
        answered=bool(answered.get("steps")) and not answered.get("needs_you"),
    )
    before, waiting = state.get("waiting") or [], sorted(alerts.waiting(problems, look))
    unpaged = new_problems(problems, paged, now)
    fresh = [p for p in unpaged if alerts.worth_a_push(p, look, before)]
    quiet = [p.key for p in unpaged if p not in fresh]
    sent, note = (False, "nothing new to page")
    if fresh:
        sent, note = page(fresh, guarded("topic", deps.topic, None), deps.send, look)
        if sent:
            paged.update({p.key: now for p in fresh})
    paged = {k: t for k, t in paged.items() if now - t < 24 * 3600}

    status.update(
        ok=not problems,
        needs=h.needs,
        problems=[p.as_dict() for p in problems],
        new=[p.key for p in fresh],
        quiet=quiet,  # found, and not worth a page: a running job, or a first look (alerts.worth_a_push)
        paged=sent,
        page_note=note,
        prompts=[p.as_dict() for p in prompts],
        supervisors=[p.as_dict() for p in probes],
        audio_log=hits[-10:],
        answer=answered,
        repair=repaired,
        rig=h.as_dict(),
    )
    _write(paths, status, {"log_offset": new_offset, "paged": paged, "waiting": waiting})
    return status
