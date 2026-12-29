"""`zpkt daw chat` in Rust by itself, whatever Python's chat has meanwhile. The model is invented, and no Python may start."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tests.daw.chat_song import KEY
from tests.daw.test_chat import level, lines
from tests.daw.test_chat_in_rust import PROGRAM, Rust, by_way
from zpkt.daw.model import Project

pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


@pytest.fixture
def rust(tmp_path: Path) -> Iterator[Rust]:
    one = Rust(
        tmp_path / "rust",
        lambda body: by_way(body) if "YOUR WAY" in str(body["messages"][-1]) else lines(level("Hats", -6, 13, 16)),
    )
    yield one
    one.model.close()


def edits(of: Rust) -> list[str]:
    return list(Project.load(of.song.dir).data.get("edits") or [])


def test_a_message_is_an_edit_that_can_be_heard_and_taken_back(rust: Rust) -> None:
    before = (rust.song.dir / "project.json").read_bytes()
    code, out = rust.run(["--json", "hats down 6 dB in bars 13 to 16"])
    turn = json.loads(out)
    assert code == 0 and turn["changed"] == ["Hats 6 dB quieter in bars 13 to 16"] and turn["bars"] == [13, 17]
    assert edits(rust) == turn["lines"] and not turn["silent"] and turn["louder"] < 0
    old, new = (sf.read(next(rust.folder.rglob(f"1-{name}.wav")))[0] for name in ("before", "after"))
    assert old.shape == new.shape and np.abs(old - new).max() > 0.01
    assert rust.run(["--undo"])[0] == 0 and (rust.song.dir / "project.json").read_bytes() == before
    assert rust.run(["--undo"]) == (1, "there is nothing to take back in this conversation\n")


def test_only_this_leaves(rust: Rust) -> None:
    rust.run(["hats down 6 dB in bars 13 to 16"])
    (body,) = rust.model.asked
    assert set(body) == {"model", "stream", "max_tokens", "reasoning", "messages", "provider"}
    assert body["provider"]["allow_fallbacks"] is False and rust.model.keys == [f"Bearer {KEY}"]
    held = "".join(file.read_text() for file in rust.folder.rglob("*.json*"))
    assert not any(
        word in json.dumps(body) for word in ("Secret name", "private folder", ".wav", str(rust.folder), KEY)
    )
    assert KEY not in held


def test_it_is_off_until_you_turn_it_on_and_shows_what_it_would_send(rust: Rust) -> None:
    rust.env["ZPKT_DAW_CHAT"] = "false"
    code, out = rust.run(["hats down 2 dB"])
    assert code == 1 and "zpkt daw chat is off" in out
    code, out = rust.run(["--show", "hats down 2 dB"])
    assert code == 0 and "Nothing was sent" in out and "Hats (hats): -12 dB" in out
    assert not rust.model.asked and not edits(rust)


def test_it_stops_at_what_it_may_spend_in_a_day(rust: Rust) -> None:
    rust.env["ZPKT_DAW_CHAT_DOLLARS"] = "0.0005"
    assert rust.run(["hats down 6 dB in bars 13 to 16"])[0] == 0  # it costs a tenth of a cent
    code, out = rust.run(["hats down 6 dB in bars 13 to 16"])
    assert code == 1 and "may spend $0.0005" in out and len(rust.model.asked) == 1


def test_a_vague_message_gets_versions_and_one_is_kept(rust: Rust) -> None:
    code, out = rust.run(["make bars 13 to 16 bigger", "--quiet"])
    assert code == 0 and not edits(rust) and all(f"\n{name}: " in out for name in "ABC")
    assert rust.run(["--keep", "b", "--quiet"])[0] == 0 and len(edits(rust)) == 1
    assert rust.run(["--keep", "now", "--quiet"])[0] == 0 and not edits(rust)
