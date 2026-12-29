#!/bin/bash
# at most 3 minutes
# Asks nobody and costs nothing: it reads what the last runs wrote to /tmp/zpkt-agents, and prints what DeepSeek got wrong there.
# The messages are made up. About 60 lines of up to 700 letters. Please show all of its output, uncut: the task that wrote this
# can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
"$PY" - <<'PYTHON' | cut -c1-900
import json
from pathlib import Path
from scripts import agent_asks as made_up
from scripts import time_agents as ta

rows = [json.loads(line) for line in Path("/tmp/zpkt-agents/rules.jsonl").read_text().splitlines()]
rows = [row for row in rows if row.get("who")]
asks = {ask["id"]: ask["ask"] for ask in made_up.riddles(ta.RULES_OF, 8)[1]} | {a["id"]: a["ask"] for a in ta.asks_of(ta.SIZES["hard"])[1]}
for kind in ("3 rules, 50 tracks", "5 rules, 60 tracks", "5 rules, 120 tracks", "6 rules, 200 tracks"):
    print(kind)
    for who in dict.fromkeys((row["who"], row["way"]) for row in rows):
        some = [row for row in rows if (row["who"], row["way"]) == who and row["kind"] == kind]
        right = sorted(row["took"]["made"] for row in some if row["verdict"] == "right")
        if some: print(f"  {who[0]}, {who[1]}: {len(right)} of {len(some)}" + (f", {right[len(right) // 2]:.2f} s in the middle, {right[-1]:.2f} s at most" if right else ""))
print()
n = 0
for row in rows:
    if row["who"] == ta.QUICK and row["way"] == "picks" and row["verdict"] != "right" and n < 28:
        n += 1
        print(f"{row['ask']} {row['verdict']}: {asks.get(row['ask'])}\n   -> {' // '.join(' '.join(said.split()) for said in row['heard'])}")
for row in rows:
    if row["who"] != ta.QUICK and row["verdict"] != "right":
        print(f"{row['who']}, {row['way']}, {row['ask']} {row['verdict']}: {asks.get(row['ask'], '')[:300]}\n   -> {row['failed'] or ' // '.join(' '.join(said.split()) for said in row['heard'])[:300]}")
PYTHON
now end
