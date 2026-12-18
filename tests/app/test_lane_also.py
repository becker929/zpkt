from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from zpkt.app import lane_commands
from zpkt.app.bus import BadRequest

OWN = {"/a/take.wav": {"seconds": 9.0, "bpm": 120.0, "mode": "complex", "color": "", "muted": False, "name": "take"}}


def test_also_adds_another_version_of_a_lane_sound(tmp_path: Path) -> None:
    new = tmp_path / "take-centre.wav"
    sf.write(new, np.zeros((4800, 2)), 48000)
    got = lane_commands._also({str(new): "/a/take.wav"}, OWN)
    assert got[str(new)]["bpm"] == 120.0 and got[str(new)]["mode"] == "complex"
    assert abs(got[str(new)]["seconds"] - 0.1) < 1e-6
    assert got["/a/take.wav"] == OWN["/a/take.wav"]


def test_also_refuses_a_sound_the_lane_does_not_play(tmp_path: Path) -> None:
    with pytest.raises(BadRequest):
        lane_commands._also({str(tmp_path / "x.wav"): "/a/other.wav"}, OWN)
    with pytest.raises(BadRequest):
        lane_commands._also({str(tmp_path / "missing.wav"): "/a/take.wav"}, OWN)
