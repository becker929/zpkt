"""The loudness meters, recorded: while Live plays, every track's loudness goes into the audio log bar by bar, so an
agent knows how loud anything that has played is without a bounce.

The meters (zpkt.ableton_live.loudness; contrib/mixdesk/loudness.py puts one last on every track, return and Main) send a
reading ten times a second: the slot of the track it is on, the song time, whether Live plays, the K-weighted RMS
of each channel over 100 ms and the peak. `take` keeps the readings that came while Live played, per track, a bar
at a time; a bar is whole once a reading of a later bar comes (or of an earlier one: the loop went round), and is
kept when it has most of its blocks (a bar that playback started or stopped in, or jumped out of, is dropped).

`tick` (every TICK_S while readings come) reads every track's fingerprint (zpkt.ableton_live.soundstate: one call, about
40 ms in Live) and writes the whole bars to the log under it, when the fingerprint is the one the previous tick
read: a bar heard across a change belongs to no one sound and is dropped. A meter is before the track's fader, so
each block is scaled by the fader's gain (a muted track is silence; a track whose fader is automated is not
recorded). The mix is recorded only while the monitor hears Now: a reference heard plays through Main.
"""

from __future__ import annotations

import logging
import math
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from zpkt.ableton_live import loudness, soundstate

if TYPE_CHECKING:
    from zpkt.app.desk import Desk

log = logging.getLogger(__name__)

TICK_S = 2.0
WHOLE = 0.8  # a bar is kept when it has this share of the blocks its length holds
SOURCE = "meter"


@dataclass
class Track:
    """One meter's readings, a bar at a time."""

    bar: int | None = None
    since: int = 0  # the ticks done when `bar`'s first reading came
    blocks: list[tuple[float, float, float]] = field(default_factory=list)  # (beat, power, peak) of `bar`
    # the bars done since the last tick: bar -> (the ticks done when it began, its blocks)
    whole: dict[int, tuple[int, list[tuple[float, float, float]]]] = field(default_factory=dict)


class LoudRecorder:
    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        self.lock = threading.Lock()
        self.tracks: dict[int, Track] = {}  # by slot
        self.heard = False  # a reading while playing came since the last tick
        self.last: dict[str, str] = {}  # each track's fingerprint at the last tick
        self.changed: dict[str, int] = {}  # the tick at which each track's fingerprint last changed
        self.ticks = 0
        self.per_bar = 4.0
        self.bar_s = 2.0
        self.written = 0  # bars written, for the status and the tests

    # ---- readings --------------------------------------------------------------------------------------------------

    def take(self, r: loudness.Reading) -> None:
        if not r.playing:
            return
        bar = math.floor(r.beat / self.per_bar + 1e-9) + 1
        with self.lock:
            self.heard = True
            t = self.tracks.setdefault(r.slot, Track())
            if t.bar != bar:
                if t.bar is not None and t.blocks:
                    t.whole[t.bar] = (t.since, t.blocks)
                t.bar, t.since, t.blocks = bar, self.ticks, []
            t.blocks.append((r.beat, r.power, r.peak))

    # ---- writing ---------------------------------------------------------------------------------------------------

    def tick(self) -> int:
        """Write the whole bars of each track whose sound did not change since the last tick. Returns the bars
        written."""
        with self.lock:
            if not self.heard and not any(t.whole for t in self.tracks.values()):
                return 0
            self.heard = False
        states = soundstate.states(self.desk.conn)
        self.per_bar = float(states["beats_per_bar"])
        self.bar_s = self.per_bar * 60.0 / float(states["tempo"])
        by_slot: dict[int, list[str]] = {}
        for what, slot in states["meters"].items():
            by_slot.setdefault(slot, []).append(what)
        hearing_now = str(self.desk.monitor.message().get("hearing")) == "now"
        with self.lock:
            done = {slot: t.whole for slot, t in self.tracks.items() if t.whole}
            for t in self.tracks.values():
                t.whole = {}
        name = self.desk.settings.set_name
        now = self.ticks + 1  # this tick
        for what in states["meters"]:
            if soundstate.of(states, what) != self.last.get(what):
                self.changed[what] = now  # it changed since the last tick (or was not read before)
        written = 0
        for slot, bars in done.items():
            whats = by_slot.get(slot, [])
            if len(whats) != 1:  # no meter, or two with one slot (a duplicated track): whose is it?
                continue
            what = whats[0]
            state = soundstate.of(states, what)
            gain = states["gains"].get(what)
            if state is None or gain is None:
                continue
            if what == "mix" and not hearing_now:
                continue
            need = WHOLE * self.bar_s / 0.1
            keep = {
                bar: ([p * gain * gain for _, p, _ in sorted(b)], max(k for _, _, k in b) * gain)
                for bar, (since, b) in bars.items()
                if len(b) >= need and since >= self.changed.get(what, now)  # began after the sound's last change
            }
            if keep:
                self.desk.audio_log.add_blocks(set_name=name, what=what, state=state, source=SOURCE, bars=keep)
                written += len(keep)
        self.last = {w: s for w in states["meters"] if (s := soundstate.of(states, w)) is not None}
        self.ticks = now
        self.written += written
        return written

    # ---- the threads -----------------------------------------------------------------------------------------------

    def serve(self, sock: socket.socket) -> None:
        """The meters' datagrams; a bad one is dropped."""
        while True:
            try:
                data, _ = sock.recvfrom(4096)
            except OSError:
                if sock.fileno() == -1:
                    return
                time.sleep(0.1)
                continue
            if (r := loudness.parse(data)) is not None:
                self.take(r)

    def run_ticks(self) -> None:
        while True:
            time.sleep(TICK_S)
            try:
                self.tick()
            except Exception as exc:  # Live busy or gone: the bars wait for the next tick
                log.info("app: the loudness meters were not written this time (%s)", type(exc).__name__)


def start(desk: Desk, port: int) -> LoudRecorder | None:
    """Listen for the meters on `port` (the app's connections bind it) and write what they say; None when the port
    is taken."""
    from zpkt.app.connections import bind_udp

    try:
        sock = bind_udp(port)
    except OSError as exc:
        log.warning("app: the loudness meters' port %s is taken (%s); not recording them", port, exc)
        return None
    rec = LoudRecorder(desk)
    threading.Thread(target=rec.serve, args=(sock,), daemon=True, name="loudness").start()
    threading.Thread(target=rec.run_ticks, daemon=True, name="loudness-ticks").start()
    return rec


def status(rec: LoudRecorder | None) -> dict[str, Any]:
    if rec is None:
        return {"recording": False}
    return {"recording": True, "meters_heard": len(rec.tracks), "bars_written": rec.written}


__all__ = ["SOURCE", "TICK_S", "LoudRecorder", "start", "status"]
