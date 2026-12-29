"""How near the training data comes to the tests, in counts only: no order and no wording is printed.

    python scripts/blind_counts.py FOLDER --blind blind.json

FOLDER is a `scripts/plain_edits` folder: patterns.tsv, and train.jsonl in data/. Two orders have the same wording when
only names, numbers, bars, "the" and marks are different. If many more asks than blind orders have a twin in training,
then the training data was written with the asks in view.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

ASKS = Path(__file__).resolve().parents[1] / "tests/daw/data/plain_asks.json"
MORE = ["hihats", "hi-hats", "hi hats", "hat", "the vocal", "vocal", "vox", "acid", "lead", "drum group", "drum bus"]
MORE += ["drum", "master", "mix", "verb", "rev", "A-Reverb", "B-Delay", "dly"]
BACK = "I'd like the {t} from {b} to start at {g} instead"


def wording(text: str, names: list[str]) -> tuple[str, ...]:
    names = names + [re.sub(r"^[AB]-", "", name) for name in names]
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "T", text, flags=re.I)
    text = re.sub(r"^(ok|hey,|please|can you|so|now|actually,) ", "", text.lower().strip())
    text = re.sub(r"[.!]?( please| thanks)?[.!]*$", "", text)
    text = re.sub(r"\d+(\.\d+)?", "#", text).replace("the t", "t")
    text = re.sub(r"(minus |-|\+)?#(\.#)?( ?(dbs?|decibels|hz|khz|k|%|percent))?", "N", text)
    text = re.sub(r"\bbars? N( ?(to|-|through|and) ?N)?", "B", text)
    return tuple(re.sub(r"[^\w' ]+", " ", text).split())


def near(one: frozenset[str], held: set[frozenset[str]]) -> float:
    return max((len(one & other) / len(one | other) for other in held if one | other), default=0.0)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("folder", type=Path)
    p.add_argument("--blind", type=Path, required=True)
    args = p.parse_args()
    known = json.loads(ASKS.read_text())
    names = [*MORE, *(row[0] for row in known["song"]["tracks"])]
    seen, master, sends, count = set[tuple[str, ...]](), Counter[str](), Counter[str](), 0
    for line in (args.folder / "data/train.jsonl").read_text().splitlines():
        told, said, answer = (m["content"] for m in json.loads(line)["messages"])
        song, edits = json.loads(told.split("SONG:")[1]), json.loads(answer)["edits"]
        seen.add(wording(said, song["tracks"] + song["returns"]))
        count += 1
        if song["tracks"] == ["Main"] and len(edits) == 1:
            master[edits[0]["do"]] += 1
        if edits[0]["do"] == "send" and re.search(r"\bsend (at )?-\d", said):
            sends["a change" if "by" in edits[0] else "a new level"] += 1
    print(f"{count} examples, {len(seen)} wordings")
    bags, sets = {frozenset(w) for w in seen}, dict[str, list[dict[str, Any]]]()
    sets |= {"asks": known["asks"], "unseen": known["unseen"], "blind": json.loads(args.blind.read_text())["unseen"]}
    for name, rows in sets.items():
        words = [wording(row["say"], names) for row in rows]
        close = [near(frozenset(w), bags) for w in words]
        print(
            f"{name:8} of {len(rows):3}: same wording in training {sum(w in seen for w in words):3}, "
            f"near it {sum(n >= 0.6 for n in close):3}, far from it {sum(n < 0.35 for n in close):3}"
        )
    print("fix 1, 'send -12 dB' is taught as:", dict(sends))
    print("fix 2, orders about the master alone:", dict(master))
    rows = [line for line in (args.folder / "patterns.tsv").read_text().splitlines() if "\t" in line]
    print("fix 3, the pattern to put back is there:", any(BACK in row for row in rows), "of", len(rows), "patterns")


if __name__ == "__main__":
    main()
