"""Chops: a voice cut into words and set on the grid at its own speed and pitch (Anthony, 15 December 2026, round 0
of HW003's voice: "They should be chopped not stretched").

The words come from `lane.words` (zpkt.audio.words): a lane's regions, end to end, each a word or the sound between
words ("…"). These functions are offline and pure: they take regions (zpkt.ableton_live.lane) and give regions, which
`lane.put` makes into clips. Nothing is stretched; a word longer than its place is cut, with a short fade.

    words = chop.words(regions)                          # the words in order, pieces of one word joined
    placed = chop.on_grid(words, grid=0.5, at=0.0, tempo=153)   # each word at the nearest grid point, in order
    placed = chop.in_steps(words, every=1.0, at=0.0, tempo=153) # one word per step, in order
    placed = chop.pattern(words, steps, grid=0.25, at=0.0, tempo=153)  # chosen words at chosen steps
    placed = chop.phrases_on_grid(regions, grid=1.0, at=0.0, tempo=153)  # whole phrases, each start on the grid

Beats are the song's; seconds are the sound's.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from typing import Any

GAP = "…"
FADE_IN_S = 0.002
FADE_OUT_S = 0.006
JOIN_S = 1e-6
SPACE_S = 0.001  # a chop stops this much before the next: Live's length of a short unwarped clip runs ~2e-5 beats
#                 over its file's, and a clip ending on the next one's start cut that one's start (measured, 15 Dec 2026)


def words(regions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The word regions in lane order, with the sound between words left out and the pieces of one word (a word cut
    by an older slice's edge: same name, end to end in the same source) joined into one."""
    out: list[dict[str, Any]] = []
    for r in sorted(regions, key=lambda r: float(r["at"])):
        name = str(r.get("name") or "").strip()
        if not name or name == GAP:
            continue
        last = out[-1] if out else None
        if (
            last is not None
            and last["name"] == name
            and last["source"] == r["source"]
            and abs(float(last["out"]) - float(r["in"])) <= JOIN_S
        ):
            last["out"] = float(r["out"])
            continue
        out.append({**r, "name": name, "in": float(r["in"]), "out": float(r["out"])})
    return out


def _place(word: Mapping[str, Any], at: float, room_beats: float | None, tempo: float) -> dict[str, Any]:
    """`word` at beat `at`, unwarped, cut to `room_beats` when it is longer, with short fades."""
    seconds = float(word["out"]) - float(word["in"])
    if room_beats is not None:
        seconds = min(seconds, room_beats * 60.0 / tempo)
    fo = min(FADE_OUT_S, seconds / 4)
    return {
        **word,
        "at": float(at),
        "out": float(word["in"]) + seconds,
        "bpm": None,
        "fade_in": min(FADE_IN_S, seconds / 4),
        "fade_out": fo,
    }


def _cut_to_next(placed: list[dict[str, Any]], tempo: float, until: float | None) -> list[dict[str, Any]]:
    """Each placed word ends where the next begins (or at `until`): a chop never overlaps the next one."""
    out = []
    for i, r in enumerate(placed):
        nxt = placed[i + 1]["at"] if i + 1 < len(placed) else until
        room = None if nxt is None else nxt - r["at"] - SPACE_S * tempo / 60.0
        out.append(_place(r, r["at"], room, tempo))
    return out


def on_grid(
    ws: Sequence[Mapping[str, Any]], grid: float, at: float, tempo: float, until: float | None = None
) -> list[dict[str, Any]]:
    """Each word moved to the grid point (every `grid` beats from beat `at`) nearest its own start, in order: two
    words on one point push the later one to the next free point. Words then end where the next begins."""
    if grid <= 0:
        raise ValueError("'grid' is a length in beats above 0")
    placed: list[dict[str, Any]] = []
    for w in ws:
        k = round((float(w["at"]) - at) / grid)
        if placed:
            k = max(k, round((placed[-1]["at"] - at) / grid) + 1)
        start = at + max(k, 0) * grid
        if until is not None and start >= until:
            break
        placed.append({**w, "at": start})
    return _cut_to_next(placed, tempo, until)


def in_steps(
    ws: Sequence[Mapping[str, Any]], every: float, at: float, tempo: float, until: float | None = None
) -> list[dict[str, Any]]:
    """The words in order, one every `every` beats from beat `at`, each cut to its step."""
    if every <= 0:
        raise ValueError("'every' is a length in beats above 0")
    placed = []
    for i, w in enumerate(ws):
        start = at + i * every
        if until is not None and start >= until:
            break
        placed.append({**w, "at": start})
    return _cut_to_next(placed, tempo, until)


def after_each(
    ws: Sequence[Mapping[str, Any]], at: float, tempo: float, grid: float = 1.0, pad_s: float = 0.0
) -> list[dict[str, Any]]:
    """The words in order, each whole, each starting on the first grid point (every `grid` beats from beat `at`) at
    or after the end of the one before (Anthony, 17 December 2026: "putting every word at the next beat after the
    last sound finishes"). No word is cut and none overlap. `pad_s` widens each word on both sides first (his ear,
    round 12: an aligner's cut sits in the middle of the transient, 10 ms more on either side fixes it)."""
    if grid <= 0:
        raise ValueError("'grid' is a length in beats above 0")
    out: list[dict[str, Any]] = []
    k = 0
    for w in ws:
        wide = {**w, "in": max(0.0, float(w["in"]) - pad_s), "out": float(w["out"]) + pad_s}
        placed = _place(wide, at + k * grid, None, tempo)
        out.append(placed)
        beats = (float(placed["out"]) - float(placed["in"])) * tempo / 60.0
        k += max(1, math.ceil(beats / grid - 1e-6))
    return out


def pattern(
    ws: Sequence[Mapping[str, Any]],
    steps: Sequence[str | None],
    grid: float,
    at: float,
    tempo: float,
    repeat: int = 1,
) -> list[dict[str, Any]]:
    """Words by name at steps: `steps[i]` (a word's name, or None for a rest) at beat `at + i * grid`, the whole
    pattern `repeat` times. A name takes the first word of that name; each word is cut where the next step that
    plays begins (rests let it ring), and the last at the pattern's end."""
    if grid <= 0 or repeat < 1:
        raise ValueError("'grid' is above 0 and 'repeat' at least 1")
    by_name: dict[str, Mapping[str, Any]] = {}
    for w in ws:
        by_name.setdefault(str(w["name"]).lower(), w)
    missing = sorted({s for s in steps if s is not None and s.lower() not in by_name})
    if missing:
        raise ValueError(f"no word {', '.join(map(repr, missing))} among the words")
    span = len(steps) * grid
    placed = [
        {**by_name[s.lower()], "at": at + n * span + i * grid}
        for n in range(repeat)
        for i, s in enumerate(steps)
        if s is not None
    ]
    return _cut_to_next(placed, tempo, at + repeat * span)


def phrases(
    regions: Sequence[Mapping[str, Any]], gap_s: float = 0.15, starts: Collection[float] = ()
) -> list[list[dict[str, Any]]]:
    """The words in phrases: a phrase ends at the sound between words ("…"), where the next word starts more than
    `gap_s` seconds of the source after this one ends, or comes from another source, and a new one starts at each
    word whose start in the source is one of `starts` (seconds, to 1 ms): the sung lines, where a legato take has no
    pause between them (HW003's SiSi take: the speech to text writes "Baby" at each line's start)."""
    out: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    marks = [float(x) for x in starts]
    for r in sorted(regions, key=lambda r: float(r["at"])):
        name = str(r.get("name") or "").strip()
        if not name or name == GAP:
            if current:
                out.append(current)
                current = []
            continue
        if current and (
            r["source"] != current[-1]["source"]
            or float(r["in"]) - float(current[-1]["out"]) > gap_s
            or any(abs(float(r["in"]) - m) < 1e-3 for m in marks)
        ):
            out.append(current)
            current = []
        current.append({**r, "name": name, "in": float(r["in"]), "out": float(r["out"])})
    if current:
        out.append(current)
    return out


def phrases_on_grid(
    regions: Sequence[Mapping[str, Any]],
    grid: float,
    at: float,
    tempo: float,
    until: float | None = None,
    gap_s: float = 0.15,
    starts: Collection[float] = (),
) -> list[dict[str, Any]]:
    """Whole phrases at their own timing (Anthony, 15 December 2026: "We need to get this on a grid. I don't want
    stuttering"): each phrase's first word moves to the grid point nearest it, the phrase's other words keep their
    places after it, and a phrase ends before the next one starts. Inside a phrase nothing is cut; it plays as one
    piece of the take."""
    if grid <= 0:
        raise ValueError("'grid' is a length in beats above 0")
    beat_s = 60.0 / tempo
    placed: list[dict[str, Any]] = []
    last_k: int | None = None
    for ph in phrases(regions, gap_s, starts):
        first = float(ph[0]["at"])
        k = round((first - at) / grid)
        if last_k is not None:
            k = max(k, last_k + 1)
        start = at + max(k, 0) * grid
        if until is not None and start >= until:
            break
        last_k = k
        # one region from the first word's start to the last one's end: the take as it is, no seams
        piece = {**ph[0], "name": " ".join(w["name"] for w in ph), "out": float(ph[-1]["out"]), "at": start}
        if placed:
            prev = placed[-1]
            room = start - prev["at"] - SPACE_S / beat_s
            longest = room * beat_s
            if prev["out"] - prev["in"] > longest:
                placed[-1] = _place(prev, prev["at"], room, tempo)
        placed.append({**piece, "bpm": None, "fade_in": FADE_IN_S, "fade_out": FADE_OUT_S})
    if placed and until is not None:
        last = placed[-1]
        room = until - last["at"]
        if (last["out"] - last["in"]) / beat_s > room:
            placed[-1] = _place(last, last["at"], room, tempo)
    return placed


def words_from(
    found: Mapping[str, Any], lane_sound: Mapping[str, Any], a: float, b: float, pre_s: float = 0.0
) -> list[dict[str, Any]]:
    """The words of a take that start between `a` and `b` seconds, straight from what zpkt.audio.words found in it
    (`found`: its {"words": [{"word", "cut", "end", "stt"}, ...]}), not from a lane's clips: a word an older slice
    cut in two comes whole (HW003's first "Baby" started 0.1 s into the word, 15 December 2026). Each runs from its
    onset (`cut`, less `pre_s` to catch a soft consonant) to the next word's onset. `lane_sound` is one of the
    lane's regions of that take, whose other values (source, gain, colour ...) the words take. Their "at" is their
    place in the take, in seconds, for the functions above to order them by."""
    ws = [w for w in found["words"] if not w.get("gap")]
    out = []
    for i, w in enumerate(ws):
        start = float(w["cut"])
        if not a <= start < b:
            continue
        end = float(ws[i + 1]["cut"]) if i + 1 < len(ws) else float(w["end"])
        out.append({**lane_sound, "name": str(w["word"]).lower(), "in": max(0.0, start - pre_s), "out": end,
                    "at": start})  # fmt: skip
    return out


def sung_grid(
    starts: Sequence[float], tempos: tuple[float, float] = (140.0, 170.0), grid: float = 0.5
) -> tuple[float, list[float | None]]:
    """The grid a sung line was sung on, and each word start's place on it: (the sung tempo, a beat for each start,
    the first on 0). The tempo within `tempos` is the one at which the starts lie nearest to points every `grid`
    beats. A start that would share a point with the one before it gets None: it rides between its neighbours.
    For warp markers on a whole clip: the words keep their rhythm and none is stretched far."""
    if len(starts) < 2 or grid <= 0:
        raise ValueError("sung_grid wants two or more starts and a grid above 0")
    best: tuple[float, float, float] | None = None
    steps = int((tempos[1] - tempos[0]) / 0.25) + 1
    for i in range(steps):
        tempo = tempos[0] + i * 0.25
        turns = [s * tempo / 60.0 / grid * 2 * math.pi for s in starts]
        phase = math.atan2(sum(math.sin(t) for t in turns), sum(math.cos(t) for t in turns))
        cost = sum(1 - math.cos(t - phase) for t in turns)
        if best is None or cost < best[0]:
            best = (cost, tempo, phase / (2 * math.pi) * grid)
    assert best is not None
    _, tempo, shift = best
    points = [round((s * tempo / 60.0 - shift) / grid) for s in starts]
    out: list[float | None] = []
    last: int | None = None
    for p in points:
        out.append(None if last is not None and p <= last else (p - points[0]) * grid)
        last = p if last is None else max(last, p)
    return tempo, out
