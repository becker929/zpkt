"""Ways to put a played-live clip on the song's grid and in tune, all driven by one plan.

The plan is a time map: pairs (source seconds, target beat), increasing in both. It says where each anchor of the
take should land, and is independent of the tool that carries it out:

- `offline_warp` stretches the audio between anchors with Rubber Band (pedalboard.time_stretch, formants kept);
- `live_markers` turns the same map into Live warp markers (Clip.WarpMarker(sample_time, beat_time)), for Live's
  own warp engine to render;
- `varispeed` resamples instead (tempo and pitch move together): the control a validator must catch.

Two plans: `beat_map` (the take's own beats onto the grid's beats: tempo and drift, the feel inside a beat kept) and
`grid_map` (each note start, read off the beat map, onto its nearest sixteenth: a hard quantize). `segment_warp`
renders a plan exactly, one segment at a time. `pitch_curve` gives the
semitone shift per sample that puts each note on its semitone; Rubber Band applies it with formants kept.
"""

from __future__ import annotations

import itertools

import librosa
import numpy as np
import pedalboard

from timeline.features import HOP, STEP, Note

MIN_GAP_S = 0.07  # anchors closer than this are dropped: the stretch between them would be wild
MAX_RATIO = 2.5  # a segment is never stretched or squeezed more than this
BLOCK = 1024  # Rubber Band (pedalboard) takes a new stretch factor once per this many input samples


def beat_map(y: np.ndarray, sr: int, bpm: float) -> tuple[list[tuple[float, float]], float]:
    """The take's tracked beats onto consecutive grid beats. Returns the map and the take's own tempo."""
    tempo, beats = librosa.beat.beat_track(y=y, sr=sr, hop_length=HOP, units="time")
    beats = np.asarray(beats, dtype=float)
    if len(beats) < 2:
        return [], float(np.atleast_1d(tempo)[0])
    own = 60.0 / float(np.median(np.diff(beats)))
    pairs = [(float(t), float(k)) for k, t in enumerate(beats)]
    return _clean(pairs, sr, len(y), bpm), own


def _clean(
    pairs: list[tuple[float, float]], sr: int, n: int, bpm: float, keep_end: bool = True
) -> list[tuple[float, float]]:
    """Drop anchors that go backwards, sit too close, or would ask for a stretch beyond MAX_RATIO."""
    out: list[tuple[float, float]] = []
    for s, b in pairs:
        if out:
            ds, db = s - out[-1][0], (b - out[-1][1]) * 60.0 / bpm
            if ds < MIN_GAP_S or db <= 0 or not (1 / MAX_RATIO <= ds / db <= MAX_RATIO):
                continue
        out.append((s, b))
    return out


def offline_warp(
    y: np.ndarray, sr: int, plan: list[tuple[float, float]], bpm: float, pitch: np.ndarray | None = None
) -> np.ndarray:
    """Render the plan with Rubber Band: the audio before the first anchor and after the last keeps its speed.
    The output starts at the first anchor's beat (so its sample 0 is that beat)."""
    if len(plan) < 2:
        return y.copy()
    spb = 60.0 / bpm
    first = int(plan[0][0] * sr)
    # Rubber Band reads the factor once per BLOCK input samples, so a segment shorter than a block would get the
    # wrong one and the error would add up. Instead each block gets the factor that makes ITS output exactly as
    # long as the time map says (the map is piecewise linear between anchors, and keeps the speed beyond them).
    src = np.array([s for s, _ in plan]) - plan[0][0]
    dst = (np.array([b for _, b in plan]) - plan[0][1]) * spb
    n = len(y) - first
    edges = np.arange(0, n + BLOCK, BLOCK, dtype=np.float64)
    edges[-1] = n
    t = edges / sr
    out_t = np.interp(t, src, dst, left=np.nan, right=np.nan)
    out_t = np.where(t > src[-1], dst[-1] + (t - src[-1]), out_t)  # past the last anchor: speed kept
    factor_body = np.ones(n, dtype=np.float64)
    for j in range(len(edges) - 1):
        a, z = int(edges[j]), int(edges[j + 1])
        d_out = out_t[j + 1] - out_t[j]
        if z > a and d_out > 0:
            factor_body[a:z] = ((z - a) / sr) / d_out
    factor = np.ones(len(y), dtype=np.float64)
    factor[first:] = factor_body
    body = y[first:].astype(np.float32)
    shift = np.zeros(len(body)) if pitch is None else pitch[first:].astype(np.float64)
    out = pedalboard.time_stretch(
        body[np.newaxis, :],
        float(sr),
        stretch_factor=factor[first:],
        pitch_shift_in_semitones=shift,
        high_quality=True,
        transient_mode="crisp",
        preserve_formants=True,
    )
    lead = round((plan[0][1] % 1.0) * spb * sr)  # sample 0 is a beat
    return np.concatenate([np.zeros(lead, np.float32), out[0]])


def live_markers(plan: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The plan as Live warp markers: (sample_time seconds, beat_time beats), beat 0 at the first anchor."""
    if not plan:
        return []
    b0 = plan[0][1]
    return [(round(s, 6), round(b - b0, 6)) for s, b in plan]


def varispeed(y: np.ndarray, sr: int, ratio: float) -> np.ndarray:
    """The control: play it `ratio` times faster by resampling. Tempo and pitch move together."""
    return librosa.resample(y, orig_sr=sr * ratio, target_sr=sr)


def pitch_curve(notes: list[Note], tuning_cents: float, n: int, sr: int, fix_tuning: bool = True) -> np.ndarray:
    """Semitones to shift at each sample: each note by minus its cents off the semitone (and the clip's tuning
    offset, with `fix_tuning`); between notes the shift holds the last value, so nothing jumps in a gap."""
    curve = np.zeros(n, dtype=np.float64)
    last = 0.0
    k0 = 0
    for nt in notes:
        a, z = int(nt.start * sr), min(n, int(nt.end * sr))
        curve[k0:a] = last
        shift = -(nt.cents + (tuning_cents if fix_tuning else 0.0)) / 100.0
        curve[a:z] = shift
        last, k0 = shift, z
    curve[k0:] = last
    return curve


def segment_warp(
    y: np.ndarray,
    sr: int,
    plan: list[tuple[float, float]],
    bpm: float,
    pitch: np.ndarray | None = None,
    fade_ms: float = 5.0,
) -> np.ndarray:
    """The plan rendered one segment at a time: each span between anchors is stretched with one constant factor to
    exactly its target length, and the spans are joined with short crossfades. Anchors sit just before note starts
    (backtracked onsets), so the joins fall in the quiet before a transient. Exact where `offline_warp` is not."""
    if len(plan) < 2:
        return y.copy()
    spb = 60.0 / bpm
    fade = int(fade_ms / 1000 * sr)
    pieces = []
    anchors = [*plan, (len(y) / sr, None)]
    for (s0, b0), (s1, b1) in itertools.pairwise(anchors):
        a, z = round(s0 * sr), round(s1 * sr)
        seg = y[a : z + fade].astype(np.float32)
        want = (
            (round((b1 - plan[0][1]) * spb * sr) - round((b0 - plan[0][1]) * spb * sr)) if b1 is not None else (z - a)
        )
        if len(seg) < 64 or want <= 0:
            continue
        shift = 0.0 if pitch is None else float(np.median(pitch[a:z])) if z > a else 0.0
        factor = (z - a) / want
        if abs(factor - 1) < 1e-4 and shift == 0.0:
            out = seg
        else:
            out = pedalboard.time_stretch(
                seg[np.newaxis, :],
                float(sr),
                stretch_factor=factor,
                pitch_shift_in_semitones=shift,
                high_quality=True,
                transient_mode="crisp",
                preserve_formants=True,
            )[0]
        pieces.append((out, want))
    total = sum(w for _, w in pieces) + fade
    buf = np.zeros(total, dtype=np.float32)
    pos = 0
    ramp = np.linspace(0, 1, fade, dtype=np.float32) if fade else np.zeros(0, np.float32)
    for k, (out, want) in enumerate(pieces):
        body = out[: want + fade]
        if len(body) < want + fade:
            body = np.pad(body, (0, want + fade - len(body)))
        body = body.copy()
        if k > 0 and fade:
            body[:fade] *= ramp
        if fade:
            body[want:] *= ramp[::-1][: len(body) - want]
        buf[pos : pos + len(body)] += body
        pos += want
    lead = round((plan[0][1] % 1.0) * spb * sr)  # sample 0 is a beat: pad up to the first anchor's sixteenth
    return np.concatenate([np.zeros(lead, np.float32), buf[:pos]])


def grid_map(starts: list[float], beats_plan: list[tuple[float, float]], bpm: float) -> list[tuple[float, float]]:
    """Warp and quantize together: each note start's position in beats, read off the beat map (the take's own beats
    = whole beats, straight lines between and beyond them), rounded to the nearest sixteenth. Starts that land on
    one sixteenth keep the one nearest it. The take's tempo, its drift and its loose starts all go in one map."""
    if len(beats_plan) < 2:
        return []
    src = np.array([s for s, _ in beats_plan])
    dst = np.array([b for _, b in beats_plan])
    slope0 = (dst[1] - dst[0]) / (src[1] - src[0])
    slope1 = (dst[-1] - dst[-2]) / (src[-1] - src[-2])
    chosen: dict[int, tuple[float, float]] = {}
    for s in starts:
        b = (
            np.interp(s, src, dst)
            if src[0] <= s <= src[-1]
            else (dst[0] + (s - src[0]) * slope0 if s < src[0] else dst[-1] + (s - src[-1]) * slope1)
        )
        k = round(b * STEP)
        err = abs(b * STEP - k)
        if k >= 0 and (k not in chosen or err < chosen[k][1]):
            chosen[k] = (s, err)
    pairs = sorted((s, k / STEP) for k, (s, _) in chosen.items())
    return _clean(pairs, 1, 0, bpm)


def slice_shift(
    y: np.ndarray, sr: int, plan: list[tuple[float, float]], bpm: float, fade_ms: float = 5.0
) -> np.ndarray:
    """No stretching at all: each slice between anchors is moved to its anchor's beat and played at its own speed.
    A slice longer than its new place is cut (with a fade); a shorter one leaves a short gap."""
    if len(plan) < 2:
        return y.copy()
    spb = 60.0 / bpm
    fade = int(fade_ms / 1000 * sr)
    b0 = plan[0][1]
    ends = [*plan[1:], (len(y) / sr, None)]
    total = round((plan[-1][1] - b0) * spb * sr) + (len(y) - round(plan[-1][0] * sr)) + fade
    buf = np.zeros(total, np.float32)
    for (s, b), (s1, b1) in zip(plan, ends, strict=True):
        a, z = round(s * sr), round(s1 * sr)
        at = round((b - b0) * spb * sr)
        room = (round((b1 - b0) * spb * sr) - at) if b1 is not None else (z - a)
        n = min(z - a, room)
        piece = y[a : a + n + fade].astype(np.float32).copy()
        if fade and len(piece) > fade:
            piece[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
        buf[at : at + len(piece)] += piece[: max(0, len(buf) - at)]
    lead = round((b0 % 1.0) * spb * sr)
    return np.concatenate([np.zeros(lead, np.float32), buf])


def world_tune(y: np.ndarray, sr: int, notes: list[Note], tuning_cents: float) -> np.ndarray:
    """Each note to its semitone with the WORLD vocoder: f0 moved, the spectral envelope (formants) untouched."""
    import pyworld as pw

    x = y.astype(np.float64)
    f0, t = pw.harvest(x, sr, frame_period=5.0)
    sp = pw.cheaptrick(x, f0, t, sr)
    ap = pw.d4c(x, f0, t, sr)
    shift = pitch_curve(notes, tuning_cents, len(y), sr)
    k = np.clip((t * sr).astype(int), 0, len(y) - 1)
    f0 = f0 * 2.0 ** (shift[k] / 12.0)
    return pw.synthesize(f0, sp, ap, sr, frame_period=5.0).astype(np.float32)
