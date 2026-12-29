"""How scripts/time_agents.py reaches a model by its API, and when each piece of the answer came.

There are two doors. Both are asked over plain HTTPS, with one connection that stays open, so that every model is timed in
the same way:

    openrouter   one account and one key for many makers' models. Which company runs the model is named with each request
    google       Google's own API, for Gemini alone. Beside the same model at the first door it shows what a router costs

Google's key comes from the Mac's Keychain, as the app's own does. The router's is in a file of its own, ~/openrouter.txt, or
in the file that OPENROUTER_KEY_FILE names. A key is sent to its own door and nowhere else. It is never printed, written down
or put on a command line, and an error's text is told without it.

`Purse` is the hard stop on spending. Before a request it counts what that one could cost at most. A request that could
go over the limit is not sent.

`StandIn` is a server on this machine that talks as both doors do and asks no model. The tests use it, and `--stand-in`.
"""

from __future__ import annotations

import http.client
import http.server
import json
import os
import re
import select
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zpkt.app.adapters import agents

Row = dict[str, Any]
TIMEOUT_S = 60.0
IDLE_S = 30.0  # a connection that nothing used for this long is opened again before the clock starts


@dataclass(frozen=True)
class Door:
    name: str
    host: str
    key_in: str  # where its key is, for people
    port: int = 443
    plain: bool = False  # http and not https: only for the stand-in on this machine


KEY_FILE = "~/openrouter.txt"
DOORS = {
    "openrouter": Door("openrouter", "openrouter.ai", KEY_FILE),
    "google": Door("google", "generativelanguage.googleapis.com", "the Keychain, as zpkt-gemini-api-key"),
}


def key_of(door: str) -> str:
    """The key of a door, or "" when there is none."""
    if door == "google":
        return agents.keychain_secret("gemini") or ""
    try:
        text = Path(os.environ.get("OPENROUTER_KEY_FILE") or KEY_FILE).expanduser().read_text()
    except (OSError, UnicodeDecodeError):
        return ""
    found = re.search(r"sk-or-[\w-]+", text)  # there may be more in the file
    return found[0] if found else ""


class Refused(RuntimeError):
    """The door gave no answer, or one that ends in an error. `status` is not 0 when it said no before any model wrote."""

    def __init__(self, why: str, status: int = 0) -> None:
        super().__init__(why)
        self.status = status


class Enough(RuntimeError):
    """The next request could cost more than there is left."""


# ---- money -----------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Price:
    """Dollars for a million tokens."""

    read: float
    write: float
    again: float  # reading what the cache holds
    keep: float = 0.0  # putting it there, where that costs more than reading (Claude)


class Purse:
    """What may be spent, in this run and in all runs together. The total is in a file, so the next run goes on from it. What
    a request can cost at most is written there before it leaves, and what it did cost after it: a run that is killed has
    counted too much, never too little."""

    def __init__(self, most: float, total: float, file: Path) -> None:
        self.most, self.total, self.file = most, total, file
        self.spent, self._before, self._ahead = 0.0, 0.0, 0.0
        if file.is_file():
            self._before = float(json.loads(file.read_text())["dollars"])

    @property
    def all_runs(self) -> float:
        return self._before + self.spent

    def _write(self) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_name(f".{self.file.name}.tmp")
        tmp.write_text(json.dumps({"dollars": round(self.all_runs + self._ahead, 6)}))
        os.replace(tmp, self.file)

    def ahead(self, worst: float) -> None:
        """Before a request: is there enough for the dearest way that it can go?"""
        if self.spent + worst > self.most or self.all_runs + worst > self.total:
            raise Enough(
                f"stopped: ${self.spent:.2f} of ${self.most:g} is spent in this run and ${self.all_runs:.2f} of ${self.total:g} "
                f"in all of them, and the next request could cost ${worst:.3f}"
            )
        self._ahead = worst
        self._write()

    def paid(self, dollars: float | None) -> float:
        """After it. None: nobody said what it cost, so the most is counted."""
        dollars, self._ahead = self._ahead if dollars is None else dollars, 0.0
        self.spent += dollars
        self._write()
        return dollars


def tokens_in(text: str) -> int:
    """More than there are, mostly: the makers count differently, and none of them can be asked for free here."""
    return len(text) // 3 + 50


# ---- asking ----------------------------------------------------------------------------------------------------------------


@dataclass
class Asked:
    """One request, as every door understands it."""

    model: str
    rules: str
    song: str
    turns: list[tuple[str, str]]  # ("user" or "assistant", what was said)
    think: Any  # as the door's own setting has it
    tools: list[Row] = field(default_factory=list)  # {"name", "description", "parameters"}
    host: str = ""  # who runs the model, at the router
    marks: bool = False  # Claude keeps in its cache what is marked. The others do it by themselves
    most_tokens: int = 12000


@dataclass
class Piece:
    """What came at `at` (time.perf_counter): a thought, words, a part of a call, or the counts at the end."""

    at: float
    kind: str  # "thought", "words", "call", "end"
    text: str = ""
    which: int = 0  # of several calls
    name: str = ""
    counts: Row = field(default_factory=dict)


def at_router(a: Asked) -> tuple[str, Row]:
    keep = {"cache_control": {"type": "ephemeral"}} if a.marks else {}
    first = [{"type": "text", "text": text} for text in (a.rules, a.song) if text]
    first[-1] |= keep
    body: Row = {
        "model": a.model, "stream": True, "max_tokens": a.most_tokens, "reasoning": a.think,
        "messages": [{"role": "system", "content": first}, *({"role": who, "content": said} for who, said in a.turns)],
        "provider": {"only": [a.host], "allow_fallbacks": False, "require_parameters": True},
    }  # fmt: skip
    if a.tools:
        body |= {"tools": [{"type": "function", "function": tool} for tool in a.tools], "tool_choice": "auto"}
    return "/api/v1/chat/completions", body


def at_google(a: Asked) -> tuple[str, Row]:
    role = {"user": "user", "assistant": "model"}
    body: Row = {
        "systemInstruction": {"parts": [{"text": text} for text in (a.rules, a.song) if text]},
        "contents": [{"role": role[who], "parts": [{"text": said}]} for who, said in a.turns],
        "generationConfig": {"thinkingConfig": a.think, "maxOutputTokens": a.most_tokens},
    }
    if a.tools:
        body["tools"] = [{"functionDeclarations": a.tools}]
    return f"/v1beta/models/{a.model}:streamGenerateContent?alt=sse", body


def from_router(data: Row, at: float) -> Iterator[Piece]:
    if data.get("error"):
        raise Refused(str(data["error"].get("message") or data["error"])[:300])
    for choice in data.get("choices") or []:
        delta = choice.get("delta") or {}
        if delta.get("reasoning") or delta.get("reasoning_details"):
            yield Piece(at, "thought", str(delta.get("reasoning") or ""))
        if delta.get("content"):
            yield Piece(at, "words", str(delta["content"]))
        for call in delta.get("tool_calls") or []:
            made = call.get("function") or {}
            yield Piece(
                at, "call", str(made.get("arguments") or ""), int(call.get("index") or 0), str(made.get("name") or "")
            )
    if used := data.get("usage"):
        read, made = used.get("prompt_tokens_details") or {}, used.get("completion_tokens_details") or {}
        yield Piece(at, "end", counts={
            "read": used.get("prompt_tokens") or 0, "again": read.get("cached_tokens") or 0,
            "kept": read.get("cache_write_tokens") or 0, "written": used.get("completion_tokens") or 0,
            "thought": made.get("reasoning_tokens") or 0, "cost": used.get("cost"), "by": data.get("provider") or "",
        })  # fmt: skip


def from_google(data: Row, at: float) -> Iterator[Piece]:
    if data.get("error"):
        raise Refused(str(data["error"].get("message") or data["error"])[:300])
    for answer in data.get("candidates") or []:
        for n, part in enumerate((answer.get("content") or {}).get("parts") or []):
            if call := part.get("functionCall"):  # it comes whole, never in pieces
                yield Piece(at, "call", json.dumps(call.get("args") or {}), n, str(call.get("name") or ""))
            elif part.get("text"):
                yield Piece(at, "thought" if part.get("thought") else "words", str(part["text"]))
    if (used := data.get("usageMetadata")) and any(a.get("finishReason") for a in data.get("candidates") or []):
        thought = used.get("thoughtsTokenCount") or 0
        yield Piece(at, "end", counts={
            "read": used.get("promptTokenCount") or 0, "again": used.get("cachedContentTokenCount") or 0, "kept": 0,
            "written": (used.get("candidatesTokenCount") or 0) + thought, "thought": thought, "cost": None, "by": "Google",
        })  # fmt: skip


SPEAKS: dict[str, tuple[Callable[[Asked], tuple[str, Row]], Callable[[Row, float], Iterator[Piece]]]] = {
    "openrouter": (at_router, from_router), "google": (at_google, from_google),
}  # fmt: skip


class Line:
    """A connection to one door that stays open between requests."""

    def __init__(self, door: Door, key: str) -> None:
        self.door, self._key = door, key
        self._open: http.client.HTTPConnection | None = None
        self._last, self._used = 0.0, False
        self.opening: list[float] = []  # seconds each opening took

    def another(self) -> Line:
        """One more connection to the same door, for requests that go out side by side."""
        return Line(self.door, self._key)

    def _headers(self) -> dict[str, str]:
        held = {"x-goog-api-key": self._key} if self.door.name == "google" else {"Authorization": f"Bearer {self._key}"}
        return {**held, "Content-Type": "application/json"}

    def _gone(self) -> bool:
        """Has the other side hung up? A connection that has something to say between two requests says that."""
        sock = self._open.sock if self._open else None
        if sock is None or time.perf_counter() - self._last > IDLE_S:
            return True
        return self._used and bool(select.select([sock], [], [], 0)[0])

    def warm(self) -> http.client.HTTPConnection:
        """The open connection. Opening it is timed by itself, before the clock of a request starts."""
        if self._open is None or self._gone():
            self.close()
            kind = http.client.HTTPConnection if self.door.plain else http.client.HTTPSConnection
            self._open, began = kind(self.door.host, self.door.port, timeout=TIMEOUT_S), time.perf_counter()
            self._open.connect()
            self.opening.append(time.perf_counter() - began)
            self._last, self._used = time.perf_counter(), False
        return self._open

    def close(self) -> None:
        if self._open is not None:
            self._open.close()
        self._open = None

    def _without_key(self, text: str) -> str:
        return text.replace(self._key, "(the key)") if self._key else text

    def get(self, path: str) -> Row:
        """A look that costs nothing: what the key may spend, who runs a model."""
        line = self.warm()
        try:
            line.request("GET", path, headers=self._headers())
            answer = line.getresponse()
            text, self._last, self._used = answer.read(), time.perf_counter(), True
            if answer.status != 200:
                raise Refused(
                    self._without_key(f"{answer.status}: {text[:300].decode(errors='replace')}"), answer.status
                )
            got = json.loads(text)
        except (OSError, ValueError, http.client.HTTPException) as why:
            self.close()
            raise Refused(self._without_key(f"{self.door.name} did not answer: {why}")) from None
        return got if isinstance(got, dict) else {}

    def ask(self, asked: Asked, began: Callable[[float], None]) -> Iterator[Piece]:
        """The answer in pieces, each with its time. `began` is told when the request left."""
        body, read = SPEAKS[self.door.name]
        path, said = body(asked)
        sent, line, whole = json.dumps(said).encode(), self.warm(), False
        try:
            began(time.perf_counter())
            line.request("POST", path, sent, self._headers())
            answer = line.getresponse()
            if answer.status != 200:
                why = answer.read()[:400].decode(errors="replace")
                raise Refused(self._without_key(f"{answer.status}: {why}"), answer.status)
            while raw := answer.readline():
                now, text = time.perf_counter(), raw.decode(errors="replace").strip()
                if text.startswith("data:") and (data := text[5:].strip()) != "[DONE]":
                    yield from read(json.loads(data), now)
            whole = True
        except (OSError, ValueError, http.client.HTTPException) as why:
            raise Refused(self._without_key(f"it broke off: {type(why).__name__} {why}")) from None
        finally:
            self._last, self._used = time.perf_counter(), True
            if not whole:
                self.close()  # the rest of that answer must not be taken for the next one


# ---- a door on this machine, with no model behind it ------------------------------------------------------------------------

Says = Callable[
    [str, Row], tuple[str, str]
]  # the model and the request's body: ("call:NAME", "words" or an error's number, its text)


class StandIn:
    """Answers as the two doors do, a few letters at a time. What it says comes from `says`."""

    def __init__(self, says: Says, first_s: float = 0.02, step_s: float = 0.001, cost: float = 0.001,
                 listed: Callable[[str], Row | None] = lambda _path: {"data": {}}) -> None:  # fmt: skip
        self.asked: list[Row] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def log_message(self, *_args: object) -> None:
                pass

            def _whole(self, value: Row, status: int = 200) -> None:
                text = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(text)))
                self.end_headers()
                self.wfile.write(text)

            def do_GET(self) -> None:
                got = listed(self.path)
                self._whole(got or {"error": {"message": "not found"}}, 200 if got else 404)

            def _part(self, value: Row | str) -> None:
                text = f"{value}\n\n" if isinstance(value, str) else f"data: {json.dumps(value)}\n\n"
                held = text.encode()
                self.wfile.write(f"{len(held):x}\r\n".encode() + held + b"\r\n")
                self.wfile.flush()

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                google = "contents" in body
                model = self.path.split("/")[-1].split(":")[0] if google else body["model"]
                outer.asked.append({"model": model, "path": self.path, "body": body})
                kind, text = says(model, body)
                if kind.isdigit():
                    return self._whole({"error": {"message": text}}, int(kind))
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                time.sleep(first_s)
                name = kind.partition(":")[2]
                if google:
                    part = {"functionCall": {"name": name, "args": json.loads(text)}} if name else {"text": text}
                    self._part({"candidates": [{"content": {"parts": [part]}}]})
                    self._part({"candidates": [{"finishReason": "STOP"}],
                                "usageMetadata": {"promptTokenCount": 4000, "candidatesTokenCount": 100}})  # fmt: skip
                else:
                    self._part(": OPENROUTER PROCESSING")
                    for n, at in enumerate(range(0, len(text), 12)):
                        made: Row = {"arguments": text[at : at + 12], **({"name": name} if not n else {})}
                        some = (
                            {"tool_calls": [{"index": 0, "function": made}]}
                            if name
                            else {"content": text[at : at + 12]}
                        )
                        self._part({"choices": [{"delta": some}]})
                        time.sleep(step_s)
                    used = {"prompt_tokens": 4000, "completion_tokens": 100, "cost": cost,
                            "prompt_tokens_details": {"cached_tokens": 3900}}  # fmt: skip
                    self._part({"choices": [{"delta": {"content": ""}, "finish_reason": "stop"}], "usage": used,
                                "provider": "nobody"})  # fmt: skip
                    self._part("data: [DONE]")
                self.wfile.write(b"0\r\n\r\n")
                return None

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def door(self, name: str) -> Door:
        was = DOORS[name]
        return Door(name, "127.0.0.1", was.key_in, self._server.server_address[1], plain=True)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
