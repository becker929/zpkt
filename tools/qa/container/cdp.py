"""Minimal pure-stdlib Chrome DevTools Protocol (CDP) client over WebSocket.

No Playwright, no pytest, no third-party dependencies. Supports:
  - Browser-level BrowserContext creation for multi-tab parallel sessions per container
  - Real-time hard-fault telemetry (Runtime exceptions, console.error, non-injected 5xx)
  - V8 Precise JS Coverage (Profiler.startPreciseCoverage / takePreciseCoverage)
  - Performance metrics (JSHeapUsedSize, Nodes, JSEventListeners) for leak detection
  - Keyboard event dispatch (Space, ArrowLeft, ArrowRight, Escape)
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import queue
import socket
import struct
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class CDPError(RuntimeError):
    pass


class RawWebSocket:
    """RFC 6455 client over plain TCP loopback."""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._buf = bytearray()
        self._send_lock = threading.Lock()
        self._closed = False

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise CDPError("WebSocket handshake closed early")
            self._buf.extend(chunk)

        head_end = self._buf.index(b"\r\n\r\n")
        header_bytes = bytes(self._buf[:head_end])
        del self._buf[: head_end + 4]
        status_line = header_bytes.split(b"\r\n", 1)[0].decode("latin1")
        if "101" not in status_line:
            raise CDPError(f"WebSocket handshake failed: {status_line}")

        expected = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
        if expected.encode("ascii") not in header_bytes:
            raise CDPError("Invalid Sec-WebSocket-Accept")

        self._sock.settimeout(None)

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("WebSocket closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x81])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        with self._send_lock:
            self._sock.sendall(bytes(header) + masked)

    def send_pong(self, payload: bytes) -> None:
        mask = os.urandom(4)
        header = bytearray([0x8A, 0x80 | len(payload)]) + bytearray(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        with self._send_lock:
            self._sock.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        chunks: list[bytes] = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._read_exact(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._read_exact(8))
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(length)
            if masked:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))

            if opcode == 0x8:
                raise EOFError("WebSocket close frame")
            if opcode == 0x9:
                self.send_pong(payload)
                continue
            if opcode == 0xA:
                continue
            chunks.append(payload)
            if fin:
                return b"".join(chunks).decode("utf-8", errors="replace")

    def close(self) -> None:
        self._closed = True
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self._sock.close()


class BrowserController:
    """Browser-level CDP connection to spawn isolated BrowserContext tabs."""

    def __init__(self, port: int = 9222, timeout: float = 20.0) -> None:
        self.port = port
        ws_url = self._wait_browser_ws(port, timeout)
        self._ws = RawWebSocket(ws_url, timeout=timeout)
        self._lock = threading.Lock()
        self._next_id = 0
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._alive = True
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    @staticmethod
    def _wait_browser_ws(port: int, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as resp:
                    info = json.loads(resp.read().decode("utf-8"))
                if info.get("webSocketDebuggerUrl"):
                    return str(info["webSocketDebuggerUrl"])
            except Exception as exc:
                last_err = exc
            time.sleep(0.15)
        raise CDPError(f"Chromium browser CDP not ready on :{port}: {last_err}")

    def _pump(self) -> None:
        while self._alive:
            try:
                raw = self._ws.recv_text()
            except Exception:
                self._alive = False
                with self._lock:
                    for q in self._pending.values():
                        q.put({"error": {"message": "browser CDP closed"}})
                return
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if "id" in msg:
                with self._lock:
                    q = self._pending.pop(msg["id"], None)
                if q is not None:
                    q.put(msg)

    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            msg_id = self._next_id
            q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
            self._pending[msg_id] = q
        self._ws.send_text(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        try:
            reply = q.get(timeout=timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(msg_id, None)
            raise CDPError(f"Browser CDP timeout on {method}") from None
        if "error" in reply:
            raise CDPError(f"Browser CDP {method} error: {reply['error']}")
        return reply.get("result") or {}

    def create_isolated_page(self, url: str = "about:blank") -> tuple[str, str, str]:
        """Return (context_id, target_id, page_ws_url) for a fresh incognito tab."""
        ctx = self.send("Target.createBrowserContext", {"disposeOnDetach": False})
        ctx_id = str(ctx["browserContextId"])
        tgt = self.send(
            "Target.createTarget",
            {"url": url, "browserContextId": ctx_id, "width": 430, "height": 932},
        )
        target_id = str(tgt["targetId"])
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list", timeout=2) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                for t in targets:
                    if t.get("id") == target_id and t.get("webSocketDebuggerUrl"):
                        return ctx_id, target_id, str(t["webSocketDebuggerUrl"])
            except Exception:
                pass
            time.sleep(0.1)
        raise CDPError(f"Target {target_id} did not appear in /json/list")

    def close_isolated_page(self, ctx_id: str, target_id: str) -> None:
        with contextlib.suppress(Exception):
            self.send("Target.closeTarget", {"targetId": target_id}, timeout=5.0)
        with contextlib.suppress(Exception):
            self.send("Target.disposeBrowserContext", {"browserContextId": ctx_id}, timeout=5.0)

    def close(self) -> None:
        self._alive = False
        self._ws.close()


class CDPClient:
    """Thread-safe page-level CDP session with hard-fault + V8 coverage + Perf telemetry."""

    def __init__(self, port: int = 9222, timeout: float = 20.0, ws_url: str | None = None) -> None:
        target_ws = ws_url or self._wait_for_target(port, timeout)
        self._ws = RawWebSocket(target_ws, timeout=timeout)
        self._next_id = 0
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._alive = True

        # Collected oracle telemetry
        self.exceptions: list[dict[str, Any]] = []
        self.console_errors: list[dict[str, Any]] = []
        self.http_5xx: list[dict[str, Any]] = []
        self.console_all: list[dict[str, Any]] = []
        self.injected_fault_urls: dict[str, float] = {}
        self.expected_502_until: float = 0.0
        self.expected_drop_until: float = 0.0
        self._coverage_active = False

        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

        self.send("Runtime.enable")
        self.send("Log.enable")
        self.send("Network.enable")
        self.send("Page.enable")
        self.send("Performance.enable")
        self.send("Profiler.enable")
        self.start_coverage()

    @staticmethod
    def _wait_for_target(port: int, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                for t in targets:
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                        return str(t["webSocketDebuggerUrl"])
            except Exception as exc:
                last_err = exc
            time.sleep(0.15)
        raise CDPError(f"Chromium CDP target not ready on :{port}: {last_err}")

    def allow_expected_502_for(self, seconds: float) -> None:
        self.expected_502_until = max(self.expected_502_until, time.time() + seconds)

    def allow_expected_drop_for(self, seconds: float) -> None:
        self.expected_drop_until = max(self.expected_drop_until, time.time() + seconds)

    def start_coverage(self) -> None:
        with contextlib.suppress(Exception):
            self.send("Profiler.startPreciseCoverage", {"callCount": True, "detailed": True}, timeout=10.0)
            self._coverage_active = True

    def take_coverage(self) -> list[dict[str, Any]]:
        if not self._coverage_active:
            return []
        try:
            res = self.send("Profiler.takePreciseCoverage", timeout=15.0)
            return list(res.get("result") or [])
        except Exception:
            return []

    def get_metrics(self) -> dict[str, float]:
        try:
            res = self.send("Performance.getMetrics", timeout=10.0)
            return {str(m["name"]): float(m["value"]) for m in (res.get("metrics") or [])}
        except Exception:
            return {}

    def _pump(self) -> None:
        while self._alive:
            try:
                raw = self._ws.recv_text()
            except Exception:
                self._alive = False
                with self._lock:
                    for q in self._pending.values():
                        q.put({"error": {"message": "CDP socket closed"}})
                return
            try:
                msg = json.loads(raw)
            except ValueError:
                continue

            if "id" in msg:
                with self._lock:
                    q = self._pending.pop(msg["id"], None)
                if q is not None:
                    q.put(msg)
            else:
                self._on_event(msg.get("method", ""), msg.get("params") or {})

    def _on_event(self, method: str, params: dict[str, Any]) -> None:
        now = time.time()
        if method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            exc = details.get("exception") or {}
            self.exceptions.append(
                {
                    "t": now,
                    "text": details.get("text", ""),
                    "description": exc.get("description", ""),
                    "url": details.get("url", ""),
                    "line": details.get("lineNumber"),
                }
            )
        elif method == "Runtime.consoleAPICalled":
            kind = params.get("type", "")
            args = [a.get("value", a.get("description", "")) for a in params.get("args") or []]
            entry = {"t": now, "type": kind, "text": " ".join(str(a) for a in args)}
            self.console_all.append(entry)
            if len(self.console_all) > 400:
                del self.console_all[:100]
            if kind == "error":
                self.console_errors.append(entry)
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            if entry.get("level") == "error":
                url = str(entry.get("url", ""))
                text = str(entry.get("text", ""))
                injected_at = self.injected_fault_urls.get(url)
                if injected_at is not None and (now - injected_at) < 10.0 and ("503" in text or "502" in text):
                    return
                if now <= self.expected_502_until and ("502" in text or "ERR_CONNECTION" in text):
                    return
                if now <= self.expected_drop_until and (
                    "ERR_EMPTY_RESPONSE" in text or "ERR_CONNECTION_RESET" in text or "ERR_FAILED" in text
                ):
                    return
                self.console_errors.append({"t": now, "type": "log.error", "text": text, "url": url})
        elif method == "Network.responseReceived":
            resp = params.get("response") or {}
            status = int(resp.get("status") or 0)
            headers = {str(k).lower(): str(v) for k, v in (resp.get("headers") or {}).items()}
            url = str(resp.get("url", ""))
            if status >= 500:
                if headers.get("x-qa-injected-fault") == "1" or (status == 502 and now <= self.expected_502_until):
                    self.injected_fault_urls[url] = now
                else:
                    self.http_5xx.append(
                        {"t": now, "status": status, "url": url, "statusText": resp.get("statusText", "")}
                    )

    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            msg_id = self._next_id
            q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
            self._pending[msg_id] = q
        self._ws.send_text(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        try:
            reply = q.get(timeout=timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(msg_id, None)
            raise CDPError(f"CDP timeout on {method}") from None
        if "error" in reply:
            raise CDPError(f"CDP {method} error: {reply['error']}")
        return reply.get("result") or {}

    def navigate(self, url: str) -> None:
        self.send("Page.navigate", {"url": url})

    def reload(self) -> None:
        self.send("Page.reload", {"ignoreCache": False})

    def dispatch_key(self, key: str) -> None:
        codes = {
            " ": ("Space", 32, " "),
            "ArrowLeft": ("ArrowLeft", 37, ""),
            "ArrowRight": ("ArrowRight", 39, ""),
            "Escape": ("Escape", 27, ""),
            "Enter": ("Enter", 13, "\r"),
        }
        code, vk, text = codes.get(key, (key, 0, key if len(key) == 1 else ""))
        self.send(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": key, "code": code, "windowsVirtualKeyCode": vk, "text": text},
            timeout=5.0,
        )
        self.send(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": key, "code": code, "windowsVirtualKeyCode": vk},
            timeout=5.0,
        )

    def evaluate(self, expression: str, await_promise: bool = True, timeout: float = 15.0) -> Any:
        res = self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in res:
            raise CDPError(f"JS eval exception: {res['exceptionDetails']}")
        return (res.get("result") or {}).get("value")

    def screenshot_png(self) -> bytes:
        res = self.send("Page.captureScreenshot", {"format": "png"}, timeout=15.0)
        return base64.b64decode(res.get("data", ""))

    def close(self) -> None:
        self._alive = False
        self._ws.close()
