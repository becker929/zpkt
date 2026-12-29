"""zpkt.daw: automation as Live plays it: a device's own switch, its other switches, gliding numbers, the mixer."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from scipy import signal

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


@pytest.mark.parametrize("hz", [41.7, 331.0])
@pytest.mark.parametrize(
    "words", ["hp=150", "lp=200", "bell=60,-9", "hs=300,6", "bell=300,12,4", "gain=-6dB notch=300"]
)
def test_an_eq_for_some_beats_comes_and_goes_without_a_click(tmp_path: Path, hz: float, words: str) -> None:
    from tests.daw.chat_song import a_song
    from zpkt.daw import edits

    song = a_song(tmp_path)
    tone = 0.5 * np.sin(2 * np.pi * hz * np.arange(4 * RATE) / RATE)
    audio = np.stack([tone, tone]).astype(np.float32)

    def through(line: str) -> np.ndarray:
        device = edits.apply(song, [f"Pad/+device eq {line}"]).track("Pad")["devices"][0]
        return np.asarray(native.run_device(device, audio, RATE, song.tempo, 0.0, None, song.blob(device["xml"])))

    some, always = through(f"{words} beats=4-12"), through(words)
    fade = round(0.02 * RATE)
    assert np.array_equal(some[:, : RATE - fade], audio[:, : RATE - fade])
    assert np.array_equal(some[:, 3 * RATE :], audio[:, 3 * RATE :])
    inside = slice(RATE + RATE // 2, 3 * RATE - fade)
    np.testing.assert_allclose(some[:, inside], always[:, inside], atol=1e-4)
    click = signal.sosfilt(signal.butter(6, 1500, "hp", fs=RATE, output="sos"), some[0].astype(np.float64))
    assert np.abs(click[RATE // 2 :]).max() < 0.5 * 10 ** (-65 / 20)  # Live's own switch, 44 samples, is at -20 dB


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


GLIDES = Path(__file__).parent / "data" / "live_glides.npz"


def compressor(spec: dict[str, Any]) -> ET.Element:
    values = {
        "On": True, "Threshold": 1.0, "Ratio": 4.0, "Attack": 0.01, "Release": 1.0, "Knee": 0.0, "Model": 1,
        "LogEnvelope": True, "Gain": 0.0, "GainCompensation": False, "DryWet": 1.0, "LookAhead": 0,
        **spec.get("set", {}),
    }  # fmt: skip
    return ET.fromstring(
        "<Compressor2>" + "".join(f"<{k}>{manual(v)}</{k}>" for k, v in values.items()) + "</Compressor2>"
    )


@pytest.mark.parametrize(
    ("name", "close"),
    [
        ("compressor_gain", 0.03), ("compressor_threshold", 0.003), ("compressor_threshold_makeup", 0.005),
        ("compressor_ratio", 0.003), ("compressor_gain_48k", 0.03), ("compressor_threshold_48k", 0.003),
        ("send", 0.02), ("send_from_nothing", 0.004), ("send_and_fader", 0.006), ("send_48k", 0.02),
    ],
)  # fmt: skip
def test_a_send_and_the_compressors_numbers_glide_as_live_plays_them(name: str, close: float) -> None:
    """Ten cases Live exported (28 December 2026, Live 12.4): a constant signal through a Compressor with an
    envelope on its output gain, threshold or ratio, or sent to a return through a send with an envelope (in one
    case the fader moves too). The fixture holds the gain Live gave the left side, around every point of the
    envelope and every 331st sample between. (The gain goes up to 4, and a fast glide's last 2 ms are the fader's.)"""
    live = np.load(GLIDES)
    spec = json.loads(str(live["cases"]))[name]
    rate, frames, gain = spec["rate"], live[f"{name}_frames"], live[f"{name}_gain"]
    audio = np.tile(np.array([[0.5], [-0.25]], dtype=np.float32), (1, 3 * rate))
    if "mixer" in spec:
        drawn = {k: move(k, points)["events"] for k, points in spec["mixer"].items()}
        ours = audio.astype(np.float64)
        if "Volume" in drawn:
            ours = ours * native.mixer_gains({"volume": drawn.pop("Volume")}, 1.0, 0.0, 3 * rate, rate, TEMPO, 0.0)
        (events,) = drawn.values()
        ours = ours * native.send_gains(events, 3 * rate, rate, TEMPO, 0.0)
    else:
        dev = compressor(spec)
        moves = [move(path, points) for path, points in spec["auto"].items()]
        assert native.follows(dev, moves, TEMPO)
        ours = native.run_moving(dev, moves, audio, rate, TEMPO, 0.0)
    np.testing.assert_allclose(ours[0, frames] / 0.5, gain, atol=close)


def test_the_send_and_its_way_are_one_curve() -> None:
    ways = np.linspace(0.0, 1.0, 400)
    np.testing.assert_allclose(native.send_way(native.send_gain(ways))[1:], ways[1:], atol=1e-9)
    assert native.send_gain(0.0) == 0.0 and abs(float(native.send_gain(1.0)) - 1.0) < 1e-12
    assert float(native.send_way(0.0003162277571)) == 0.0  # what the set holds for a send that is off


def test_the_compressor_is_followed_where_its_envelope_is_one_that_was_measured() -> None:
    glide = [[0.0, 0.0], [1.0, 0.0], [3.0, 12.0], [4.0, 3.0], [5.0, 3.0], [5.0, -6.0], [7.0, -6.0]]
    assert native.eases(move("Gain", glide)["events"], TEMPO)  # level, glide, glide, level, jump, level
    saw = [[0.0, 0.0], [4.0, 0.0], [4.0, 6.0], [8.0, 0.0]]
    assert not native.eases(move("Gain", saw)["events"], TEMPO)  # a glide that begins at a jump
    close = [[0.0, 0.0], [4.0, 6.0], [4.01, 0.0], [8.0, 0.0]]
    assert not native.eases(move("Gain", close)["events"], TEMPO)  # two points 4 ms apart
    dev = compressor({})
    assert native.follows(dev, [move("Gain", glide), move("Threshold", [[0.0, 0.5], [4.0, 0.1]])], TEMPO)
    assert not native.follows(dev, [move("Gain", saw)], TEMPO)
    assert not native.follows(dev, [move("DryWet", [[0.0, 1.0], [4.0, 0.5]])], TEMPO)  # not measured
    assert not native.follows(dev, [move("Attack", [[0.0, 1.0], [4.0, 5.0]])], TEMPO)
    ahead = compressor({"set": {"LookAhead": 1, "GainCompensation": True}})
    assert native.follows(ahead, [move("Gain", glide)], TEMPO)
    assert not native.follows(ahead, [move("Threshold", [[0.0, 0.5], [4.0, 0.1]])], TEMPO)


def test_a_gliding_output_gain_is_read_as_far_ahead_as_the_compressor_looks() -> None:
    audio = np.tile(np.array([[0.5], [-0.25]], dtype=np.float32), (1, RATE))
    moves = [move("Gain", [[0.0, 0.0], [0.5, 0.0], [1.5, 12.0]])]
    plain = native.run_moving(compressor({}), moves, audio, RATE, TEMPO, 0.0)
    ahead = native.run_moving(compressor({"set": {"LookAhead": 1}}), moves, audio, RATE, TEMPO, 0.0)
    np.testing.assert_allclose(ahead[:, : RATE - 44], plain[:, 44:], rtol=1e-6)  # 1 ms: 44 samples


def mixer_track(kind: str, envelope_on: str) -> ET.Element:
    """A track of a set with an envelope on one part of its mixer (a path under its Mixer)."""
    events = (
        '<FloatEvent Time="-63072000" Value="1" /><FloatEvent Time="4" Value="1" /><FloatEvent Time="8" Value="0.1" />'
    )
    sends = "".join(
        f'<TrackSendHolder Id="{i}"><Send>{manual(0.5)}<AutomationTarget Id="{20 + i}" /></Send></TrackSendHolder>'
        for i in range(2)
    )
    track = ET.fromstring(
        f'<{kind} Id="7"><Name><EffectiveName Value="t" /></Name><TrackGroupId Value="-1" />'
        '<AutomationEnvelopes><Envelopes><AutomationEnvelope><EnvelopeTarget><PointeeId Value="0" /></EnvelopeTarget>'
        f"<Automation><Events>{events}</Events></Automation></AutomationEnvelope></Envelopes></AutomationEnvelopes>"
        '<DeviceChain><AudioOutputRouting><Target Value="AudioOut/Main" /></AudioOutputRouting>'
        f'<Mixer><Volume>{manual(1.0)}<AutomationTarget Id="10" /></Volume><Pan>{manual(0.0)}'
        f'<AutomationTarget Id="11" /></Pan><Speaker>{manual(True)}<AutomationTarget Id="12" /></Speaker>'
        f"<Sends>{sends}</Sends></Mixer><DeviceChain><Devices /></DeviceChain></DeviceChain></{kind}>"
    )
    target = track.find(f"DeviceChain/Mixer/{envelope_on}/AutomationTarget")
    pointee = track.find("AutomationEnvelopes/Envelopes/AutomationEnvelope/EnvelopeTarget/PointeeId")
    assert target is not None and pointee is not None
    pointee.set("Value", target.attrib["Id"])
    return track


def test_an_envelope_on_a_send_is_the_engines_unless_the_return_is_pre(tmp_path: Path) -> None:
    project = Project.new(tmp_path / "proj", "lab", 120.0)
    second = "Sends/TrackSendHolder[@Id='1']/Send"
    track = importer._track(project, mixer_track("AudioTrack", second), "audio", [False, False])
    assert track["flags"] == [] and "moves" not in track
    assert track["send_moves"] == {"1": [[BEFORE, 1.0], [4.0, 1.0], [8.0, 0.1]]}
    before = importer._track(project, mixer_track("AudioTrack", second), "audio", [False, True])
    assert before["flags"] == ["mixer automation"] and "send_moves" not in before  # sent before the fader: Live's
    ret = importer._track(project, mixer_track("ReturnTrack", second), "return", [False, False])
    assert ret["flags"] == ["mixer automation"]  # a return that sends on
    fader = importer._track(project, mixer_track("AudioTrack", "Volume"), "audio", [False, False])
    assert fader["flags"] == [] and list(fader["moves"]) == ["volume"] and "send_moves" not in fader


def test_a_send_with_an_envelope_reaches_its_return_as_drawn(tmp_path: Path) -> None:
    import soundfile as sf

    file = tmp_path / "level.wav"
    sf.write(file, np.full(2 * RATE, 0.5, dtype=np.float32), RATE, subtype="FLOAT")
    clip = {
        "kind": "audio", "file": str(file), "start": 0.0, "end": 4.0, "from_s": 0.0, "to_s": 2.0, "gain": 1.0,
        "pitch": 0, "plain": True, "fade_in": 0.0, "fade_out": 0.0, "edge_in": True, "edge_out": True,
    }  # fmt: skip
    common = {"group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True, "devices": [], "xml": "x", "flags": []}
    project = Project.new(tmp_path / "proj", "lab", 120.0)
    project.data["tracks"] = [
        {**common, "id": 1, "name": "t", "kind": "audio", "sends": [0.0], "clips": [clip],
         "send_moves": {"0": [[BEFORE, 1.0], [1.0, 1.0], [3.0, 0.1]]}},
        {**common, "id": 2, "name": "A", "kind": "return", "sends": [], "clips": [], "pre": False},
    ]  # fmt: skip
    render = Render(project, 0.0, 4.0, rate=RATE)
    fp = render.post(project.track("A"))
    assert fp is not None and render.jobs[fp]["kind"] == "send"  # though the send itself stands at nothing
    render._light(render.jobs[render.jobs[fp]["deps"][0]])
    render._light(render.jobs[fp])
    heard = render.load(fp)[0]
    assert abs(heard[RATE // 4] - 0.5) < 1e-6  # all the way up: 0 dB
    assert abs(20 * np.log10(heard[RATE] / 0.5) + 10.0) < 0.01  # half-way down to -20 dB: a send moves in dB
    assert abs(heard[RATE * 3 // 2 + 2000] - 0.05) < 1e-5


def settable(tag: str, values: dict[str, Any]) -> bytes:
    """A device of Live's as a set has it: every setting with its automation target, a number with its modulation
    target too."""
    inner = "".join(
        f'<{k}>{manual(v)}<AutomationTarget Id="{i}" />'
        + ("" if isinstance(v, bool | int) else f'<ModulationTarget Id="{100 + i}" />')
        + f"</{k}>"
        for i, (k, v) in enumerate(values.items())
    )
    return f"<{tag}>{inner}</{tag}>".encode()


def drawing_project(tmp_path: Path) -> Project:
    import soundfile as sf

    file = tmp_path / "level.wav"
    sf.write(file, np.full(2 * RATE, 0.5, dtype=np.float32), RATE, subtype="FLOAT")
    clip = {
        "kind": "audio", "file": str(file), "start": 0.0, "end": 4.0, "from_s": 0.0, "to_s": 2.0, "gain": 1.0,
        "pitch": 0, "plain": True, "fade_in": 0.0, "fade_out": 0.0, "edge_in": True, "edge_out": True,
    }  # fmt: skip
    project = Project.new(tmp_path / "proj", "lab", 120.0)
    utility_xml = settable("StereoGain", {"On": True, "Gain": 1.0, "StereoWidth": 1.0, "Mute": False})
    squeeze = {
        "On": True, "Threshold": 0.5, "Ratio": 4.0, "Attack": 1.0, "Release": 30.0, "Knee": 6.0, "Model": 1,
        "LogEnvelope": True, "Gain": 0.0, "GainCompensation": False, "DryWet": 1.0, "LookAhead": 0,
    }  # fmt: skip
    compressor_xml = settable("Compressor2", squeeze)
    devices = []
    for index, (name, xml) in enumerate((("Utility", utility_xml), ("Comp 1.5", compressor_xml))):
        dev = ET.fromstring(xml)
        devices.append(
            {
                "index": index,
                "kind": "live",
                "tag": dev.tag,
                "name": name,
                "on": True,
                "automated": False,
                "xml": project.put(xml),
                "print": f"p{index}",
                "native": native.read(dev),
                "role": "audio",
            }
        )
    devices.append(
        {
            "index": 2,
            "kind": "vst2",
            "tag": "PluginDevice",
            "name": "ValhallaSupermassive",
            "on": True,
            "automated": False,
            "xml": project.put(b"<PluginDevice />"),
            "print": "p2",
            "role": "audio",
        }
    )
    common = {"group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True, "xml": "x", "flags": []}
    project.data["tracks"] = [
        {**common, "id": 1, "name": "t", "kind": "audio", "sends": [0.0], "clips": [clip], "devices": devices},
        {**common, "id": 2, "name": "A", "kind": "return", "sends": [], "clips": [], "devices": [], "pre": False},
    ]
    return project


def test_an_envelope_is_drawn_with_a_line_as_the_importer_would_read_it(tmp_path: Path) -> None:
    from zpkt.daw import edits
    from zpkt.daw.model import ProjectError

    project = drawing_project(tmp_path)
    project.save()
    lines = [
        "t.volume@ 4:0dB 8:-12dB",
        "t.send1@ 0:-inf 8:0dB",
        "t.on@ 0:on 6:off",
        "t/Utility.Gain@ 0:0dB 8:-6dB",
        "t/Comp 1.5.Threshold@ 8:-12dB 16:-30dB",
        "t/1.Gain@ 0:0dB 4:6dB 4:0dB",
        "t/ValhallaSupermassive.param0@ 0:0 16:1",
    ]
    assert [label for label, _lines in edits.variants([], ["; ".join(lines)])] == ["; ".join(lines)]
    edits.keep(project, lines)
    again = Project.load(project.dir)
    track = again.track("t")
    assert track["moves"]["volume"] == [[BEFORE, 1.0], [4.0, 1.0], [8.0, pytest.approx(0.251189, abs=1e-6)]]
    assert track["moves"]["on"] == [[BEFORE, True], [0.0, True], [6.0, False]] and track["on"] is True
    assert track["send_moves"] == {"0": [[BEFORE, 0.0], [0.0, 0.0], [8.0, 1.0]]}
    assert track["drawn"] == ["volume", "send1", "on"] and again.data["edits"] == lines
    utility, comp, plug = track["devices"]
    assert utility["followed"] and utility["automated"] and utility["print"] != "p0"
    assert utility["moves"] == [
        {"path": "Gain", "events": [[BEFORE, 1.0], [0.0, 1.0], [8.0, pytest.approx(0.501187, abs=1e-6)]], "step": False}
    ]
    assert comp["followed"] and [m["path"] for m in comp["moves"]] == ["Threshold", "Gain"]
    assert comp["moves"][1]["events"][-2:] == [[4.0, 6.0], [4.0, 0.0]]  # the set keeps this one in dB
    assert plug["followed"] and plug["moves"][0]["param"] == 0 and plug["moves"][0]["range"] == [0.0, 1.0]
    assert plan.hosted({**utility, "substitute": True}) and plan.hosted({**comp, "substitute": True})
    with pytest.raises(ProjectError):  # a plug-in's switch and its parameters together: not as Live plays them
        edits.change(again, "t/ValhallaSupermassive.on@ 0:off 8:on")
    edits.keep(again, ["t.volume@", "t/Utility.Gain@", "t/2.param0@", "t/2.on@ 0:off 8:on"])  # no points: gone
    assert "volume" not in again.track("t")["moves"] and again.track("t")["drawn"] == ["send1", "on"]
    assert not again.track("t")["devices"][0]["automated"] and "moves" not in again.track("t")["devices"][0]
    plug = again.track("t")["devices"][2]
    assert plug["followed"] and plug["switch"] == [[BEFORE, False], [0.0, False], [8.0, True]] and "moves" not in plug


@pytest.mark.parametrize(
    "line",
    [
        "t/Comp 1.5.Attack@ 0:1 4:10",  # a number the renderer has no rule for
        "t/Comp 1.5.Gain@ 0:0 4:0 4:6 8:0",  # a glide that begins at a jump: not as Live plays it
        "t/ValhallaSupermassive.param40@ 0:0 4:1",  # not a parameter that was measured
        "t/Utility.Colour@ 0:0 4:1",  # no such setting
        "t.volume@ 0:+12dB",  # above the fader's top
        "t.volume@ 8:0dB 4:-6dB",  # back in time
        "t.send2@ 0:0dB",  # no such return
        "A.send1@ 0:0dB",  # a return's own send
        "nobody.volume@ 0:0dB",
    ],
)
def test_an_envelope_the_engine_cannot_play_is_refused(tmp_path: Path, line: str) -> None:
    from zpkt.daw import edits
    from zpkt.daw.model import ProjectError

    with pytest.raises(ProjectError):
        edits.change(drawing_project(tmp_path), line)


def test_a_drawn_envelope_is_heard(tmp_path: Path) -> None:
    from zpkt.daw import edits

    project = drawing_project(tmp_path)
    project.track("t")["devices"] = []
    variant = edits.apply(project, ["t.volume@ 1:0dB 3:-14dB", "t.send1@ 1:0dB 3:-20dB"])
    assert "moves" not in project.track("t")  # the project itself is as it was
    render = Render(variant, 0.0, 4.0, rate=RATE)
    fader, send = render.post(variant.track("t")), render.post(variant.track("A"))
    assert fader is not None and send is not None
    assert render.jobs[fader]["kind"] == "fader" and render.jobs[send]["kind"] == "send"
    for fp in (render.jobs[fader]["deps"][0], fader, send):
        render._light(render.jobs[fp])
    assert abs(20 * np.log10(render.load(fader)[0][RATE] / 0.5) + 7.0) < 0.02  # half-way down
    assert abs(20 * np.log10(render.load(send)[0][RATE] / 0.5) + 17.0) < 0.02  # after the fader: both


def test_a_clip_with_a_moving_envelope_makes_its_track_lives() -> None:
    from zpkt.daw.render import MIXER_FLAGS

    def clip(*values: float) -> ET.Element:
        events = "".join(f'<FloatEvent Time="{i}" Value="{v}" />' for i, v in enumerate(values))
        return ET.fromstring(
            "<MidiClip><Envelopes><Envelopes><ClipEnvelope><EnvelopeTarget><PointeeId Value='5' /></EnvelopeTarget>"
            f"<Automation><Events>{events}</Events></Automation></ClipEnvelope></Envelopes></Envelopes></MidiClip>"
        )

    assert importer.clip_moves(clip(0.0, 8191.0, 0.0))  # a pitch bend, say
    assert not importer.clip_moves(clip(0.5, 0.5)) and not importer.clip_moves(ET.fromstring("<AudioClip />"))
    track = {"flags": ["clip envelopes"]}
    assert plan.whole(track) == ["clip envelopes"] and "clip envelopes" in MIXER_FLAGS  # one stem of Live's
