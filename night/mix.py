"""The examples of one training run, in the form that Gemini's trainer reads.

    python night/mix.py --theirs scripts/edit_dataset/v4 --out FOLDER --old 2600 --hand 1800 --made 3600

It reads Gemini's examples and night/examples.jsonl.gz, and writes train, valid and their meta files to FOLDER. Gemini's
rows are taken over as they are. Ours are written like the first of them: the same fields, with our words in them. It
prints counts and the names of fields, never a message.
"""

from __future__ import annotations

import argparse
import copy
import gzip
import json
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1]))
from scripts import short_form  # noqa: E402

from zpkt.daw import say_several  # noqa: E402

Row = dict[str, Any]
HERE = Path(__file__).parent


def lines(path: Path) -> list[Row]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def said_in(row: Row) -> dict[str, str]:
    """The three texts of a row with chat turns."""
    turns = next(
        (v for v in row.values() if isinstance(v, list) and v and isinstance(v[0], dict) and "role" in v[0]), None
    )
    if turns is None:
        sys.exit(f"no chat turns in a row with the fields {sorted(row)}")
    by = {t["role"]: t["content"] for t in turns}
    return {"system": by["system"], "message": by["user"], "answer": by["assistant"]}


def as_json(text: Any) -> Any:
    try:
        return json.loads(text) if isinstance(text, str) and text[:1] in "{[" else None
    except ValueError:
        return None


def song_in(system: str) -> Any:
    return json.loads(system[system.index("SONG:") + 5 :].strip().splitlines()[0])


def like(value: Any, old: dict[str, Any], new: dict[str, Any], put: Counter[str], key: str = "") -> Any:
    """`value` with every place of the old example taken by the new one."""
    for name in ("system", "message", "answer"):
        if value == old[name] and isinstance(value, str):
            put[name] += 1
            return new[name]
    for name in ("whole", "edits", "song"):
        if value == old[name] and not isinstance(value, str):
            put["answer" if name != "song" else name] += 1
            return copy.deepcopy(new[name])
        if (read := as_json(value)) is not None and read == old[name]:
            put["answer" if name != "song" else name] += 1
            return json.dumps(new[name], separators=(",", ":"), ensure_ascii=False)
    if isinstance(value, dict):
        return {k: like(v, old, new, put, k) for k, v in value.items()}
    if isinstance(value, list):
        if key in ("tracks", "returns") and value == old["song"].get(key):
            return list(new["song"].get(key, []))
        return [like(v, old, new, put, key) for v in value]
    if isinstance(value, str) and old["message"] in value and old["system"] in value:  # all of it as one text
        put["message"] += 1
        put["answer"] += old["answer"] in value
        return (
            value.replace(old["system"], new["system"])
            .replace(old["message"], new["message"])
            .replace(old["answer"], new["answer"])
        )
    if key in ("category", "kind", "source", "pattern", "family", "template"):
        return "night"
    return value


def told(texts: dict[str, str]) -> dict[str, Any]:
    whole = json.loads(texts["answer"])
    return {**texts, "whole": whole, "edits": whole["edits"], "song": song_in(texts["system"])}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--theirs", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--old", type=int, default=0, help="examples of Gemini's")
    p.add_argument("--hand", type=int, default=0, help="written one by one")
    p.add_argument("--made", type=int, default=0, help="from night/make_data.py")
    p.add_argument("--more", type=int, default=0, help="written one by one later, for what run 1 got wrong (more.jsonl.gz)")
    p.add_argument("--more2", type=int, default=0, help="a second set of those, written after run 2 (more2.jsonl.gz)")
    p.add_argument("--short", action="store_true", help="answers in the form of scripts/short_form.py, Gemini's rows too")
    p.add_argument("--most", type=int, default=1700, help="letters in one example of ours, so that two fit into memory")
    p.add_argument("--seed", type=int, default=5)
    args = p.parse_args()
    r = random.Random(args.seed)
    ours = [json.loads(line) for line in gzip.open(HERE / "examples.jsonl.gz", "rt", encoding="utf-8")]
    ours = [row for row in ours if sum(len(row[k]) for k in ("system", "message", "answer")) <= args.most]
    theirs, metas = lines(args.theirs / "train.jsonl"), lines(args.theirs / "train_meta.jsonl")
    if len(theirs) != len(metas):
        sys.exit(f"{len(theirs)} rows and {len(metas)} metas")
    first = next((i for i, row in enumerate(theirs) if len(json.loads(said_in(row)["answer"])["edits"]) > 1), 0)
    shape, meta, old = theirs[first], metas[first], told(said_in(theirs[first]))
    print("fields of a row:", sorted(shape), "of a meta:", sorted(meta))

    def written(row: dict[str, str]) -> tuple[Row, Row]:
        new, put, also = told(row), Counter[str](), Counter[str]()
        if args.short:  # the meta file keeps the JSON
            new["system"] = new["system"].replace(say_several.FIRST, short_form.FIRST)
        read = {**new, "answer": short_form.shorter(new["edits"])} if args.short else new
        one, two = like(shape, old, read, put), like(meta, old, new, also)
        if not (put["message"] and put["answer"] and also["message"] and also["answer"]):
            sys.exit(f"the fields are not understood: {dict(put)}, {dict(also)}")
        return one, two

    hand = [row for row in ours if row["from"].startswith("hand")]
    hand.sort(key=lambda row: row["from"])  # each of them once, then again in another song
    made = [row for row in ours if row["from"] == "made"]
    late = [json.loads(line) for line in gzip.open(HERE / "more.jsonl.gz", "rt", encoding="utf-8")]
    late = [row for row in late if sum(len(row[k]) for k in ("system", "message", "answer")) <= args.most]
    late.sort(key=lambda row: row["from"])
    last = [json.loads(line) for line in gzip.open(HERE / "more2.jsonl.gz", "rt", encoding="utf-8")]
    last = [row for row in last if sum(len(row[k]) for k in ("system", "message", "answer")) <= args.most]
    last.sort(key=lambda row: row["from"])
    if len(late) < args.more or len(last) < args.more2:
        sys.exit(f"there are only {len(late)} and {len(last)} later ones")
    if len(hand) < args.hand or len(made) < args.made or len(theirs) < args.old:
        sys.exit(f"there are only {len(theirs)}, {len(hand)} and {len(made)}")
    picked = r.sample(range(len(theirs)), args.old)
    train = [written(said_in(theirs[i])) if args.short else (theirs[i], metas[i]) for i in picked]
    train += [written(row) for row in [*hand[: args.hand], *made[: args.made], *late[: args.more], *last[: args.more2]]]
    r.shuffle(train)
    valid = [written(row) for row in ours if row["from"] == "valid"]
    r.shuffle(valid)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, rows in (("train", train), ("valid", valid)):
        for ending, k in (("", 0), ("_meta", 1)):
            (args.out / f"{name}{ending}.jsonl").write_text(
                "".join(json.dumps(row[k], ensure_ascii=False) + "\n" for row in rows)
            )
    print(
        f"{len(train)} to train on: {args.old} of Gemini's, {args.hand} by hand, {args.made} made, {args.more} and {args.more2} by hand later. {len(valid)} to look at meanwhile"
    )


if __name__ == "__main__":
    main()
