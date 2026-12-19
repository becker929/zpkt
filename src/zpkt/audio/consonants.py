"""The consonants of sung syllables made clearer without EQ (HW003, 17 December 2026: "maybe actually generating or
sampling the correct consonants and blending").

A syllable is a consonant start, a vowel, and a consonant end. `parts` finds the vowel in each cut syllable (the
stretch around its loudest moment where the band under 1.5 kHz is within `under_db` of that); what is before is
the start, what is after the end, and only where the syllable's letters say there is a consonant.
`lift` turns those two up and leaves the vowel alone. `borrow` lays a donor's start and end over each syllable of
the same name, lined up on the vowel: the donor is the crispest one of that name in the same take, or the same
syllable from another recording (a spoken one, say), which `high_hz` keeps to its hiss and click so its pitch does
not sing along.

    ps = consonants.parts(x, sr, [(name, in_s, out_s), ...])
    y = consonants.lift(x, sr, ps, 6.0)
    y = consonants.borrow(x, sr, ps, mix=0.7)                              # from the take itself
    y = consonants.borrow(x, sr, ps, donor=d, donor_parts=dps, high_hz=1500.0)   # from another recording
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

HOP_S = 0.005
MOST_S = 0.14
LEAST_S = 0.015
FADE_S = 0.004
QUIET = 1e-3  # a donor whose vowel is quieter than this (-60 dB) was not found: its level says nothing
MOST_GAIN = 4.0


def _band(x: np.ndarray[Any, Any], sr: int, hz: float, kind: str) -> np.ndarray[Any, Any]:
    import scipy.signal as ss

    sos = ss.butter(4, hz, kind, fs=sr, output="sos")
    out: np.ndarray[Any, Any] = ss.sosfiltfilt(sos, x, axis=0)
    return out


def _mono(x: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    out: np.ndarray[Any, Any] = x.mean(axis=1) if x.ndim == 2 else x
    return out


def _rms(x: np.ndarray[Any, Any]) -> float:
    return float(np.sqrt(np.mean(x**2))) if len(x) else 0.0


def spelled(name: str) -> tuple[bool, bool]:
    """(starts with a consonant, ends with one) from a syllable's letters: "ba" (True, False), "is" (False, True),
    "love" (True, True: the e is silent), "yeah" (True, False)."""
    import re

    w = re.sub(r"[^a-z]", "", name.lower())
    if not w:
        return False, False
    end = w[:-1] if len(w) > 2 and w[-1] == "e" and w[-2] not in "aeiou" and re.search(r"[aeiouy]", w[:-2]) else w
    end = end.rstrip("h") or end
    return w[0] not in "aeiou", end[-1] not in "aeiouy"


def parts(
    x: np.ndarray[Any, Any], sr: int, cuts: Sequence[tuple[str, float, float]], under_db: float = 10.0
) -> list[dict[str, Any]]:
    """[{"name", "in", "vowel", "coda", "out", "crisp_in", "crisp_out", "level"}] for each (name, in_s, out_s):
    the vowel runs from "vowel" to "coda"; "crisp" is how loud the start (the end) is over 2 kHz against the vowel,
    dB; "level" is the vowel's RMS."""
    low, high = _band(_mono(x), sr, 1500.0, "lowpass"), _band(_mono(x), sr, 2000.0, "highpass")
    h = max(1, int(HOP_S * sr))
    out = []
    for name, a, b in cuts:
        i, j = int(a * sr), min(len(low), int(b * sr))
        lv = np.array([_rms(low[k : k + h]) for k in range(i, max(i + h, j - h + 1), h)]) + 1e-9
        ok = lv >= lv.max() * 10 ** (-under_db / 20)
        first = last = int(lv.argmax())  # the loud run around the loudest moment: a loud tail of the syllable
        while first > 0 and ok[first - 1]:  # before, caught at the edge of the cut, is not this vowel
            first -= 1
        while last + 1 < len(ok) and ok[last + 1]:
            last += 1
        vowel, coda = a + first * HOP_S, min(b, a + (last + 1) * HOP_S)
        # the spelling says whether there is a consonant at all; the level only says where it stops
        starts, ends = spelled(name)
        if not starts:
            vowel = a
        elif vowel - a < LEAST_S:
            vowel = a + min(0.06, (b - a) / 3)
        if not ends:
            coda = b
        elif b - coda < LEAST_S:
            coda = max(vowel, b - min(0.08, (b - a) / 3))
        level = _rms(_mono(x)[int(vowel * sr) : int(coda * sr)]) + 1e-9
        out.append(
            {
                "name": name,
                "in": float(a),
                "vowel": float(vowel),
                "coda": float(coda),
                "out": float(b),
                "crisp_in": 20 * np.log10((_rms(high[i : int(vowel * sr)]) + 1e-9) / level),
                "crisp_out": 20 * np.log10((_rms(high[int(coda * sr) : j]) + 1e-9) / level),
                "level": level,
            }
        )
    return out


def _windows(p: dict[str, Any]) -> list[tuple[str, float, float]]:
    """The start and the end of a syllable that are long enough to be a consonant, each at most MOST_S."""
    out = []
    if p["vowel"] - p["in"] >= LEAST_S:
        out.append(("in", max(p["in"], p["vowel"] - MOST_S), p["vowel"]))
    if p["out"] - p["coda"] >= LEAST_S:
        out.append(("out", p["coda"], min(p["out"], p["coda"] + MOST_S)))
    return out


def _ramp(n: int, sr: int) -> np.ndarray[Any, Any]:
    f = min(max(1, int(FADE_S * sr)), max(1, n // 2))
    w = np.ones(n)
    w[:f] = np.linspace(0.0, 1.0, f)
    w[n - f :] = np.minimum(w[n - f :], np.linspace(1.0, 0.0, f))
    return w


def lift(x: np.ndarray[Any, Any], sr: int, ps: Sequence[dict[str, Any]], db: float) -> np.ndarray[Any, Any]:
    """`x` with every syllable's start and end `db` louder and its vowel as it was."""
    gain = np.zeros(len(x))
    for p in ps:
        for _, a, b in _windows(p):
            i, j = int(a * sr), min(len(x), int(b * sr))
            gain[i:j] = np.maximum(gain[i:j], _ramp(j - i, sr))
    g = 10 ** (db * gain / 20)
    out: np.ndarray[Any, Any] = x * (g[:, None] if x.ndim == 2 else g)
    return out


def borrow(
    x: np.ndarray[Any, Any],
    sr: int,
    ps: Sequence[dict[str, Any]],
    donor: np.ndarray[Any, Any] | None = None,
    donor_parts: Sequence[dict[str, Any]] | None = None,
    mix: float = 0.7,
    own: float = 1.0,
    high_hz: float | None = None,
) -> np.ndarray[Any, Any]:
    """`x` with a donor's consonants laid over each syllable's (`own` of its own, `mix` of the donor's, the donor
    as loud against its vowel as it was, lined up on the vowel). With no `donor` the donor of a syllable is the
    crispest one of the same name in `x`, and that one is left as it is."""
    src = x if donor is None else donor
    dps = ps if donor_parts is None else donor_parts
    if high_hz:
        src = _band(src, sr, high_hz, "highpass")
    if src.ndim == 1 and x.ndim == 2:
        src = np.stack([src, src], axis=1)
    out = x.astype(float).copy()
    for p in ps:
        for side, a, b in _windows(p):
            same = [
                d
                for d in dps
                if d["name"] == p["name"] and d["level"] > QUIET and any(s == side for s, _, _ in _windows(d))
            ]
            if not same:
                continue
            best = max(same, key=lambda d: d["crisp_" + side])
            if best is p:
                continue
            da, db_ = next((u, v) for s, u, v in _windows(best) if s == side)
            n = min(int((b - a) * sr), int((db_ - da) * sr))
            if n < int(LEAST_S * sr):
                continue
            # the start ends at the vowel, the end starts at it: take the n samples next to the vowel of both
            i = int(b * sr) - n if side == "in" else int(a * sr)
            k = int(db_ * sr) - n if side == "in" else int(da * sr)
            n = min(n, len(out) - i, len(src) - k)
            w = _ramp(n, sr)
            w = w[:, None] if out.ndim == 2 else w
            piece = src[k : k + n] * min(MOST_GAIN, p["level"] / best["level"])
            out[i : i + n] = out[i : i + n] * (1 - w * (1 - own)) + piece * w * mix
    return out


def place(
    x: np.ndarray[Any, Any], sr: int, at_s: float, piece: np.ndarray[Any, Any], clear_from: float | None = None
) -> np.ndarray[Any, Any]:
    """`x` with `piece` put at `at_s` in place of what was there, short fades at its ends, and quiet from
    `clear_from` up to it: a consonant the singer left out, set after the one she sang (round 15, "fucked" sung as
    "fuck": the spoken t goes a moment after her k)."""
    out = x.astype(float).copy()
    if piece.ndim == 1 and out.ndim == 2:
        piece = np.stack([piece, piece], axis=1)
    i = int(at_s * sr)
    n = min(len(piece), len(out) - i)
    if n <= 0:
        return out
    w = _ramp(n, sr)
    w = w[:, None] if out.ndim == 2 else w
    c = i if clear_from is None else min(i, int(clear_from * sr))
    f = min(max(1, int(FADE_S * sr)), max(1, i - c))
    fade = np.linspace(1.0, 0.0, f)
    out[c : c + f] *= fade[:, None] if out.ndim == 2 else fade
    out[c + f : i] = 0.0
    out[i : i + n] = piece[:n] * w
    return out


def insert(
    x: np.ndarray[Any, Any],
    sr: int,
    at_s: float,
    piece: np.ndarray[Any, Any],
    before_s: float = 0.05,
    after_s: float = 0.015,
) -> np.ndarray[Any, Any]:
    """`x` made longer at `at_s` by a quiet `before_s`, `piece`, and a quiet `after_s`: a consonant the singer left
    out, set between two sounds without covering either (a sound that is to stay whole, for warp markers). What
    was at and after `at_s` comes that much later."""
    if piece.ndim == 1 and x.ndim == 2:
        piece = np.stack([piece, piece], axis=1)
    w = _ramp(len(piece), sr)
    shape = (int(before_s * sr), *x.shape[1:])
    i = int(at_s * sr)
    out: np.ndarray[Any, Any] = np.concatenate(
        [
            x[:i],
            np.zeros(shape),
            piece * (w[:, None] if x.ndim == 2 else w),
            np.zeros((int(after_s * sr), *x.shape[1:])),
            x[i:],
        ]
    )
    return out
