"""The words in a sung or spoken sound, each with where it starts and ends (Anthony, 7 December 2026: "try using
STT combined with onset analysis to split the voice tracks in HW003 into individual words", then "give it to ZPKT
as a tool").

Two steps:

1. Speech to text with word times: Parakeet TDT 0.6B v3 (NVIDIA) on MLX, in a child process (`transcribe`), so
   the app never holds the model's 2.4 GB. Its times sit on an 80 ms grid. It needs the `words` extra
   (`uv sync --extra words`, macOS only); its model comes from Hugging Face once and is kept in its cache.
2. Onset analysis moves each cut (`place`). A word starts at the strongest onset of the vocal band (300 Hz to
   5 kHz, spectral flux, backtracked to the dip before it) within -140..+100 ms of where speech to text put it, or
   else at the lowest level there. It ends where its level falls 10 dB under its own peak, if that is more than
   250 ms before the next word; otherwise it runs on to the next word (legato). Cuts go to the nearest zero
   crossing within 2 ms.

A level gate cannot do step 2: produced vocals carry reverb and harmonies about 8 dB under the voice between the
words (HW003's Voices 1 and 2). Measured on those two (105 words): a cut right before a rise of 3 dB or more for
32-35 % of speech to text's starts, 68-70 % of these. Single sung words cut out are not recognised by speech to
text alone (5-26 %), so that is no test of a cut.

`find` is both steps, kept by file (`cache`), and `pieces` cuts a stretch of the sound into words and the sound
between them, losing nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
VERSION = 1  # of the method: a change here makes every kept answer stale
HOP = 64  # samples between frames of the level and the onsets: 1.3 ms at 48 kHz
EARLY, LATE = 0.14, 0.10  # seconds before and after speech to text's start where a word's onset is looked for
DROP_DB = 10.0  # a word ends where its level falls this far under its own peak
GAP_S = 0.25  # a quiet shorter than this between two words is no gap: the word runs on to the next
TAIL_S = 0.02  # kept after the drop
TAKES_S = 300.0  # the most the child process may take (the first run fetches the model)


class NoWords(RuntimeError):
    """Speech to text could not run (the extra is not installed, the model could not be fetched, it failed)."""


def transcribe(path: str | os.PathLike[str]) -> dict[str, Any]:
    """{"text", "tokens": [[text, start s, end s], ...]} from Parakeet, run in a child process."""
    try:
        done = subprocess.run(
            [sys.executable, "-m", "zpkt.audio.words", str(path)],
            capture_output=True,
            text=True,
            timeout=TAKES_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise NoWords(f"speech to text took more than {TAKES_S:g} s") from None
    if done.returncode != 0:
        tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no output"]
        raise NoWords(f"speech to text failed: {tail[0][:300]}")
    got: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return got


def _stt(path: str) -> dict[str, Any]:
    """In the child process: the model, once, on one file."""
    try:
        import mlx.core as mx
        from parakeet_mlx import from_pretrained
    except ImportError:
        raise SystemExit("speech to text needs the words extra: uv sync --extra words (macOS)") from None
    model = from_pretrained(MODEL, dtype=mx.float32)
    result = model.transcribe(path)
    tokens = [[t.text, round(float(t.start), 3), round(float(t.end), 3)] for s in result.sentences for t in s.tokens]
    return {"text": result.text.strip(), "tokens": tokens}


def words_of(tokens: list[list[Any]]) -> list[dict[str, Any]]:
    """Tokens joined into words (a token that starts with a space starts a word); punctuation dropped."""
    out: list[dict[str, Any]] = []
    for text, start, end in tokens:
        bare = re.sub(r"[^\w']", "", str(text))
        if str(text).startswith(" ") or not out:
            if bare:
                out.append({"word": bare, "stt": [float(start), float(end)]})
        elif bare:
            out[-1]["word"] += bare
            out[-1]["stt"][1] = float(end)
    return out


def place(y: Any, sr: int, tokens: list[list[Any]]) -> list[dict[str, Any]]:
    """Each word with its cut and end (seconds into the sound) moved by onset analysis: {"word", "stt", "cut",
    "end", "how" ("onset" or "valley"), "rise_db" (the level's rise in the 40 ms after the cut), "gap" (a quiet
    follows it)}. `y` is mono."""
    import librosa
    import numpy as np

    ws = words_of(tokens)
    if not ws:
        return []
    total = len(y) / sr
    rms = librosa.feature.rms(y=y, frame_length=max(16, int(0.010 * sr)), hop_length=HOP)[0]
    db = 20 * np.log10(rms + 1e-9)
    t = np.arange(len(db)) * HOP / sr

    def fr(sec: float) -> int:
        return int(np.clip(round(sec * sr / HOP), 0, len(db) - 1))

    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=HOP, fmin=300, fmax=min(5000, sr / 2 - 1), n_mels=64)
    frames = int(0.02 * sr / HOP)
    onsets = librosa.onset.onset_detect(
        onset_envelope=env, sr=sr, hop_length=HOP, backtrack=True, wait=int(0.03 * sr / HOP),
        pre_max=frames, post_max=frames,
    ) * HOP / sr  # fmt: skip
    prev = -1.0
    for w in ws:
        s = w["stt"][0]
        near = [float(o) for o in onsets if s - EARLY <= o <= s + LATE and o > prev + 0.05]
        if near:
            w["cut"] = max(
                near, key=lambda o: float(env[fr(o) + 2 : fr(o) + 1 + int(1.5 * frames)].max()) - 3 * abs(o - s)
            )
            w["how"] = "onset"
        else:
            a, b = fr(max(prev + 0.05, s - EARLY + 0.02, 0.0)), fr(s + 0.05)
            w["cut"] = float(t[a + int(np.argmin(db[a : b + 1]))]) if b > a else max(s, prev + 0.05)
            w["how"] = "valley"
        prev = w["cut"]
    for i, w in enumerate(ws):
        nxt = ws[i + 1]["cut"] if i + 1 < len(ws) else total
        reach = min(w["stt"][1] + 0.3, nxt)
        a, b = fr(w["cut"]), fr(reach)
        peak = db[a : max(b, a + 1)].max()
        end = reach
        for k in range(fr(max(w["stt"][1] - 0.04, w["cut"] + 0.06)), b):
            if db[k] < peak - DROP_DB:
                end = min(nxt, float(t[k]) + TAIL_S)
                break
        w["gap"] = bool(nxt - end > GAP_S)
        w["end"] = float(end) if w["gap"] else float(nxt)
    crossings = np.where(np.diff(np.signbit(y)))[0]

    def snap(sec: float) -> float:
        i = int(sec * sr)
        j = int(np.searchsorted(crossings, i))
        near = [int(crossings[k]) for k in (j - 1, j) if 0 <= k < len(crossings)]
        z = min(near, key=lambda z: abs(z - i)) if near else i
        return z / sr if abs(z - i) <= 0.002 * sr else sec

    for w in ws:
        w["cut"], w["end"] = snap(w["cut"]), snap(w["end"])
        k = fr(w["cut"])
        w["rise_db"] = round(
            float(db[k : k + int(0.04 * sr / HOP)].max() - db[max(0, k - frames // 2) : k + 1].min()), 1
        )
        w["cut"], w["end"] = round(w["cut"], 5), round(w["end"], 5)
    return ws


def key(path: str | os.PathLike[str]) -> str:
    """What `find` keeps an answer under: the file as it is now, and this method."""
    p = Path(path).resolve()
    st = p.stat()
    said = json.dumps([str(p), st.st_size, st.st_mtime_ns, VERSION, MODEL])
    return hashlib.sha1(said.encode(), usedforsecurity=False).hexdigest()


def find(path: str | os.PathLike[str], cache: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """{"file", "seconds", "text", "words": [...as place gives them], "fresh" (measured now, not kept)}. Kept in
    `cache` as words-<key>.json."""
    import soundfile as sf

    kept = Path(cache) / f"words-{key(path)}.json" if cache is not None else None
    if kept is not None and kept.is_file():
        return {**json.loads(kept.read_text()), "fresh": False}
    heard = transcribe(path)
    x, sr = sf.read(str(path), dtype="float32", always_2d=True)
    ws = place(x.mean(axis=1), int(sr), heard["tokens"])
    out = {"file": str(path), "seconds": len(x) / sr, "text": heard["text"], "words": ws}
    if kept is not None:
        kept.parent.mkdir(parents=True, exist_ok=True)
        part = kept.with_suffix(".part")
        part.write_text(json.dumps(out))
        part.replace(kept)
    return {**out, "fresh": True}


BETWEEN = "…"  # the name of a piece that holds the sound between two words


def pieces(words: list[dict[str, Any]], a: float, b: float, shortest: float) -> list[tuple[float, float, str]]:
    """The stretch a..b of the sound (seconds) as (in, out, name) pieces end to end: each word cut there, and the
    sound between words as pieces named BETWEEN. A piece shorter than `shortest` goes to the one before it."""
    out: list[list[Any]] = []

    def add(x: float, y: float, name: str) -> None:
        x, y = max(x, a), min(y, b)
        if y - x <= 1e-9:
            return
        if y - x < shortest and out:
            out[-1][1] = y
            return
        out.append([x, y, name])

    at = a
    for w in words:
        if w["end"] <= a + 1e-9 or w["cut"] >= b - 1e-9:
            continue
        if w["cut"] > at + 1e-9:
            add(at, w["cut"], BETWEEN)
        add(max(w["cut"], at), w["end"], w["word"].lower())
        at = max(at, w["end"])
    if b > at + 1e-9:
        add(at, b, BETWEEN)
    if len(out) > 1 and out[0][1] - out[0][0] < shortest:  # a short first piece goes to the one after it
        out[1][0] = out[0][0]
        out.pop(0)
    return [(float(x), float(y), str(n)) for x, y, n in out]


if __name__ == "__main__":
    print(json.dumps(_stt(sys.argv[1])))
