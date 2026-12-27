"""zpkt.daw: a clip's fades as Live plays them, the default edge and a fade drawn on the clip."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.daw import importer
from zpkt.daw.model import MAIN_ID, Project
from zpkt.daw.render import Render, clip_frame, drawn_fade, edge_fade

RATE = 44100
TEMPO = 160.0  # the lab's tempo: a beat is 16537.5 frames
LIVE = Path(__file__).parent / "data" / "live_fades.npz"


def track(ident: int, name: str, kind: str = "audio", **more: Any) -> dict[str, Any]:
    return {
        "id": ident, "name": name, "kind": kind, "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True,
        "sends": [], "clips": [], "devices": [], "xml": f"xml-{ident}", "flags": [], **more,
    }  # fmt: skip


def lab_clip(file: Path, case: list[Any]) -> dict[str, Any]:
    """A clip of the lab's (`[start, end, file, from_s, settings]`) as the importer would read it."""
    start, end, _which, from_s = case[:4]
    settings = case[4] if len(case) > 4 else {}
    return {
        "kind": "audio", "file": str(file), "start": float(start), "end": float(end), "from_s": from_s,
        "to_s": from_s + (end - start) * 60.0 / TEMPO, "gain": 1.0, "pitch": 0, "plain": True,
        "fade_in": settings.get("Fades/FadeInLength", 0.0), "fade_out": settings.get("Fades/FadeOutLength", 0.0),
        "edge_in": settings.get("Fades/IsDefaultFadeIn", "true") == "true",
        "edge_out": settings.get("Fades/IsDefaultFadeOut", "true") == "true",
    }  # fmt: skip


def played(project: Project, name: str, beats: float) -> np.ndarray:
    render = Render(project, 0.0, beats, rate=RATE)
    fp = render.pre(project.track(name))
    assert fp is not None
    render._light(render.jobs[fp])
    return render.load(fp)


def test_drawn_fades_are_played_as_live_plays_them(tmp_path: Path) -> None:
    """Thirteen cases Live exported (27 December 2026, 44.1 kHz, Live 12.4): a constant signal through clips with
    drawn fades, default edges, and seams between the two kinds. The fixture holds the gain Live gave it."""
    live = np.load(LIVE)
    cases = json.loads(str(live["cases"]))
    level = tmp_path / "level.wav"
    sf.write(level, np.tile(np.array([0.5, -0.25], dtype=np.float32), (3 * RATE, 1)), RATE, subtype="FLOAT")
    project = Project.new(tmp_path / "proj", "lab", TEMPO)
    project.data["tracks"] = [
        track(i + 1, name, clips=[lab_clip(level, c) for c in clips]) for i, (name, clips) in enumerate(cases.items())
    ] + [track(MAIN_ID, "Main", "main", out="none")]
    project.save()
    for name in cases:
        theirs = live[name]
        ours = played(project, name, 8.5)[0, : len(theirs)] / np.float32(0.5)
        assert float(np.abs(ours - theirs).max()) < 1e-6, name


def test_a_drawn_fade_lasts_the_whole_samples_in_its_length() -> None:
    assert len(drawn_fade(0.0133330211455211459, RATE)) == 587  # 587.99 samples
    assert len(drawn_fade(0.0122, RATE)) == 538  # 538.02 samples
    fade = drawn_fade(0.0301, RATE)
    assert fade[0] == 0.0 and 0.999 < fade[-1] < 1.0 and np.all(np.diff(fade) > 0)
    assert np.array_equal(edge_fade(RATE)[:32], drawn_fade(0.004, RATE)[:32])  # the same curve as the default edge


def test_a_fade_drawn_on_either_side_keeps_two_touching_clips_apart(tmp_path: Path) -> None:
    """Only two default edges that meet are crossfaded before the seam. With a drawn fade the earlier clip is at
    nothing on the seam and the later one starts from nothing there."""
    ones = tmp_path / "ones.wav"
    sf.write(ones, np.ones((3 * RATE, 2), dtype=np.float32), RATE, subtype="FLOAT")
    drawn = {"Fades/FadeOutLength": 0.0133330211455211459, "Fades/IsDefaultFadeOut": "false"}
    project = Project.new(tmp_path / "proj", "lab", TEMPO)
    project.data["tracks"] = [
        track(1, "drawn", clips=[lab_clip(ones, [4, 6, "", 0.0, drawn]), lab_clip(ones, [6, 8, "", 0.0])]),
        track(2, "default", clips=[lab_clip(ones, [4, 6, "", 0.0]), lab_clip(ones, [6, 8, "", 0.5])]),
        track(MAIN_ID, "Main", "main", out="none"),
    ]
    project.save()
    seam = clip_frame(6.0, TEMPO, RATE)
    drawn_gain, default_gain = played(project, "drawn", 8.5)[0], played(project, "default", 8.5)[0]
    assert drawn_gain[seam] == 0.0 and drawn_gain[seam - 1] < 0.001 and drawn_gain[seam - 588] == 1.0
    assert 0.0 < drawn_gain[seam + 1] < 0.01 and drawn_gain[seam + 176] == 1.0  # the later clip's own 4 ms edge
    # Two default edges: the later clip's file is heard under the earlier one's last 4 ms, and the two sum to one.
    assert abs(default_gain[seam - 88] - 1.0) < 1e-6 and default_gain[seam] == 1.0


def test_a_fade_out_belongs_to_the_clips_end_not_the_files(tmp_path: Path) -> None:
    """A clip drawn to the end of its file often ends a hair after it (HW002's risers: 0.002 samples). The file
    then gives one sample less than the clip holds, and Live fades it out all the same, drawn fade or default."""
    frames = 30000
    ones = tmp_path / "ones.wav"
    sf.write(ones, np.ones((frames, 2), dtype=np.float32), RATE, subtype="FLOAT")
    end = (frames + 0.002) / RATE * TEMPO / 60.0  # in beats, from beat 0
    drawn = {"Fades/FadeOutLength": 0.0133330211455211459, "Fades/IsDefaultFadeOut": "false"}
    project = Project.new(tmp_path / "proj", "lab", TEMPO)
    project.data["tracks"] = [
        track(1, "drawn", clips=[{**lab_clip(ones, [0, end, "", 0.0, drawn]), "to_s": frames / RATE}]),
        track(2, "default", clips=[{**lab_clip(ones, [0, end, "", 0.0]), "to_s": frames / RATE}]),
        track(MAIN_ID, "Main", "main", out="none"),
    ]
    project.save()
    assert clip_frame(end, TEMPO, RATE) == frames + 1  # the clip holds one sample more than the file has
    for name, length in (("drawn", 587), ("default", 176)):
        gain = played(project, name, 4.0)[0]
        assert 0.0 < gain[frames - 1] < 0.002 and gain[frames - length - 2] == 1.0, name


@pytest.mark.parametrize(
    ("fades", "plain"),
    [
        ({}, True),  # Live's default edges
        ({"FadeInLength": 0.0133330211455211459, "IsDefaultFadeIn": "false"}, True),  # a drawn fade
        ({"FadeOutLength": 0.1, "IsDefaultFadeOut": "false"}, False),  # 4410 samples exactly: Live makes 4409 of it
        ({"FadeInLength": 0.005, "IsDefaultFadeIn": "false"}, False),  # 220.5 at 44.1 kHz, but 240 at 48 kHz
        ({"FadeInLength": 0.0133330211455211459, "IsDefaultFadeIn": "false", "FadeInCurveSkew": 0.3}, False),
        ({"IsDefaultFadeOut": "false"}, False),  # dragged to nothing: Live does something else again
    ],
)
def test_which_fades_the_importer_takes(fades: dict[str, Any], plain: bool) -> None:
    values = {
        "FadeInLength": 0, "FadeOutLength": 0, "CrossfadeInState": 0, "FadeInCurveSkew": 0, "FadeInCurveSlope": 0,
        "FadeOutCurveSkew": 0, "FadeOutCurveSlope": 0, "IsDefaultFadeIn": "true", "IsDefaultFadeOut": "true", **fades,
    }  # fmt: skip
    inner = "".join(f'<{key} Value="{value}"/>' for key, value in values.items())
    clip = ET.fromstring(
        f'<AudioClip Time="4"><CurrentEnd Value="8"/><Name Value="c"/><IsWarped Value="false"/><Fade Value="true"/>'
        f'<Loop><LoopStart Value="0"/><LoopEnd Value="1.5"/></Loop><SampleVolume Value="1"/>'
        f'<SampleRef><FileRef><Path Value="/x/loop.wav"/></FileRef></SampleRef><Fades>{inner}</Fades></AudioClip>'
    )
    assert importer._audio_clip(clip)["plain"] is plain
