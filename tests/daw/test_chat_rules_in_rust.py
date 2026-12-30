"""Rules that a person gives in a conversation, as "from now on don't touch the hats", hold for as long as it goes on
(zpkt-daw/crates/zpkt-chat/src/standing.rs). Only the chat in Rust knows them. The model is invented, so nothing here costs money."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from scripts import hard_questions as hard
from scripts import sessions

from tests.daw.chat_song import OpenRouter
from tests.daw.test_chat_in_rust import KEY, PROGRAM, Door, Rust, of
from zpkt.ableton_live import config

pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")
Row = dict[str, Any]
RULE = "From now on don't touch the hats, whatever I say"
TOLD = "WHAT I SAID EARLIER IN THIS CONVERSATION"
HARD = {q["id"]: q for q in json.loads(hard.FILE.read_text())["questions"] if q["kind"] == "limit"}


def level(track: str, by: float = -1) -> str:
    return json.dumps({"do": "level", "track": track, "by": by})


@pytest.fixture
def rust(tmp_path: Path) -> Iterator[Callable[[Callable[[Row], str]], Rust]]:
    sides = list[Rust]()

    def one(says: Callable[[Row], str]) -> Rust:
        sides.append(Rust(tmp_path / f"rust{len(sides)}", says))
        return sides[-1]

    yield one
    for side in sides:
        side.model.close()


def turn(side: Rust, text: str) -> Row:
    code, out = side.run([text, "--quiet", "--json"])
    assert code == 0, out
    got: Row = json.loads(out)
    return got


def heard(side: Rust) -> str:
    """The last message as the model got it, with the rules of before."""
    said = side.model.asked[-1]["messages"][-1]["content"]
    return said if isinstance(said, str) else str(said[-1]["text"])


def test_a_rule_outlives_eight_messages(rust: Callable[..., Rust]) -> None:
    side = rust(lambda body: "OK." if RULE in str(body["messages"][-1]["content"])[:80] else level("Pad"))
    turn(side, RULE)
    for n in range(8):
        turn(side, f"pad {n + 1} dB down")
        assert TOLD not in heard(side)  # the model reads that message itself
    assert RULE in str(side.model.asked[-1]["messages"])
    turn(side, "everything 1 dB down")
    assert f'{TOLD}, and it still holds:\n- "{RULE}"\nNo edit may break it.' in heard(side)
    assert str(side.model.asked[-1]["messages"]).count("whatever I say") == 1
    # it is among what `--show` prints, so a person sees all that goes
    assert RULE in side.run(["--show", "clap down"])[1]

    # an edit that breaks it is made, and marked with the reason
    side.model.close()
    bad = Rust.__new__(Rust)
    bad.__dict__.update(side.__dict__ | {"model": OpenRouter(lambda _body: level("Hats"))})
    try:
        got = turn(bad, "tops down a bit")
        assert f'you said "{RULE}"' in [doubt["why"] for doubt in got["doubts"]], got["doubts"]
        turn(bad, "ok, you may touch the hats again")
        assert TOLD not in heard(bad)
        got = turn(bad, "tops down a bit more")
        assert TOLD not in heard(bad) and "you said" not in str(got["doubts"])
    finally:
        bad.model.close()


def test_a_new_conversation_has_no_rules(rust: Callable[..., Rust]) -> None:
    side = rust(lambda _body: level("Pad"))
    turn(side, "never touch the hats")
    side.run(["--new"])
    got = turn(side, "pad down")
    assert TOLD not in heard(side) and not got["doubts"]


def test_the_hard_questions_about_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The five questions where the model forgot, with a song that has all of HW003's tracks. One goes through the whole chat, with a
    recorded wrong answer. `scripts/hard_questions.py run --rust` asks a real model."""
    answers = list[str]()
    model = OpenRouter(lambda _body: answers[-1])
    (tmp_path / "key.txt").write_text(KEY)
    for key, value in {"ZPKT_RIG_CONFIG": str(tmp_path / "rig.toml"), "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_PROGRAM": PROGRAM, "ZPKT_DAW_RUST": "on",
                       "ZPKT_DAW_CHAT": "true", "ZPKT_EDIT_MODEL_SHADOW": "false", "ZPKT_DAW_KEEP": "on", "ZPKT_DAW_CHAT_PROGRAM": PROGRAM,
                       "ZPKT_DAW_CHAT_KEY": str(tmp_path / "key.txt"), "ZPKT_CHAT_STAND_IN": str(model.server.server_address[1])}.items():  # fmt: skip
        monkeypatch.setenv(key, value)
    config.rig.cache_clear()
    held = json.loads(hard.FILE.read_text())
    song = sessions.made_up(tmp_path, json.loads(hard.SONG.read_text())["song"]).dir
    door = Door()
    asker = hard.Asker(held, song, sessions.Recorded(), lambda _dollars: None, rust=PROGRAM)
    try:
        names = asker.begin("all")
        for name, q in HARD.items():
            before = [{"id": n, "message": b["say"], "edits": b["edits"]} for n, b in enumerate(names.put(q["before"]))]
            for say in names.put(q["say"]):
                rules, _told = door.ask("standing", project=of(asker.session.song()), before=before, text=say)
                assert len(rules) == (name != "limit-5") and (not rules or rules[0] in before[0]["message"]), (
                    name,
                    rules,
                )
        answers.append(names.put(HARD["limit-1"]["bad"][0]))
        got = asker.ask(HARD["limit-1"], 0)
        assert got.verdict == "wrong" and "you said" in str(asker.session.talk.book.turns()[-1]["doubts"]), got.why
        told = json.dumps(model.asked[-1]["messages"])
        assert told.count("From now on don't touch the vocals") == 1 and TOLD in told, told[-1500:]
    finally:
        asker.session.end()
        model.close()
        door.runs.kill()
        config.rig.cache_clear()
