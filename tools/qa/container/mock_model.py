"""Local OpenRouter SSE stand-in for `ZPKT_CHAT_STAND_IN`.

Speaks the exact newline-delimited JSON edit format from `zpkt-chat/src/rules.txt`
at $0.00 cost, with hostile chaos modes (malformed JSONL, empty replies, HTTP 429,
HTTP 500, mid-stream SSE drop, unknown-track edits, slow streaming) and exact
per-mode coverage counters.
"""

from __future__ import annotations

import json
import random
import re
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def plan_reply(user_text: str, model_name: str, rng: random.Random) -> tuple[str, str]:
    """Return (reply_jsonl, mode_tag)."""
    low = user_text.lower()
    if "your way:" in low:
        if "effects" in low or "eq" in low:
            return json.dumps({"do": "eq", "track": "Bass", "band": "ls", "hz": 140, "db": 3.5}), "multi_reading"
        if "mutes, cuts" in low or "what plays" in low:
            return json.dumps({"do": "mute", "track": "Lead"}), "multi_reading"
        return (
            "\n".join(
                [
                    json.dumps({"do": "level", "track": "Kick", "by": 2.5}),
                    json.dumps({"do": "level", "track": "Bass", "by": -1.5}),
                ]
            ),
            "multi_reading",
        )
    if "bass" in low and ("down" in low or "quiet" in low or "softer" in low):
        return json.dumps({"do": "level", "track": "Bass", "by": -3}), "clean_single"
    if "bass" in low and ("up" in low or "loud" in low or "boost" in low):
        return json.dumps({"do": "level", "track": "Bass", "by": 2}), "clean_single"
    if "hat" in low and ("mute" in low or "off" in low):
        return json.dumps({"do": "mute", "track": "Hats"}), "clean_single"
    if "hat" in low and "unmute" in low:
        return json.dumps({"do": "unmute", "track": "Hats"}), "clean_single"
    if "chords" in low and ("pan" in low or "left" in low or "right" in low):
        side = "left" if "left" in low else "right"
        return json.dumps({"do": "pan", "track": "Chords", "side": side, "far": 35}), "clean_single"
    if "lead" in low and ("down" in low or "drop" in low or "quiet" in low):
        return json.dumps({"do": "level", "track": "Lead", "by": -4}), "clean_single"
    if "fade" in low:
        return json.dumps({"do": "fade_out", "track": "Chords", "bars": [5, 8]}), "clean_single"
    if "punch" in low or "groov" in low or "vibe" in low or "brighter" in low:
        return (
            "\n".join(
                [
                    json.dumps({"do": "reading", "says": "tighter kick and pocket"}),
                    json.dumps({"do": "level", "track": "Kick", "by": 2}),
                    json.dumps({"do": "level", "track": "Bass", "by": -1}),
                    json.dumps({"do": "reading", "says": "brighter hats and calmer lead"}),
                    json.dumps({"do": "level", "track": "Hats", "by": 2}),
                    json.dumps({"do": "level", "track": "Lead", "by": -2}),
                ]
            ),
            "multi_reading",
        )
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*db", low)
    delta = float(m.group(1)) if m else (-2 if "deepseek" in model_name.lower() else -3)
    return json.dumps({"do": "level", "track": "Hats", "by": delta}), "clean_single"


class MockModelServer:
    def __init__(self, port: int, seed: int = 1) -> None:
        self.port = port
        self.rng = random.Random(seed)
        self.delay_range: tuple[float, float] = (0.04, 0.2)
        self.error_rate: float = 0.0
        self.forced_mode: str = ""
        self.requests: list[dict[str, Any]] = []
        self.mode_counts: dict[str, int] = defaultdict(int)
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def set_behavior(
        self,
        delay_range: tuple[float, float] = (0.04, 0.2),
        error_rate: float = 0.0,
        forced_mode: str = "",
    ) -> None:
        with self._lock:
            self.delay_range = delay_range
            self.error_rate = error_rate
            self.forced_mode = forced_mode

    def snapshot_mode_counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self.mode_counts)

    def start(self) -> None:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send_json_err(self, code: int, msg: str) -> None:
                body = json.dumps({"error": {"message": msg}}).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    req = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    req = {}
                model = str(req.get("model", ""))
                messages = req.get("messages") or []
                user_text = ""
                for m in reversed(messages):
                    if m.get("role") == "user":
                        c = m.get("content", "")
                        user_text = c if isinstance(c, str) else json.dumps(c)
                        break

                with parent._lock:
                    lo, hi = parent.delay_range
                    err_rate = parent.error_rate
                    forced = parent.forced_mode
                    delay = parent.rng.uniform(lo, hi)
                    reply, base_mode = plan_reply(user_text, model, parent.rng)
                    mode = forced or ("http_500" if parent.rng.random() < err_rate else base_mode)
                    if mode == "slow_stream":
                        delay = max(delay, parent.rng.uniform(1.2, 2.2))
                    parent.mode_counts[mode] += 1
                    parent.requests.append(
                        {
                            "t": time.time(),
                            "model": model,
                            "user": user_text[:120],
                            "delay": round(delay, 3),
                            "mode": mode,
                        }
                    )

                if mode == "http_429":
                    time.sleep(min(delay, 0.2))
                    self._send_json_err(429, "mock upstream rate limited")
                    return
                if mode == "http_500":
                    time.sleep(min(delay, 0.2))
                    self._send_json_err(500, "mock upstream 500")
                    return

                if mode == "midstream_drop":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    partial = {"choices": [{"delta": {"content": '{"do": "level", "tra'}, "finish_reason": None}]}
                    self.wfile.write(f"data: {json.dumps(partial)}\n\n".encode())
                    self.wfile.flush()
                    time.sleep(0.08)
                    self.close_connection = True
                    return

                if mode == "malformed_jsonl":
                    reply = 'not valid json at all\n{"do": "level", "track": "Bass", "by": "loud"}\n{{{broken'
                elif mode == "empty_reply":
                    reply = ""
                elif mode == "unknown_track_edit":
                    reply = json.dumps({"do": "mute", "track": "Nonexistent Phantom Synth 9000"})

                if mode == "slow_stream":
                    # Drip chunks slowly so UI Stop / Song-Switch / SIGKILL races hit mid-stream!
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
                    for f in frames:
                        try:
                            self.wfile.write(f"data: {json.dumps(f)}\n\n".encode())
                            self.wfile.flush()
                        except OSError:
                            self.close_connection = True
                            return
                        time.sleep(delay / max(1, len(frames)))
                    try:
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    except OSError:
                        pass
                    self.close_connection = True
                    return

                time.sleep(delay)
                mid = max(1, len(reply) // 2)
                frames = [
                    {"choices": [{"delta": {"content": reply[:mid]}, "finish_reason": None}]},
                    {"choices": [{"delta": {"content": reply[mid:]}, "finish_reason": "stop"}], "usage": {"cost": 0.0}},
                ]
                sse = "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
                data = sse.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
