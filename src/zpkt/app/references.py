"""References for a song of its own: add a track you like, hear it on C against the mix (the persona walkthrough,
28 November 2026: "There's no way to load a reference for a new song").

HW002's sets have their four references in contrib/mixdesk/sources.json, measured by analyze.py into the desk's
viz folder. A song of its own keeps its references in `<sets_dir>/refs/<song>/`: `C1.wav`, `C2.wav`, ... and
`analysis.json` in the same shape analyze.py writes, so the monitor, the level match and the page treat them as
they treat HW002's. Each one is the loudest 30 seconds of the file you chose, brought to -14 LUFS (with its sample
peak kept at or under -1 dBFS), in 16-bit PCM.

Where the files come from: the reference library, `<sets_dir>/../references` (~/Music/zpkt/references), a folder
of audio files; the page can upload one into it (POST /api/references/upload).

In Live each reference is a monitor track ("mon C1", ...) with its clip at bar 1, muted unless heard
(zpkt.ableton_live.monitor_tracks). While one plays, every device on Main is bypassed, so the song's own limiter does not
colour the reference, and put back when the mix is heard again.

Commands (zpkt.app.effects): `reference.list` is a read; `reference.add`, `reference.use` and `reference.remove`
are moves (they add or delete a monitor track, or change what C plays), for the person only.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import soundfile as sf

from zpkt.app import deskstate, effects
from zpkt.app.bus import BadRequest, Command, Reply
from zpkt.ableton_live import config, monitor_tracks

if TYPE_CHECKING:
    from zpkt.app.bus import Bus
    from zpkt.app.desk import Desk

TARGET_LUFS = -14.0
PEAK_CEILING_DB = -1.0
CUT_S = 30.0
MAX_REFS = 8
AUDIO_SUFFIXES = (".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg", ".m4a")
MAX_UPLOAD = 400 * 2**20  # a 6-minute 24-bit 96 kHz WAV is about 200 MB
MAX_SECONDS = 20 * 60.0  # a longer file is not a track
MAX_LABEL = 40

_lock = threading.Lock()  # one add or remove at a time: ids and analysis.json are read, then written


# ---- where things are ---------------------------------------------------------------------------------------------
def library_dir() -> Path:
    """The reference library: audio files you can add to any song (~/Music/zpkt/references)."""
    return config.rig().sets_dir.parent / "references"


def song_dir(name: str) -> Path:
    """A song's references: `<sets_dir>/refs/<song>`."""
    if not name or "/" in name or name.startswith("."):
        raise BadRequest(f"not a song name: {name!r}")
    return config.rig().sets_dir / "refs" / name


@dataclass(frozen=True)
class Place:
    """Where the monitor finds a song's references, and where on its timeline they start."""

    viz_dir: Path
    align_beat: float
    references: tuple[str, ...]
    grids: dict[str, tuple[float, float]]


def read_analysis(folder: Path) -> dict[str, Any]:
    """analysis.json of a references folder; an empty one when there is none or it cannot be read."""
    try:
        data = json.loads((folder / "analysis.json").read_text())
    except (OSError, ValueError):
        return {"sources": {}}
    if not isinstance(data, dict) or not isinstance(data.get("sources"), dict):
        return {"sources": {}}
    return {**data, "sources": deskstate.whole_sources(data["sources"])}


def ref_order(rid: str) -> int:
    m = re.fullmatch(r"C(\d+)", rid)
    return int(m.group(1)) if m else 10**6


def place_for(name: str) -> Place:
    """A song of its own: its references from bar 1, in id order."""
    folder = song_dir(name)
    sources = read_analysis(folder)["sources"]
    ids = tuple(sorted((i for i in sources if re.fullmatch(r"C\d+", i)), key=ref_order))
    return Place(folder, 0.0, ids, {})


def next_id(have: set[str] | list[str] | tuple[str, ...]) -> str:
    """The first C<n> not taken."""
    n = 1
    while f"C{n}" in have:
        n += 1
    return f"C{n}"


def library_file(name: str) -> Path:
    """A file of the library by its plain name; BadRequest for anything else (a path, a hidden file, not audio)."""
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or name.startswith(".") or "\0" in name:
        raise BadRequest("a reference is a file name from the library")
    if Path(name).suffix.lower() not in AUDIO_SUFFIXES:
        raise BadRequest(f"a reference is an audio file ({', '.join(AUDIO_SUFFIXES)})")
    f = library_dir() / name
    if not f.is_file():
        raise BadRequest(f"no file called {name} in the reference library")
    return f


def upload_name(raw: str) -> str:
    """A safe file name for an upload: its last path part, letters, digits and a few marks, an audio suffix."""
    base = re.split(r"[\\/]", raw or "")[-1]
    stem, suffix = Path(base).stem, Path(base).suffix.lower()
    if suffix not in AUDIO_SUFFIXES:
        raise BadRequest(f"a reference is an audio file ({', '.join(AUDIO_SUFFIXES)})")
    stem = re.sub(r"[^\w .,()&'+-]+", "", stem, flags=re.UNICODE).strip(" .")[:80]
    if not stem:
        raise BadRequest("the file needs a name")
    return stem + suffix


def label_of(file_name: str) -> str:
    stem = Path(file_name).stem.strip() or file_name
    return stem if len(stem) <= MAX_LABEL else stem[: MAX_LABEL - 1].rstrip() + "…"


# ---- the sound ----------------------------------------------------------------------------------------------------
def decode(path: Path) -> tuple[np.ndarray, int]:
    """(samples as float frames x 2, sample rate). soundfile first; ffmpeg for what it cannot read (m4a, ...)."""
    try:
        x, sr = sf.read(str(path), always_2d=True, dtype="float32")
    except Exception:
        if shutil.which("ffmpeg") is None:
            raise BadRequest(f"cannot read {path.name} as audio") from None
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "decoded.wav"
            done = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(path),
                    "-t",
                    str(MAX_SECONDS),
                    "-c:a",
                    "pcm_f32le",
                    str(out),
                ],
                capture_output=True,
                timeout=300,
            )
            if done.returncode != 0 or not out.exists():
                raise BadRequest(f"cannot read {path.name} as audio") from None
            x, sr = sf.read(str(out), always_2d=True, dtype="float32")
    if x.shape[0] == 0 or x.shape[1] == 0:
        raise BadRequest(f"{path.name} holds no sound")
    x = x[:, :2] if x.shape[1] >= 2 else np.repeat(x, 2, axis=1)
    x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    if x.shape[0] > int(MAX_SECONDS * sr):
        x = x[: int(MAX_SECONDS * sr)]
    return x, int(sr)


def loudest_cut(x: np.ndarray, sr: int, seconds: float = CUT_S) -> tuple[int, int]:
    """[start, end) frames of the loudest `seconds` (by mean square, on whole seconds); the whole file when shorter."""
    n = x.shape[0]
    want = int(seconds * sr)
    if n <= want:
        return 0, n
    mono = x.mean(axis=1)
    hop = sr
    blocks = n // hop
    power = np.array([float(np.mean(mono[i * hop : (i + 1) * hop] ** 2)) for i in range(blocks)])
    k = int(seconds)
    sums = np.convolve(power, np.ones(k), mode="valid")
    start = int(np.argmax(sums)) * hop
    return start, min(n, start + want)


def loudness(x: np.ndarray, sr: int) -> float | None:
    """Integrated loudness in LUFS (ITU-R BS.1770), None for silence or a cut under 0.4 s."""
    import pyloudnorm as pyln

    if x.shape[0] < int(0.4 * sr):
        return None
    value = float(pyln.Meter(sr).integrated_loudness(x))
    return value if np.isfinite(value) else None


def peak_db(x: np.ndarray) -> float:
    return float(20 * np.log10(float(np.abs(x).max()) + 1e-12))


def matched(x: np.ndarray, sr: int) -> tuple[np.ndarray, float]:
    """`x` at TARGET_LUFS, or quieter when that would put its sample peak over PEAK_CEILING_DB. (gain in dB)"""
    lufs = loudness(x, sr)
    if lufs is None:
        raise BadRequest("the reference is silent")
    gain = TARGET_LUFS - lufs
    gain = min(gain, PEAK_CEILING_DB - peak_db(x))
    return (x * 10 ** (gain / 20)).astype(np.float32), gain


# ---- what analyze.py measures, per source -------------------------------------------------------------------------
CENTERS = 20.0 * 2.0 ** (np.arange(0, 61) / 6.0)  # 20 Hz .. ~20 kHz, 1/6 octave
BASS_HZ, HIGH_HZ = 150.0, 4000.0


def band_db(x: np.ndarray, sr: int) -> list[float]:
    """Mean power per 1/6-octave band of a mono signal, in dB (full-scale sine = -3 dB)."""
    from scipy.signal import welch

    if len(x) < 8192:
        return [-120.0] * len(CENTERS)
    seg = min(16384, len(x))  # a short cut gets a shorter window, half overlapped
    f, p = welch(x, fs=sr, nperseg=seg, noverlap=seg // 2, window="hann", scaling="spectrum")
    out = []
    for lo, hi in zip(CENTERS / 2.0 ** (1 / 12), CENTERS * 2.0 ** (1 / 12), strict=True):
        m = (f >= lo) & (f < hi)
        out.append(float(10 * np.log10(p[m].sum() + 1e-12)) if m.any() else -120.0)
    return out


def _corr(a: np.ndarray, b: np.ndarray) -> float:
    d = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / d) if d > 1e-12 else 1.0


def _lowpass(x: np.ndarray, sr: int, hz: float) -> np.ndarray:
    spec = np.fft.rfft(x)
    spec[np.fft.rfftfreq(len(x), 1 / sr) > hz] = 0
    return np.fft.irfft(spec, len(x))


def measure(x: np.ndarray, sr: int, build_end_s: float | None = None) -> dict[str, Any]:
    """analyze.py's numbers for one source: the drop (the whole of a reference; a mix's drop starts at
    `build_end_s`, with a build before it), a 1 s timeline, three bands over time, an envelope and the peak."""
    import pyloudnorm as pyln

    meter = pyln.Meter(sr)
    n = len(x)
    dur = n / sr
    mid, side = x.sum(1) / 2, (x[:, 0] - x[:, 1]) / 2
    cut = int(min(build_end_s, dur) * sr) if build_end_s is not None else 0
    secs = {"drop": (cut, n)} if build_end_s is None else {"build": (0, cut), "drop": (cut, n)}
    sections: dict[str, Any] = {}
    for name, (a, b) in secs.items():
        seg = x[a:b]
        lufs = float(meter.integrated_loudness(seg)) if len(seg) > sr else None
        sections[name] = {
            "from_s": a / sr,
            "to_s": b / sr,
            "lufs": lufs if lufs is None or np.isfinite(lufs) else None,
            "spec": band_db(mid[a:b], sr),
            "side_spec": band_db(side[a:b], sr),
            "peak_db": peak_db(seg) if len(seg) else -120.0,
            "crest_db": float(peak_db(seg) - 10 * np.log10((seg**2).mean() + 1e-12)) if len(seg) else 0.0,
            "width_db": float(10 * np.log10((side[a:b] ** 2).sum() / ((mid[a:b] ** 2).sum() + 1e-12) + 1e-12)),
            "bass_corr": _corr(_lowpass(seg[:, 0], sr, BASS_HZ), _lowpass(seg[:, 1], sr, BASS_HZ)) if len(seg) else 1.0,
        }
    tl: dict[str, list[float]] = {"t": [], "lufs": [], "crest": [], "width": [], "bass_corr": []}
    for t in np.arange(0, dur - 0.5, 1.0):
        a, b = int(t * sr), int(min(dur, t + 3.0) * sr)
        w = x[a:b]
        if len(w) < int(0.5 * sr):
            continue
        loud = float(meter.integrated_loudness(w))
        tl["t"].append(float(t + 1.5))
        tl["lufs"].append(max(loud, -70.0) if np.isfinite(loud) else -70.0)
        tl["crest"].append(float(peak_db(w) - 10 * np.log10((w**2).mean() + 1e-12)))
        m, s = w.sum(1) / 2, (w[:, 0] - w[:, 1]) / 2
        tl["width"].append(float(10 * np.log10((s**2).sum() / ((m**2).sum() + 1e-12) + 1e-12)))
        tl["bass_corr"].append(_corr(_lowpass(w[:, 0], sr, BASS_HZ), _lowpass(w[:, 1], sr, BASS_HZ)))
    bands: dict[str, list[float]] = {"low": [], "mid": [], "high": []}
    for t in np.arange(0, dur - 0.5, 1.0):
        a, b = int(t * sr), int(min(dur, t + 1.0) * sr)
        sp = np.abs(np.fft.rfft(mid[a:b] * np.hanning(b - a))) ** 2
        f = np.fft.rfftfreq(b - a, 1 / sr)
        tot = sp.sum() + 1e-12
        for k, sel in (("low", f < BASS_HZ), ("mid", (f >= BASS_HZ) & (f < HIGH_HZ)), ("high", f >= HIGH_HZ)):
            bands[k].append(float(10 * np.log10(sp[sel].sum() / tot + 1e-12)))
    step = max(1, sr // 20)
    env = [float(np.abs(mid[i : i + step]).max()) for i in range(0, n, step)]
    return {
        "duration_s": dur,
        "sr": sr,
        "sections": sections,
        "timeline": tl,
        "bands": bands,
        "env": env,
        "peak_db": peak_db(x),
    }


def prepare(src: Path, folder: Path, rid: str, label: str | None = None) -> dict[str, Any]:
    """Cut, match and measure `src` into `folder/<rid>.wav`. Returns its analysis.json entry (not yet written)."""
    x, sr = decode(src)
    if x.shape[0] < sr:
        raise BadRequest(f"{src.name} is under a second long")
    a, b = loudest_cut(x, sr)
    y, gain = matched(x[a:b], sr)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{rid}.wav"
    sf.write(str(tmp), y, sr, subtype="PCM_16")
    tmp.replace(folder / f"{rid}.wav")
    info = measure(y, sr)
    info.update(
        {
            "id": rid,
            "label": label or label_of(src.name),
            "what": src.name,
            "kind": "ref",
            "file": str(src),
            "wav": f"/media/{rid}.wav",
            "cut_s": [round(a / sr, 3), round(b / sr, 3)],
            "gain_db": round(gain, 2),
        }
    )
    return info


def write_analysis(folder: Path, sources: dict[str, Any]) -> None:
    data = {
        "build_end_s": 0.0,
        "ref_align_s": 0.0,
        "centers": [round(float(c), 2) for c in CENTERS],
        "sources": sources,
    }
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / ".analysis.json"
    tmp.write_text(json.dumps(data, separators=(",", ":")))
    tmp.replace(folder / "analysis.json")


# ---- the library --------------------------------------------------------------------------------------------------
def library() -> list[dict[str, Any]]:
    """The library's audio files, by name: {file, label, seconds (None when unknown), size}."""
    folder = library_dir()
    if not folder.is_dir():
        return []
    rows = []
    for f in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
        if f.name.startswith(".") or f.suffix.lower() not in AUDIO_SUFFIXES or not f.is_file():
            continue
        try:
            seconds: float | None = round(float(sf.info(str(f)).duration), 1)
        except Exception:
            seconds = None
        rows.append({"file": f.name, "label": label_of(f.name), "seconds": seconds, "size": f.stat().st_size})
    return rows


def save_upload(name: str, chunks: Any, length: int) -> str:
    """Write an uploaded file into the library under a safe name (a number added when the name is taken).
    `chunks` reads up to n bytes (a file's read). Returns the name it was saved as."""
    if length <= 0:
        raise BadRequest("the upload is empty")
    if length > MAX_UPLOAD:
        raise BadRequest(f"the file is over {MAX_UPLOAD // 2**20} MB")
    clean = upload_name(name)
    folder = library_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stem, suffix = Path(clean).stem, Path(clean).suffix
    final, n = clean, 2
    while (folder / final).exists():
        final, n = f"{stem} ({n}){suffix}", n + 1
    tmp = folder / f".upload-{threading.get_ident()}{suffix}"
    left = length
    try:
        with tmp.open("wb") as out:
            while left > 0:
                block = chunks(min(left, 2**20))
                if not block:
                    raise BadRequest("the upload ended early")
                out.write(block)
                left -= len(block)
        try:
            sf.info(str(tmp))
        except Exception:
            decode(tmp)  # not something soundfile reads: ffmpeg may (m4a); BadRequest when nothing can
        tmp.replace(folder / final)
    finally:
        tmp.unlink(missing_ok=True)
    return final


# ---- the commands -------------------------------------------------------------------------------------------------
def _seconds(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not np.isfinite(value):
        return 0.0
    return round(float(value), 1)


def song_listing(desk: Desk) -> dict[str, Any]:
    sources = desk.analysis()["sources"]
    heard = desk.monitor_choice()["ref"]
    refs = [
        {
            "id": rid,
            "label": str(sources[rid].get("label") or rid),
            "what": str(sources[rid].get("what") or ""),
            "seconds": _seconds(sources[rid].get("duration_s")),
            "lufs": deskstate.drop_lufs(sources[rid]),
            "heard": rid == heard,
        }
        for rid in desk.settings.references
        if rid in sources
    ]
    return {"song": desk.settings.set_name, "desk": desk.desk_song, "references": refs, "max": MAX_REFS}


def reference_list(desk: Desk, cmd: Command) -> Reply:
    return 200, {**song_listing(desk), "library": library()}


def _own_song(desk: Desk) -> None:
    if desk.desk_song:
        raise BadRequest("HW002's references are its own (contrib/mixdesk/sources.json); this is for a song of its own")


def reference_add(desk: Desk, cmd: Command) -> Reply:
    _own_song(desk)
    src = library_file(cmd.args.get("file"))  # type: ignore[arg-type]
    name = desk.settings.set_name
    folder = song_dir(name)
    with _lock:
        sources = read_analysis(folder)["sources"]
        if len(sources) >= MAX_REFS:
            raise BadRequest(f"a song holds at most {MAX_REFS} references: remove one first")
        rid = next_id(list(sources))
        info = prepare(src, folder, rid)
        write_analysis(folder, {**sources, rid: info})
    desk.refresh_references()
    desk.ensure_monitor_tracks()
    desk.monitor.choose(desk.monitor_choice()["slot"], rid)  # the new one is what C plays
    return 200, {"ok": True, "id": rid, **song_listing(desk)}


def reference_use(desk: Desk, cmd: Command) -> Reply:
    rid = cmd.args.get("id")
    if not isinstance(rid, str) or rid not in desk.settings.references:
        raise BadRequest(f"no reference {rid!r} in this song")
    desk.monitor.choose(desk.monitor_choice()["slot"], rid)
    return 200, {"ok": True, **song_listing(desk)}


def reference_remove(desk: Desk, cmd: Command) -> Reply:
    _own_song(desk)
    rid = cmd.args.get("id")
    folder = song_dir(desk.settings.set_name)
    with _lock:
        sources = read_analysis(folder)["sources"]
        if not isinstance(rid, str) or rid not in sources:
            raise BadRequest(f"no reference {rid!r} in this song")
        if desk.monitor_choice() == {"slot": "C", "ref": rid}:
            desk.monitor.choose("W", rid)  # stop hearing it before its track goes
        rest = {k: v for k, v in sources.items() if k != rid}
        write_analysis(folder, rest)
        (folder / f"{rid}.wav").unlink(missing_ok=True)
    monitor_tracks.delete(desk.conn, monitor_tracks.PREFIX + rid)
    desk.refresh_references()
    return 200, {"ok": True, **song_listing(desk)}


COMMANDS = {
    "reference.list": (reference_list, False),
    "reference.add": (reference_add, True),
    "reference.use": (reference_use, True),
    "reference.remove": (reference_remove, True),
}


def register(bus: Bus, desk: Desk) -> None:
    for kind, (handler, touches) in COMMANDS.items():

        def run(cmd: Command, handler: Any = handler) -> Reply:
            out: Reply = handler(desk, cmd)
            return out

        effects.register(bus, kind, run, touches_live=touches)


__all__ = [
    "COMMANDS",
    "Place",
    "library",
    "library_dir",
    "measure",
    "place_for",
    "prepare",
    "register",
    "save_upload",
    "song_dir",
]
