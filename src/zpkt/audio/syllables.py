"""Syllables of a sung or spoken take, and words fitted to them (HW003 round 4, 15 December 2026: every cut of
"Baby yeah you" was heard as "(inhale) Ba - by yeah - you": the speech to text's word times sat a syllable early).

    segs = syllables.find(x, sr, a, b)          # [{"start", "end", "peak_db", "voiced"}], breath before left out
    cuts = syllables.fit(["baby", "yeah", "you"], segs)   # [(word, start, end)]: each word its syllables

A syllable is a stretch of the vocal band (300 Hz to 3 kHz) between two dips of its level (10 ms frames, smoothed
over 30 ms, dips at least PROMINENCE_DB deep), or where the voice turns from unpitched to pitched (voicing, the
autocorrelation peak for 80 to 800 Hz, jumps by VOICE_JUMP). Quiet unpitched stretches before the first syllable are
breath. A word's syllables are counted from its letters (vowel groups, a silent final "e"), so the words are laid
over the syllables in order. Offline, numpy and scipy.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Sequence
from typing import Any

import numpy as np

HOP_S = 0.01
SMOOTH_S = 0.03
PROMINENCE_DB = 1.5
VOICE_JUMP = 0.3
BREATH_VOICED = 0.3
BREATH_UNDER_DB = 6.0


def _voicing(y: np.ndarray, sr: int, i: int, n: int) -> float:
    seg = y[i : i + n] - y[i : i + n].mean()
    ac = np.correlate(seg, seg, "full")[len(seg) - 1 :]
    if ac[0] <= 0:
        return 0.0
    lo, hi = int(sr / 800), int(sr / 80)
    return float(ac[lo:hi].max() / ac[0])


def frames(x: np.ndarray, sr: int, a: float, b: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(times, level in dB of the vocal band, voicing) every HOP_S from `a` to `b` seconds of mono `x`."""
    import scipy.signal as ss

    y = np.asarray(x, dtype="float64")[int(a * sr) : int(b * sr)]
    band = ss.sosfilt(ss.butter(4, [300, 3000], "bandpass", fs=sr, output="sos"), y)
    hop, win = int(sr * HOP_S), int(sr * 0.02)
    starts = range(0, max(len(y) - 2 * win, 0), hop)
    level = np.array([np.sqrt((band[i : i + win] ** 2).mean()) for i in starts])
    k = max(1, int(SMOOTH_S / HOP_S))
    level = np.convolve(level, np.ones(k) / k, mode="same")
    voiced = np.array([_voicing(y, sr, i, 2 * win) for i in starts])
    times = a + np.arange(len(level)) * HOP_S + win / sr / 2
    return times, 20 * np.log10(level + 1e-9), voiced


def find(x: np.ndarray, sr: int, a: float, b: float) -> list[dict[str, Any]]:
    """The syllables between `a` and `b` seconds, breath before the first one left out."""
    import scipy.signal as ss

    t, db, vo = frames(x, sr, a, b)
    if len(t) < 3:
        return []
    dips, _ = ss.find_peaks(-db, prominence=PROMINENCE_DB)
    vo_s = np.convolve(vo, np.ones(3) / 3, mode="same")
    turns = [i for i in range(2, len(vo_s) - 2) if vo_s[i + 2] - vo_s[i - 2] >= VOICE_JUMP and vo_s[i - 2] < 0.45]
    cuts = sorted({0, len(t) - 1, *map(int, dips), *(_lowest(db, i) for i in turns)})
    cuts = [c for i, c in enumerate(cuts) if i == 0 or c - cuts[i - 1] >= 5]  # at least 50 ms apart
    peak = float(db.max())
    segs = []
    for s, e in itertools.pairwise(cuts):
        segs.append(
            {
                "start": float(t[s]),
                "end": float(t[e]),
                "peak_db": round(float(db[s:e].max()), 1),
                "voiced": round(float(np.median(vo[s:e])), 2),
            }
        )
    while segs and (segs[0]["voiced"] < BREATH_VOICED or segs[0]["peak_db"] < peak - BREATH_UNDER_DB - 6):
        segs.pop(0)  # breath, or the tail of what came before
    return segs


def _lowest(db: np.ndarray, i: int, reach: int = 3) -> int:
    lo, hi = max(0, i - reach), min(len(db), i + reach + 1)
    return lo + int(np.argmin(db[lo:hi]))


def count(word: str) -> int:
    """Syllables of an English word from its letters: vowel groups (y counts after a consonant), a silent final e."""
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return 0
    groups = re.findall(r"[aeiou]+|(?<=[^aeiou])y", w)
    n = len(groups)
    if w.endswith("e") and not w.endswith(("le", "ee")) and n > 1:
        n -= 1
    elif w.endswith("ed") and not w.endswith(("ted", "ded")) and n > 1:
        n -= 1  # "fucked", "asked": the e is silent
    return max(1, n)


def split(word: str) -> list[str]:
    """An English word's letters, one piece a syllable ("baby" -> ["ba", "by"], "thinking" -> ["thin", "king"]):
    the cut is before the last consonant between two vowel groups, which is where a sung syllable starts. A word
    this cannot split into `count(word)` pieces comes back whole."""
    w = re.sub(r"[^a-z']", "", word.lower())
    n = count(w)
    if n < 2:
        return [w] if w else []
    vowels = [m.span() for m in re.finditer(r"[aeiou]+|(?<=[^aeiou'])y", w)][:n]
    if len(vowels) < n:
        return [w]
    cuts = [0]
    for (_, end), (start, _) in itertools.pairwise(vowels):
        cuts.append(start - 1 if start > end else start)
    return [w[a:b] for a, b in itertools.pairwise([*cuts, len(w)])]


def fit(words: Sequence[str], segs: Sequence[dict[str, Any]]) -> list[tuple[str, float, float]]:
    """Each word over its syllables, in order: (word, start of its first, end of its last). ValueError when the words
    need more syllables than were found."""
    need = [count(w) for w in words]
    if sum(need) > len(segs):
        raise ValueError(f"{len(words)} words need {sum(need)} syllables; {len(segs)} found")
    out, i = [], 0
    for w, n in zip(words, need, strict=True):
        out.append((w, float(segs[i]["start"]), float(segs[i + n - 1]["end"])))
        i += n
    return out


MISCOUNT_S = 0.05  # what one syllable too many or too few in a word costs, in seconds of start error
NEAR_S = 0.06  # how far from the speech to text's start a dip inside a syllable may be taken as a cut
FUSED_S = 0.3  # a syllable this long may hold two words sung as one piece


def align(
    x: np.ndarray, sr: int, a: float, b: float, words: Sequence[str], hints: Sequence[float]
) -> list[tuple[str, float, float]]:
    """Each word its stretch of the take between `a` and `b` seconds, (word, start, end), from the syllables and the
    speech to text's starts (`hints`, seconds): the cuts are syllable edges, and the dips nearest each hint inside a
    syllable (two words sung as one piece, HW003's "got me"); the words are laid over them in order so that the
    starts sit nearest the hints while each word gets its count of syllables (MISCOUNT_S a syllable off). The
    breath before the first syllable stays out."""
    if len(words) != len(hints) or not words:
        raise ValueError("one hint for each word")
    segs = find(x, sr, a, b)
    if not segs:
        raise ValueError("no syllables found")
    t, db, _ = frames(x, sr, a, b)
    edges = sorted({s["start"] for s in segs} | {segs[-1]["end"]})
    for h in hints:
        inside = [s for s in segs if s["end"] - s["start"] >= FUSED_S and s["start"] + NEAR_S <= h <= s["end"] - NEAR_S]
        if inside:
            near = (t >= h - NEAR_S) & (t <= h + NEAR_S)
            edges.append(float(t[near][int(np.argmin(db[near]))]))
    edges = sorted(set(edges))
    mids = [(s["start"] + s["end"]) / 2 for s in segs]
    need = [count(w) for w in words]
    n, m = len(words), len(edges)

    def cost(i: int, j: int, k: int) -> float:  # word i from edges[j] to edges[k]
        held = sum(1 for c in mids if edges[j] <= c < edges[k])
        return abs(edges[j] - hints[i]) + MISCOUNT_S * abs(max(held, 1) - need[i])

    inf = float("inf")
    best = [[inf] * m for _ in range(n + 1)]  # best[i][j]: words before i placed, word i starts at edges[j]
    back: list[list[int]] = [[-1] * m for _ in range(n + 1)]
    for j in range(m - 1):
        best[0][j] = 0.0
    for i in range(n):
        for j in range(m - 1):
            if best[i][j] == inf:
                continue
            for k in range(j + 1, m):
                c = best[i][j] + cost(i, j, k)
                if c < best[i + 1][k]:
                    best[i + 1][k], back[i + 1][k] = c, j
    k = min(range(m), key=lambda k: best[n][k])
    if best[n][k] == inf:
        raise ValueError(f"{n} words do not fit {m - 1} pieces")
    out: list[tuple[str, float, float]] = []
    for i in range(n, 0, -1):
        j = back[i][k]
        out.append((words[i - 1], edges[j], edges[k]))
        k = j
    return out[::-1]
