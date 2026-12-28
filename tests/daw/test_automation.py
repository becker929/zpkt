"""zpkt.daw: automation as Live plays it: a device's own switch, its other switches, gliding numbers, the mixer."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from zpkt.daw import importer, native, plan
from zpkt.daw.model import Project
from zpkt.daw.render import Render

RATE = 44100
TEMPO = 160.0  # the lab's tempo
LIVE = Path(__file__).parent / "data" / "live_automation.npz"
BEFORE = -63072000.0
MIXER = {"Volume": "volume", "Pan": "pan", "Speaker": "on"}


def manual(value: object) -> str:
    return f'<Manual Value="{str(value).lower() if isinstance(value, bool) else value}" />'


def move(path: str, points: list[list[Any]]) -> dict[str, Any]:
    return {"path": path, "events": [[BEFORE, points[0][1]], *points], "step": not isinstance(points[0][1], float)}


def utility(spec: dict[str, Any]) -> ET.Element:
    values = {"On": True, "Gain": 1.0, "StereoWidth": 1.0, "Mute": False, **spec.get("set", {})}
    return ET.fromstring(
        "<StereoGain>" + "".join(f"<{k}>{manual(v)}</{k}>" for k, v in values.items()) + "</StereoGain>"
    )


@pytest.mark.parametrize(
    ("name", "close"),
    [
        ("on_switch", 1e-5), ("mute_switch", 1e-6), ("speaker_switch", 1e-5), ("gain_jump", 0.008),
        ("gain_glide", 0.02), ("width_glide", 0.001), ("fader_glide", 0.02), ("pan_glide", 0.003),
        ("fader_law", 0.003), ("fader_top", 0.002),
    ],
)  # fmt: skip
def test_envelopes_are_played_as_live_plays_them(name: str, close: float) -> None:
    """Ten cases Live exported (27 December 2026, 44.1 kHz, Live 12.4): a constant signal through a Utility or the
    track's mixer with an envelope drawn. The fixture holds the gain Live gave each side, around every point of the
    envelope and every 331st sample between."""
    live = np.load(LIVE)
    spec = json.loads(str(live["cases"]))[name]
    frames, gain = live[f"{name}_frames"], live[f"{name}_gain"]
    audio = np.tile(np.array([[0.5], [-0.25]], dtype=np.float32), (1, 3 * RATE))
    if "mixer" in spec:
        moves = {MIXER[k]: move(k, points)["events"] for k, points in spec["mixer"].items()}
        ours = audio * native.mixer_gains(moves, 1.0, 0.0, 3 * RATE, RATE, TEMPO, 0.0).astype(np.float32)
    else:
        dev = utility(spec)
        moves = [move(path, points) for path, points in spec["auto"].items()]
        rest = [m for m in moves if m["path"] != "On"]
        assert native.follows(dev, rest)
        switch = [m["events"] for m in moves if m["path"] == "On"]
        device = {"name": name, "native": native.read(dev), "moves": rest, **({"switch": switch[0]} if switch else {})}
        ours = native.run_device(device, audio, RATE, TEMPO, 0.0, None, ET.tostring(dev))
    np.testing.assert_allclose(ours[:, frames] / np.array([[0.5], [-0.25]]), gain, atol=close)


def test_the_fader_and_its_way_are_one_curve() -> None:
    way = np.array([0.0, 0.01, 0.1, 0.3, 0.4, 0.85, 1.0])
    np.testing.assert_allclose(native.fader_way(native.fader_gain(way)), way, atol=1e-9)
    assert abs(float(native.fader_gain(0.85)) - 1.0) < 1e-12 and abs(float(native.fader_gain(1.0)) - 1.99526) < 1e-5
    assert float(native.fader_way(0.0003162277571)) == 0.0  # what a set holds for a fader all the way down


def eq(gain: float = 6.0, on: bool = True) -> ET.Element:
    band = (
        f"<IsOn>{manual(True)}</IsOn><Mode>{manual(3)}</Mode><Freq>{manual(1000.0)}</Freq><Gain>{manual(gain)}</Gain>"
    )
    return ET.fromstring(
        f"<Eq8><On>{manual(on)}</On><Bands.0><ParameterA>{band}<Q>{manual(1.0)}</Q></ParameterA></Bands.0></Eq8>"
    )


def noise(seconds: float = 1.0) -> np.ndarray:
    return (np.random.default_rng(3).standard_normal((2, int(seconds * RATE))) * 0.1).astype(np.float32)


def test_a_gliding_eq_keeps_its_filters_going() -> None:
    dev, audio = eq(), noise()
    steady = native.run(native.read(dev), audio, RATE)  # type: ignore[arg-type]
    still = {"path": "Bands.0/ParameterA/Gain", "events": [[BEFORE, 6.0], [1.0, 6.0]], "step": False}
    assert native.follows(dev, [still])
    np.testing.assert_allclose(native.run_moving(dev, [still], audio, RATE, 120.0, 0.0), steady, atol=1e-6)
    glide = {**still, "events": [[BEFORE, 0.0], [0.0, 0.0], [1.0, 6.0]]}  # up to 6 dB over the first half second
    moved = native.run_moving(dev, [glide], audio, RATE, 120.0, 0.0)
    assert np.allclose(moved[:, :200], audio[:, :200], atol=1e-4)  # no gain yet: the sound as it is
    np.testing.assert_allclose(moved[:, RATE * 3 // 4 :], steady[:, RATE * 3 // 4 :], atol=2e-4)  # there, and settled
    part = native.run_moving(dev, [glide], audio[:, 4410:], RATE, 120.0, 0.0, None, np.arange(4410, RATE))
    assert np.abs(part[:, 8820:] - moved[:, 13230:]).max() < 1e-3  # told where in the song it is, it glides the same


def test_a_band_switched_on_starts_from_nothing_and_one_switched_off_is_gone_at_once() -> None:
    dev, audio = eq(12.0), noise()
    band = {"path": "Bands.0/ParameterA/IsOn", "events": [[BEFORE, True], [0.5, False], [1.0, True]], "step": True}
    out = native.run_moving(dev, [band], audio, RATE, 120.0, 0.0)
    settings = native.read(dev)
    assert settings is not None
    quarter, half = RATE // 4, RATE // 2
    np.testing.assert_allclose(out[:, :quarter], native.run(settings, audio, RATE)[:, :quarter], atol=1e-6)
    assert np.array_equal(out[:, quarter:half], audio[:, quarter:half])
    np.testing.assert_allclose(out[:, half:], native.run(settings, audio[:, half:], RATE), atol=1e-6)


def test_a_device_switched_off_stops_and_goes_on_where_it_was() -> None:
    audio = noise()
    events = [[BEFORE, True], [0.5, False], [1.0, True]]
    at, weight = native.gate(events, RATE, RATE, 120.0, 0.0)
    quarter, half = RATE // 4, RATE // 2
    assert list(at[:3]) == [0, 1, 2] and at[quarter + 43] == quarter + 43 and at[quarter + 44] == half
    assert weight[quarter] == 1.0 and 0.0 < weight[quarter + 22] < 1.0 and weight[quarter + 44] == 0.0
    assert weight[half] == 0.0 and weight[half + 44] == 1.0
    settings = native.read(eq(12.0))
    assert settings is not None
    out = native.run_device({"native": settings, "switch": events}, audio, RATE, 120.0, 0.0)
    joined = np.concatenate([audio[:, : quarter + 44], audio[:, half:]], axis=1)  # the EQ never heard the rest
    wet = native.run(settings, joined, RATE)
    np.testing.assert_allclose(out[:, half + 44 :], wet[:, quarter + 88 :], atol=1e-6)
    assert np.array_equal(out[:, quarter + 44 : half], audio[:, quarter + 44 : half])
    comp = ET.fromstring(
        f"<Compressor2><Threshold>{manual(0.05)}</Threshold><Ratio>{manual(4.0)}</Ratio><Model>{manual(1)}</Model>"
        f"<Attack>{manual(1.0)}</Attack><Release>{manual(30.0)}</Release><Knee>{manual(6.0)}</Knee></Compressor2>"
    )
    squeezed = native.read(comp)
    if squeezed is not None:  # Live's Compressor starts anew when it is switched on
        out = native.run_device({"native": squeezed, "switch": events}, audio, RATE, 120.0, 0.0)
        fresh = native.run(squeezed, audio[:, half:], RATE)
        np.testing.assert_allclose(out[:, half + 44 :], fresh[:, 44:], atol=1e-6)


def test_the_importer_says_what_the_engine_follows() -> None:
    dev = utility({})
    base = {
        "kind": "live",
        "tag": "StereoGain",
        "name": "u",
        "print": "p",
        "automated": True,
        "native": {},
        "on": False,
    }
    switch, gain = move("On", [[0.0, True], [4.0, False]]), move("Gain", [[0.0, 1.0], [4.0, 0.5]])
    out = dict(base)
    importer._followed(out, dev, [switch, gain], True)
    assert out["followed"] and out["switch"] == switch["events"] and out["moves"] == [gain] and out["on"]
    assert out["print"] != "p" and plan.hosted({**out, "native": {"device": "StereoGain"}})
    other = dict(base)
    importer._followed(other, dev, [move("Drive", [[0.0, 0.0], [4.0, 1.0]])], True)  # a number of unknown scale
    assert "followed" not in other and not plan.hosted({**other, "native": {"device": "StereoGain"}})
    plug = {**base, "kind": "vst3", "native": None}
    importer._followed(plug, dev, [switch], False)  # a plug-in: its own switch, nothing else
    assert plug["followed"] and plug["switch"] == switch["events"]
    knob = {**base, "kind": "vst3"}
    importer._followed(knob, dev, [switch, move("ParameterList/x", [[0.0, 0.0], [1.0, 1.0]])], False)
    assert "followed" not in knob


def test_a_track_with_envelopes_on_its_mixer_is_faded_by_the_engine(tmp_path: Path) -> None:
    import soundfile as sf

    file = tmp_path / "level.wav"
    sf.write(file, np.full(2 * RATE, 0.5, dtype=np.float32), RATE, subtype="FLOAT")
    clip = {
        "kind": "audio", "file": str(file), "start": 0.0, "end": 4.0, "from_s": 0.0, "to_s": 2.0, "gain": 1.0,
        "pitch": 0, "plain": True, "fade_in": 0.0, "fade_out": 0.0, "edge_in": True, "edge_out": True,
    }  # fmt: skip
    moves = {"volume": [[BEFORE, 1.0], [1.0, 1.0], [3.0, 0.2]], "on": [[BEFORE, True], [3.5, False]]}
    project = Project.new(tmp_path / "proj", "lab", 120.0)
    project.data["tracks"] = [
        {
            "id": 1, "name": "t", "kind": "audio", "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True,
            "sends": [], "clips": [clip], "devices": [], "xml": "x", "flags": [], "moves": moves,
        }
    ]  # fmt: skip
    render = Render(project, 0.0, 4.0, rate=RATE)
    fp = render.post(project.track("t"))
    assert fp is not None and render.jobs[fp]["kind"] == "fader"
    render._light(render.jobs[render.jobs[fp]["deps"][0]])
    render._light(render.jobs[fp])
    heard = render.load(fp)[0]
    assert abs(heard[RATE // 4] - 0.5) < 1e-6  # before the glide
    assert abs(20 * np.log10(heard[RATE] / 0.5) + 6.99) < 0.01  # half-way down to -14 dB: the fader moves in dB
    assert abs(heard[RATE * 3 // 2 + 2000] - 0.1) < 1e-4 and heard[RATE * 7 // 4 + 80] == 0.0  # there; switched off


def test_an_envelope_that_never_moves_sets_the_value_and_is_gone() -> None:
    def envelope(ident: int, *values: object) -> str:
        events = "".join(f'<FloatEvent Time="{t}" Value="{v}" />' for t, v in zip((BEFORE, 8.0), values, strict=False))
        target = f'<EnvelopeTarget><PointeeId Value="{ident}" /></EnvelopeTarget>'
        return f"<AutomationEnvelope>{target}<Automation><Events>{events}</Events></Automation></AutomationEnvelope>"

    track = ET.fromstring(
        "<AudioTrack><AutomationEnvelopes><Envelopes>"
        + envelope(1, 0.25, 0.25) + envelope(2, 0.5, 0.75) + envelope(3, 0.4, 0.4)
        + "</Envelopes></AutomationEnvelopes>"
        f'<Gain>{manual(1.0)}<AutomationTarget Id="1" /></Gain><Width>{manual(1.0)}<AutomationTarget Id="2" /></Width>'
        f'<ParameterValue>{manual(0.9)}<AutomationTarget Id="3" /></ParameterValue></AudioTrack>'
    )  # fmt: skip
    importer._settle(track)
    assert track.find("Gain/Manual").attrib["Value"] == "0.25"  # type: ignore[union-attr]
    assert set(importer._automated(track)) == {"2", "3"}  # the one that moves, and a plug-in's own (its state rules)
