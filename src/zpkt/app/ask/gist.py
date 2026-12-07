"""The timeline's activity line in plain words (Anthony, 6 December 2026: "Thoughts, tool uses and messages need to be
summarized by a haiku with zpkt context, recent messages and summaries, and a brevity and plain language directive").

A tap on the session store follows the timeline's conversations. Each paragraph of the agent's thinking, each tool
call and each tool result goes to Haiku with the person's command, the agent's last words and the last few lines;
Haiku's line comes back as a `gist` event in the same conversation, which the page shows. The agent's own messages are
shown word for word, never summarized: a summary of an answer lost its point in the tests.

One Haiku process stays up (about 1 s a line, against 2 to 5 s for a fresh one) and is cleared after each line. Only
the newest item waits: when the agent runs ahead, the older items are dropped, so the line never lags. A line that
arrives after the turn ended is dropped too. If Haiku fails, the item's own words stand in.
"""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import re
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zpkt.app.ask.engines import claude_env

log = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"
ASK_S = 15.0  # longer than this and the process is restarted
IDLE_S = 600.0  # an idle process is closed after this
RECENT = 4  # recent lines Haiku sees, so it does not repeat itself

# The one rule for every line the timeline shows: Haiku's lines and the agent's own messages (Anthony, 6 December
# 2026: "the agent needs to follow the same rule for answers"). static/line/agent-line.md takes it in at {line rule}.
LINE_RULE = """- At most 10 words. Shorter is better.
- Plain words. No code, tool names, file names, ids, beats or track numbers unless they matter to the music. Bars are \
fine.
- Present tense for work in progress ("Checking which clips come first"); say what a result found ("Only the bar 31 \
clip is left").
- No quotes, no emoji, no markdown, no ending period."""

SYSTEM = f"""You write the activity line of zpkt, Anthony's music app. A music agent works on his song in Ableton Live \
while he watches a timeline on his phone. A line of text scrolls under the timeline and shows what the agent is doing. \
You turn the agent's raw output into that line.

What words mean here: a song is a Live set (such as song_HW003_collage) with tracks (rows) holding clips (blocks) \
placed at bars. "Collage" lanes are audio tracks of found sounds. MonoSaw is a synth part; "MIDI" tracks hold notes \
played by a synth. The agent changes Live with tool calls (propose_live, change_live) that run at once: they do not \
wait for Anthony unless the item says he was asked. Some changes can't be undone. The song counts in bars (4 beats a \
bar): say bars, never beats. A bounce is a render of the song to audio. Measuring means checking loudness or spectrum.

Write one line about the new item: what the agent is doing or found, for Anthony.
{LINE_RULE}
- Don't repeat a recent line. If the item adds nothing new, reply with the single word SKIP.

Reply with the line only: no preamble, no reasoning, no labels."""


def _clean(text: str) -> str:
    text = re.sub(r"```[\s\S]*?(```|$)", "", text)
    return re.sub(r"\s+", " ", re.sub(r"[*_`#]", "", text)).strip()


def item_text(e: dict[str, Any]) -> str:
    """What Haiku is told about one event."""
    kind = e.get("type")
    if kind == "tool_use":
        p = e.get("parameters") or {}
        keep = {k: p[k] for k in ("why", "steps", "what", "detail", "command", "description") if k in p}
        return f"The agent calls {e.get('tool_name')} with: {json.dumps(keep)[:1500]}"
    if kind == "tool_result":
        status = "failed" if e.get("status") == "error" else "answered"
        return f"The tool {status}: {str(e.get('output') or '')[:1500]}"
    return f"The agent thinks: {e.get('content', '')}"


def fallback(e: dict[str, Any]) -> str:
    """The item's own words, when Haiku cannot be asked."""
    if e.get("type") == "tool_use":
        why = (e.get("parameters") or {}).get("why")
        return str(why) if why else "Working"
    if e.get("type") == "tool_result":
        return "That step failed" if e.get("status") == "error" else ""
    words = _clean(str(e.get("content", ""))).split()
    return " ".join(words[:16]) + (" …" if len(words) > 16 else "")


class Haiku:
    """One long-lived `claude -p` in stream-json, on the Mac's Claude login, with no tools and no settings."""

    def __init__(self, claude_bin: str, environ: Mapping[str, str], home: Path, token: Callable[[], str]) -> None:
        self.bin, self.environ, self.home, self.token = claude_bin, dict(environ), home, token
        self.proc: subprocess.Popen[str] | None = None
        self.out: queue.Queue[str | None] = queue.Queue()
        self.used = 0.0

    def _start(self) -> subprocess.Popen[str]:
        args = [self.bin, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
        args += ["--model", MODEL, "--effort", "low", "--tools", "", "--no-session-persistence"]
        args += ["--setting-sources", "", "--strict-mcp-config", "--system-prompt", SYSTEM]
        env = claude_env(self.environ, self.home, self.token())
        env.pop("ZPKT_AGENT", None)  # not an agent of the app: it has no tools
        proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env
        )
        self.out = q = queue.Queue[str | None]()

        def read() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                q.put(line)
            q.put(None)

        threading.Thread(target=read, daemon=True, name="gist-haiku").start()
        self.proc = proc
        return proc

    def warm(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            self._start()
        self.used = time.monotonic()

    def _send(self, text: str) -> str:
        proc = self.proc if self.proc is not None and self.proc.poll() is None else self._start()
        assert proc.stdin is not None
        proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")
        proc.stdin.flush()
        end = time.monotonic() + ASK_S
        while True:
            line = self.out.get(timeout=max(0.1, end - time.monotonic()))
            if line is None:
                raise RuntimeError("Haiku ended")
            with contextlib.suppress(ValueError):
                m = json.loads(line)
                if m.get("type") == "result":
                    if m.get("is_error"):
                        raise RuntimeError(str(m.get("result") or "Haiku failed")[:200])
                    return str(m.get("result") or "")

    def ask(self, prompt: str) -> str:
        try:
            text = self._send(prompt)
            self._send("/clear")  # each line starts fresh: the context never grows
        except BaseException:
            self.close()
            raise
        self.used = time.monotonic()
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1].strip("\"'").rstrip(".") if lines else ""  # the line comes last, whatever came before it

    def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(Exception):
                assert proc.stdin is not None
                proc.stdin.close()
            try:
                proc.wait(2)
            except subprocess.TimeoutExpired:
                proc.kill()

    def idle(self) -> None:
        if self.proc is not None and time.monotonic() - self.used > IDLE_S:
            self.close()


@dataclass
class Turn:
    cmd: str
    gen: int
    said: str = ""
    thought: str = ""
    lines: list[str] = field(default_factory=list)
    item: dict[str, Any] | None = None  # the newest item waiting for its line


class Gists:
    """The store tap and its one worker. `emit(sid, event)` stores and sends the gist; `kind(sid)` names the
    conversation's kind; `ask(prompt)` is Haiku (a fake in tests)."""

    def __init__(
        self,
        emit: Callable[[str, dict[str, Any]], Any],
        kind: Callable[[str], str],
        ask: Callable[[str], str],
        warm: Callable[[], None] = lambda: None,
        idle: Callable[[], None] = lambda: None,
        kinds: frozenset[str] = frozenset({"line"}),
    ) -> None:
        self.emit, self.kind, self.ask, self.warm, self.idle, self.kinds = emit, kind, ask, warm, idle, kinds
        self.turns: dict[str, Turn] = {}
        self.gen = 0
        self.cv = threading.Condition()
        self.worker: threading.Thread | None = None
        self._warm = False  # a turn began: start Haiku before its first line is due

    # ---- the tap: under the store's lock, so it only notes things down ------------------------------------------
    def tap(self, sid: str, e: dict[str, Any]) -> None:
        kind = e.get("type")
        if kind == "gist" or e.get("parent"):
            return
        if kind == "prompt":
            if e.get("auto") or self._kind(sid) not in self.kinds:
                return
            with self.cv:
                self.gen += 1
                self.turns[sid] = Turn(str(e.get("text", "")).split("\n\n[timeline")[0], self.gen)
                self._wake(warm=True)
            return
        with self.cv:
            t = self.turns.get(sid)
            if t is None:
                return
            if kind == "thought":
                t.thought = t.thought + str(e.get("content", "")) if e.get("delta") else str(e.get("content", ""))
                if "\n\n" in t.thought:  # a paragraph ended: it is the newest item
                    done, _, t.thought = t.thought.rpartition("\n\n")
                    para = done.rsplit("\n\n", 1)[-1].strip()
                    if para:
                        self._put(t, {"type": "thought", "content": para})
                return
            if t.thought.strip():  # whatever else comes ends the paragraph being thought
                self._put(t, {"type": "thought", "content": t.thought.strip()})
            t.thought = ""
            if kind == "message" and e.get("role") != "user":
                t.said = (t.said + str(e.get("content", "")) if e.get("delta") else str(e.get("content", "")))[-600:]
            elif kind in ("tool_use", "tool_result"):
                self._put(t, e)
            elif kind in ("run_end", "error"):
                self.turns.pop(sid, None)  # a line still on its way is dropped

    def _kind(self, sid: str) -> str:
        try:
            return self.kind(sid)
        except Exception:
            return ""

    def _put(self, t: Turn, item: dict[str, Any]) -> None:
        t.item = item  # the newest wins: an older one still waiting is dropped
        self._wake()

    def _wake(self, warm: bool = False) -> None:
        if warm:
            self._warm = True
        if self.worker is None or not self.worker.is_alive():
            self.worker = threading.Thread(target=self._work, daemon=True, name="gist")
            self.worker.start()
        self.cv.notify()

    # ---- the worker --------------------------------------------------------------------------------------------
    def _next(self) -> tuple[str, Turn, dict[str, Any]] | None:
        for sid, t in self.turns.items():
            if t.item is not None:
                item, t.item = t.item, None
                return sid, t, item
        return None

    def _work(self) -> None:
        while True:
            with self.cv:
                job = self._next()
                warm, self._warm = self._warm, False
                if job is None and not warm:
                    self.cv.wait(60)
                    job = self._next()
                    if job is None:
                        self.idle()
                        continue
            if warm:
                with contextlib.suppress(Exception):
                    self.warm()
            if job is not None:
                self._line(*job)

    def prompt(self, t: Turn, item: dict[str, Any]) -> str:
        return (
            f"Anthony asked: {t.cmd}\n"
            + (f"The agent last told him: {t.said}\n" if t.said else "")
            + (
                "Recent lines, oldest first:\n" + "\n".join(f"- {x}" for x in t.lines[-RECENT:]) + "\n"
                if t.lines
                else ""
            )
            + f"\nNew item:\n{item_text(item)}"
        )

    def _line(self, sid: str, t: Turn, item: dict[str, Any]) -> None:
        try:
            line = self.ask(self.prompt(t, item))
        except Exception as exc:
            log.warning(f"gist: Haiku failed, the item's own words stand in: {exc}")
            line = fallback(item)
        line = _clean(line)
        if not line or line.upper() == "SKIP" or line in t.lines:
            return
        with self.cv:
            if self.turns.get(sid) is not t:  # the turn ended (or another began) while Haiku wrote
                return
            t.lines.append(line)
        self.emit(sid, {"type": "gist", "text": line, "of": item.get("type")})
