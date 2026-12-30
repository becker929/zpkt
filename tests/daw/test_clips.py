"""zpkt.daw: the audio clips the renderer plays without being exact to the sample (pitched, fades off, warped)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from zpkt.daw import importer, plan, substitute
from zpkt.daw.model import Project
from zpkt.daw.render import Render, free_clip, onsets, waited

RATE = 44100
TEMPO = 120.0  # a beat is 22050 frames


def xml_clip(inner: str, markers: list[tuple[float, float]] = ()) -> dict[str, Any]:  # type: ignore[assignment]
    marks = "".join(f'<WarpMarker SecTime="{s}" BeatTime="{b}"/>' for s, b in markers)
    return importer._audio_clip(
        ET.fromstring(
            f'<AudioClip Time="4"><CurrentEnd Value="8"/><Name Value="c"/><SampleVolume Value="1"/>{inner}'
            f'<SampleRef><FileRef><Path Value="/x/loop.wav"/></FileRef></SampleRef><WarpMarkers>{marks}</WarpMarkers>'
            f"</AudioClip>"
        )
    )


def clip(file: Path, **more: Any) -> dict[str, Any]:
    return {
        "kind": "audio", "file": str(file), "start": 0.0, "end": 4.0, "from_s": 0.0, "to_s": 2.0, "gain": 1.0,
        "pitch": 0.0, "plain": True, "free": True, "fades": False, "warped": False, "mode": 0, "loop": False,
        "rel": 0.0, "bpm": None, "at_s": 0.0, "fade_in": 0.0, "fade_out": 0.0, "edge_in": True, "edge_out": True,
        **more,
    }  # fmt: skip


def test_the_importer_says_which_clips_the_engine_plays() -> None:
    plain = '<Loop><LoopStart Value="0"/><LoopEnd Value="1.5"/><LoopOn Value="false"/></Loop>'
    pitched = xml_clip(f'<IsWarped Value="false"/><PitchCoarse Value="7"/>{plain}')
    assert pitched["plain"] and pitched["free"] and pitched["pitch"] == 7
    hard = xml_clip(f'<IsWarped Value="false"/><Fade Value="false"/>{plain}')
    assert hard["plain"] and hard["free"] and not hard["fades"]
    loop = '<Loop><LoopStart Value="0"/><LoopEnd Value="4"/><LoopOn Value="true"/><StartRelative Value="1"/></Loop>'
    warped = xml_clip(f'<IsWarped Value="true"/><WarpMode Value="0"/>{loop}', [(1.0, 0.0), (1.5, 1.0)])
    assert warped["free"] and warped["bpm"] == 120.0 and warped["at_s"] == 1.0 and warped["loop"] and warped["rel"] == 1
    complex_mode = xml_clip(f'<IsWarped Value="true"/><WarpMode Value="4"/>{loop}', [(0.0, 0.0), (0.5, 1.0)])
    assert not complex_mode["plain"] and complex_mode["stretchable"]
    bent = xml_clip(f'<IsWarped Value="true"/><WarpMode Value="0"/>{loop}', [(0.0, 0.0), (0.5, 1.0), (1.5, 2.0)])
    assert not bent["plain"] and not bent["stretchable"]  # markers that are not on one line: Live's


def test_a_pitched_clip_runs_through_its_file_faster(tmp_path: Path) -> None:
    file = tmp_path / "tone.wav"
    sf.write(file, 0.5 * np.sin(2 * np.pi * 440.0 * np.arange(4 * RATE) / RATE), RATE, subtype="FLOAT")
    out = free_clip(clip(file, pitch=12.0), RATE, TEMPO, RATE)
    peak = np.argmax(np.abs(np.fft.rfft(out[0] * np.hanning(RATE))))
    assert peak == 880 and abs(np.abs(out).max() - 0.5) < 0.01


def test_a_warped_clip_at_the_songs_tempo_loops_its_file(tmp_path: Path) -> None:
    file = tmp_path / "ramp.wav"
    ramp = (np.arange(4 * RATE) / (4 * RATE)).astype(np.float32)
    sf.write(file, ramp, RATE, subtype="FLOAT")
    # the file's beat 0 is at 1 s; the loop is its beats 1 to 2 (1.5 s to 2 s) and the clip starts half-way into it
    looped = clip(file, warped=True, bpm=120.0, at_s=1.0, loop=True, from_s=1.0, to_s=2.0, rel=0.5)
    out = free_clip(looped, RATE, TEMPO, 2 * 22050)[0]
    first = ramp[int(1.75 * RATE) : 2 * RATE]
    np.testing.assert_allclose(out[:11025], first, atol=1e-6)
    np.testing.assert_allclose(out[11025:33075], ramp[int(1.5 * RATE) : 2 * RATE], atol=1e-6)
    np.testing.assert_allclose(out[33075:], ramp[int(1.5 * RATE) : int(1.75 * RATE)], atol=1e-6)


def test_a_clip_with_its_fades_off_rings_for_a_millisecond_unless_another_starts_there(tmp_path: Path) -> None:
    file = tmp_path / "level.wav"
    sf.write(file, np.full(4 * RATE, 0.5, dtype=np.float32), RATE, subtype="FLOAT")
    project = Project.new(tmp_path / "proj", "lab", TEMPO)
    alone = {"clips": [clip(file, end=1.0)]}
    met = {"clips": [clip(file, end=1.0), clip(file, start=1.0, end=2.0, gain=0.5)]}
    base = {"kind": "audio", "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True, "sends": []}
    project.data["tracks"] = [
        {**base, "id": i + 1, "name": name, "devices": [], "xml": name, "flags": [], **one}
        for i, (name, one) in enumerate({"alone": alone, "met": met}.items())
    ]
    heard = {}
    for name in ("alone", "met"):
        render = Render(project, 0.0, 4.0, rate=RATE)
        fp = render.pre(project.track(name))
        assert fp is not None
        render._light(render.jobs[fp])
        heard[name] = render.load(fp)[0]
    assert heard["alone"][0] == 0.5 and heard["alone"][22049] == 0.5  # it starts and stays at full level
    assert 0.0 < heard["alone"][22050 + 30] < 0.5 and heard["alone"][22050 + 44] == 0.0
    assert heard["met"][22049] == 0.5 and heard["met"][22050] == 0.25  # no tail under the clip that follows


def test_a_clip_that_begins_before_its_file_waits_for_it(tmp_path: Path) -> None:
    file = tmp_path / "ramp.wav"
    ramp = (np.arange(1, 4 * RATE + 1) / (4 * RATE)).astype(np.float32)
    sf.write(file, ramp, RATE, subtype="FLOAT")
    # the file begins on the clip's beat 1.5; the loop is the beats 0 to 3
    looped = clip(file, warped=True, bpm=120.0, at_s=-0.75, loop=True, from_s=0.0, to_s=3.0, rel=1.0)
    out = free_clip(looped, RATE, TEMPO, 5 * 22050)[0]
    one = np.concatenate([np.zeros(33075), ramp[:33075]])  # one pass of the loop
    np.testing.assert_allclose(out, np.concatenate([one[22050:], one])[: 5 * 22050], atol=1e-6)
    assert waited(looped) and not waited(clip(file, warped=True, bpm=120.0, at_s=1.0, loop=True))


def test_stretched_clips_get_a_stand_in_only_with_substitutes(tmp_path: Path) -> None:
    file = tmp_path / "hits.wav"
    hits = np.zeros(2 * RATE, dtype=np.float32)
    for at in (0, RATE // 2, RATE, 3 * RATE // 2):  # a hit every half second: a beat at 120
        hits[at : at + 2000] = 0.5 * np.sin(2 * np.pi * 200.0 * np.arange(2000) / RATE) * np.linspace(1, 0, 2000)
    sf.write(file, hits, RATE, subtype="FLOAT")
    assert onsets(np.stack([hits, hits]), RATE) == [0, RATE // 2 + 1, RATE + 1, 3 * RATE // 2 + 1]  # a sine: from 0
    project = Project.new(tmp_path / "proj", "lab", 150.0)
    stretched = clip(file, warped=True, bpm=120.0, to_s=4.0, plain=False, free=False, stretchable=True)
    base = {"kind": "audio", "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True, "sends": []}
    project.data["tracks"] = [
        {**base, "id": 1, "name": "t", "devices": [], "xml": "x", "flags": [], "clips": [stretched]}
    ]
    assert plan.source(project.track("t")) == "live"
    ours = substitute.applied(project, log=lambda *_: None)
    assert plan.source(ours.track("t")) == "clips" and plan.source(project.track("t")) == "live"
    out = free_clip(ours.track("t")["clips"][0], RATE, 150.0, RATE)[0]
    beat = round(RATE * 60 / 150)  # the hits are on the song's beats now, each as it is in the file
    np.testing.assert_allclose(out[beat : beat + 1900], hits[:1900], atol=1e-6)
    np.testing.assert_allclose(out[:2000], hits[:2000], atol=1e-6)
