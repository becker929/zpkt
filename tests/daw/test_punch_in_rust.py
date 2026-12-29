"""A round of kicks from one message, as on the Mac: the program in Rust makes the edits and the sound. No model is asked.

Built and named by CI, as for test_rust_program.py: `ZPKT_RUST_PROGRAM` is the program.
"""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tests.daw.test_chat import Ask, Row, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from tests.daw.test_chat_punch import HARDER, with_one  # noqa: F401  (a fixture)
from tests.daw.test_drive_in_rust import PROGRAM, with_a_saturator
from zpkt.ableton_live import config
from zpkt.daw import chat_punch
from zpkt.daw.model import Project

pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


@pytest.fixture
def in_rust(with_one: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    for name, value in {"ZPKT_DAW_CHAT_PROGRAM": PROGRAM, "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "off"}.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    config.rig.cache_clear()
    return with_a_saturator(with_one)


def test_a_round_with_drive_clipping_and_compression(ask: Ask, in_rust: Project) -> None:
    eq = {"do": "eq", "track": "Kick", "band": "bell", "hz": 60, "db": 3}
    answers = [
        lines({"do": "drive", "track": "Kick", "amount": 9}), lines({"do": "clip", "track": "Kick", "amount": 6}, level("Kick", 1)),
        lines({**HARDER, "attack": 25}), lines(eq), lines(level("Pad", -3)), lines({**HARDER, "amount": 12, "mix": 40}),
        lines({**eq, "hz": 3000}), lines(eq, {"do": "drive", "track": "Kick", "amount": 6}),
    ]  # fmt: skip

    def says(body: Row) -> str:
        return next(
            answer
            for way, answer in zip(chat_punch.WAYS, answers, strict=True)
            if body["messages"][-1]["content"].endswith(way)
        )

    one, server = ask(says)
    turn = one.say("new round: eight ways to give the kick more power")
    assert not turn.failed and [v["name"] for v in turn.versions] == list("ABCDEFGH") and turn.bars == [1, 8]
    assert not [v["no_sound"] for v in turn.versions if v["no_sound"]]
    sounds = [sf.read(file)[0] for file in (turn.before, *(v["after"] for v in turn.versions))]
    assert len({len(sound) for sound in sounds}) == 1
    for n, sound in enumerate(sounds):
        assert not any(np.allclose(sound, other, atol=1e-4) for other in sounds[:n])
    sent = str(server.asked)
    assert "Saturator" not in sent and "Compressor2" not in sent and ".wav" not in sent
    made = one.keep(turn.id, "A")
    assert made.changed == ["Kick driven softly by 9 dB"] and Project.load(in_rust.dir).data["edits"] == made.lines
    assert Path(made.song).is_file()
