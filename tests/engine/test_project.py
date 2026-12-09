"""A song spec as the engine's project (zpkt.engine.project): notes, paints, lines, kits, names, the bounce and the
automation the engine can and cannot play."""

from __future__ import annotations

from typing import Any

import pytest

from tests.engine import fakes
from zpkt.engine import kits, project

KIT = "Test Core Kit"
BEAT = {"bars": 1, "steps_per_bar": 16, "rows": [{"pitch": 36, "steps": [100, 0, 0, 0] * 4}]}
HATS = {
    "bars": 1,
    "steps_per_bar": 16,
    "rows": [
        {"pitch": 42, "steps": [0, 0, 80, 0] * 4},
        {"pitch": 46, "steps": [0] * 14 + [90, 0]},
        {"pitch": 49, "steps": [70] + [0] * 15},
    ],
}
LINE = {"bars": 1, "steps": [{"pitch": 33, "velocity": 110}, "~", None, None] + [None] * 12, "gate": 0.5}


@pytest.fixture(scope="module")
def kit(tmp_path_factory: pytest.TempPathFactory) -> kits.Kit:
    return kits.resolve(KIT, [fakes.library(tmp_path_factory.mktemp("lib"))])


def spec(**over: Any) -> dict[str, Any]:
    s: dict[str, Any] = {
        "id": "t1",
        "tempo": 124,
        "bars": 4,
        "tracks": [
            {"name": "Drums", "kit": KIT, "patterns": [{"bar": 1, "pattern": BEAT, "repeat": [3, 4]}]},
            {"name": "Bass", "instrument": "Operator", "lines": [{"bar": 1, "line": LINE, "transpose": [0, 5]}]},
        ],
        "bounce": {"bars": [2, 3], "stems": ["Bass"]},
    }
    s.update(over)
    return s


def lines(text: str, word: str, track: str | None = None) -> list[list[str]]:
    return [
        w for line in text.splitlines() if (w := line.split()) and w[0] == word and (track is None or w[1] == track)
    ]


def test_head_tracks_and_the_bounce(kit: kits.Kit) -> None:
    made = project.project(spec(), {KIT: kit})
    assert lines(made.text, "tempo") == [["tempo", "124"]] and lines(made.text, "bars") == [["bars", "4"]]
    assert lines(made.text, "bounce") == [["bounce", "2", "3"]]
    assert lines(made.text, "track") == [["track", "drums", "kit"], ["track", "bass", "synth"]]
    assert made.report["tracks"] == {"Drums": "drums", "Bass": "bass"}
    assert "Bass: Operator as the engine's synth" in made.report["mapped"][0]


def test_a_pattern_sits_at_its_bar_and_is_stamped_onto_its_repeats(kit: kits.Kit) -> None:
    made = project.project(spec(), {KIT: kit})
    starts = [float(w[2]) for w in lines(made.text, "note", "drums")]
    assert starts == [0, 1, 2, 3, 8, 9, 10, 11, 12, 13, 14, 15]  # bar 1, then bars 3 and 4; not bar 2
    assert {w[4] for w in lines(made.text, "note", "drums")} == {"36"}
    assert lines(made.text, "note", "drums")[0] == ["note", "drums", "0", "0.25", "36", "100"]


def test_a_line_is_played_once_per_transpose_back_to_back(kit: kits.Kit) -> None:
    made = project.project(spec(), {KIT: kit})
    bass = lines(made.text, "note", "bass")
    # a note held by one tie for a 16th and half a step's gate: (1 + 0.5) / 4 beats
    assert bass == [["note", "bass", "0", "0.375", "33", "110"], ["note", "bass", "4", "0.375", "38", "110"]]


def test_a_kit_track_gets_samples_and_chokes_for_the_pitches_it_plays_only(kit: kits.Kit) -> None:
    tracks = [{"name": "Hats", "kit": KIT, "patterns": [{"bar": 1, "pattern": HATS}]}]
    made = project.project(spec(tracks=tracks, bounce={}), {KIT: kit})
    played = {w[2] for w in lines(made.text, "sample", "hats")}
    assert played == {"42", "46"}  # 36 is not played; 49 has no pad
    assert lines(made.text, "choke", "hats") == [["choke", "hats", "42", "46"]]
    assert all(f.startswith("samples/") and f in made.samples for f in (w[3] for w in lines(made.text, "sample")))
    open_hat = next(s for f, s in made.samples.items() if "open" in f)
    assert (open_hat.start, open_hat.end) == (100, 1999)
    assert any("pitches [49]" in s and "silent" in s for s in made.report["said"])
    assert lines(made.text, "bounce") == [["bounce", "1", "4"]]  # no bounce bars: the whole song


def test_names_are_lower_case_safe_unique_and_never_a_return() -> None:
    got = project.engine_names(["Lead Synth!", "space", "Echo", "lead synth?", "A" * 50, " Pad 2 "])
    assert got == {
        "Lead Synth!": "lead_synth_",
        "space": "space_2",
        "Echo": "echo_2",
        "lead synth?": "lead_synth__2",
        "A" * 50: "a" * 40,
        " Pad 2 ": "pad_2",
    }


def test_beats_are_thousandths_rounded_half_up() -> None:
    assert project.thousandths(0.1665) == 167 and project.thousandths(1 / 6) == 167
    assert project.thousandths(2.0005) == 2001 and project.thousandths(0.0004) == 0
    assert project.decimal(167) == "0.167" and project.decimal(4000) == "4" and project.decimal(-6021) == "-6.021"
    assert project.tempo_text(124.567) == "124.57" and project.tempo_text(90.0) == "90"


def test_triplet_steps_and_swing_are_rounded_to_thousandths(kit: kits.Kit) -> None:
    triplets = {"bars": 1, "steps_per_bar": 12, "rows": [{"pitch": 36, "steps": [0, 100] + [0] * 10}], "swing": 0.1}
    made = project.project(spec(tracks=[{"name": "D", "kit": KIT, "patterns": [{"bar": 2, "pattern": triplets}]}],
                                bounce={}), {KIT: kit})  # fmt: skip
    # step 1 of 12, a third of a beat, delayed by a tenth of a step: 4 + (1.1 / 3) = 4.3666...
    assert lines(made.text, "note") == [["note", "d", "4.367", "0.3", "36", "100"]]


def test_notes_at_or_past_the_song_s_end_are_dropped_and_counted(kit: kits.Kit) -> None:
    four = {**BEAT, "bars": 4, "rows": [{"pitch": 36, "steps": [100, 0, 0, 0] * 16}]}
    made = project.project(spec(tracks=[{"name": "D", "kit": KIT, "patterns": [{"bar": 3, "pattern": four}]}],
                                bounce={}), {KIT: kit})  # fmt: skip
    assert len(lines(made.text, "note")) == 8 and made.report["dropped_notes"] == 8
    assert any("8 notes" in s for s in made.report["said"])


def test_a_write_into_another_clip_is_refused_as_live_refuses_it(kit: kits.Kit) -> None:
    two = {**BEAT, "bars": 2, "rows": [{"pitch": 36, "steps": [100] + [0] * 31}]}
    tracks = [{"name": "D", "kit": KIT, "patterns": [{"bar": 1, "pattern": two}, {"bar": 2, "pattern": BEAT}]}]
    with pytest.raises(project.ProjectError, match="clips are in the way"):
        project.project(spec(tracks=tracks, bounce={}), {KIT: kit})


def test_a_paint_skips_the_source_and_a_target_another_clip_reaches_into_and_replaces_an_exact_one() -> None:
    lane = project.Lane("D")
    lane.put(1, 2, [(36, 0.0, 0.25, 100)], "a pattern")
    lane.put(5, 1, [(38, 0.0, 0.25, 100)], "a pattern")
    lane.put(7, 2, [(40, 0.0, 0.25, 100)], "a pattern")
    skipped = lane.paint(1, 2, [1, 2, 4, 7])
    assert skipped == [1, 2, 4]  # its own bar; bars 2 and 4 reach into clips
    assert [(c.bar, c.notes[0][0]) for c in lane.clips] == [(1, 36), (5, 38), (7, 36)]


def test_a_bad_pattern_or_a_line_transposed_out_of_midi_is_a_project_error(kit: kits.Kit) -> None:
    bad = [{"name": "D", "kit": KIT, "patterns": [{"bar": 1, "pattern": {"bars": 3, "rows": []}}]}]
    with pytest.raises(project.ProjectError, match="pattern 1"):
        project.project(spec(tracks=bad, bounce={}), {KIT: kit})
    high = [{"name": "B", "instrument": "Operator", "lines": [{"bar": 1, "line": LINE, "transpose": [100]}]}]
    with pytest.raises(project.ProjectError, match="line 1"):
        project.project(spec(tracks=high, bounce={}), {KIT: kit})


# ---- automation -------------------------------------------------------------------------------------------------------


def auto(*items: dict[str, Any], instrument: str = "Serum 2", **track: Any) -> dict[str, Any]:
    tracks = [
        {"name": "Drums", "kit": KIT, "patterns": [{"bar": 1, "pattern": BEAT}]},
        {"name": "Bass", "instrument": instrument, **track, "lines": [{"bar": 1, "line": LINE}]},
    ]
    return spec(tracks=tracks, automation=list(items), bounce={})


def test_a_mixer_volume_in_db_is_written_over_its_bars_pinned_at_both_edges(kit: kits.Kit) -> None:
    a = {"track": "Drums", "device": "Mixer", "param": "Volume", "bars": [2, 3], "points": [[0, -3], [8, -9]],
         "units": "shown"}  # fmt: skip
    made = project.project(auto(a), {KIT: kit})
    assert lines(made.text, "automate") == [
        ["automate", "drums", "volume", "4", "0"],
        ["automate", "drums", "volume", "4", "-3"],
        ["automate", "drums", "volume", "12", "-9"],
        ["automate", "drums", "volume", "12", "0"],
    ]
    assert any("as volume (dB)" in m for m in made.report["mapped"])


def test_raw_volume_is_live_s_linear_gain_and_a_value_out_of_range_is_clamped_and_said(kit: kits.Kit) -> None:
    a = {"track": "Bass", "device": "Mixer", "param": "Volume", "bars": [1, 1], "points": [[0, 0.5], [2, 4.0]],
         "shape": "steps"}  # fmt: skip
    made = project.project(auto(a), {KIT: kit})
    got = [(w[3], w[4]) for w in lines(made.text, "automate")]
    assert got == [("0", "0"), ("0", "-6.021"), ("2", "-6.021"), ("2", "6"), ("4", "6"), ("4", "0")]
    assert any("clamped" in s for s in made.report["said"])


def test_serum_s_filter_cutoff_becomes_the_synth_s_cutoff_and_the_rest_of_serum_is_skipped(kit: kits.Kit) -> None:
    cut = {"track": "Bass", "device": ["plugin", "Serum 2"], "param": "Filter 1 Freq", "bars": [1, 2],
           "points": [[0, 0.5], [8, 0.7]]}  # fmt: skip
    other = {"track": "Bass", "device": "Serum 2", "param": "Osc A Level", "bars": [1, 1], "points": [[0, 0.5]]}
    made = project.project(
        auto(cut, other, preset="BA - Fat", mod=["velocity>VoiceFilter.kParamFreq[0]=20"], param=["Amp=0.5"]),
        {KIT: kit},
    )
    cutoff = [(w[3], float(w[4])) for w in lines(made.text, "automate")]
    assert cutoff[0] == ("0", 6000.0) and cutoff[-1] == ("8", 6000.0)  # pinned to the synth's own 6000 Hz
    assert 420 < cutoff[1][1] < 430  # the middle of Serum's knob, on the guessed curve
    assert any("Serum's curve guessed" in m for m in made.report["mapped"])
    skipped = " | ".join(made.report["skipped"])
    assert "preset 'BA - Fat'" in skipped and "mod" in skipped and "param 'Amp=0.5'" in skipped
    assert "'Osc A Level' has no setting" in skipped


def test_operator_cutoff_pan_and_sends_map_and_a_kit_has_no_cutoff(kit: kits.Kit) -> None:
    items = [
        {"track": "Bass", "device": ["Operator", 0], "param": "Globals/FilterFreq", "bars": [1, 1], "points": [[0, 900]]},
        {"track": "Drums", "device": "Mixer", "param": "Pan", "bars": [1, 1], "points": [[0, -0.5]]},
        {"track": "Drums", "device": "Mixer", "param": "Sends/TrackSendHolder.0/Send", "bars": [1, 1], "points": [[0, 0.3]]},
        {"track": "Drums", "device": "Mixer", "param": "Sends/TrackSendHolder.1/Send", "bars": [1, 1], "points": [[0, 0.2]]},
        {"track": "Drums", "device": "Mixer", "param": "Sends/TrackSendHolder.2/Send", "bars": [1, 1], "points": [[0, 0.2]]},
        {"track": "Drums", "device": "Operator", "param": "Globals/FilterFreq", "bars": [1, 1], "points": [[0, 900]]},
    ]  # fmt: skip
    made = project.project(auto(*items, instrument="Operator"), {KIT: kit})
    what = {(w[1], w[2]) for w in lines(made.text, "automate")}
    assert what == {("bass", "cutoff"), ("drums", "pan"), ("drums", "space"), ("drums", "echo")}
    assert len(made.report["skipped"]) == 2


def test_two_automations_of_one_setting_keep_each_other_outside_their_bars(kit: kits.Kit) -> None:
    first = {"track": "Drums", "device": "Mixer", "param": "Pan", "bars": [1, 1], "points": [[0, -1], [4, 1]]}
    second = {
        "track": "Drums",
        "device": "Mixer",
        "param": "Pan",
        "bars": [3, 3],
        "points": [[0, 0.5]],
        "shape": "steps",
    }
    made = project.project(auto(first, second), {KIT: kit})
    got = [(float(w[3]), float(w[4])) for w in lines(made.text, "automate")]
    assert got[:4] == [(0, 0), (0, -1), (4, 1), (4, 0)]
    assert got[4:] == [(8, 0), (8, 0.5), (12, 0.5), (12, 0)]


def test_points_outside_their_bars_are_refused_as_the_file_edit_refuses_them(kit: kits.Kit) -> None:
    a = {"track": "Drums", "device": "Mixer", "param": "Pan", "bars": [1, 1], "points": [[5, 0.5]]}
    with pytest.raises(project.ProjectError, match=r"points are beats 0\.\.4"):
        project.project(auto(a), {KIT: kit})


def test_value_at_holds_the_ends_ramps_between_and_a_step_counts_from_its_beat() -> None:
    line = [(0.0, 0.0), (4.0, 1.0), (4.0, 3.0), (8.0, 5.0)]
    assert project.value_at([], 2.0, 1.0) == 2.0
    assert project.value_at(line, 9.0, -1.0) == 0.0 and project.value_at(line, 9.0, 2.0) == 0.5
    assert project.value_at(line, 9.0, 4.0) == 3.0 and project.value_at(line, 9.0, 6.0) == 4.0
    assert project.value_at(line, 9.0, 99.0) == 5.0


def test_the_project_has_no_tab_and_each_line_s_words_are_single_spaced(kit: kits.Kit) -> None:
    made = project.project(spec(), {KIT: kit})
    assert "\t" not in made.text and "\r" not in made.text and made.text.endswith("\n")
    assert all("  " not in line for line in made.text.splitlines())
