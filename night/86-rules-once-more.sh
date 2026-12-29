#!/bin/bash
# at most 20 minutes
# A rule can now name several kinds of track, which it lacked. DeepSeek with low and with no thinking, on 100 messages, of which 52
# are new. Then Sonnet on the twelve new ones that were written by hand. Then all of it in short.
# About 460 messages. It should cost under $2, and stops itself before $2.60. About 14 KB of output.
# Please show all of its output, uncut: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size again --only "DeepSeek Flash, no" --only "DeepSeek Flash, low" --most 2.2 --minutes 14 --out "$WORK/again.jsonl" | grep -v "^R[0-9]\|^N[0-9]\|^hard\|^whole\|^new\|429" | sed -n 1,16p
agents run --size own --only "Sonnet, low" --only "DeepSeek Flash, low" --most 0.4 --minutes 4 --out "$WORK/own.jsonl" | grep -v "429" | cut -c1-300
"$PY" - <<'PYTHON' | cut -c1-560
import json
from pathlib import Path
from scripts import time_agents as ta

rows = [json.loads(line) for line in Path("/tmp/zpkt-agents/again.jsonl").read_text().splitlines()]
rows = [row for row in rows if row.get("who") and row["way"] not in ("look", "host")]
asks = {ask["id"]: ask["ask"] for ask in ta.asks_of(ta.SIZES["again"])[1]}
whos = sorted({(row["who"], row["way"]) for row in rows})
print("\nright of all, the middle time of the right ones, and how many of all are right within a second")
print(f"{'':24}" + "".join(f"{who.replace('DeepSeek Flash', 'DS').replace('thinking', 'th.')} {way:7}".rjust(24) for who, way in whos))
for kind in dict.fromkeys(row["kind"] for row in sorted(rows, key=lambda row: (row["kind"][2:], row["kind"]))):
    line = f"{kind:24}"
    for who in whos:
        some = [row for row in rows if (row["who"], row["way"]) == who and row["kind"] == kind]
        good = sorted(row["took"]["made"] for row in some if row["verdict"] == "right")
        line += (f"{len(good)}/{len(some)} {good[len(good) // 2] if good else 0:.2f} s {sum(t <= 1 for t in good)}" if some else "-").rjust(24)
    print(line)
print(f"{'dollars for 100':24}" + "".join(f"{100 * sum(r['used']['cost'] for r in some) / len(some):.2f}".rjust(24)
      for who in whos for some in [[row for row in rows if (row["who"], row["way"]) == who]]))
print()
for quick, most in ((False, 20), (True, 14)):
    for row in [row for row in rows if row["verdict"] != "right" and (row["who"] == ta.QUICK) == quick][:most]:
        print(f"{row['who']}, {row['way']}, {row['ask']} {row['verdict']}: {asks.get(row['ask'], '')[:220]}\n   -> {row['failed'] or ' // '.join(' '.join(said.split()) for said in row['heard'])[:300]}")
PYTHON
now end
