"""What kept answers got wrong on a set of messages, in kinds and numbers: no message, no name of a track.

    python night/why_wrong.py SET ANSWERS [stage]

One line for each message that is not right: its number, the edits asked for, and each difference. "level.bars 33-48>33-40"
is a level edit that should have bars 33 to 48 and got 33 to 40. "+cut" is an edit too many, "-send" one too few, and
"(refused)" one that the model had right and the checks took away.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1]))
from scripts import score_several as s  # noqa: E402

NAMES = ("track", "return", "device", "knob", "part", "for")
Edit = dict[str, Any]


def shown(value: Any) -> str:
    return "-".join(map(str, value)) if isinstance(value, (list, tuple)) else "none" if value is None else str(value)


def apart(want: Edit, got: Edit) -> list[str]:
    out = list[str]()
    for key in sorted({*want, *got}):
        if want.get(key) != got.get(key):
            out.append(key if key in NAMES else f"{key} {shown(want.get(key))}>{shown(got.get(key))}")
    return out


def differences(want: list[Edit], got: list[Edit], said: list[Edit]) -> list[str]:
    left, more = [e for e in want if e not in got], [e for e in got if e not in want]
    for e in got:  # one that is there twice
        if e in want and got.count(e) > want.count(e) and e not in more:
            more.append(e)
    out = list[str]()
    for _ in range(min(len(left), len(more))):
        pairs = [(len(apart(a, b)) + (a["do"] != b["do"]) + (a.get("track") != b.get("track")), i, j)
                 for i, a in enumerate(left) for j, b in enumerate(more)]  # fmt: skip
        far, i, j = min(pairs)
        if far > 3:
            break
        a, b = left.pop(i), more.pop(j)
        out.append(f"{a['do']}." + ", ".join(apart(a, b)))
    out += [f"-{e['do']}{' (refused)' if e in said else ''}" for e in left]
    out += [f"+{e['do']}" + (f" bars {shown(e['bars'])}" if e.get("bars") else "") for e in more]
    return out or ["the order, or an open part"]


def main() -> None:
    given, held = json.loads(Path(sys.argv[1]).read_text()), json.loads(Path(sys.argv[2]).read_text())
    stage = sys.argv[3] if len(sys.argv) > 3 else "kept"
    kinds = Counter[str]()
    for row, ask in zip(held["trained"], given["asks"], strict=True):
        song = s.song_of(given["songs"][ask["song"]])
        edits, _whys = s.three_times(song, ask, row)
        if (verdict := s.judged(edits[stage], ask, song.bars)["verdict"]) == "right":
            continue
        alone = s.judged(edits["said"], ask, song.bars)["verdict"]

        def flat(some: list[Edit], bars: int = song.bars) -> list[Edit]:
            return [dict(s.plain(e, bars)) for e in some if e["do"] not in ("ask", "cannot")]

        opens = [e["do"] for e in ask["want"] if e["do"] in ("ask", "cannot")]
        gave = [e["do"] for e in edits[stage] if e["do"] in ("ask", "cannot")]
        about = [differences(flat(w), flat(edits[stage]), flat(edits["said"])) for w in (ask["want"], *ask.get("also", []))]
        best = min(about, key=len)
        kinds.update(d.split(" ")[0] for d in best)
        print(f"{ask.get('id')} {verdict} (alone {alone}) of {len(ask['want'])}: {'; '.join(best)}"
              + (f" | open {opens}, got {gave}" if opens or gave else ""))  # fmt: skip
    print("most often:", ", ".join(f"{n} x {k}" for k, n in kinds.most_common(12)))


if __name__ == "__main__":
    main()
