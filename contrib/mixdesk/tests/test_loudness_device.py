"""The generated "zpkt loudness" device, read as a patch: it passes the sound through, K-weights each channel with
BS.1770's filters at Live's sample rate and sends one OSC reading ten times a second, the slot last. No Live."""

from __future__ import annotations

import numpy as np
import pytest
from scipy import signal
from test_listen_device import graph

import loudness
import meter
from zpkt.ableton_live.loudness import LOUD_PORT, SLOT
from zpkt.audio.meters.loudness import k_filter

pytestmark = pytest.mark.skipif(not meter.TEMPLATE.exists(), reason="Live's Max Audio Effect template is not here")

SEND = f"udpsend 127.0.0.1 {LOUD_PORT}"


def test_the_audio_goes_through_untouched():
    _, wires = graph(loudness.build())
    assert {("plugin~", 0, "plugout~", 0), ("plugin~", 1, "plugout~", 1)} <= wires
    assert all(w[0] == "plugin~" for w in wires if w[2] == "plugout~")


def test_each_channel_is_k_weighted_then_averaged_over_100_ms():
    texts, wires = graph(loudness.build())
    shelf, hp = loudness.coefficients(48000)
    assert ("plugin~", 0, f"biquad~ {shelf}", 0) in wires and ("plugin~", 1, f"biquad~ {shelf}", 0) in wires
    assert (f"biquad~ {shelf}", 0, f"biquad~ {hp}", 0) in wires
    assert (f"biquad~ {hp}", 0, f"average~ {loudness.RMS_SAMPLES} rms", 0) in wires
    for sr in loudness.RATES:  # the coefficients for Live's rate, when DSP starts
        for c in loudness.coefficients(sr):
            assert c in texts


@pytest.mark.parametrize("sr", loudness.RATES)
def test_the_coefficients_are_bs1770s_in_max_s_order(sr):
    """biquad~ takes a0 a1 a2 (feedforward) b1 b2 (feedback): run them and get what zpkt.audio's K-filter gives."""
    x = np.random.default_rng(0).standard_normal(4096)
    y = x
    for c in loudness.coefficients(sr):
        a0, a1, a2, b1, b2 = (float(v) for v in c.split())
        y = signal.lfilter([a0, a1, a2], [1.0, b1, b2], y)
    assert np.allclose(y, k_filter(x[:, None], sr)[:, 0])


def test_one_reading_ten_times_a_second_the_slot_last():
    _, wires = graph(loudness.build())
    pack = "pack 0 0. 0 0. 0. 0."
    assert ("metro 100", 0, "t b b b b b b", 0) in wires
    assert ("t b b b b b b", 0, "i", 0) in wires  # fired last (t goes right to left): the slot, pack's hot inlet
    assert {(pack, 0, "prepend /loud", 0), ("prepend /loud", 0, SEND, 0)} <= wires
    assert (
        ("snapshot~", 0, pack, 3) in wires and ("snapshot~", 0, pack, 4) in wires and ("peakamp~", 0, pack, 5) in wires
    )
    patch = loudness.build()["patcher"]
    numbox = next(b["box"] for b in patch["boxes"] if b["box"].get("maxclass") == "live.numbox")
    assert numbox["saved_attribute_attributes"]["valueof"]["parameter_longname"] == SLOT
    assert patch["parameters"][numbox["id"]][0] == SLOT
