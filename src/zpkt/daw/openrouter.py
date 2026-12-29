"""The way out of this machine for `zpkt daw chat` (zpkt.daw.chat): one question to a model at OpenRouter, and its answer.

Nothing else in zpkt.daw goes over the network. This goes only while `daw_chat` is on in `rig.toml`; `Door` is made nowhere
else than behind that switch.

- **The key** is read from the file that `daw_chat_key` names, when the first question is asked. It goes to OpenRouter in the
  request's header and nowhere else. It is never printed or written down, and an error's text is told without it.
- **Who runs the model** is named with each question (`Mind.hosts`). When one is busy, breaks off or is slow to begin, the
  next one is asked, and then the next model.
- **An answer counts only when it is whole.** One that ends early is thrown away, and the next host is asked. So nobody ever
  acts on half an answer.
"""

from __future__ import annotations

import http.client
import json
import re
import select
import threading
import time
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

Row = dict[str, Any]
HOST, PATH = "openrouter.ai", "/api/v1/chat/completions"
IDLE_S = 30.0  # a connection that nothing used for this long is opened again
CONNECT_S = 2.0  # it took 0.05 s all night: after this long there is no way to it
MOST_TOKENS = 12_000
UNTOLD = 0.01  # dollars that are counted for a question whose cost nobody said


@dataclass(frozen=True)
class Mind:
    """A model, and who runs it. `first_s`: how long a host may take to begin, `whole_s`: and to end."""

    name: str  # for people
    model: str
    hosts: tuple[str, ...]
    first_s: float
    whole_s: float
    marks: bool = False  # Claude keeps in its cache what is marked. The others do it by themselves


# Chosen by scripts/time_agents.py on December 29, 2026: the quickest that was right, and the one that is right where that one
# fails. The hosts are in the order of what they took.
QUICK = Mind("DeepSeek V4.1 Flash", "deepseek/deepseek-v4.1-flash-1214",
             ("particle-ai/us/fast", "fireworks/ultrafast", "morph/fast"), 4.0, 20.0)  # fmt: skip
CAREFUL = Mind("Claude Sonnet 5.6", "anthropic/claude-sonnet-5.6", ("anthropic", "google-vertex/global", "azure/global"),
               15.0, 60.0, marks=True)  # fmt: skip


class Failed(RuntimeError):
    """No answer. `tried`: what each host said. `final`: no other host can help, as when the key is not taken. `offline`:
    there is no way to OpenRouter at all."""

    def __init__(self, why: str, tried: Sequence[Row] = (), final: bool = False, dollars: float = 0.0,
                 offline: bool = False) -> None:  # fmt: skip
        super().__init__(why)
        self.tried, self.final, self.dollars, self.offline = list(tried), final, dollars, offline


@dataclass
class Answer:
    text: str
    mind: str
    host: str
    dollars: float
    first_s: float  # until anything came, a thought too
    whole_s: float
    tried: list[Row] = field(default_factory=list)  # those that were asked before, and why they did not do


def body_of(
    mind: Mind, host: str, rules: str, song: str, turns: Sequence[tuple[str, str]], tools: Sequence[Row] = ()
) -> Row:
    """All that leaves this machine for one question, but the key. `turns`: ("user" or "assistant", what was said)."""
    first: list[Row] = [{"type": "text", "text": rules}, {"type": "text", "text": song}]
    if mind.marks:
        first[-1]["cache_control"] = {"type": "ephemeral"}
    return {
        "model": mind.model, "stream": True, "max_tokens": MOST_TOKENS, "reasoning": {"effort": "low"},
        "messages": [{"role": "system", "content": first}, *({"role": who, "content": said} for who, said in turns)],
        "provider": {"only": [host], "allow_fallbacks": False, "require_parameters": True},
        **({"tools": list(tools)} if tools else {}),
    }  # fmt: skip


def key_in(file: Path) -> str:
    try:
        found = re.search(r"sk-or-[\w-]+", file.expanduser().read_text())  # there may be more in the file
    except (OSError, UnicodeDecodeError):
        found = None
    if found is None:
        raise Failed(f"there is no OpenRouter key in {file}: daw_chat_key in rig.toml names the file", final=True)
    return found[0]


class Line:
    """A connection that stays open between two questions."""

    def __init__(self, key: str, host: str, port: int, plain: bool) -> None:
        self._key, self._host, self._port, self._plain = key, host, port, plain
        self._open: http.client.HTTPConnection | None = None
        self._last, self._used = 0.0, False

    def warm(self) -> http.client.HTTPConnection:
        sock = self._open.sock if self._open else None
        old = sock is None or time.monotonic() - self._last > IDLE_S
        if sock is None or old or (self._used and select.select([sock], [], [], 0)[0]):  # the other side hung up
            self.close()
            kind = http.client.HTTPConnection if self._plain else http.client.HTTPSConnection
            self._open = kind(self._host, self._port, timeout=CONNECT_S)
            self._open.connect()
            self._last, self._used = time.monotonic(), False
        assert self._open is not None
        return self._open

    def close(self) -> None:
        if self._open is not None:
            self._open.close()
        self._open = None

    def without_key(self, text: str) -> str:
        return text.replace(self._key, "(the key)")

    def ask(self, body: Row, first_s: float, whole_s: float) -> tuple[str, float, float, float]:
        """The answer's words, what it cost, and the seconds until it began and until it ended."""
        began, heard, dollars, ended, whole = time.monotonic(), "", UNTOLD, "", False
        first: float | None = None
        calls = dict[int, str]()
        try:
            line = self.warm()
        except OSError as why:  # every host is behind this one address, so asking another is no use
            raise Failed(f"OpenRouter can't be reached: {why}", final=True, offline=True) from None
        try:
            sock = line.sock
            assert sock is not None
            sock.settimeout(first_s)
            line.request("POST", PATH, json.dumps(body).encode(),
                         {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"})  # fmt: skip
            reply = line.getresponse()
            if reply.status != 200:
                raise _no(reply.status, reply.read(2000).decode(errors="replace"))
            for data in _events(reply, began, first_s, whole_s):
                if data.get("error"):
                    raise Failed(f"it broke off: {_why(data)}", dollars=UNTOLD)
                for choice in data.get("choices") or []:
                    delta = choice.get("delta") or {}
                    words = str(delta.get("content") or "")
                    if first is None and (words or delta.get("reasoning") or delta.get("reasoning_details")):
                        first = time.monotonic() - began
                        sock.settimeout(whole_s)
                    heard += words
                    for call in delta.get("tool_calls") or []:
                        at = int(call.get("index") or 0)
                        calls[at] = calls.get(at, "") + str((call.get("function") or {}).get("arguments") or "")
                    ended = str(choice.get("finish_reason") or ended)
                if data.get("usage"):
                    told = data["usage"].get("cost")
                    dollars = UNTOLD if told is None else float(told)
                if first is None and time.monotonic() - began > first_s:
                    raise Failed(f"nothing came for {first_s:g} s", dollars=UNTOLD)
            if calls and ended in ("stop", "tool_calls"):  # as lines, like those that a model writes by itself
                heard, ended = "\n".join([heard, *(_as_line(call) for call in calls.values())]).strip(), "stop"
            if ended != "stop":
                raise Failed(f"its answer is not whole ({ended or 'it broke off'})", dollars=dollars)
            whole = True
        except TimeoutError:
            raise Failed("it was too slow", dollars=UNTOLD) from None
        except (OSError, ValueError, http.client.HTTPException) as why:
            raise Failed(self.without_key(f"no connection: {type(why).__name__} {why}")) from None
        except Failed as why:
            raise Failed(self.without_key(str(why)), final=why.final, dollars=why.dollars) from None
        finally:
            self._last, self._used = time.monotonic(), True
            if not whole:
                self.close()  # the rest of that answer must not be taken for the next one
        return heard, dollars, first or 0.0, time.monotonic() - began


def _as_line(call: str) -> str:
    try:
        return json.dumps({"do": "look", **json.loads(call or "{}")}, ensure_ascii=False)
    except (ValueError, TypeError):
        return json.dumps({"do": "look", "at": call[:80]})


def _events(reply: http.client.HTTPResponse, began: float, first_s: float, whole_s: float) -> Iterator[Row]:
    """Each piece of the answer. {} for a line that only keeps the connection open, so that the clock is looked at."""
    while raw := reply.readline():
        if time.monotonic() - began > whole_s:
            raise Failed(f"it was not done after {whole_s:g} s", dollars=UNTOLD)
        text = raw.decode(errors="replace").strip()
        if not text.startswith("data:"):
            yield {}
        elif (data := text[5:].strip()) != "[DONE]":
            got = json.loads(data)
            yield got if isinstance(got, dict) else {}


def _why(data: Row) -> str:
    error = data.get("error")
    return str(error.get("message") if isinstance(error, dict) else error)[:300]


def _no(status: int, text: str) -> Failed:
    try:
        why = _why(json.loads(text))
    except (ValueError, AttributeError):
        why = text[:300]
    if status == 401:
        return Failed("OpenRouter does not take this key", final=True)
    if status == 402:
        return Failed("the OpenRouter account has no money left, or this key has reached its limit", final=True)
    return Failed({429: "it is too busy", 503: "it is too busy"}.get(status, f"it answered {status}: {why}"))


class Door:
    """Asks questions, several at once where a message has several parts."""

    def __init__(self, key_file: Path, host: str = HOST, port: int = 443, plain: bool = False) -> None:
        """`plain`: http and not https, for a stand-in on this machine."""
        self._file, self._to = key_file, (host, port, plain)
        self._key = ""
        self.tools: Sequence[Row] = ()  # what a model may call (zpkt.daw.chat_sees.CALL), to compare it with lines
        self._idle: list[Line] = []
        self._lock = threading.Lock()

    def _line(self) -> Line:
        with self._lock:
            if not self._key:
                self._key = key_in(self._file)
            return self._idle.pop() if self._idle else Line(self._key, *self._to)

    def warm(self) -> None:
        """Opens a connection before anybody waits for one. Nothing is said on it."""
        try:
            line = self._line()
            line.warm()
        except (Failed, OSError):
            return  # the question will say so
        with self._lock:
            self._idle.append(line)

    def ask(self, minds: Sequence[Mind], rules: str, song: str, turns: Sequence[tuple[str, str]]) -> Answer:
        """The first whole answer, of the first host that gives one."""
        tried, dollars, line = list[Row](), 0.0, self._line()
        try:
            for mind, host in [(one, host) for one in minds for host in one.hosts]:
                try:
                    body = body_of(mind, host, rules, song, turns, self.tools)
                    text, cost, first, whole = line.ask(body, mind.first_s, mind.whole_s)
                    return Answer(text, mind.name, host, dollars + cost, first, whole, tried)
                except Failed as why:
                    dollars += why.dollars
                    tried.append({"model": mind.name, "host": host, "why": str(why)})
                    if why.final:
                        raise Failed(str(why), tried, True, dollars, why.offline) from None
        finally:
            with self._lock:
                self._idle.append(line)
        said = "; ".join(f"{row['host']}: {row['why']}" for row in tried)
        raise Failed(f"nobody answered ({said})", tried, dollars=dollars)

    def ask_all(
        self, minds: Sequence[Mind], rules: str, song: str, each: Sequence[Sequence[tuple[str, str]]]
    ) -> list[Answer | Failed]:
        """Several questions side by side, each on a connection of its own."""

        def one(turns: Sequence[tuple[str, str]]) -> Answer | Failed:
            try:
                return self.ask(minds, rules, song, turns)
            except Failed as why:
                return why

        if len(each) == 1:
            return [one(each[0])]
        with ThreadPoolExecutor(len(each), thread_name_prefix="daw-chat") as pool:
            return list(pool.map(one, each))

    def close(self) -> None:
        with self._lock:
            for line in self._idle:
                line.close()
            self._idle.clear()
