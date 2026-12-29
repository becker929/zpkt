"""`zpkt daw render --rest`: a track that can't be played yet is left out and named, and the others are heard."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw.chat_song import RATE, a_song
from zpkt.daw import cli, edits, lacks
from zpkt.daw.model import Project
from zpkt.daw.render import Render


def live(index: int, tag: str, **more: Any) -> dict[str, Any]:
    """A device of Live's that zpkt daw has no version of."""
    return {"index": index, "kind": "live", "tag": tag, "name": tag, "on": True, "automated": False, "xml": "", **more}


def lacking_song(folder: Path) -> Project:
    """The hats have an effect that only Live has, and the pad a stretched clip. So has the group an effect."""
    song = a_song(folder)
    song.track("Hats")["devices"] = [live(0, "Erosion")]
    song.track("Tops")["devices"] = [live(0, "Overdrive")]
    song.track("Pad")["clips"][3]["plain"] = song.track("Pad")["clips_edited"] = False
    song.save()
    return song


def heard(song: Project, *args: str) -> tuple[np.ndarray, dict[str, Any]]:
    """The Main of `zpkt daw render`, and its answer."""
    out: dict[str, Any] = {}

    def keep(text: str = "", *_a: object, **_k: object) -> None:
        out["said"] = f"{out.get('said', '')}{text}\n"

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("builtins.print", keep)
        with pytest.raises(SystemExit) as end:
            cli.main(["render", str(song.dir), "--json", *args])
    assert not end.value.code, out
    answer = json.loads(out["said"][out["said"].index("{") :])
    [file] = [row["file"] for row in answer["files"].values()]
    return sf.read(file)[0], answer


def without(song: Project, *lines: str) -> np.ndarray:
    """The same song where nothing is lacking, with these edits."""
    whole = Project.load(song.dir)
    for track in whole.tracks:
        track["devices"] = []
        for clip in track["clips"]:
            clip["plain"] = True
    render = Render(edits.apply(whole, list(lines)))
    return sf.read(render.run(["Main"])["files"]["Main"])[0]


def test_the_rest_is_played_and_what_is_missing_is_named(tmp_path: Path) -> None:
    song = lacking_song(tmp_path)
    before = (song.dir / "project.json").read_bytes()
    sound, answer = heard(song, "--rest")
    assert answer["left_out"] == {"Hats": ["Erosion"], "Pad": ["a stretched audio clip"]}
    assert answer["played_without"] == {"Tops": ["Overdrive"]}
    assert np.array_equal(sound, without(song, "Hats.on=false", "Pad.on=false"))  # the clap is heard, through its group
    assert len(sound) >= 24 * RATE and np.abs(sound).max() > 0.1
    assert (song.dir / "project.json").read_bytes() == before


def test_without_the_choice_it_still_refuses(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as end:
        cli.main(["render", str(lacking_song(tmp_path).dir)])
    assert "cannot play 3 tracks" in str(end.value.code)


def test_a_variant_that_switches_such_a_track_on_is_heard_without_it(tmp_path: Path) -> None:
    song = lacking_song(tmp_path)
    for line in ("Hats.on=false", "Pad.on=false"):
        edits.change(song, line)
    song.save()
    old, answer = heard(song, "--rest")
    assert not answer["left_out"] and answer["played_without"] == {"Tops": ["Overdrive"]}
    new, answer = heard(song, "--rest", "--variant=Pad.on=true; Kick.volume=-10dB")
    assert answer["left_out"] == {"Pad": ["a stretched audio clip"]}
    assert old.shape == new.shape and np.abs(old - new).max() > 0.05  # the kick's edit is heard


def test_a_sidechain_that_listens_to_a_track_left_out_hears_silence(tmp_path: Path) -> None:
    song = lacking_song(tmp_path)
    key = {"track": song.track("Hats")["id"], "tap": "PostFxPreMixer"}
    song.track("Kick")["devices"] = [live(0, "Compressor2", key=key)]
    song.save()
    _sound, answer = heard(song, "--rest")
    assert set(answer["left_out"]) == {"Kick", "Hats", "Pad"}


def test_clips_that_were_edited_and_are_lives_to_play_are_left_out_too(tmp_path: Path) -> None:
    song = lacking_song(tmp_path)
    song.track("Pad")["clips_edited"] = True
    song.save()
    _sound, answer = heard(song, "--rest")
    assert set(answer["left_out"]) == {"Hats", "Pad"}


def test_what_live_made_before_is_still_heard(tmp_path: Path) -> None:
    song = lacking_song(tmp_path)
    render = Render(song)
    goal = render.post(song.track("Main"))
    assert goal and render.for_live([goal])
    for fp in render.needed([goal]):
        if render.jobs[fp]["kind"] == "live":
            render.keep(fp, np.zeros((2, render.frames), np.float32))
    assert not render.for_live([goal])
    same, none = lacks.rest(render, song, ["Main"])
    assert same is song and not none.lines()


def test_two_tracks_that_play_the_same_are_both_left_out(tmp_path: Path) -> None:
    song = lacking_song(tmp_path)
    twin = {**copy.deepcopy(song.track("Pad")), "id": 50, "name": "Pad 2"}
    song.data["tracks"].insert(0, twin)
    song.save()
    _sound, answer = heard(song, "--rest")
    assert set(answer["left_out"]) == {"Hats", "Pad", "Pad 2"}


def test_a_song_that_lacks_nothing_is_the_same_song(tmp_path: Path) -> None:
    song = a_song(tmp_path)
    plain, _answer = heard(song)
    sound, answer = heard(song, "--rest")
    assert np.array_equal(plain, sound) and answer["left_out"] == {} == answer["played_without"]


def test_an_end_that_is_left_out_leaves_the_song_as_long(tmp_path: Path) -> None:
    song = lacking_song(tmp_path)
    for name in ("Kick", "Clap"):
        edits.change(song, f"{name}: cut 48 96")
    song.save()
    sound, _answer = heard(song, "--rest")
    assert len(sound) >= 24 * RATE


def test_the_lines_name_the_track_and_what_it_lacks() -> None:
    lines = lacks.Without({"a: b": ["Erosion", "Gate"]}, {"Drums": ["Overdrive"]}).lines()
    assert lines == [f"{lacks.LEFT_OUT}: a: b: Erosion, Gate", f"{lacks.PLAYED_WITHOUT}: Drums: Overdrive"]
