#!/bin/bash
# at most 2 minutes
# Asks nobody and costs nothing: it reads what 85-rules-it-has-not-seen wrote to /tmp/zpkt-agents, and prints it in short: a line
# for each kind of message, and what went wrong. All of it is made up. About 75 lines of up to 600 letters.
# Please show all of its output, uncut: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
"$PY" - <<'PYTHON' | cut -c1-640
import json
from pathlib import Path
from scripts import agent_asks as made_up
from scripts import time_agents as ta

rows = [json.loads(line) for name in ("fresh", "unseen") for file in [Path(f"/tmp/zpkt-agents/{name}.jsonl")] if file.is_file()
        for line in file.read_text().splitlines()]
rows = [row for row in rows if row.get("who") and row["way"] not in ("look", "host")]
asks = {ask["id"]: ask["ask"] for ask in ta.asks_of(ta.SIZES["fresh"])[1]}
whos = sorted({(row["who"], row["way"]) for row in rows})
print("right of all, the middle time of the right ones, and how many of all are right within a second")
print(f"{'':22}" + "".join(f"{who.replace('DeepSeek Flash', 'DS').replace('thinking', 'th.')} {way:7}".rjust(24) for who, way in whos))
for kind in dict.fromkeys(row["kind"] for row in sorted(rows, key=lambda row: (row["kind"][2:], row["kind"]))):
    line = f"{kind:22}"
    for who in whos:
        some = [row for row in rows if (row["who"], row["way"]) == who and row["kind"] == kind]
        good = sorted(row["took"]["made"] for row in some if row["verdict"] == "right")
        line += (f"{len(good)}/{len(some)} {good[len(good) // 2] if good else 0:.2f} s {sum(t <= 1 for t in good)}" if some else "-").rjust(24)
    print(line)
print(f"{'dollars for 100':22}" + "".join(f"{100 * sum(r['used']['cost'] for r in some) / len(some):.2f}".rjust(24)
      for who in whos for some in [[row for row in rows if (row["who"], row["way"]) == who]]))
print()
for quick, most in ((False, 24), (True, 22)):
    for row in [row for row in rows if row["verdict"] != "right" and (row["who"] == ta.QUICK) == quick][:most]:
        print(f"{row['who']}, {row['way']}, {row['ask']} {row['verdict']}: {asks.get(row['ask'], '')[:260]}\n   -> {row['failed'] or ' // '.join(' '.join(said.split()) for said in row['heard'])[:330]}")
PYTHON
now end
