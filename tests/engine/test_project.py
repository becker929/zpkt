"""A song spec as the engine's project (zpkt.engine.project): notes, paints, lines, kits, names, the bounce and the
automation the engine can and cannot play."""

from __future__ import annotations

from pathlib import Path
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


# ---- what MotL's song adds: audio tracks, groups, effects, levels, pads, the main ---------------------------------------


def song(tmp: Path, **over: Any) -> dict[str, Any]:
    """A spec with a track of every kind: a group of a kit and an audio track, a synth keyed by the kit, the main."""
    s = spec(
        tracks=[
            {"name": "Drums", "group": ["Kick", "Chops"], "volume_db": -2, "sends": {"space": 0.2}},
            {"name": "Kick", "kit": KIT, "patterns": [{"bar": 1, "pattern": BEAT}], "pads": {"36": {"tune": -2}},
             "effects": [{"kind": "eq", "type": "peak", "hz": 300, "gain_db": -6, "q": 1.2},
                         {"kind": "saturate", "drive_db": 6}]},
            {"name": "Chops", "clips": [{"file": str(fakes.wav(tmp / "chop a.wav")), "bar": 2, "beat": 0.5,
                                         "gain_db": -6}, {"file": str(tmp / "chop a.wav"), "bar": 4}], "pan": -0.25},
            {"name": "Bass", "instrument": "Operator", "lines": [{"bar": 1, "line": LINE}],
             "effects": [{"kind": "compress", "threshold_db": -30, "ratio": 8, "attack_ms": 0.5, "key": "Kick"}]},
        ],
        main={"effects": [{"kind": "eq", "type": "high_pass", "hz": 30}, {"kind": "limit", "ceiling_db": -1.5,
                                                                         "release_ms": 60}]},
        bounce={"stems": ["Drums", "space"]},
    )  # fmt: skip
    s.update(over)
    return s


def test_every_kind_of_track_is_declared_before_the_routes_and_a_group_s_tracks_are_routed_to_it(
    kit: kits.Kit, tmp_path: Path
) -> None:
    made = project.project(song(tmp_path), {KIT: kit})
    assert lines(made.text, "track") == [
        ["track", "drums", "group"], ["track", "kick", "kit"], ["track", "chops", "audio"], ["track", "bass", "synth"],
    ]  # fmt: skip
    assert lines(made.text, "route") == [["route", "kick", "drums"], ["route", "chops", "drums"]]
    order = [line.split()[0] for line in made.text.splitlines() if line and not line.startswith("#")]
    assert max(i for i, w in enumerate(order) if w == "track") < order.index("route") < order.index("effect")
    assert order.index("effect") < order.index("note") < order.index("clip")
    assert "Drums: a group of Kick, Chops" in made.report["mapped"]


def test_effects_keys_and_levels_are_the_engine_s_lines_with_their_defaults(kit: kits.Kit, tmp_path: Path) -> None:
    made = project.project(song(tmp_path), {KIT: kit})
    assert lines(made.text, "effect", "kick") == [
        ["effect", "kick", "eq", "peak", "300", "-6", "1.2"],
        ["effect", "kick", "saturate", "6", "1"],  # the mix defaults to 1
    ]
    # a sidechain names the key's engine name; attack given, release and makeup defaulted
    assert lines(made.text, "effect", "bass") == [
        ["effect", "bass", "compress", "-30", "8", "0.5", "100", "0", "key", "kick"]
    ]
    assert lines(made.text, "effect", "main") == [
        ["effect", "main", "eq", "high_pass", "30", "0", "0.707"],
        ["effect", "main", "limit", "-1.5", "60"],
    ]
    assert lines(made.text, "volume") == [["volume", "drums", "-2"]]
    assert lines(made.text, "pan") == [["pan", "chops", "-0.25"]]
    assert lines(made.text, "send") == [["send", "drums", "space", "0.2"]]
    assert any("compress keyed by Kick" in m for m in made.report["mapped"])


def test_clips_sit_at_their_bar_and_beat_read_converted_files_and_are_dropped_past_the_end(
    kit: kits.Kit, tmp_path: Path
) -> None:
    made = project.project(song(tmp_path), {KIT: kit})
    clips = lines(made.text, "clip")
    assert [(c[2], c[4]) for c in clips] == [("4.5", "-6"), ("12", "0")]  # bar 2 beat 0.5; bar 4 at 0 dB
    assert clips[0][3] == clips[1][3] and clips[0][3].startswith("samples/chop-a-")  # one file, read once
    assert made.samples[clips[0][3]] == kits.Sample(tmp_path / "chop a.wav")
    late = song(tmp_path)
    late["tracks"][2]["clips"].append({"file": str(tmp_path / "chop a.wav"), "bar": 4, "beat": 4})
    made = project.project(late, {KIT: kit})
    assert len(lines(made.text, "clip")) == 2 and any("1 clips start at or past" in s for s in made.report["said"])
    gone = song(tmp_path)
    gone["tracks"][2]["clips"][0]["file"] = str(tmp_path / "nope.wav")
    with pytest.raises(project.ProjectError, match="'Chops', clip 1: no file"):
        project.project(gone, {KIT: kit})


def test_pads_are_the_kit_s_levels_plus_the_spec_s_and_only_what_is_not_zero_is_written(tmp_path: Path) -> None:
    src = fakes.wav(tmp_path / "kick.wav")
    kit = kits.Kit("K", tmp_path / "K.adg", {
        36: kits.Pad(36, "Kick", kits.Sample(src), volume_db=-8.56),
        42: kits.Pad(42, "Hat", kits.Sample(src), tune=1.5, pan=0.9),
    })  # fmt: skip
    pattern = {"bars": 1, "steps_per_bar": 8, "rows": [{"pitch": 36, "steps": [100, 0, 0, 0] * 2},
                                                        {"pitch": 42, "steps": [0, 0, 100, 0] * 2}]}  # fmt: skip
    pads = {"36": {"volume_db": -3, "tune": -2}, "42": {"pan": 0.5, "tune": -1.5}, "50": {"tune": 1}}
    tracks = [{"name": "D", "kit": "K", "patterns": [{"bar": 1, "pattern": pattern}], "pads": pads}]
    made = project.project(spec(tracks=tracks, bounce={}), {"K": kit})
    assert lines(made.text, "pad") == [
        ["pad", "d", "36", "tune", "-2"],
        ["pad", "d", "36", "volume", "-11.56"],
        ["pad", "d", "42", "pan", "1"],  # 0.9 + 0.5, clamped; its tune 1.5 - 1.5 is 0: not written
    ]
    said = " | ".join(made.report["said"])
    assert "'pads' 50 is not played" in said and "pad 42's pan 1.4 is past the engine's, so 1" in said


def test_effect_automation_comes_back_to_the_effect_s_own_number_and_a_level_to_the_track_s(
    kit: kits.Kit, tmp_path: Path
) -> None:
    items = [
        {"track": "Kick", "effect": 1, "param": "hz", "bars": [1, 2], "points": [[0, 200], [8, 500]]},
        {"track": "Main", "effect": 2, "param": "ceiling_db", "bars": [2, 2], "points": [[0, -1.5], [4, -40]]},
        {"track": "Drums", "device": "Mixer", "param": "Volume", "bars": [3, 3], "points": [[0, -9]], "units": "shown"},
        {"track": "Main", "device": "Mixer", "param": "Volume", "bars": [1, 1], "points": [[0, -9]], "units": "shown"},
    ]
    made = project.project(song(tmp_path, automation=items), {KIT: kit})
    got = [w[1:] for w in lines(made.text, "automate")]
    assert got[:4] == [
        ["kick", "effect", "1", "1", "0", "300"], ["kick", "effect", "1", "1", "0", "200"],
        ["kick", "effect", "1", "1", "8", "500"], ["kick", "effect", "1", "1", "8", "300"],
    ]  # fmt: skip
    assert got[4:7] == [["main", "effect", "2", "1", "4", "-1.5"], ["main", "effect", "2", "1", "8", "-30"],
                        ["main", "effect", "2", "1", "8", "-1.5"]]  # fmt: skip
    assert got[7:] == [["drums", "volume", "8", "-2"], ["drums", "volume", "8", "-9"],
                       ["drums", "volume", "12", "-9"], ["drums", "volume", "12", "-2"]]  # fmt: skip
    assert any("ceiling_db" in s and "clamped" in s for s in made.report["said"])
    assert any("the main takes only its effects' automation" in s for s in made.report["skipped"])


def test_no_track_is_called_main_in_the_project() -> None:
    assert project.engine_names(["Main", "main"]) == {"Main": "main_2", "main": "main_3"}
