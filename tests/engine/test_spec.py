"""The song spec's engine-only fields (zpkt.engine.spec.check): checked for the engine, refused by the Live path in
one sentence that names them."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from zpkt.app import songbuild
from zpkt.engine import spec as song_spec

BEAT = {"bars": 1, "steps_per_bar": 16, "rows": [{"pitch": 36, "steps": [100, 0, 0, 0] * 4}]}


def plain() -> dict[str, Any]:
    """A spec of PR 335's fields only."""
    return {
        "id": "s1",
        "tempo": 153,
        "bars": 4,
        "tracks": [
            {"name": "Kick", "kit": "909 Core Kit", "patterns": [{"bar": 1, "pattern": BEAT}]},
            {"name": "Bass", "instrument": "Operator"},
        ],
        "automation": [{"track": "Bass", "device": "Mixer", "param": "Volume", "bars": [1, 2], "points": [[0, 1]]}],
        "bounce": {"stems": ["Bass"]},
    }


def full() -> dict[str, Any]:
    """Every engine-only field."""
    s = plain()
    s["tracks"] = [
        {"name": "Drums", "group": ["Kick", "Chops"], "effects": [{"kind": "compress", "threshold_db": -12, "ratio": 2}],
         "volume_db": -1, "sends": {"space": 0.1}},
        {**s["tracks"][0], "pads": {"36": {"tune": -2, "volume_db": -3, "pan": 0.1}},
         "effects": [{"kind": "eq", "type": "peak", "hz": 300, "gain_db": -6, "q": 1.2},
                     {"kind": "saturate", "drive_db": 8, "mix": 0.8}]},
        {"name": "Chops", "clips": [{"file": "cuts/a.wav", "bar": 2, "beat": 0.5, "gain_db": -6}], "pan": -0.2},
        {**s["tracks"][1], "effects": [
            {"kind": "compress", "threshold_db": -30, "ratio": 8, "attack_ms": 0.5, "release_ms": 120, "key": "Kick"},
            {"kind": "delay", "time_ms": 294, "feedback": 0.3, "mix": 0.2},
            {"kind": "reverb", "size": 0.5, "damping": 0.5, "mix": 0.1},
        ]},
    ]  # fmt: skip
    s["main"] = {"effects": [{"kind": "eq", "type": "high_pass", "hz": 30}, {"kind": "limit", "ceiling_db": -1.5,
                                                                            "release_ms": 60}]}  # fmt: skip
    s["automation"] = [
        *s["automation"],
        {"track": "Kick", "effect": 1, "param": "hz", "bars": [1, 4], "points": [[0, 200], [16, 400]]},
        {"track": "Main", "effect": 2, "param": "ceiling_db", "bars": [4, 4], "points": [[0, -1.5]]},
    ]
    s["bounce"] = {"stems": ["Drums", "Kick", "Chops", "Bass", "space", "echo"]}
    return s


def test_every_old_spec_passes_both_paths_and_every_engine_field_passes_the_engine() -> None:
    assert song_spec.check(plain()) == [] and song_spec.check(plain(), engine=True) == []
    assert song_spec.check(full(), engine=True) == []


def test_the_live_path_refuses_engine_only_fields_in_one_sentence_that_names_them() -> None:
    problems = song_spec.check(full())
    assert len(problems) == 1
    said = problems[0]
    for named in ("'clips' (track 'Chops')", "'group' (track 'Drums')", "'effects' (tracks 'Drums', 'Kick', 'Bass')",
                  "'volume_db'", "'pan' (track 'Chops')", "'sends'", "'pads' (track 'Kick')", "'main'",
                  "'effect' (automation 2, 3)", "the returns ['space', 'echo']", "6 'bounce'.'stems'"):  # fmt: skip
        assert named in said, named
    assert said.endswith("are engine-only: Live cannot build them from a spec, so render with --engine (zpkt.engine) "
                         "or take them out")  # fmt: skip
    one = plain()
    one["tracks"][0]["volume_db"] = -3
    assert song_spec.check(one) == [
        "'volume_db' (track 'Kick') is engine-only: Live cannot build it from a spec, so render with --engine "
        "(zpkt.engine) or take it out"
    ]


def test_the_live_build_stops_before_asking_the_app(tmp_path: Path) -> None:
    def submit(kind: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        raise AssertionError("the Live path asked the app for an engine-only spec")

    with pytest.raises(song_spec.SpecError, match="'main' is engine-only"):
        songbuild.build({**plain(), "main": {"effects": []}}, submit, tmp_path)


def test_the_engine_takes_64_tracks_and_512_bars_and_the_live_path_8_and_128() -> None:
    many = plain()
    many["tracks"] = [{"name": f"T{i}", "instrument": "Operator"} for i in range(64)]
    many.update(bars=512, automation=[], bounce={})
    assert song_spec.check(many, engine=True) == []
    said = " | ".join(song_spec.check(many))
    assert "1 to 8 tracks (64 with --engine)" in said and "1 to 128 (512 with --engine)" in said
    many["tracks"].append({"name": "T64", "instrument": "Operator"})
    assert any("1 to 64 tracks" in p for p in song_spec.check(many, engine=True))


def _with(change: str) -> dict[str, Any]:
    s = full()
    t = {t["name"]: t for t in s["tracks"]}
    if change == "unknown kind":
        t["Kick"]["effects"][0] = {"kind": "chorus"}
    elif change == "eq type":
        del t["Kick"]["effects"][0]["type"]
    elif change == "out of range":
        t["Kick"]["effects"][1]["drive_db"] = 40
    elif change == "typo":
        t["Kick"]["effects"][0]["freq"] = 300
    elif change == "missing number":
        del t["Bass"]["effects"][1]["time_ms"]
    elif change == "key to itself":
        t["Bass"]["effects"][0]["key"] = "Bass"
    elif change == "key unknown":
        t["Bass"]["effects"][0]["key"] = "Nobody"
    elif change == "key on eq":
        t["Kick"]["effects"][0]["key"] = "Bass"
    elif change == "too many effects":
        t["Kick"]["effects"] = [{"kind": "saturate", "drive_db": 1}] * 9
    elif change == "member unknown":
        t["Drums"]["group"] = ["Kick", "Nobody"]
    elif change == "group holds itself":
        t["Drums"]["group"] = ["Drums"]
    elif change == "two groups":
        s["tracks"].append({"name": "More", "group": ["Kick"]})
    elif change == "a loop":
        t["Kick"]["effects"].append({"kind": "compress", "threshold_db": -20, "ratio": 4, "key": "Drums"})
    elif change == "pads on a synth":
        t["Bass"]["pads"] = {"36": {"tune": 1}}
    elif change == "pad pitch":
        t["Kick"]["pads"] = {"200": {"tune": 1}}
    elif change == "pad setting":
        t["Kick"]["pads"] = {"36": {"pitch": 1}}
    elif change == "clip bar":
        t["Chops"]["clips"][0]["bar"] = 5
    elif change == "clip gain":
        t["Chops"]["clips"][0]["gain_db"] = 30
    elif change == "clip field":
        t["Chops"]["clips"][0]["gain"] = -3
    elif change == "kit and clips":
        t["Kick"]["clips"] = []
    elif change == "send":
        t["Drums"]["sends"] = {"reverb": 0.2}
    elif change == "volume":
        t["Drums"]["volume_db"] = 7
    elif change == "effect index":
        s["automation"][1]["effect"] = 3
    elif change == "effect param":
        s["automation"][1]["param"] = "gain"
    elif change == "main without effects":
        del s["main"]
    elif change == "main mixer":
        s["automation"].append(
            {"track": "Main", "device": "Mixer", "param": "Volume", "bars": [1, 1], "points": [[0, 1]]}
        )
    elif change == "stem":
        s["bounce"]["stems"].append("Nobody")
    elif change == "main field":
        s["main"]["volume_db"] = -3
    return s


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ("unknown kind", "an effect is {'kind': one of eq, compress"),
        ("eq type", "an eq's 'type' is one of peak"),
        ("out of range", "saturate's 'drive_db' is a number from 0 to 36"),
        ("typo", "eq has no 'freq'; it takes gain_db, hz, q, type"),
        ("missing number", "delay's 'time_ms' is a number from 1 to 2000"),
        ("key to itself", "'key' (the sidechain) is another of the spec's tracks"),
        ("key unknown", "'key' (the sidechain) is another of the spec's tracks"),
        ("key on eq", "eq has no 'key'"),
        ("too many effects", "'effects' is a list of up to 8 effects"),
        ("member unknown", "'group' is a list of the spec's tracks it holds"),
        ("group holds itself", "a group cannot hold itself"),
        ("two groups", "'Kick' is in the group 'Drums' already"),
        ("a loop", "a loop: 'Drums' needs 'Kick' needs 'Drums'"),
        ("pads on a synth", "'pads' are a kit's"),
        ("pad pitch", "a pad's key is its pitch, 0 to 127"),
        ("pad setting", "'pitch' is not a pad's setting"),
        ("clip bar", "'bar' is a bar from 1 to 4"),
        ("clip gain", "'gain_db' is a number from -70 to 24"),
        ("clip field", "a clip has no 'gain'"),
        ("kit and clips", "give 'kit', 'instrument', 'clips' (an audio track) or 'group', one of them"),
        ("send", "'sends' is {'space': 0..1, 'echo': 0..1}"),
        ("volume", "'volume_db' is a number from -70 to 6"),
        ("effect index", "'effect' is the effect's place in 'Kick''s effects, 1 to 2"),
        ("effect param", "'param' is one of effect 1's numbers: hz, gain_db, q"),
        ("main without effects", "'Main' has no 'effects' to automate"),
        ("main mixer", "the main takes only its effects' automation"),
        ("stem", "'bounce'.'stems' is a list of the spec's track names (groups too), 'space' or 'echo'"),
        ("main field", "'main' is {'effects': up to 8 effects}"),
    ],
)
def test_a_bad_engine_field_says_what_is_wrong(change: str, says: str) -> None:
    problems = song_spec.check(_with(change), engine=True)
    assert any(says in p for p in problems), problems


def test_check_leaves_the_spec_as_it_was() -> None:
    s = full()
    before = copy.deepcopy(s)
    song_spec.check(s, engine=True)
    song_spec.check(s)
    assert s == before


def test_zpkt_build_check_engine_checks_for_the_engine(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from zpkt.app import songbuild_cli

    path = tmp_path / "spec.json"
    path.write_text(json.dumps(full()))
    live = CliRunner().invoke(songbuild_cli.app, ["check", str(path)])
    assert live.exit_code == 1 and "engine-only" in live.output
    engine = CliRunner().invoke(songbuild_cli.app, ["check", "--engine", str(path)])
    assert engine.exit_code == 0 and engine.output.strip() == "ok: song_mossy_s1"
