"""zpkt.daw.chat_kinds: more kinds of edits in the chat, told to the model only when a message needs them.

`Gate` is a whole example of a kind. No model is asked here."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from tests.daw.test_chat import Ask, Row, ask, lines, song  # noqa: F401  (ask and song are fixtures)
from zpkt.ableton_live import config
from zpkt.daw import chat_kinds, chat_words
from zpkt.daw.chat_kinds import Edit, Kind, Look
from zpkt.daw.model import Project, ProjectError


class Gate(Kind):
    """ "Chop the pad in bars 9 to 12": the track is on and off by turns."""

    name = "gates"
    does = frozenset({"gate"})
    looks = frozenset({"count", "peak"})
    leaves = "how often a track is switched"

    def wanted(self, message: str, song: Row, before: Sequence[Row]) -> bool:
        return "chop" in message.lower()

    def forms(self, message: str, project: Project, song: Row) -> str:
        return '{"do":"gate","track":T,"every":2,"bars":[9,12]}  on and off, each so many beats long'

    def edits(self, raw: Edit, project: Project, song: Row) -> list[Edit]:
        if raw["track"] not in {t["name"] for t in song["tracks"]}:
            raise chat_words.Never(f"this song has no track {raw['track']!r}")
        if not 0 < raw["every"] <= 8:
            raise ProjectError("a gate is 1 to 8 beats long")
        return [{"do": "gate", "track": raw["track"], "every": int(raw["every"]), "bars": raw["bars"], "secret": 1}]

    def lines(self, edit: Edit, project: Project) -> list[str]:
        beats = range((edit["bars"][0] - 1) * 4, edit["bars"][1] * 4 + 1, edit["every"])
        return [f"{edit['track']}.on@ " + " ".join(f"{b}:{'off' if n % 2 else 'on'}" for n, b in enumerate(beats))]

    def plain(self, edit: Edit) -> str:
        return f"{edit['track']} chopped every {edit['every']} beats, bars {edit['bars'][0]} to {edit['bars'][1]}"

    def doubt(self, message: str, raw: Edit, edit: Edit, project: Project) -> str:
        return "" if "fast" not in message or edit["every"] == 1 else "this isn't fast"

    def told(self, edit: Edit) -> Edit:
        return {k: v for k, v in edit.items() if k != "secret"}

    def ways(self, message: str, song: Row) -> tuple[str, ...]:
        return ("slowly", "quickly") if "somehow" in message else ()

    def choices(self, edit: Edit, project: Project, message: str) -> list[Edit]:
        return [{**edit, "every": n} for n in (1, 2)] if "choose" in message else [edit]

    def look(self, raw: Edit, project: Project, sound: Callable[[], str]) -> Look:
        if raw["do"] == "peak":
            return Look("It is there." if Path(sound()).is_file() else "There is no sound.")
        return Look(f"{len(project.tracks)} tracks", again=True)


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch, song: Project) -> Gate:
    kind = Gate()
    monkeypatch.setattr(chat_kinds, "every", lambda: (kind,))
    monkeypatch.setenv("ZPKT_DAW_CHAT_TELLS", "gates")
    config.rig.cache_clear()
    return kind


CHOP: Row = {"do": "gate", "track": "Pad", "every": 2, "bars": [9, 12]}


def test_a_kind_is_told_only_when_a_message_needs_it(ask: Ask, gate: Gate) -> None:
    one, _server = ask(lambda _b: "")
    plain, more = one.shown("hats down 2 dB")[0]["messages"], one.shown("chop the pad in bars 9 to 12")[0]["messages"]
    assert plain[0] == more[0]  # the rules and the song are the same to the letter, and stay in the cache
    assert plain[-1]["content"] == "hats down 2 dB"
    assert more[-1]["content"].startswith("chop the pad in bars 9 to 12\n") and '"do":"gate"' in more[-1]["content"]


def test_its_edit_is_like_any_other(ask: Ask, gate: Gate, song: Project) -> None:
    one, server = ask(lambda _b: lines(CHOP, {"do": "level", "track": "Pad", "by": 1}))
    turn = one.say("chop the pad in bars 9 to 12, and 1 dB up")
    assert turn.changed == ["Pad chopped every 2 beats, bars 9 to 12", "Pad 1 dB louder (-15 to -14 dB)"]
    assert Project.load(song.dir).data["edits"] == turn.lines and turn.lines[0].startswith("Pad.on@ 32:on 34:off")
    assert turn.before and turn.after and turn.bars[0] == 9 and not turn.doubts
    assert one.keep(turn.id, "before").kept == "before" and "edits" not in Project.load(song.dir).data
    assert one.keep(turn.id, "after").kept == "after" and Project.load(song.dir).data["edits"] == turn.lines
    one.say("and more")
    assert '"do": "gate"' in (its := server.asked[-1]["messages"][2]["content"]) and "secret" not in its
    assert '"do":"gate"' not in server.asked[-1]["messages"][-1]["content"]
    one.undo()


def test_a_wrong_edit_gets_a_second_try_and_a_track_that_is_not_there_none(ask: Ask, gate: Gate) -> None:
    answers = iter([lines({**CHOP, "every": 20}), lines(CHOP), lines({**CHOP, "track": "Flute"}), lines({"do": "gate", "track": "Pad"}), "No."])  # fmt: skip
    one, server = ask(lambda _b: next(answers))
    assert one.say("chop the pad in bars 9 to 12").changed == ["Pad chopped every 2 beats, bars 9 to 12"]
    assert "a gate is 1 to 8 beats long" in server.asked[1]["messages"][-1]["content"]
    assert "no track 'Flute'" in one.say("chop the flute").failed and len(server.asked) == 3
    assert "every" in one.say("chop it").left_out[0]["why"] and len(server.asked) == 5


def test_what_its_message_does_not_say_is_doubted(ask: Ask, gate: Gate) -> None:
    one, _server = ask(lambda _b: lines(CHOP))
    assert "you didn't say bars 9 to 12" in one.say("chop the pad in bars 13 to 16").doubts[0]["why"]
    one.undo()
    assert one.say("chop the pad fast in bars 9 to 12").doubts[0]["why"] == "this isn't fast"


def test_versions_by_the_model_and_by_zpkt(ask: Ask, gate: Gate, song: Project) -> None:
    one, server = ask(lambda b: lines({**CHOP, "every": 1 if "quickly" in b["messages"][-1]["content"] else 4}))
    turn = one.say("chop the pad somehow in bars 9 to 12")
    assert [v["edits"][0]["every"] for v in turn.versions] == [4, 1] and len(server.asked) == 2
    turn = one.say("chop the pad in bars 9 to 12, let me choose")  # one answer, and zpkt has two ways to do it
    assert [v["changed"] for v in turn.versions] == [[f"Pad chopped every {n} beats, bars 9 to 12"] for n in (1, 2)]
    assert len(server.asked) == 3 and all(v["after"] for v in turn.versions) and turn.before
    assert "edits" not in Project.load(song.dir).data
    assert one.keep(turn.id, "B").lines == Project.load(song.dir).data["edits"]


def test_the_song_is_asked_first(ask: Ask, gate: Gate) -> None:
    def says(body: Row) -> str:
        now = body["messages"][-1]["content"]
        return lines(CHOP) if "THE SONG SAYS" in now else lines({"do": "count" if "the pad" in now else "peak"})

    one, server = ask(says)
    assert one.say("chop the pad in bars 9 to 12").changed
    assert "THE SONG SAYS:\n7 tracks\n" in server.asked[-1]["messages"][-1]["content"]
    asked = len(server.asked)
    turn = one.say("is anything chopped?")  # this answer is the person's, and nobody else reads it
    assert turn.said == "It is there." and not turn.failed and len(server.asked) == asked + 1


def test_a_kind_that_tells_something_new_waits_for_a_word(
    ask: Ask, gate: Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ZPKT_DAW_CHAT_TELLS", "knobs")
    config.rig.cache_clear()
    one, server = ask(lambda _b: lines(CHOP))
    turn = one.say("chop the pad in bars 9 to 12")
    assert '"do":"gate"' not in json.dumps(server.asked) and not turn.edits
    assert '"gates" stands in daw_chat_tells' in turn.said and "how often a track is switched" in turn.said
    monkeypatch.setattr(Gate, "leaves", "")
    assert one.say("chop the pad in bars 9 to 12").edits


def test_no_line_can_be_taken_for_two(gate: Gate, song: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Gate, "lines", lambda *_: ["Pad.volume=-6dB; Kick.on=false"])
    with pytest.raises(ProjectError, match="can't have a ';'"):
        chat_kinds.lines(song, CHOP)


def test_a_part_that_no_track_has_is_not_missed_when_a_kind_did_it(
    ask: Ask, gate: Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Gate, "plain", lambda *_: "A crash, chopped")
    one, _server = ask(lambda _b: lines(CHOP))
    assert not one.say("chop the crash in bars 9 to 12").left_out


# ---- the kinds that there are ------------------------------------------------------------------------------------------


def test_each_kind_has_words_of_its_own() -> None:
    seen = set(chat_words.KINDS)
    for kind in chat_kinds.every():
        assert kind.name.isalpha() and kind.name.islower() and kind.does and not (kind.does | kind.looks) & seen
        seen |= kind.does | kind.looks


DATA = Path(__file__).parents[2] / "scripts/data"
PLAIN = set(chat_words.KINDS)
WANTS_MORE = ("compressor", "transpose", "new synth")  # what else a message without a list of right edits asks for


def everyday() -> list[tuple[str, Row]]:
    """All made-up messages of scripts/data that plain edits, or none, are the answer to, each with its song."""
    out = list[tuple[str, Row]]()
    files = [json.loads((DATA / f"{name}.json").read_text()) for name in ("agent_asks", "planner_asks", "several_asks")]
    songs = {name: given for held in files for name, given in held["songs"].items()}
    for held in files:
        for one in held["asks"]:
            words = str(one.get("ask") or one["say"])
            want = [e for some in (one.get("want") or []) for e in (some if isinstance(some, list) else [some])]
            if {e["do"] for e in want} <= PLAIN and not any(word in words.lower() for word in WANTS_MORE):
                out.append((words, songs[one["song"]]))
    return out


def test_everyday_messages_go_out_as_ever() -> None:
    """None of them hears of another kind. So what the model reads for them is the same to the letter, and nobody has to
    measure again how often it is right (December 29, 2026: 97 of 100)."""
    all_ = everyday()
    assert len(all_) > 150
    for words, given in all_:
        tracks = [
            {"role": "other", "heard": [[1, given["bars"]]], "hush": "", "plays": [], **t} for t in given["tracks"]
        ]
        state = {**given, "tracks": tracks}
        found = [kind.name for kind in chat_kinds.every() if kind.wanted(words, state, [])]
        assert not found, words


def test_a_message_without_another_kind_is_asked_as_ever(ask: Ask, song: Project) -> None:
    one, _server = ask(lambda _b: "")
    rules, told, each = one.question("hats down 2 dB")
    assert (rules, told) == (chat_words.RULES, chat_words.told(chat_words.state(song)))
    assert each == [[("user", "hats down 2 dB")]]
