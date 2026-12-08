"""What a monkey test is doing, for the pages (Anthony, 8 December 2026: "I need a clear indicator that the monkey is
running, stopping, and stopped on the app").

A monkey test (contrib/monkey) drives the app's pages headless while Anthony is away, on a lab copy of a project. It
tells the app how it is going with `monkey.say` (cli only): running, stopping (he came back: it undoes its own
edits and puts Live back on his set) or stopped. Every page shows that as a strip across its top (shell/monkey.js,
which reads GET /api/monkey).

Two things the app decides itself:
- A person at a page through the tailnet (his phone) while it runs: stopping at once. The monkey also stops for that
  before its next step, and a later "running" from the same run does not take it back.
- Nothing heard from a running monkey for SILENT_S: silent. It may have died with a lab copy open.
A stopped monkey shows for SHOW_STOPPED_S, then the strip goes.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

STATES = ("running", "stopping", "stopped")
SILENT_S = 20 * 60
SHOW_STOPPED_S = 30 * 60


class Monkey:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._now: dict[str, Any] = {}

    def say(self, state: str, what: str = "", run: str = "", page_port: int | None = None) -> dict[str, Any]:
        """The monkey's word: `state` one of STATES, `what` it is doing, `run` which run (when it started)."""
        if state not in STATES:
            raise ValueError(f"state is one of {', '.join(STATES)}, not {state!r}")
        now = self.clock()
        with self._lock:
            old = self._now
            same_run = bool(old) and old.get("run") == run
            if same_run and state == "running" and old.get("state") in ("stopping", "stopped"):
                state, what = old["state"], old["what"]  # a step already under way when he came back: still stopping
            since = old["since"] if same_run and old.get("state") == state else now
            self._now = {"state": state, "what": what, "run": run, "since": since, "heard": now}
            if page_port is not None:
                self._now["page_port"] = int(page_port)
            elif same_run and "page_port" in old:
                self._now["page_port"] = old["page_port"]
        return self.view() or {}

    def person_back(self) -> bool:
        """A person is at a page: a running monkey is stopping from now. True when that changed it."""
        with self._lock:
            if self._now.get("state") != "running":
                return False
            now = self.clock()
            self._now.update(state="stopping", what="You're back: it stops before its next step", since=now)
            return True

    def view(self) -> dict[str, Any] | None:
        """{"state" (STATES or "silent"), "what", "since", "heard_s", "page_port"?}; None when there is nothing to show."""
        with self._lock:
            now, it = self.clock(), dict(self._now)
        if not it:
            return None
        heard_s = now - it["heard"]
        if it["state"] == "stopped" and now - it["since"] > SHOW_STOPPED_S:
            return None
        if it["state"] != "stopped" and heard_s > SILENT_S:
            it["state"], it["since"] = "silent", it["heard"]
        it["heard_s"] = round(heard_s)
        it.pop("heard")
        return it
