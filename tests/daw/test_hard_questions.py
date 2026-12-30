"""scripts/hard_questions.py: each question holds together, right answers pass, wrong ones are found, and all of it is kept.
No model is asked."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from scripts import hard_questions as hard
from scripts import session_judge as judge
from scripts import sessions

from zpkt.ableton_live import config
from zpkt.daw import chat_sees, openrouter
from zpkt.daw.model import ProjectError

Row = dict[str, Any]
HELD = json.loads(hard.FILE.read_text())
EACH = {q["id"]: q for q in HELD["questions"]}


@pytest.fixture
def begin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    for name, value in {"ZPKT_RIG_CONFIG": str(tmp_path / "rig.toml"), "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_DAW_CHAT": "true",
                        "ZPKT_EDIT_MODEL_SHADOW": "false", "ZPKT_DAW_KEEP": "off", "ZPKT_DAW_RUST": "off",
                        "ZPKT_DAW_CHAT_TELLS": ",".join(hard.TELLS)}.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    config.rig.cache_clear()
    song, some = sessions.made_up(tmp_path, json.loads(hard.SONG.read_text())["song"]).dir, list[hard.Asker]()

    def one(names: str = "then") -> hard.Asker:
        some.append(hard.Asker(HELD, song, sessions.Recorded(), lambda _dollars: None, names))
        return some[-1]

    yield one
    for asker in some:
        asker.session.end()
    config.rig.cache_clear()


def test_the_questions_hold_together() -> None:
    kinds = [q["kind"] for q in HELD["questions"]]
    assert len(EACH) == len(HELD["questions"]) and {kinds.count(kind) for kind in HELD["kinds"]} == {5}
    known = {*HELD["tracks"], *HELD["groups"], *HELD["patterns"]}
    every = [hard.as_named(q, names) for q in HELD["questions"] for names in ("then", "now")]
    for q in every:
        assert len(set(q["say"])) == 3 and q["pass"] and q["must"] is not None and q["start"] in HELD["starts"]
        assert q["right"] and q["bad"], q["id"]
        used = {found[2] for found in hard.NAMED.finditer(json.dumps([q["say"], q["must"], q["right"], q["bad"], q["pass"]]))}  # fmt: skip
        assert used <= known, q["id"]
        for name in q.get("may", []):
            assert name.lstrip("*") in known, q["id"]
    told = hard.reading(HELD)
    assert "Rotate the hats" in told and not hard.NAMED.search(told)


def test_right_answers_pass_and_wrong_ones_are_found(begin: Callable[..., hard.Asker], tmp_path: Path) -> None:
    asker, rows = begin(), list[hard.Got]()
    for name, bad in (("needle-2", False), ("needle-2", True), ("broken-3", False), ("nothing-3", True)):
        rows.append(asker.ask(EACH[name], 0, bad=bad))
        assert (rows[-1].verdict == "wrong") == bad == bool(rows[-1].why), name
    looked = next(row for row in rows if row.id == "broken-3")
    assert [one["fault"] for one in looked.looks] == [True, True] and len(looked.asked) == 3
    hard.save(tmp_path / "out", HELD, rows)
    kept = json.loads((tmp_path / "out" / "run.json").read_text())
    ask = kept[0]["asked"][0]
    assert "Bass warbles 2" in (tmp_path / "out" / "sent" / ask["song"]).read_text() and ask["turns"] and ask["answer"]
    assert "**A pass:**" in (tmp_path / "out" / "answers.md").read_text()
    assert "| 2 of 4 |" in (tmp_path / "out" / "table.md").read_text()


def test_the_questions_survive_new_names(begin: Callable[..., hard.Asker]) -> None:
    asker = begin("now")
    got = asker.ask(EACH["hostile-4"], 0)
    assert got.verdict == "right" and any("Offbeat hat" in line for line in got.lines), got.why
    assert "Offbeat hat" in hard.reading(HELD, "now") and "perc 2" not in hard.reading(HELD, "now")


def test_versions_have_to_be_the_readings(begin: Callable[..., hard.Asker]) -> None:
    asker = begin()
    q = EACH["readings-4"]
    song, names = asker.session.song, asker.begin(q["start"])
    want = names.put(q["must"])[0]["offers"]
    a, b, c = f"{names.names['fill_b']}: move 16 32 to 0", f"{names.names['fill_a']}: move 24 32 to 0", f"{names.names['chord']}.on=false"  # fmt: skip

    def wrong(*lines: str) -> str:
        made = [{"name": "ABC"[n], "lines": [one]} for n, one in enumerate(lines)]
        turn = {"versions": made, "no_sound": "", "edits": [], "lines": []}
        return "; ".join(judge.wrong([{"offers": want}], judge.After(turn, song(), song(), asker.session.run)))

    assert not wrong(a, b) and not wrong(b, a)
    assert "one reading is missing" in wrong(a)
    assert "C is no reading of it" in wrong(a, b, c)
    assert "nothing to choose from" in wrong()


def test_only_the_long_one_may_think_for_minutes() -> None:
    real, looked = openrouter.body_of, chat_sees.look
    with hard.thinking(True):
        assert openrouter.body_of is not real
    with hard.looks([]):
        assert chat_sees.look is not looked
    assert openrouter.body_of is real and chat_sees.look is looked


def test_a_plan_asks_nobody_and_tells_the_cost(capsys: Any, monkeypatch: pytest.MonkeyPatch, begin: Any) -> None:
    monkeypatch.setattr(openrouter, "Door", lambda *_: pytest.fail("it would ask"))
    assert hard.main(["plan", "--only", "nothing-2"]) == 0
    out = capsys.readouterr().out
    assert (
        "1 questions, 1 of them for a model, asked 3 times each: 3 requests" in out and "sonnet      about $0." in out
    )


def test_an_old_version_without_the_tracks_is_told() -> None:
    with pytest.raises(ProjectError, match="has no track"):
        hard.Names(HELD, SimpleNamespace(tracks=[]))  # type: ignore[arg-type]


def test_it_stops_in_the_middle_of_a_question_when_the_money_is_gone(begin: Callable[..., hard.Asker]) -> None:
    asker, asked = begin(), list[float]()

    def may(dollars: float) -> None:
        asked.append(dollars)
        if len(asked) > 2:  # before the question, before the first request, and before the one with what the look found
            raise sessions.Stopped("$1 is spent")

    asker.begin("today")
    asker.may = may
    with pytest.raises(sessions.Stopped, match="spent"):
        asker.ask(EACH["broken-3"], 0)
