"""What the Listen chain did, kept for whoever has to find out why nothing was heard.

`AudioLog` keeps the last few hundred events (a capture started or ended and from where, a listener came or left
and how much of its sound was dropped, a capture that could not start and why) and the level of the captured sound
for the last two minutes, one peak a second. `GET /app/listen/log` gives both; each event also goes to the app's own
log (the logger "zpkt.app.listen"). Nothing here touches the sound.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from array import array
from collections import deque
from typing import Any

log = logging.getLogger("zpkt.app.listen")
EVENTS = 300
LEVEL_SECONDS = 120


def peak_db(pcm: bytes) -> float:
    """The peak of s16le PCM in dBFS; -120 for silence."""
    a = array("h")
    a.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    top = max(max(a, default=0), -min(a, default=0))
    return round(20 * math.log10(top / 32768), 1) if top else -120.0


class AudioLog:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=EVENTS)
        self._levels: deque[tuple[float, float]] = deque(maxlen=LEVEL_SECONDS)
        self._second = 0
        self._top = -120.0

    def add(self, event: str, **fields: Any) -> None:
        entry = {"t": round(time.time(), 3), "event": event, **fields}
        with self._lock:
            self._events.append(entry)
        log.info("listen: %s %s", event, " ".join(f"{k}={v}" for k, v in fields.items()))

    def heard(self, pcm: bytes) -> None:
        """Captured sound went by: its peak joins this second's, and a finished second is kept."""
        now = int(time.time())
        level = peak_db(pcm)
        with self._lock:
            if now != self._second:
                if self._second:
                    self._levels.append((float(self._second), self._top))
                self._second, self._top = now, -120.0
            self._top = max(self._top, level)

    def read(self) -> dict[str, Any]:
        with self._lock:
            return {
                "events": list(self._events),
                "levels": [list(x) for x in self._levels],
                "now": round(time.time(), 3),
            }
