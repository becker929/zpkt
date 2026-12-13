"""Legacy pages: a small standard-library server's handler, run as it is under a path prefix of the app's server.

Anthony's music pages each began as their own server on their own port (the music inventory, HW003's progress and
triage, the Klangkuenstler wiki, Hazard Cut, the monkey's page, the walkthrough journal). The studio (contrib/studio)
puts them all on the app's one server. Each page's own handler class (a `BaseHTTPRequestHandler`) answers its requests
unchanged, on the app's connection: its byte ranges, its writes and its errors are its own. What changes on the way
out is only where its links point. A page written for "/" links to "/media/x"; under "/hw003" that is
"/hw003/media/x". So in an HTML answer every href, src, action and poster that starts with one "/" gets the prefix,
and so does a Location header. Scripts that fetch from "/" are not rewritten: those pages fetch relative paths.

    mounts.add("/hw003", LegacyMount("/hw003", server_module.H))
"""

from __future__ import annotations

import contextlib
import io
import re
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import urlparse

from zpkt.app.mounts import MountReply, Request

ROOTED = re.compile(rb"""(\s(?:href|src|action|poster)=)(["']?)/(?!/)""", re.IGNORECASE)
MAX_HTML = 32 * 2**20  # an HTML answer is held whole to rewrite it; past this it goes out as it came


def rewrite_html(body: bytes, prefix: str) -> bytes:
    """Every href, src, action and poster that starts with one "/" now starts with `prefix` + "/"."""
    return ROOTED.sub(lambda m: m[1] + m[2] + prefix.encode() + b"/", body)


class PrefixWriter(io.RawIOBase):
    """The legacy handler's wfile. It holds the head of the answer until the blank line, then: a Location that starts
    with "/" gets the prefix; an HTML answer is held whole and rewritten when the handler is done (its Content-Length
    told again); anything else (audio, video, JSON) goes straight to the connection as it is written."""

    def __init__(self, out: Any, prefix: str) -> None:
        super().__init__()
        self.out = out
        self.prefix = prefix
        self.head = b""
        self.head_done = False
        self.html: bytearray | None = None
        self.lines: list[bytes] = []
        self.wrote = False  # did anything reach the connection

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        b = bytes(data)
        if not self.head_done:
            self.head += b
            end = self.head.find(b"\r\n\r\n")
            if end < 0:
                return len(b)
            head, rest = self.head[:end], self.head[end + 4 :]
            self.head_done = True
            self._start(head)
            if rest:
                self._body(rest)
            return len(b)
        self._body(b)
        return len(b)

    def _start(self, head: bytes) -> None:
        lines = head.split(b"\r\n")
        html = False
        for i, line in enumerate(lines[1:], 1):
            name, _, value = line.partition(b":")
            key = name.strip().lower()
            if key == b"location" and value.strip().startswith(b"/") and not value.strip().startswith(b"//"):
                lines[i] = b"Location: " + self.prefix.encode() + value.strip()
            if key == b"content-type" and b"text/html" in value.lower():
                html = True
        if html:
            self.lines = lines
            self.html = bytearray()
        else:
            self._send(b"\r\n".join(lines) + b"\r\n\r\n")

    def _body(self, b: bytes) -> None:
        if self.html is not None:
            self.html += b
            if len(self.html) > MAX_HTML:  # too big to hold: send it as it is
                self._send(b"\r\n".join(self.lines) + b"\r\n\r\n" + bytes(self.html))
                self.html = None
            return
        self._send(b)

    def _send(self, b: bytes) -> None:
        self.wrote = True
        self.out.write(b)

    def flush(self) -> None:
        if self.html is None and self.head_done:
            self.out.flush()

    def finish(self) -> None:
        """The handler is done: send a held HTML answer, rewritten, with its new length."""
        if not self.head_done and self.head:
            self._send(self.head)
        if self.html is not None:
            body = rewrite_html(bytes(self.html), self.prefix)
            lines = [ln for ln in self.lines if not ln.lower().startswith(b"content-length:")]
            lines.append(b"Content-Length: " + str(len(body)).encode())
            self.html = None
            self._send(b"\r\n".join(lines) + b"\r\n\r\n" + body)
        self.out.flush()


class LegacyMount:
    """One standard-library handler class, answering under `prefix`. `attrs` are set on each handler before it runs
    (what its __init__ would have set, such as SimpleHTTPRequestHandler's `directory`)."""

    def __init__(self, prefix: str, handler: type[BaseHTTPRequestHandler], **attrs: Any) -> None:
        self.prefix = prefix
        quiet = {"log_message": lambda *_a, **_k: None}
        self.handler: type[BaseHTTPRequestHandler] = type(handler.__name__, (handler,), quiet)
        self.attrs = attrs

    def handle(self, request: Request) -> MountReply | None:
        if request.path == self.prefix:  # "/klang" -> "/klang/", so the page's relative paths resolve under it
            return self._redirect(request)
        method = getattr(self.handler, "do_" + request.method, None)
        if method is None:
            return MountReply(405, b"not allowed here", "text/plain")
        conn = request.connection
        query = urlparse(conn.path).query
        h = self.handler.__new__(self.handler)
        h.server = conn.server
        h.client_address = conn.client_address
        h.request = conn.request
        h.rfile = conn.rfile
        out = PrefixWriter(conn.wfile, self.prefix)
        h.wfile = out  # type: ignore[assignment]
        h.command = request.method
        h.request_version = conn.request_version
        h.requestline = conn.requestline
        h.headers = conn.headers
        h.close_connection = True
        h.path = request.rest + ("?" + query if query else "")
        for k, v in self.attrs.items():
            setattr(h, k, v)
        try:
            method(h)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            if not out.wrote and not out.head_done:
                conn.close_connection = True
                return MountReply(500, f"{type(exc).__name__}: {exc}".encode(), "text/plain")
        finally:
            # the legacy answer is HTTP/1.0 and may carry no length (an error, a 204): never reuse the connection
            conn.close_connection = True
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            out.finish()
        return None

    def _redirect(self, request: Request) -> MountReply | None:
        conn = request.connection
        query = urlparse(conn.path).query
        conn.send_response(301)
        conn.send_header("Location", self.prefix + "/" + ("?" + query if query else ""))
        conn.send_header("Content-Length", "0")
        conn.end_headers()
        return None
