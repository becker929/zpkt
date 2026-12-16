"""Chops: a voice cut into words and set on the grid at its own speed and pitch (Anthony, 15 December 2026, round 0
of HW003's voice: "They should be chopped not stretched").

The words come from `lane.words` (zpkt.audio.words): a lane's regions, end to end, each a word or the sound between
words ("…"). These functions are offline and pure: they take regions (zpkt.live.lane) and give regions, which
`lane.put` makes into clips. Nothing is stretched; a word longer than its place is cut, with a short fade.

    words = chop.words(regions)                          # the words in order, pieces of one word joined
    placed = chop.on_grid(words, grid=0.5, at=0.0, tempo=153)   # each word at the nearest grid point, in order
    placed = chop.in_steps(words, every=1.0, at=0.0, tempo=153) # one word per step, in order
    placed = chop.pattern(words, steps, grid=0.25, at=0.0, tempo=153)  # chosen words at chosen steps

Beats are the song's; seconds are the sound's.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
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
