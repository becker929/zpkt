"""A call that lost its reply may still run in Live: the next call waits for Live to answer before anything is sent."""

from __future__ import annotations

import pytest

from zpkt.ableton_live.transport import LOST, LiveError, McpResult, Transport
from zpkt.app.connections import LiveBusy, LiveConnections


class Scripted(Transport):
    def __init__(self, replies: list[McpResult]) -> None:
        self.replies, self.sent = replies, []

    def execute(self, code: str) -> McpResult:
        self.sent.append(code)
        return self.replies.pop(0)


def _conn(replies: list[McpResult], wait: float = 2.0) -> tuple[LiveConnections, Scripted]:
    live = Scripted(replies)
    conn = LiveConnections(live)
    now = [0.0]
    conn.clock = lambda: now[0]

    def sleep(s: float) -> None:
        now[0] += s

    conn.sleep = sleep
    conn.settle_wait_s = wait
    return conn, live


def test_a_lost_reply_says_the_state_is_unknown_and_the_next_call_probes_first() -> None:
    conn, live = _conn(
        [
            McpResult(status="error", error=f"{LOST}: no reply in 10 s; the code may still run"),
            McpResult(status="error", error="Live is busy"),  # the probe, still busy
            McpResult(status="ok", result=1),  # the probe again: Live answers
            McpResult(status="ok", result="tracks"),
        ]
    )
    with pytest.raises(LiveError, match="unknown"):
        conn.run("song.tracks[0].mute = True")
    assert conn.unknown is not None
    assert conn.run("result = 'tracks'") == "tracks"
    assert live.sent[1:3] == ["result = 1", "result = 1"] and conn.unknown is None


def test_live_that_never_answers_refuses_everything_without_sending_it() -> None:
    timed_out = McpResult(status="error", error="Timed out after 12s", warning="the code may still be running")
    conn, live = _conn([timed_out] + [McpResult(status="error", error="no")] * 10, wait=2.0)
    res = conn.execute("song.tempo = 124")
    assert res.status == "error" and "unknown" in (res.error or "")
    with pytest.raises(LiveBusy, match="state is unknown"):
        conn.run("song.tempo = 125")
    assert "song.tempo = 125" not in live.sent


def test_an_ordinary_error_does_not_hold_live() -> None:
    conn, _ = _conn(
        [McpResult(status="error", error="AttributeError: no such track"), McpResult(status="ok", result=2)]
    )
    with pytest.raises(LiveError):
        conn.run("song.tracks[99]")
    assert conn.unknown is None and conn.run("result = 2") == 2
