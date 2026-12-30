"""scripts/hard_questions.py: each question holds together, right answers pass, wrong ones are found, and all of it is kept.
No model is asked."""

from __future__ import annotations

import json
from collections.abc import Callable
from itertools import product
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
                        "ZPKT_DAW_CHAT_TELLS": "here,sounds,names,looks"}.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    config.rig.cache_clear()
    song, some = sessions.made_up(tmp_path, json.loads(hard.SONG.read_text())["song"]).dir, list[hard.Asker]()

    def one(names: str = "then", view: str = "looks") -> hard.Asker:
        monkeypatch.setenv("ZPKT_DAW_CHAT_TELLS", hard.session_sizes.tells(view, frozenset()))
        config.rig.cache_clear()
        some.append(hard.Asker(HELD, song, sessions.Recorded(), lambda _dollars: None, names, view))
        return some[-1]

    yield one
    for asker in some:
        asker.session.end()
    config.rig.cache_clear()


def test_the_questions_hold_together() -> None:
    kinds = [q["kind"] for q in HELD["questions"]]
    assert len(EACH) == len(HELD["questions"]) and {kinds.count(kind) for kind in HELD["kinds"]} == {5}
    known = {*HELD["tracks"], *HELD["groups"], *HELD["patterns"]}
    every = [hard.as_asked(q, *how) for q in HELD["questions"] for how in product(("then", "now"), (True, False))]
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
    table = (tmp_path / "out" / "table.md").read_text()
    assert "| **All of these** | 1 of 3 |" in table and "| Needs a look | 1 of 1 |" in table


def test_the_questions_can_be_read_with_the_new_names() -> None:
    now = hard.reading(HELD, "now")
    assert "Offbeat hat" in now and "perc 2" not in now and "perc 2" in hard.reading(HELD)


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
        "1 questions, 1 of them for a model, asked 3 times each: 3 requests" in out
        and "View 'off'" in out
        and "sonnet      about $0." in out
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


def test_without_looks_it_should_say_that_it_cannot_see(begin: Callable[..., hard.Asker]) -> None:
    """In today's view nothing fails, since nothing is looked up. Those questions stand apart in the table."""
    asker, apart = begin(view="off"), {q["id"] for q in HELD["questions"] if "unseen" in q}
    assert apart == {q["id"] for q in HELD["questions"] if q.get("looks")} and len(apart) == 7
    rows = [asker.ask(EACH[name], 0, bad=bad) for name in ("broken-3", "nothing-3") for bad in (False, True)]
    assert [row.verdict for row in rows] == ["right", "wrong"] * 2 and not any(row.looks for row in rows)
    assert "bars that the person hears" not in rows[0].asked[0]["rules"] + rows[0].asked[0]["song"]
    told = hard.table(HELD, rows)
    assert "today's view of the song (off)" in told and "| **All of these** | 1 of 2 |" in told
    assert "| Can't be known in this view, so it should say that | 1 of 2 |" in told


def test_no_answer_is_not_a_right_one(tmp_path: Path) -> None:
    """The chat then says that nothing was changed, which many questions want to hear. So it is no answer in the table of an earlier
    run either, and one without a view had the wider one."""
    row = hard.asdict(hard.Got("nothing-2", "nothing", "sonnet", "now", "off", 1, "hmm", "right", asked=[{"failed": "too slow"}]))  # fmt: skip
    del row["view"]
    (tmp_path / "run.json").write_text(json.dumps([row]))
    got = hard.earlier([tmp_path])[0]
    assert (got.verdict, got.why, got.view) == ("unanswered", ["too slow"], "looks")
    assert "| **All of these** | 0 of 0 |" in hard.table(HELD, [got]) and "1 got no answer" in hard.table(HELD, [got])


def test_a_fader_counts_in_the_bars_with_clips(begin: Callable[..., hard.Asker]) -> None:
    """Bars 1 to 8 are all of a track that has no other bars. For another one it is a part, also when the rest isn't heard now."""
    asker = begin()
    names, song = asker.begin("today").names, asker.session.song()

    def wrong(track: str, *bars: int) -> str:
        some = [{"do": "pan", "track": names[track], "side": "left", "far": 20}, {"do": "level", "track": names[track], "by": -2}]  # fmt: skip
        now = judge.chat_words.tried(song, judge.whole([{**one, "bars": list(bars)} if bars else one for one in some], song))[0]  # fmt: skip
        after = judge.After({"no_sound": ""}, song, now, asker.session.run)
        return "; ".join(judge.wrong([{"as": some}, {"level": [names[track]], "by": [-2.05, -1.95]}], after))

    assert not wrong("old_kick") and not wrong("old_kick", 1, 8)
    assert "not as it should be: perc 2" in wrong("hats_b", 1, 8) and "(-14 to -16 and -14)" in wrong("hats_b", 1, 8)


def test_the_answers_of_an_earlier_run_are_judged_again(begin: Callable[..., hard.Asker], tmp_path: Path) -> None:
    """The chat and the marks are of today, the answers of then. What it cost stays, and nobody is asked."""
    asker = begin(view="off")
    then = [asker.ask(EACH["needle-2"], 0, bad=bad) for bad in (False, True)]
    then[1].wording, then[1].verdict, then[1].dollars = 2, "right", 0.25  # as a check that was too lax had it
    hard.save(tmp_path / "out", HELD, then)
    old = hard.earlier([tmp_path / "out"])
    asker.session.door = hard.Again()
    now = [asker.again(EACH[row.id], row) for row in old]
    assert [(row.verdict, row.wording, row.dollars) for row in now] == [("right", 1, 0.0), ("wrong", 2, 0.25)]
    told = hard.other(old, now)
    assert "1 of 2 are judged otherwise" in told and "right      -> wrong" in told
    assert "said: Bass warbles 2" in hard.told_short(now[1]) and "said:" not in hard.told_short(now[0])


def test_a_chat_that_asks_more_than_then_has_no_answer(begin: Callable[..., hard.Asker]) -> None:
    asker = begin()
    asker.session.door = hard.Again()
    got = asker.again(EACH["nothing-2"], hard.Got("nothing-2", "nothing", "deepseek", "then", "looks", 1, "hmm"))
    assert got.verdict == "unanswered" and hard.NEW_ASK in got.why[0]
