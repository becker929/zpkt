"""Fault-injecting HTTP reverse proxy between Chromium and `zpkt pages`.

Every injected fault sets `X-QA-Injected-Fault: 1` so the Hard-Fault Oracle can
tell injected faults apart from real server 5xx failures. Records exact
(canonical_route, outcome) counts for the Endpoint x Chaos-Mode coverage matrix.
"""

from __future__ import annotations

import http.client
import json
import random
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from coverage import normalize_route


class FaultProfile:
    def __init__(self, seed: int = 1) -> None:
        self._lock = threading.Lock()
        self.rng = random.Random(seed)
        self.latency_ms: tuple[int, int] = (0, 0)
        self.drop_rate: float = 0.0
        self.error_503_rate: float = 0.0
        self.target_prefix: str = "/daw/chat/"
        self.history: deque[dict[str, Any]] = deque(maxlen=500)
        self.route_outcomes: dict[str, int] = defaultdict(int)

    def configure(
        self,
        *,
        latency_ms: tuple[int, int] = (0, 0),
        drop_rate: float = 0.0,
        error_503_rate: float = 0.0,
        target_prefix: str = "/daw/chat/",
    ) -> None:
        with self._lock:
            self.latency_ms = latency_ms
            self.drop_rate = drop_rate
            self.error_503_rate = error_503_rate
            self.target_prefix = target_prefix

    def clear(self) -> None:
        self.configure()

    def decide(self, path: str) -> tuple[float, str]:
        with self._lock:
            if not path.startswith(self.target_prefix):
                return 0.0, ""
            lo, hi = self.latency_ms
            delay = self.rng.uniform(lo, hi) / 1000.0 if hi > 0 else 0.0
            roll = self.rng.random()
            if roll < self.drop_rate:
                return delay, "drop"
            if roll < self.drop_rate + self.error_503_rate:
                return delay, "503"
            return delay, "delay" if delay > 0 else ""

    def record(self, entry: dict[str, Any]) -> None:
        route = normalize_route(str(entry.get("path") or ""))
        fault = str(entry.get("fault") or "")
        status = int(entry.get("status") or 0)
        if fault == "drop":
            bucket = "injected_drop"
        elif fault == "503":
            bucket = "injected_503"
        elif fault == "upstream_error" or status == 502:
            bucket = "upstream_502"
        elif 400 <= status < 500:
            bucket = "client_4xx"
        elif 200 <= status < 300:
            bucket = "slow_delay" if fault == "delay" else "ok_2xx"
        else:
            bucket = f"status_{status}"
        with self._lock:
            self.history.append(entry)
            if route:
                self.route_outcomes[f"{route}|{bucket}"] += 1
                if bucket == "slow_delay":
                    # A delayed 200 also proves route reachability.
                    self.route_outcomes[f"{route}|ok_2xx"] += 1

    def snapshot_route_outcomes(self) -> dict[str, int]:
        with self._lock:
            return dict(self.route_outcomes)


class FaultProxy:
    def __init__(self, listen_port: int, upstream_port: int, seed: int = 1) -> None:
        self.listen_port = listen_port
        self.upstream_port = upstream_port
        self.faults = FaultProfile(seed=seed)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        upstream_port = self.upstream_port
        faults = self.faults

        class ProxyHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _forward(self) -> None:
                started = time.time()
                length = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(length) if length > 0 else b""
                delay, fault = faults.decide(self.path)
                if delay > 0:
                    time.sleep(delay)

                if fault == "drop":
                    faults.record(
                        {
                            "t": started,
                            "method": self.command,
                            "path": self.path,
                            "fault": "drop",
                            "delay_s": round(delay, 3),
                        }
                    )
                    self.close_connection = True
                    return

                if fault == "503":
                    payload = json.dumps({"error": "injected fault 503"}).encode("utf-8")
                    self.send_response(503, "Service Unavailable")
                    self.send_header("Content-Type", "application/json")
                    self.send_header("X-QA-Injected-Fault", "1")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    faults.record(
                        {
                            "t": started,
                            "method": self.command,
                            "path": self.path,
                            "status": 503,
                            "fault": "503",
                            "delay_s": round(delay, 3),
                        }
                    )
                    return

                conn = http.client.HTTPConnection("127.0.0.1", upstream_port, timeout=30)
                try:
                    fwd_headers = {}
                    for k, v in self.headers.items():
                        kl = k.lower()
                        if kl in ("host", "connection", "accept-encoding"):
                            continue
                        if kl in ("origin", "referer"):
                            v = v.replace(f"127.0.0.1:{self.server.server_port}", f"127.0.0.1:{upstream_port}")
                        fwd_headers[k] = v
                    conn.request(self.command, self.path, body=body, headers=fwd_headers)
                    resp = conn.getresponse()
                    data = resp.read()
                    self.send_response(resp.status, resp.reason)
                    for k, v in resp.getheaders():
                        if k.lower() in ("transfer-encoding", "connection", "content-length"):
                            continue
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    faults.record(
                        {
                            "t": started,
                            "method": self.command,
                            "path": self.path,
                            "status": resp.status,
                            "fault": fault,
                            "delay_s": round(delay, 3),
                            "elapsed_s": round(time.time() - started, 3),
                        }
                    )
                except Exception as exc:
                    payload = json.dumps({"error": f"upstream unavailable: {exc}"}).encode("utf-8")
                    self.send_response(502, "Bad Gateway")
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    faults.record(
                        {
                            "t": started,
                            "method": self.command,
                            "path": self.path,
                            "status": 502,
                            "fault": "upstream_error",
                            "error": str(exc),
                        }
                    )
                finally:
                    conn.close()

            def do_GET(self) -> None:
                self._forward()

            def do_POST(self) -> None:
                self._forward()

            def do_HEAD(self) -> None:
                self._forward()

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", self.listen_port), ProxyHandler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
