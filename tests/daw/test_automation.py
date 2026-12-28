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


PARAMS = Path(__file__).parent / "data" / "live_params.npz"


@pytest.mark.parametrize(
    "name",
    [
        "v2_glide_44100", "v2_jump_44100", "v2_fast_44100", "v3_glide_44100", "lat_glide_44100_late",
        "v2_glide_48000",
    ],
)  # fmt: skip
def test_a_plug_in_is_told_its_parameter_as_live_tells_it(name: str) -> None:
    """Six cases Live exported (28 December 2026, Live 12.4): a constant signal through ValhallaSupermassive (VST2
    and VST3), whose dry level is the cosine of its Mix parameter at once, with an envelope on Mix: glides, jumps, a
    glide of 19 ms, one behind a plug-in that delays the sound by 62 samples, one at 48 kHz. The fixture holds
    every sample at which the level changed and the Mix it then stood for."""
    from zpkt.daw import host

    live = np.load(PARAMS)
    case = json.loads(str(live["cases"]))[name]
    events = [[BEFORE, case["points"][0][1]], *case["points"]]
    steps = host.param_steps(events, 3 * case["rate"], case["rate"], TEMPO, 0.0, case["lag"])
    assert steps[0][0] == 0 and abs(steps[0][1] - case["first"]) < 1e-6
    assert [frame for frame, _value in steps[1:]] == list(live[f"{name}_frames"])
    np.testing.assert_allclose([value for _frame, value in steps[1:]], live[f"{name}_values"], atol=1e-6)


def test_a_plug_ins_envelopes_become_what_its_host_is_told() -> None:
    from zpkt.daw import host, vst2, vst3

    moves = [
        {"param": 3, "events": [[BEFORE, 0.2], [1.0, 0.2], [1.0, 0.8]]},
        {"param": 7, "events": [[BEFORE, 0.5], [0.5, 0.5], [2.0, 1.0]]},
    ]
    told = host.param_changes(moves, RATE, RATE, 120.0, 0.0)
    assert told[:2] == [(0, 3, 0.2), (0, 7, 0.5)] and told == sorted(told, key=lambda change: change[0])
    jump = next(frame for frame, param, value in told if param == 3 and value == 0.8)
    assert jump == 22050 // 512 * 512  # from the start of the block the jump lies in
    assert vst2.blocks(1300, 512) == [(0, 512), (512, 512), (1024, 276)]
    assert vst2.blocks(1300, 512, 450) == [(0, 450), (450, 512), (962, 338)]  # behind 62 samples of delay
    # What a VST3 processor reads the block's changes from: a queue a parameter, a point a value.
    changes = vst3.Changes()
    changes.load({48: [(0, 0.25)], 51: [(0, 0.5), (100, 0.75)]})
    assert vst3._method(changes.ptr, 3, vst3.c_int32)() == 2
    queue = vst3._method(changes.ptr, 4, vst3.c_void_p, vst3.c_int32)(1)
    assert vst3._method(queue, 3, vst3.c_uint32)() == 51 and vst3._method(queue, 4, vst3.c_int32)() == 2
    offset, value = vst3.c_int32(), vst3.c_double()
    point = vst3._method(queue, 5, vst3.c_int32, vst3.c_int32, vst3.POINTER(vst3.c_int32), vst3.POINTER(vst3.c_double))
    assert point(1, offset, value) == vst3.OK and (offset.value, value.value) == (100, 0.75)
    changes.load({})
    assert vst3._method(changes.ptr, 3, vst3.c_int32)() == 0


def plug_in(name: str, kind: str = "vst2") -> tuple[ET.Element, dict[str, list[list[Any]]]]:
    """A plug-in device as a set holds it, with envelopes on its switch (target 1), a parameter that is 0 to 1
    (number 0, target 2), one on a scale of its own (number 3, target 3) and number 43 (target 4)."""

    def parameter(number: int, target: int, low: float, high: float) -> str:
        return (
            f'<PluginFloatParameter Id="{number}"><ParameterName Value="p" /><ParameterId Value="{number}" />'
            f'<ParameterValue>{manual(0.5)}<AutomationTarget Id="{target}" /></ParameterValue>'
            f'<LastUserRange><First Value="{low}" /><Last Value="{high}" /></LastUserRange></PluginFloatParameter>'
        )

    info = (
        f'<VstPluginInfo><PlugName Value="{name}" /><Path Value="/plug.vst" /></VstPluginInfo>'
        if kind == "vst2"
        else f'<Vst3PluginInfo><Name Value="{name}" /></Vst3PluginInfo>'
    )
    dev = ET.fromstring(
        f'<PluginDevice><On>{manual(True)}<AutomationTarget Id="1" /></On><PluginDesc>{info}</PluginDesc>'
        f"<ParameterList>{parameter(0, 2, 0, 1)}{parameter(3, 3, 0.2, 5)}{parameter(43, 4, 0, 1)}</ParameterList>"
        "</PluginDevice>"
    )
    glide = [[BEFORE, 0.5, "FloatEvent"], [1.0, 0.5, "FloatEvent"], [3.0, 0.9, "FloatEvent"]]
    return dev, {"1": [[BEFORE, True, "BoolEvent"], [2.0, False, "BoolEvent"]], "2": glide, "3": glide, "4": glide}


def test_a_plug_ins_parameter_envelopes_are_followed_where_they_were_measured() -> None:
    from zpkt.daw import host

    dev, drawn = plug_in("ValhallaSupermassive")
    moves = importer._moves(dev, {"2": drawn["2"]})
    assert moves[0]["param"] == 0 and moves[0]["range"] == [0.0, 1.0] and moves[0]["path"] is None
    base = {"kind": "vst2", "name": "ValhallaSupermassive", "print": "p", "automated": True, "on": True}
    out = dict(base)
    importer._followed(out, dev, moves, False)
    assert (
        out["followed"] and out["moves"] == moves and plan.hosted({**out, "path": "/plug.vst", "tag": "PluginDevice"})
    )
    both = dict(base)  # its own switch as well: the plug-in would have to stop and be told its values meanwhile
    importer._followed(both, dev, importer._moves(dev, {"1": drawn["1"], "2": drawn["2"]}), False)
    assert "followed" not in both
    scaled = importer._moves(dev, {"3": drawn["3"]})  # 0.2 to 5: a VST2 has no way to say what that is from 0 to 1
    assert scaled[0]["range"] == [0.2, 5.0] and not host.follows(base, scaled)
    assert host.follows({**base, "kind": "vst3", "name": "kHs Transient Shaper"}, scaled)
    # FlexVerb's Dry:Wet arrives when its main run loop turns: Live's own exports differ there.
    late = importer._moves(dev, {"4": drawn["4"]})
    assert not host.follows({**base, "name": "SSL Native FlexVerb"}, late)
    assert host.follows({**base, "name": "SSL Native FlexVerb"}, moves)
    assert not host.follows({**base, "name": "A plug-in nobody measured"}, moves)
