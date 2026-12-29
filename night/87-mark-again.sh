#!/bin/bash
# at most 2 minutes
# Asks nobody and costs nothing: it reads the answers in /tmp/zpkt-agents and marks them again. My marking was wrong in one point:
# less delay on a track that has no delay changes nothing, but it counted as a mistake. The messages are made up. About 9 KB of
# output. Please show all of it, uncut: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
"$PY" - <<'PYTHON' | cut -c1-420 | sed -n 1,95p
import json
from collections import defaultdict
from pathlib import Path
from scripts import time_agents as ta

songs, asks = {}, {}
for size in ta.SIZES.values():
    some, more = ta.asks_of(size)
    songs |= some
    asks |= {a["id"]: a for a in more if a["kind"] not in ("vague", "none") and "before" not in a}
shown = []
for file in sorted(Path("/tmp/zpkt-agents").glob("*.jsonl")):
    rows = [json.loads(line) for line in file.read_text().splitlines()]
    rows = [r for r in rows if r.get("who") and r.get("way") not in ("look", "host") and r.get("ask") in asks and r["ask"][0] == "N"]
    if not rows:
        continue
    print(f"\n{file.name}: rules in new words, right before and now, the middle time of the right ones, right within a second")
    by = defaultdict(list)
    for r in rows:
        a = asks[r["ask"]]
        r["now"] = "right" if r["verdict"] == "right" or r["edits"] and ta.fits(r["edits"], a, songs[a["song"]]) else r["verdict"]
        by[r["who"], r["way"], r["kind"]].append(r)
        by[r["who"], r["way"], "all of these"].append(r)
        if r["now"] != "right":
            shown.append((r, a))
    for (who, way, kind), some in sorted(by.items()):
        good = sorted(r["took"]["made"] for r in some if r["now"] == "right")
        print(f"{who:28}{way:7}{kind:26}{sum(r['verdict'] == 'right' for r in some):3} {len(good):3} of {len(some):3}"
              f"{good[len(good) // 2] if good else 0:7.2f} s {sum(t <= 1 for t in good):4}")
print("\nstill not right, with some thinking")
for r, a in [pair for pair in shown if "no think" not in pair[0]["who"]][:14]:
    print(f"{r['who']}, {r['way']}, {r['ask']} {r['now']}: {a['ask'][:170]}\n   -> {r['failed'] or ' // '.join(' '.join(h.split()) for h in r['heard'])[-330:]}")
PYTHON
now end
