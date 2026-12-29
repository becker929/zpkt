"""scripts/time_agents.py and scripts/agent_doors.py, with a stand-in for the models' makers. Nothing here leaves this machine."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from scripts import agent_asks as made_up
from scripts import agent_doors as doors
from scripts import time_agents as ta

from zpkt.ableton_live import config

SONGS, ASKS = ta.asks_of({**dict.fromkeys(ta.KINDS_OF_ASK, 99), "fresh": 1, "harder": 2})
BY_ID = {ask["id"]: ask for ask in ASKS}
KEY = "sk-or-v1-not-a-real-key"


@pytest.fixture(autouse=True)
def a_folder_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("ZPKT_DATA_DIR", str(tmp_path / "rig-data"))
    config.rig.cache_clear()
    yield
    config.rig.cache_clear()


def bench(tmp_path: Path, stand: doors.StandIn, most: float = 5.0) -> ta.Bench:
    lines = {name: doors.Line(stand.door(name), KEY) for name in doors.DOORS}
    return ta.Bench(lines, doors.Purse(most, 10.0, tmp_path / "spent.json"), folder=tmp_path / "songs")


def asked(
    tmp_path: Path, says: doors.Says, ask: str = "several2", way: str = "tool", agent: int = 0
) -> tuple[Any, doors.StandIn]:
    stand = doors.StandIn(says)
    try:
        return ta.one(bench(tmp_path, stand), ta.AGENTS[agent], way, BY_ID[ask], SONGS[BY_ID[ask]["song"]]), stand
    finally:
        stand.close()


def test_every_right_answer_can_be_made_and_is_right(tmp_path: Path) -> None:
    for n, ask in enumerate(a for a in ASKS if a["kind"] not in ("vague", "none")):
        want = [made_up.each_way(entry)[0] for entry in ask["want"]]
        song = made_up.after(SONGS[ask["song"]], ask.get("before", []))
        for m, right in enumerate((want, *ask.get("also", []))):
            desk = ta.Desk(song, tmp_path / f"{n}-{m}")
            assert all(desk.edit(edit) for edit in right), (ask["id"], desk.not_made)
            assert ta.verdict(desk, ask) == "right", ask["id"]
        less = ta.Desk(song, tmp_path / f"{n}-less")
        assert [less.edit(edit) for edit in want[:-1]] == [True] * (len(want) - 1)
        assert ta.verdict(less, ask) == ("missing" if less.made else "nothing")
        more = ta.Desk(song, tmp_path / f"{n}-more")
        spare = next(t for t in song["tracks"][::-1] if t.get("plays") and t["name"] not in {e["track"] for e in want})
        assert all(
            more.edit(edit) for edit in [*want, {"do": "send", "track": spare["name"], "return": "Reverb", "by": 9}]
        )
        assert ta.verdict(more, ask) == "WRONG"


def test_edits_are_the_same_when_they_sound_the_same() -> None:
    song = SONGS["Slate"]  # its Organ plays in bars 97 to 128 only, and its Kick is at -5 dB
    ask = {
        "want": [
            {"do": "level", "track": "Organ", "by": -2, "bars": [97, 128]},
            {"do": "mute", "track": "Kick", "bars": [9, 16]},
        ]
    }
    kick = {"do": "cut", "track": "Kick", "bars": [1, 16]}
    assert made_up.fits([{"do": "level", "track": "Organ", "to": -18}, kick], ask, song)
    assert made_up.fits(
        [{"do": "level", "track": "Organ", "by": -2, "bars": b} for b in ([97, 112], [113, 128])] + [kick], ask, song
    )
    assert not made_up.fits([{"do": "level", "track": "Organ", "by": -2, "bars": [97, 112]}, kick], ask, song)
    assert not made_up.fits([*ask["want"], {"do": "mute", "track": "Kick", "bars": [17, 24]}], ask, song)
    assert made_up.is_part({"do": "level", "track": "Organ", "by": -2}, ask, song)


def test_less_of_a_send_that_a_track_does_not_have_is_no_mistake() -> None:
    def track(name: str, delay: float) -> dict[str, Any]:
        return {"name": name, "kind": "audio", "db": -6, "pan": 0, "sends": [delay], "plays": [[1, 8]]}

    mix = {"tracks": [track("Clap", -12), track("Kick", -60), {"name": "Delay", "kind": "return"}]}
    clap, kick = ({"do": "send", "track": name, "return": "Delay", "by": -4} for name in ("Clap", "Kick"))
    ask = {"want": [clap]}
    assert made_up.fits([clap, kick], ask, mix)
    assert not made_up.fits([kick], ask, mix)
    assert not made_up.fits([clap, {**kick, "by": 4}], ask, mix)


def test_messages_of_any_size_come_with_their_answer(tmp_path: Path) -> None:
    for make, step in ((made_up.ladder, (7, 40)), (made_up.riddles, (4, 60))):
        songs, asks = make([step], 5)
        assert (songs, asks) == make([step], 5) and len({ask["ask"] for ask in asks}) == 5
        for ask in asks:
            desk = ta.Desk(songs[ask["song"]], tmp_path / ask["id"])
            assert all(desk.edit(edit) for edit in ask["want"]), desk.not_made
            assert ta.verdict(desk, ask) == "right"


def test_a_question_gets_an_answer_and_no_edit(tmp_path: Path) -> None:
    assert asked(tmp_path, lambda _m, _b: ("words", "It is at -5 dB."), "none5")[0]["verdict"] == "right"
    assert asked(tmp_path, lambda _m, _b: ("words", "I can't tell."), "none5")[0]["verdict"] == "nothing"
    level = json.dumps({"edits": [{"do": "level", "track": "Kick", "by": -5}]})
    assert asked(tmp_path, lambda _m, _b: ("call:edit_song", level), "none5")[0]["verdict"] == "WRONG"


def test_the_quick_one_may_hand_a_message_over(tmp_path: Path) -> None:
    ask = BY_ID["vague1"]
    stand = ta.stand_in(SONGS, ASKS)
    try:
        by_name = {agent.name: agent for agent in ta.AGENTS}
        row = ta.one(bench(tmp_path, stand), by_name[ta.QUICK], "pair", ask, SONGS[ask["song"]], "", by_name[ta.SMART])
    finally:
        stand.close()
    models = [one["body"]["model"] for one in stand.asked]
    assert models == [by_name[ta.QUICK].model, by_name[ta.SMART].model] and row["way"] == "pair"
    assert row["edits"] and 0 < row["took"]["handed"] < row["took"]["made"] and row["took"]["rounds"] == 2


def test_a_vague_message_is_held_against_directions(tmp_path: Path) -> None:
    ask = BY_ID["vague5"]  # the clap in a big hall, only in the drop
    for n, (edit, says) in enumerate(
        [
            ({"do": "send", "track": "Clap", "return": "Reverb", "by": 4, "bars": [33, 64]}, "sensible"),
            ({"do": "send", "track": "Clap", "return": "Reverb", "by": 4}, "wrong place"),
            ({"do": "send", "track": "Clap", "return": "Reverb", "by": -4, "bars": [33, 64]}, "wrong way"),
            ({"do": "level", "track": "Clap", "by": 9, "bars": [33, 64]}, "too much"),
            ({"do": "level", "track": "Pad", "by": -1, "bars": [33, 64]}, "beside it"),
            ({"do": "level", "track": "Tuba", "by": -1}, "nothing"),
        ]
    ):
        desk = ta.Desk(SONGS[ask["song"]], tmp_path / str(n))
        desk.edit(edit)
        assert ta.verdict(desk, ask) == says, edit


def test_an_edit_may_have_fields_that_are_not_its_own(tmp_path: Path) -> None:
    desk = ta.Desk(SONGS["Slate"], tmp_path)
    assert desk.edit(
        {"do": "pan", "track": "Shaker", "side": "left", "far": 30, "hz": 0, "return": "", "bars": [], "by": 0}
    )
    assert desk.lines == ["Shaker.pan=-0.3"]
    assert not desk.edit({"do": "exec", "track": "Shaker"}) and "there is no edit" in desk.not_made[0]


def test_edits_are_found_while_they_arrive() -> None:
    found, text = (
        ta.Objects(),
        '{"edits": [{"do":"level","track":"A } \\" {","by":-1}, {"do":"mute","track":"B"}]} {"x":1}',
    )
    came = [(n, edit) for n, letter in enumerate(text) for edit in found.feed(letter)]
    assert [edit["track"] for _n, edit in came] == ['A } " {', "B"]
    assert came[0][0] == text.index("}, {") and came[1][0] == text.index("}]")


def test_both_doors_are_asked_as_they_want_it_and_timed(tmp_path: Path) -> None:
    right = json.dumps({"edits": BY_ID["several2"]["want"]})
    for agent in (0, 4):  # at the router, and at Google
        row, stand = asked(tmp_path, lambda _m, _b: ("call:edit_song", right), agent=agent)
        took, body = row["took"], stand.asked[0]["body"]
        assert row["verdict"] == "right" and took["rounds"] == 1 and row["used"]["cost"] > 0
        assert 0 < took["first"] <= took["answer"] <= took["edit"] == took["right"] < took["made"] <= took["end"]
        text = json.dumps(body)
        assert "Hat Closed" in text and "rm -rf" not in text and KEY not in text + json.dumps(row)
        if agent == 0:
            assert body["reasoning"] == {"enabled": False} and body["provider"]["allow_fallbacks"] is False
            assert body["messages"][0]["content"][-1]["cache_control"] == {"type": "ephemeral"}
        else:
            assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}


def test_the_other_ways_of_asking(tmp_path: Path) -> None:
    ask = BY_ID["several1"]
    as_lines = "\n".join(json.dumps(edit) for edit in ask["want"])
    row, stand = asked(tmp_path, lambda _m, _b: ("words", as_lines), "several1", "lines")
    assert row["verdict"] == "right" and "tools" not in stand.asked[0]["body"]

    def reads(_model: str, body: Any) -> tuple[str, str]:
        asked_first = len(body["messages"]) == 2
        return ("call:read_song", "{}") if asked_first else ("call:edit_song", json.dumps({"edits": ask["want"]}))

    row, stand = asked(tmp_path, reads, "several1", "reads")
    first, second = (json.dumps(one["body"]) for one in stand.asked)
    assert (
        row["verdict"] == "right"
        and row["took"]["rounds"] == 2
        and "Hat Closed" not in first
        and "Hat Closed" in second
    )
    cold = [ta.request(ta.AGENTS[0], "cold", SONGS["Slate"], BY_ID["clear1"], "") for _ in range(2)]
    assert cold[0].rules != cold[1].rules and not cold[0].marks


def test_an_edit_may_name_a_rule_and_the_program_finds_the_tracks() -> None:
    mix = SONGS["Slate"]

    def names(**who: Any) -> list[str]:
        return [track["name"] for track in made_up.picked(who, mix)]

    assert names(role="hats") == ["Hat Closed", "Hat Open", "Hat Pedal"]
    assert names(role="hats", leave_out="quietest") == ["Hat Closed", "Hat Open"]
    assert names(role="hats", but_not="Hat Open", right_over=0) == ["Hat Closed", "Hat Pedal"]
    assert names(role=["pad", "bass"], plays_in=[73, 88], quieter_than="Pad Dark") == ["Strings", "Choir", "Drone"]
    assert names(role="bass", silent_in=[25, 40]) == ["Bass Mid"]
    assert names(sends_to="Crush") == ["Acid", "Glitch"]
    assert names(right_over=25) + names(left_over=25) == ["Conga", "Woodblock"]
    assert names(role="hats", but_not=["quietest"]) == ["Hat Closed", "Hat Open"]  # as some models write it
    assert names(not_role=["percussion", "effect"], only="quietest") == ["Vox Breath"]
    assert names(role="percussion", only="2 quietest") == ["Tambourine", "Woodblock"]
    twice = ta.Objects().feed('{"do":"mute","tracks":{"not_role":"clap","not_role":["pad","lead"]}}')
    assert twice[0]["tracks"]["not_role"] == ["clap", "pad", "lead"]
    with pytest.raises(ValueError, match="color"):
        names(color="red")

    down = {"do": "level", "by": -1, "tracks": {"role": "clap"}}
    assert made_up.spread_out(down, mix) == [
        {"do": "level", "by": -1, "track": "Clap"},
        {"do": "level", "by": -1, "track": "Clap Layer"},
    ]
    between = {"do": "level", "track": "Lead", "to": {"halfway": ["Kick", "Kick Top"]}}
    assert made_up.spread_out(between, mix) == [{"do": "level", "track": "Lead", "to": -9.0}]
    wider = {"do": "pan", "tracks": {"role": "hats", "left_over": 0}, "far_by": 5}
    assert made_up.spread_out(wider, mix) == [{"do": "pan", "track": "Hat Open", "side": "left", "far": 15.0}]
    for nobody in ({"tracks": {"role": "tuba"}}, {"track": "Tuba"}):
        with pytest.raises(ValueError, match="no track"):
            made_up.spread_out({"do": "mute", **nobody}, mix)


def test_a_rule_is_followed_as_soon_as_it_has_arrived(tmp_path: Path) -> None:
    song, want = SONGS["Slate"], [{"do": "level", "track": name, "by": -1} for name in ("Clap", "Clap Layer")]
    ask = {"id": "claps", "kind": "hard", "song": "Slate", "ask": "All claps 1 dB down.", "want": want}
    says = json.dumps({"do": "level", "by": -1, "tracks": {"role": "clap"}})
    stand = doors.StandIn(lambda _m, _b: ("words", says))
    try:
        row = ta.one(bench(tmp_path, stand), ta.AGENTS[0], "picks", ask, song)
        assert row["verdict"] == "right" and row["took"]["rounds"] == 1
        assert '\\"plays_in\\"' in json.dumps(stand.asked[0]["body"])
        plain = ta.request(ta.AGENTS[0], "lines", song, ask, "")
        assert "plays_in" not in plain.rules
    finally:
        stand.close()


def test_a_message_may_go_on_from_the_one_before(tmp_path: Path) -> None:
    ask, right = BY_ID["follow8"], json.dumps(BY_ID["follow8"]["want"][0])
    row, stand = asked(tmp_path, lambda _m, _b: ("words", right), "follow8", "lines")
    turns = stand.asked[0]["body"]["messages"]
    assert row["verdict"] == "right" and [t["role"] for t in turns] == ["system", *["user", "assistant"] * 2, "user"]
    assert turns[-1]["content"] == ask["ask"] and "NOW" not in json.dumps(turns)
    assert "Lead (lead): -9 dB" in json.dumps(turns[0])  # the song that it began with, so that it stays in the cache

    row, stand = asked(tmp_path, lambda _m, _b: ("words", right), "follow8, shown", "lines")
    last = stand.asked[0]["body"]["messages"][-1]["content"]
    assert row["verdict"] == "right" and last.startswith("NOW:\nAcid (bass): -9.5 dB") and last.endswith(ask["ask"])
    assert "Lead (lead): -12 dB" in last and "Kick" not in last

    undone = json.dumps({"do": "level", "track": "Pad", "to": -14.5})  # as good as 2 dB down
    assert asked(tmp_path, lambda _m, _b: ("words", undone), "follow5", "lines")[0]["verdict"] == "right"


def test_the_parts_of_a_message_are_asked_for_at_once(tmp_path: Path) -> None:
    assert ta.parts_of("Clap down 2 dB. High-pass the hats at 1.5 kHz; mute the ride.") == [
        "Clap down 2 dB.", "High-pass the hats at 1.5 kHz", "mute the ride."]  # fmt: skip
    many = ta.parts_of("; ".join(str(n) for n in range(30)))
    assert len(many) == 8 and "; ".join(many) == "; ".join(str(n) for n in range(30))

    ask = {"id": "two", "kind": "hard", "song": "Slate", "ask": "All claps 1 dB down. Mute the ride.",
           "want": [*({"do": "level", "track": t, "by": -1} for t in ("Clap", "Clap Layer")), {"do": "mute", "track": "Ride"}]}  # fmt: skip
    answers = {
        "All claps 1 dB down.": {"do": "level", "by": -1, "tracks": {"role": "clap"}},
        "Mute the ride.": ask["want"][-1],
    }

    def says(_model: str, body: Any) -> tuple[str, str]:
        whole, part = body["messages"][-1]["content"].split("\n\nYOUR PART: ")
        assert whole == ask["ask"]
        return "words", json.dumps(answers[part])

    stand = doors.StandIn(says)
    try:
        its_own = bench(tmp_path, stand)
        row = ta.one(its_own, ta.AGENTS[0], "splitr", ask, SONGS["Slate"])
        assert row["verdict"] == "right" and len(stand.asked) == 2 and not row["not_made"]
        assert row["used"]["cost"] == pytest.approx(its_own.purse.spent) and row["used"]["cost"] > 0
        assert 0 < row["took"]["right"] <= row["took"]["made"] <= row["took"]["end"]
    finally:
        stand.close()


def test_a_refused_edit_goes_back_once_with_its_reason(tmp_path: Path) -> None:
    want = BY_ID["several1"]["want"]

    def says(_model: str, body: Any) -> tuple[str, str]:
        wrong = [{"do": "level", "track": "Hat Clsd", "by": -2}, *want[1:]]
        return "call:edit_song", json.dumps({"edits": wrong if len(body["messages"]) == 2 else want[:1]})

    row, stand = asked(tmp_path, says, "several1")
    assert row["verdict"] == "right" and row["took"]["rounds"] == 2
    assert "no track 'Hat Clsd'" in stand.asked[1]["body"]["messages"][-1]["content"]


def test_a_broken_field_name_is_mended_and_counted(tmp_path: Path) -> None:
    edits = [
        {"do": "eq", "track": "Pad", "band": "hp", "hz drum": 180},
        {"do": "copy", "track": "Piano", "bars": [73, 76], "goal:": 97},
    ]
    desk = ta.Desk(SONGS["Slate"], tmp_path)
    assert all(desk.edit(edit) for edit in edits) and desk.mended == 2 and desk.made[0]["hz"] == 180
    assert not desk.edit({"do": "eq", "track": "Pad", "band": "hp", "herz": 180}) and desk.mended == 2


def test_a_busy_host_is_left_for_the_next_one(tmp_path: Path) -> None:
    right = json.dumps({"edits": BY_ID["clear1"]["want"]})

    def says(_model: str, body: Any) -> tuple[str, str]:
        return ("429", "too busy") if body["provider"]["only"] == [ta.AGENTS[0].hosts[0]] else ("call:edit_song", right)

    row, stand = asked(tmp_path, says, "clear1")
    assert (
        row["verdict"] == "right"
        and row["moved"] == 1
        and row["host"] == ta.AGENTS[0].hosts[1]
        and len(stand.asked) == 2
    )
    row, stand = asked(tmp_path, lambda _m, _b: ("429", "too busy"), "clear1")
    assert row["verdict"] == "failed" and len(stand.asked) == len(ta.AGENTS[0].hosts)


def test_nothing_is_sent_that_could_cost_too_much(tmp_path: Path) -> None:
    stand = doors.StandIn(lambda _m, _b: ("call:edit_song", '{"edits": []}'))
    try:
        poor = bench(tmp_path, stand, most=0.0001)
        with pytest.raises(doors.Enough):
            ta.one(poor, ta.AGENTS[0], "tool", BY_ID["clear1"], SONGS["Slate"])
        assert not stand.asked
    finally:
        stand.close()
    file = tmp_path / "all.json"
    one = doors.Purse(5, 1.0, file)
    one.ahead(0.6)
    assert json.loads(file.read_text())["dollars"] == 0.6  # a run that is killed now has counted it
    one.paid(0.5)
    with pytest.raises(doors.Enough):
        doors.Purse(5, 1.0, file).ahead(0.6)  # the next run goes on from there
    one.ahead(0.2)
    assert one.paid(None) == 0.2 and one.all_runs == 0.7  # nobody said what it cost


def test_an_error_is_told_without_the_key_and_costs_nothing(tmp_path: Path) -> None:
    row, _stand = asked(tmp_path, lambda _m, _b: ("400", f"bad key {KEY}"))
    assert row["verdict"] == "failed" and "(the key)" in row["failed"] and KEY not in row["failed"]
    assert row["used"]["cost"] == 0


def test_an_account_without_money_stops_the_run(tmp_path: Path) -> None:
    stand = doors.StandIn(lambda _m, _b: ("402", "Insufficient credits"))
    try:
        with pytest.raises(SystemExit, match="no money"):
            ta.first_word(bench(tmp_path, stand), ta.AGENTS[0])
    finally:
        stand.close()


def host(tag: str, first: float, quant: str = "fp8", price: float = 0.5e-6, tools: bool = True) -> dict[str, Any]:
    return {"tag": tag, "quantization": quant, "pricing": {"prompt": str(price), "completion": str(price)},
            "supported_parameters": ["tools"] if tools else [], "latency_last_30m": {"p50": first},
            "throughput_last_30m": {"p50": 200.0}}  # fmt: skip


def test_the_hosts_are_looked_up_and_a_changed_name_is_found(tmp_path: Path) -> None:
    ends = [
        host("slow", 900),
        host("quick", 200),
        host("short", 50, "fp4"),
        host("dear", 60, price=1e-3),
        host("dumb", 70, tools=False),
    ]

    def listed(path: str) -> dict[str, Any] | None:
        if path.endswith("/models"):
            return {
                "data": [{"id": "google/gemini-4-helium"}, {"id": "google/gemini-4-helium:batch"}, {"id": "a/other"}]
            }
        return {"data": {"endpoints": ends}} if "deepseek" in path or "gemini-4" in path else None

    stand = doors.StandIn(lambda _m, _b: ("words", "yes"), listed=listed)
    try:
        some = [agent for agent in ta.AGENTS if "DeepSeek" in agent.name or agent.name == "Helium, low"]
        got = ta.there(doors.Line(stand.door("openrouter"), KEY), some)
        every = ta.there(doors.Line(stand.door("openrouter"), KEY), some[-1:], 10)
    finally:
        stand.close()
    assert {agent.model for agent in got} == {"google/gemini-4-helium", "deepseek/deepseek-v4.1-flash-1214"}
    assert all(agent.hosts == ("quick", "slow") for agent in got)
    assert every[0].hosts == ("short", "quick", "slow")  # to compare them, also one that runs a shortened model


def test_the_routers_key_is_read_from_its_file_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_KEY_FILE", str(tmp_path / "key.txt"))
    assert doors.key_of("openrouter") == ""
    (tmp_path / "key.txt").write_text(f"my key:\n{KEY}\n")
    assert doors.key_of("openrouter") == KEY


def test_a_small_run_from_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "rows.jsonl"
    argv = [
        "x",
        "run",
        "--most",
        "5",
        "--total",
        "5",
        "--stand-in",
        "--google",
        "--only",
        "no thinking",
        "--only",
        "minimal",
        "--out",
        str(out),
    ]
    monkeypatch.setattr("sys.argv", argv)
    ta.main()
    said, rows = capsys.readouterr().out, ta.read_rows(out)
    assert "10 of 10" in said and "through the router, not at Google" in said and KEY not in said
    assert {row["verdict"] for row in rows} == {"right"} and not (
        tmp_path / "rig-data/daw/agent-speed/spent.json"
    ).exists()
    vague = [{**rows[0], "ask": "vague1", "who": who, "edits": [{"do": "level", "track": "Rumble", "by": by}]}
             for who, by in (("a", -2), ("b", -2), ("c", -3))]  # fmt: skip
    monkeypatch.setitem(ta.SIZES, "hosts", {"clear": 2, "several": 1, "hosts": 10})
    argv[2:2] = ["--size", "hosts"]
    argv[argv.index("no thinking")] = argv[argv.index("minimal")] = "DeepSeek Flash, no"
    ta.main()
    assert "10 of 10" not in (said := capsys.readouterr().out) and "3 of 3" in said and "together/us" in said
    (sheet,) = ta.sheet_of(vague)
    assert sorted(option["whose"] for option in sheet["options"]) == [["a", "b"], ["c"]]
