"""The timeline's activity line by Haiku (zpkt.app.ask.gist), with a fake Haiku."""

from __future__ import annotations

import threading
import time
from typing import Any

from zpkt.app.ask.gist import Gists, fallback


def make(ask=None, kind="line"):
    got: list[tuple[str, dict[str, Any]]] = []
    asked: list[str] = []

    def fake(prompt: str) -> str:
        asked.append(prompt)
        return ask(prompt) if ask else f"line {len(asked)}"

    g = Gists(lambda sid, e: got.append((sid, e)), lambda sid: kind, fake)
    return g, got, asked


def wait(cond, s=3.0):
    end = time.monotonic() + s
    while not cond() and time.monotonic() < end:
        time.sleep(0.01)
    assert cond()


def test_thought_paragraphs_tools_and_results_get_lines_messages_do_not():
    g, got, asked = make()
    g.tap("s", {"type": "prompt", "text": "Shift so synth is at start\n\n[timeline: x]"})
    g.tap("s", {"type": "thought", "content": "I'm checking which clips", "delta": True})
    g.tap("s", {"type": "thought", "content": " move.\n\nNext", "delta": True})
    wait(lambda: len(got) == 1)
    g.tap("s", {"type": "message", "role": "assistant", "content": "All clips moved.", "delta": True})
    wait(lambda: len(asked) == 2)  # the paragraph "Next" ended when the message began
    assert "Anthony asked: Shift so synth is at start\n" in asked[0] and "[timeline" not in asked[0]
    assert "The agent thinks: I'm checking which clips move." in asked[0]
    assert "The agent thinks: Next" in asked[1] and "Recent lines, oldest first:\n- line 1" in asked[1]
    g.tap("s", {"type": "tool_use", "tool_name": "mcp__zpkt__propose_live", "parameters": {"why": "Move left"}})
    wait(lambda: len(asked) == 3)
    assert "The agent last told him: All clips moved." in asked[2] and '"why": "Move left"' in asked[2]
    assert [e["type"] for _, e in got] == ["gist"] * 3 and got[0][1]["text"] == "line 1"


def test_the_newest_item_wins_and_a_late_line_after_the_turn_is_dropped():
    gate = threading.Event()
    g, got, asked = make(ask=lambda p: (gate.wait(3), "slow")[1])
    g.tap("s", {"type": "prompt", "text": "go"})
    g.tap("s", {"type": "tool_use", "tool_name": "a", "parameters": {"why": "first"}})
    wait(lambda: len(asked) == 1)
    for k in range(5):  # Haiku is busy: only the last of these is asked
        g.tap("s", {"type": "tool_use", "tool_name": "a", "parameters": {"why": f"item {k}"}})
    gate.set()
    wait(lambda: len(asked) == 2)
    assert "item 4" in asked[1]
    g.tap("s", {"type": "run_end", "code": 0})
    time.sleep(0.1)
    assert len(got) == 1  # "slow" twice: the same line once; the second came after the end anyway


def test_other_kinds_and_skip_and_failures():
    g, got, asked = make(kind="normal")
    g.tap("s", {"type": "prompt", "text": "hi"})
    g.tap("s", {"type": "tool_use", "tool_name": "a", "parameters": {}})
    time.sleep(0.1)
    assert not asked and not got

    g, got, _ = make(ask=lambda p: "SKIP")
    g.tap("s", {"type": "prompt", "text": "hi"})
    g.tap("s", {"type": "tool_use", "tool_name": "a", "parameters": {}})
    time.sleep(0.1)
    assert not got

    def boom(p: str) -> str:
        raise RuntimeError("no login")

    g, got, _ = make(ask=boom)
    g.tap("s", {"type": "prompt", "text": "hi"})
    g.tap("s", {"type": "tool_use", "tool_name": "a", "parameters": {"why": "Keep only the third synth clip"}})
    wait(lambda: len(got) == 1)
    assert got[0][1]["text"] == "Keep only the third synth clip"
    assert fallback({"type": "thought", "content": "word " * 30}).endswith("…")
