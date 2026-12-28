"""One client for the AbletonLiveMCP Remote Script, plus the doubles tests use.

The Remote Script runs inside Live on 127.0.0.1:16619 (the rig's live_port: zpkt.ableton_live.config) and speaks one JSON
object per line:

    -> {"id": "cmd-1", "code": "<python>"}          or  {"ping": true}
    <- {"status": "ok", "result": ..., "elapsed": s}     {"status": "ok", "pong": true}
    <- {"status": "error", "error": "...", "traceback": "...", "warning": "..."}

The code runs on Live's main thread, as an expression if it parses as one, else as statements
that may set `result`. The server stops waiting after 12 s and answers "Timed out after 12s"
with a warning that the code may still be running, so keep each call well under that. A call
costs about 0.85 s whatever it does, so batch edits into one call (50 parameter sets took
0.76 s in one call and 42.6 s as 50 calls; ableton_live/docs/probe-packing-findings.md).

LiveClient opens a connection per call: the server serves one connection at a time, and
other tools share it. It retries only while connecting, when the request cannot have reached
Live. A request that was sent and then lost its reply may still run, and sending it again
could apply an edit twice, so that is an error for the caller to judge.
"""

from __future__ import annotations

import contextlib
import json
import select
import socket
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from zpkt.ableton_live import config

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 16619  # the Remote Script's own port; clients default to the rig's live_port, which is this unless set
UNREACHABLE = "Cannot reach Ableton"  # nothing was sent: StepRunner may try again
LOST = "Lost the reply from Ableton"  # sent, no reply: it may have run, so never resend it
APP_DOWN = (
    "Cannot reach the zpkt app"  # the same, for a call that goes through the app (zpkt.ableton_live.app_transport)
)
APP_SAID = "the zpkt app said"  # the app answered instead of Live (busy, another set open, no word for it): nothing ran


@dataclass
class McpResult:
    status: Literal["ok", "error"]
    result: Any = None
    error: str | None = None
    warning: str | None = None  # e.g. "Code may still be running on the main thread."
    elapsed: float | None = None  # seconds Live spent running the code
    traceback: str | None = None


class LiveError(RuntimeError):
    """A LOM call failed: Live raised, timed out or could not be reached. `.result` is the reply."""

    def __init__(self, message: str, result: McpResult | None = None) -> None:
        super().__init__(message)
        self.result = result


@runtime_checkable
class McpTransport(Protocol):
    """What the rest of zpkt.ableton_live needs from a connection to Live."""

    def execute(self, code: str) -> McpResult:
        """Run code; report failure in the result."""
        ...

    def run(self, code: str) -> Any:
        """Run code; return its result or raise LiveError."""
        ...


class Transport:
    """`run` on top of `execute`, shared by every transport."""

    def execute(self, code: str) -> McpResult:
        raise NotImplementedError

    def run(self, code: str) -> Any:
        """Execute code and return its result; raise LiveError if it failed."""
        res = self.execute(code)
        if res.status == "ok":
            return res.result
        message = res.error or "unknown error"
        if res.warning:
            message += f" ({res.warning})"
        first = code.strip().splitlines()[0][:70] if code.strip() else ""
        raise LiveError(f"{message} [in {first!r}]", res)


class _NotSent(OSError):
    """The connection failed before the request went out: safe to try again."""


class _Lost(OSError):
    """The request went out but no usable reply came back: it may have run."""


class LiveClient(Transport):
    """TCP client for the AbletonLiveMCP Remote Script."""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int | None = None,
        timeout: float = 15.0,
        retries: int = 2,
        backoff: float = 0.5,
        keep: bool = False,
        on_push: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        """port: None is the rig's live_port. keep: hold one connection for every call (a new one costs about half
        a second on the Live rig). The Remote Script serves one client at a time, so only a short-lived command
        should keep it. on_push: told of each push line the server sends (a watch's changes); needs keep."""
        self.host, self.timeout = host, timeout
        self.on_push = on_push
        self._carry = b""  # bytes read past the end of a line
        self.port = config.rig().live_port if port is None else port
        self.retries, self.backoff = retries, backoff
        self.keep = keep
        self._sock: socket.socket | None = None
        self._cmd_id = 0
        self.connections = (
            0  # connections made so far: a watch lives as long as its connection, so a new one means ask again
        )

    @staticmethod
    def via_app(who: str = "cli", expect_set: str | None = None) -> McpTransport:
        """A transport that sends the code to the zpkt app instead of to Live: the app's one connection, its lock,
        its log (who: cli, booth, demo or agent). One line to switch a caller; docs/app-clients.md. `expect_set`
        names the set every move is for (a lab agent's `lab_` set)."""
        from zpkt.ableton_live.app_transport import AppTransport

        return AppTransport(who, expect_set=expect_set)

    @staticmethod
    def default(who: str = "cli", **kwargs: Any) -> McpTransport:
        """A LiveClient, or the app's transport when ZPKT_LIVE_VIA=app (`kwargs` are LiveClient's)."""
        from zpkt.ableton_live.app_transport import configured_via

        return LiveClient.via_app(who) if configured_via() == "app" else LiveClient(**kwargs)

    def close(self) -> None:
        self._carry = b""
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None

    def execute(self, code: str) -> McpResult:
        self._cmd_id += 1
        try:
            reply = self._exchange({"id": f"cmd-{self._cmd_id}", "code": code})
        except (_NotSent, _Lost) as exc:
            return McpResult(status="error", error=str(exc))
        ok = reply.get("status") == "ok"
        return McpResult(
            status="ok" if ok else "error",
            result=reply.get("result"),
            error=None if ok else str(reply.get("error") or reply),
            warning=reply.get("warning") or reply.get("hint"),
            elapsed=reply.get("elapsed"),
            traceback=reply.get("traceback"),
        )

    def send(self, message: dict[str, Any]) -> dict[str, Any]:
        """One raw message that is not code ({"watch": [...]}, {"unwatch": true}); the reply as the server sent it.
        Raises LiveError when the reply is lost."""
        try:
            return self._exchange(message)
        except (_NotSent, _Lost) as exc:
            raise LiveError(str(exc)) from exc

    def readable(self, wait_s: float = 0.0) -> bool:
        """Is something waiting on the kept connection (a push)? Waits up to `wait_s`. Needs no lock: it reads
        nothing, so it can wait while other calls go on."""
        sock = self._sock
        if sock is None:
            time.sleep(wait_s)
            return False
        if b"\n" in self._carry:
            return True
        try:
            ready, _, _ = select.select([sock], [], [], wait_s)
        except (OSError, ValueError):  # the socket was closed under us
            return False
        return bool(ready)

    def pump(self, wait_s: float = 0.0) -> int:
        """Read what the server pushed while no call was waiting, and give each push to `on_push`. Waits up to
        `wait_s` for the first. Returns how many pushes it handled. Call it with the connection's lock held."""
        sock = self._sock
        if sock is None:
            return 0
        handled = 0
        try:
            while True:
                if b"\n" not in self._carry:
                    ready, _, _ = select.select([sock], [], [], wait_s if handled == 0 else 0.0)
                    if not ready:
                        break
                    part = sock.recv(65536)
                    if not part:  # the server closed
                        self.close()
                        break
                    self._carry += part
                line, _, self._carry = self._carry.partition(b"\n")
                if line.strip():
                    handled += self._deliver(line)
        except OSError:
            self.close()
        return handled

    def _deliver(self, line: bytes) -> int:
        """A line read with no call waiting: a push goes to on_push (1); anything else is dropped (0)."""
        try:
            message = json.loads(line)
        except ValueError:
            return 0
        if isinstance(message, dict) and "push" in message and self.on_push is not None:
            self.on_push(message)
            return 1
        return 0

    def ping(self) -> float:
        """Round-trip seconds of the server's ping; raise LiveError without a pong.

        The server answers a ping from its own thread, so a pong shows the Remote Script is
        listening, not that Live's main thread is free: `run("result = 1")` checks that.
        """
        t0 = time.monotonic()
        try:
            reply = self._exchange({"ping": True})
        except (_NotSent, _Lost) as exc:
            raise LiveError(str(exc)) from exc
        if not reply.get("pong"):
            raise LiveError(f"no pong from the Remote Script: {reply}")
        return time.monotonic() - t0

    def _connect(self) -> socket.socket:
        """Connect, retrying with backoff: nothing has been sent yet, so a retry is safe."""
        attempt = 0
        while True:
            try:
                sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
                self.connections += 1
                return sock
            except OSError as exc:
                if attempt >= self.retries:
                    raise _NotSent(f"{UNREACHABLE}: {exc}") from exc
            time.sleep(self.backoff * 2**attempt)
            attempt += 1

    def _exchange(self, message: dict[str, Any]) -> dict[str, Any]:
        data = (json.dumps(message) + "\n").encode()
        if not self.keep:
            with self._connect() as sock:
                line = self._ask(sock, data)
        else:
            if self._sock is not None:
                try:  # a kept connection may have gone stale: nothing was sent, so start a new one
                    self._sock.sendall(data)
                except OSError:
                    self.close()
                else:
                    line = self._read(self._sock)
            if self._sock is None:
                self._sock = self._connect()
                line = self._ask(self._sock, data)
        while True:
            if not line.strip():
                raise _Lost(f"{LOST}: Live closed the connection without a reply")
            try:
                reply: dict[str, Any] = json.loads(line)
            except ValueError as exc:
                raise _Lost(f"{LOST}: unreadable reply {line[:80]!r}") from exc
            if self.on_push is None or "push" not in reply or self._sock is None:
                return reply
            self.on_push(reply)  # a push that came before the reply: hand it on and go on waiting
            line = self._read(self._sock)

    def _ask(self, sock: socket.socket, data: bytes) -> bytes:
        try:
            sock.sendall(data)
        except OSError as exc:
            self.close()
            raise _Lost(f"{LOST}: connection lost ({exc}); the code may have run") from exc
        return self._read(sock)

    def _read(self, sock: socket.socket) -> bytes:
        """One line (with its newline), or what came before the connection closed. Bytes past the line are kept for
        the next read: a push may follow a reply in one packet."""
        try:
            buf, self._carry = self._carry, b""
            while b"\n" not in buf:
                part = sock.recv(65536)
                if not part:
                    break
                buf += part
            line, newline, rest = buf.partition(b"\n")
            self._carry = rest
            return line + newline
        except TimeoutError as exc:
            self.close()
            raise _Lost(f"{LOST}: no reply in {self.timeout:g} s; the code may still run") from exc
        except OSError as exc:
            self.close()
            raise _Lost(f"{LOST}: connection lost ({exc}); the code may have run") from exc


class DryRunTransport(Transport):
    """Print each code block without executing it. Used for --dry-run."""

    def execute(self, code: str) -> McpResult:
        print("--- DRY RUN ---")
        print(code)
        print("---------------")
        return McpResult(status="ok", result="dry-run ok")


class MockTransport(Transport):
    """Return canned responses for unit tests, recording every call."""

    def __init__(self, responses: Sequence[McpResult] | None = None) -> None:
        self._queue: list[McpResult] = list(responses) if responses else []
        self._calls: list[str] = []

    @property
    def calls(self) -> list[str]:
        return self._calls

    def execute(self, code: str) -> McpResult:
        self._calls.append(code)
        if self._queue:
            return self._queue.pop(0)
        return McpResult(status="ok", result="mock ok")
