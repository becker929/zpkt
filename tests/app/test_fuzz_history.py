"""The history against a model, with Hypothesis's stateful testing: hands on the controls, the desk's own writes,
undo, redo, going back to a step, and a restart that reads the file again, in any order. Whatever happened, taking
every step back must bring every control to where it started, and redoing them all to where it was; and the echo
Live sends of the desk's own write is never taken for a move.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from zpkt.app import history as H

KEYS = ["A/volume", "B/volume", "C/pan", "Main/volume", "New/send"]  # New/send: not in the baseline
BASE = KEYS[:4]
VALUES = st.integers(0, 20).map(lambda n: n / 20)
START = {k: 0.5 for k in BASE}


def shown(raw: float) -> str:
    return f"{raw:.2f}"


class HistoryMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.tmp = Path(tempfile.mkdtemp())
        self.clock = [1000.0]
        self.live: dict[str, float] = {**START, "New/send": 0.5}
        self.history = self.fresh()
        self.history.baseline({f"0:{i}": {"key": k, "s": shown(v), "r": v} for i, (k, v) in enumerate(START.items())})

    def fresh(self) -> H.History:
        return H.History("S", {k: k for k in KEYS}, self.tmp / "h", self.tmp / "cp", clock=lambda: self.clock[0])

    def apply(self, writes: list[list[Any]]) -> None:
        """The desk writes to Live; Live echoes each value back. An echo is never a new step."""
        for key, raw in writes:
            self.live[key] = raw
        self.clock[0] += 0.05
        for key, raw in writes:
            assert self.history.seen(key, shown(raw), raw) is False, f"the echo of {key} = {raw} made a step"

    @rule(
        key=st.sampled_from(KEYS),
        raw=VALUES,
        who=st.sampled_from(["you", "minilab"]),
        gap=st.sampled_from([0.1, 5, 60]),
    )
    def hand(self, key: str, raw: float, who: str, gap: float) -> None:
        self.clock[0] += gap
        self.live[key] = raw
        self.history.seen(key, shown(raw), raw, who=who)  # type: ignore[arg-type]

    @rule(
        pairs=st.lists(st.tuples(st.sampled_from(KEYS), VALUES), min_size=1, max_size=3),
        who=st.sampled_from(["you", "agent"]),
        group=st.sampled_from([None, "g1", "g2"]),
    )
    def desk_writes(self, pairs: list[tuple[str, float]], who: str, group: str | None) -> None:
        self.clock[0] += 1
        self.history.record([[k, v] for k, v in pairs], who, group)
        last = {}
        for k, v in pairs:
            last[k] = v
        self.apply([[k, v] for k, v in last.items()])

    @rule()
    def undo(self) -> None:
        self.clock[0] += 1
        writes, _ = self.history.undo()
        self.apply(writes)

    @rule()
    def redo(self) -> None:
        self.clock[0] += 1
        writes, _ = self.history.redo()
        self.apply(writes)

    @precondition(lambda self: any(e["k"] != "checkpoint" for e in self.history.entries[: self.history.pos]))
    @rule(data=st.data())
    def back_to_a_step(self, data: st.DataObject) -> None:
        ids = [e["id"] for e in self.history.entries[: self.history.pos] if e["k"] != "checkpoint"]
        writes, _ = self.history.back(data.draw(st.sampled_from(ids)), "you", ())
        self.clock[0] += 1
        self.apply(writes)

    @rule()
    def restart(self) -> None:
        """The app starts again: the history is read from its file; Live still has what it has."""
        before = (self.history.entries, self.history.pos)
        self.history.flush_changes(force=True) if hasattr(self.history, "flush_changes") else None
        self.history = self.fresh()
        self.history.baseline(
            {f"0:{i}": {"key": k, "s": shown(v), "r": v} for i, (k, v) in enumerate(self.live.items()) if k in BASE}
        )
        assert (self.history.entries, self.history.pos) == before

    @invariant()
    def everything_back_and_forth(self) -> None:
        h = self.history
        if len(h.entries) >= H.KEEP:
            return  # the oldest steps are let go: the start cannot be reached
        now = dict(self.live)
        undone = 0
        while True:
            writes, e = h.undo()
            if e is None:
                break
            undone += 1
            self.apply(writes)
        assert {k: self.live[k] for k in BASE} == START, f"after undoing {undone} steps: {self.live}"
        for _ in range(undone):
            writes, e = h.redo()
            assert e is not None
            self.apply(writes)
        assert self.live == now, f"after redoing {undone} steps: {self.live}, was {now}"


HistoryMachine.TestCase.settings = settings(
    max_examples=int(os.environ.get("FUZZ_EXAMPLES", "60")), stateful_step_count=25, deadline=None
)
test_the_history_against_a_model = HistoryMachine.TestCase
