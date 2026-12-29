"""zpkt.daw.examples: orders from the logs become training examples, and only when the person approves them."""

from __future__ import annotations

import json
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from scripts.score_plain_edits import ASKS, made_up

from zpkt.daw import examples, locked, orders, runs, say, say_daw, words
from zpkt.daw.model import Project, ProjectError

GIVEN = json.loads(ASKS.read_text())
Row = dict[str, Any]


@pytest.fixture
def song(tmp_path: Path) -> Project:
    return made_up(GIVEN["song"], tmp_path / "asks")


@pytest.fixture
def log(song: Project) -> Callable[..., None]:
    """Writes a call of shadow mode down, as zpkt.daw.shadow does."""
    mix, held = say.mix_of(song), dict[int, list[str]]()

    def write(prompt: str, did: str = "", model: str | None = None, day: int = 1, **more: Any) -> None:
        option: Row = {"prompt": prompt, **({"lines": [model]} if model else {"said": "by how much?"})}
        row = {"t": f"2026-12-{day:02}T10:00:00-0800", "by": "cli", "command": "set", "prompts": [prompt],
               "did": [did.split("; ")] if did else [], "project": f"song{day}", "folder": f"/songs/{day}", "edits_before": list(held.setdefault(day, [])),
               "mix": mix, "model": "small.gguf", "form": "zpkt daw", "worked": True, "kept": True, "options": [option], **more}  # fmt: skip
        held[day] += [did] * bool(did)
        file = runs.home() / "shadow.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a") as f:
            f.write(json.dumps(row) + "\n")

    return write


def typed(asked: str, **more: Any) -> None:
    """Something a person typed, as scripts/compile_transcripts.py writes it."""
    row = {"t": "2026-12-01T10:00:00-0800", "from": "app", "session": "s1", "asked": asked, "sound": True, "song": None,
           "edits": [], "kept": None, "then": "", **more}  # fmt: skip
    file = runs.home() / "transcripts.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a") as f:
        f.write(json.dumps(row) + "\n")


def day(held_out: bool) -> int:
    """A day whose session is, or is not, kept for the test."""
    return next(d for d in range(1, 29) if held_out == (side(f"song{d}/2026-12-{d:02}") == 0))


def side(session: str) -> int:
    return examples._hash("side", "shadow", session) % examples.HOLD_OUT


def offered(row: Row) -> list[str]:
    return [one["plain"] for one in row["edits"]]


def approve(item: Row, edits: list[Row] | None = None, text: str = "") -> Row:
    """What a tap on Approve sends: the list as it is offered, unless other edits are given."""
    given = [one["edit"] for one in examples.shown(item)["edits"]] if edits is None else edits
    return examples.decide(item["id"], "approved", given, text)


def messages(name: str) -> list[list[Row]]:
    return [json.loads(line)["messages"] for line in (examples.home() / f"{name}.jsonl").read_text().splitlines()]


# ---- what the page offers


@pytest.mark.parametrize(
    ("asked", "plain"),
    [
        ("drop the hats 3 dB in bars 17 to 24", ["Hats 3 dB quieter in bars 17 to 24"]),
        ("hats and clap 2 dB up", ["Hats 2 dB louder", "Clap 2 dB louder"]),
        ("set the tempo to 128 BPM", ["Tempo to 128 BPM"]),
        ("make the hats quieter", ["zpkt should ask by how much"]),
        (
            "Love this. Drop the hats 3 dB and mute the clap in bars 9 to 16.\nThen pan the ride 20% left!",
            ["Hats 3 dB quieter", "Clap muted in bars 9 to 16", "Ride panned 20% left"],
        ),
    ],
)
def test_every_edit_that_an_order_needs_is_offered(log: Callable[..., None], asked: str, plain: list[str]) -> None:
    log(asked, day=day(held_out=False))
    row = examples.shown(examples.queue()[0])
    assert offered(row) == plain and row["missing"] == [] and row["asked"] == asked


def test_an_offer_that_covers_a_part_says_what_it_leaves_out(log: Callable[..., None]) -> None:
    log("drop the hats 3 dB and make the clap brighter", day=day(held_out=False))
    row = examples.shown(examples.queue()[0])
    assert offered(row) == ["Hats 3 dB quieter"]
    assert row["missing"] == [{"text": "make the clap brighter", "why": "by how much?", "tracks": ["Clap"]}]
    assert examples.shape()["more edits"] == {"in part": 1}
    assert examples.shape()["not in full: what is missing"] == {"how it sounds": 1}


@pytest.mark.parametrize(("asked", "do"), [("drop the hats", "mute"), ("delete the hats", "cut")])
def test_a_mute_and_a_cut_are_taught_as_the_words_say(song: Project, asked: str, do: str) -> None:
    found = orders.readings(song, words.read(song, f"{asked} in bars 17 to 24"))
    assert {op["do"] for row in found for op in row["edits"]} & {"mute", "cut"} == {do}


def test_the_agents_edit_is_offered_when_the_words_can_mean_it(log: Callable[..., None], song: Project) -> None:
    """Its line has the new level: 3 dB under the old one."""
    log("hats 3 dB", did="Hats.volume=-7.5dB", model="Hats.volume=-3dB", day=day(held_out=False))
    row = examples.shown(examples.queue()[0])
    assert (row["from"], offered(row)) == ("agent", ["Hats 3 dB quieter"])
    assert [r["plain"] for r in row["model"]] == ["Hats level at -3 dB"]


def test_all_that_the_agent_did_is_offered_when_the_words_have_no_amount(log: Callable[..., None]) -> None:
    did = "Hats.volume=-9dB; Clap/+device eq hp=200"
    log("make the hats quieter and the clap thinner", did=did, model="Hats.pan=-0.3", day=day(held_out=False))
    row = examples.shown(examples.queue()[0])
    assert (row["from"], offered(row)) == ("agent", ["Hats level at -9 dB", "Clap high-pass at 200 Hz"])
    assert [r["plain"] for r in row["model"]] == ["Hats panned 0.3 left"]


# ---- which comes first


def test_what_teaches_most_comes_first(log: Callable[..., None]) -> None:
    d = day(held_out=False)
    log("clap up 1 dB", did="Clap.volume=-7dB", model="Clap.volume=-7dB", day=d)
    log("make the pad 2 dB softer", did="Pad.volume=-12dB", day=d)
    log("drop the hats 3 dB", did="Hats.volume=-7.5dB", model="Hats.volume=-1.5dB", day=d)
    log("make it warmer", day=d)  # names no track: the code asks, and the model never reads it
    log("mute the hats in the break", day=d)
    assert [item["why"] for item in examples.queue()] == ["differ", "gap", "agree", "unread"]
    assert examples.progress()["left_out"] == 1


def test_an_edit_the_song_no_longer_has_was_taken_back(log: Callable[..., None]) -> None:
    d = day(held_out=False)
    log("clap up 1 dB", did="Clap.volume=-7dB", model="Clap.volume=-7dB", day=d)
    log("drop the hats 3 dB", did="Hats.volume=-7.5dB", model="Hats.volume=-7.5dB", day=d, edits_before=[])
    assert {item["words"]: item["why"] for item in examples.queue()} == {
        "clap up 1 dB": "back", "drop the hats 3 dB": "agree",
    }  # fmt: skip


def test_a_held_out_session_comes_up_at_random_and_is_never_trained_on(log: Callable[..., None]) -> None:
    for n in range(1, 9):
        log(f"drop the hats {n} dB", did=f"Hats.volume={-4.5 - n}dB", model="Hats.volume=-1dB", day=day(held_out=False))
    log("take the ride down 2 dB", did="Ride.volume=-14dB", model="Ride.volume=-14dB", day=day(held_out=True))
    why = [item["why"] for item in examples.queue()]
    assert why.index("random") == examples.AT_RANDOM - 1 and why.count("random") == 1
    test = examples.queue()[examples.AT_RANDOM - 1]
    approve(test)
    assert messages("train") == [] and len(messages("test_agents")) == 1 and messages("test_yours") == []
    assert examples.progress()["in_a_row"] == {"volume": 1}


def test_what_is_worded_like_a_test_is_not_trained_on(log: Callable[..., None]) -> None:
    log("drop the hats 3 dB", did="Hats.volume=-7.5dB", day=day(held_out=False))
    log("drop the clap 2 dB", did="Clap.volume=-10dB", day=day(held_out=True))
    for item in examples.queue():
        approve(item)
    assert messages("train") == [] and len(messages("test_agents")) == 1


# ---- in the person's own words


def test_an_order_that_cannot_be_read_can_still_be_answered(log: Callable[..., None]) -> None:
    log("mute the hats in the break", day=day(held_out=False))
    (item,) = examples.queue()
    row = examples.shown(item)
    assert row["edits"] == [] and "in the break" in row["missing"][0]["why"]
    text = "hats out in bars 33 to 40, and the clap 2 dB down"
    read = examples.written(item["id"], text)
    assert [one["plain"] for one in read] == ["Hats muted in bars 33 to 40", "Clap 2 dB quieter"]
    approve(item, [one["edit"] for one in read], text)
    said = [row[1]["content"] for row in messages("train")]  # the order itself says no bars, so it teaches nothing
    assert said == ["Hats out in bars 33 to 40", "the Clap 2 dB down"]


def test_an_answer_that_nobody_can_read_is_kept_and_holds_nobody_up(log: Callable[..., None]) -> None:
    log("make the hats groove", day=day(held_out=False), model="Hats.pan=-0.3")
    log("lower the hats", day=day(held_out=False))
    item = next(i for i in examples.queue() if i["words"] == "lower the hats")
    read = examples.written(item["id"], "more of that thing on every second hat")
    assert [one["edit"] for one in read] == [{"do": "other", "text": "more of that thing on every second hat"}]
    row = approve(item, [one["edit"] for one in read], "more of that thing on every second hat")
    assert (
        row["written"] == "more of that thing on every second hat" and row["pairs"] == [] and row["model_right"] is None
    )
    assert messages("train") == [] and examples.progress()["kept"] == 1
    assert item["id"] not in [i["id"] for i in examples.queue()]


def test_a_new_line_ends_a_sentence_in_an_answer(log: Callable[..., None]) -> None:
    log("fix the hats", day=day(held_out=False))
    (item,) = examples.queue()
    text = "hats 3 dB down in bars 9 to 16\n\nmute the clap  in bars 17 to 24"
    read = examples.written(item["id"], text)
    assert [one["plain"] for one in read] == ["Hats 3 dB quieter in bars 9 to 16", "Clap muted in bars 17 to 24"]
    assert len(approve(item, [one["edit"] for one in read], text)["pairs"]) == 2


def test_an_answer_may_leave_the_track_to_the_order(log: Callable[..., None]) -> None:
    log("make the hats quieter", day=day(held_out=False))
    (item,) = examples.queue()
    assert [one["plain"] for one in examples.written(item["id"], "3 dB down")] == ["Hats 3 dB quieter"]


@pytest.mark.parametrize(
    ("edit", "plain"),
    [
        ({"do": "level", "track": "Hats", "by": -2.0, "bars": [9, 16]}, "Hats 2 dB quieter in bars 9 to 16"),
        ({"do": "pan", "track": "Hats", "side": "left", "far": 20, "unit": "%"}, "Hats panned 20% left"),
        ({"do": "copy", "track": "Clap", "bars": [9, 16], "goal": 25}, "Clap copied in bars 9 to 16 to bar 25"),
        ({"do": "eq", "track": "Pad", "band": "bell", "hz": 300, "db": -3}, "Pad EQ at 300 Hz, -3 dB"),
    ],
)
def test_an_edit_can_be_put_together_by_hand(log: Callable[..., None], edit: Row, plain: str) -> None:
    log("fix the hats, the clap and the pad: too loud", day=day(held_out=False))
    ident = examples.queue()[0]["id"]
    assert [one["plain"] for one in examples.worded(ident, edit)] == [plain]


@pytest.mark.parametrize(
    "edit",
    [
        "all", {"do": "burn"}, {"do": "level", "track": "Hats"}, {"do": "level", "track": "Nobody", "by": 1},
        {"do": "level", "track": "Hats", "by": True}, {"do": "level", "track": "Hats", "by": float("nan")},
        {"do": "cut", "track": "Hats"}, {"do": "mute", "track": "Hats", "bars": [9, 8]},
        {"do": "mute", "track": "Hats", "bars": [90, 900]}, {"do": "mute", "track": "Hats", "why": "x"},
        {"do": "eq", "track": "Hats", "band": "bell", "hz": 300}, {"do": "other", "text": " "},
    ],
)  # fmt: skip
def test_an_edit_that_is_not_complete_is_refused_in_words(log: Callable[..., None], edit: Any) -> None:
    log("drop the hats 3 dB", day=day(held_out=False))
    (item,) = examples.queue()
    with pytest.raises(ProjectError):
        examples.worded(item["id"], edit)
    with pytest.raises(ProjectError):
        approve(item, [edit])
    assert len(examples.queue()) == 1


# ---- the answers


def test_an_approved_example_is_what_the_model_reads_and_should_say(log: Callable[..., None], song: Project) -> None:
    log("drop the hats 3 dB in bars 17 to 24", day=day(held_out=False))
    (item,) = examples.queue()
    approve(item)
    assert examples.queue() == []
    (example,) = messages("train")
    said = words.read(song, "drop the hats 3 dB in bars 17 to 24")
    assert example[:2] == say_daw.messages(said)
    assert example[2] == {"role": "assistant", "content": '{"edits":[{"do":"level","track":"Hats","by":-3}]}'}
    assert say_daw.steps(said, example[2]["content"], 132)  # and the code takes it
    assert stat.S_IMODE(examples.home().stat().st_mode) == 0o700
    for name in ("decisions", "train"):
        assert stat.S_IMODE((examples.home() / f"{name}.jsonl").stat().st_mode) == 0o600


def test_each_piece_of_a_message_is_an_example_of_its_own(log: Callable[..., None]) -> None:
    """The model reads one sentence with one place in it."""
    log("drop the hats 3 dB in bars 17 to 24 and mute the clap in bars 9 to 16", day=day(held_out=False))
    (item,) = examples.queue()
    row = approve(item)
    assert [orders.plain(edit) for edit in row["edits"]] == [
        "Hats 3 dB quieter in bars 17 to 24", "Clap muted in bars 9 to 16",
    ]  # fmt: skip
    assert [m[2]["content"] for m in messages("train")] == [
        '{"edits":[{"do":"level","track":"Hats","by":-3}]}', '{"edits":[{"do":"mute","track":"Clap"}]}',
    ]  # fmt: skip


def test_words_that_say_less_than_the_right_edits_are_not_taught(log: Callable[..., None]) -> None:
    log("drop the hats 3 dB, and mute the clap", day=day(held_out=False))
    (item,) = examples.queue()
    hats = {"do": "level", "track": "Hats", "by": -3}
    more: list[Row] = [hats, {"do": "eq", "track": "Hats", "band": "hp", "hz": 300}, {"do": "mute", "track": "Clap"}]
    row = approve(item, more)
    assert [pair["text"] for pair in row["pairs"]] == ["mute the clap"] and row["edits"] == more


def test_undo_takes_back_one_answer_at_a_time_and_nothing_is_erased(log: Callable[..., None]) -> None:
    d = day(held_out=False)
    log("drop the hats 3 dB", day=d)
    log("raise the clap 2 dB", day=d)
    one, other = examples.queue()
    approve(one, [orders.ASK_MEANING], "it should ask")
    examples.decide(other["id"], "no edit")
    assert (examples.undo() or {})["id"] == other["id"] and len(messages("train")) == 1
    back = examples.undo() or {}
    assert back["id"] == one["id"] and messages("train") == []
    row = examples.shown(one, back)
    assert row["written"] == "it should ask" and offered(row) == ["zpkt should ask what is meant"]
    assert examples.undo() is None and len(examples.queue()) == 2
    assert len((examples.home() / "decisions.jsonl").read_text().splitlines()) == 4


def test_an_answer_counts_once(log: Callable[..., None]) -> None:
    log("drop the hats 3 dB", day=day(held_out=False))
    (item,) = examples.queue()
    examples.decide(item["id"], "no edit")
    with pytest.raises(ProjectError, match="an answer already"):
        examples.decide(item["id"], "no edit")


def test_answers_from_when_an_example_was_one_sentence_still_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """Those had their messages in the answer itself, and their edits left the bars to the sentence."""
    monkeypatch.setattr(
        "zpkt.daw.locked.side", lambda *_: "learn"
    )  # nobody knows their song, which would hold them out
    typed("Drop the hats 3 dB in bars 9 to 16. Mute the clap.")
    typed("Raise the ride 2 dB!", session="s2")
    first, second, third = "Drop the hats 3 dB in bars 9 to 16.", "Mute the clap.", "Raise the ride 2 dB!"

    def answer(text: str, **more: Any) -> Row:
        return {"id": examples._ident("transcript", text, ""), "whose": "yours", "held_out": False, "picked": "alone",
                "words": text, "names": ["Hats"], **more}  # fmt: skip

    taught = [
        {"role": "system", "content": "x"},
        {"role": "user", "content": first},
        {"role": "assistant", "content": "y"},
    ]
    examples._add(
        examples.home() / "decisions.jsonl",
        answer(first, answer="approved", messages=taught, edits=[{"do": "level", "track": "Hats", "by": -3}]),
    )
    examples._add(examples.home() / "decisions.jsonl", answer(third, answer="rejected"))
    assert examples.write()["train"] == 1 and messages("train") == [taught]
    (item,) = examples.queue()
    assert offered(examples.shown(item)) == ["Hats 3 dB quieter in bars 9 to 16", "Clap muted"]
    examples._add(examples.home() / "decisions.jsonl", answer(second, answer="rejected"))
    assert examples.queue() == []


# ---- what a person typed


def test_a_message_is_one_example_and_talk_is_passed_over() -> None:
    typed("I like this. Drop the hats 3 dB. The clap needs a bit less reverb!", song="nowhere")
    typed("Raise the hats limit in the CLI, and fix hats.py.", session="s2")
    (item,) = examples.items()
    assert item["whose"] == "yours" and item["session"] == "s1"
    row = examples.shown(item)
    assert row["parts"] == [
        {"text": "Drop the hats 3 dB.", "tracks": ["Hats"], "edits": ["Hats 3 dB quieter"]},
        {"text": "The clap needs a bit less reverb!", "tracks": ["Clap"], "edits": []},
    ]
    assert offered(row) == ["Hats 3 dB quieter"] and [m["text"] for m in row["missing"]] == [row["parts"][1]["text"]]
    assert examples.progress()["left_out"] == 1


LIVE = 'exec \'by["Hats 2"].mixer_device.volume.value = 0.8; by["Clap"].devices[0].parameters[2].value = 1\''


def test_what_an_agent_did_in_live_is_offered_where_the_words_leave_it_open() -> None:
    typed("make the hats quieter, and mute the clap", edits=[{"way": "live", "did": [LIVE]}])
    (item,) = examples.items()
    row = examples.shown(item)
    assert offered(row) == ["Clap muted", "Hats 2 level at -2 dB"] and row["missing"] == []
    assert [one.get("by") for one in row["edits"]] == [None, "agent"] and row["agent_left"] == ["a device's knob"]


def test_what_zpkt_has_no_edit_for_waits_on_its_own() -> None:
    typed("add a new riser with the clap", session="s2")
    typed("drop the hats 3 dB", session="s3")
    typed("put more compression on the kick", session="s4")
    assert [i["words"] for i in examples.queue()] == ["drop the hats 3 dB"]
    aside = examples.queue(aside=True)
    assert {i["words"] for i in aside} == {"add a new riser with the clap", "put more compression on the kick"}
    assert examples.progress()["aside"] == 2
    assert sorted(offered(examples.shown(i))[0] for i in aside) == [
        "“add a new riser with the clap”", "“put more compression on the kick”"]  # fmt: skip
    assert {row["who"] for i in aside for row in examples.shown(i)["edits"]} == {"agent"}
    examples.decide(aside[0]["id"], "no edit")
    assert examples.progress()["aside"] == 1


def test_an_ask_about_a_song_that_nobody_knows_comes_last_and_counts_for_nothing_yet() -> None:
    typed("drop the hats 3 dB")
    typed("mute the clap", session="s2", song="ab001")
    typed("pan the ride 20% left", session="s3", song="ab002")
    (locked.home() / "locked.json").write_text(json.dumps({"songs": {"ab001": True, "ab002": False}}))
    waiting = examples.queue()
    assert waiting[-1]["words"] == "drop the hats 3 dB" and "which song" in examples.shown(waiting[-1])["why"]
    assert not examples.shown(waiting[-1])["test"]
    for item in waiting:
        examples.decide(item["id"], "approved", [one["edit"] for one in examples.shown(item)["edits"]])
    files = {name: (examples.home() / f"{name}.jsonl").read_text() for name in ("train", "test_yours")}
    assert [text.count("\n") for text in files.values()] == [1, 1]
    done = {name: json.loads(json.loads(text)["messages"][-1]["content"])["edits"] for name, text in files.items()}
    assert done["train"][0]["track"] == "Ride" and done["test_yours"] == [{"do": "mute", "track": "Clap"}]
    assert len(examples._lines(examples.home() / "decisions.jsonl")) == 3  # the answer is there still


def test_what_only_an_agent_can_make_is_kept_and_teaches_the_small_model_nothing() -> None:
    typed(
        "drop the hats 3 dB, and add a new riser",
        edits=[{"way": "live", "did": ['track("Wind").create_midi_clip(0, 16)']}],
    )
    (item,) = examples.items()
    row = examples.shown(item)
    assert offered(row) == ["Hats 3 dB quieter", "“add a new riser”"] and row["missing"] == []
    assert [one["who"] for one in row["edits"]] == ["model", "agent"]
    assert [one["plain"] for one in row["agent"]] == ["New notes on Wind in bars 1 to 4"] and row["agent_left"] == []
    held = examples.decide(item["id"], "approved", [one["edit"] for one in (*row["edits"], *row["agent"])])
    assert held["model_right"] is None and [
        json.loads(p["messages"][-1]["content"])["edits"] for p in held["pairs"]
    ] == [[{"do": "level", "track": "Hats", "by": -3}]]


def test_the_counts_tell_nothing_that_was_written() -> None:
    typed("add Zanzibar to the hats, by Quokka", session="s2")
    typed(
        "lower the hats for Quokka in the break",
        session="s3",
        edits=[{"way": "live", "did": [LIVE.replace("Clap", "Quokka")]}],
    )
    typed("Quokka says the kick is nice", session="s4")
    counts = examples.shape()
    assert counts["what agents did in Live"] == {
        "messages": 1,
        "read in part": 1,
        "model: level": 1,
        "left: a device's knob": 1,
    }
    assert "quokka" not in json.dumps(counts).lower() and "zanzibar" not in json.dumps(counts).lower()


def test_an_edit_in_live_is_shown_and_not_taken_for_an_answer() -> None:
    typed("drop the hats 3 dB", edits=[{"way": "live", "did": ["track.volume = 0.7"]}])
    row = examples.shown(examples.items()[0])
    assert row["live"] == ["track.volume = 0.7"] and row["agent"] == [] and row["from"] == "words"


def test_an_edit_on_a_song_that_is_gone_is_not_measured_against_a_stand_in() -> None:
    """The stand-in's hats are at -6 dB, so "-9 dB" would look like the 3 dB of the words. Nobody knows."""
    typed("drop the hats 3 dB", edits=[{"way": "zpkt daw", "did": ["Hats.volume=-9dB"]}])
    row = examples.shown(examples.items()[0])
    assert [r["plain"] for r in row["agent"]] == ["Hats level at -9 dB"] and row["from"] == "words"


def test_the_model_is_asked_what_it_was_not_asked_then(monkeypatch: pytest.MonkeyPatch) -> None:
    typed("drop the hats 3 dB")
    typed("make the clap louder", session="s2")
    monkeypatch.setenv("ZPKT_EDIT_MODEL_URL", "http://127.0.0.1:9")
    examples.config.rig.cache_clear()
    monkeypatch.setattr(say, "whose", lambda _rig: "new.gguf")
    monkeypatch.setattr(say, "form", lambda *_: "")
    said = '{"edits":[{"do":"level","track":"Hats","by":-3}]}'
    monkeypatch.setattr(say, "the_rigs", lambda _rig: lambda *_: said)
    assert examples.ask_the_model() == 2 and examples.ask_the_model() == 0
    by = {i["words"]: i["model"] for i in examples.queue()}
    assert by["drop the hats 3 dB"]["lines"] == ["Hats.volume=-9dB"] and "said" in by["make the clap louder"]


def test_nobody_there_to_ask_is_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    typed("drop the hats 3 dB")
    monkeypatch.setenv("ZPKT_EDIT_MODEL_URL", "http://127.0.0.1:9")
    examples.config.rig.cache_clear()
    assert examples.ask_the_model() == 0 and "no answer from the edit model" in examples.progress()["trouble"]
    assert not (examples.home() / "answers.jsonl").exists()


def test_an_answer_in_a_form_the_model_does_not_read_is_not_its_miss(log: Callable[..., None]) -> None:
    log("drop the hats 3 dB", did="Hats.volume=-7.5dB", day=day(held_out=False), form=None)
    assert [(i["why"], i["model"]) for i in examples.queue()] == [("waiting", {})]
