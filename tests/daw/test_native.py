"""Live's own devices in the engine's version (zpkt.daw.native), held to what Live itself did in the lab."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.daw import lab, native, plan, trust
from zpkt.daw.model import MAIN_ID, Project
from zpkt.daw.render import NeedsLive, Render

RATE = 44100
DATA = Path(__file__).with_name("data") / "live_devices.npz"


def manual(value: object) -> str:
    return f'<Manual Value="{str(value).lower() if isinstance(value, bool) else value}" />'


def eq8(precision: int = 0, **band: object) -> ET.Element:
    """An EQ Eight as a set holds it, as far as the reader looks: one band on, the rest off."""
    first = {"IsOn": True, "Mode": 3, "Freq": 1000.0, "Gain": 6.0, "Q": 0.7071067095, **band}
    off = {**first, "IsOn": False}
    bands = "".join(
        f"<Bands.{i}>"
        + "".join(
            f"<{side}>"
            + "".join(f"<{k}>{manual(v)}</{k}>" for k, v in (first if i == 0 else off).items())
            + f"</{side}>"
            for side in ("ParameterA", "ParameterB")
        )
        + f"</Bands.{i}>"
        for i in range(8)
    )
    return ET.fromstring(
        f'<Eq8><On>{manual(True)}</On><Precision Value="{precision}" /><Mode Value="0" />{bands}'
        f"<GlobalGain>{manual(0)}</GlobalGain><Scale>{manual(1)}</Scale><AdaptiveQ>{manual(True)}</AdaptiveQ>"
        '<AdaptiveQFactor Value="1.12" /><AdaptiveQAffectsShelves Value="false" />'
        '<Live8ShelfScaleLegacyMode Value="false" /></Eq8>'
    )


def test_the_engine_s_devices_answer_an_impulse_as_live_s_did() -> None:
    """161 lab cases of EQ Eight, Utility and the all-dry Saturator (every band mode, shelf and steep-cut Qs,
    adaptive Q, scale, the three channel modes, width, balance, bass mono, the DC filter, chains): Live's impulse
    responses, and the engine's, sample by sample."""
    held = np.load(DATA)
    cases, live = json.loads(str(held["cases"])), held["responses"]
    assert len(cases) == len(live) > 150
    frames = live.shape[2]
    worst = 0.0
    for case, theirs in zip(cases, live, strict=True):
        for side, (same, other) in enumerate(((0, 1), (2, 3))):  # an impulse on the left, then on the right
            audio = np.zeros((2, frames), dtype=np.float32)
            audio[side, 0] = 1.0
            for settings in case["chain"]:
                audio = native.run(settings, audio, RATE)
            miss = max(float(np.abs(audio[0] - theirs[same]).max()), float(np.abs(audio[1] - theirs[other]).max()))
            assert miss < 1e-5, f"{case['name']}: {miss:g} from Live"
            worst = max(worst, miss)
    assert worst < 1e-5


def test_a_device_is_read_as_it_is_set_and_left_to_live_when_set_to_something_unmeasured() -> None:
    read = native.read(eq8())
    assert read is not None and read["adaptive"] and read["channels"] == 0 and read["bands_b"] == []
    assert read["bands"] == [{"mode": 3, "freq": 1000.0, "gain": 6.0, "q": 0.7071067095}]
    assert native.read(eq8(precision=1)) is None  # oversampling: Live's
    utility = "<StereoGain><Gain>{}</Gain><StereoWidth>{}</StereoWidth><DcFilter>{}</DcFilter></StereoGain>"
    plain = native.read(ET.fromstring(utility.format(manual(0.5), manual(1.5), manual(False))))
    assert plain is not None and plain["gain"] == 0.5 and plain["width"] == 1.5 and plain["balance"] == 0.0
    blocked = native.read(ET.fromstring(utility.format(manual(0.5), manual(1.5), manual(True))))
    assert blocked is not None and blocked["dc"] and not plain["dc"]
    legacy = utility.format(manual(1), manual(1), manual(False)).replace("</St", '<LegacyMode Value="true" /></St')
    assert native.read(ET.fromstring(legacy)) is None  # not measured: Live's
    assert native.read(ET.fromstring("<Compressor2 />")) is None
    saturator = "<Saturator><DryWet>{}</DryWet><PostDrive>{}</PostDrive><Type>{}</Type></Saturator>"
    dry = native.read(ET.fromstring(saturator.format(manual("0.0000000000009094947018"), manual(0), manual(1))))
    assert dry is not None  # a knob dragged to the bottom: all dry, and Live passes the input on untouched
    audio = np.random.default_rng(1).uniform(-1, 1, (2, 64)).astype(np.float32)
    assert np.array_equal(native.run(dry, audio, RATE), audio)
    assert native.read(ET.fromstring(saturator.format(manual(0.083), manual(0), manual(1)))) is None  # its curve
    assert native.read(ET.fromstring(saturator.format(manual(0), manual(-3), manual(1)))) is None  # not measured


def test_a_bell_at_six_db_keeps_its_q_and_a_louder_one_narrows() -> None:
    read = native.read(eq8())
    assert read is not None
    six = native.eq8_sections(read, read["bands"], RATE)
    assert np.allclose(six[0], native.cookbook(native.BELL, 1000.0, 6.0, 0.7071067095, RATE))
    read["bands"][0]["gain"] = 12.0
    twelve = native.eq8_sections(read, read["bands"], RATE)
    assert np.allclose(twelve[0], native.cookbook(native.BELL, 1000.0, 12.0, 0.7071067095 * 1.12**6, RATE))
    read["bands"][0]["gain"] = 0.0
    assert len(native.eq8_sections(read, read["bands"], RATE)) == 0  # no gain: nothing to do


def test_the_lab_s_probe_holds_an_impulse_a_side_and_reads_them_back() -> None:
    x = lab.probe(int(lab.beats(153.0, RATE) * 60.0 / 153.0 * RATE))
    assert x[0, lab.LEFT_AT] == lab.IMPULSE and x[1, lab.RIGHT_AT] == lab.IMPULSE and x[1, lab.LEFT_AT] == 0.0
    got = lab.responses(x, 8)
    assert got["LL"][0] == 1.0 and got["RR"][0] == 1.0 and not got["LR"].any() and not got["RL"].any()
    dev = lab.device(eq8(), {"Bands.0/ParameterA/Gain": -3.0, "Precision": 0})
    assert native.read(dev) is not None and not native.read(dev)["bands"]  # neutral first: the band is off again
    with pytest.raises(ValueError):
        lab.probe(1000)


def device(index: int, **more: Any) -> dict[str, Any]:
    return {"index": index, "kind": "live", "name": "desk EQ", "tag": "Eq8", "on": True, "automated": False,
            "xml": f"dev-{index}", "role": "audio", **more}  # fmt: skip


@pytest.fixture
def project(tmp_path: Path) -> Project:
    ones = tmp_path / "ones.wav"
    sf.write(ones, np.ones((RATE, 2), dtype=np.float32), RATE, subtype="FLOAT")
    clip = {"kind": "audio", "file": str(ones), "start": 0.0, "end": 1.0, "from_s": 0.0, "to_s": 0.0, "gain": 1.0,
            "pitch": 0, "fade_in": 0, "fade_out": 0, "plain": True, "edge_in": False, "edge_out": False}  # fmt: skip
    quiet = {"device": "Eq8", "channels": 0, "scale": 1.0, "gain_db": -6.0, "adaptive": True, "factor": 1.12,
             "shelves": False, "legacy": False, "bands": [], "bands_b": []}  # fmt: skip
    p = Project.new(tmp_path / "proj", "song", 120.0)
    p.data["tracks"] = [
        {"id": 1, "name": "a", "kind": "audio", "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True,
         "sends": [], "clips": [clip], "devices": [device(0, native=quiet)], "xml": "xml-1", "flags": []},
        {"id": MAIN_ID, "name": "Main", "kind": "main", "group": -1, "out": "none", "volume": 1.0, "pan": 0.0, "on": True,
         "sends": [], "clips": [], "devices": [], "xml": "xml-0", "flags": []},
    ]  # fmt: skip
    p.save()
    return p


def test_a_device_of_live_s_is_ours_once_it_is_trusted_and_is_worked_out_in_the_render(project: Project) -> None:
    eq = project.track("a")["devices"][0]
    assert trust.key(eq) == "Eq8 (native)"  # by what it is, not by what the track calls it
    try:
        plan.use_trust(set())  # never checked on this rig: Live's
        assert not plan.hosted(eq) and plan.stages(project.track("a"))[0]["by"] == "live"
        with pytest.raises(NeedsLive):
            Render(project, 0.0, 1.0, rate=RATE).run(["Main"])
        plan.use_trust({"Eq8 (native)"})
        assert plan.hosted(eq) and not plan.hosted({**eq, "automated": True})
        assert not plan.hosted({k: v for k, v in eq.items() if k != "native"})  # set to something unmeasured
        assert plan.coverage(project)["totals"]["live_stages"] == 0
        done = Render(project, 0.0, 1.0, rate=RATE).run(["Main"])
        assert done["counts"]["ours"] == 1 and done["counts"]["live"] == 0
        audio, _rate = sf.read(done["files"]["Main"], dtype="float32")
        assert np.allclose(audio[100], 10 ** (-6 / 20), atol=1e-6)
    finally:
        plan.use_trust(None)


def test_a_check_s_result_earns_trust_under_the_device_s_own_name(tmp_path: Path) -> None:
    file = tmp_path / "trust.json"
    row = {"device": "desk EQ", "kind": "native", "key": "Eq8 (native)", "track": "a", "index": 0, "start": 0.0,
           "end": 8.0, "verdict": "exact", "residual_db": -130.0}  # fmt: skip
    book = trust.update([row], file)
    assert book["Eq8 (native)"]["ours"] and "desk EQ (native)" not in book
    assert trust.trusted(file) == {"Eq8 (native)"}


def test_a_device_behind_an_instrument_of_live_s_hears_the_probe_where_the_track_is_silent(project: Project) -> None:
    """A check feeds each device the signal that really reaches it. Where a track that makes its own sound has
    none in the range, an audio device on it hears another signal of the song, and Live's instrument is left out
    (Live quits on a set that puts an instrument behind audio)."""
    quiet = project.track("a")["devices"][0]["native"]
    synth = device(0, name="Operator", tag="Operator", role="instrument")
    notes = {"kind": "midi", "start": 8.0, "end": 12.0, "notes": [[60, 0.0, 1.0, 100]]}
    project.data["tracks"].insert(
        1,
        {"id": 2, "name": "m", "kind": "midi", "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True,
         "sends": [], "clips": [notes], "devices": [synth, device(1, native=quiet)], "xml": "xml-2", "flags": []},
    )  # fmt: skip
    track = project.track("m")
    assert plan.source(track) == "live" and [s["by"] for s in plan.stages(track)] == ["live", "ours"]
    silent = Render(project, 0.0, 1.0, rate=RATE)
    probe = silent.pre(project.track("a"))
    jobs = silent.plugin_check(track, 1, probe)
    live = silent.jobs[jobs["live"]]
    assert live["input"] == probe and not live["source"] and live["devices"] == [1]
    assert silent.jobs[jobs["ours"]]["deps"] == [probe]
    track["clips"] = []  # a track with an instrument and no notes at all: the same, the instrument stays out
    assert plan.source(track) == "none"
    bare = Render(project, 0.0, 1.0, rate=RATE)
    jobs = bare.plugin_check(track, 1, probe)
    assert bare.jobs[jobs["live"]]["input"] == probe and bare.jobs[jobs["live"]]["devices"] == [1]
    track["clips"] = [notes]
    playing = Render(project, 8.0, 12.0, rate=RATE)
    jobs = playing.plugin_check(track, 1, playing.pre(project.track("a")))
    fed = playing.jobs[playing.jobs[jobs["live"]]["input"]]
    assert fed["kind"] == "live" and fed["source"] and fed["devices"] == [0]  # Live plays the notes itself


def test_a_native_device_in_front_of_a_stage_of_live_s_goes_to_live_with_it(project: Project) -> None:
    """Live has that track anyway: it plays the track's own clips through its own EQ and compressor, which are the
    song's own bits (HW002's kick and its bus then come out identical), and no file of ours is written for it."""
    track = project.track("a")
    track["devices"].append(device(1, name="Compressor", tag="Compressor2"))
    try:
        plan.use_trust({"Eq8 (native)"})
        assert [s["by"] for s in plan.stages(track)] == ["ours", "live"]
        render = Render(project, 0.0, 1.0, rate=RATE)
        job = render.jobs[render.pre(track)]
        assert job["kind"] == "live" and job["devices"] == [0, 1]
        assert render.jobs[job["input"]]["kind"] == "clips"  # which Live plays itself: they are the set's own
        checking = Render(project, 0.0, 1.0, rate=RATE, merge=False)  # a check keeps ours apart: that is the test
        assert checking.jobs[checking.jobs[checking.pre(track)]["input"]]["kind"] == "ours"
    finally:
        plan.use_trust(None)


def test_the_engine_s_compressor_answers_the_probe_as_live_s_did() -> None:
    """21 lab cases of Live's Compressor (peak and RMS, knee, ratio, slow and fast times, lookahead, makeup, gain,
    dry/wet, the sidechain's high-pass, two in a row, the settings of the HW songs): three stretches of Live's
    answer to the lab's probe (in the noise, around the step's start, at the ramp's end), sample by sample."""
    held = np.load(DATA.with_name("live_compressor.npz"))
    cases, live = json.loads(str(held["cases"])), held["live"]
    assert len(cases) == len(live) > 20
    probe = lab.probe(lab.RAMP_AT + lab.RAMP_FRAMES + RATE // 2)
    for case, theirs in zip(cases, live, strict=True):
        audio = probe
        for settings in case["chain"]:
            audio = native.run(settings, audio, RATE)
        ours = np.concatenate([audio[:, a : a + n] for a, n in held["windows"]], axis=1)
        miss = float(np.abs(ours - theirs).max())
        assert miss < 2e-6, f"{case['name']}: {miss:g} from Live"


def test_a_compressor_is_left_to_live_when_set_to_something_unmeasured() -> None:
    def compressor(**more: object) -> ET.Element:
        values = {"Threshold": 0.25, "Ratio": 4, "Model": 1, "LogEnvelope": True, "LookAhead": 0, **more}
        inner = "".join(f"<{k}>{manual(v)}</{k}>" for k, v in values.items())
        return ET.fromstring(
            f"<Compressor2>{inner}<SideChain><OnOff>{manual(more.get('keyed', False))}</OnOff></SideChain></Compressor2>"
        )

    read = native.read(compressor())
    assert read is not None and read["threshold"] == 0.25 and not read["peak"] and read["key_cut"] is None
    assert native.read(compressor(Model=0, SideChainEq_On=True, SideChainEq_Mode=5)) is not None
    for left in ({"Model": 2}, {"LogEnvelope": False}, {"AutoReleaseControlOnOff": True}):
        assert native.read(compressor(**left)) is None  # expand, the linear envelope, auto release
    assert native.read(compressor(SideChainEq_On=True, SideChainEq_Mode=3)) is None  # only the high-pass is measured


def test_a_keyed_compressor_listens_to_the_other_track_and_to_nothing_without_one() -> None:
    dev = ET.fromstring(
        f"<Compressor2><Threshold>{manual(0.1)}</Threshold><Ratio>{manual(4)}</Ratio><Model>{manual(0)}</Model>"
        f"<LogEnvelope>{manual(True)}</LogEnvelope><Attack>{manual(1)}</Attack><Release>{manual(30)}</Release>"
        f'<SideChain><OnOff>{manual(True)}</OnOff><RoutedInput><Routable><Target Value="AudioIn/Track.7/PostFxOut" /></Routable><Volume>{manual(1)}</Volume></RoutedInput>'
        f"<DryWet>{manual(1)}</DryWet></SideChain></Compressor2>"
    )
    settings = native.read(dev)
    assert settings is not None and settings["keyed"]
    for path in ("SideChain/DryWet/Manual", "SideChain/RoutedInput/Volume/Manual"):
        other = ET.fromstring(ET.tostring(dev))
        other.find(path).set("Value", "0.5")  # type: ignore[union-attr]
        assert native.read(other) is None  # the key mixed with the input, or turned down: not measured
    quiet = np.full((2, 4410), 0.01, dtype=np.float32)  # far under the threshold: on its own it is left alone
    key = np.zeros((2, 4410), dtype=np.float32)
    key[:, 2205:] = 1.0  # the other track comes in half way
    assert np.array_equal(native.run(settings, quiet, RATE), quiet)  # nothing routed in: Live passes the sound on
    out = native.run(settings, quiet, RATE, key)
    assert np.array_equal(out[:, :2205], quiet[:, :2205])
    # the key is 20 dB over the threshold after its gain: 15 dB down at 4:1 (and a knee that is past)
    assert abs(20 * np.log10(out[0, -1] / 0.01) + 15.0) < 0.05
    # with its high-pass on, the filter is on the key: its highs still turn the sound down, its lows no longer do
    cut = {**settings, "key_cut": [2000.0, 0.7071]}
    time = np.arange(4410) / RATE
    highs, lows = (np.tile(np.sin(2 * np.pi * hz * time), (2, 1)).astype(np.float32) for hz in (10000.0, 40.0))
    assert abs(native.run(cut, quiet, RATE, highs)[0, -1]) < 0.005
    assert np.array_equal(native.run(cut, quiet, RATE, lows), quiet)
    loud = np.tile(np.sin(2 * np.pi * 10000.0 * time), (2, 1)).astype(np.float32)
    assert np.array_equal(native.run(cut, loud, RATE), loud)  # nothing routed in: it never listens to itself


def test_a_device_whose_switches_are_automated_is_followed_jump_by_jump() -> None:
    dev = ET.fromstring(f"<StereoGain><Mute>{manual(False)}</Mute><Gain>{manual(0.5)}</Gain></StereoGain>")
    mute = {"path": "Mute", "events": [[-63072000.0, False], [2.0, True], [3.0, True], [4.0, False]], "step": True}
    steps = native.steps(dev, [mute])
    assert steps is not None and [s[0] for s in steps] == [
        -63072000.0,
        2.0,
        4.0,
    ]  # the point that changes nothing is gone
    assert [s[1]["mute"] for s in steps] == [False, True, False]
    still = {"path": "Gain", "events": [[-63072000.0, 0.25], [8.0, 0.25]], "step": True}
    (only,) = native.steps(dev, [still]) or []
    assert only[1]["gain"] == 0.25  # an envelope that never moves: the device, set to the envelope's value
    assert native.steps(dev, [{**still, "step": False}]) is None  # a glide is not followed
    assert native.steps(dev, [{**mute, "path": None}]) is None  # nor a parameter that cannot be told from another
    audio = np.ones((2, RATE * 3), dtype=np.float32)  # at 120 BPM a beat is half a second
    device = {"native": steps[0][1], "steps": steps}
    out = native.run_device(device, audio, RATE, 120.0, 0.0)
    assert np.all(out[:, :RATE] == 0.5) and np.all(out[:, RATE : 2 * RATE] == 0.0) and np.all(out[:, 2 * RATE :] == 0.5)
    late = native.run_device(device, audio, RATE, 120.0, 3.0)  # a render that starts at beat 3: muted, then on at 4
    assert np.all(late[:, : RATE // 2] == 0.0) and np.all(late[:, RATE // 2 :] == 0.5)
