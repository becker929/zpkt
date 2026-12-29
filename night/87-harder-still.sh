#!/bin/bash
# at most 12 minutes
# DeepSeek gets nearly all of the last messages right, so here are harder ones: sums with the levels of other tracks, two places at
# once, either of two effects. 32 of them, for DeepSeek low in one request and with all sentences at once, and for Sonnet.
# About 110 requests to openrouter.ai. It should cost under $1, and stops itself before $1.90. About 13 KB of output.
# Please show all of its output, uncut: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size harder --only "DeepSeek Flash, low" --most 0.7 --minutes 5 --out "$WORK/harder.jsonl" | grep -v "^H[0-9]\|429" | sed -n 1,14p
agents run --size "harder, once" --only "Sonnet, low" --most 1.2 --minutes 5 --out "$WORK/harder-sonnet.jsonl" | grep -v "^H[0-9]\|429" | sed -n 1,14p
"$PY" - <<'PYTHON' | cut -c1-620
import json
from pathlib import Path
from scripts import time_agents as ta

rows = [json.loads(line) for name in ("harder", "harder-sonnet") if (f := Path(f"/tmp/zpkt-agents/{name}.jsonl")).exists()
        for line in f.read_text().splitlines()]
rows = [row for row in rows if row.get("who") and row["way"] not in ("look", "host")]
asks = {ask["id"]: ask for ask in ta.asks_of(ta.SIZES["harder"])[1]}
whos = sorted({(row["who"], row["way"]) for row in rows})
print("\nright of all, the middle time of the right ones, and how many of all are right within a second")
print(f"{'':28}" + "".join(f"{who} {way}".rjust(30) for who, way in whos))
for kind in dict.fromkeys(row["kind"] for row in sorted(rows, key=lambda row: row["kind"])):
    line = f"{kind:28}"
    for who in whos:
        some = [row for row in rows if (row["who"], row["way"]) == who and row["kind"] == kind]
        good = sorted(row["took"]["made"] for row in some if row["verdict"] == "right")
        line += (f"{len(good)}/{len(some)} {good[len(good) // 2] if good else 0:.2f} s {sum(t <= 1 for t in good)}" if some else "-").rjust(30)
    print(line)
print(f"{'dollars for 100':28}" + "".join(f"{100 * sum(r['used']['cost'] for r in some) / len(some):.2f}".rjust(30)
      for who in whos for some in [[row for row in rows if (row["who"], row["way"]) == who]]))
print()
for row in [row for row in rows if row["verdict"] != "right"][:18]:
    ask, song = asks[row["ask"]], None
    want = {(e["do"], e["track"]) for e in ask["want"]}
    made = {(e["do"], e["track"]) for e in row["edits"]}
    print(f"{row['who']}, {row['way']}, {row['ask']} {row['verdict']}: {ask['ask'][:230]}\n   missing {sorted(want - made)[:4]}, too many {sorted(made - want)[:4]}"
          f"\n   -> {row['failed'] or ' // '.join(' '.join(said.split()) for said in row['heard'])[:240]}")
PYTHON
now end
