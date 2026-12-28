"""Tidying a MIDI clip's notes: what is messy in them, and the moves that clean it (Anthony, 7 December 2026: "The
purpose is to be able to clean up messy midi ... I can see that the timing is strange by inspecting the notation,
talk to agent to update it", then "Build some clean up tools").

Nothing here talks to Live. A note is (pitch, start, length, velocity), with start in beats from the clip's start;
`bar1` is the song's bar the clip starts on, so the words and a `shift`'s bars are the song's.

`look(notes, length, beats_per_bar, bar1)` says what it finds, each as {"kind", "words", "bars", "notes"}:

    off_grid   starts that are not on a 16th
    overlap    a note that runs on past the next onset (in one line, a held note under the next is a fault)
    gap        a note that stops a little (up to GAP_MAX) before the next onset
    short      notes shorter than SHORT: ghost notes
    doubled    two notes of one pitch sounding at once
    shifted    a run of onsets all off the clip's figure by the same amount: a phrase played early or late

The figure is the onsets that repeat: the places in a period (1, 2 or 4 bars) where notes start in a good share of
the periods. A run of two or more onsets in a row that sit the same 16ths away from it, up to half a beat, is a
phrase that drifted; a single note off it, or one further away, is a note of its own.

`apply(notes, ops, length, beats_per_bar, bar1)` runs the moves in order; each says what it did:

    {"op": "quantize", "grid": 0.25, "strength": 1.0, "ends": false}   starts (and ends) to the grid, in beats
    {"op": "legato", "gap": 0.0, "max_gap": 0.5}    each note ends at the next onset: overlaps cut, short gaps closed
    {"op": "align"}                                  the shifted phrases `look` finds, put back on the figure
    {"op": "shift", "bars": [9, 10], "by": -0.25}    the notes that start in those bars, moved by beats
    {"op": "drop_short", "under": 0.125}             ghost notes out
    {"op": "merge_doubled"}                          two notes of one pitch at once become one
    {"op": "velocity", "to": 100} | {"op": "velocity", "even": 0.5}   all to one value, or pulled toward the median

`legato` treats the notes as one line: chords keep together (notes that start together end together), but a pad held
under a melody would be cut at the melody's next note.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from zpkt.ableton_live.steps import note_name

Note = tuple[int, float, float, int]

GRID = 0.25  # a 16th, in beats
TICK = 1 / 960  # what counts as the same time
GAP_MAX = 0.5  # beats: a silence this short before the next onset is a note that stopped early
SHORT = 0.125  # beats: a note shorter than a 32nd is a ghost
SHIFT_MAX = 0.5  # beats: a phrase further off its figure than this is not the figure played late
MIN_LEN = 1 / 32  # beats: no move makes a note shorter
OPS = ("quantize", "legato", "align", "shift", "drop_short", "merge_doubled", "velocity")
MAX_OPS = 12


def _r(x: float) -> float:
    return round(x * 960) / 960


def notes_of(raw: Iterable[Sequence[float]]) -> list[Note]:
    return sorted(((int(p), float(s), float(d), round(v)) for p, s, d, v in raw), key=lambda n: (n[1], n[0]))


def where(beat: float, beats_per_bar: float, bar1: int) -> str:
    """'bar 9 beat 1¼' for a beat of the clip."""
    bar, at = divmod(_r(beat), beats_per_bar)
    b = at + 1
    whole, frac = int(b), b - int(b)
    part = {0.25: "¼", 0.5: "½", 0.75: "¾"}.get(round(frac, 6))
    text = f"{whole}{part}" if part else f"{whole}" if frac < TICK else f"{b:.3f}".rstrip("0")
    return f"bar {int(bar) + bar1} beat {text}"


def _bars(beats: Iterable[float], beats_per_bar: float, bar1: int) -> list[int]:
    got = sorted({int(_r(b) // beats_per_bar) + bar1 for b in beats})
    return [got[0], got[-1]] if got else []


def _amount(beats: float) -> str:
    """0.25 -> 'a 16th', 0.5 -> 'an 8th', else beats."""
    names = {0.125: "a 32nd", 0.25: "a 16th", 0.5: "an 8th", 0.75: "a dotted 8th", 1.0: "a beat"}
    return names.get(round(abs(beats), 6), f"{abs(beats):.2f} beats")


def onsets(notes: Sequence[Note]) -> list[float]:
    out: list[float] = []
    for _, s, _, _ in notes:
        if not out or s - out[-1] > TICK:
            out.append(s)
    return out


def _next_onset(starts: Sequence[float], s: float) -> float | None:
    return next((x for x in starts if x > s + TICK), None)


# ---- the figure, and phrases off it ------------------------------------------------------------------------------


def figure(notes: Sequence[Note], length: float, beats_per_bar: float) -> dict[str, Any] | None:
    """The places where onsets repeat: {"bars": the period, "at": beats into it, "explains": share of onsets there}.
    None when nothing repeats (too few periods, or no place shared by enough of them)."""
    starts = onsets(notes)
    best: dict[str, Any] | None = None
    for bars in (1, 2, 4):
        period = bars * beats_per_bar
        if length < 2 * period - TICK or len(starts) < 4:
            continue
        seen: dict[float, set[int]] = {}
        for s in starts:
            seen.setdefault(_r(s % period), set()).add(int(s // period))
        periods = len({int(s // period) for s in starts})
        need = max(2, math.ceil(0.3 * periods))
        common = sorted(p for p, ks in seen.items() if len(ks) >= need)
        if not common:
            continue
        explains = sum(1 for s in starts if _r(s % period) in common) / len(starts)
        if best is None or explains > best["explains"] + 0.05:
            best = {"bars": bars, "at": common, "explains": round(explains, 2)}
    return best


def off_figure(notes: Sequence[Note], fig: Mapping[str, Any] | None, beats_per_bar: float) -> list[dict[str, Any]]:
    """Runs of two or more onsets in a row that sit the same amount off the figure: {"onsets", "by"} (by > 0 is late)."""
    if not fig:
        return []
    period = fig["bars"] * beats_per_bar
    offs: list[tuple[float, float | None]] = []
    for s in onsets(notes):
        p = s % period
        d = min(((p - c + period / 2) % period - period / 2 for c in fig["at"]), key=abs)
        d = _r(d)
        offs.append((s, d if TICK < abs(d) <= SHIFT_MAX else None))
    runs: list[dict[str, Any]] = []
    k = 0
    while k < len(offs):
        s, d = offs[k]
        j = k
        while d is not None and j + 1 < len(offs):
            nd = offs[j + 1][1]
            if nd is None or abs(nd - d) >= TICK:
                break
            j += 1
        if d is not None and j > k:
            runs.append({"onsets": [offs[i][0] for i in range(k, j + 1)], "by": d})
        k = j + 1
    return runs


# ---- looking -------------------------------------------------------------------------------------------------------


def look(raw: Iterable[Sequence[float]], length: float, beats_per_bar: float = 4.0, bar1: int = 1) -> dict[str, Any]:
    """What is messy in the notes, in words and with where: {"notes", "figure", "findings", "lines"}."""
    notes = notes_of(raw)
    starts = onsets(notes)
    found: list[dict[str, Any]] = []

    def add(kind: str, words: str, at: Sequence[float], count: int) -> None:
        found.append({"kind": kind, "words": words, "bars": _bars(at, beats_per_bar, bar1), "notes": count})

    off = [n for n in notes if abs(n[1] / GRID - round(n[1] / GRID)) * GRID > TICK]
    if off:
        worst = max(abs(n[1] - round(n[1] / GRID) * GRID) for n in off)
        add(
            "off_grid",
            f"{len(off)} notes start off the 16th grid, by up to {worst:.2f} beats",
            [n[1] for n in off],
            len(off),
        )
    over, gaps = [], []
    for n in notes:
        nxt = _next_onset(starts, n[1])
        if nxt is None:
            continue
        end = n[1] + n[2]
        if end > nxt + TICK:
            over.append((n, end - nxt))
        elif TICK < nxt - end <= GAP_MAX:
            gaps.append((n, nxt - end))
    if over:
        worst = max(d for _, d in over)
        add(
            "overlap",
            f"{len(over)} notes run on into the next note, by up to {worst:.2f} beats",
            [n[1] for n, _ in over],
            len(over),
        )
    if gaps:
        worst = max(d for _, d in gaps)
        add(
            "gap",
            f"{len(gaps)} notes stop just short of the next, by up to {worst:.2f} beats",
            [n[1] for n, _ in gaps],
            len(gaps),
        )
    short = [n for n in notes if n[2] < SHORT - TICK]
    if short:
        add("short", f"{len(short)} ghost notes shorter than a 32nd", [n[1] for n in short], len(short))
    doubled = _doubled(notes)
    if doubled:
        add(
            "doubled",
            f"{len(doubled)} notes sound over another of the same pitch",
            [n[1] for n in doubled],
            len(doubled),
        )
    fig = figure(notes, length, beats_per_bar)
    for run in off_figure(notes, fig, beats_per_bar):
        a, z = _bars(run["onsets"], beats_per_bar, bar1)
        span = f"bar {a}" if a == z else f"bars {a}-{z}"
        late = "late" if run["by"] > 0 else "early"
        add(
            "shifted",
            f"{span}: {len(run['onsets'])} onsets {_amount(run['by'])} {late} against the figure",
            run["onsets"],
            len(run["onsets"]),
        )
    return {
        "notes": len(notes),
        "figure": None
        if fig is None
        else {
            **fig,
            "words": f"every {fig['bars']} bar{'s' if fig['bars'] > 1 else ''}, onsets at "
            + ", ".join(where(a, beats_per_bar, 1) for a in fig["at"]),
        },
        "findings": found,
        "lines": [f"{where(s, beats_per_bar, bar1)}  {note_name(p)}  {d:.2f}  v{v}" for p, s, d, v in notes],
    }


def _doubled(notes: Sequence[Note]) -> list[Note]:
    out: list[Note] = []
    by: dict[int, list[Note]] = {}
    for n in notes:
        by.setdefault(n[0], []).append(n)
    for ns in by.values():
        for a, b in itertools.pairwise(ns):
            if a[1] + a[2] > b[1] + TICK:
                out.append(b)
    return out


# ---- the moves -----------------------------------------------------------------------------------------------------


def _num(op: Mapping[str, Any], key: str, default: float, lo: float, hi: float) -> float:
    v = op.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int | float) or not lo <= v <= hi:
        raise ValueError(f'{op.get("op")}: "{key}" is a number from {lo:g} to {hi:g}')
    return float(v)


def check_ops(ops: Any) -> list[dict[str, Any]]:
    """The moves, checked (ValueError says what is wrong)."""
    if not isinstance(ops, list) or not ops:
        raise ValueError('"ops" is a list of moves: [{"op": "legato"}, {"op": "align"}, ...]')
    if len(ops) > MAX_OPS:
        raise ValueError(f"at most {MAX_OPS} moves at once")
    out = []
    for op in ops:
        if not isinstance(op, dict) or op.get("op") not in OPS:
            raise ValueError(f'a move is {{"op": one of {", ".join(OPS)}}}')
        kind = op["op"]
        if kind == "quantize":
            _num(op, "grid", GRID, 1 / 32, 4)
            _num(op, "strength", 1.0, 0, 1)
            if not isinstance(op.get("ends", False), bool):
                raise ValueError('quantize: "ends" is true or false')
        elif kind == "legato":
            _num(op, "gap", 0.0, 0, 1)
            _num(op, "max_gap", GAP_MAX, 0, 16)
        elif kind == "shift":
            bars = op.get("bars")
            if (
                not isinstance(bars, list)
                or len(bars) != 2
                or not all(isinstance(b, int) and not isinstance(b, bool) and b >= 1 for b in bars)
                or bars[0] > bars[1]
            ):
                raise ValueError('shift: "bars" is [first, last], song bars counted from 1')
            _num(op, "by", 0, -16, 16)
        elif kind == "drop_short":
            _num(op, "under", SHORT, 0, 1)
        elif kind == "velocity":
            if ("to" in op) == ("even" in op):
                raise ValueError('velocity: give "to" (1 to 127) or "even" (0 to 1), one of them')
            if "to" in op:
                _num(op, "to", 100, 1, 127)
            else:
                _num(op, "even", 0.5, 0, 1)
        out.append(dict(op))
    return out


def _clean(notes: Iterable[tuple[int, float, float, int]], length: float) -> list[Note]:
    out = []
    for p, s, d, v in notes:
        s = _r(max(0.0, s))
        if s >= length - TICK:
            continue
        e = _r(min(length, s + max(d, MIN_LEN)))
        out.append((p, s, max(MIN_LEN, _r(e - s)), max(1, min(127, round(v)))))
    return sorted(out, key=lambda n: (n[1], n[0]))


def _quantize(notes: list[Note], op: Mapping[str, Any]) -> tuple[list[Note], str]:
    g, k, ends = op.get("grid", GRID), op.get("strength", 1.0), op.get("ends", False)
    out, moved = [], 0
    for p, s, d, v in notes:
        s2 = s + (round(s / g) * g - s) * k
        e = s + d
        if ends:
            e2 = e + (round(e / g) * g - e) * k
            if e2 <= s2 + TICK:  # a note never vanishes: it keeps one step of the grid
                e2 = s2 + g
        else:
            e2 = e + (s2 - s)  # the length is kept
        moved += abs(s2 - s) > TICK or abs(e2 - e) > TICK
        out.append((p, s2, e2 - s2, v))
    return out, f"quantized {moved} notes to {_amount(g)}" + (" (ends too)" if ends else "")


def _legato(notes: list[Note], op: Mapping[str, Any]) -> tuple[list[Note], str]:
    gap, most = op.get("gap", 0.0), op.get("max_gap", GAP_MAX)
    starts = onsets(notes)
    out, cut, closed = [], 0, 0
    for p, s, d, v in notes:
        nxt = _next_onset(starts, s)
        e = s + d
        if nxt is not None:
            to = nxt - gap
            if e > to + TICK:
                e, cut = to, cut + 1
            elif to - e > TICK and to - e <= most:
                e, closed = to, closed + 1
        out.append((p, s, e - s, v))
    return out, f"legato: {cut} overlaps cut, {closed} gaps closed"


def _shift(notes: list[Note], first: float, last: float, by: float) -> tuple[list[Note], int]:
    out, n = [], 0
    for p, s, d, v in notes:
        if first - TICK <= s < last - TICK:
            out.append((p, s + by, d, v))
            n += 1
        else:
            out.append((p, s, d, v))
    return out, n


def _align(notes: list[Note], length: float, beats_per_bar: float, bar1: int) -> tuple[list[Note], str]:
    runs = off_figure(notes, figure(notes, length, beats_per_bar), beats_per_bar)
    if not runs:
        return notes, "align: every phrase is on the figure"
    back = {}
    for run in runs:
        for s in run["onsets"]:
            back[_r(s)] = run["by"]
    out = [(p, s - back.get(_r(s), 0.0), d, v) for p, s, d, v in notes]
    words = "; ".join(
        f"{where(r['onsets'][0], beats_per_bar, bar1).split(' beat')[0]} {_amount(r['by'])} {'earlier' if r['by'] > 0 else 'later'}"
        for r in runs
    )
    return out, f"aligned {len(runs)} phrases to the figure ({words})"


def _merge(notes: list[Note]) -> tuple[list[Note], str]:
    by: dict[int, list[list[Any]]] = {}
    merged = 0
    for p, s, d, v in notes:
        row = by.setdefault(p, [])
        if row and row[-1][1] + row[-1][2] > s + TICK:
            last = row[-1]
            last[2] = max(last[1] + last[2], s + d) - last[1]
            last[3] = max(last[3], v)
            merged += 1
        else:
            row.append([p, s, d, v])
    out: list[Note] = [(int(n[0]), float(n[1]), float(n[2]), int(n[3])) for ns in by.values() for n in ns]
    return out, f"merged {merged} doubled notes"


def apply(
    raw: Iterable[Sequence[float]],
    ops: Sequence[Mapping[str, Any]],
    length: float,
    beats_per_bar: float = 4.0,
    bar1: int = 1,
) -> tuple[list[Note], list[str]]:
    """The notes after the moves, in order, and a few words per move. Notes stay inside the clip."""
    notes = notes_of(raw)
    said = []
    for op in check_ops(list(ops)):
        kind = op["op"]
        if kind == "quantize":
            notes, words = _quantize(notes, op)
        elif kind == "legato":
            notes, words = _legato(notes, op)
        elif kind == "align":
            notes, words = _align(notes, length, beats_per_bar, bar1)
        elif kind == "shift":
            a, z = op["bars"]
            first, last = (a - bar1) * beats_per_bar, (z - bar1 + 1) * beats_per_bar
            notes, n = _shift(notes, first, last, op["by"])
            words = f"moved {n} notes of bars {a}-{z} {_amount(op['by'])} {'later' if op['by'] > 0 else 'earlier'}"
        elif kind == "drop_short":
            under = op.get("under", SHORT)
            kept = [n for n in notes if n[2] >= under - TICK]
            words = f"dropped {len(notes) - len(kept)} notes shorter than {under:g} beats"
            notes = kept
        elif kind == "merge_doubled":
            notes, words = _merge(notes)
        else:
            if "to" in op:
                notes = [(p, s, d, int(op["to"])) for p, s, d, _ in notes]
                words = f"velocity {int(op['to'])} for every note"
            else:
                vs = sorted(n[3] for n in notes)
                mid = vs[len(vs) // 2] if vs else 100
                notes = [(p, s, d, round(v + (mid - v) * op["even"])) for p, s, d, v in notes]
                words = f"velocities pulled {round(op['even'] * 100)}% toward {mid}"
        notes = _clean(notes, length)
        said.append(words)
    return notes, said


__all__ = ["OPS", "apply", "check_ops", "figure", "look", "off_figure", "where"]
