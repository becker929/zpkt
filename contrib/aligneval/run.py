"""Score ways of finding where known words start in a sung or spoken sound, against word times set by people.

    python contrib/aligneval/run.py DIR [method ...]     # DIR as given to fetch.py; no methods = all

Each test piece is a stretch of a file with its words and their true starts (`pieces`). A method gets the sound
and the words and answers a start for each word, or None where it has none (`METHODS`). The model outputs are
kept in DIR/cache, so a second run only pays for what is new. The answers go to DIR/results/<method>.json and
the table of errors per kind of piece is printed (`table`).
"""

from __future__ import annotations

import csv
import difflib
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from zpkt.audio import align, words

RATE = 16000
Piece = dict[str, Any]
SKIP = {"<SP>", "<AP>", "SP", "AP", "sil", "sp", ""}
GT_KIND = {"Paired_Speech_Group": "1 spoken", "Control_Group": "2 sung plain"}


def tier(path: Path, name: str) -> list[tuple[float, float, str]]:
    """(start, end, text) of each interval of the named tier of a TextGrid."""
    text = path.read_text(errors="replace")
    part = re.split(r'name = "(\w+)"', text)
    body = part[part.index(name) + 1]
    found = re.findall(r'xmin = ([\d.e+-]+)\s+xmax = ([\d.e+-]+)\s+text = "(.*?)"', body)
    return [(float(a), float(b), t) for a, b, t in found]


def clean(word: str) -> str:
    return re.sub(r"[^a-z']", "", word.lower())


def gtsinger(root: Path) -> list[Piece]:
    out = []
    for grid in sorted((root / "gtsinger").rglob("*.TextGrid")):
        group = grid.parent.name
        said = [(a, b, clean(t)) for a, b, t in tier(grid, "word") if t not in SKIP and clean(t)]
        if len(said) < 2:
            continue
        kind = GT_KIND.get(group, "3 sung " + group.replace("_Group", "").replace("_", " ").lower())
        out.append(
            {
                "id": "gt-" + "-".join(grid.with_suffix("").parts[-5:]).replace(" ", "_"),
                "kind": kind,
                "path": str(grid.with_suffix(".wav")),
                "a": 0.0,
                "b": None,
                "words": [w for _, _, w in said],
                "starts": [a for a, _, _ in said],
                "ends": [b for _, b, _ in said],
            }
        )
    return out


def jamendo(root: Path, per_song: int = 3, least_s: float = 12.0) -> list[Piece]:
    """A few stretches of whole lines from each song, each at least `least_s` long."""
    out = []
    base = root / "jamendo"
    for sheet in sorted((base / "annotations" / "words").glob("*.csv")):
        said = (base / "lyrics" / (sheet.stem + ".words.txt")).read_text().split("\n")
        rows = list(csv.DictReader(sheet.open()))
        lines: list[list[tuple[float, float, str]]] = [[]]
        for row, word in zip(rows, said, strict=False):
            lines[-1].append((float(row["word_start"]), float(row["word_end"]), clean(word)))
            if row["line_end"] != "nan":
                lines.append([])
        lines = [ln for ln in lines if ln]
        runs, i = [], 0
        while i < len(lines):
            j = i + 1
            while j < len(lines) and lines[j - 1][-1][1] - lines[i][0][0] < least_s:
                j += 1
            run = [w for ln in lines[i:j] for w in ln if w[2]]
            if len(run) >= 4 and run[-1][1] - run[0][0] < 2.5 * least_s:
                runs.append(run)
            i = j
        step = max(1, len(runs) // per_song)
        for n, run in enumerate(runs[step // 2 :: step][:per_song]):
            out.append(
                {
                    "id": f"jam-{sheet.stem}-{n}",
                    "kind": "4 sung with a band",
                    "path": str(base / "subsets" / "en" / "mp3" / (sheet.stem + ".mp3")),
                    "a": max(0.0, run[0][0] - 0.5),
                    "b": run[-1][1] + 0.5,
                    "words": [w for _, _, w in run],
                    "starts": [a for a, _, _ in run],
                    "ends": [b for _, b, _ in run],
                }
            )
    return out


def pronounce(path: Path) -> dict[str, list[str]]:
    """The CMU pronouncing dictionary: word -> its first pronunciation, phones in lower case without stress."""
    out: dict[str, list[str]] = {}
    for line in path.read_text(errors="replace").splitlines():
        word, *phones = line.split("#")[0].split()
        if "(" not in word:
            out[word] = [re.sub(r"\d", "", ph).lower() for ph in phones]
    return out


def tie(want: list[str], have: list[str]) -> list[int | None]:
    """For each of `want`, the index of the one of `have` it lines up with (None = left out), by edit distance."""
    n, m = len(want), len(have)
    cost = np.zeros((n + 1, m + 1))
    cost[:, 0], cost[0, :] = np.arange(n + 1), np.arange(m + 1)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            cost[i, j] = min(cost[i - 1, j - 1] + (want[i - 1] != have[j - 1]), cost[i - 1, j] + 1, cost[i, j - 1] + 1)
    out: list[int | None] = [None] * n
    i, j = n, m
    while i and j:
        if cost[i, j] == cost[i - 1, j - 1] + (want[i - 1] != have[j - 1]):
            out[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif cost[i, j] == cost[i - 1, j] + 1:
            i -= 1
        else:
            j -= 1
    return out


def nus(root: Path, least_s: float = 10.0, every: int = 4) -> list[Piece]:
    """Phrases of each sung song. A word's true start is the start of the hand-set phone that its first dictionary
    phone lines up with; it is only scored when that phone and at least two thirds of the word's phones match. One phrase in `every` is kept."""
    base = root / "nus"
    if not (base / "cmudict.dict").exists():
        return []
    said = pronounce(base / "cmudict.dict")
    out = []
    for sheet in sorted((base / "whisper_align").glob("*/sing/*.json")):
        singer, song = sheet.parts[-3], sheet.stem
        marks = [ln.split() for ln in (base / "corpus" / singer / "sing" / f"{song}.txt").read_text().splitlines()]
        phones = [(float(a), float(b), ph) for a, b, ph in (m for m in marks if len(m) == 3)]
        voiced = [(a, b, ph) for a, b, ph in phones if ph not in SKIP]
        lyric = [clean(w if isinstance(w, str) else w["word"]) for w in json.loads(sheet.read_text())["lyric_words"]]
        lyric = [w for w in lyric if w]
        want, owner = [], []
        for k, w in enumerate(lyric):
            for ph in said.get(w, ["?"]):
                want.append(ph)
                owner.append(k)
        tied = tie(want, [ph for _, _, ph in voiced])
        start: list[float | None] = [None] * len(lyric)
        near: list[float | None] = [None] * len(lyric)
        for k in range(len(lyric)):
            mine = [i for i, o in enumerate(owner) if o == k]
            hits = [tied[i] is not None and voiced[tied[i]][2] == want[i] for i in mine]  # type: ignore[index]
            first = tied[mine[0]]
            anyone = next((tied[i] for i in mine if tied[i] is not None), None)
            near[k] = voiced[anyone][0] if anyone is not None else None
            if hits[0] and first is not None and sum(hits) >= 2 * len(hits) / 3:
                start[k] = voiced[first][0]
        rests = [a for a, b, ph in phones if ph == "sil" and b - a >= 0.3] + [phones[-1][1]]
        edge = 0.0
        for n, rest in enumerate(rests):
            if rest - edge < least_s and rest != rests[-1]:
                continue
            ks = [k for k in range(len(lyric)) if near[k] is not None and edge <= near[k] < rest]  # type: ignore[operator]
            if ks and ks == list(range(ks[0], ks[-1] + 1)) and sum(start[k] is not None for k in ks) >= 4:
                out.append(
                    {
                        "id": f"nus-{singer}-{song}-{n}",
                        "kind": "2 sung plain, amateurs",
                        "path": str(base / "corpus" / singer / "sing" / f"{song}.wav"),
                        "a": max(0.0, edge - 0.1),
                        "b": rest + 0.2,
                        "words": [lyric[k] for k in ks],
                        "starts": [start[k] for k in ks],
                        "ends": [None for _ in ks],
                    }
                )
            edge = rest
    return out[::every]


def pieces(root: Path) -> list[Piece]:
    extra = json.loads((root / "pieces.json").read_text()) if (root / "pieces.json").exists() else []
    return gtsinger(root) + nus(root) + jamendo(root) + extra


_SOUND: dict[str, tuple[np.ndarray, int]] = {}


def sound(piece: Piece) -> tuple[np.ndarray, int]:
    """The piece's stretch, mono, at the file's own rate."""
    if piece["id"] not in _SOUND:
        _SOUND.clear()
        info = sf.info(piece["path"])
        a = int(piece["a"] * info.samplerate)
        b = int(piece["b"] * info.samplerate) if piece["b"] else info.frames
        x, sr = sf.read(piece["path"], start=a, stop=b, always_2d=True)
        _SOUND[piece["id"]] = (x.mean(axis=1), sr)
    return _SOUND[piece["id"]]


def at_16k(piece: Piece) -> np.ndarray:
    import scipy.signal as ss

    y, sr = sound(piece)
    out: np.ndarray = ss.resample_poly(y, RATE, sr).astype("float32")
    return out


_MODELS: dict[str, Any] = {}


def logp(root: Path, model: str, piece: Piece) -> tuple[np.ndarray, dict[str, int], int]:
    """(frames x symbols log chances, the model's symbols, its blank) for the piece, kept in DIR/cache."""
    import torch
    from transformers import AutoProcessor, Wav2Vec2ForCTC

    if model not in _MODELS:
        proc = AutoProcessor.from_pretrained(model)
        net = Wav2Vec2ForCTC.from_pretrained(model)
        net.eval()  # type: ignore[no-untyped-call]
        _MODELS[model] = (proc, net)
    proc, net = _MODELS[model]
    vocab = proc.tokenizer.get_vocab()
    blank = net.config.pad_token_id if net.config.pad_token_id is not None else 0
    kept = root / "cache" / model.replace("/", "--") / (piece["id"] + ".npy")
    if kept.exists():
        return np.load(kept), vocab, blank
    y = at_16k(piece)
    with torch.no_grad():
        logits = net(proc(y, sampling_rate=RATE, return_tensors="pt").input_values).logits[0]
    out = torch.log_softmax(logits, -1).numpy().astype("float32")
    kept.parent.mkdir(parents=True, exist_ok=True)
    np.save(kept, out)
    return out, vocab, blank


def ctc(model: str, how: str = "first") -> Callable[[Path, Piece], list[tuple[float, float] | None]]:
    """A method: the model's letters forced through the frames; a word spans its first to its last letter. `how`
    moves the start: "gap" to the middle of the gap after the word before, "back" back over the frames where the
    model already hears a letter (blank and word bar together under a half)."""

    def run(root: Path, piece: Piece) -> list[tuple[float, float] | None]:
        lp, vocab, blank = logp(root, model, piece)
        spelled = align.letters(piece["words"])
        spelled_ids = list(spelled) if "|" in vocab else [c for c in spelled if c != "|"]
        ids = [vocab[c] if c in vocab else vocab[c.lower()] for c in spelled_ids]
        path = align.ctc_path(lp, ids, blank)
        if "|" not in vocab:  # give the path the indexes it would have had with the bars in
            where = [i for i, c in enumerate(spelled) if c != "|"]
            path = [(f, where[i]) for f, i in path]
        y, sr = sound(piece)
        frame = len(y) / sr / lp.shape[0]
        spans = align.word_frames(path, spelled)
        quiet = np.exp(lp[:, blank]) + (np.exp(lp[:, vocab["|"]]) if "|" in vocab else 0.0)
        out: list[tuple[float, float] | None] = []
        for k, (f0, f1) in enumerate(spans):
            floor = spans[k - 1][1] + 1 if k else 0
            start = float(f0)
            if how == "gap":
                start = (floor + f0) / 2
            elif how == "back":
                while start > floor and quiet[int(start) - 1] < 0.5:
                    start -= 1
            out.append((start * frame, (f1 + 1) * frame))
        return out

    return run


def onset(inner: Callable[[Path, Piece], list[tuple[float, float] | None]]) -> Callable[..., Any]:
    """A method: another method's answers, each moved to the onset of the voice near it (zpkt.audio.words.place)."""

    def run(root: Path, piece: Piece) -> list[tuple[float, float] | None]:
        got = inner(root, piece)
        have = [(i, g) for i, g in enumerate(got) if g]
        y, sr = sound(piece)
        placed = words.place(y, sr, [[" " + piece["words"][i], g[0], g[1]] for i, g in have])
        out: list[tuple[float, float] | None] = [None] * len(got)
        if len(placed) == len(have):
            for (i, _), w in zip(have, placed, strict=True):
                out[i] = (w["cut"], w["end"])
        return out

    return run


def shift(inner: Callable[..., Any], by_s: float) -> Callable[..., Any]:
    """A method: another method's starts, all moved by `by_s` (its lean taken off)."""

    def run(root: Path, piece: Piece) -> list[tuple[float, float] | None]:
        return [g and (max(0.0, g[0] + by_s), g[1]) for g in inner(root, piece)]

    return run


def middle(*inner: Callable[..., Any]) -> Callable[..., Any]:
    """A method: the middle one of several methods' starts for each word."""

    def run(root: Path, piece: Piece) -> list[tuple[float, float] | None]:
        got = [m(root, piece) for m in inner]
        return [
            (float(np.median([g[0] for g in each])), float(np.median([g[1] for g in each])))
            for each in zip(*got, strict=True)
        ]

    return run


_PARAKEET: list[Any] = []


def parakeet(root: Path, piece: Piece) -> list[tuple[float, float] | None]:
    """A method: speech to text's own word times, for the words it heard right (matched in order)."""
    kept = root / "cache" / "parakeet" / (piece["id"] + ".json")
    if kept.exists():
        tokens = json.loads(kept.read_text())
    else:
        import mlx.core as mx
        from parakeet_mlx import from_pretrained

        if not _PARAKEET:
            _PARAKEET.append(from_pretrained(words.MODEL, dtype=mx.float32))
        tmp = root / "cache" / "parakeet" / "now.wav"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        sf.write(tmp, at_16k(piece), RATE)
        result = _PARAKEET[0].transcribe(str(tmp))
        tokens = [[t.text, float(t.start), float(t.end)] for s in result.sentences for t in s.tokens]
        kept.write_text(json.dumps(tokens))
    heard = words.words_of(tokens)
    out: list[tuple[float, float] | None] = [None] * len(piece["words"])
    match = difflib.SequenceMatcher(a=piece["words"], b=[clean(w["word"]) for w in heard], autojunk=False)
    for block in match.get_matching_blocks():
        for k in range(block.size):
            out[block.a + k] = (heard[block.b + k]["stt"][0], heard[block.b + k]["stt"][1])
    return out


def even(root: Path, piece: Piece) -> list[tuple[float, float] | None]:
    """A method that knows nothing: the words spread evenly, by their letters, over the sounding part."""
    import librosa

    y, sr = sound(piece)
    loud = librosa.effects.split(y, top_db=35)
    a, b = (loud[0][0] / sr, loud[-1][1] / sr) if len(loud) else (0.0, len(y) / sr)
    edges = np.cumsum([0] + [len(w) + 1 for w in piece["words"]]) / sum(len(w) + 1 for w in piece["words"])
    return [(a + (b - a) * edges[i], a + (b - a) * edges[i + 1]) for i in range(len(piece["words"]))]


BASE, LARGE, MMS = (
    "facebook/wav2vec2-base-960h",
    "facebook/wav2vec2-large-960h-lv60-self",
    "MahmoudAshraf/mms-300m-1130-forced-aligner",
)
METHODS: dict[str, Callable[[Path, Piece], list[tuple[float, float] | None]]] = {
    "even": even,
    "parakeet": parakeet,
    "parakeet+onset": onset(parakeet),
    "w2v-base": ctc(BASE),
    "w2v-base+onset": onset(ctc(BASE)),
    "w2v-base:gap": ctc(BASE, "gap"),
    "w2v-base:back": ctc(BASE, "back"),
    "w2v-base:gap+onset": onset(ctc(BASE, "gap")),
    "w2v-large:gap": ctc(LARGE, "gap"),
    "mms:gap": ctc(MMS, "gap"),
    "mms:back": ctc(MMS, "back"),
    "mms-55": shift(ctc(MMS), -0.055),
    "mms-55+onset": onset(shift(ctc(MMS), -0.055)),
    "trio": middle(shift(ctc(MMS), -0.055), shift(ctc(BASE), -0.08), shift(ctc(LARGE), -0.09)),
    "trio+onset": onset(middle(shift(ctc(MMS), -0.055), shift(ctc(BASE), -0.08), shift(ctc(LARGE), -0.09))),
    "w2v-large": ctc(LARGE),
    "w2v-large+onset": onset(ctc(LARGE)),
    "mms": ctc(MMS),
    "mms+onset": onset(ctc(MMS)),
}


def table(root: Path, names: list[str]) -> str:
    """Per kind of piece and method: words, share answered, the middle and 90th-centile miss of the start (ms), the
    share within 25, 50 and 100 ms, the middle signed miss (minus = early), and (starred) the middle miss and the
    share within 50 ms once the method's own lean over all solo singing is taken off."""
    rows = []
    todo = pieces(root)
    for name in names:
        got = json.loads((root / "results" / f"{name}.json").read_text())
        kinds: dict[str, list[float | None]] = {}
        for piece in todo:
            answer = got.get(piece["id"])
            if answer is None:
                continue
            for true, a in zip(piece["starts"], answer, strict=True):
                if true is None:
                    continue
                kinds.setdefault(piece["kind"], []).append(None if a is None else piece["a"] + a[0] - true)
        solo = [x * 1000 for k, v in kinds.items() if k[0] in "23" for x in v if x is not None]
        lean = float(np.median(solo)) if solo else 0.0
        for kind, errs in sorted(kinds.items()):
            e = np.array([x for x in errs if x is not None]) * 1000
            if not len(e):
                continue
            m = np.abs(e)
            rows.append(
                f"{kind:26} {name:18} {len(errs):5d} {len(e) / len(errs):5.0%} {np.median(m):6.0f} "
                f"{np.percentile(m, 90):6.0f} {np.mean(m <= 25):5.0%} {np.mean(m <= 50):5.0%} "
                f"{np.mean(m <= 100):5.0%} {np.median(e):+6.0f} {np.median(np.abs(e - lean)):6.0f} "
                f"{np.mean(np.abs(e - lean) <= 50):5.0%}"
            )
    head = f"{'kind':26} {'method':18} {'words':>5} {'ans':>5} {'med':>6} {'p90':>6} {'<25':>5} {'<50':>5} {'<100':>5} {'bias':>6} {'med*':>6} {'<50*':>5}"
    return "\n".join([head, *sorted(rows)])


def main(root: Path, names: list[str]) -> None:
    todo = pieces(root)
    (root / "results").mkdir(exist_ok=True)
    for name in names:
        out: dict[str, Any] = {}
        for n, piece in enumerate(todo):
            try:
                out[piece["id"]] = METHODS[name](root, piece)
            except (ValueError, KeyError, RuntimeError) as err:
                print(name, piece["id"], "failed:", str(err)[:100], file=sys.stderr)
            if n % 50 == 0:
                print(name, n, len(todo), file=sys.stderr, flush=True)
        (root / "results" / f"{name}.json").write_text(json.dumps(out))
    print(table(root, names))


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2:] or list(METHODS))
