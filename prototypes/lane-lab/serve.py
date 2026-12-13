#!/usr/bin/env python3
"""Read-only loopback server for the Lane Lab standalone UI prototype.

Binds strictly to 127.0.0.1 and enforces the same Host allow-list rule as zpkt.app.web:
localhost, 127.0.0.1, [::1], any *.ts.net name (via `tailscale serve`), and optional
comma-separated names in ZPKT_APP_HOSTS. Zero third-party dependencies.
"""

from __future__ import annotations

import argparse
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
SHELL_CSS = HERE.parents[1] / "src" / "zpkt" / "app" / "static" / "shell" / "shell.css"

ROUTES: dict[str, tuple[Path, str]] = {
    "/": (HERE / "index.html", "text/html; charset=utf-8"),
    "/index.html": (HERE / "index.html", "text/html; charset=utf-8"),
    "/lane-lab.css": (HERE / "lane-lab.css", "text/css; charset=utf-8"),
    "/lane-lab.js": (HERE / "lane-lab.js", "text/javascript; charset=utf-8"),
    "/app/shell/shell.css": (SHELL_CSS, "text/css; charset=utf-8"),
}

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def split_host(raw: str) -> str:
    value = raw.strip().lower()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end != -1 else ""
    return value.split(":", 1)[0]


def host_allowed(raw: str, extra: set[str]) -> bool:
    name = split_host(raw)
    if not name:
        return False
    return name in LOOPBACK_HOSTS or name.endswith(".ts.net") or name in extra


def make_handler(extra_hosts: set[str]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _serve(self, head_only: bool) -> None:
            host = self.headers.get("Host", "")
            if not host_allowed(host, extra_hosts):
                self.send_response(403)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                if not head_only:
                    self.wfile.write(b"Forbidden host\n")
                return

            path = urlsplit(self.path).path
            if path == "/health":
                body = b'{"ok":true,"app":"lane-lab"}\n'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if not head_only:
                    self.wfile.write(body)
                return

            entry = ROUTES.get(path)
            if not entry:
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                if not head_only:
                    self.wfile.write(b"Not found\n")
                return

            file_path, content_type = entry
            data = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                self.wfile.write(data)

        def do_GET(self) -> None:
            self._serve(head_only=False)

        def do_HEAD(self) -> None:
            self._serve(head_only=True)

        def log_message(self, fmt: str, *args: object) -> None:
            pass

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the Lane Lab prototype on loopback.")
    parser.add_argument("--port", type=int, default=int(os.environ.get("LANE_LAB_PORT", "8991")))
    args = parser.parse_args()
    extra = {h.strip().lower() for h in os.environ.get("ZPKT_APP_HOSTS", "").split(",") if h.strip()}
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(extra))
    print(f"Lane Lab listening on http://127.0.0.1:{args.port}", flush=True)
    print(f"Tailnet proxy: tailscale serve --bg --https={args.port} http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
