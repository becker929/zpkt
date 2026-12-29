#!/bin/bash
# at most 5 minutes
# Is the data for LFM3 (scripts/edit_dataset/v4) made from the same wordings as the data for the smaller model? It reads
# those files and prints counts, names of fields and names of files. It prints no message and changes nothing.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
cd "$MAIN/scripts/edit_dataset" || exit 1
find . -type f \( -name "*.py" -o -name "*.tsv" -o -name "*.jsonl" -o -name "*.json" \) -size +0 | grep -v __pycache__ | xargs ls -l | awk '{print $5, $NF}' | sort -k2 | head -60
echo "== what v4 reads or imports"
grep -nE "^(from|import) |patterns|\.tsv|generate|open\(|read_text|say_daw|v3" v4/generate_v4.py v4/schema.py | cut -c1-150 | head -40
"$MAIN/.venv/bin/python" - <<'PY'
import collections, json, pathlib, re

def shape(text):
    """Without numbers and capitals. Names are masked where the row says them."""
    return " ".join(re.sub(r"[-+]?\d[\d.,]*(?:k|db|hz|%)?", "#", re.sub(r"[^\w#%+\- ]", " ", text.lower())).split())

def keys(x, deep=0):
    if isinstance(x, dict):
        return {k: keys(v, deep + 1) if deep < 2 else type(v).__name__ for k, v in x.items()} if len(x) < 25 else f"dict of {len(x)}"
    return [keys(x[0], deep + 1), len(x)] if isinstance(x, list) and x else type(x).__name__

def words(row):
    """What the user says in a row, and the names that its song has."""
    said, names = [], set()
    def walk(x, key=""):
        if isinstance(x, dict):
            if x.get("role") == "user" and isinstance(x.get("content"), str): said.append(x["content"])
            for k, v in x.items(): walk(v, k)
        elif isinstance(x, list):
            for v in x: walk(v, key)
        elif isinstance(x, str):
            if key in ("message", "sentence", "text", "prompt", "user", "input") and len(x) < 600: said.append(x)
            for m in re.finditer(r'(?:SONG:|"tracks":|"returns":)\s*(\[[^\]]*\]|\{.*)', x):
                names.update(re.findall(r'"([^"]{2,30})"', m[1]))
    walk(row)
    return (said[0] if said else ""), names

def shapes(path):
    out, n = collections.Counter(), 0
    for line in path.open():
        row = json.loads(line); n += 1
        text, names = words(row)
        for name in sorted(names, key=len, reverse=True):
            text = re.sub(rf"\b{re.escape(name)}\b", "_", text, flags=re.I)
        if text: out[shape(text)] += 1
    return out, n

sets = {}
for path in sorted(pathlib.Path(".").rglob("*.jsonl")):
    try:
        with path.open() as f: print(path, "a row:", json.dumps(keys(json.loads(f.readline())))[:500])
        sets[str(path)] = shapes(path)
        print("   rows", sets[str(path)][1], "with words", sum(sets[str(path)][0].values()), "different wordings", len(sets[str(path)][0]))
    except Exception as why:
        print(path, "not read:", type(why).__name__)
new = {k: v for k, v in sets.items() if k.startswith("v4/") and "meta" not in k}
for name, (mine, _) in new.items():
    for other, (theirs, _n) in sets.items():
        if other != name and "meta" not in other:
            both = set(mine) & set(theirs)
            print(f"{name}: {sum(mine[s] for s in both)} of {sum(mine.values())} rows ({len(both)} wordings) also in {other}")
PY
echo "done"
