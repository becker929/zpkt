"""zpkt.daw.examples: orders from the logs become training examples, and only when the person approves them."""

from __future__ import annotations

import json
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from scripts.score_plain_edits import ASKS, made_up

from zpkt.daw import examples, runs, say, say_daw, words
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
               "did": [[did]] if did else [], "project": f"song{day}", "folder": f"/songs/{day}", "edits_before": list(held.setdefault(day, [])),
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


def messages(name: str) -> list[list[Row]]:
    return [json.loads(line)["messages"] for line in (examples.home() / f"{name}.jsonl").read_text().splitlines()]


# ---- what words can mean


def test_the_right_edit_is_among_the_readings_of_nearly_every_order(song: Project) -> None:
    """So that a correction is a tap. The asks are the ones that `zpkt daw say` is scored on."""
    twin = examples.song_of(say.mix_of(song))
    first = there = 0
    rows = [a for a in [*GIVEN["asks"], *GIVEN["unseen"]] if isinstance(a["want"], list)]
    for ask in rows:
        said = words.read(twin, ask["say"])
        hits = [examples.same(twin, one["lines"], ask["want"]) for one in examples.readings(twin, said)]
        there += any(hits)
        first += bool(hits and hits[0])
    assert there >= 110 and first >= 105, (there, first, len(rows))


@pytest.mark.parametrize(
    ("asked", "plain"),
    [
        ("drop the hats 3 dB in bars 17 to 24", "Hats 3 dB quieter in bars 17 to 24"),
        ("set the kick to -7 dB", "Kick level at -7 dB"),
        ("pan the ride 20% left", "Ride panned 20% left"),
        ("hats and clap 2 dB up", "Hats and Clap 2 dB louder"),
        ("high-pass the pad at 200 Hz", "Pad high-pass at 200 Hz"),
        ("mute the hats in bar 9", "Hats muted in bar 9"),
        ("fade the riser out over bars 9 to 16", "Fade Riser out in bars 9 to 16"),
        ("copy the clap in bars 9 to 16 to bar 25", "Clap copied in bars 9 to 16 to bar 25"),
        ("set the tempo to 128 BPM", "Tempo to 128 BPM"),
        ("make the hats quieter", "Ask by how much"),
    ],
)
def test_the_likeliest_edit_is_offered_first_in_plain_words(log: Callable[..., None], asked: str, plain: str) -> None:
    log(asked, day=day(held_out=False))
    (item,) = examples.queue()
    row = examples.shown(item)
    assert row["choices"][row["first"]]["plain"] == plain
    assert {"Ask by how much", "Ask what is meant", "Say that zpkt daw can't do this"} <= {
        c["plain"] for c in row["choices"]
    }


@pytest.mark.parametrize(("asked", "do"), [("drop the hats", "mute"), ("delete the hats", "cut")])
def test_a_mute_and_a_cut_are_taught_as_the_words_say(song: Project, asked: str, do: str) -> None:
    found = examples.readings(song, words.read(song, f"{asked} in bars 17 to 24"))
    assert {op["do"] for row in found for op in row["edits"]} & {"mute", "cut"} == {do}


def test_the_agents_edit_is_offered_when_the_words_can_mean_it(log: Callable[..., None], song: Project) -> None:
    """Its line has the new level: 3 dB under the old one."""
    log("hats 3 dB", did="Hats.volume=-7.5dB", model="Hats.volume=-3dB", day=day(held_out=False))
    row = examples.shown(examples.queue()[0])
    assert (row["from"], row["choices"][row["first"]]["plain"]) == ("agent", "Hats 3 dB quieter")
    assert row["agent"] == ["Hats 3 dB quieter"] and row["model"] == ["Hats level from -4.5 to -3 dB"]


def test_an_edit_that_the_words_do_not_say_is_still_told_in_plain_words(log: Callable[..., None]) -> None:
    log("make the hats quieter", did="Hats.volume=-9dB", model="Hats.pan=-0.3", day=day(held_out=False))
    row = examples.shown(examples.queue()[0])
    assert row["agent"] == ["Hats level from -4.5 to -9 dB"] and row["model"] == ["Hats panned 0.3 left"]
    assert row["choices"][row["first"]]["plain"] == "Ask by how much"


# ---- which comes first


def test_what_teaches_most_comes_first(log: Callable[..., None]) -> None:
    d = day(held_out=False)
    log("clap up 1 dB", did="Clap.volume=-7dB", model="Clap.volume=-7dB", day=d)
    log("make the pad 2 dB softer", did="Pad.volume=-12dB", day=d)
    log("drop the hats 3 dB", did="Hats.volume=-7.5dB", model="Hats.volume=-1.5dB", day=d)
    log("make it warmer", day=d)  # names no track: the code asks, and the model never reads it
    assert [item["why"] for item in examples.queue()] == ["differ", "gap", "agree"]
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
    row = examples.shown(test)
    examples.decide(test["id"], "approved", row["choices"][row["first"]]["edits"])
    assert messages("train") == [] and len(messages("test_agents")) == 1 and messages("test_yours") == []
    assert examples.progress()["in_a_row"] == {"volume": 1}


def test_what_is_worded_like_a_test_is_not_trained_on(log: Callable[..., None]) -> None:
    log("drop the hats 3 dB", did="Hats.volume=-7.5dB", day=day(held_out=False))
    log("drop the clap 2 dB", did="Clap.volume=-10dB", day=day(held_out=True))
    for item in examples.queue():
        row = examples.shown(item)
        examples.decide(item["id"], "approved", row["choices"][row["first"]]["edits"])
    assert messages("train") == [] and len(messages("test_agents")) == 1


def test_an_order_that_cannot_be_read_is_set_aside_and_counted(log: Callable[..., None]) -> None:
    log("drop the hats 3 dB in the break", day=day(held_out=False))
    log("drop the ride 3 dB in the break", day=day(held_out=True))
    log("drop the clap 3 dB", day=day(held_out=False))
    assert [item["words"] for item in examples.queue()] == ["drop the clap 3 dB"]
    assert examples.progress()["unclear"] == 2


# ---- the answers


def test_an_approved_example_is_what_the_model_reads_and_should_say(log: Callable[..., None], song: Project) -> None:
    log("drop the hats 3 dB in bars 17 to 24", day=day(held_out=False))
    (item,) = examples.queue()
    examples.decide(item["id"], "approved", [{"do": "level", "track": "Hats", "by": -3}])
    assert examples.queue() == []
    (example,) = messages("train")
    said = words.read(song, "drop the hats 3 dB in bars 17 to 24")
    assert example[:2] == say_daw.messages(said)
    assert example[2] == {"role": "assistant", "content": '{"edits":[{"do":"level","track":"Hats","by":-3}]}'}
    assert say_daw.steps(said, example[2]["content"], 132)  # and the code takes it
    assert stat.S_IMODE(examples.home().stat().st_mode) == 0o700
    for name in ("decisions", "train"):
        assert stat.S_IMODE((examples.home() / f"{name}.jsonl").stat().st_mode) == 0o600


def test_undo_takes_back_one_answer_at_a_time_and_nothing_is_erased(log: Callable[..., None]) -> None:
    d = day(held_out=False)
    log("drop the hats 3 dB", day=d)
    log("raise the clap 2 dB", day=d)
    one, other = examples.queue()
    examples.decide(one["id"], "approved", [{"do": "ask", "for": "meaning"}])
    examples.decide(other["id"], "rejected")
    assert examples.undo() == other["id"] and len(messages("train")) == 1
    assert examples.undo() == one["id"] and messages("train") == []
    assert examples.undo() is None and len(examples.queue()) == 2
    assert len((examples.home() / "decisions.jsonl").read_text().splitlines()) == 4


def test_corrected_words_are_what_is_taught(log: Callable[..., None]) -> None:
    log("hats a bit down", day=day(held_out=False))
    (item,) = examples.queue()
    assert examples.shown(item, "hats down 2 dB")["choices"][0]["plain"] == "Hats 2 dB quieter"
    row = examples.decide(item["id"], "approved", [{"do": "level", "track": "Hats", "by": -2}], "hats down 2 dB")
    assert row["fixed"] and row["asked"] == "hats a bit down"
    assert messages("train")[0][1]["content"] == "Hats down 2 dB"


@pytest.mark.parametrize(
    "edits",
    [[], [{"do": "level", "track": "Hats", "by": -5}], [{"do": "level", "track": "Kick", "by": -3}], [{"do": "burn"}]],
)
def test_an_edit_that_the_words_do_not_say_is_not_taught(log: Callable[..., None], edits: list[Row]) -> None:
    log("drop the hats 3 dB", day=day(held_out=False))
    (item,) = examples.queue()
    with pytest.raises(ProjectError):
        examples.decide(item["id"], "approved", edits)
    assert len(examples.queue()) == 1


def test_an_answer_counts_once(log: Callable[..., None]) -> None:
    log("drop the hats 3 dB", day=day(held_out=False))
    (item,) = examples.queue()
    examples.decide(item["id"], "rejected")
    with pytest.raises(ProjectError, match="an answer already"):
        examples.decide(item["id"], "rejected")


# ---- what a person typed


def test_a_message_gives_an_example_for_each_order_in_it() -> None:
    typed("I like this. Drop the hats 3 dB. The clap needs a bit less reverb!", song="nowhere")
    items = examples.items()
    assert [i["words"] for i in items] == ["Drop the hats 3 dB.", "The clap needs a bit less reverb!"]
    assert all(i["whose"] == "yours" and i["session"] == "s1" for i in items)
    assert "SONG:" in say_daw.messages(words.read(examples.song_of(items[1]["mix"]), items[1]["words"]))[0]["content"]


def test_an_edit_in_live_is_shown_and_not_taken_for_an_answer() -> None:
    typed("drop the hats 3 dB", edits=[{"way": "live", "did": ["track.volume = 0.7"]}])
    row = examples.shown(examples.items()[0])
    assert row["live"] == ["track.volume = 0.7"] and row["agent"] == [] and row["from"] == "words"


def test_an_edit_on_a_song_that_is_gone_is_not_measured_against_a_stand_in() -> None:
    """The stand-in's hats are at -6 dB, so "-9 dB" would look like the 3 dB of the words. Nobody knows."""
    typed("drop the hats 3 dB", edits=[{"way": "zpkt daw", "did": ["Hats.volume=-9dB"]}])
    row = examples.shown(examples.items()[0])
    assert row["agent"] == ["Hats level to -9 dB"] and row["from"] == "words"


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
