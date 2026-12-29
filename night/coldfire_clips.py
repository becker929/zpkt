"""Short clips to compare by ear: COLDFIRE and our own distortion on the same bars, made equally loud. Used by night/69-*.sh.

    python coldfire_clips.py PLAY OUT     # PLAY: our program; OUT: the folder that keeps the clips and the fits' numbers

Nothing is played aloud. Each pair has the same eight seconds, those with the most sound, and one change of loudness for both.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import numpy as np
from scipy.io import wavfile

import coldfire_beside as beside
import coldfire_fit as fits

RATE, FOLDER = fits.RATE, fits.FOLDER
PAIRS = {
    "1-kick-group": (2, 3), "2-other-kick-group": (7,), "3-kick-pad": (0,), "4-kick-pad-two": (1,), "5-other-kick": (4,),
}  # fmt: skip


def loaded(name: str) -> np.ndarray:
    return np.load(FOLDER / f"{name}.npy").astype(np.float64)


def ours(play: str, k: int, x: np.ndarray) -> np.ndarray:
    way = min(beside.WIRED[k], key=list(beside.WIRED[k]).index)
    return beside.ours(play, k, beside.written(k, way, fits.parameters(k), fits.told_hz(k)), x)[0]


def pair(play: str, out: Path, name: str, chain: tuple[int, ...]) -> str:
    first, last = chain[0], chain[-1]
    real = loaded(f"{last}.out")
    made = ours(play, first, loaded(f"{first}.in"))
    if last != first:
        made = ours(play, last, loaded(f"{last}.in") + made - loaded(f"{first}.out"))
    size = min(8 * RATE, real.shape[1])
    power = np.r_[0.0, np.cumsum((real**2).sum(0))]
    # The eight seconds with the most sound, looked for every quarter of a second.
    starts = np.arange(0, real.shape[1] - size + 1, RATE // 4)
    at = int(starts[np.argmax(power[starts + size] - power[starts])])
    a, b = real[:, at : at + size], made[:, at : at + size]
    off = beside.apart(a, b)
    b = b * (a.std() / (b.std() + 1e-12))
    loud = 0.89 / max(np.abs(a).max(), np.abs(b).max())
    fade = np.minimum(1.0, np.minimum(np.arange(size), np.arange(size)[::-1]) / 441)
    for which, sound in (("real", a), ("ours", b)):
        wavfile.write(out / f"{name}-{which}.wav", RATE, np.round(sound * loud * fade * (2**31 - 1)).astype(np.int32).T)
    return f"{name}: {off}"


def main() -> None:
    play, out = sys.argv[1], Path(sys.argv[2]).expanduser()
    (out / "numbers").mkdir(parents=True, exist_ok=True)
    lines = ["Each pair: the same eight seconds through COLDFIRE (real) and through our own distortion (ours), equally loud.", ""]
    for name, chain in PAIRS.items():
        try:
            lines.append(pair(play, out, name, chain))
        except Exception as error:  # the others are still worth having
            lines.append(f"{name}: not made: {type(error).__name__}: {error}")
        print(lines[-1], flush=True)
    (out / "how-close.txt").write_text("\n".join(lines) + "\n")
    for found in [*FOLDER.glob("found-*.json"), *(FOLDER / f"ours-{k}.txt" for k in beside.WIRED)]:
        if found.exists():
            shutil.copy2(found, out / "numbers" / found.name)
    for part in sorted({p for ways in beside.WIRED.values() for parts in ways.values() for p in parts if p != "dry"}):
        book = {}
        for found in [FOLDER / f"found-{part}.json", *FOLDER.glob(f"found-{part}.[0-9].json")]:
            book |= json.loads(found.read_text()) if found.exists() else {}
        best = min((n for n in book if ", up to" not in n), key=lambda n: book[n]["off"], default=None)
        if best:
            print(f"{part}: {best}, {beside.db(book[best]['off']):.1f} dB: {' '.join(f'{float(v):.5g}' for v in book[best]['p'])}")
    print(f"{len(list(out.glob('*.wav')))} clips, {sum(f.stat().st_size for f in out.rglob('*') if f.is_file()) / 1e6:.0f} MB in all")


if __name__ == "__main__":
    main()
