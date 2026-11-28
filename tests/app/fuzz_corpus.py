"""Make the bus fuzzer's seeds from a recorded run (make fuzz-corpus): the calls that worked, at most six shapes of
arguments per command, none over 4 kB.

    python tests/app/fuzz_corpus.py RAW.jsonl OUT.jsonl
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def main(raw: str, out: str) -> None:
    seen: set[tuple[str, str, tuple[str, ...]]] = set()
    per_kind: Counter[str] = Counter()
    rows = []
    for line in Path(raw).read_text().splitlines():
        r = json.loads(line)
        sig = (r["kind"], r["who"], tuple(sorted(r["args"])))
        if r["status"] != 200 or sig in seen or per_kind[r["kind"]] >= 6 or len(json.dumps(r["args"])) > 4000:
            continue
        seen.add(sig)
        per_kind[r["kind"]] += 1
        rows.append({"kind": r["kind"], "who": r["who"], "args": r["args"]})
    with open(out, "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    print(f"{len(rows)} seeds for {len(per_kind)} commands")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
