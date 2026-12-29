"""Which run is best on the choosing messages, all judged by the same code from their kept answers.

    python night/choose.py SET ANSWERS_FOLDER > the table; the last line is "winner: NAME"

The rule was written down at 12:25 AM, before runs 3 to 5 had a score: right minus three times WRONG, after the adapters and
the checks. Five messages don't count, because phrases like them were in the order for some training examples.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from scripts import score_several as s  # noqa: E402

LEFT_OUT = {"A8", "A56", "A77", "B30", "B42"}


def main() -> None:
    given = json.loads(Path(sys.argv[1]).read_text())
    best, winner = -10_000, ""
    print(f"{'':16}{'of 200: model alone':>28}{'with adapters':>28}{'and checks':>28}{'of 195':>28}   points")
    for file in sorted(Path(sys.argv[2]).glob("*-choose.json")):
        name = file.stem.removesuffix("-choose")
        if name not in ("v1", "night-1", "night-2-short") and not name.startswith(("night-3", "night-4", "night-5", "night-6")):
            continue
        rows, n = json.loads(file.read_text())["trained"], {way: Counter[str]() for way in (*s.STAGES, "195")}
        for row, ask in zip(rows, given["asks"], strict=True):
            song = s.song_of(given["songs"][ask["song"]])
            edits, _whys = s.three_times(song, ask, row)
            for way in s.STAGES:
                n[way][s.judged(edits[way], ask, song.bars)["verdict"]] += 1
            if ask["id"] not in LEFT_OUT:
                n["195"][s.judged(edits["kept"], ask, song.bars)["verdict"]] += 1
        points = n["195"]["right"] - 3 * n["195"]["WRONG"]
        print(f"{name:16}" + "".join(f"{' / '.join(str(c[v]) for v in s.VERDICTS):>28}" for c in n.values()) + f"{points:>9}")
        if name != "v1" and points > best:
            best, winner = points, name
    print(f"winner: {winner}")


if __name__ == "__main__":
    main()
