"""A reference corpus: a folder of tracks you want yours to sit among, and how far a render is from it.

`build` measures every audio file in a folder once and writes one JSON file. `distance` places a render in
that corpus, one measure at a time: its value, where the corpus sits (median, 10th to 90th percentile) and
how many corpus standard deviations away it is. With the DCLAP model it also reports the embedding's
similarity to the corpus centre and the nearest tracks.

The corpus is yours: no audio or measurements ship with zpkt.audio. Loudness, peak and spectra need no corpus.

Version 2 (zpkt#224) keeps, besides the analyzer's spectral scalars, the calibrated meters' craft measures
(`craft`: loudness, true peak, PLR, block crest, DC, stereo by band, mid bite, crush) and the rhythm meter's
(bpm, r4, r16, 16th-grid offset), and each track's provenance (codec, sample rate, bit depth, lossless, URL). A
lossy file's peaks and flat tops are the codec's, not the master's: LOSSY_SENSITIVE measures leave lossy tracks
out of the corpus statistics unless `include_lossy` is set, and say how many were left out.

Each track also carries `pulse` (zpkt#233): False when the rhythm meter found no beat (a drone, an ambient piece;
its `pulse_confidence` under meters.sections.PULSE_MIN). Such a track's tempo is a guess at the edge of the range
and its grid measures are meaningless, so RHYTHM measures leave it out of the statistics (`no_pulse_left_out`).
A corpus written before the flag reads as if every track had a pulse; the version is unchanged.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np

from .models import AudioProfile

VERSION = 2
AUDIO = {".wav", ".aif", ".aiff", ".flac", ".mp3", ".m4a", ".ogg"}
DEFAULT_PATH = "~/.cache/zpkt/corpus.json"


def default_path() -> Path:
    """$EARS_CORPUS, else ~/.cache/zpkt/corpus.json."""
    return Path(os.environ.get("EARS_CORPUS") or DEFAULT_PATH).expanduser()


LOSSY_SENSITIVE = frozenset(
    {"sample_peak_db", "true_peak_db", "plr_db", "crush_near_ceiling_pct", "crush_flat_tops_per_s", "crush_flag"}
)
RHYTHM = frozenset({"bpm", "r4", "r16", "trough_db", "grid_offset_ms"})
STEREO_BANDS = {"20_120": (20, 120), "500_2000": (500, 2000), "2000_8000": (2000, 8000)}
BITE_HZ, BODY_HZ = (1000.0, 3200.0), (60.0, 250.0)


def craft(path: str | Path, url: str | None = None) -> tuple[dict[str, float], dict[str, Any]]:
    """The calibrated measures of one file (zpkt.audio.meters) and its provenance.

    Measures: lufs_integrated, sample_peak_db, true_peak_db, plr_db, block_crest_median_db, dc_dbfs (the larger
    channel), stereo_corr_20_120 / _500_2000 / _2000_8000, mid_bite_db (1-3.2 kHz power over 60-250 Hz, dB),
    crush_near_ceiling_pct, crush_flat_tops_per_s (the worst of mid, left and right), crush_flag (1 when
    checks.crush_note speaks), pulse_confidence, bpm, r4, r16, trough_db and grid_offset_ms (meters.rhythm). Provenance: codec, sample_rate, bit_depth (None for lossy),
    lossless, url."""
    from . import checks
    from .meters import dynamics, rhythm
    from .meters import io as aio
    from .meters import loudness as L
    from .meters import spectrum as S
    from .meters.util import dc_offset_db

    au = aio.load(str(path))
    x, sr = au.x, au.sr
    lres = L.analyze(x, sr)
    f, p = S.psd(x, sr)
    bite = float(p[(f >= BITE_HZ[0]) & (f < BITE_HZ[1])].sum())
    body = float(p[(f >= BODY_HZ[0]) & (f < BODY_HZ[1])].sum())
    stereo = {f"{int(r['band_hz'][0])}_{int(r['band_hz'][1])}": r["correlation"] for r in S.stereo_by_band(x, sr)}
    cr = checks.crush(x, sr)
    rh = rhythm.analyze(x, sr)
    out: dict[str, float | None] = {
        "lufs_integrated": lres.integrated,
        "sample_peak_db": lres.sample_peak,
        "true_peak_db": lres.true_peak,
        "plr_db": lres.plr,
        "block_crest_median_db": dynamics.analyze(x, sr, lres).get("block_crest_median_db"),
        "dc_dbfs": max(dc_offset_db(x, sr)),
        "mid_bite_db": 10 * np.log10(bite / body) if bite > 0 and body > 0 else None,
        "crush_near_ceiling_pct": cr.get("near_ceiling_pct"),
        "crush_flat_tops_per_s": cr.get("flat_tops_per_s"),
        "crush_flag": None if cr.get("ceiling_db") is None else float(checks.crush_note(cr) is not None),
        "pulse_confidence": rh.get("pulse"),
        **{k: rh.get(k) for k in sorted(RHYTHM)},
        **{f"stereo_corr_{name}": stereo.get(f"{lo}_{hi}") for name, (lo, hi) in STEREO_BANDS.items()},
    }
    meta = au.meta()
    bits = {"PCM_16": 16, "PCM_24": 24, "PCM_32": 32, "FLOAT": 32, "DOUBLE": 64, "PCM_U8": 8, "PCM_S8": 8}
    provenance = {
        "codec": str(meta.get("subtype") or meta.get("format") or Path(path).suffix.lstrip(".")).lower(),
        "sample_rate": int(sr),
        "bit_depth": None if meta.get("lossy") else bits.get(str(meta.get("subtype") or "").upper()),
        "lossless": not bool(meta.get("lossy")),
        "url": url,
    }
    return {k: float(v) for k, v in out.items() if v is not None and np.isfinite(v)}, provenance


def features(profile: AudioProfile) -> dict[str, float]:
    """The scalar measures a corpus keeps per track, by name. A measure the profile lacks is left out."""
    out: dict[str, float | None] = {}
    if profile.loudness:
        ld = profile.loudness
        out["lufs_integrated"] = ld.lufs_integrated
        out["true_peak_db"] = ld.true_peak_db
        for band, share in ld.band_energy.items():
            out[f"band_{band}"] = share
    if profile.spectral:
        sp = profile.spectral
        out["spectral_centroid_hz"] = sp.spectral_centroid_mean
        out["spectral_rolloff_hz"] = sp.spectral_rolloff_mean
        out["spectral_bandwidth_hz"] = sp.spectral_bandwidth_mean
        out["spectral_flatness"] = sp.spectral_flatness_mean
        out["onset_strength"] = sp.onset_strength_mean
    return {k: float(v) for k, v in out.items() if v is not None and np.isfinite(v)}


def audio_files(folder: Path) -> list[Path]:
    """Every audio file under `folder`, following linked folders (a corpus is often a folder of links)."""
    found = []
    for root, dirs, names in os.walk(folder, followlinks=True):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        found += [Path(root) / n for n in names if Path(n).suffix.lower() in AUDIO and not n.startswith(".")]
    return sorted(found)


def build(
    folder: Path,
    *,
    embeddings: bool = True,
    analyze: Callable[..., AudioProfile] | None = None,
    progress: Callable[[int, int, Path], None] | None = None,
    urls: dict[str, str] | None = None,
    include_lossy: bool = False,
    measure_craft: Callable[..., tuple[dict[str, float], dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Measure every audio file under `folder` and return the corpus (see `save`). Files that fail to load are
    listed under "skipped" with the reason. `urls` maps a track's path in the folder (or a folder above it) to
    where it came from, kept in its provenance. `include_lossy` keeps lossy files in the LOSSY_SENSITIVE
    statistics."""
    craft_of = measure_craft or craft
    if analyze is None:
        from .analyzer import analyze as measure
    else:
        measure = analyze
    folder = Path(folder).expanduser()
    files = audio_files(folder)
    if not files:
        raise ValueError(f"{folder}: no audio files ({', '.join(sorted(AUDIO))})")
    tracks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for i, path in enumerate(files):
        if progress:
            progress(i, len(files), path)
        profile = measure(str(path), run_embeddings=embeddings)
        feats = features(profile)
        rel = str(path.relative_to(folder))
        provenance: dict[str, Any] = {}
        try:
            calibrated, provenance = craft_of(path, _url_for(rel, urls))
            feats.update(calibrated)  # the calibrated loudness and peak replace the analyzer's
        except Exception as exc:  # a file the meters cannot read still keeps the analyzer's measures
            profile.errors.append(f"craft: {exc}")
        if not feats:
            skipped.append({"path": str(path.relative_to(folder)), "why": "; ".join(profile.errors) or "no measures"})
            continue
        tracks.append(
            {
                "path": str(path.relative_to(folder)),
                "seconds": round(profile.duration_seconds, 2),
                "pulse": has_pulse(feats),
                "features": feats,
                "provenance": provenance,
                "embedding": profile.embedding,
            }
        )
    if not tracks:
        raise ValueError(f"{folder}: none of the {len(files)} files could be measured")
    return {
        "version": VERSION,
        "built_at": time.time(),
        "root": str(folder),
        "tracks": tracks,
        "skipped": skipped,
        "include_lossy": include_lossy,
        "stats": _stats(tracks, include_lossy),
    }


def has_pulse(feats: dict[str, float]) -> bool | None:
    """Whether a track's measures show a beat: None when its pulse was not measured."""
    from .meters.sections import PULSE_MIN

    pc = feats.get("pulse_confidence")
    return None if pc is None else bool(pc >= PULSE_MIN)


def _url_for(rel: str, urls: dict[str, str] | None) -> str | None:
    """The URL for a track: its own path's, else the nearest folder above it that has one."""
    if not urls:
        return None
    parts = Path(rel).parts
    for k in range(len(parts), 0, -1):
        got = urls.get(str(Path(*parts[:k])))
        if got:
            return got
    return None


def _stats(tracks: Iterable[dict[str, Any]], include_lossy: bool = False) -> dict[str, dict[str, float]]:
    columns: dict[str, list[float]] = {}
    left_out: dict[str, int] = {}
    no_pulse: dict[str, int] = {}
    for track in tracks:
        lossy = track.get("provenance", {}).get("lossless") is False
        beatless = track.get("pulse") is False
        for name, value in track["features"].items():
            if lossy and not include_lossy and name in LOSSY_SENSITIVE:
                left_out[name] = left_out.get(name, 0) + 1
                continue
            if beatless and name in RHYTHM:
                no_pulse[name] = no_pulse.get(name, 0) + 1
                continue
            columns.setdefault(name, []).append(value)
    stats = {}
    for name, values in columns.items():
        v = np.asarray(values, dtype=float)
        p10, p50, p90 = np.percentile(v, [10, 50, 90])
        stats[name] = {
            "n": len(v),
            "lossy_left_out": left_out.get(name, 0),
            "no_pulse_left_out": no_pulse.get(name, 0),
            "mean": float(v.mean()),
            "std": float(v.std()),
            "p10": float(p10),
            "median": float(p50),
            "p90": float(p90),
        }
    return stats


def save(corpus: dict[str, Any], path: Path) -> Path:
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(corpus))
    return path


def load(path: Path | None = None) -> dict[str, Any]:
    path = Path(path).expanduser() if path else default_path()
    if not path.is_file():
        raise FileNotFoundError(f"no corpus at {path}: build one with `zpkt audio corpus build FOLDER`")
    corpus = json.loads(path.read_text())
    if corpus.get("version") != VERSION:
        raise ValueError(
            f"{path} is version {corpus.get('version')!r}, and zpkt reads version {VERSION}: build it again with "
            "`zpkt audio corpus build FOLDER`"
        )
    return corpus


def _unit(vectors: np.ndarray) -> np.ndarray:
    return vectors / (np.linalg.norm(vectors, axis=-1, keepdims=True) + 1e-12)


def distance(
    profile: AudioProfile, corpus: dict[str, Any], *, nearest: int = 3, calibrated: dict[str, float] | None = None
) -> dict[str, Any]:
    """Where `profile` sits in `corpus`. `calibrated` is the render's `craft` measures; they replace the
    analyzer's of the same name, as in `build`.

    "measures": per measure, the render's value, the corpus median, p10 and p90, z (corpus standard deviations
    from the corpus mean; None when the corpus does not vary) and inside (within p10..p90).
    A render without a pulse (`calibrated` pulse_confidence under PULSE_MIN) is not placed on the RHYTHM measures.
    "embedding": None without embeddings on both sides, else the cosine similarity to the corpus centre, the
    same similarity for the corpus's own tracks (median, p10) and the nearest tracks.
    """
    measures = {}
    values = {**features(profile), **(calibrated or {})}
    beatless = has_pulse(values) is False  # a render with no beat has no tempo or groove to place
    for name, value in values.items():
        s = corpus["stats"].get(name)
        if not s or (beatless and name in RHYTHM):
            continue
        measures[name] = {
            "value": value,
            "median": s["median"],
            "p10": s["p10"],
            "p90": s["p90"],
            "z": (value - s["mean"]) / s["std"] if s["std"] > 0 else None,
            "inside": s["p10"] <= value <= s["p90"],
            "n": s.get("n"),
            "lossy_left_out": s.get("lossy_left_out", 0),
            "no_pulse_left_out": s.get("no_pulse_left_out", 0),
        }
    embedding = None
    with_vectors = [t for t in corpus["tracks"] if t.get("embedding")]
    if profile.embedding and with_vectors and len(with_vectors[0]["embedding"]) == len(profile.embedding):
        vectors = _unit(np.asarray([t["embedding"] for t in with_vectors], dtype=float))
        centre = _unit(vectors.mean(axis=0))
        mine = _unit(np.asarray(profile.embedding, dtype=float))
        own = vectors @ centre
        sims = vectors @ mine
        # Tracks equally near (to 12 places) keep the corpus's order, so the list is the same on every platform.
        order = sorted(range(len(sims)), key=lambda i: (-round(float(sims[i]), 12), i))[:nearest]
        embedding = {
            "to_centre": float(mine @ centre),
            "corpus_median": float(np.median(own)),
            "corpus_p10": float(np.percentile(own, 10)),
            "nearest": [{"path": with_vectors[i]["path"], "cosine": float(sims[i])} for i in order],
        }
    return {"corpus_tracks": len(corpus["tracks"]), "measures": measures, "embedding": embedding}
