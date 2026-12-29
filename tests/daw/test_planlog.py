"""zpkt.daw.asked, planlog and locked: a message with its plan, its edits and what became of them. All of it is invented."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from scripts.score_plain_edits import ASKS, made_up

from zpkt.ableton_live import config
from zpkt.daw import asked, cli, examples, locked, planlog, runs, say
from zpkt.daw.model import Project, ProjectError

SESSION = "11111111-2222-3333-4444-555555555555"
T0 = 1_798_000_000.0


@pytest.fixture
def song(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setenv("ZPKT_EDIT_MODEL_SHADOW", "true")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("ZPKT_APP_SESSION", "GEMINI_CLI"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION)
    config.rig.cache_clear()
    answer = json.dumps({"edits": [{"do": "level", "track": "Hats", "by": -3}]})
    monkeypatch.setattr(say, "the_rigs", lambda *_a, **_k: lambda *_: answer)
    project = made_up(json.loads(ASKS.read_text())["song"], tmp_path / "asks")
    project.save()
    runs.register(project)
    return project


def says(text: str, ident: str, n: int, session: str = SESSION, **more: Any) -> None:
    """The person types a message in Claude Code, and it answers with a tool."""
    file = Path.home() / f".claude/projects/-Users-me-zpkt/{session}.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    row = {"type": "user", "uuid": ident, "timestamp": T0 + n, "message": {"content": text}, **more}
    tool = {
        "type": "user",
        "uuid": f"t{ident}",
        "timestamp": T0 + n,
        "message": {"content": [{"type": "tool_result", "content": "user"}]},
    }
    with file.open("a") as f:
        f.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in (row, tool))


def run(*argv: str) -> None:
    with pytest.raises(SystemExit) as end:
        cli.main(list(argv))
    assert not end.value.code


def test_all_that_came_from_a_message_is_one_record(song: Project) -> None:
    says("hi there", "m0", 0)
    says("The drop doesn't hit. Hats are all over it, mail me at a@b.co", "m1", 1)
    run("set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    run("set", "asks", "Kick.volume=-1dB", "--prompt", "raise the kick a little")
    (one,) = planlog.records()
    assert one["words"] == "The drop doesn't hit. Hats are all over it, mail me at [removed]" and one["by"] == "person"
    assert one["earlier"] == ["hi there"] and one["id"] == f"claude code/{SESSION}/m1"
    (plan,) = one["plans"]
    assert [s["text"] for s in plan["steps"]] == ["lower the hats by 3 dB", "raise the kick a little"]
    assert plan["steps"][0]["lines"] == ["Hats.volume=-9dB"] and plan["shown"] is False
    (state,) = one["songs"]  # once, as it was before the first of them
    assert state["last_edits"] == [] and state["state"]["bars"] == 96
    hats = next(t for t in state["state"]["tracks"] if t["name"] == "Hats")
    assert hats["role"] == "hats" and hats["plays"] and hats["db"] != -9
    assert [c["fate"]["what"] for c in one["calls"]] == ["in the song", "in the song"]
    assert "whether the person kept it" in one["unknown"] and "the next words" in one["unknown"]
    file = runs.home() / "plans/log.jsonl"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600 and stat.S_IMODE(file.parent.stat().st_mode) == 0o700


def test_what_became_of_an_edit_and_how_that_is_known(song: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    says("hats down", "m1", 1)
    run("set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    says("less than that", "m2", 2)
    run("set", "asks", "Hats.volume=-7dB", "--prompt", "lower the hats by 1 dB")
    first, second = planlog.records()
    assert first["calls"][0]["fate"]["what"] == "replaced" and first["next_words"] == "less than that"
    assert (
        second["songs"][0]["last_edits"] == ["Hats.volume=-9dB"] and second["calls"][0]["fate"]["what"] == "in the song"
    )

    monkeypatch.setattr(cli, "_again", lambda project, keep_edits: _without_edits(project))
    run("set", "asks", "--clear")  # needs no prompt, and is written down all the same
    second = planlog.records()[1]
    assert second["calls"][0]["fate"]["what"] == "undone" and "dropped" in second["calls"][0]["fate"]["how"]

    planlog.verdict(second["calls"][0]["id"], "kept", "person", "a tap on Keep")  # the person's word goes first
    second = planlog.records()[1]
    assert second["calls"][0]["fate"]["what"] == "kept" and "whether the person kept it" not in second["unknown"]


def _without_edits(project: Project) -> Project:
    project.data["edits"] = []
    project.save()
    return project


def test_an_edit_that_vanished_is_undone_by_nobody_knows_whom(song: Project) -> None:
    says("hats down", "m1", 1)
    run("set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    _without_edits(Project.load(song.dir))
    run("set", "asks", "Clap.volume=-9dB", "--prompt", "lower the clap by 3 dB")
    fate = planlog.records()[0]["calls"][0]["fate"]
    assert (fate["what"], fate["by"]) == ("undone", "nobody knows")


def test_without_a_transcript_the_message_is_unknown_and_nothing_is_guessed(
    song: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    run("set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "../../etc/passwd")
    run("set", "asks", "Clap.volume=-9dB", "--prompt", "lower the clap by 3 dB")
    rows = planlog.records()
    assert [r["words"] for r in rows] == [None, None] and all("the message" in r["unknown"] for r in rows)
    assert len({r["id"] for r in rows}) == 2 and planlog.to_learn_from() == []


def test_a_programs_message_is_not_the_persons(song: Project) -> None:
    says("run the benchmark, token abc", "m1", 1, origin={"kind": "peer"})
    run("set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    (one,) = planlog.records()
    assert one["by"] == "program" and not one["words"] and planlog.to_learn_from() == []


def test_the_apps_chat_and_gemini_are_found_too(song: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    chat = config.rig().ask_dir / "sessions" / f"{SESSION}.jsonl"
    chat.parent.mkdir(parents=True)
    chat.write_text('{"type":"prompt","seq":4,"t":1798000000000,"text":"more air"}\n{"type":"done"}\n')
    where = asked.place(app_session=SESSION)
    assert where and (asked.now(where) or {})["words"] == "more air"

    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    monkeypatch.setenv("GEMINI_CLI", "1")
    chats = Path.home() / ".gemini/tmp/abc/chats"
    chats.mkdir(parents=True)
    call = {"id": "c", "args": {"command": 'zpkt daw set asks x --prompt "lower the \\"hats\\""'}}
    (chats / "session-1.jsonl").write_text(
        json.dumps({"type": "user", "id": "g1", "timestamp": T0, "content": "hats!"})
        + "\n"
        + json.dumps({"toolCalls": [call]})
        + "\n"
    )
    (chats / "session-2.jsonl").write_text(json.dumps({"type": "user", "id": "g2", "content": "zpkt?"}) + "\n")
    where = asked.place(["lower the hats"])
    assert where is None  # in no chat word for word
    where = asked.place(["lower the"])
    assert where and where.session == "session-1" and (asked.now(where) or {})["words"] == "hats!"


def test_a_long_transcript_is_read_from_its_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "x.jsonl"
    lines = [f"{n} {'é' * (n % 700)}" for n in range(6000)]
    file.write_text("\n".join(lines))
    assert [b.decode() for b in asked._backwards(file)] == lines[::-1]
    monkeypatch.setattr(asked, "FAR", 1000)
    assert 0 < len(list(asked._backwards(file))) < 5


STEPS = [
    {"text": "Lower the Hats by 2 dB", "edits": [{"do": "level", "track": "Hats", "by": -2}]},
    {"text": "Add a riser", "open": "zpkt daw has no edit for this yet"},
    {"text": "Raise the Kick by 1 dB", "edits": [{"do": "level", "track": "Kick", "by": 1}]},
]


def test_a_plan_a_change_a_pick_and_a_verdict(song: Project) -> None:
    ident = planlog.plan("m", "planner", STEPS, shown=True, name="some model")
    turned_down = planlog.plan("m", "planner", STEPS[:1], shown=True)
    now = planlog.change(ident, [
        {"do": "number", "step": "s1", "edit": 0, "field": "by", "to": -3}, {"do": "move", "step": "s3", "at": 0},
        {"do": "remove", "step": "s2"}, {"do": "add", "step": {"text": "Mute the Clap"}, "at": 9}, {"do": "off", "step": "s1"},
    ])  # fmt: skip
    assert [s["text"] for s in now] == ["Raise the Kick by 1 dB", "Lower the Hats by 3 dB", "Mute the Clap"]
    assert now[1]["edits"][0]["by"] == -3 and now[1]["off"]
    again = planlog.change(ident, [{"do": "on", "step": "s1"}, {"do": "word", "step": "s1", "to": "Mute the Hats"}])
    assert "off" not in again[1] and again[1]["edits"] == []
    planlog.pick("m", [{"id": ident, "gain_db": -0.4}, {"id": "as it was"}], None)
    planlog.verdict(turned_down, "wrong idea", "person", "a tap on Wrong idea")
    (one,) = planlog.records()
    assert [p["id"] for p in one["plans"]] == [ident, turned_down] and one["plans"][0]["steps"][0]["edits"][0][
        "by"
    ] == -2
    ops = one["changes"][0]["ops"]
    assert ops[0]["was"] == -2 and ops[1]["was"] == 2 and ops[2]["was"]["text"] == "Add a riser"
    assert one["picks"][0]["picked"] is None and one["verdicts"][0]["what"] == "wrong idea"


@pytest.mark.parametrize(
    "op", [{"do": "number", "step": "s1", "edit": 0, "field": "track", "to": 3}, {"do": "off", "step": "s9"},
           {"do": "number", "step": "s1", "edit": 0, "field": "by", "to": float("nan")}, {"do": "sing", "step": "s1"}]
)  # fmt: skip
def test_what_cannot_be_done_to_a_step_is_refused(song: Project, op: dict[str, Any]) -> None:
    ident = planlog.plan("m", "planner", STEPS, shown=True)
    with pytest.raises(ProjectError):
        planlog.change(ident, [op])
    assert planlog.records()[0]["changes"] == []


# ---- the locked songs ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("names", "one"),
    [(["AB003 drums", "song_AB003_drums", "/x/ab003 v2.als", "lab_ab003_orig_short", "AB-003"], "ab003"),
     (["Night Drive", "night_drive v3.als", "Night Drive copy 2", "song_night_drive"], "night drive"),
     (["", None], ""), (["song 1"], "song 1")],
)  # fmt: skip
def test_the_names_of_a_song_are_one(names: list[str | None], one: str) -> None:
    assert {locked.key(name) for name in names} == {one}


def test_the_first_pick_leaves_enough_to_learn_from() -> None:
    asks = {f"aa{n:03}": n for n in range(1, 21)}  # 210 asks
    out = locked.chosen(asks)
    behind = sum(n for song, n in asks.items() if out[song])
    assert not out["aa020"] and locked.FIRST <= behind <= sum(asks.values()) / 2
    assert locked.chosen({"one": 40}) == {"one": False} and locked.chosen({}) == {}


def test_a_song_is_chosen_once_and_nothing_learns_from_it(song: Project) -> None:
    asks = {"AB001": 90, "AB002": 30, "AB003": 30}
    first = locked.pick(asks)
    assert locked.pick({"AB001": 1, "AB002": 900}) == first and sum(first.values()) >= 1 and not first["ab001"]
    shut = next(name for name, is_shut in first.items() if is_shut)
    assert locked.side(f"{shut} copy.als") == "test" and locked.side("ab001") == "learn"
    assert locked.side("") == "neither" == locked.side(None)  # it may be about a locked one
    for wrong in (shut, "", None):
        with pytest.raises(locked.Locked):
            locked.guard([{"song": "ab001"}, {"song": wrong}], "a test")
    more = locked.pick(
        {"AB001": 1, "AB002": 60, "AB003": 1, "AB004": 60, "AB005": 70}, again=True
    )  # nothing learned yet
    assert set(more) == {"ab001", "ab002", "ab003", "ab004", "ab005"} and sum(more.values())
    kept = json.loads((locked.home() / "locked.json").read_text())
    assert kept["before"][0]["songs"] == first
    free = next(name for name, is_shut in more.items() if not is_shut)
    assert locked.guard([{"song": free}], "a training") == [{"song": free}]
    with pytest.raises(locked.Locked, match="learned already"):
        locked.pick(asks, again=True)
    assert locked.pick(asks) == more
    (locked.home() / "locked.json").write_text("{")
    with pytest.raises(locked.Locked):  # a list that can't be read lets nothing through
        locked.guard([{"song": "ab001"}], "a test")


def test_what_was_approved_leaves_the_training_when_its_song_is_locked(song: Project) -> None:
    rows = [{"t": "2026-12-01T10:00:00+00:00", "session": f"s{n}", "asked": what, "sound": True, "song": name, "edits": []}
            for n, (what, name) in enumerate([("lower the hats by 3 dB", "ab001"), ("mute the kick", "ab002"), ("pan the clap 20% left", "ab001")])]  # fmt: skip
    (runs.home()).mkdir(parents=True, exist_ok=True)
    (runs.home() / "transcripts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    held_before = {i["song"]: i["held_out"] for i in examples.items()}
    for item in examples.queue():
        examples.decide(
            item["id"], "approved", examples.shown(item)["edits"] and [r["edit"] for r in examples.shown(item)["edits"]]
        )
    before = len((examples.home() / "train.jsonl").read_text().splitlines())
    (locked.home() / "locked.json").write_text(json.dumps({"songs": {"ab002": True, "ab001": False}}))
    examples.write()
    after = len((examples.home() / "train.jsonl").read_text().splitlines())
    assert after == before - (not held_before["ab002"])
    assert next(i for i in examples.items() if i["song"] == "ab002")["held_out"]
    assert len(examples._lines(examples.home() / "decisions.jsonl")) == 3  # every answer is there still
    told = locked.counts(rows)
    assert told["asks to test with"] == 1 and told["asks per open song"] == [2] and "ab00" not in str(told)


def test_the_log_is_parted_by_song(song: Project) -> None:
    says("hats down", "m1", 1)
    run("set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    locked.home().joinpath("locked.json").write_text(json.dumps({"songs": {locked.key("asks"): False}}))
    assert len(planlog.to_learn_from()) == 1 and planlog.to_test_with() == []
    locked.home().joinpath("locked.json").write_text(json.dumps({"songs": {locked.key("asks"): True}}))
    assert planlog.to_learn_from() == [] and len(planlog.to_test_with()) == 1
    told = planlog.shape()
    assert told["to test with"] == 1 and "hats" not in str(told)


def test_a_message_that_led_to_no_edit_is_kept_when_it_is_about_music(song: Project) -> None:
    says("hats down", "m1", 1)
    run("set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    says("merge the pull request please", "m2", 2)
    says("write me a new bassline for the drop", "m3", 3)
    says("can you play it from bar 9", "m4", 4)
    says("clap down", "m5", 5)
    run("set", "asks", "Clap.volume=-9dB", "--prompt", "lower the clap by 3 dB")
    rows = {r["words"]: r for r in planlog.records()}
    assert set(rows) == {"hats down", "write me a new bassline for the drop", "can you play it from bar 9", "clap down"}
    asked_for = rows["write me a new bassline for the drop"]
    assert asked_for["led_to"] == "no edit" and asked_for["asks_for_sound"] and asked_for["project"] == "asks"
    assert "why there was no edit" in asked_for["unknown"] and asked_for["next_words"] == "can you play it from bar 9"
    assert not rows["can you play it from bar 9"]["asks_for_sound"] and rows["clap down"]["led_to"] == "edits"
    locked.home().joinpath("locked.json").write_text(json.dumps({"songs": {locked.key("asks"): False}}))
    assert len(planlog.to_learn_from()) == 2  # nobody said yet what the others ask for
    planlog.verdict(asked_for["id"], "not possible yet", "person", "a tap on the page")
    assert len(planlog.to_learn_from()) == 3
    assert planlog.look_up() == 0  # nothing is found twice
    assert planlog.shape()["messages that led to no edit"] == 2
