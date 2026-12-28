"""What the timeline draws inside the clips (Anthony, 6 December 2026: "render waveform/midi in the clips").

    arrangement.clips                {} -> {"clips": {region id: contents}}
    arrangement.peaks {file}         -> {"rate", "peaks": [0..255 per 1/rate s]}

`arrangement.clips` is one read of Live: for every arrangement clip of the tracks /line/ shows (by the region ids of
arrangement.read, "t3@16"), an audio clip's file and how its file maps onto beats (its warp markers, or, unwarped,
the seconds it plays from), or a MIDI clip's notes ([pitch, start, length, velocity] in the clip's own beats, only
those it plays, at most MAX_NOTES a clip; on a track with a drum rack, also "pads": {pitch: the pad's name}, so the
clip's page can name the rows and write a drum staff). Warp markers are [seconds into the file, clip beat]; a clip's beat b lies
at arrangement beat start + b - sm (looping: the span ls..le repeats from sm on). It is kept until the arrangement is read again (Live said something
changed). `arrangement.peaks` is the outline of one audio file a clip plays: the loudest sample per 1/RATE s, scaled
to 0..255, kept per file. Only files that a clip of the open set plays are read.

Nothing is played or made here: the page draws rendered files, never sound (contrib/docs/sound.md).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.ableton_live.inlive.tracks import MONITOR_PREFIX
from zpkt.ableton_live.transport import McpTransport
from zpkt.app import effects
from zpkt.app.bus import BadRequest, Bus, Command, Reply

RATE = 200  # outline values per second of file
MAX_NOTES = 2000  # notes of one clip
MAX_MARKERS = 600

READ = (
    f"import json\nMONITOR = {MONITOR_PREFIX!r}\n"
    + """\
_out = {}
for _i, _t in enumerate(song.tracks):
    if _t.name.startswith(MONITOR) or _t.is_foldable:
        continue
    _rack = None
    if _t.has_midi_input:
        for _dv in _t.devices:
            if _dv.can_have_drum_pads:
                _rack = _dv
                break
    for _c in _t.arrangement_clips:
        _k = "t%d@%s" % (_i, repr(float(_c.start_time)))
        _d = {"start": float(_c.start_time), "end": float(_c.end_time), "sm": float(_c.start_marker),
              "looping": bool(_c.looping), "ls": float(_c.loop_start), "le": float(_c.loop_end)}
        if _c.is_audio_clip:
            _d.update(kind="audio", file=str(_c.file_path), warping=bool(_c.warping), gain=float(_c.gain))
            if _c.warping:
                _d["markers"] = [[float(m.sample_time), float(m.beat_time)] for m in list(_c.warp_markers)[:MAXM]]
        else:
            _d["kind"] = "midi"
            _ns = []
            try:
                _a, _b = (_d["ls"], _d["le"]) if _d["looping"] else (_d["sm"], _d["sm"] + _d["end"] - _d["start"])
                _ns = [[int(n.pitch), float(n.start_time), float(n.duration), int(n.velocity)]
                       for n in _c.get_notes_extended(0, 128, _a, max(0.0, _b - _a)) if not n.mute][:MAXN]
            except Exception:
                pass
            _d["notes"] = _ns
            if _rack is not None:
                _d["pads"] = {}
                for _p in sorted({n[0] for n in _ns}):
                    try:
                        _d["pads"][str(_p)] = str(_rack.drum_pads[_p].name)
                    except Exception:
                        pass
        _out[_k] = _d
result = json.dumps(_out)"""
)


def region_id(i: int, start: float) -> str:
    """The id arrangement.read gives a region (zpkt.app.deskstate: f"t{i}@{start:g}")."""
    return f"t{i}@{float(start):g}"


class ClipView:
    """The insides of the open set's clips, kept until they change. It needs two things: the song as it lies in Live
    (`arrangement`, the same object until Live says that something changed) and Live itself (`live`)."""

    def __init__(self, arrangement: Callable[[], dict[str, Any]], live: McpTransport) -> None:
        self._arrangement = arrangement
        self._live = live
        self._lock = threading.Lock()
        self._read: tuple[dict[str, Any], dict[str, Any]] | None = None  # the arrangement, and its clips' insides
        self._outlines: dict[tuple[str, float], dict[str, Any]] = {}  # (file, when it was written) -> its outline

    def read(self) -> dict[str, Any]:
        view = self._arrangement()
        with self._lock:
            if self._read is not None and self._read[0] is view:
                return dict(self._read[1])
        text = self._live.run(READ.replace("MAXM", str(MAX_MARKERS)).replace("MAXN", str(MAX_NOTES)))
        raw = json.loads(text) if isinstance(text, str) else dict(text)
        clips = {}
        for key, d in raw.items():
            i, _, start = key[1:].partition("@")
            clips[region_id(int(i), float(start))] = d
        with self._lock:
            self._read = view, clips
        return clips

    def outline(self, path: Path) -> dict[str, Any]:
        """`outline` of the file, kept as long as the file stays the same."""
        key = (str(path), path.stat().st_mtime)
        with self._lock:
            if key in self._outlines:
                return self._outlines[key]
        got = outline(path)
        with self._lock:
            if len(self._outlines) > 64:
                self._outlines.clear()
            self._outlines[key] = got
        return got

    def clips(self, cmd: Command) -> Reply:
        return 200, {"ok": True, "clips": self.read()}

    def peaks(self, cmd: Command) -> Reply:
        file = cmd.args.get("file")
        if not isinstance(file, str) or not file:
            raise BadRequest("'file' is the path of a file that a clip of the open set plays")
        known = {d.get("file") for d in self.read().values() if d.get("kind") == "audio"}
        if file not in known:
            raise BadRequest("no clip of the open set plays that file")
        path = Path(file)
        if not path.is_file():
            return 404, {"error": "the file is not on this Mac (moved or deleted)"}
        return 200, {"ok": True, "file": file, **self.outline(path)}


def outline(path: Path, rate: int = RATE) -> dict[str, Any]:
    """The loudest sample of each 1/rate s of the file (all channels), 0..255, and the file's length in seconds."""
    import soundfile

    with soundfile.SoundFile(str(path)) as f:
        sr, frames = f.samplerate, f.frames
        step = max(1, sr // rate)
        out: list[int] = []
        block = step * 4096
        while True:
            x = f.read(block, dtype="float32", always_2d=True)
            if not len(x):
                break
            a = np.abs(x).max(axis=1)
            n = len(a) // step * step
            if n:
                out.extend(np.minimum(255, np.round(a[:n].reshape(-1, step).max(axis=1) * 255)).astype(int).tolist())
            if len(a) > n:
                out.append(int(min(255, round(float(a[n:].max()) * 255))))
    return {"rate": sr / step, "seconds": frames / sr, "peaks": out}


def register(bus: Bus, view: ClipView) -> None:
    effects.register(bus, "arrangement.clips", view.clips)
    effects.register(bus, "arrangement.peaks", view.peaks)
