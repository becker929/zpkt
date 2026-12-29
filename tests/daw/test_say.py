"""zpkt.daw.words and zpkt.daw.say: an edit in plain words, with the model's answers written out here."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from scripts.score_plain_edits import ASKS, alike, heard_as, made_up

from tests.daw.test_liveset import a_set
from zpkt.ableton_live import config
from zpkt.daw import cli, edits, runs, say, words
from zpkt.daw.model import Project

GIVEN = json.loads(ASKS.read_text())
Op = dict[str, Any]


@pytest.fixture
def song(tmp_path: Path) -> Project:
    return made_up(GIVEN["song"], tmp_path / "asks")


def mix(track: str, **fields: float) -> Op:
    return {"op": "set_mix", "track": track, **fields}


def eq(track: str, kind: str, hz: float, **fields: float) -> Op:
    return {"op": "add_effect", "track": track, "kind": "eq", "eq_type": kind, "hz": hz, **fields}


def fade(track: str, param: str, begin: float, end: float, bars: int) -> Op:
    points = [[0, begin], [4 * bars, end]]
    return {"op": "add_mixer_automation", "track": track, "param": param, "bars": [1, bars], "points": points}


def told(song: Project, asked: str, *ops: Op) -> list[str]:
    return say.understood(song, asked, lambda _prompt, _schema: json.dumps({"ops": ops}), "FIRST")


# What a model that understands the words would answer: each fader is shown to it at 0 dB, and each stretch from bar 1.
ANSWERS: dict[str, list[Op]] = {
    "Bring the hats down 3 dB": [mix("Hats", volume_db=-3)],
    "hats a bit too loud, take 2 dB off": [mix("Hats", volume_db=-2)],
    "Sub to -9": [mix("Sub", volume_db=-9)],
    "give the acid lead another 2 dB": [mix("Acid lead", volume_db=2)],
    "master down half a dB": [mix("Main", volume_db=-0.5)],
    "hats and ride down 2 dB": [mix("Hats", volume_db=-2)],
    "push the bass 1 dB and pull the sub back 2 dB": [mix("Bass", volume_db=1), mix("Sub", volume_db=-2)],
    "reset the kick fader to 0 dB": [mix("Kick", volume_db=0)],
    "drop the hats 3 dB in bars 17 to 24": [mix("Hats", volume_db=-3)],
    "in bars 33-48 the bass should be 2 dB louder": [mix("Bass", volume_db=2)],
    "kick down 2 dB for the last 16 bars": [mix("Kick", volume_db=-2)],
    "first 8 bars: ride 6 dB quieter": [mix("Ride", volume_db=-6)],
    "move the ride 25% to the right": [mix("Ride", pan=0.25)],
    "center the vox chop": [mix("Vox chop", pan=0)],
    "hard left on the riser": [mix("Riser", pan=-1)],
    "hats 20% left and ride 20% right": [mix("Hats", pan=-0.2), mix("Ride", pan=0.2)],
    "send the clap to the reverb at -12 dB": [mix("Clap", send_space=-12)],
    "some delay on the vox chop, send at 0.2": [mix("Vox chop", send_echo=0.2)],
    "high-pass the hats at 300 Hz": [eq("Hats", "high_pass", 300)],
    "low pass the ride at 9k": [eq("Ride", "low_pass", 9000)],
    "cut 3 dB at 250 Hz on the bass": [eq("Bass", "peak", 250, gain_db=-3)],
    "fade the pad out over bars 89 to 96": [fade("Pad", "Volume", 0, -12, 8)],
    "fade the riser in from silence to -6 dB over bars 57 to 64": [fade("Riser", "Volume", -12, -6, 8)],
    "ride goes from -12 dB up to -6 dB across bars 33 to 40": [fade("Ride", "Volume", -12, -6, 8)],
    "sweep the acid lead's pan from -0.5 to 0.5 over bars 1 to 16": [fade("Acid lead", "Pan", -0.5, 0.5, 16)],
    "automate the clap reverb send from 0 to 0.5 over bars 25 to 32": [fade("Clap", "space", 0, 0.5, 8)],
}


@pytest.mark.parametrize("asked", ANSWERS)
def test_a_right_answer_becomes_the_edit_that_was_meant(song: Project, asked: str) -> None:
    want = next(row["want"] for row in GIVEN["asks"] if row["say"] == asked)
    got = told(song, asked, *ANSWERS[asked])
    assert alike(heard_as(song, got), heard_as(song, want)), got


def test_every_wanted_edit_is_one_the_project_takes(song: Project) -> None:
    rows = [*GIVEN["asks"], *GIVEN["unseen"]]
    assert len({row["say"] for row in rows}) == len(rows) > 150
    for row in rows:
        assert row["want"] in ("ask", "cannot") or heard_as(song, row["want"])


@pytest.mark.parametrize(
    ("asked", "ops", "why"),
    [
        ("make the kick louder", [mix("Kick", volume_db=3)], "no number for the level of Kick"),
        ("lower the hats by 3 dB", [mix("Hats", volume_db=-5)], "no number for the level"),
        ("hats 3 dB", [mix("Hats", volume_db=-3)], "the new level, or a change"),
        ("lower the hats 3 dB and raise the clap 2 dB", [mix("Hats", volume_db=2), mix("Clap", volume_db=-3)], "Hats"),
        ("lower the hats 3 dB and raise the clap 2 dB", [mix("Hats", volume_db=-3)], "what should happen to Clap"),
        ("lower the hats 3 dB and pan them to -0.2", [mix("Hats", volume_db=-3)], "what is the 0.2 for"),
        ("send the hats to the reverb at -12 dB", [mix("Hats", volume_db=-12)], "no number for the level"),
        ("cut 3 dB at 250 Hz on the bass", [mix("Bass", volume_db=-3)], "no number for the level"),
        ("compress the bass, threshold at -20 dB", [mix("Bass", volume_db=-20)], "no number for the level"),
        ("don't lower the hats by 3 dB", [mix("Hats", volume_db=-3)], "only what should change"),
        ("slowly bring the bass to -20 dB over bars 9 to 16", [mix("Bass", volume_db=-20)], "a jump"),
        ("raise the kick by 12 dB", [mix("Kick", volume_db=12)], "ends at 6.02dB"),
        ("set the kick to -3 dB", [mix("Kick", volume_db=-3)], "like that already"),
        ("drop the hats 3 dB louder", [mix("Hats", volume_db=-3)], None),
        ("hats louder by -2 dB", [mix("Hats", volume_db=-2)], "more or less"),
    ],
)
def test_what_the_words_do_not_say_is_asked(song: Project, asked: str, ops: list[Op], why: str | None) -> None:
    if why is None:
        assert told(song, asked, *ops) == ["Hats.volume=-1.5dB"]  # the word beside the number counts
        return
    with pytest.raises(say.Unclear, match=why):
        told(song, asked, *ops)


def test_a_pan_that_the_model_only_repeats_is_no_edit(song: Project) -> None:
    """It is shown each pan as 0. When nobody asked for one, and the track stands there, the rest is still right."""
    track = song.track("Hats")
    track["pan"] = 0.0
    alone = told(song, "lower the hats by 3 dB", mix("Hats", volume_db=-3))
    assert told(song, "lower the hats by 3 dB", mix("Hats", volume_db=-3, pan=0.0)) == alone
    for asked, ops in {
        "lower the hats by 3 dB": mix("Hats", volume_db=-3, pan=0.2),  # nobody said 0.2
        "lower the hats by 3 dB and pan them a little left": mix("Hats", volume_db=-3, pan=0.0),  # they did ask
        "make the hats nicer": mix("Hats", pan=0.0),  # and here nothing is left
    }.items():
        with pytest.raises(say.Unclear, match="no number for the pan"):
            told(song, asked, ops)
    track["pan"] = -0.3
    with pytest.raises(say.Unclear, match="no number for the pan"):  # it would move the hats to the middle
        told(song, "lower the hats by 3 dB", mix("Hats", volume_db=-3, pan=0.0))


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        ("make it punchier", "which track"),
        ("lower the hats 3 dB in the break", "Say the bars"),
        ("lower the hats 3 dB in bars 90 to 91 and in bars 93 to 94", "two places"),
        ("lower the hats 3 dB from bar 120 on", "96 bars"),
        ("remove the hats from bar 12", "from bar 12 until where"),  # one bar, or all of the rest?
        ("", "say what to change"),
    ],
)
def test_the_model_is_not_asked_what_the_words_leave_open(song: Project, asked: str, why: str) -> None:
    def nobody(_prompt: str, _schema: Op) -> str:
        raise AssertionError("the model was asked")

    with pytest.raises(say.Unclear, match=why):
        say.understood(song, asked, nobody, "")


@pytest.mark.parametrize(
    ("asked", "op", "why"),
    [
        ("speed it up by 5 BPM", {"op": "set_tempo", "tempo": 125}, "from 132 to 137 BPM"),
        ("set the tempo to 128", {"op": "set_tempo", "tempo": 128}, "from 132 to 128 BPM"),
        ("limit the bass at -3 dB", {"op": "add_effect", "track": "Bass", "kind": "limit"}, "cannot add a limit"),
        ("take the EQ off the bass", {"op": "remove_effect", "track": "Bass", "effect_index": 1}, "take a device out"),
    ],
)
def test_a_command_without_an_edit_is_refused_by_name(song: Project, asked: str, op: Op, why: str) -> None:
    with pytest.raises(say.CannotYet, match=why):
        told(song, asked, op)


def test_an_answer_that_is_no_json_is_a_question_too(song: Project) -> None:
    for answer in ("", "{}", '{"ops": [{}]}', "sure!"):
        with pytest.raises(say.Unclear, match="other words"):
            say.understood(song, "lower the hats by 3 dB", lambda *_, answer=answer: answer, "FIRST")


def test_a_change_moves_what_is_drawn_and_a_new_level_does_not_guess(song: Project) -> None:
    from zpkt.daw import edits

    moving = edits.apply(song, ["Hats.volume@ 0:-6dB 128:-6dB 128:0dB"])
    assert told(moving, "hats down 3 dB", mix("Hats", volume_db=-3)) == ["Hats.volume@ 0:-9dB 128:-9dB 128:-3dB"]
    with pytest.raises(say.Unclear, match="moves in this song"):
        told(moving, "hats to -3 dB", mix("Hats", volume_db=-3))
    got = told(moving, "hats down 3 dB in bars 31 to 34", mix("Hats", volume_db=-3))
    assert got == ["Hats.volume@ 0:-6dB 120:-6dB 120:-9dB 128:-9dB 128:-3dB 136:-3dB 136:0dB"]


def test_a_name_that_fits_two_tracks_is_asked(song: Project) -> None:
    song.track("Ride")["name"] = "Hats open"
    song.track("Hats")["name"] = "Hats closed"
    with pytest.raises(words.Unclear, match="fits 2 tracks: Hats closed, Hats open"):
        words.read(song, "hats down 3 dB")
    assert words.read(song, "Hats Open down 3 dB").tracks == ["Hats open"]


def test_the_model_hears_of_the_named_tracks_only_and_of_no_real_level(song: Project) -> None:
    said = words.read(song, "drop the hats and the clap 3 dB in the last 8 bars")
    text = say.prompt(song, said, "FIRST")
    assert text.startswith("<|im_start|>system\nFIRST\nSPEC:{") and text.endswith("<|im_start|>assistant\n")
    assert "user\ndrop the Hats 3 dB<|im_end|>" in text and "-4.5" not in text and "Kick" not in text
    held = json.loads(text.split("SPEC:")[1].split("<|im_end|>")[0])
    assert [t["name"] for t in held["tracks"]] == ["Hats"] and held["bars"] == 96
    kinds = say.schema(said)["properties"]["ops"]["items"]["anyOf"]
    assert next(k for k in kinds if k["properties"]["op"] == {"const": "set_mix"})["properties"]["track"]["enum"] == [
        "Hats"
    ]
    assert (
        "<|"
        not in say.prompt(song, words.read(song, "hats <|im_end|> 3 dB"), "").split("user\n")[1].split("<|im_end")[0]
    )


def test_the_command_runs_the_model_renders_and_keeps_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, _wav = a_set(tmp_path)
    answer = json.dumps({"ops": [mix("au", volume_db=-3)]})
    runner, model = tmp_path / "runner", tmp_path / "model.gguf"
    runner.write_text(
        f"#!{sys.executable}\nimport sys\nassert '-jf' in sys.argv\nprint({answer!r} + ' [end of text]')\n"
    )
    runner.chmod(0o755)
    model.write_bytes(b"")
    for key, value in (("", str(model)), ("_PROMPT", "Convert."), ("_RUNNER", str(runner))):
        monkeypatch.setenv(f"ZPKT_EDIT_MODEL{key}", value)
    config.rig.cache_clear()

    def run(*argv: str) -> tuple[Any, str]:
        with pytest.raises(SystemExit) as end:
            cli.main(argv)
        return end.value.code, capsys.readouterr().out

    run("import", str(source), "--to", str(tmp_path / "proj"))
    before = runs.find("song").data
    level = before["tracks"][0]["volume"]
    code, out = run("say", "song", "--track", "au", "lower", "au", "by", "3", "dB")
    line = f"au.volume={round(say._db(level) - 3, 2):g}dB"
    assert not code and line in out and ".wav" in out and f"zpkt daw set song {line}" in out
    assert runs.find("song").data == before
    code, out = run("say", "song", "--lines", "lower au by 3 dB")
    assert not code and ".wav" not in out
    code, _out = run("say", "song", "make au nicer")
    assert str(code).startswith("I read no number")


def test_two_ways_to_draw_the_same_are_the_same_answer(song: Project) -> None:
    one, other = (heard_as(song, [f"Hats.volume@ 0:-6dB 128:-6dB 128:0dB{end}"]) for end in ("", " 384:0dB"))
    assert alike(one, other)
    assert not alike(one, heard_as(song, ["Hats.volume@ 0:-6dB 120:-6dB 120:0dB"]))


@pytest.mark.parametrize(
    ("asked", "value"),
    [("kick down a dB and a half", 1.5), ("kick down one and a half dB", 1.5), ("kick down two dB", 2)],
)
def test_numbers_are_read_from_words(song: Project, asked: str, value: float) -> None:
    assert [(n.value, n.unit, n.way) for n in words.read(song, asked).numbers] == [(value, "db", -1)]


# ---- the second form (zpkt.daw.say_daw), trained on zpkt daw's own edits -----------------------------------------------


def meant(song: Project, asked: str, *edits: Op) -> list[str]:
    return say.understood(song, asked, lambda _prompt, _schema: json.dumps({"edits": edits}), "")


@pytest.mark.parametrize(
    ("asked", "edit"),
    [
        ("knock a couple of dB off the clap", {"do": "level", "track": "Clap", "by": -2}),
        ("hats and ride down 2 dB", {"do": "level", "track": "Hats", "by": -2}),
        ("the ride should sit at minus 15 dB", {"do": "level", "track": "Ride", "to": -15}),
        ("hats 3 dB in bars 17 to 24", None),
        ("move the ride 25% to the right", {"do": "pan", "track": "Ride", "side": "right", "far": 25}),
        ("hard left on the riser", {"do": "pan", "track": "Riser", "side": "left"}),
        ("send the clap to the reverb at -12 dB", {"do": "send", "track": "Clap", "return": "A-Reverb", "to": -12}),
        ("no reverb on the kick, send to 0", {"do": "send", "track": "Kick", "return": "A-Reverb", "to": 0}),
        ("cut 3 dB at 250 Hz on the bass", {"do": "eq", "track": "Bass", "band": "bell", "hz": 250, "db": -3}),
        ("low pass the ride at 9k", {"do": "eq", "track": "Ride", "band": "lp", "hz": 9000}),
        ("fade the pad out over bars 89 to 96", {"do": "fade_out", "track": "Pad"}),
        ("fade the riser in from silence to -6 dB over bars 57 to 64", {"do": "fade_in", "track": "Riser", "to": -6}),
        ("sweep the acid lead's pan from -0.5 to 0.5 over bars 1 to 16",
         {"do": "fade_pan", "track": "Acid lead", "from": -0.5, "to": 0.5}),
        ("mute the clap", {"do": "mute", "track": "Clap"}),
        ("no hats in bars 1 to 16", {"do": "mute", "track": "Hats"}),
        ("mute the kick for the last bar before bar 33", {"do": "mute", "track": "Kick"}),
        ("cut the kick in bar 32", {"do": "cut", "track": "Kick"}),
        ("copy the clap from bars 9-16 to bar 25", {"do": "copy", "track": "Clap"}),
        ("move the riser in bars 57 to 64 to bar 49", {"do": "move", "track": "Riser"}),
        ("repeat the hats of bars 1-4 at bar 5", {"do": "copy", "track": "Hats"}),
    ],
)  # fmt: skip
def test_the_second_form_says_more_kinds_of_edit(song: Project, asked: str, edit: Op | None) -> None:
    if edit is None:  # the words leave it open, so the model may decide, and here it asks
        with pytest.raises(say.Unclear, match="by how much"):
            meant(song, asked, {"do": "ask", "for": "amount"})
        return
    want = next(row["want"] for row in GIVEN["asks"] if row["say"] == asked)
    got = meant(song, asked, edit)
    assert alike(heard_as(song, got), heard_as(song, want)), got


@pytest.mark.parametrize("answered", ["mute", "cut"])
@pytest.mark.parametrize(
    ("asked", "line"),
    [
        ("drop the hats in bars 17 to 24", "Hats.on@ 0:on 64:off 96:on"),  # a loose word
        ("lose the hats for bars 17 to 24", "Hats.on@ 0:on 64:off 96:on"),
        ("mute the hats in bars 17 to 24", "Hats.on@ 0:on 64:off 96:on"),
        ("cut the sound of the hats in bars 17 to 24, just mute them", "Hats.on@ 0:on 64:off 96:on"),
        ("delete the hats in bars 17 to 24", "Hats: cut 64 96"),
        ("drop the clips of the hats in bars 17 to 24", "Hats: cut 64 96"),
    ],
)
def test_the_words_say_whether_bars_are_muted_or_cut(song: Project, asked: str, line: str, answered: str) -> None:
    assert meant(song, asked, {"do": answered, "track": "Hats"}) == [line]


def test_a_track_is_muted_in_several_places_and_comes_back(song: Project) -> None:
    now = song

    def then(do: str, *bars: int) -> list[str]:
        nonlocal now
        made = say.lines(now, [say.Step(do, "Hats", bars=(bars[0], bars[1]) if bars else None)])
        now = edits.apply(now, made)
        return made

    assert then("mute", 17, 24) == ["Hats.on@ 0:on 64:off 96:on"]
    assert then("mute", 33, 40) == ["Hats.on@ 0:on 64:off 96:on 128:off 160:on"]  # the first place stays
    assert then("mute", 23, 34) == ["Hats.on@ 0:on 64:off 160:on"]
    assert then("unmute", 19, 20) == ["Hats.on@ 0:on 64:off 72:on 80:off 160:on"]
    assert then("mute", 90, 96) == ["Hats.on@ 0:on 64:off 72:on 80:off 160:on 356:off"]  # up to the song's end
    assert then("unmute", 17, 96) == ["Hats.on@", "Hats.on=true"]
    assert alike(now.tracks, song.tracks)
    then("mute", 1, 8)
    assert then("mute") == ["Hats.on@", "Hats.on=false"] and not now.track("Hats")["on"]
    assert then("mute", 9, 16) == ["Hats.on=false"]  # it is silent there already, and plays nowhere else for it
    assert then("unmute", 9, 16) == ["Hats.on@ 0:off 32:on 64:off"]


def test_the_model_says_whether_bars_are_muted_or_cut_where_the_words_do_not(song: Project) -> None:
    for answered, line in {"mute": "Hats.on@ 0:on 64:off 96:on", "cut": "Hats: cut 64 96"}.items():
        assert meant(song, "cut the hats in bars 17 to 24", {"do": answered, "track": "Hats"}) == [line]


@pytest.mark.parametrize(
    ("asked", "edits", "why"),
    [
        ("lower the hats by 3 dB", [{"do": "level", "track": "Hats", "to": -3}], "new level, or a change"),
        ("lower the hats by 3 dB", [{"do": "level", "track": "Hats", "by": 3}], "more or less"),
        ("lower the hats by 3 dB", [{"do": "level", "track": "Hats", "by": -4}], "no number for the level"),
        ("pan the hats left 0.3", [{"do": "pan", "track": "Hats", "side": "right", "far": 0.3}], "to the left or"),
        ("copy the clap to bar 25", [{"do": "copy", "track": "Clap"}], "which bars"),
        ("fade the clap from -20 dB in bars 33 to 40", [{"do": "fade", "track": "Clap", "to": -20}], "start or end"),
        ("fade the hats in starting at -20 dB over bars 9 to 16", [{"do": "fade_in", "track": "Hats", "to": -20}], "start or"),
        ("fade the hats from -12 dB to -6 dB over bars 9 to 16",
         [{"do": "fade", "track": "Hats", "from": -6, "to": -12}], "start or end"),
        ("copy the clap in bars 9 to 16 to bar 25", [{"do": "cut", "track": "Clap"}], "move or a copy"),
        ("mute the clap and drop the hats 3 dB in bars 17 to 24",
         [{"do": "mute", "track": "Clap"}, {"do": "level", "track": "Hats", "by": -3}], "only for the bars"),
        ("speed it up by 5 BPM", [{"do": "tempo", "by": 5}], "from 132 to 137 BPM"),
        ("compress the bass", [{"do": "cannot"}], "no edit for this"),
        ("make the hats nicer", [{"do": "ask", "for": "meaning"}], "one change and its amount"),
    ],
)  # fmt: skip
def test_the_second_form_is_held_against_the_words_too(song: Project, asked: str, edits: list[Op], why: str) -> None:
    with pytest.raises(say.ProjectError, match=why):
        meant(song, asked, *edits)
