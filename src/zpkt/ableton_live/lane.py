"""One collage lane as a list of regions, and the clips Live needs to play them (Anthony, 7 December 2026: "I need an
audio lane editor": split under the playhead, drag within the lane, silence between clips, overlapping clips
crossfade, each clip its own gain, over unity too, and its own fades).

    regions = lane.regions_of(clips, tempo, folder)   # the lane's clips (collage.read) as regions
    regions = lane.check(asked, sources, tempo)        # regions a page sent, checked and in order
    pieces = lane.plan(regions, tempo, folder)         # the clips that play them: files cut and mixed here
    collage.put_lane(live, track, pieces)              # the lane holds exactly those clips (one call to Live)

A region is a part of a sound placed on the lane: {"id", "source", "in", "out" (seconds into the source),
"reversed", "at" (its start in beats), "bpm" (the tempo Live warps it as; None: unwarped, so it plays at the song's
tempo), "mode" (Live's warp mode by name), "gain_db" (Live's clip gain: -70 to +24 dB), "fade_in", "fade_out"
(seconds), "name", "color" ("#rrggbb"), "muted", "seconds" (the source's length)}. Its id is its sound: source, in,
out and reversed, so a move, a gain or a fade keeps it.

Regions may overlap; clips on one Live track cannot (Live cuts the clip that was there). So each run of regions
that overlap one another plays as one clip:

- one region with nothing over it: a clip of its prepared file (collage.prepare: the source itself when it is not
  cut, or cut and faded with a sidecar), as the collage has always played it, Live's clip gain its gain;
- regions that overlap: one clip of them mixed here, from the first one's start to the last one's end, each with
  its own gain and fades and an equal-power crossfade over each overlap (the earlier one out, the later one in; a
  region wholly inside another is laid over it with no crossfade), written as 32-bit float so a gain over unity
  does not clip, at 0 dB in Live.

Live warps a new clip only when its file is long enough (about 1.2 s, measured), and switching warping on may stop
Live with a question, so a warped clip shorter than WARP_MIN_S grows into the silence beside it: its file is one
of the lane's own, with silence after (or before) the region; with no room beside it, it joins the clip it touches
at the same tempo, both in one file.

A lane file is named by the SHA-1 of what it holds, with a sidecar `{"lane": {"mix", "parts": [{"region", "from"
(seconds into the region where the file starts; below 0 when the region starts later in the file)}]}}`, so
`regions_of` reads the regions back from Live's clips and nothing else needs keeping: undo, versions and a reopened
set read the same.

What is mixed here is never stretched: regions mixed in one clip must play at one tempo (the same bpm, or both
unwarped) and share a sample rate, since Live warps the mixed clip as one. Regions at two tempos refuse to overlap
(Unmixable): a crossfade of them would need a time-stretch outside Live (contrib/docs/sound.md).

A MIDI lane (Anthony, 10 December 2026: "MIDI also needs to be default collage") has regions too, so the page
drags, splits, copies and deletes them as it does sounds: a region is a part of one of the lane's MIDI clips, its
"source" ("midi:" and a hash of what the clip plays), "in" and "out" in seconds at the song's tempo (so the page's
arithmetic is the audio lane's), and "notes" (what it plays, from its start, in beats: [pitch, beat, duration,
velocity, mute]). It has no gain, fades, warp or reverse, and MIDI regions may not overlap: each is one Live clip,
made again from its notes (midi_regions_of, midi_check, midi_plan).

Offline: no Live here. Arrangement view only.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from zpkt.ableton_live import collage

NEAR = 1e-6  # beats: closer than this is the same place
WARP_MIN_S = 1.5  # seconds: the shortest file a warped clip plays (Live warps a new clip from about 1.2 s)
FIT = 0.02  # beats: a clip within this of its whole file's length plays the whole file
GAIN_DB = collage.GAIN_DB
MAX_REGIONS = 200
BPM_RANGE = (20.0, 999.0)  # a region's own warp tempo
RENDER = 2  # how render cuts: a file made by an older one is made again (1 lost a sample at each seam)
MODES = tuple(collage.WARP_MODES)


class Unmixable(ValueError):
    """Regions that overlap but cannot be mixed into one clip: at two tempos, or two sample rates."""


# ---- a region's place -----------------------------------------------------------------------------------------------


def rate(r: Mapping[str, Any], tempo: float) -> float:
    """Beats one second of the region's sound takes on the lane."""
    return float(r["bpm"] or tempo) / 60.0


def beats(r: Mapping[str, Any], tempo: float) -> float:
    return (float(r["out"]) - float(r["in"])) * rate(r, tempo)


def end(r: Mapping[str, Any], tempo: float) -> float:
    return float(r["at"]) + beats(r, tempo)


def sound_id(r: Mapping[str, Any]) -> str:
    said = json.dumps([str(r["source"]), round(float(r["in"]), 4), round(float(r["out"]), 4), bool(r["reversed"])])
    return hashlib.sha1(said.encode(), usedforsecurity=False).hexdigest()[:10]


def with_ids(regions: Iterable[dict[str, Any]], tempo: float) -> list[dict[str, Any]]:
    """The regions in order of their starts, each with its id (a second region of the same sound gets "-2")."""
    out = sorted(regions, key=lambda r: (float(r["at"]), sound_id(r)))
    seen: dict[str, int] = {}
    for r in out:
        base = sound_id(r)
        seen[base] = seen.get(base, 0) + 1
        r["id"] = base if seen[base] == 1 else f"{base}-{seen[base]}"
    return out


# ---- reading the lane -----------------------------------------------------------------------------------------------


def sidecar(file: str, folder: str | os.PathLike[str]) -> dict[str, Any] | None:
    """A lane file's sidecar ("mix", "parts"), or None for any other file."""
    path = Path(file)
    if path.parent != Path(folder):
        return None
    try:
        kept = json.loads(path.with_suffix(".json").read_text())
    except (OSError, ValueError):
        return None
    lane = kept.get("lane") if isinstance(kept, dict) else None
    return lane if isinstance(lane, dict) and isinstance(lane.get("parts"), list) else None


def regions_of(
    clips: Sequence[Mapping[str, Any]], tempo: float, folder: str | os.PathLike[str]
) -> list[dict[str, Any]]:
    """The regions a lane's clips (collage.read's) play. A part or a mix says its regions in its sidecar; any other
    clip is a region of its own, whole (collage.edit_of says what it is cut from). A part's gain, name, colour and
    mute are its Live clip's. ValueError, in words, for a clip trimmed by hand in Live: the lane plays whole files."""
    found: list[dict[str, Any]] = []
    for c in sorted(clips, key=lambda c: float(c["start"])):
        side = sidecar(str(c["file"]), folder)
        live = {
            "gain_db": GAIN_DB[0] if c.get("gain_db") is None else float(c["gain_db"]),
            "name": str(c.get("name") or ""),
            "color": str(c.get("color") or ""),
            "muted": bool(c.get("muted")),
        }
        if side is None:
            e = collage.edit_of(str(c["file"]), folder)
            r = {
                "source": str(e["source"]),
                "in": float(e["in"]),
                "out": float(e["out"]),
                "reversed": bool(e["reversed"]),
                "fade_in": float(e["fade_in"]),
                "fade_out": float(e["fade_out"]),
                "seconds": e["source_seconds"],
                "at": float(c["start"]),
                "bpm": float(c["bpm"]) if c.get("warping") and c.get("bpm") else None,
                "mode": str(c.get("warp_mode") or "beats"),
                **live,
            }
            _played_part(r, c)
            want = beats(r, tempo)
            if want > 0 and abs(float(c["end"]) - float(c["start"]) - want) > FIT:
                raise ValueError(
                    f"{c.get('name') or 'a clip'} at beat {float(c['start']):g} is trimmed in Live; "
                    "the lane editor plays whole sounds"
                )
            parts = [r]
        else:
            parts = []
            for p in side["parts"]:
                r = dict(p["region"])
                r["at"] = float(c["start"]) - float(p["from"]) * rate(r, tempo)
                if not side.get("mix"):
                    r.update(live)
                parts.append(r)
        for r in parts:
            same = next((f for f in found if sound_id(f) == sound_id(r) and abs(f["at"] - r["at"]) < 1e-3), None)
            if same is None:
                found.append(r)
            elif side is not None and not side.get("mix"):
                same.update(live)  # a part's own clip says its gain, name, colour and mute
    return with_ids(found, tempo)


def _played_part(r: dict[str, Any], c: Mapping[str, Any]) -> None:
    """A clip of a whole file that plays a part of it: Live's loop_start and loop_end of an unwarped clip are
    seconds into the file and say which part plays (measured on Live 12, 3 December 2026), so the region is that
    part. A clip cut this way in Live (HW003's Voices 1 full, 11 December 2026: slices of one 27 s take) is then a
    region like any other; its first edit makes a file of that part, as every cut does."""
    total = float(r["seconds"] or 0.0)
    if c.get("warping") or total <= 0 or r["in"] > 1e-6 or abs(float(r["out"]) - total) > 1e-6:
        return
    lo, hi = float(c.get("loop_start") or 0.0), float(c.get("loop_end") or 0.0)
    if 0.0 <= lo < hi <= total + 1e-6 and (lo > 1e-6 or hi < total - 1e-6):
        r["in"], r["out"] = lo, min(hi, total)


def rev(clips: Sequence[Mapping[str, Any]]) -> str:
    """A short fingerprint of a lane's clips as Live has them: a page's edit of an older lane is refused."""
    said = json.dumps(
        sorted(
            [
                round(float(c["start"]), 5),
                str(c["file"]),
                c.get("gain_db"),
                c.get("bpm"),
                bool(c.get("muted")),
                c.get("notes"),
            ]
            for c in clips
        )
    )
    return hashlib.sha1(said.encode(), usedforsecurity=False).hexdigest()[:12]


# ---- what a page sends ----------------------------------------------------------------------------------------------


def _num(r: Mapping[str, Any], key: str, low: float, high: float) -> float:
    v = r.get(key)
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) or not low <= v <= high:
        raise ValueError(f"{key!r} is a number from {low:g} to {high:g}, not {v!r}")
    return float(v)


def _bpm(own: object, known: object) -> float | None:
    """The tempo a checked region plays at: its own when it names one, else its sound's (`known`). A region's own
    tempo warps that part of the sound on its own (Anthony, 15 December 2026, the voice slices of HW003: a part of a
    long recording stretched to the bar). Within 1e-3 BPM of the sound's it is the region's own number: Live reads a
    warp's tempo back with noise in the sixth decimal, and the clips of one sound differ by it."""
    if own is not None and (isinstance(own, bool) or not isinstance(own, (int, float))):
        raise ValueError(f"'bpm' is a tempo or null, not {own!r}")
    if isinstance(own, (int, float)):
        if not BPM_RANGE[0] <= float(own) <= BPM_RANGE[1]:
            raise ValueError(f"'bpm' is a tempo from {BPM_RANGE[0]:g} to {BPM_RANGE[1]:g}, not {own!r}")
        return float(own)
    return None if known is None else float(known)  # type: ignore[arg-type]


def _mode(own: object, known: object) -> str:
    """A region's warp mode: its own when it names one of Live's (collage.WARP_MODES), else its sound's."""
    if own is None:
        return str(known or "beats")
    if own not in collage.WARP_MODES:
        raise ValueError(f"'mode' is one of {', '.join(collage.WARP_MODES)}, not {own!r}")
    return str(own)


def check(asked: object, sources: Mapping[str, Mapping[str, Any]], tempo: float) -> list[dict[str, Any]]:
    """Regions a page sent, checked: each plays one of `sources` (the lane's own sounds, by file: {"seconds", and
    the sound's own "bpm" and "mode", which a region may set for itself}), with numbers that fit it. ValueError in
    words."""
    if not isinstance(asked, list) or len(asked) > MAX_REGIONS:
        raise ValueError(f"'regions' is a list of at most {MAX_REGIONS} regions")
    out = []
    for r in asked:
        if not isinstance(r, dict):
            raise ValueError("a region is an object")
        source = r.get("source")
        if not isinstance(source, str) or source not in sources:
            raise ValueError("a region plays one of the lane's own sounds")
        known = sources[source]
        total = float(known.get("seconds") or 0.0)
        if total <= 0:
            raise ValueError(f"{Path(source).name} could not be read")
        r_in, r_out = _num(r, "in", 0.0, total), _num(r, "out", 0.0, total + 1e-6)
        if r_out - r_in < collage.MIN_SECONDS - 1e-9:
            raise ValueError(f"a region is at least {collage.MIN_SECONDS:g} s of its sound")
        length = r_out - r_in
        fi, fo = _num(r, "fade_in", 0.0, length), _num(r, "fade_out", 0.0, length)
        if fi + fo > length + 1e-6:
            raise ValueError(f"the fades ({fi:g} s and {fo:g} s) are longer than the region ({length:g} s)")
        if not isinstance(r.get("reversed", False), bool):
            raise ValueError("'reversed' is true or false")
        out.append(
            {
                "source": source,
                "in": r_in,
                "out": min(r_out, total),
                "reversed": bool(r.get("reversed", False)),
                "at": _num(r, "at", 0.0, 1e6),
                "bpm": _bpm(r.get("bpm"), known.get("bpm")),
                "mode": _mode(r.get("mode"), known.get("mode")),
                "gain_db": _num(r, "gain_db", *GAIN_DB),
                "fade_in": fi,
                "fade_out": fo,
                "name": str(r.get("name") or known.get("name") or "")[:80],
                "color": str(known.get("color") or ""),
                "muted": bool(known.get("muted", False)),
                "seconds": total,
            }
        )
    return with_ids(out, tempo)


# ---- the clips that play the regions --------------------------------------------------------------------------------


def _overlaps(rs: Sequence[Mapping[str, Any]], tempo: float) -> list[dict[str, tuple[float, float] | None]]:
    """Each region's crossfades in beats: "in" over the end of the one before, "out" under the start of the one
    after. A region wholly inside another is laid over it: no crossfade for either."""
    xf: list[dict[str, tuple[float, float] | None]] = [{"in": None, "out": None} for _ in rs]
    for i, a in enumerate(rs):
        for j in range(i + 1, len(rs)):
            b = rs[j]
            s, e = float(b["at"]), min(end(a, tempo), end(b, tempo))
            if e - s <= NEAR or end(a, tempo) > end(b, tempo) + NEAR:
                continue
            for k, side in ((i, "out"), (j, "in")):
                old = xf[k][side]
                if old is None or e - s > old[1] - old[0]:
                    xf[k][side] = (s, e)
    return xf


def _groups(rs: Sequence[Mapping[str, Any]], tempo: float) -> list[list[int]]:
    """The regions in runs that overlap one another (a region that only touches the next one's start is a run of
    its own), in order."""
    out: list[list[int]] = []
    reach = -math.inf
    for i, r in enumerate(rs):
        if out and float(r["at"]) < reach - NEAR:
            out[-1].append(i)
            reach = max(reach, end(r, tempo))
        else:
            out.append([i])
            reach = end(r, tempo)
    return out


def _untouched(r: Mapping[str, Any]) -> bool:
    return (
        r["in"] < 1e-6
        and abs(float(r["out"]) - float(r["seconds"] or 0)) < 1e-6
        and r["fade_in"] < 1e-6
        and r["fade_out"] < 1e-6
        and not r["reversed"]
    )


def _piece(r: Mapping[str, Any], file: str, at: float, gain_db: float | None) -> dict[str, Any]:
    return {
        "file": file,
        "start": round(at, 9),
        "gain_db": r["gain_db"] if gain_db is None else gain_db,
        "warping": r["bpm"] is not None,
        "bpm": r["bpm"],
        "warp_mode": collage.WARP_MODES.get(str(r["mode"]), 0),
        "name": str(r["name"]),
        "color": int(str(r["color"])[1:], 16) if str(r["color"]).startswith("#") else 0,
        "muted": bool(r["muted"]),
    }


def plan(regions: Sequence[Mapping[str, Any]], tempo: float, folder: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """The clips that play `regions` (as `check` gives them) on one lane, in order, none over another: {"file",
    "start", "gain_db", "warping", "bpm", "warp_mode" (Live's number), "name", "color" (a number), "muted"}. The
    files are written to `folder` (kept by what they hold). Unmixable for regions that overlap at two tempos, and
    for a warped clip too short for Live to warp with no room beside it to grow into."""
    rs = sorted(regions, key=lambda r: (float(r["at"]), str(r.get("id", ""))))
    xf = _overlaps(rs, tempo)
    runs: list[tuple[list[float], list[int]]] = []
    for on in _groups(rs, tempo):
        first = rs[on[0]]
        for i in on[1:]:
            if not _same_tempo(rs[i], first):
                raise Unmixable(
                    f"{_who(first)} and {_who(rs[i])} play at two tempos "
                    f"({_tempo(first, tempo)} and {_tempo(rs[i], tempo)}), so Live cannot play their crossfade as "
                    "one clip: keep them apart"
                )
        runs.append(([min(float(rs[i]["at"]) for i in on), max(end(rs[i], tempo) for i in on)], on))
    # Live warps a new clip only when its file is long enough (measured on Live 12, 7 December 2026: 1.15 s came
    # unwarped, 1.2 s warped, whatever the sound), and warping one switched on may ask a question at Live's screen.
    # A warped run that short grows into the silence after it, else before it, by silence in its file; with no room,
    # it joins the clip beside it at the same tempo (one file of both).
    k = 0
    while k < len(runs):
        run, on = runs[k]
        r = rs[on[0]]
        r8 = rate(r, tempo)
        short = (WARP_MIN_S - (run[1] - run[0]) / r8) * r8 if r["bpm"] is not None else 0.0
        if short <= 1e-9:
            k += 1
            continue
        after = (runs[k + 1][0][0] if k + 1 < len(runs) else math.inf) - run[1]
        before = run[0] - (runs[k - 1][0][1] if k else 0.0)
        if after + before >= short - 1e-9:
            grow = min(short, max(0.0, after))
            run[1] += grow
            run[0] -= short - grow
            k += 1
            continue
        j = next((j for j in (k + 1, k - 1) if 0 <= j < len(runs) and _same_tempo(rs[runs[j][1][0]], r)), None)
        if j is None:
            raise Unmixable(
                f"{_who(r)} would be {(run[1] - run[0]) / r8:.2f} s long with no room beside it: Live warps only "
                f"sounds of {WARP_MIN_S:g} s or more, so leave a gap after it or make it longer"
            )
        lo, hi = min(k, j), max(k, j)
        joined = sorted(runs[lo][1] + runs[hi][1], key=lambda i: float(rs[i]["at"]))
        runs[lo : hi + 1] = [([min(runs[lo][0][0], runs[hi][0][0]), max(runs[lo][0][1], runs[hi][0][1])], joined)]
        k = lo
    pieces = []
    for (a, b), on in runs:
        r = rs[on[0]]
        whole = len(on) == 1 and abs(a - float(r["at"])) <= NEAR and abs(b - end(r, tempo)) <= NEAR
        if whole and _untouched(r):
            pieces.append(_piece(r, str(r["source"]), a, None))
        elif whole:
            cut = collage.prepare(r["source"], folder, r["in"], r["out"], r["fade_in"], r["fade_out"], r["reversed"])
            pieces.append(_piece(r, str(cut), a, None))
        else:
            pieces.append(_piece(r, str(render(rs, on, xf, a, b, tempo, folder)), a, 0.0 if len(on) > 1 else None))
    return pieces


def _same_tempo(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    if a["bpm"] is None or b["bpm"] is None:
        return a["bpm"] is None and b["bpm"] is None
    return abs(float(a["bpm"]) - float(b["bpm"])) <= 1e-3


def _who(r: Mapping[str, Any]) -> str:
    return repr(str(r["name"]) or Path(str(r["source"])).stem)


def _tempo(r: Mapping[str, Any], tempo: float) -> str:
    return f"{float(r['bpm']):.1f} BPM" if r["bpm"] else f"the song's {tempo:g} BPM"


def render(
    rs: Sequence[Mapping[str, Any]],
    on: Sequence[int],
    xf: Sequence[Mapping[str, tuple[float, float] | None]],
    a: float,
    b: float,
    tempo: float,
    folder: str | os.PathLike[str],
) -> Path:
    """The file that plays the regions `on` from beat `a` to `b`: one region's part (no gain: Live's clip gain is
    its gain), or a mix (each region's gain in it), each region faded and crossfaded as it is there. Kept in
    `folder` by the SHA-1 of what it holds, with its sidecar."""
    import numpy as np
    import soundfile as sf

    mix = len(on) > 1
    first = rs[on[0]]
    r8 = rate(first, tempo)
    infos = {i: sf.info(str(rs[i]["source"])) for i in on}
    sr = int(infos[on[0]].samplerate)
    if any(int(x.samplerate) != sr for x in infos.values()):
        raise Unmixable("the sounds that overlap are at two sample rates, so they cannot be mixed into one clip")
    n = max(1, round((b - a) / r8 * sr))
    seconds = n / sr
    parts: list[dict[str, Any]] = []
    said: list[Any] = []
    for i in on:
        r = rs[i]
        frm = (a - float(r["at"])) / r8  # below 0: the file starts before the region (a run, or room grown into)
        windows: dict[str, tuple[float, float]] = {}
        for edge in ("in", "out"):
            w = xf[i][edge]
            if w is None:
                continue
            u0, u1 = (w[0] - float(r["at"])) / r8, (w[1] - float(r["at"])) / r8
            if u1 > frm and u0 < frm + seconds:  # only a crossfade inside this file changes it
                windows[edge] = (round(u0, 6), round(u1, 6))
        region = {k: r[k] for k in ("source", "in", "out", "reversed", "fade_in", "fade_out", "seconds", "bpm", "mode")}
        if mix:
            region |= {k: r[k] for k in ("gain_db", "name", "color", "muted")}
        mtime = Path(str(r["source"])).stat().st_mtime_ns
        said.append([region, mtime, round(frm, 6), windows])
        parts.append({"region": region, "from": round(frm, 6), "windows": windows})
    key = json.dumps([RENDER, mix, n, said], sort_keys=True)
    name = "lane-" + hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()
    out_dir = Path(folder)
    file, side = out_dir / f"{name}.wav", out_dir / f"{name}.json"
    if file.is_file() and side.is_file():
        return file
    channels = max(int(x.channels) for x in infos.values())
    out = np.zeros((n, channels), dtype="float64")
    t = np.arange(n) / sr
    for p in parts:
        reg: Mapping[str, Any] = p["region"]
        frm = float(p["from"])
        length = float(reg["out"]) - float(reg["in"])
        data, inside = _read(reg, frm, n, sr, channels)
        u = frm + t  # seconds into the region
        env = inside.astype("float64")
        fi, fo = float(reg["fade_in"]), float(reg["fade_out"])
        if fi > 0:
            k = u < fi
            env[k] *= 0.5 - 0.5 * np.cos(np.pi * u[k] / fi)
        if fo > 0:
            k = u > length - fo
            env[k] *= 0.5 + 0.5 * np.cos(np.pi * np.minimum(1.0, (u[k] - (length - fo)) / fo))
        for side_name, (u0, u1) in p["windows"].items():
            x = np.clip((u - u0) / max(u1 - u0, 1e-9), 0.0, 1.0)
            env *= np.sin(0.5 * np.pi * x) if side_name == "in" else np.cos(0.5 * np.pi * x)
        gain = 10.0 ** (float(reg["gain_db"]) / 20.0) if mix and not reg.get("muted") else (0.0 if mix else 1.0)
        out += data * (env * gain)[:, None]
    out_dir.mkdir(parents=True, exist_ok=True)
    src_type = infos[on[0]].subtype
    subtype = "FLOAT" if mix or not sf.check_format("WAV", src_type) else src_type
    part = out_dir / f"{name}.part.wav"
    sf.write(str(part), out, sr, subtype=subtype, format="WAV")
    part.replace(file)
    side.write_text(
        json.dumps(
            {"lane": {"mix": mix, "parts": [{"region": p["region"], "from": p["from"]} for p in parts]}}, indent=1
        )
    )
    return file


def _read(r: Mapping[str, Any], frm: float, n: int, sr: int, channels: int) -> tuple[Any, Any]:
    """`n` samples of the region from `frm` seconds into it, as it plays (backwards when reversed), with silence
    past its ends, in `channels` channels; and which of the `n` samples are inside the region. Samples are counted
    on the source's own grid, so regions cut from one sound end to end meet on the same sample: no gap, no
    doubling."""
    import numpy as np
    import soundfile as sf

    lo, hi = round(float(r["in"]) * sr), round(float(r["out"]) * sr)
    if r["reversed"]:
        top = round((float(r["out"]) - frm) * sr)
        a, b = top - n, top
    else:
        a = round((float(r["in"]) + frm) * sr)
        b = a + n
    ra, rb = max(lo, a), min(hi, b)
    data = np.zeros((n, channels), dtype="float64")
    inside = np.zeros(n, dtype=bool)
    if rb > ra:
        got, _ = sf.read(str(r["source"]), start=ra, stop=rb, dtype="float64", always_2d=True)
        if got.shape[1] < channels:
            got = np.repeat(got[:, :1], channels, axis=1)
        data[ra - a : ra - a + len(got)] = got[:, :channels]
        inside[ra - a : rb - a] = True
    if r["reversed"]:
        return data[::-1].copy(), inside[::-1].copy()
    return data, inside


# ---- MIDI lanes -----------------------------------------------------------------------------------------------------


def _midi_source(c: Mapping[str, Any]) -> str:
    said = json.dumps([round(float(c["end"]) - float(c["start"]), 6), c.get("notes") or []])
    return "midi:" + hashlib.sha1(said.encode(), usedforsecurity=False).hexdigest()[:12]


def notes_between(notes: Sequence[Sequence[Any]], a: float, b: float) -> list[list[Any]]:
    """The notes that start in beats [a, b), moved to start from `a` and cut at `b`."""
    out = []
    for n in notes:
        t = float(n[1])
        if a - NEAR <= t < b - NEAR:
            out.append([int(n[0]), round(max(0.0, t - a), 6), round(min(float(n[2]), b - t), 6), int(n[3]),
                        bool(n[4]) if len(n) > 4 else False])  # fmt: skip
    return out


def midi_regions_of(clips: Sequence[Mapping[str, Any]], tempo: float) -> list[dict[str, Any]]:
    """A MIDI lane's clips (collage.read's) as regions: each clip whole."""
    out = []
    for c in sorted(clips, key=lambda c: float(c["start"])):
        length = float(c["end"]) - float(c["start"])
        seconds = length * 60.0 / tempo
        out.append(
            {
                "midi": True,
                "source": _midi_source(c),
                "in": 0.0,
                "out": seconds,
                "reversed": False,
                "at": float(c["start"]),
                "bpm": None,
                "mode": "beats",
                "gain_db": 0.0,
                "fade_in": 0.0,
                "fade_out": 0.0,
                "name": str(c.get("name") or ""),
                "color": str(c.get("color") or ""),
                "muted": bool(c.get("muted")),
                "seconds": seconds,
                "notes": [list(n) for n in c.get("notes") or []],
            }
        )
    return with_ids(out, tempo)


def midi_sources(regions: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """What a MIDI lane's clips play, by source (midi_regions_of's regions are whole clips)."""
    out: dict[str, dict[str, Any]] = {}
    for r in regions:
        out.setdefault(str(r["source"]), {k: r[k] for k in ("seconds", "notes", "name", "color", "muted")})
    return out


def midi_check(asked: object, sources: Mapping[str, Mapping[str, Any]], tempo: float) -> list[dict[str, Any]]:
    """MIDI regions a page sent, checked: each a part of one of the lane's own clips (`sources`), its notes cut from
    that clip's. Gain, fades and reverse are not a MIDI region's: they are taken as none. ValueError in words."""
    if not isinstance(asked, list) or len(asked) > MAX_REGIONS:
        raise ValueError(f"'regions' is a list of at most {MAX_REGIONS} regions")
    out = []
    per_s = tempo / 60.0
    for r in asked:
        if not isinstance(r, dict):
            raise ValueError("a region is an object")
        source = r.get("source")
        if not isinstance(source, str) or source not in sources:
            raise ValueError("a region plays one of the lane's own clips")
        known = sources[source]
        total = float(known["seconds"])
        r_in, r_out = _num(r, "in", 0.0, total), _num(r, "out", 0.0, total + 1e-6)
        if r_out - r_in < collage.MIN_SECONDS - 1e-9:
            raise ValueError(f"a region is at least {collage.MIN_SECONDS:g} s of its clip")
        r_out = min(r_out, total)
        out.append(
            {
                "midi": True,
                "source": source,
                "in": r_in,
                "out": r_out,
                "reversed": False,
                "at": _num(r, "at", 0.0, 1e6),
                "bpm": None,
                "mode": "beats",
                "gain_db": 0.0,
                "fade_in": 0.0,
                "fade_out": 0.0,
                "name": str(r.get("name") or known.get("name") or "")[:80],
                "color": str(known.get("color") or ""),
                "muted": bool(known.get("muted", False)),
                "seconds": total,
                "notes": notes_between(known["notes"], r_in * per_s, r_out * per_s),
            }
        )
    return with_ids(out, tempo)


def midi_plan(regions: Sequence[Mapping[str, Any]], tempo: float) -> list[dict[str, Any]]:
    """The clips that play MIDI `regions`, in order: {"midi", "start", "end", "notes", "name", "color" (a number),
    "muted"}. Unmixable when two overlap: Live cuts a clip another is laid over, and notes are not crossfaded."""
    rs = sorted(regions, key=lambda r: (float(r["at"]), str(r.get("id", ""))))
    for a, b in itertools.pairwise(rs):
        if float(b["at"]) < end(a, tempo) - 1e-4:
            raise Unmixable(f"{_who(a)} and {_who(b)} overlap: MIDI clips on one lane cannot, so keep them apart")
    return [
        {
            "midi": True,
            "start": round(float(r["at"]), 9),
            "end": round(end(r, tempo), 9),
            "notes": [list(n) for n in r["notes"]],
            "name": str(r["name"]),
            "color": int(str(r["color"])[1:], 16) if str(r["color"]).startswith("#") else 0,
            "muted": bool(r["muted"]),
        }
        for r in rs
    ]
