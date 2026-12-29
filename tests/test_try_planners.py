"""scripts/try_planners.py and zpkt.daw.sheet, with planners that are made up here. No model runs."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from scripts import try_planners as tp

from zpkt.ableton_live import config
from zpkt.daw import sheet
from zpkt.daw.model import ProjectError

DATA = json.loads(tp.DATA.read_text())


@pytest.fixture(autouse=True)
def a_folder_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("ZPKT_DATA_DIR", str(tmp_path / "rig-data"))
    config.rig.cache_clear()
    yield
    config.rig.cache_clear()


def hats(_text: str, _form: dict[str, Any]) -> str:
    """An edit model that always does the same."""
    return '{"edits":[{"do":"level","track":"Hats","by":-2}]}'


def test_every_way_reads_the_same_message_and_only_one_lacks_the_stats() -> None:
    ask = DATA["asks"][0]
    said = {name: tp.messages(arm, ask, DATA) for name, arm in tp.ARMS.items()}
    assert said["small"] == said["large"] and "LUFS" in said["large"][-1]["content"]
    assert "LUFS" not in said["no stats"][-1]["content"] and said["no stats"][:-1] == said["large"][:-1]
    assert (
        said["large"][-1]["content"].endswith(f"MESSAGE: {ask['ask']}")
        and "drop 33 to 64" in said["large"][-1]["content"]
    )
    shown = [m["content"] for m in said["large alone"] if m["role"] == "assistant"]
    assert len(shown) == tp.SHOTS and all(
        json.loads(line) for text in shown for line in text.splitlines() if text != "nothing"
    )
    longest = max(
        sum(len(m["content"]) for m in tp.messages(arm, a, DATA)) for a in DATA["asks"] for arm in tp.ARMS.values()
    )
    assert longest < 8000  # letters: far from the 8,192 tokens of a slot


def test_the_past_examples_can_all_be_made() -> None:
    for row in DATA["past"]:
        assert len(tp.as_edits(row["steps"], DATA["songs"])) == len(row["steps"]), row


def test_a_plan_is_read_and_held_against_the_song() -> None:
    ask, arm = DATA["asks"][0], tp.ARMS["large"]
    says = "<think>1. Mute the Ride?</think>\n1. Lower the Hats by 2 dB\n- Lower the Tuba by 2 dB\n\n"
    got = tp.one_plan(arm, ask, DATA, lambda _said: {"answer": says, "seconds": 1.0}, hats, "")
    assert [s["text"] for s in got["steps"]] == ["Lower the Hats by 2 dB", "Lower the Tuba by 2 dB"]
    assert got["steps"][0]["lines"] == ["Hats.volume=-8dB"] and got["steps"][1]["why"] and not got["all_right"]
    whole = '{"do":"level","track":"Hats","by":-9}\n{"do":"mute","track":"Kick","bars":[300,301]}\nnot json'
    got = tp.one_plan(tp.ARMS["large alone"], ask, DATA, lambda _said: {"answer": whole, "seconds": 1.0}, hats, "")
    assert ["lines" in s for s in got["steps"]] == [True, False, False] and got["too_much"]
    assert tp.lines_of("<think>for ever and ever") == [] and tp.lines_of("Nothing") == []


def made(texts: list[str]) -> dict[str, Any]:
    steps = [{"text": text, "lines": ["x"]} for text in texts]
    return {"steps": steps, "all_right": True, "too_much": False, "said_nothing": False, "seconds": 1.0, "edits_s": 0.1}


def test_the_sheet_is_blind_short_and_counted() -> None:
    n = len(DATA["asks"])
    plans = {
        "small": [made(["a"])] * n,
        "large": [made(["b"])] * n,
        "large alone": [made(["b"])] * n,
        "no stats": [made([])] * n,
    }
    plans["small"] = [*plans["small"][:-1], made(["b"])]
    rows = tp.sheet_of(plans, DATA)
    assert len(rows) == n and [r["song"] for r in rows[:3]] == list(DATA["songs"])
    assert len(rows[0]["options"]) == 3 and len(rows[-1]["options"]) >= 2  # equal plans are shown once
    sheet.make("planners", "Which?", rows, 2)
    state = sheet.state()
    assert "large" not in json.dumps(state) and "whose" not in json.dumps(state)
    for _ in range(2):
        row = sheet.state()["row"]
        sheet.answer(row["id"], [row["options"].index(["b"])])
    assert sheet.state()["rest"] and sheet.state()["left"] == n - 2
    with pytest.raises(ProjectError):
        sheet.answer(state["row"]["id"], [])  # it has an answer
    with pytest.raises(ProjectError):
        sheet.answer(sheet.state()["row"]["id"], [7])
    given = sheet.answers("planners")
    assert [set(row["good"]) for row in given] == [{"large", "large alone"}] * 2
    assert tp.better(given, "large", "small") == (2, 0, 0.5) and "can't tell" in tp.scored(given)
    sheet.undo()
    assert len(sheet.answers("planners")) == 1 and not sheet.state()["rest"]
    sheet.make("planners", "Which?", rows, 2)
    assert sheet.answers("planners") == []  # another sheet: its answers are its own
    for name in ("sheet.json", "sheet-answers.jsonl"):
        assert stat.S_IMODE((sheet.home() / name).stat().st_mode) == 0o600


def test_the_table_of_what_a_program_can_judge() -> None:
    told = tp.table({"small": [made(["a", "b"]), {**made([]), "all_right": False, "said_nothing": True}]})
    assert "1 of 2" in told and "2 of 2" in told and "1.1 / 1.1" in told
