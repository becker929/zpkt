"""Score an edit model on a blind test: orders in plain words that no model has trained on.

    python scripts/blind_test.py MODEL.gguf --blind blind.json --out answers.json
    python scripts/blind_test.py OLD.gguf --first "the sentence it reads first" --blind blind.json --out old.json

`scripts/blind-test.bin` is the blind test, encrypted. The key is not here, so the orders stay unseen.
No order is printed, and none is kept in the answers. `--all` adds the asks of tests/daw/data/plain_asks.json.
A model that fails or says nothing stops the run. It never counts as an order turned down.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from score_plain_edits import ASKS, judged, made_up

from zpkt.daw import say


def did(raw: list[str]) -> str:
    """The kinds of edit in the model's answer."""
    if not raw:
        return "not asked"  # the code stopped the order first
    try:
        return "+".join(str(e.get("do", e.get("op"))) for e in next(iter(json.loads(raw[0]).values())))
    except (ValueError, AttributeError, TypeError, StopIteration):
        return "broken answer"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("model")
    p.add_argument("--first", default="", help="the first form's opening sentence; none for the second form")
    p.add_argument("--blind", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--all", action="store_true")
    args = p.parse_args()
    known, real = json.loads(ASKS.read_text()), say.local(args.model)
    sets = {"blind": json.loads(args.blind.read_text())["unseen"]}
    if args.all:
        sets |= {"asks": known["asks"], "unseen": known["unseen"]}
    kept: list[dict[str, Any]] = []
    took: list[float] = []
    print(f"model {args.model}\ncode {say.__file__}")
    with tempfile.TemporaryDirectory() as folder:
        song = made_up(known["song"], Path(folder) / "song")
        for name, asks in sets.items():
            table, odd = dict[str, Counter[str]](), Counter[str]()
            for number, ask in enumerate(asks):
                raw: list[str] = []

                def model(text: str, form: dict[str, Any], raw: list[str] = raw) -> str:
                    began = time.perf_counter()
                    try:
                        raw.append(real(text, form))
                    except Exception as no:
                        sys.exit(f"STOPPED, the model failed: {no}")
                    if not raw[0]:
                        sys.exit("STOPPED, the model said nothing")
                    took.append(time.perf_counter() - began)
                    return raw[0]

                row = judged(song, ask, model, args.first)
                verdict, turned = row["verdict"], isinstance(ask["want"], str)
                for kind in (ask["about"], "NO EDIT WANTED" if turned else "REAL EDITS"):
                    table.setdefault(kind, Counter())[verdict] += 1
                if verdict != "right" or did(raw) == "broken answer":
                    odd[f"{ask['about']}: {verdict}, the model said {did(raw)}"] += 1
                kept.append({"set": name, "number": number, "verdict": verdict, "raw": raw, "said": row.get("said")})
            print(f"\n{name:18}{'right':>7}{'refused':>9}{'wrong edit':>12}{'of':>5}")
            for kind, n in sorted(table.items(), key=lambda item: item[0].isupper() and item[0] != "EQ"):
                print(f"{kind:18}{n['right']:7}{n['refused']:9}{n['wrong edit']:12}{n.total():5}")
            for what, times in odd.most_common():
                print(f"{times:4}  {what}")
    args.out.write_text(json.dumps(kept, indent=1))
    print(f"\n{len(took)} answers in {sum(took):.0f} s. All of them: {args.out}")


if __name__ == "__main__":
    main()
