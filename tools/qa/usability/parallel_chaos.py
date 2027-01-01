#!/usr/bin/env python3
"""Wave 4.3: Asymmetric `ask_all_tiers` Parallel Chaos Test Harness.

Pure Python 3.9+ stdlib (zero pytest, zero third-party deps).

Provides:
  - `AsymmetricMockOpenRouter`: local HTTP server simulating OpenRouter
    `/api/v1/chat/completions` SSE/JSON responses with per-model scripted latency,
    valid edit JSONL, HTTP 500/429 errors, slow streaming, or interruptible 8s hangs.
  - `AsymmetricMockLfm3`: local HTTP server simulating always-on `llama-server`
    (`/health`, `/props`, `/v1/chat/completions`, `/completion`) answering in ~40ms
    with valid edit JSON (or scripted failures/hangs).
  - 7 strict end-to-end invariant scenarios against a real `zpkt pages` instance
    (via HTTP + optional Chromium CDP verification):
      1. fanout_all_enabled_tiers
      2. zero_double_pass_on
      3. selective_stop_mid_flight
      4. reload_reconnect_mid_stream
      5. idempotent_retry_under_fanout
      6. local_commands_never_fanout
      7. byte_exact_pick_and_undo
  - Outputs `parallel_chaos_report.json` and `parallel_chaos_report.md`.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
CONTAINER_DIR = USABILITY_DIR.parent / "container"
for _p in (str(USABILITY_DIR), str(CONTAINER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


# ---- Scripted Asymmetric Mock Servers ------------------------------------------------------------


@dataclass
class ModelScript:
    """Scripted response behavior for one mock model or request."""

    latency_s: float = 0.25
    mode: str = "valid"  # "valid" | "http_500" | "http_429" | "hang" | "slow_stream" | "malformed" | "empty"
    edits_jsonl: str | None = None
    status_code: int = 200
    hang_s: float = 8.0
    error_message: str = "mock scripted upstream error"


def default_openrouter_edits(model: str, user_text: str) -> str:
    """Return valid newline-delimited JSON edits tailored to model and prompt."""
    low = user_text.lower()
    m_low = model.lower()
    if "bass" in low and ("punch" in low or "boost" in low or "up" in low):
        delta = 2.0 if "deepseek" in m_low else (2.5 if "claude" in m_low else 1.5)
        return "\n".join(
            [
                json.dumps({"do": "level", "track": "Bass", "by": delta}),
                json.dumps({"do": "eq", "track": "Bass", "band": "ls", "hz": 120, "db": 2.0}),
            ]
        )
    if "hat" in low:
        return json.dumps({"do": "level", "track": "Hats", "by": -2.0})
    if "kick" in low:
        return json.dumps({"do": "level", "track": "Kick", "by": 1.5})
    return json.dumps({"do": "level", "track": "Bass", "by": 1.5})


def default_lfm3_content(user_text: str) -> str:
    """Return valid `say_several` JSON content for llama-server /v1/chat/completions."""
    low = user_text.lower()
    if "hat" in low:
        payload = {"edits": [{"do": "level", "track": "Hats", "by": -2.0}], "open": []}
    elif "kick" in low:
        payload = {"edits": [{"do": "level", "track": "Kick", "by": 1.5}], "open": []}
    else:
        payload = {"edits": [{"do": "level", "track": "Bass", "by": 2.0}], "open": []}
    return json.dumps(payload)


class AsymmetricMockOpenRouter:
    """Local OpenRouter stand-in with per-model scripted latency, valid edits, 500s, and 8s hangs."""

    def __init__(self, port: int = 0) -> None:
        self._requested_port = port
        self.port = port
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._default_script = ModelScript(latency_s=0.35, mode="valid")
        self._model_scripts: dict[str, ModelScript] = {}
        self._model_sequences: dict[str, list[ModelScript]] = {}
        self.requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def set_default(self, script: ModelScript) -> None:
        with self._lock:
            self._default_script = script

    def set_script(self, model_substring: str, script: ModelScript) -> None:
        with self._lock:
            self._model_scripts[model_substring.lower()] = script

    def set_sequence(self, model_substring: str, scripts: list[ModelScript]) -> None:
        with self._lock:
            self._model_sequences[model_substring.lower()] = list(scripts)

    def clear_scripts(self) -> None:
        with self._lock:
            self._model_scripts.clear()
            self._model_sequences.clear()
            self._default_script = ModelScript(latency_s=0.35, mode="valid")

    def clear_requests(self) -> None:
        with self._lock:
            self.requests.clear()

    def snapshot_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.requests]

    def _resolve_script(self, model: str) -> ModelScript:
        m_low = model.lower()
        with self._lock:
            for key, seq in self._model_sequences.items():
                if key in m_low and seq:
                    return seq.pop(0)
            for key, script in self._model_scripts.items():
                if key in m_low:
                    return script
            return self._default_script

    def _sleep_interruptible(self, seconds: float) -> bool:
        """Sleep up to `seconds`, returning True if interrupted by shutdown."""
        deadline = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < deadline:
            if self._stop_event.is_set():
                return True
            remaining = deadline - time.monotonic()
            time.sleep(min(0.05, max(0.0, remaining)))
        return self._stop_event.is_set()

    def start(self) -> int:
        parent = self
        self._stop_event.clear()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                data = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                with contextlib.suppress(OSError):
                    self.wfile.write(data)
                self.close_connection = True

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    req = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    req = {}
                model = str(req.get("model") or "")
                stream = bool(req.get("stream", True))
                provider = req.get("provider") or {}
                hosts = provider.get("only") or []
                host = str(hosts[0]) if hosts else ""
                messages = req.get("messages") or []
                user_text = ""
                for msg in reversed(messages):
                    if msg.get("role") == "user":
                        content = msg.get("content", "")
                        user_text = content if isinstance(content, str) else json.dumps(content)
                        break

                script = parent._resolve_script(model)
                record: dict[str, Any] = {
                    "t": time.time(),
                    "path": self.path,
                    "model": model,
                    "host": host,
                    "user": user_text[:160],
                    "mode": script.mode,
                    "latency_s": script.latency_s,
                    "status_code": script.status_code,
                    "aborted": False,
                }
                with parent._lock:
                    parent.requests.append(record)

                if script.mode == "http_500":
                    parent._sleep_interruptible(min(script.latency_s, 0.25))
                    code = script.status_code if script.status_code >= 400 else 500
                    record["status_code"] = code
                    self._send_json(code, {"error": {"message": script.error_message}})
                    return

                if script.mode == "http_429":
                    parent._sleep_interruptible(min(script.latency_s, 0.25))
                    record["status_code"] = 429
                    self._send_json(429, {"error": {"message": "mock rate limited"}})
                    return

                if script.mode == "hang":
                    # Drip SSE keep-alive comments while waiting so client disconnect is detected
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    deadline = time.monotonic() + max(0.1, script.hang_s)
                    while time.monotonic() < deadline and not parent._stop_event.is_set():
                        try:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                        except OSError:
                            record["aborted"] = True
                            self.close_connection = True
                            return
                        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
                    reply = script.edits_jsonl or default_openrouter_edits(model, user_text)
                    frame = {
                        "choices": [{"delta": {"content": reply}, "finish_reason": "stop"}],
                        "usage": {"cost": 0.0},
                    }
                    with contextlib.suppress(OSError):
                        self.wfile.write(f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n".encode())
                        self.wfile.flush()
                    self.close_connection = True
                    return

                if script.mode == "malformed":
                    reply = "not json\n{{{broken"
                elif script.mode == "empty":
                    reply = ""
                else:
                    reply = (
                        script.edits_jsonl
                        if script.edits_jsonl is not None
                        else default_openrouter_edits(model, user_text)
                    )

                if script.mode == "slow_stream" and stream:
                    chunk_sz = max(1, len(reply) // 4)
                    chunks = [reply[i : i + chunk_sz] for i in range(0, len(reply), chunk_sz)] or [""]
                    frames = [
                        {"choices": [{"delta": {"content": ch}, "finish_reason": None}]} for ch in chunks[:-1]
                    ] + [
                        {
                            "choices": [{"delta": {"content": chunks[-1]}, "finish_reason": "stop"}],
                            "usage": {"cost": 0.0},
                        }
                    ]
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    step_s = max(0.01, script.latency_s / max(1, len(frames)))
                    for frame in frames:
                        if parent._sleep_interruptible(step_s):
                            record["aborted"] = True
                            self.close_connection = True
                            return
                        try:
                            self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode())
                            self.wfile.flush()
                        except OSError:
                            record["aborted"] = True
                            self.close_connection = True
                            return
                    with contextlib.suppress(OSError):
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    self.close_connection = True
                    return

                if parent._sleep_interruptible(script.latency_s):
                    record["aborted"] = True
                    self.close_connection = True
                    return

                if not stream:
                    self._send_json(
                        200,
                        {
                            "choices": [{"message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}],
                            "usage": {"cost": 0.0},
                        },
                    )
                    return

                mid = max(1, len(reply) // 2)
                frames = [
                    {"choices": [{"delta": {"content": reply[:mid]}, "finish_reason": None}]},
                    {
                        "choices": [{"delta": {"content": reply[mid:]}, "finish_reason": "stop"}],
                        "usage": {"cost": 0.0},
                    },
                ]
                sse = "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
                data = sse.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                with contextlib.suppress(OSError):
                    self.wfile.write(data)
                self.close_connection = True

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", self._requested_port), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        self._stop_event.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


class AsymmetricMockLfm3:
    """Local llama-server mock for always-on LFM3 finishing in ~40ms with valid edit JSON."""

    def __init__(self, port: int = 0, latency_s: float = 0.04) -> None:
        self._requested_port = port
        self.port = port
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self.latency_s: float = latency_s
        self.mode: str = "valid"  # "valid" | "http_500" | "hang" | "malformed"
        self.hang_s: float = 8.0
        self.custom_content: str | None = None
        self.model_path: str = "/mock/lfm3-40ms-mock.gguf"
        self.requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def set_behavior(
        self,
        *,
        latency_s: float = 0.04,
        mode: str = "valid",
        hang_s: float = 8.0,
        custom_content: str | None = None,
    ) -> None:
        with self._lock:
            self.latency_s = latency_s
            self.mode = mode
            self.hang_s = hang_s
            self.custom_content = custom_content

    def clear_requests(self) -> None:
        with self._lock:
            self.requests.clear()

    def snapshot_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.requests]

    def _sleep_interruptible(self, seconds: float) -> bool:
        deadline = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < deadline:
            if self._stop_event.is_set():
                return True
            time.sleep(min(0.02, max(0.0, deadline - time.monotonic())))
        return self._stop_event.is_set()

    def start(self) -> int:
        parent = self
        self._stop_event.clear()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                data = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                with contextlib.suppress(OSError):
                    self.wfile.write(data)
                self.close_connection = True

            def do_GET(self) -> None:
                if self.path.startswith("/health"):
                    self._send_json(200, {"status": "ok"})
                    return
                if self.path.startswith("/props"):
                    self._send_json(200, {"model_path": parent.model_path})
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    req = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    req = {}

                user_text = ""
                if isinstance(req.get("messages"), list):
                    for msg in reversed(req["messages"]):
                        if msg.get("role") == "user":
                            c = msg.get("content", "")
                            user_text = c if isinstance(c, str) else json.dumps(c)
                            break
                elif isinstance(req.get("prompt"), str):
                    user_text = req["prompt"]

                with parent._lock:
                    mode = parent.mode
                    latency_s = parent.latency_s
                    hang_s = parent.hang_s
                    custom_content = parent.custom_content
                    record = {
                        "t": time.time(),
                        "path": self.path,
                        "mode": mode,
                        "latency_s": latency_s,
                        "user": user_text[:160],
                    }
                    parent.requests.append(record)

                if mode == "http_500":
                    parent._sleep_interruptible(min(latency_s, 0.1))
                    self._send_json(500, {"error": {"message": "mock lfm3 internal error"}})
                    return

                if mode == "hang":
                    if parent._sleep_interruptible(hang_s):
                        self.close_connection = True
                        return

                else:
                    if parent._sleep_interruptible(latency_s):
                        self.close_connection = True
                        return

                if mode == "malformed":
                    content = "{broken json"
                else:
                    content = custom_content if custom_content is not None else default_lfm3_content(user_text)

                if self.path.startswith("/completion"):
                    self._send_json(200, {"content": content})
                    return

                self._send_json(
                    200,
                    {
                        "id": "mock-lfm3",
                        "object": "chat.completion",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
                    },
                )

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", self._requested_port), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        self._stop_event.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


# ---- HTTP Client for /daw/chat -------------------------------------------------------------------


class ChatPageClient:
    """Pure-stdlib HTTP client for `/daw/chat` honoring `zpkt_page` cookie + `Origin` rules."""

    def __init__(self, base_url: str, timeout: float = 25.0) -> None:
        parsed = urllib.parse.urlparse(base_url)
        self.origin = f"{parsed.scheme}://{parsed.netloc}"
        self.chat_base = self.origin + "/daw/chat"
        self.timeout = timeout
        self.cookie: str = ""

    def ensure_cookie(self) -> str:
        if self.cookie:
            return self.cookie
        req = urllib.request.Request(self.chat_base, method="GET", headers={"Accept": "text/html"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            set_cookies = resp.headers.get_all("Set-Cookie") or []
            for header in set_cookies:
                pair = header.split(";", 1)[0].strip()
                if pair.startswith("zpkt_page="):
                    self.cookie = pair
                    break
        return self.cookie

    def _headers(self, is_post: bool) -> dict[str, str]:
        self.ensure_cookie()
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        if is_post:
            headers["Content-Type"] = "application/json"
            headers["Origin"] = self.origin
        return headers

    def get_json(self, sub_path: str, query: dict[str, Any] | None = None) -> dict[str, Any]:
        url = self.chat_base + sub_path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        req = urllib.request.Request(url, method="GET", headers=self._headers(is_post=False))
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def post_json(self, sub_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = self.chat_base + sub_path
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST", headers=self._headers(is_post=True))
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def songs(self) -> dict[str, Any]:
        return self.get_json("/songs.json")

    def open_song(self, song: str) -> dict[str, Any]:
        return self.post_json("/open", {"song": song})

    def get_options(self) -> dict[str, Any]:
        return self.get_json("/options")

    def set_options(
        self,
        *,
        cascade_smart_slow: bool | None = None,
        ask_all_tiers: bool | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if cascade_smart_slow is not None:
            body["cascade_smart_slow"] = cascade_smart_slow
        if ask_all_tiers is not None:
            body["ask_all_tiers"] = ask_all_tiers
        return self.post_json("/options", body)

    def send(
        self,
        *,
        song: str,
        text: str,
        to: str = "lfm3",
        key: str = "",
        of: int | None = None,
        here: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "song": song,
            "to": to,
            "key": key or f"chaos-{int(time.time() * 1000)}",
            "here": here or {},
        }
        if of is not None:
            body["of"] = of
        else:
            body["text"] = text
        return self.post_json("/send", body)

    def stop(self, *, song: str, turn_id: int, to: str) -> dict[str, Any]:
        return self.post_json("/stop", {"song": song, "id": turn_id, "to": to})

    def keep(
        self,
        *,
        song: str,
        turn_id: int,
        name: str,
        heard: list[str] | None = None,
        base: str = "",
        key: str = "",
    ) -> dict[str, Any]:
        return self.post_json(
            "/keep",
            {
                "song": song,
                "id": turn_id,
                "name": name,
                "heard": heard or [],
                "base": base,
                "key": key or f"keep-{int(time.time() * 1000)}",
            },
        )

    def wait_job_done(self, job_id: int, timeout_s: float = 25.0) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        cursor = 0
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            res = self.get_json("/news", {"job": job_id, "from": cursor})
            batch = list(res.get("news") or [])
            events.extend(batch)
            cursor = int(res.get("at", cursor + len(batch)))
            if res.get("done"):
                return events
            time.sleep(0.05)
        raise TimeoutError(f"Job {job_id} did not finish within {timeout_s:.1f}s")


# ---- Pure Invariant Assertion Helpers ------------------------------------------------------------


@dataclass
class InvariantResult:
    """Outcome of one parallel chaos invariant scenario."""

    name: str
    passed: bool
    duration_ms: float
    details: dict[str, Any] = field(default_factory=dict)
    failure_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def assert_fanout_all_enabled_tiers(
    send_resp: dict[str, Any],
    expected_tiers: list[str],
    project_bytes_before: bytes,
    project_bytes_mid: bytes,
) -> tuple[bool, str, dict[str, Any]]:
    """Invariant 1: all enabled tiers start on ONE turn id, and fast tier doesn't auto-apply mid-flight."""
    turn_id = send_resp.get("id")
    jobs = list(send_resp.get("jobs") or [])
    returned_tiers = [str(j.get("to") or "") for j in jobs]
    missing = [t for t in expected_tiers if t not in returned_tiers]
    duplicates = len(returned_tiers) != len(set(returned_tiers))
    premature_mutation = project_bytes_before != project_bytes_mid
    details = {
        "turn_id": turn_id,
        "expected_tiers": expected_tiers,
        "returned_tiers": returned_tiers,
        "job_count": len(jobs),
        "premature_project_mutation": premature_mutation,
    }
    if not turn_id:
        return False, "POST /daw/chat/send returned missing/zero turn id", details
    if missing:
        return False, f"Missing enabled tiers in fanout response: {missing} (got {returned_tiers})", details
    if duplicates:
        return False, f"Duplicate tier entries in fanout response: {returned_tiers}", details
    if premature_mutation:
        return False, "Fast tier prematurely mutated project.json while slower siblings were still thinking", details
    return True, "", details


def assert_zero_double_pass_on(
    take: dict[str, Any],
    initial_tiers: list[str],
) -> tuple[bool, str, dict[str, Any]]:
    """Invariant 2: failing tier during ask_all_tiers never spawns a duplicate pass-on for an existing tier."""
    replies = list(take.get("replies") or [])
    by_list = [str(r.get("by") or "") for r in replies if r.get("by")]
    counts: dict[str, int] = {}
    for who in by_list:
        counts[who] = counts.get(who, 0) + 1
    dup_tiers = {who: cnt for who, cnt in counts.items() if cnt > 1}
    passed_targets = [str(r.get("passed") or "") for r in replies if r.get("passed")]
    invalid_pass_ons = [t for t in passed_targets if t in set(initial_tiers)]
    details = {
        "reply_counts": counts,
        "passed_targets": passed_targets,
        "initial_tiers": initial_tiers,
    }
    if dup_tiers:
        return False, f"Duplicate replies spawned for tiers: {dup_tiers}", details
    if invalid_pass_ons:
        return False, f"Redundant pass-on spawned for already-active tiers: {invalid_pass_ons}", details
    return True, "", details


def assert_selective_stop_mid_flight(
    take: dict[str, Any],
    stopped_tier: str,
    healthy_tier: str,
) -> tuple[bool, str, dict[str, Any]]:
    """Invariant 3: stopping one hanging tier transitions it to `stopped` while healthy sibling delivers."""
    replies = {str(r.get("by") or ""): r for r in (take.get("replies") or []) if r.get("by")}
    stopped_rep = replies.get(stopped_tier)
    healthy_rep = replies.get(healthy_tier)
    details = {
        "stopped_tier": stopped_tier,
        "stopped_state": (stopped_rep or {}).get("state"),
        "healthy_tier": healthy_tier,
        "healthy_state": (healthy_rep or {}).get("state"),
        "healthy_made_count": len((healthy_rep or {}).get("made") or []),
    }
    if stopped_rep is None:
        return False, f"Stopped tier {stopped_tier!r} missing from replies", details
    if str(stopped_rep.get("state") or "") != "stopped":
        return False, f"Expected {stopped_tier!r} state='stopped', got {stopped_rep.get('state')!r}", details
    if healthy_rep is None:
        return False, f"Healthy sibling {healthy_tier!r} missing from replies", details
    if str(healthy_rep.get("state") or "") in ("stopped", "failed", "thinking"):
        return (
            False,
            f"Healthy sibling {healthy_tier!r} did not complete cleanly (state={healthy_rep.get('state')!r})",
            details,
        )
    return True, "", details


def assert_reload_reconnect_mid_stream(
    open_resp: dict[str, Any],
    expected_turn_id: int,
    expected_tiers: list[str],
    cdp_errors: list[dict[str, Any]] | None = None,
    cdp_exceptions: list[dict[str, Any]] | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Invariant 4: reload/open mid-stream returns all active jobs on the same turn id with 0 JS/console errors."""
    jobs = list(open_resp.get("jobs") or [])
    matching = [j for j in jobs if int(j.get("id") or 0) == int(expected_turn_id)]
    active_tiers = [str(j.get("to") or "") for j in matching]
    missing = [t for t in expected_tiers if t not in active_tiers]
    errs = list(cdp_errors or [])
    excs = list(cdp_exceptions or [])
    details = {
        "expected_turn_id": expected_turn_id,
        "active_tiers": active_tiers,
        "expected_tiers": expected_tiers,
        "cdp_console_errors": len(errs),
        "cdp_exceptions": len(excs),
    }
    if missing:
        return False, f"/daw/chat/open missed active mid-stream jobs for tiers: {missing} (got {active_tiers})", details
    if errs:
        return False, f"Non-zero console errors during mid-stream reload: {errs[:3]}", details
    if excs:
        return False, f"Non-zero JS exceptions during mid-stream reload: {excs[:3]}", details
    return True, "", details


def assert_idempotent_retry_under_fanout(
    first_resp: dict[str, Any],
    second_resp: dict[str, Any],
) -> tuple[bool, str, dict[str, Any]]:
    """Invariant 5: retrying POST /daw/chat/send with identical key returns identical turn id and jobs array."""
    id1, id2 = first_resp.get("id"), second_resp.get("id")
    jobs1 = list(first_resp.get("jobs") or [])
    jobs2 = list(second_resp.get("jobs") or [])
    details = {"first_id": id1, "second_id": id2, "first_jobs": jobs1, "second_jobs": jobs2}
    if id1 != id2:
        return False, f"Idempotent retry created different turn id: {id1} != {id2}", details
    if jobs1 != jobs2:
        return False, f"Idempotent retry returned different jobs array: {jobs1} != {jobs2}", details
    return True, "", details


def assert_local_commands_never_fanout(
    command_responses: dict[str, dict[str, Any]],
) -> tuple[bool, str, dict[str, Any]]:
    """Invariant 6: local commands must always spawn len(jobs) == 1 even when ask_all_tiers=true."""
    counts = {cmd: len(list(resp.get("jobs") or [])) for cmd, resp in command_responses.items()}
    offenders = {cmd: cnt for cmd, cnt in counts.items() if cnt != 1}
    details = {"job_counts": counts}
    if offenders:
        return False, f"Local commands fanned out instead of len(jobs)==1: {offenders}", details
    return True, "", details


def assert_byte_exact_pick_and_undo(
    original_bytes: bytes,
    after_pick_bytes: bytes,
    after_undo_bytes: bytes,
) -> tuple[bool, str, dict[str, Any]]:
    """Invariant 7: picking a take mutates project.json; picking 'now' restores byte-exact original bytes."""
    details = {
        "original_len": len(original_bytes),
        "after_pick_len": len(after_pick_bytes),
        "after_undo_len": len(after_undo_bytes),
        "mutated_on_pick": original_bytes != after_pick_bytes,
        "byte_exact_restore": original_bytes == after_undo_bytes,
    }
    if original_bytes == after_pick_bytes:
        return False, "Picking generated take did not change project.json bytes", details
    if original_bytes != after_undo_bytes:
        return False, "Picking 'now' failed byte-exact restore of original project.json", details
    return True, "", details


# ---- End-to-End Scenario Runners -----------------------------------------------------------------


def _find_take_by_id(open_resp: dict[str, Any], turn_id: int) -> dict[str, Any] | None:
    for take in open_resp.get("takes") or []:
        if int(take.get("id") or 0) == int(turn_id):
            return dict(take)
    return None


def _enabled_tier_keys(open_resp: dict[str, Any], include_smart: bool) -> list[str]:
    out: list[str] = []
    for m in open_resp.get("models") or []:
        key = str(m.get("key") or "")
        why = str(m.get("why") or "")
        if why or key == "gemini":
            continue
        if key == "smart" and not include_smart:
            continue
        out.append(key)
    return out


def run_parallel_chaos_suite(
    *,
    base_url: str,
    song: str,
    project_json: Path,
    out_dir: Path,
    cdp_port: int | None = None,
    mock_openrouter: AsymmetricMockOpenRouter | None = None,
    mock_lfm3: AsymmetricMockLfm3 | None = None,
    scenarios: list[str] | None = None,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Run all 7 parallel chaos invariant scenarios against a live `zpkt pages` instance."""
    client = ChatPageClient(base_url, timeout=timeout_s)
    orig_opts = client.get_options()
    all_names = [
        "fanout_all_enabled_tiers",
        "zero_double_pass_on",
        "selective_stop_mid_flight",
        "reload_reconnect_mid_stream",
        "idempotent_retry_under_fanout",
        "local_commands_never_fanout",
        "byte_exact_pick_and_undo",
    ]
    selected = set(scenarios) if scenarios else set(all_names)
    results: list[InvariantResult] = []

    try:
        client.set_options(cascade_smart_slow=True, ask_all_tiers=True)
        opened = client.open_song(song)
        enabled_tiers = _enabled_tier_keys(opened, include_smart=True)
        primary_to = enabled_tiers[0] if enabled_tiers else "deepseek"

        # 1. fanout_all_enabled_tiers
        if "fanout_all_enabled_tiers" in selected:
            t0 = time.monotonic()
            try:
                if mock_lfm3:
                    mock_lfm3.set_behavior(latency_s=0.04, mode="valid")
                if mock_openrouter:
                    mock_openrouter.clear_scripts()
                    mock_openrouter.set_default(ModelScript(latency_s=0.9, mode="valid"))
                before_bytes = project_json.read_bytes()
                resp = client.send(
                    song=song, text="make the bass punchier", to=primary_to, key=f"c1-{int(time.time() * 1000)}"
                )
                time.sleep(0.20)  # LFM3 (40ms) finishes, slower siblings still thinking
                mid_bytes = project_json.read_bytes()
                ok, reason, details = assert_fanout_all_enabled_tiers(resp, enabled_tiers, before_bytes, mid_bytes)
                for j in resp.get("jobs") or []:
                    with contextlib.suppress(Exception):
                        client.wait_job_done(int(j["job"]), timeout_s=timeout_s)
            except Exception as exc:
                ok, reason, details = False, f"Exception: {exc}", {}
            results.append(
                InvariantResult(
                    "fanout_all_enabled_tiers", ok, round((time.monotonic() - t0) * 1000, 1), details, reason
                )
            )

        # 2. zero_double_pass_on
        if "zero_double_pass_on" in selected:
            t0 = time.monotonic()
            try:
                if mock_lfm3:
                    mock_lfm3.set_behavior(latency_s=0.04, mode="http_500")
                if mock_openrouter:
                    mock_openrouter.clear_scripts()
                    mock_openrouter.set_script("deepseek", ModelScript(latency_s=0.1, mode="http_500"))
                resp = client.send(
                    song=song, text="make the bass punchier", to=primary_to, key=f"c2-{int(time.time() * 1000)}"
                )
                for j in resp.get("jobs") or []:
                    with contextlib.suppress(Exception):
                        client.wait_job_done(int(j["job"]), timeout_s=timeout_s)
                take = _find_take_by_id(client.open_song(song), int(resp["id"])) or {}
                ok, reason, details = assert_zero_double_pass_on(take, enabled_tiers)
            except Exception as exc:
                ok, reason, details = False, f"Exception: {exc}", {}
            results.append(
                InvariantResult("zero_double_pass_on", ok, round((time.monotonic() - t0) * 1000, 1), details, reason)
            )

        # 3. selective_stop_mid_flight
        if "selective_stop_mid_flight" in selected:
            t0 = time.monotonic()
            try:
                if mock_lfm3:
                    mock_lfm3.set_behavior(latency_s=0.4, mode="valid")
                if mock_openrouter:
                    mock_openrouter.clear_scripts()
                    mock_openrouter.set_script("deepseek", ModelScript(mode="hang", hang_s=8.0))
                resp = client.send(
                    song=song, text="raise Bass by 2 dB", to=primary_to, key=f"c3-{int(time.time() * 1000)}"
                )
                turn_id = int(resp["id"])
                time.sleep(0.15)
                stopped_tier = "deepseek" if "deepseek" in enabled_tiers else enabled_tiers[-1]
                healthy_tier = "lfm3" if "lfm3" in enabled_tiers and stopped_tier != "lfm3" else enabled_tiers[0]
                client.stop(song=song, turn_id=turn_id, to=stopped_tier)
                for j in resp.get("jobs") or []:
                    with contextlib.suppress(Exception):
                        client.wait_job_done(int(j["job"]), timeout_s=timeout_s)
                take = _find_take_by_id(client.open_song(song), turn_id) or {}
                ok, reason, details = assert_selective_stop_mid_flight(take, stopped_tier, healthy_tier)
            except Exception as exc:
                ok, reason, details = False, f"Exception: {exc}", {}
            results.append(
                InvariantResult(
                    "selective_stop_mid_flight", ok, round((time.monotonic() - t0) * 1000, 1), details, reason
                )
            )

        # 4. reload_reconnect_mid_stream
        if "reload_reconnect_mid_stream" in selected:
            t0 = time.monotonic()
            cdp_errors: list[dict[str, Any]] = []
            cdp_exceptions: list[dict[str, Any]] = []
            try:
                if mock_lfm3:
                    mock_lfm3.set_behavior(latency_s=1.0, mode="valid")
                if mock_openrouter:
                    mock_openrouter.clear_scripts()
                    mock_openrouter.set_default(ModelScript(latency_s=1.2, mode="slow_stream"))
                cdp = None
                if cdp_port is not None:
                    from cdp import CDPClient

                    cdp = CDPClient(port=cdp_port, timeout=15.0)
                    cdp.navigate(client.chat_base)
                    time.sleep(0.8)
                resp = client.send(
                    song=song, text="make the bass punchier", to=primary_to, key=f"c4-{int(time.time() * 1000)}"
                )
                turn_id = int(resp["id"])
                time.sleep(0.2)
                if cdp is not None:
                    cdp.reload()
                    time.sleep(0.6)
                    cdp_errors = list(cdp.console_errors)
                    cdp_exceptions = list(cdp.exceptions)
                    cdp.close()
                open_mid = client.open_song(song)
                ok, reason, details = assert_reload_reconnect_mid_stream(
                    open_mid, turn_id, enabled_tiers, cdp_errors, cdp_exceptions
                )
                for j in resp.get("jobs") or []:
                    with contextlib.suppress(Exception):
                        client.wait_job_done(int(j["job"]), timeout_s=timeout_s)
            except Exception as exc:
                ok, reason, details = False, f"Exception: {exc}", {}
            results.append(
                InvariantResult(
                    "reload_reconnect_mid_stream", ok, round((time.monotonic() - t0) * 1000, 1), details, reason
                )
            )

        # 5. idempotent_retry_under_fanout
        if "idempotent_retry_under_fanout" in selected:
            t0 = time.monotonic()
            try:
                if mock_lfm3:
                    mock_lfm3.set_behavior(latency_s=0.1, mode="valid")
                if mock_openrouter:
                    mock_openrouter.clear_scripts()
                    mock_openrouter.set_default(ModelScript(latency_s=0.4, mode="valid"))
                idem_key = f"c5-idem-{int(time.time() * 1000)}"
                r1 = client.send(song=song, text="make the bass punchier", to=primary_to, key=idem_key)
                r2 = client.send(song=song, text="make the bass punchier", to=primary_to, key=idem_key)
                ok, reason, details = assert_idempotent_retry_under_fanout(r1, r2)
                for j in r1.get("jobs") or []:
                    with contextlib.suppress(Exception):
                        client.wait_job_done(int(j["job"]), timeout_s=timeout_s)
            except Exception as exc:
                ok, reason, details = False, f"Exception: {exc}", {}
            results.append(
                InvariantResult(
                    "idempotent_retry_under_fanout", ok, round((time.monotonic() - t0) * 1000, 1), details, reason
                )
            )

        # 6. local_commands_never_fanout
        if "local_commands_never_fanout" in selected:
            t0 = time.monotonic()
            try:
                local_cmds = ["show aliases", "cut bars 5 to 8", "solo Bass"]
                cmd_resps: dict[str, dict[str, Any]] = {}
                for idx, cmd in enumerate(local_cmds):
                    r = client.send(song=song, text=cmd, to=primary_to, key=f"c6-{idx}-{int(time.time() * 1000)}")
                    cmd_resps[cmd] = r
                    for j in r.get("jobs") or []:
                        with contextlib.suppress(Exception):
                            client.wait_job_done(int(j["job"]), timeout_s=timeout_s)
                ok, reason, details = assert_local_commands_never_fanout(cmd_resps)
            except Exception as exc:
                ok, reason, details = False, f"Exception: {exc}", {}
            results.append(
                InvariantResult(
                    "local_commands_never_fanout", ok, round((time.monotonic() - t0) * 1000, 1), details, reason
                )
            )

        # 7. byte_exact_pick_and_undo
        if "byte_exact_pick_and_undo" in selected:
            t0 = time.monotonic()
            try:
                if mock_lfm3:
                    mock_lfm3.set_behavior(latency_s=0.04, mode="valid")
                if mock_openrouter:
                    mock_openrouter.clear_scripts()
                    mock_openrouter.set_default(ModelScript(latency_s=0.25, mode="valid"))
                orig_bytes = project_json.read_bytes()
                resp = client.send(
                    song=song, text="raise Bass by 2 dB", to=primary_to, key=f"c7-{int(time.time() * 1000)}"
                )
                turn_id = int(resp["id"])
                for j in resp.get("jobs") or []:
                    with contextlib.suppress(Exception):
                        client.wait_job_done(int(j["job"]), timeout_s=timeout_s)
                take = _find_take_by_id(client.open_song(song), turn_id) or {}
                keys = [str(k.get("key") or "") for k in (take.get("keys") or [])]
                pick_key = next((k for k in keys if k and k not in ("before", "now")), "after")
                keep1 = client.keep(song=song, turn_id=turn_id, name=pick_key, base=str(take.get("base") or ""))
                client.wait_job_done(int(keep1["job"]), timeout_s=timeout_s)
                after_pick_bytes = project_json.read_bytes()
                undo_key = "now" if "now" in keys else "before"
                keep2 = client.keep(song=song, turn_id=turn_id, name=undo_key, base=str(take.get("base") or ""))
                client.wait_job_done(int(keep2["job"]), timeout_s=timeout_s)
                after_undo_bytes = project_json.read_bytes()
                ok, reason, details = assert_byte_exact_pick_and_undo(orig_bytes, after_pick_bytes, after_undo_bytes)
            except Exception as exc:
                ok, reason, details = False, f"Exception: {exc}", {}
            results.append(
                InvariantResult(
                    "byte_exact_pick_and_undo", ok, round((time.monotonic() - t0) * 1000, 1), details, reason
                )
            )
    finally:
        with contextlib.suppress(Exception):
            client.set_options(
                cascade_smart_slow=bool(orig_opts.get("cascade_smart_slow", False)),
                ask_all_tiers=bool(orig_opts.get("ask_all_tiers", False)),
            )

    report = build_parallel_chaos_report(base_url=base_url, song=song, results=results)
    write_parallel_chaos_reports(report, out_dir)
    return report


def build_parallel_chaos_report(
    *,
    base_url: str,
    song: str,
    results: list[InvariantResult],
) -> dict[str, Any]:
    passed = sum(1 for r in results if r.passed)
    failed = len(results) - passed
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_url": base_url,
        "song": song,
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "all_passed": failed == 0 and len(results) > 0,
        "invariants": [r.to_dict() for r in results],
    }


def render_parallel_chaos_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Parallel Chaos Harness Report (`ask_all_tiers` + `cascade_smart_slow`)",
        "",
        f"- **Target**: `{report['base_url']}` (song: `{report['song']}`)",
        f"- **Generated**: `{report['generated_at']}`",
        f"- **Summary**: **{report['passed']}/{report['total']}** passed (`all_passed={report['all_passed']}`)",
        "",
        "| Invariant | Status | Duration (ms) | Diagnostics |",
        "| --- | --- | ---: | --- |",
    ]
    for inv in report.get("invariants") or []:
        status = "PASS" if inv.get("passed") else "FAIL"
        diag = inv.get("failure_reason") or json.dumps(inv.get("details") or {})[:140]
        lines.append(f"| `{inv['name']}` | **{status}** | {inv['duration_ms']:.1f} | {diag} |")
    lines.append("")
    return "\n".join(lines)


def write_parallel_chaos_reports(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "parallel_chaos_report.json"
    md_path = out_dir / "parallel_chaos_report.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_parallel_chaos_markdown(report), encoding="utf-8")
    return json_path, md_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Asymmetric multi-tier parallel chaos harness for ask_all_tiers + cascade_smart_slow.",
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8787/daw/chat", help="Target /daw/chat URL")
    parser.add_argument("--song", required=True, help="Target song name in zpkt pages")
    parser.add_argument("--project-json", type=Path, required=True, help="Path to target song's project.json")
    parser.add_argument("--out-dir", type=Path, required=True, help="Directory for parallel_chaos_report.{json,md}")
    parser.add_argument("--cdp-port", type=int, default=None, help="Optional Chromium CDP port for reload test")
    parser.add_argument("--scenarios", default="", help="Optional comma-separated subset of invariant names")
    parser.add_argument("--timeout", type=float, default=30.0, help="Per-job timeout in seconds")
    args = parser.parse_args(argv)

    scenarios = [s.strip() for s in args.scenarios.split(",") if s.strip()] or None
    report = run_parallel_chaos_suite(
        base_url=args.base_url,
        song=args.song,
        project_json=args.project_json,
        out_dir=args.out_dir,
        cdp_port=args.cdp_port,
        scenarios=scenarios,
        timeout_s=args.timeout,
    )
    print(f"[parallel_chaos] passed={report['passed']}/{report['total']} all_passed={report['all_passed']}")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
