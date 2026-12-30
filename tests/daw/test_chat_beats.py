"""zpkt.daw.chat_beats: clips by the beat, back again, and what a message asked for in vain. No model is asked here.

The messages of the evening of December 29, 2026, are in here, on a song with clips like those that they were about."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import json
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw.test_chat import Ask, Row, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from zpkt.daw import chat_checks, chat_kinds, chat_tracks, chat_words, edits, openrouter
from zpkt.daw.chat_beats import KIND, put_there
from zpkt.daw.model import Project, ProjectError

TRY = "Try starting the clips on different beats in the first measure: 2, 3, 4"
BACK = "Shift them back to where they were and leave them unmuted"
HALF = "Unmute vocals. Also shift the two clips so that they both start on the downbeat"


def shift(**more: Any) -> Row:
    return {"do": "shift", "track": "Vocals", **more}


def says(words: str) -> Row:
    return {"do": "reading", "says": words}


def places(song: Project, track: str = "Vocals") -> list[tuple[float, float]]:
    clips = next(t for t in Project.load(song.dir).tracks if t["name"] == track)["clips"]
    return [(clip["start"], clip["end"]) for clip in clips]


@pytest.fixture
def sung(song: Project) -> Project:
    """The pad is the vocals, with a clip at bar 1, one a bit off the beat in bar 11, and two side by side at the end."""
    file = next(t for t in song.tracks if t["name"] == "Pad")["clips"][0]["file"]
    edits.change(song, "Pad: cut 0 96")
    for at in ("0", "41.5 length=0.5", "80", "84"):
        beat, _, more = at.partition(" ")
        edits.change(song, f"Pad: audio {beat} {file} {more}".strip())
    song.data["tracks"][3]["name"] = "Vocals"  # a line for that would need zpkt in Rust
    song.save()
    return song


@pytest.mark.parametrize(
    ("message", "needs"),
    [
        (TRY, True), (BACK, True), (HALF, True), ("the vocals a beat later", True), ("start the vocals on beat 3", True), ("hats half a beat earlier", True),
        ("move the clip at bar 5 to the offbeat", True), ("nudge the clap an eighth note later", True), ("shift the pad 2 bars later", True),
        ("Replace that first copy of the vocals with the latter two clips in the same lane", True), ("where do the two clips start?", True),
        ("move the clap to bar 9", False), ("nudge the hats up 1 dB", False), ("a kick on every beat", False), ("the beat should be bigger", False),
        ("slide the pad to the left", False), ("the mix clips", False), ("copy the clap from bars 9 to 12 to bar 1", False), ("start from bar 9", False),
    ],
)  # fmt: skip
def test_when_it_is_needed(sung: Project, message: str, needs: bool) -> None:
    assert KIND.wanted(message, chat_words.state(sung), []) is needs


def test_the_model_hears_where_the_clips_are(ask: Ask, sung: Project) -> None:
    one, server = ask(lambda _b: "No.")
    one.say("Replace that first copy of the vocals with the latter two clips in the same lane")
    told = server.asked[-1]["messages"][-1]["content"]
    its = "Vocals: [1,1] to the end of bar 1, [11,2.5] to [11,3], [21,1] to the end of bar 21, [22,1] to the end of bar 22"
    assert its in told and "Kick:" not in told and ".wav" not in told
    assert '"do":"repeat"' in told and '"do":"shift"' in told and told.count("THE CLIPS") == 1
    one.say("hats down 2 dB")
    assert server.asked[-1]["messages"][-1]["content"] == "hats down 2 dB"  # and no more than ever for that


def test_the_clips_of_the_last_edit_are_meant(ask: Ask, sung: Project) -> None:
    one, server = ask(lambda _b: lines(level("Vocals", -1)))
    one.say("vocals down 1 dB")
    one.say("move those clips a beat later")
    told = server.asked[1]["messages"][-1]["content"]
    assert "\nVocals: [1,1]" in told and "\nHats:" not in told


def test_many_clips_are_told_in_short(song: Project) -> None:
    told = chat_words.clips_told(song, "Kick")
    assert told.startswith("Kick: [1,1] to the end of bar 1, ") and ", 12 more, " in told and "[24,1]" in told
    assert chat_words.clips_told(song, "Tops") == "Tops: no clips"
    bus = chat_words.clips_of("move the clips of the tops", song, chat_words.state(song))
    assert chat_words.clips_of("repeat bars 9 to 12 of everything", song, chat_words.state(song)) == ""
    assert "\nHats: " in bus and "\nClap: " in bus and "\nKick" not in bus


def test_a_clip_goes_to_a_beat(ask: Ask, sung: Project) -> None:
    one, _server = ask(lambda _b: lines(shift(clip=[1, 1], to=[1, 2])))
    turn = one.say("start the vocals in bar 1 on beat 2")
    assert turn.lines == ["Vocals: move 0 4 to 1"] and turn.changed == ["Vocals: the clip from bar 1 now starts at bar 1, beat 2"]  # fmt: skip
    assert places(sung)[0] == (1, 5) and not turn.doubts and not turn.left_out and turn.bars[0] == 1
    one.undo()
    assert places(sung)[0] == (0, 4)


def test_all_clips_and_some_of_them(ask: Ask, sung: Project) -> None:
    for message, edit, line, words in (
        ("vocals half a beat later", shift(by=0.5), "Vocals: move 0 88 to 0.5", "Vocals: 4 clips half a beat later, the first now at bar 1, beat 1.5"),
        ("the vocal clips in bars 21 to 22 a beat earlier", shift(bars=[21, 22], by=-1), "Vocals: move 80 88 to 79", "Vocals: 2 clips 1 beat earlier, the first now at bar 20, beat 4"),
        ("copy the last two vocal clips to beat 3 of bar 5", shift(bars=[21, 22], to=[5, 3], copy=True), "Vocals: copy 80 88 to 18", "Vocals: 2 clips from bar 21 also from bar 5, beat 3"),
        ("put the vocal clip at bar 21 to bar 5", shift(clip=[21, 1], to=5), "Vocals: move 80 84 to 16", "Vocals: the clip from bar 21 now starts at bar 5"),
    ):  # fmt: skip
        one, _server = ask(lambda _b, edit=edit: lines(edit))
        turn = one.say(message)
        assert (turn.lines, turn.changed, turn.doubts, turn.left_out) == ([line], [words], [], []), message
        one.undo()


def test_tracks_and_a_bus_move_together(ask: Ask, song: Project) -> None:
    one, _server = ask(lambda _b: lines({"do": "shift", "tracks": ["Tops", "Kick"], "bars": [9, 12], "to": [9, 2]}))
    turn = one.say("start the clips of the tops and the kick in bars 9 to 12 on beat 2")
    assert turn.lines == ["Clap: move 32 48 to 33", "Kick: move 32 48 to 33"]  # the hats have none there
    assert [row["why"] for row in turn.doubts] == ["it covers a piece of the clip from bar 13"] * 2


def test_what_cannot_be_moved(sung: Project) -> None:
    state = chat_words.state(sung)
    for raw, why in (
        (shift(clip=[2, 1], by=1), "no clip begins at"), (shift(bars=[5, 6], by=1), "Vocals has no clip in bars 5 to 6"),
        (shift(by="1"), "number of beats"), (shift(clip=[1, 1], to=[1, 5.5]), "beat goes from 1 to 4"),
        (shift(clip=[1, 1], by=-4), "before the song begins"), ({**shift(by=1), "track": "Reverb"}, "it has no clips"),
        (shift(by=1e6), "far behind"), ({"do": "shift_back"}, "no move to take back"),
    ):  # fmt: skip
        with pytest.raises(ProjectError, match=why):
            KIND.edits(raw, sung, state)


def test_a_piece_of_a_longer_clip_and_the_start_of_the_song(song: Project) -> None:
    edits.change(song, "Hats: cut 0 96")
    edits.change(song, "Hats: copy 0 16 to 0")
    pad = {"do": "shift", "track": "Kick", "clip": [1, 1], "by": -1}
    (edit,) = KIND.edits(pad, song, chat_words.state(song))
    after, made = chat_words.tried(song, [edit])
    assert made == ["Kick: move 1 4 to 0"]
    assert "the first 1 beat of it would be before the song" in KIND.doubt("a beat earlier", pad, edit, song)
    long = next(t for t in after.tracks if t["name"] == "Kick")["clips"]
    long[:] = [{**long[0], "start": 0.0, "end": 32.0}]
    (edit,) = KIND.edits({"do": "shift", "track": "Kick", "bars": [3, 3], "by": 1}, after, chat_words.state(after))
    assert KIND.lines(edit, after) == ["Kick: move 8 12 to 9"] and "what plays there 1 beat later" in KIND.plain(edit)


def test_three_places_are_heard_beside_the_song(ask: Ask, sung: Project) -> None:
    """As the model is told to answer, and as it might: three moves without a word between them."""
    each = [shift(clip=[1, 1], to=[1, beat]) for beat in (2, 3, 4)]
    named = [one for beat, edit in zip((2, 3, 4), each, strict=True) for one in (says(f"start on beat {beat}"), edit)]
    for answer in (lines(*named), lines(*each)):
        one, server = ask(lambda _b, answer=answer: answer)
        before = (sung.dir / "project.json").read_bytes()
        turn = one.say(TRY, here={"bars": [1, 8], "at": 1, "id": 0, "key": "now"})
        assert [v["name"] for v in turn.versions] == ["A", "B", "C"] and turn.bars == [1, 8], turn
        assert [v["says"][:15] for v in turn.versions] == [f"start on beat {beat}" for beat in (2, 3, 4)]
        assert [v["lines"] for v in turn.versions] == [[f"Vocals: move 0 4 to {to}"] for to in (1, 2, 3)]
        assert not turn.left_out and not any(v["doubts"] for v in turn.versions) and len(server.asked) == 1
        assert (sung.dir / "project.json").read_bytes() == before  # none is made
        sounds = [sf.read(file)[0] for file in (turn.before, *(v["after"] for v in turn.versions))]
        assert all(np.abs(a - b).max() > 0.01 for n, a in enumerate(sounds) for b in sounds[:n])
    kept = one.keep(turn.id, "B")
    assert kept.kept == "B" and places(sung)[0] == (2, 6)


def test_clips_that_go_to_one_place_keep_their_distance(ask: Ask, sung: Project) -> None:
    """One by one the second would cover the first. DeepSeek had this message wrong twice in the first test (December 29, 2026)."""
    each = [(says(f"start on beat {n}"), *(shift(clip=[bar, 1], to=[1, n]) for bar in (21, 22))) for n in (2, 3)]
    for answer in (lines(*(one for some in each for one in some)), lines(*(one for some in each for one in some[1:]))):
        one, _server = ask(lambda _b, answer=answer: answer)
        turn = one.say("try the last two clips on beats 2 and 3 of bar 1")
        assert [v["lines"] for v in turn.versions] == [["Vocals: move 80 88 to 1"], ["Vocals: move 80 88 to 2"]]
    one, _server = ask(lambda _b: lines(*each[0][1:]))
    assert one.say("start the last two clips on beat 2").lines == ["Vocals: move 80 88 to 1"]
    one.undo()
    apart = lines(shift(clip=[21, 1], to=[1, 2]), shift(clip=[22, 1], to=[9, 2]), shift(to=[1, 2]))
    assert KIND.readings("", [("", [apart])], sung, chat_words.state(sung)) == [("", [apart])]


def test_the_clips_are_those_that_were_just_put_there(ask: Ask, sung: Project) -> None:
    """The model moved all clips of the track, and inside the bar where they were: 9 of 10 answers on December 29, 2026."""
    put = lines({"do": "copy", "track": "Vocals", "bars": [21, 21], "goal": 3}, {"do": "copy", "track": "Vocals", "bars": [22, 22], "goal": 6})  # fmt: skip
    for bar in (3, 1):  # the two ways in which it had it wrong
        answers = iter(
            [put, lines(*(one for n in (2, 3, 4) for one in (says(f"start on beat {n}"), shift(to=[bar, n]))))]
        )
        one, server = ask(lambda _b, answers=answers: next(answers))
        one.say("copy the last two vocal clips to bars 3 and 6")
        turn = one.say(TRY)
        assert [v["lines"] for v in turn.versions] == [[f"Vocals: move 8 24 to {to}"] for to in (1, 2, 3)]
        assert {row["why"] for v in turn.versions for row in v["doubts"]} == {
            "it covers a piece of the clip from bar 1"
        }
        assert '"track":"Vocals","bars":[3, 6]' in server.asked[-1]["messages"][-1]["content"]
        one.undo()
        assert len(places(sung)) == 4
        assert one._state(sung)["put"] == {}  # what was undone is not there


@pytest.mark.parametrize(
    ("message", "raw", "becomes"),
    [
        ("start the clips a beat later", shift(by=1), {"bars": [3, 6], "by": 1}), ("shift them a beat later", shift(by=1), {"bars": [3, 6], "by": 1}),
        ("shift all the clips a beat later", shift(by=1), {}), ("the clips of the vocals a beat later", shift(by=1), {}), ("vocals a beat later", shift(by=1), {}),
        ("start the clip on beat 2", shift(clip=[1, 1], by=1), {}), ("the clips a beat later", {**shift(by=1), "track": "Kick"}, {}),
        ("start the clips on beat 2 of the first bar", shift(bars=[3, 6], to=[3, 2]), {"bars": [3, 6], "to": [1, 2]}), ("start the clips on beat 2.5 of the first bar", shift(by=1.5), {"bars": [3, 6], "to": [1, 2.5]}),
        ("start the clips on beat 2 of the first bar of the break", shift(bars=[3, 6], to=[3, 2]), {}), ("start the clips on beat 2", shift(bars=[3, 6], to=[3, 2]), {}),
        ("the last two vocals on beat 2 of the first bar", shift(bars=[21, 22], to=[21, 2]), {}), ("the clips on beat 2 of the first bar", shift(to="soon"), {"bars": [3, 6], "to": "soon"}),
    ],
)  # fmt: skip
def test_which_clips_and_which_first_bar(sung: Project, message: str, raw: Row, becomes: Row) -> None:
    file = sung.track("Vocals")["clips"][0]["file"]
    for at in (8, 20):
        edits.change(sung, f"Vocals: audio {at} {file} length=4")
    state = {**chat_words.state(sung), "put": {"Vocals": [3, 6]}}
    ((_says, (text,)),) = KIND.readings(message, [("", [lines(raw)])], sung, state)
    assert chat_words.read(text)[0] == [{"do": "shift", "track": "Vocals", **becomes} if becomes else raw]


def test_the_first_bar_may_be_the_one_that_they_begin_in(ask: Ask, sung: Project) -> None:
    """Far from the start of the song that is a fair reading, so it is made and said."""
    one, _server = ask(lambda _b: lines(shift(bars=[21, 22], to=[21, 2])))
    turn = one.say("start the last two vocal clips on beat 2 of the first measure")
    assert turn.lines == ["Vocals: move 80 88 to 81"]
    assert [row["why"] for row in turn.doubts] == ["you said the first measure, and this is bar 21, where they begin"]


def test_where_the_last_edits_put_clips() -> None:
    turns = [
        {"edits": [{"do": "copy", "track": "Pad", "bars": [1, 4], "goal": 9}, {"do": "copy", "track": "Kick", "bars": [1, 1], "goal": 2}]},
        {"edits": [{"do": "repeat", "track": "Vocals", "bars": [40, 40], "into": [2, 2], "goal": 2}, {"do": "repeat", "track": "Vocals", "bars": [96, 96], "into": [10, 12], "goal": 10}, level("Pad", 1)]},
        {"edits": [{"do": "shift", "track": "Kick", "from": 4.0, "until": 8.0, "beats": 1.0}]},
    ]  # fmt: skip
    names = ["Vocals", "Kick", "Pad"]
    assert put_there(turns, names) == {"Kick": [2, 3], "Vocals": [2, 12], "Pad": [9, 12]}
    assert put_there(turns, ["Pad"]) == {"Pad": [9, 12]} and put_there([], names) == {} == put_there(turns, [])


def test_shift_them_back_takes_back_the_last_move_alone(ask: Ask, sung: Project) -> None:
    answers = iter([lines(shift(bars=[21, 22], by=1)), lines(level("Vocals", -2)), lines({"do": "shift_back"}), lines({"do": "shift_back"})])  # fmt: skip
    one, server = ask(lambda _b: next(answers))
    was = places(sung)
    one.say("the vocal clips in bars 21 to 22 one beat later")
    one.say("vocals down 2 dB")
    assert places(sung) != was
    turn = one.say(BACK)
    assert "The last move: Vocals: 2 clips 1 beat later" in server.asked[-1]["messages"][-1]["content"]
    assert places(sung) == was and turn.lines == ["Vocals: move 81 89 to 80"]
    assert turn.changed == ["Vocals back where it was, from bar 21"] and not turn.doubts and not turn.left_out
    assert Project.load(sung.dir).data["edits"][-2:] == ["Vocals.volume=-17dB", "Vocals: move 81 89 to 80"]
    assert "no move to take back" in one.say("shift them back").failed  # it is back already
    assert "so there is no move to take back" in server.asked[-1]["messages"][-1]["content"]


def test_a_plain_move_and_one_of_several_go_back_too(ask: Ask, sung: Project) -> None:
    two = lines(says("a"), shift(clip=[1, 1], to=[1, 2]), says("b"), shift(clip=[1, 1], to=[1, 3]))
    answers = iter([lines({"do": "move", "track": "Vocals", "bars": [21, 22], "goal": 5}), two, *[lines({"do": "shift_back"})] * 2])  # fmt: skip
    one, _server = ask(lambda _b: next(answers))
    was = places(sung)
    one.say("move the vocals from bars 21 to 22 to bar 5")
    moved = places(sung)
    one.keep(one.say("try the first clip on beats 2 and 3").id, "B")
    one.say("move that back")
    assert places(sung) == moved
    one.say("move it back where it was")
    assert places(sung) == was


def test_what_a_move_covered_is_told(ask: Ask, sung: Project) -> None:
    answers = iter([lines(shift(clip=[21, 1], by=1)), lines({"do": "shift_back"})])
    one, _server = ask(lambda _b: next(answers))
    turn = one.say("the vocal clip at bar 21 a beat later")
    assert [row["why"] for row in turn.doubts] == ["it covers a piece of the clip from bar 22"]
    turn = one.say("shift it back")
    assert places(sung)[2] == (80, 84) and [row["why"] for row in turn.doubts] == [
        "the clip from bar 22 had lost a piece to that move, and only Undo on that message brings it back"
    ]


def test_what_the_message_does_not_say_is_doubted(ask: Ask, sung: Project) -> None:
    for message, edit, why in (
        ("vocals a beat earlier", shift(by=1), "you said earlier, and this is 1 beat later"),
        ("start the vocal clip in bar 1 on beat 2", shift(clip=[1, 1], to=[1, 3]), "you didn't say beat 3"),
        ("the vocals in bars 21 to 22 a beat later", shift(by=1), "you named a place, and this changes the whole song"),
    ):
        one, _server = ask(lambda _b, edit=edit: lines(edit))
        assert [row["why"] for row in one.say(message).doubts] == [why], message
        one.undo()


def test_half_a_message_is_not_dropped_in_silence(ask: Ask, sung: Project) -> None:
    """The quick model unmuted the vocals and said nothing of the clips. The stronger one gets that part, and if it has nothing
    either, the person is told."""
    edits.change(sung, "Vocals.on=false")
    sung.save()
    part = "shift the two clips so that they both start on the downbeat"
    unmute = {"do": "unmute", "track": "Vocals"}

    def by(careful: str) -> Any:
        return lambda body: careful if body["model"] == openrouter.CAREFUL.model else lines(unmute)

    one, server = ask(by(lines(shift(bars=[21, 22], to=[1, 1]))))
    turn = one.say(HALF)
    assert len(server.asked) == 2 and part in server.asked[-1]["messages"][-1]["content"]
    assert turn.changed == ["Vocals on again", "Vocals: 2 clips 20 bars earlier, the first now at bar 1"] and not turn.left_out  # fmt: skip
    one.undo()
    one, _server = ask(by(""))
    turn = one.say(HALF)
    assert turn.changed == ["Vocals on again"] and [row["edit"] for row in turn.left_out] == [part]
    one.undo()
    one, _server = ask(by("They start on beat 1 of bars 21 and 22 already."))
    turn = one.say(HALF)
    assert turn.said == "They start on beat 1 of bars 21 and 22 already." and not turn.left_out


def test_which_parts_are_undone(song: Project) -> None:
    its = chat_checks.song_of(chat_words.state(song))
    down, mute = level("Kick", -2), {"do": "mute", "track": "Pad"}
    for message, made, left in (
        ("kick down 2 dB and mute the pad", [down], ["mute the pad"]), ("kick down 2 dB, then copy the clap to bar 1", [down], ["copy the clap to bar 1"]),
        ("kick down 2 dB and mute the pad", [down, mute], []), ("mute the pad, don't move the kick", [mute], []), ("mute the pad and move the fader of the kick down 2 dB", [mute, down], []),
        ("move the kick to the left", [{"do": "pan"}], []), ("can you mute the pad", [mute], []), ("does the kick start on the downbeat? mute it", [], []),
    ):  # fmt: skip
        assert chat_checks.undone(its, message, made) == left, message


def test_an_old_name_never_reaches_the_model(ask: Ask, sung: Project) -> None:
    """A track was renamed by a command, after a message. The model took its old name out of that, and edited nothing."""
    one, server = ask(lambda _b: lines(level("Vocals", -1)))
    one.say("vocals down 1 dB")
    sung = Project.load(sung.dir)
    sung.data["tracks"][3] |= {"name": "Lead voice", "was": "Vocals"}
    sung.save()
    turn = one.say("a bit less")  # it answers with the old name, and that is still the same track
    told = json.dumps(server.asked[-1]["messages"][1:])
    assert "Vocals" not in told.replace("vocals down 1 dB", "") and "Lead voice" in told
    assert turn.edits == [level("Lead voice", -1)]


def test_names_of_now() -> None:
    song = {"tracks": [{"name": "Vox", "was": "Audio 1"}, {"name": "Low"}]}
    rename = {"do": "rename", "track": "Bass", "names": {"Bass": "Low"}}
    turns = [{"edits": [level("Audio 1", -1), level("Bass", -1), level("Gone", -1)]}, {"edits": [rename]}]
    out = chat_tracks.with_names_of_now(turns, song)
    assert [edit["track"] for edit in out[0]["edits"]] == ["Vox", "Low", "Gone"] and out[1] == turns[1]


def test_its_lines_are_the_same_every_time(sung: Project) -> None:
    (edit,) = KIND.edits(shift(clip=[11, 2.5], by=1 / 3), sung, chat_words.state(sung))
    assert KIND.lines(edit, sung) == KIND.lines(json.loads(json.dumps(edit)), sung)
    after, _made = chat_words.tried(sung, [edit])
    assert len(next(t for t in after.tracks if t["name"] == "Vocals")["clips"]) == 4  # no splinter is left
    assert chat_kinds.told(edit) == {"do": "shift", "track": "Vocals", "by": 1 / 3, "clip": [11, 2.5]}
