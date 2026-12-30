"""The song as the pages draw it (zpkt.daw.timeline): lanes, clips, and what is silent."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.daw.chat_song import a_song
from zpkt.ableton_live import config
from zpkt.daw import chat_ears, edits, timeline
from zpkt.daw.model import Project


@pytest.fixture
def song(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("ZPKT_DATA_DIR", str(tmp_path / "data"))
    config.rig.cache_clear()
    yield a_song(tmp_path)
    config.rig.cache_clear()


def lane(project: Project, name: str) -> dict[str, Any]:
    return next(t for t in timeline.view(project)["tracks"] if t["name"] == name)


def silent(project: Project, name: str) -> list[tuple[float, float]]:
    return [(r["start"], r["end"]) for r in lane(project, name)["regions"] if r["muted"]]


def test_every_track_is_a_lane_with_its_clips(song: Project) -> None:
    got = timeline.view(song)
    assert [t["name"] for t in got["tracks"]] == [t["name"] for t in song.tracks]
    assert (got["tempo"], got["bars"], got["beats_per_bar"]) == (240.0, 24, 4.0)
    kick = lane(song, "Kick")
    assert len(kick["regions"]) == 24 and not kick["muted"] and kick["hush"] == ""
    first = got["clips"][kick["regions"][0]["id"]]
    assert first["kind"] == "audio" and first["file"] in got["files"] and (first["start"], first["end"]) == (0.0, 4.0)
    assert {r["id"] for t in got["tracks"] for r in t["regions"]} == set(got["clips"])


def test_what_nobody_hears_is_silent_and_says_why(song: Project) -> None:
    edits.change(song, "Hats.on=false")
    assert lane(song, "Hats")["hush"] == "it is muted" and len(silent(song, "Hats")) == 20
    assert not silent(song, "Clap")
    edits.change(song, "Tops.on=false")  # the group that the clap plays into
    assert lane(song, "Clap")["hush"] == "Tops is muted" and len(silent(song, "Clap")) == 16
    for row, track in zip(chat_ears.heard(song), timeline.view(song)["tracks"], strict=True):
        assert track["muted"] == (not row["bars"]) and track["hush"] == row["why"]  # the chat says the same


def test_a_clip_that_is_heard_in_some_bars_is_drawn_in_pieces(song: Project) -> None:
    pad = song.track("Pad")
    pad["clips"] = [{**pad["clips"][0], "start": 2.0, "end": 30.0}]
    pad["moves"] = {"on": [[0.0, True], [8.0, False], [16.0, True]]}
    regions = lane(song, "Pad")["regions"]
    assert [(r["start"], r["end"], r["muted"]) for r in regions] == [(2.0, 8.0, False), (8.0, 16.0, True), (16.0, 30.0, False)]  # fmt: skip
    assert len({r["id"] for r in regions}) == 1  # one clip, so a tap on any piece opens it
    pad["clips"][0]["off"] = True
    assert silent(song, "Pad") == [(2.0, 30.0)]


def test_a_clip_says_where_in_its_file_it_is(song: Project) -> None:
    pad = song.track("Pad")
    plain = pad["clips"][0]

    def second(beat: float, **more: Any) -> float:
        """Where the page looks in the file for this beat of the song (inClip and secondOf in timeline.js)."""
        pad["clips"] = [{**plain, "start": 8.0, "end": 40.0, **more}]
        clip = timeline.view(song)["clips"][f"t{pad['id']}.0"]
        if not clip["warping"]:
            return float(clip["sm"] + (beat - 8) * 60 / song.tempo)
        at = clip["sm"] + beat - 8
        if clip["looping"] and at >= clip["le"]:
            at = clip["ls"] + (at - clip["ls"]) % (clip["le"] - clip["ls"])
        (s0, b0), (s1, b1) = clip["markers"]
        return float(s0 + (at - b0) * (s1 - s0) / (b1 - b0))

    assert second(12, from_s=1.0) == pytest.approx(2.0)  # 4 beats are a second at 240 bpm
    assert second(12, from_s=1.0, pitch=12.0) == pytest.approx(3.0)  # an octave up runs through it twice as fast
    warped = {"warped": True, "bpm": 120.0, "at_s": 0.5, "from_s": 4.0, "to_s": 8.0}  # in beats of its file
    assert second(8, **warped) == pytest.approx(2.5)
    assert second(10, **warped, loop=True, rel=3.0) == pytest.approx(3.0)  # beat 9 of a loop from 4 to 8 is beat 5


def test_notes_and_the_colour_of_the_set(song: Project) -> None:
    pad = song.track("Pad")
    pad["clips"] = [{"kind": "midi", "name": "Riff", "start": 4.0, "end": 12.0, "loop_start": 1.0, "loop_end": 5.0,
                     "start_rel": 0.5, "loop_on": True, "notes": [[60, 1.0, 0.5, 100]]}]  # fmt: skip
    pad["xml"] = song.put(b'<AudioTrack Id="4"><Name /><Color Value="1" /><Clips><Color Value="5" /></Clips></AudioTrack>')  # fmt: skip
    got = timeline.view(song)
    clip = got["clips"][f"t{pad['id']}.0"]
    assert (clip["sm"], clip["ls"], clip["le"], clip["looping"]) == (1.5, 1.0, 5.0, True)
    assert clip["notes"] == [[60, 1.0, 0.5, 100]]
    assert lane(song, "Pad")["color"] == "#ffa529" and lane(song, "Kick")["color"] == ""
