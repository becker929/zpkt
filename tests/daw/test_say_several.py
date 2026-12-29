"""zpkt.daw.say_several and scripts/score_several.py: one message, several edits. The model's answers are written out here."""

from __future__ import annotations

import json
import math
import threading
from collections import Counter
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from scripts import score_several as score

from zpkt.ableton_live import config
from zpkt.daw import orders, say, say_several
from zpkt.daw.say import Unclear
from zpkt.daw.say_several import Message, Song, checked, plainly, reading

Edit = dict[str, Any]
GIVEN = json.loads(score.OPEN.read_text())
SONG = Song(
    ["Kick", "Hats", "Clap", "Bass", "Vox LD", "Vox DBL", "Main"],
    ["Reverb", "Delay"],
    96,
    {"Intro": (1, 16), "Drop 1": (33, 48), "Break": (49, 64), "Drop 2": (65, 88)},
    {"Bass": {"Auto Filter": ["Frequency", "Resonance"]}},
)


def whys(asked: str, *edits: Edit) -> list[str]:
    return [one.why for one in checked(SONG, asked, json.dumps({"edits": edits})).made]


@pytest.mark.parametrize(
    ("typed", "read"),
    [
        ("two and a half dB", "2.5 dB"), ("three point five dB down", "3.5 dB down"), ("round two fifty", "round 250"),
        ("at one-eighty", "at 180"), ("a hundred and thirty-one", "131"), ("a dB and a half", "1.5 dB"),
        ("half a dB", "0.5 dB"), ("minus 6", "-6"), ("30 left in drop one and thirty right", "30 left in drop 1 and 30 right"),
        ("two hundred hertz", "200 hertz"), ("a couple of dB", "2 dB"),
    ],
)  # fmt: skip
def test_numbers_in_words(typed: str, read: str) -> None:
    assert plainly(typed) == read


def test_the_right_answer_to_every_open_message_passes_the_checks() -> None:
    for ask in [*GIVEN["asks"], *GIVEN["shots"]]:
        song = score.song_of(GIVEN["songs"][ask["song"]])
        edits, no = score.three_times(song, ask, {"answer": json.dumps({"edits": ask["want"]})})
        assert not no, (ask["say"], no)
        assert [score.judged(edits[way], ask, song.bars)["verdict"] for way in score.STAGES] == ["right"] * 3, ask[
            "say"
        ]


@pytest.mark.parametrize(
    ("asked", "edit", "why"),
    [
        ("hats down 3 dB", {"do": "level", "track": "Hats", "by": -4}, "doesn't say 4"),
        ("hats down 3 dB", {"do": "level", "track": "Hats", "by": 3}, "more or less"),
        ("hats down 3 dB", {"do": "level", "track": "Hats", "to": -3}, "a change, or the new value"),
        ("hats to 6 dB", {"do": "level", "track": "Hats", "to": -6}, "6 or -6"),
        ("hats down 3 dB", {"do": "level", "track": "Clap", "by": -3}, "doesn't name Clap"),
        ("hats down 3 dB", {"do": "level", "track": "Toms", "by": -3}, "no track 'Toms'"),
        ("hats down 3 dB, no wait, 2 dB", {"do": "level", "track": "Hats", "by": -3}, "taken back"),
        ("kick up 1, hats down 2", {"do": "level", "track": "Kick", "by": -2}, "said of another track"),
        ("everything except the kick down 2 dB", {"do": "level", "track": "Kick", "by": -2}, "leaves Kick out"),
        ("vocals down 2 dB", {"do": "level", "track": "Vox LD", "by": -2}, "which track"),
        ("mute the hats in the break", {"do": "mute", "track": "Hats", "bars": [33, 48]}, "doesn't say bars 33 to 48"),
        ("mute the hats in the break", {"do": "mute", "track": "Hats"}, "would change the whole song"),
        ("mute the hats in the second drop", {"do": "mute", "track": "Hats", "bars": [33, 48]}, "doesn't say bars"),
        ("mute the hats in bars 90 to 99", {"do": "mute", "track": "Hats", "bars": [90, 99]}, "no stretch of this song"),
        ("pan the hats 20% left", {"do": "pan", "track": "Hats", "side": "right", "far": 20}, "doesn't say right"),
        ("pan the hats left", {"do": "pan", "track": "Hats", "side": "left"}, "how far"),
        ("more reverb on the clap, 2 dB", {"do": "send", "track": "Clap", "return": "Delay", "by": 2}, "doesn't name Delay"),
        ("high-pass the bass at 40 Hz", {"do": "eq", "track": "Bass", "band": "lp", "hz": 40}, "high-pass or a low-pass"),
        ("cut at 300 Hz on the bass", {"do": "eq", "track": "Bass", "band": "bell", "hz": 300}, "by how much"),
        ("copy the clap from bars 9 to 16 to bar 25", {"do": "copy", "track": "Clap", "goal": 41, "bars": [9, 16]}, "bar 41"),
        ("the hats are lovely", {"do": "unmute", "track": "Hats"}, "comes back"),
        ("bass cutoff to 40%", {"do": "knob", "track": "Bass", "device": "Auto Filter", "knob": "Resonance", "to": 40}, "name the knob"),
        ("fade the hats out", {"do": "fade_out", "track": "Hats"}, "over which bars"),
        ("hats down 3 dB", {"do": "explode"}, "doesn't know"),
    ],
)  # fmt: skip
def test_what_the_message_does_not_say_is_refused(asked: str, edit: Edit, why: str) -> None:
    (told,) = whys(asked, edit)
    assert why in told


def test_one_wrong_edit_leaves_the_others() -> None:
    down, up = {"do": "level", "track": "Hats", "by": -3}, {"do": "level", "track": "Clap", "by": 5}
    first, second = whys("hats down 3 dB and the clap up 2 dB", down, up)
    assert not first and "doesn't say 5" in second


def test_two_edits_of_one_thing_are_both_refused() -> None:
    twice = [{"do": "level", "track": "Hats", "by": n} for n in (-3, -2)]
    assert whys("hats down 3 dB and 2 dB", *twice) == ["two edits change the same thing"] * 2


@pytest.mark.parametrize(
    ("asked", "bars"),
    [
        ("mute the hats in the last 4 bars of the break", [61, 64]),
        ("mute the hats in the first half of drop two", [65, 76]),
        ("mute the hats two bars before the second drop", [63, 64]),
        ("mute the hats from bar 81 on", [81, 96]),
        ("mute the hats in both drops", [65, 88]),
        ("mute the hats in bars 17-24", [17, 24]),
    ],
)
def test_places_are_worked_out_from_the_sections(asked: str, bars: list[int]) -> None:
    assert whys(asked, {"do": "mute", "track": "Hats", "bars": bars}) == [""]
    assert whys(asked, {"do": "mute", "track": "Hats", "bars": [bars[0] - 7, bars[1]]}) != [""]


SHORT = Song(
    ["Kick", "Strings", "Glockenspiel", "Main"], ["Hall"], 80,
    {"in": (1, 8), "V1": (9, 24), "CH1": (25, 32), "V2": (33, 48), "CH2": (49, 56), "Solo gtr": (57, 64), "A": (65, 72), "out": (73, 80)},
    {},
)  # fmt: skip


@pytest.mark.parametrize(
    ("asked", "bars"),
    [
        ("mute the kick in the second chorus", [49, 56]), ("mute the kick in ch2", [49, 56]), ("mute the kick in the first verse", [9, 24]),
        ("mute the kick in the first chours", [25, 32]), ("mute the kick in the intro", [1, 8]), ("mute the kick in the outro", [73, 80]),
        ("mute the kick for the solo", [57, 64]), ("mute the kick in section A", [65, 72]), ("mute the kick in the bar before V2", [32, 32]),
        ("no kick from the ninth bar of V1 on till CH1", [17, 24]),
    ],
)  # fmt: skip
def test_a_section_is_found_by_its_short_name(asked: str, bars: list[int]) -> None:
    edit = {"do": "mute", "track": "Kick", "bars": bars}
    assert [one.why for one in checked(SHORT, asked, json.dumps({"edits": [edit]})).made] == [""]
    other = {**edit, "bars": [bars[0] + 3, bars[1] + 5]}
    assert [one.why for one in checked(SHORT, asked, json.dumps({"edits": [other]})).made] != [""]


def test_a_letter_or_an_order_is_no_section() -> None:
    assert not Message(SHORT, "a bit more hall on the kick").sections
    assert not Message(SONG, "drop the hats").sections and not Message(SHORT, "take the kick out").sections


def test_a_place_may_lean_on_another_edit() -> None:
    copied = {"do": "copy", "track": "Bass", "goal": 81, "bars": [9, 12]}
    asked = "copy the bass from bars 9 to 12 to bar 81, and mute the clap in the new spot"
    assert whys(asked, copied, {"do": "mute", "track": "Clap", "bars": [81, 84]}) == ["", ""]
    assert whys(asked, copied, {"do": "mute", "track": "Clap", "bars": [70, 74]})[1]


def test_a_change_after_a_copy_needs_its_bars() -> None:
    copy = {"do": "copy", "track": "Bass", "bars": [33, 36], "goal": 65}
    asked = "copy the bass from bars 33 to 36 to bar 65, then pull that copy down 4 dB"
    assert "where the copy is" in whys(asked, copy, {"do": "level", "track": "Bass", "by": -4})[1]
    assert whys(asked, copy, {"do": "level", "track": "Bass", "by": -4, "bars": [65, 68]}) == ["", ""]
    asked = "copy the bass from bars 33 to 36 to bar 65, and bring it down 4 dB in the whole song"
    assert whys(asked, copy, {"do": "level", "track": "Bass", "by": -4}) == ["", ""]


def test_bars_without_the_word_are_a_place_when_the_answer_says_so() -> None:
    asked = "kill the clap in bars 17 and 18, bring it back for 19 and 20 three dB louder"
    out = {"do": "mute", "track": "Clap", "bars": [17, 18]}
    back, loud = {"do": "unmute", "track": "Clap", "bars": [19, 20]}, {"do": "level", "track": "Clap", "by": 3}
    assert "names a place" in whys(asked, out, back, loud)[2]
    assert whys(asked, out, back, {**loud, "bars": [19, 20]}) == ["", "", ""]


def test_what_stays_is_not_muted() -> None:
    asked = "bars 23 and 24: just the clap, everything else muted"
    assert whys(asked, *({"do": "mute", "track": t, "bars": [23, 24]} for t in ("Kick", "Clap"))) == [
        "", "Clap is what stays",
    ]  # fmt: skip
    assert whys("mute only the clap", {"do": "mute", "track": "Clap"}) == [""]
    asked = "mute everything but the kick, both vox and the bass"
    assert "leaves Bass out" in whys(asked, {"do": "mute", "track": "Bass"})[0]
    assert "leaves Vox DBL out" in whys(asked, {"do": "mute", "track": "Vox DBL"})[0]


def test_the_bars_between_two_sections_have_to_be_meant() -> None:
    edit = {"do": "mute", "track": "Clap", "bars": [17, 32]}
    assert "17 to 32" in whys("clap out in the intro and in drop 1, and muted at the key change", edit)[0]
    assert whys("no clap from the end of the intro until drop 1", edit) == [""]
    assert "1 to 48" in whys("clap out in the first drop", {**edit, "bars": [1, 48]})[0]


def test_a_shelf_is_no_bell() -> None:
    edit = {"do": "eq", "track": "Hats", "band": "bell", "hz": 9000, "db": 2}
    assert whys("shelve 2 dB onto the hats at 9k", edit) == ["a shelf, or a bell?"]
    assert whys("shelve 2 dB onto the hats at 9k", {**edit, "band": "hs"}) == [""]


def test_a_place_in_an_open_part_does_not_stop_the_others() -> None:
    up, part = {"do": "level", "track": "Kick", "by": 1}, {"do": "cannot", "part": "add a tuba in the break"}
    assert whys("add a tuba in the break and turn the kick up 1", part, up) == [""]
    assert "whole song" in whys("kick up 1 in the break", up)[0]


def test_the_other_side_and_a_name_cut_short() -> None:
    two = [{"do": "pan", "track": t, "side": s, "far": 30} for t, s in (("Strings", "left"), ("Glockenspiel", "right"))]
    asked = "strings 30 left and the glock the same on the other side"
    assert [one.why for one in checked(SHORT, asked, json.dumps({"edits": two})).made] == ["", ""]


def test_a_short_name_a_nickname_and_a_typing_mistake_are_the_track() -> None:
    names = {
        "lead vocal": "Vox LD",
        "the doubles": "Vox DBL",
        "hi hats": "Hats",
        "bassline": "Bass",
        "the master": "Main",
    }
    for said, track in names.items():
        assert whys(f"{said} down 2 dB", {"do": "level", "track": track, "by": -2}) == [""], said
    assert Message(Song(["Guitar", "Piano"], [], 8), "gutiar down 2").hits[0][2] == ["Guitar"]


@pytest.mark.parametrize(
    ("asked", "do"),
    [
        ("lose the hats in bars 17 to 24", "mute"), ("take the hats out in bars 17 to 24", "mute"),
        ("kill the hats in bars 17 to 24, and cut 3 dB at 300 Hz on the bass", "mute"),
        ("delete the bass clips in the break. drop the hats in bars 17 to 24", "mute"),
        ("delete the hats in bars 17 to 24", "cut"), ("cut the hats out of bars 17 to 24", "cut"),
        ("mute the bass, and take the hat notes out in bars 17 to 24", "cut"),
    ],
)  # fmt: skip
def test_the_words_of_its_clause_say_whether_a_track_is_muted_or_cut(asked: str, do: str) -> None:
    for answered in ("mute", "cut"):  # whatever the model says
        edit = {"do": answered, "track": "Hats", "bars": [17, 24]}
        (one,) = checked(SONG, asked, json.dumps({"edits": [edit]})).made
        assert one.edit["do"] == do and not one.why


def test_remove_alone_can_be_both_so_the_model_decides() -> None:
    for do in ("mute", "cut"):
        edit = {"do": do, "track": "Hats", "bars": [17, 24]}
        (one,) = checked(SONG, "remove the hats in bars 17 to 24", json.dumps({"edits": [edit]})).made
        assert one.edit["do"] == do


def test_the_master_is_among_the_tracks_only_when_the_message_speaks_of_it() -> None:
    """The first model never saw a song with a master. It has learned to take a track by its name."""
    assert say_several.shown(SONG, "hats down 3 dB").tracks == SONG.tracks[:-1]
    for asked in ("the master down 2 dB", "whole mix down 2 dB", "take 2 dB off the mix bus", "main down 2 dB"):
        seen = say_several.shown(SONG, asked)
        assert seen.tracks[-1] == "Master", asked
        answer = json.dumps({"edits": [{"do": "level", "track": "Master", "by": -2}]})
        (one,) = checked(SONG, asked, answer).made
        assert one.edit == {"do": "level", "track": "Main", "by": -2} and not one.why, asked
    busy = Song(["Kick", "Master keys", "Main"], [], 8)
    assert say_several.shown(busy, "master down 1").tracks[-1] == "Main"  # that name is somebody else's


def test_a_cut_without_bars_is_the_whole_song() -> None:
    project, song, _mix = _project()
    got = reading(project, song, "delete the clap clips", json.dumps({"edits": [{"do": "cut", "track": "Clap"}]}))
    assert got.lines == [f"Clap: cut 0 {song.bars * 4}"]


def test_the_score_counts_what_the_adapters_put_right() -> None:
    song = score.song_of(GIVEN["songs"]["Night Ferry"])
    ask = {"say": "master down 1 dB and lose the clap", "want": [
        {"do": "level", "track": "Main", "by": -1}, {"do": "mute", "track": "Clap"}]}  # fmt: skip
    cut = {"do": "cut", "track": "Clap"}
    row = {
        "answer": json.dumps({"edits": [{"do": "level", "track": "Master", "by": -1}, cut]}),
        "plain": json.dumps({"edits": [{"do": "ask", "for": "meaning", "part": "master down 1 dB"}, cut]}),
    }
    edits, no = score.three_times(song, ask, row)
    assert not no and [score.judged(edits[way], ask, song.bars)["verdict"] for way in score.STAGES] == [
        "WRONG",
        "right",
        "right",
    ]
    counted = score.gaps(edits, ask, song.bars)
    assert counted["master, said"] == counted["mute or cut, said"] == 1
    assert not counted["master, adapted"] and not counted["mute or cut, adapted"]


def test_open_parts_are_questions_in_the_persons_own_words() -> None:
    parts = [
        {"do": "ask", "for": "amount", "part": "the bass louder"},
        {"do": "cannot", "part": "add a riser"},
        {"do": "cannot", "part": "made up"},
    ]
    got = checked(SONG, "the bass louder, and add a riser", json.dumps({"edits": parts}))
    assert got.open == [
        "by how much?: “the bass louder”",
        "zpkt daw can't do this yet: “add a riser”",
        "zpkt daw can't do this yet",
    ]
    assert not got.made


def _project() -> tuple[Any, Song, dict[str, Any]]:
    mix = GIVEN["songs"]["Night Ferry"]
    return orders.song_of(mix), score.song_of(mix), mix


def test_the_edits_become_lines_in_order_each_with_its_bars() -> None:
    project, song, _mix = _project()
    asked = "kick down 2 dB, copy the clap from bars 25 to 28 to bar 65 and mute it in bars 25 to 28"
    edits = [
        {"do": "level", "track": "Kick", "by": -2},
        {"do": "copy", "track": "Clap", "goal": 65, "bars": [25, 28]},
        {"do": "mute", "track": "Clap", "bars": [25, 28]},
    ]
    got = reading(project, song, asked, json.dumps({"edits": edits}))
    was = 20 * math.log10(project.track("Kick")["volume"])
    end = "" if song.bars == 28 else " 112:on"
    assert not got.refused
    assert got.lines == [
        f"Kick.volume={round(was - 2, 2):g}dB",
        "Clap: copy 96 112 to 256",
        f"Clap.on@ 0:on 96:off{end}",
    ]


def test_a_second_change_starts_from_the_first() -> None:
    project, song, _mix = _project()
    edits = [{"do": "level", "track": "Kick", "to": -10}, {"do": "level", "track": "Kick", "by": -2, "bars": [25, 28]}]
    got = reading(project, song, "kick at -10 dB, and 2 dB less in bars 25 to 28", json.dumps({"edits": edits}))
    assert got.lines[1] == "Kick.volume@ 0:-10dB 96:-10dB 96:-12dB 112:-12dB 112:-10dB"


def test_a_knob_needs_its_number_and_says_what_is_missing() -> None:
    project, song, _mix = _project()
    lead = project.track("Lead")
    name = "ValhallaSupermassive"
    lead["devices"] = [{"index": 0, "name": name, "kind": "vst2"}]
    song.devices["Lead"] = {name: ["Mix"]}
    to, by = ({"do": "knob", "track": "Lead", "device": name, "knob": "Mix", how: 40} for how in ("to", "by"))
    knobs = {f"{name} (vst2)": {"Mix": 0}}

    def line(asked: str, edit: Edit, known: say_several.Knobs) -> Any:
        return say_several.knob_line(project, edit, known) if asked else None

    assert line("mix", to, knobs) == f"Lead/{name}.param0@ 0:0.4"
    with pytest.raises(say.CannotYet, match="which parameter"):
        line("mix", to, {})
    with pytest.raises(say.CannotYet, match="stands now"):
        line("mix", by, knobs)
    (one,) = reading(project, song, "lead mix to 40%", json.dumps({"edits": [to]})).made
    assert "which parameter" in one.why


def test_a_model_of_the_third_form_is_known_by_what_it_reads(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    right = {
        "lower the Hats by 3 dB": [{"do": "level", "track": "Hats", "by": -3}],
        "set the Clap to -7 dB": [{"do": "level", "track": "Clap", "to": -7}],
        "pan the Hats 30% left": [{"do": "pan", "track": "Hats", "side": "left", "far": 30}],
        "mute the Clap": [{"do": "mute", "track": "Clap"}],
        "mute the Hats in bars 9 to 16 and the Clap in bars 33 to 40": [
            {"do": "mute", "track": "Hats", "bars": [9, 16]}, {"do": "mute", "track": "Clap", "bars": [33, 40]},
        ],
    }  # fmt: skip

    def model(told: Any, _form: dict[str, Any]) -> str:
        """It reads the other form's prompt too, as well as it can."""
        text = told if isinstance(told, str) else told[-1]["content"]
        return json.dumps({"edits": next((v for k, v in right.items() if k in text), [{"do": "cannot"}])})

    monkeypatch.setattr(say.runs, "home", lambda: tmp_path)
    rig = replace(config.rig(), edit_model_url="http://127.0.0.1:9", edit_model_prompt="Convert.")
    assert say.form(rig, model, "three.gguf") == say_several.FIRST
    project, _song, _mix = _project()
    with pytest.raises(Unclear, match="no edit in this"):
        say.understood(project, "nice", lambda *_: '{"edits":[]}', say_several.FIRST)
    # one that was trained on single sentences is asked in its own form, as before
    assert say.form(rig, lambda told, form: model(told, form) if isinstance(told, str) else "{}", "two.gguf") == ""


def test_the_server_is_asked_with_messages_and_without_thinking() -> None:
    got: list[dict[str, Any]] = []

    class Door(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            got.append({"path": self.path, **json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
            self.send_response(200)
            self.end_headers()
            told = {"choices": [{"message": {"content": '{"edits": []} '}}], "timings": {"predicted_n": 5}}
            self.wfile.write(json.dumps(told).encode())

        def log_message(self, *_: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Door)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        timed: list[dict[str, float]] = []
        ask = say.served(f"http://127.0.0.1:{server.server_port}", timed=timed)
        assert ask(say_several.messages(SONG, "hats down"), say_several.schema(SONG)) == '{"edits": []}'
    finally:
        server.shutdown()
        server.server_close()
    assert timed == [{"predicted_n": 5}]
    assert got[0]["path"] == "/v1/chat/completions" and got[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert [m["role"] for m in got[0]["messages"]] == ["system", "user"]
    assert got[0]["response_format"]["json_schema"]["schema"]["properties"]["edits"]


def test_the_schema_holds_every_kind_of_edit_and_only_names_of_the_song() -> None:
    kinds = Counter(
        v["properties"]["do"]["const"] for v in say_several.schema(SONG)["properties"]["edits"]["items"]["anyOf"]
    )
    assert set(kinds) == set(say_several.EDITS)
    bare = say_several.schema(Song(["Kick", "Main"], [], 8))["properties"]["edits"]["items"]["anyOf"]
    assert {"send", "send_off", "knob"}.isdisjoint(v["properties"]["do"]["const"] for v in bare)


def test_what_may_be_left_out_comes_last_in_every_form() -> None:
    """llama.cpp writes the needed fields first. With "from" as a field that may be left out, a model could only say where a
    fade starts after its bars, and it said nothing."""
    forms = say_several.schema(SONG)["properties"]["edits"]["items"]["anyOf"]
    for form in forms:
        needed = [name in form["required"] for name in form["properties"]]
        assert needed == sorted(needed, reverse=True), form["properties"]["do"]
    fades = [list(f["properties"]) for f in forms if f["properties"]["do"]["const"] == "fade"]
    assert fades == [["do", "track", "from", "to", "bars"], ["do", "track", "to", "bars"]]


def test_there_points_back_to_a_place() -> None:
    asked = "in the first 2 bars of drop 2 no clap, and there delete also the clips of the hats"
    out = {"do": "mute", "track": "Clap", "bars": [65, 66]}
    assert "names a place" in whys(asked, out, {"do": "cut", "track": "Hats"})[1]
    assert whys(asked, out, {"do": "cut", "track": "Hats", "bars": [65, 66]}) == ["", ""]


def test_the_scorer_tells_a_missing_edit_from_a_wrong_one() -> None:
    hats, clap = {"do": "level", "track": "Hats", "by": -3}, {"do": "mute", "track": "Clap", "bars": [1, 96]}
    ask = {"want": [hats, {"do": "mute", "track": "Clap"}]}
    assert score.judged([hats, clap], ask, 96)["verdict"] == "right"
    assert score.judged([hats], ask, 96)["verdict"] == "missing"
    assert score.judged([], ask, 96)["verdict"] == "nothing"
    assert score.judged([hats, {**clap, "track": "Kick"}], ask, 96)["verdict"] == "WRONG"
    far = {"want": [{"do": "pan", "track": "Hats", "side": "left", "far": 30}]}
    assert score.judged([{"do": "pan", "track": "Hats", "side": "left", "far": 0.3}], far, 96)["verdict"] == "right"
    swapped = {
        "want": [
            {"do": "copy", "track": "Clap", "goal": 9, "bars": [1, 4]},
            {"do": "mute", "track": "Clap", "bars": [1, 4]},
        ]
    }
    assert score.judged(swapped["want"][::-1], swapped, 96)["verdict"] == "WRONG"
    open_part = {"want": [hats, {"do": "cannot", "part": "add a riser"}]}
    assert score.judged([hats], open_part, 96)["verdict"] == "missing"


def test_the_small_model_behind_the_splitter_gets_one_piece_at_a_time() -> None:
    _, song, mix = _project()
    ask = {"say": "Kick down 2 dB. Mute the clap in the break.", "song": "Night Ferry"}
    heard = list[str]()

    def small(prompt: str, _form: dict[str, Any]) -> str:
        heard.append(prompt)
        edit = {"do": "level", "track": "Kick", "by": -2} if "2 dB" in prompt else {"do": "mute", "track": "Clap"}
        return json.dumps({"edits": [edit]})

    raw, kept = score.split_up(ask, mix, song, small)
    assert len(heard) == 2
    assert (
        raw
        == kept
        == [
            {"do": "level", "track": "Kick", "by": -2},
            {"do": "mute", "track": "Clap", "bars": list(song.sections["Break"])},
        ]
    )


def test_the_scores_name_no_message(capsys: pytest.CaptureFixture[str]) -> None:
    rows = [{"answer": json.dumps({"edits": ask["want"]}), "seconds": 0.5} for ask in GIVEN["asks"]]
    score.scored("trained", rows, GIVEN)
    told = capsys.readouterr().out
    assert "with the adapters and the checks" in told and "WRONG" in told
    assert "vague or unclear" in told and "0 of" in told.split("for no reason")[0].splitlines()[-1]
    assert not any(ask["say"] in told for ask in GIVEN["asks"])
