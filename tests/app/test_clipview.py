"""What /line/ draws inside the clips: arrangement.clips and arrangement.peaks (zpkt.app.clipview)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile

from zpkt.app import clipview
from zpkt.app.bus import BadRequest, Command


class Conn:
    def __init__(self, clips: dict) -> None:
        self.clips, self.calls = clips, 0

    def run(self, code: str) -> str:
        self.calls += 1
        assert "MAXM" not in code and "MAXN" not in code
        return json.dumps(self.clips)


def desk(clips: dict) -> SimpleNamespace:
    view = {"tracks": []}
    return SimpleNamespace(conn=Conn(clips), arrangement=lambda: view)


def cmd(kind: str, **args) -> Command:
    return Command(kind=kind, args=args)


@pytest.fixture(autouse=True)
def fresh():
    clipview._kept.update(view=None, clips=None)
    clipview._peaks.clear()


def test_clips_are_keyed_as_the_regions_and_read_once_per_arrangement(tmp_path: Path) -> None:
    d = desk({"t3@16.0": {"kind": "midi", "notes": [[60, 0.0, 1.0, 100]]}})
    code, body = clipview.clips(d, cmd("arrangement.clips"))
    assert code == 200 and list(body["clips"]) == ["t3@16"]
    clipview.clips(d, cmd("arrangement.clips"))
    assert d.conn.calls == 1


def test_peaks_outline_only_files_a_clip_plays(tmp_path: Path) -> None:
    f = tmp_path / "a.wav"
    sr = 8000
    y = np.zeros(sr, dtype="float32")
    y[sr // 2 : sr // 2 + 40] = 0.5
    soundfile.write(f, np.stack([y, -y], axis=1), sr)
    d = desk({"t0@0.0": {"kind": "audio", "file": str(f)}})
    code, body = clipview.peaks(d, cmd("arrangement.peaks", file=str(f)))
    assert code == 200 and body["seconds"] == pytest.approx(1.0)
    v = body["peaks"]
    assert len(v) == pytest.approx(body["rate"], abs=1) and max(v) == round(0.5 * 255)
    assert v.index(max(v)) == pytest.approx(len(v) / 2, abs=1) and v[0] == 0
    with pytest.raises(BadRequest):
        clipview.peaks(d, cmd("arrangement.peaks", file=str(tmp_path / "other.wav")))
    gone = desk({"t0@0.0": {"kind": "audio", "file": str(tmp_path / "gone.wav")}})
    clipview._kept.update(view=None, clips=None)
    assert clipview.peaks(gone, cmd("arrangement.peaks", file=str(tmp_path / "gone.wav")))[0] == 404
