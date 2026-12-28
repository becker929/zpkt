"""The app's connections to Live: the one LiveClient and the meter's UDP socket, behind one lock.

Only the app talks to Live. It opens these once, at start, and hands `LiveConnections` into every zpkt.ableton_live call (it
is an McpTransport, so `state.take(connections)` works). zpkt.ableton_live and zpkt.audio never open a connection.

The lock makes every call to Live take its turn. A call whose reply was lost (or that Live gave up on at 12 s) may
still be running in Live, so the next call first waits, under the lock, until Live answers a probe again; until then
every caller is told Live's state is unknown, and nothing else is sent. `exclusive()` holds it across several calls (one read of the whole
mix; a render), and a command that cannot get it in time is refused with a reason rather than dropped. The meter's
socket is read in its own thread and is not under the lock: a read blocks until the device sends.

Tests hand in FakeLive and a fake socket, so they need no ports.
"""

from __future__ import annotations

import contextlib
import socket
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any, Protocol

from zpkt.ableton_live.meter import DatagramSource, read_levels
from zpkt.ableton_live.transport import LOST, LiveClient, LiveError, McpResult, McpTransport, Transport

CALL_TIMEOUT_S = 10.0  # each call to Live; the Remote Script gives up at 12
BUSY_WAIT_S = 5.0  # how long a command waits for Live before it says Live is busy
SETTLE_WAIT_S = 20.0  # after a lost reply: how long the next call waits for Live to answer the probe
PROBE = "result = 1"
UNKNOWN = ("Timed out after",)  # Live's own words when it gave up waiting for code that may still run


def lost(error: str | None) -> bool:
    """Did this failure leave a call that may still run in Live (so Live's state is unknown)?"""
    return bool(error) and (str(error).startswith(LOST) or any(w in str(error) for w in UNKNOWN))


class LiveBusy(RuntimeError):
    """Live is held by another job (a render, a long read); the message says so."""


class Closable(Protocol):
    def close(self) -> None: ...


class LiveConnections:
    """The one connection to Live, as an McpTransport, plus the meter's socket. One owner, one lock."""

    def __init__(self, live: McpTransport, meter: DatagramSource | None = None, closers: tuple[Closable, ...] = ()):
        self.live = live
        self.meter = meter
        self.lock = threading.RLock()
        self._closers = closers
        self.unknown: tuple[float, str] | None = (
            None  # (when, why) a call lost its reply and Live has not answered since
        )
        self.settle_wait_s = SETTLE_WAIT_S
        self.sleep: Callable[[float], None] = time.sleep
        self.clock: Callable[[], float] = time.monotonic

    # ---- McpTransport: every call to Live holds the lock ---------------------------------------------------------
    def execute(self, code: str) -> McpResult:
        with self.lock:
            self._settle()
            res = self.live.execute(code)
            if res.status != "ok" and lost(res.error):
                self._lose(res.error or "")
                res = McpResult(status="error", error=f"{res.error}. {self._unknown_note()}", warning=res.warning)
            return res

    def run(self, code: str) -> Any:
        with self.lock:
            self._settle()
            try:
                return self.live.run(code)
            except LiveError as exc:
                if lost(str(exc)):
                    self._lose(str(exc))
                    raise LiveError(f"{exc}. {self._unknown_note()}", exc.result) from exc
                raise

    # ---- a lost reply: hold Live until it answers again ------------------------------------------------------------
    def _lose(self, why: str) -> None:
        self.unknown = (time.time(), why)

    def _unknown_note(self) -> str:
        return "What that call did in Live is unknown: read back what it should have changed before trusting it"

    def _settle(self) -> None:
        """After a lost reply, wait (holding the lock) until Live answers the probe; raise LiveBusy if it does not.
        Nothing else reaches Live while code that may still be running there has not finished."""
        if self.unknown is None:
            return
        when, why = self.unknown
        end = self.clock() + self.settle_wait_s
        while True:
            res = self.live.execute(PROBE)
            if res.status == "ok":
                self.unknown = None
                return
            if self.clock() >= end:
                raise LiveBusy(
                    f"Live has not answered since a call lost its reply at {time.strftime('%H:%M:%S', time.localtime(when))} "
                    f"({why[:120]}); its state is unknown, so nothing was sent. Check Live (`zpkt ableton_live check`, "
                    "`zpkt ableton_live rig check`) or ask a person at the rig."
                )
            self.sleep(0.5)

    def send(self, message: dict[str, Any]) -> dict[str, Any]:
        """One raw message that is not code ({"watch": ...}), under the lock (zpkt.ableton_live.watch.Sender)."""
        send = getattr(self.live, "send", None)
        if send is None:
            raise RuntimeError("this connection to Live cannot carry a raw message")
        with self.lock:
            reply: dict[str, Any] = send(message)
            return reply

    @contextlib.contextmanager
    def exclusive(self, wait_s: float | None = None) -> Iterator[LiveConnections]:
        """Hold Live for several calls. `wait_s` None waits for as long as it takes; a number gives up and raises
        LiveBusy after that many seconds."""
        if not self.lock.acquire(timeout=-1 if wait_s is None else wait_s):
            raise LiveBusy("Live is busy with another job (a render?). Try again in a moment.")
        try:
            yield self
        finally:
            self.lock.release()

    # ---- the meter -------------------------------------------------------------------------------------------------
    def read_meter(self) -> list[float] | None:
        """One meter message's RMS levels (blocks until one comes); None for a datagram that is not one."""
        if self.meter is None:
            raise RuntimeError("this app has no meter socket")
        return read_levels(self.meter)

    # ---- pushes: what Live's Remote Script sends unasked (zpkt.ableton_live.watch) ---------------------------------------------
    @property
    def connections(self) -> int:
        """How many connections the Live client has made: a new one means the Remote Script forgot the watches."""
        return int(getattr(self.live, "connections", 0))

    def on_push(self, handler: Callable[[dict[str, Any]], None]) -> None:
        """Hand each push line to `handler` (whichever thread reads it). A transport without pushes ignores this."""
        if hasattr(self.live, "on_push"):
            self.live.on_push = handler

    def pump_pushes(self, wait_s: float = 0.05) -> int:
        """Read the pushes Live has sent while no call waited, and give them to the handler. Waits up to `wait_s`
        for one without holding the lock, then takes the lock only to read."""
        readable = getattr(self.live, "readable", None)
        pump = getattr(self.live, "pump", None)
        if readable is None or pump is None:
            return 0
        if not readable(wait_s):
            return 0
        with self.lock:
            return int(pump(0.0))

    def close(self) -> None:
        for c in self._closers:
            with contextlib.suppress(OSError):
                c.close()


WITHOUT_LIVE = "this app runs without Ableton Live"  # `zpkt app --without-live`, or the rig's app_live = false


class NoLive(Transport):
    """The connection of an app that runs without Live: it opens nothing, and every call gets the reason."""

    def execute(self, code: str) -> McpResult:
        return McpResult(status="error", error=WITHOUT_LIVE)


def bind_udp(port: int) -> socket.socket:
    """A UDP socket on localhost: the app's side of the meter and of the MiniLab link's datagrams."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", port))
    return s


def open_listen_sockets(port: int) -> tuple[socket.socket, socket.socket]:
    """The two sockets of zpkt.ableton_live.listen's ListenSource, which closes them when it stops: a TCP socket listening on
    localhost `port` (the "zpkt listen" device connects to it and sends Live's sound) and a UDP socket to send the
    device its "/listen" messages from. Raises OSError when the port is taken (another reader is listening)."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # so the next capture can bind at once
        server.bind(("127.0.0.1", port))
        server.listen(1)
    except OSError:
        server.close()
        raise
    return server, socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


class MeterSocket:
    """The meter's UDP socket, bound when the first read asks, so building the app binds nothing."""

    def __init__(self, port: int) -> None:
        self.port = port
        self._sock: socket.socket | None = None
        self._closed = False
        self._lock = threading.Lock()

    def _open(self) -> socket.socket:
        with self._lock:
            if self._closed:
                raise OSError("the meter socket is closed")
            if self._sock is None:
                self._sock = bind_udp(self.port)
            return self._sock

    def recvfrom(self, size: int, /) -> tuple[bytes, Any]:
        return self._open().recvfrom(size)

    def fileno(self) -> int:
        return -1 if self._closed else 0

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._sock is not None:
                self._sock.close()


def open_connections(live_port: int | None, meter_port: int | None, pushes: bool = False) -> LiveConnections:
    """The real connections: a LiveClient (live_port None is the rig's) and the meter's socket (None: no meter).

    `pushes` keeps one connection open for good, so the Remote Script can push watched changes on it; the Remote
    Script serves one client at a time, so nothing else reaches Live while the app holds it. Off by default."""
    client = LiveClient(
        timeout=CALL_TIMEOUT_S, retries=1, port=live_port, keep=pushes, on_push=(lambda m: None) if pushes else None
    )
    sock = None if meter_port is None else MeterSocket(meter_port)
    closers: tuple[Closable, ...] = (client,) if sock is None else (client, sock)
    return LiveConnections(client, sock, closers)
