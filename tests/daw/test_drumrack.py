"""The renderer's own Drum Rack (zpkt.daw.drumrack): what it reads from a set and what its sample player does."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest

from zpkt.daw import drumrack, plan

sf = pytest.importorskip("soundfile")

RATE = 44100


def _simpler(file: Path, **over: str) -> str:
    s = {"mode": "1", "volume": "-12", "velocity": "0.45", "transpose": "0", "fade": "0", "snap": "false", **over}
    return f"""<OriginalSimpler><On><Manual Value="true"/></On>
      <Player><MultiSampleMap><SampleParts><MultiSamplePart><RootKey Value="60"/><Detune Value="0"/>
        <TuneScale Value="100"/><Panorama Value="0"/><Volume Value="1"/><SampleStart Value="0"/>
        <SampleEnd Value="999"/><SampleWarpProperties><IsWarped Value="false"/></SampleWarpProperties>
        <SampleRef><FileRef><Path Value="{file}"/></FileRef></SampleRef>
      </MultiSamplePart></SampleParts></MultiSampleMap><Snap><Manual Value="{s["snap"]}"/></Snap></Player>
      <Pitch><TransposeKey><Manual Value="{s["transpose"]}"/></TransposeKey><TransposeFine><Manual Value="0"/>
        </TransposeFine></Pitch>
      <VolumeAndPan><Volume><Manual Value="{s["volume"]}"/></Volume>
        <VolumeVelScale><Manual Value="{s["velocity"]}"/></VolumeVelScale>
        <OneShotEnvelope><FadeInTime><Manual Value="0"/></FadeInTime><SustainMode><Manual Value="0"/></SustainMode>
          <FadeOutTime><Manual Value="{s["fade"]}"/></FadeOutTime></OneShotEnvelope></VolumeAndPan>
      <Globals><PlaybackMode Value="{s["mode"]}"/></Globals></OriginalSimpler>"""


def _rack(pads: str) -> ET.Element:
    return ET.fromstring(
        f"<DrumGroupDevice><On><Manual Value='true'/></On><Branches>{pads}</Branches></DrumGroupDevice>"
    )


def _pad(note: int, devices: str, volume: float = 1.0) -> str:
    return f"""<DrumBranch><Name><EffectiveName Value="pad {note}"/></Name>
      <DeviceChain><MidiToAudioDeviceChain><Devices>{devices}</Devices></MidiToAudioDeviceChain></DeviceChain>
      <BranchInfo><ReceivingNote Value="{128 - note}"/><SendingNote Value="60"/><ChokeGroup Value="0"/></BranchInfo>
      <MixerDevice><Speaker><Manual Value="true"/></Speaker><Volume><Manual Value="{volume}"/></Volume>
        <Panorama><Manual Value="0"/></Panorama></MixerDevice></DrumBranch>"""


@pytest.fixture
def sample(tmp_path: Path) -> Path:
    rng = np.random.default_rng(7)
    file = tmp_path / "hit.wav"
    sf.write(file, rng.uniform(-0.5, 0.5, (1000, 2)), RATE, subtype="FLOAT")
    return file


def _describe(dev: ET.Element, index: int) -> dict:
    return {"kind": "live", "tag": dev.tag, "name": dev.tag, "on": True, "index": index, "automated": False}


def test_a_rack_of_one_shot_samples_is_read_and_one_with_more_stays_live_s(sample: Path) -> None:
    rack = drumrack.read(_rack(_pad(36, _simpler(sample)) + _pad(38, _simpler(sample, volume="-6"), 0.5)), _describe)
    assert rack is not None
    assert [(p["note"], p["volume"], p["simpler"]["volume_db"]) for p in rack["pads"]] == [
        (36, 1.0, -12.0),
        (38, 0.5, -6.0),
    ]
    assert drumrack.files(rack) == [str(sample)] * 2
    assert drumrack.read(_rack(_pad(36, _simpler(sample, mode="0"))), _describe) is None  # Classic mode: Live's
    assert drumrack.read(_rack(_pad(36, "<Operator/>")), _describe) is None  # another instrument: Live's


def test_the_plan_gives_a_rack_to_the_engine_when_every_pad_s_device_is_ours(sample: Path) -> None:
    eq = "<Eq8><On><Manual Value='true'/></On></Eq8>"
    rack = drumrack.read(_rack(_pad(36, _simpler(sample) + eq)), _describe)
    device = {"kind": "live", "tag": "DrumGroupDevice", "name": "rack", "automated": False, "rack": rack}
    assert not plan.hosted(device)  # the pad's EQ is described here as a device only Live has
    rack["pads"][0]["devices"][0]["native"] = {}
    assert plan.hosted(device)
    assert not plan.hosted({**device, "automated": True})


def test_the_sample_player_does_what_was_measured_in_live(sample: Path) -> None:
    rack = drumrack.read(_rack(_pad(36, _simpler(sample, fade="1"))), _describe)
    assert rack is not None
    settings = rack["pads"][0]["simpler"]
    file = sf.read(sample, dtype="float64")[0].T
    kernel = np.stack([np.convolve(side, drumrack.KERNEL, "same") for side in file])
    tempo, frames = 120.0, 6000
    # Two hits: velocity 70 on the beat, velocity 100 at a beat that falls between samples.
    late = 3000.4 / (60.0 / tempo * RATE)
    out = drumrack.simpler(settings, [(60, 0.0, 0.25, 70.0), (60, late, 0.25, 100.0)], frames, tempo, RATE)
    gain = 10 ** (-12 / 20)
    assert np.allclose(out[:, :900], kernel[:, :900] * gain, atol=1e-12)  # the file through Simpler's five taps
    louder = 10 ** (0.45 * 0.4 * 30 / 20)  # 0.4 dB a step above velocity 70, times Vel > Vol
    assert np.allclose(out[:, 3001:3901], kernel[:, :900] * gain * louder, atol=1e-12)  # from the next whole sample
    assert not out[:, 1000:3001].any()
    fade = round(0.001 * RATE)  # a straight line over the last millisecond
    assert np.allclose(out[:, 999], kernel[:, 999] * gain / fade, atol=1e-12)
    assert np.allclose(out[:, 1000 - fade], kernel[:, 1000 - fade] * gain, atol=1e-12)


def test_a_rack_is_the_sum_of_the_pads_that_hear_a_note(sample: Path) -> None:
    rack = drumrack.read(_rack(_pad(36, _simpler(sample)) + _pad(38, _simpler(sample), 0.5)), _describe)
    assert rack is not None
    kw = {"frames": 2000, "tempo": 120.0, "start_beat": 0.0, "rate": RATE, "blobs": sample.parent}
    one = drumrack.render(rack, [(36, 0.0, 0.25, 70.0)], **kw)
    both = drumrack.render(rack, [(36, 0.0, 0.25, 70.0), (38, 0.0, 0.25, 70.0), (40, 0.0, 0.25, 70.0)], **kw)
    assert one.any() and np.allclose(both, one * 1.5)
