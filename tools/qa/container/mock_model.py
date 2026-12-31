"""Local OpenRouter SSE stand-in for `ZPKT_CHAT_STAND_IN`.

Speaks the exact newline-delimited JSON edit format from `zpkt-chat/src/rules.txt`
at $0.00 cost, with configurable latency and fault injection so containerized QA
exercises single edits, multi-reading A/B pools, slow streaming, and error recovery.
"""

from __future__ import annotations

import json
import random
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def plan_reply(user_text: str, model_name: str, rng: random.Random) -> str:
    low = user_text.lower()
    if "your way:" in low:
        if "effects" in low or "eq" in low:
            return json.dumps({"do": "eq", "track": "Bass", "band": "ls", "hz": 140, "db": 3.5})
        if "mutes, cuts" in low or "what plays" in low:
            return json.dumps({"do": "mute", "track": "Lead"})
        return "\n".join(
            [
                json.dumps({"do": "level", "track": "Kick", "by": 2.5}),
                json.dumps({"do": "level", "track": "Bass", "by": -1.5}),
            ]
        )
    if "bass" in low and ("down" in low or "quiet" in low or "softer" in low):
        return json.dumps({"do": "level", "track": "Bass", "by": -3})
    if "bass" in low and ("up" in low or "loud" in low or "boost" in low):
        return json.dumps({"do": "level", "track": "Bass", "by": 2})
    if "hat" in low and ("mute" in low or "off" in low):
        return json.dumps({"do": "mute", "track": "Hats"})
    if "hat" in low and "unmute" in low:
        return json.dumps({"do": "unmute", "track": "Hats"})
    if "chords" in low and ("pan" in low or "left" in low or "right" in low):
        side = "left" if "left" in low else "right"
        return json.dumps({"do": "pan", "track": "Chords", "side": side, "far": 35})
    if "lead" in low and ("down" in low or "drop" in low or "quiet" in low):
        return json.dumps({"do": "level", "track": "Lead", "by": -4})
    if "fade" in low:
        return json.dumps({"do": "fade_out", "track": "Chords", "bars": [13, 16]})
    if "punch" in low or "groov" in low or "vibe" in low or "brighter" in low:
        # Multi-reading A/B response per rules.txt lines 14-18
        return "\n".join(
            [
                json.dumps({"do": "reading", "says": "tighter kick and pocket"}),
                json.dumps({"do": "level", "track": "Kick", "by": 2}),
                json.dumps({"do": "level", "track": "Bass", "by": -1}),
                json.dumps({"do": "reading", "says": "brighter hats and calmer lead"}),
                json.dumps({"do": "level", "track": "Hats", "by": 2}),
                json.dumps({"do": "level", "track": "Lead", "by": -2}),
            ]
        )
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*db", low)
    delta = float(m.group(1)) if m else (-2 if "deepseek" in model_name.lower() else -3)
    return json.dumps({"do": "level", "track": "Hats", "by": delta})


class MockModelServer:
    def __init__(self, port: int, seed: int = 1) -> None:
        self.port = port
        self.rng = random.Random(seed)
        self.delay_range: tuple[float, float] = (0.05, 0.25)
        self.error_rate: float = 0.0
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def set_behavior(self, delay_range: tuple[float, float] = (0.05, 0.25), error_rate: float = 0.0) -> None:
        with self._lock:
            self.delay_range = delay_range
            self.error_rate = error_rate

    def start(self) -> None:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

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
                    delay = parent.rng.uniform(lo, hi)
                    fail = parent.rng.random() < err_rate
                    reply = plan_reply(user_text, model, parent.rng)
                    parent.requests.append(
                        {
                            "t": time.time(),
                            "model": model,
                            "user": user_text[:120],
                            "delay": round(delay, 3),
                            "fail": fail,
                        }
                    )

                time.sleep(delay)
                if fail:
                    body = json.dumps({"error": {"message": "mock upstream 503"}}).encode("utf-8")
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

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
