"""Where each of known words sits in a sung or spoken take, to about 20 ms (HW003, 16 December 2026: speech to
text's 80 ms grid and level dips both cut "got me in my head got" half a word late on a legato take).

Forced alignment: wav2vec2 (facebook/wav2vec2-base-960h, English letters, a frame every 20 ms) gives each frame the
log chance of each letter; `ctc_path` finds the most likely way the given words' letters run through those frames
(CTC Viterbi, numpy). A word's letters are spiky in time, so its cut sits in the middle of the gap between the last
letter of the word before and its own first letter (`cuts`). The model runs in a child process (`spans`) so the app
never holds torch; it needs the `align` extra (`uv sync --extra align`, macOS) and fetches its model from Hugging
Face once.

    words = align.cuts(align.spans(path, 2.6, 5.3, ["baby", "yeah", "you"]), lead_s=0.04)
    # [{"word", "first", "last", "start", "end"}]: first/last = its letters, start/end = where to cut, seconds
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Sequence
from typing import Any

import numpy as np

MODEL = "facebook/wav2vec2-base-960h"
# How late each model's first letter is against word starts set by people, seconds (contrib/aligneval, 17 December
# 2026: 4,193 sung words of GTSinger and NUS-48E). `middle` takes these off.
LEAN = {
    MODEL: 0.08,
    "facebook/wav2vec2-large-960h-lv60-self": 0.09,
    "MahmoudAshraf/mms-300m-1130-forced-aligner": 0.055,
}
RATE = 16000
TAKES_S = 600.0


class NoAlign(RuntimeError):
    """The aligner could not run (the extra is not installed, the model could not be fetched, it failed)."""


def letters(words: Sequence[str]) -> list[str]:
    """The words as the model spells them: capitals and the apostrophe, "|" between words."""
    out: list[str] = []
    for i, w in enumerate(words):
        clean = re.sub(r"[^A-Z']", "", w.upper())
        if not clean:
            raise ValueError(f"{w!r} has no letters")
        if i:
            out.append("|")
        out.extend(clean)
    return out


def ctc_path(logp: np.ndarray, tokens: Sequence[int], blank: int) -> list[tuple[int, int]]:
    """The most likely run of `tokens` through the frames of `logp` (frames x symbols, log chances), CTC style
    (blanks between, a token may repeat over frames): [(frame, index into tokens)] for every frame a token holds."""
    states = [blank]
    for t in tokens:
        states += [t, blank]
    n_t, n_s = logp.shape[0], len(states)
    if n_t < len(tokens):
        raise ValueError("fewer frames than letters")
    best = np.full((n_t, n_s), -np.inf)
    back = np.zeros((n_t, n_s), dtype=int)
    best[0, 0], best[0, 1] = logp[0, states[0]], logp[0, states[1]]
    for f in range(1, n_t):
        prev = best[f - 1]
        stay = prev
        step = np.concatenate(([-np.inf], prev[:-1]))
        skip = np.concatenate(([-np.inf, -np.inf], prev[:-2]))
        ok = np.array([s > 1 and states[s] != blank and states[s] != states[s - 2] for s in range(n_s)])
        skip = np.where(ok, skip, -np.inf)
        choice = np.stack([stay, step, skip])
        pick = choice.argmax(axis=0)
        best[f] = choice.max(axis=0) + logp[f, states]
        back[f] = np.arange(n_s) - pick
    s = n_s - 1 if best[-1, n_s - 1] >= best[-1, n_s - 2] else n_s - 2
    path = []
    for f in range(n_t - 1, -1, -1):
        if states[s] != blank:
            path.append((f, (s - 1) // 2))
        s = back[f, s]
    return path[::-1]


def word_frames(path: Sequence[tuple[int, int]], spelled: Sequence[str]) -> list[tuple[int, int]]:
    """(first frame, last frame) of each word's letters from `ctc_path`."""
    word_of, w = [], 0
    for ch in spelled:
        if ch == "|":
            w += 1
            word_of.append(-1)
        else:
            word_of.append(w)
    spans: dict[int, list[int]] = {}
    for f, i in path:
        k = word_of[i]
        if k >= 0:
            spans.setdefault(k, [f, f])[1] = f
    return [(spans[k][0], spans[k][1]) for k in range(w + 1)]


def spans(path: str, a: float, b: float, words: Sequence[str], model: str = MODEL) -> list[dict[str, Any]]:
    """[{"word", "first", "last"}]: where each word's letters start and end in the file, seconds, from the model in a
    child process."""
    letters(words)  # refuse a word without letters here, not in the child
    try:
        done = subprocess.run(
            [sys.executable, "-m", "zpkt.audio.align", path, str(a), str(b), json.dumps(list(words)), model],
            capture_output=True,
            text=True,
            timeout=TAKES_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise NoAlign(f"the aligner took more than {TAKES_S:g} s") from None
    if done.returncode != 0:
        tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no output"]
        raise NoAlign(f"the aligner failed: {tail[0][:300]}")
    got: list[dict[str, Any]] = json.loads(done.stdout.strip().splitlines()[-1])
    return got


def middle(path: str, a: float, b: float, words: Sequence[str]) -> list[dict[str, Any]]:
    """[{"word", "first", "last", "spread"}]: the middle answer of the three models of `LEAN`, each with its lean
    taken off, so "first" is where the word starts as a person would mark it (measured: half within 31 ms, the
    worst tenth 100 to 130 ms off, against 220 to 410 for one model). "spread" is how far the three are apart on
    the start: over 0.1 s, the word is worth checking by ear."""
    each = [
        [{**w, "first": w["first"] - lean} for w in spans(path, a, b, words, model)] for model, lean in LEAN.items()
    ]
    return [together(word, [got[i] for got in each]) for i, word in enumerate(words)]


def together(word: str, answers: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """One word's answers from several models as one: the middle start and end, and the spread of the starts."""
    firsts = [float(w["first"]) for w in answers]
    return {
        "word": word,
        "first": round(float(np.median(firsts)), 4),
        "last": round(float(np.median([float(w["last"]) for w in answers])), 4),
        "spread": round(max(firsts) - min(firsts), 4),
    }


def cuts(found: Sequence[dict[str, Any]], lead_s: float = 0.04, tail_s: float = 0.06) -> list[dict[str, Any]]:
    """Where to cut each word: from the middle of the gap before its first letter (the first word: `lead_s` before
    it) to the next word's start (the last word: `tail_s` after its last letter)."""
    out = []
    for i, w in enumerate(found):
        start = w["first"] - lead_s if i == 0 else (found[i - 1]["last"] + w["first"]) / 2
        end = (w["last"] + found[i + 1]["first"]) / 2 if i + 1 < len(found) else w["last"] + tail_s
        out.append({**w, "start": round(start, 4), "end": round(end, 4)})
    return out


def sound_ends(
    x: np.ndarray[Any, Any], sr: int, found: Sequence[dict[str, Any]], down_db: float = 20.0, most_s: float = 0.6
) -> list[float]:
    """Where each word's sound finishes, seconds: the next word's first letter, or, when the voice stops before
    that, the first moment after its own last letter that is `down_db` under the word's loudest 20 ms (no later
    than `most_s` after the last letter). `x` is the take, one channel."""
    h = max(1, int(0.02 * sr))
    out = []
    for i, w in enumerate(found):
        nxt = float(found[i + 1]["first"]) if i + 1 < len(found) else len(x) / sr
        stop = min(nxt, float(w["last"]) + most_s)
        a = int(float(w["first"]) * sr)
        lv = [float(np.sqrt(np.mean(x[j : j + h] ** 2)) + 1e-9) for j in range(a, max(a + h, int(stop * sr)), h)]
        floor = max(lv) * 10 ** (-down_db / 20)
        end = stop
        for n, v in enumerate(lv):
            t = (a + n * h) / sr
            if t >= float(w["last"]) and v < floor:
                end = t
                break
        out.append(round(min(max(end, float(w["first"]) + 0.03), nxt), 4))
    return out


def _run(path: str, a: float, b: float, words: list[str], model_name: str = MODEL) -> list[dict[str, Any]]:
    """In the child process: the model, once, on one stretch of one file."""
    try:
        import scipy.signal as ss
        import soundfile as sf
        import torch
        from transformers import AutoProcessor, Wav2Vec2ForCTC
    except ImportError:
        raise SystemExit("the aligner needs the align extra: uv sync --extra align (macOS)") from None
    proc = AutoProcessor.from_pretrained(model_name)  # type: ignore[no-untyped-call,unused-ignore]
    model = Wav2Vec2ForCTC.from_pretrained(model_name)
    model.eval()  # type: ignore[no-untyped-call,unused-ignore]
    x, sr = sf.read(path, always_2d=True)
    y = ss.resample_poly(x.mean(axis=1)[int(a * sr) : int(b * sr)], RATE, sr).astype("float32")
    with torch.no_grad():
        logits = model(proc(y, sampling_rate=RATE, return_tensors="pt").input_values).logits[0]
    logp = torch.log_softmax(logits, -1).numpy()
    vocab = proc.tokenizer.get_vocab()
    spelled = letters(words)
    frame = len(y) / RATE / logp.shape[0]
    blank = model.config.pad_token_id if model.config.pad_token_id is not None else 0
    used = [i for i, c in enumerate(spelled) if c != "|" or "|" in vocab]  # MMS has no bar between words
    ids = [vocab[spelled[i]] if spelled[i] in vocab else vocab[spelled[i].lower()] for i in used]
    fr = word_frames([(f, used[i]) for f, i in ctc_path(logp, ids, blank)], spelled)
    return [
        {"word": w, "first": round(a + f0 * frame, 4), "last": round(a + (f1 + 1) * frame, 4)}
        for w, (f0, f1) in zip(words, fr, strict=True)
    ]


if __name__ == "__main__":
    print(
        json.dumps(_run(sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), json.loads(sys.argv[4]), *sys.argv[5:6]))
    )
