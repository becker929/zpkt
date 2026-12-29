"""Damaged logs and garbled requests for the pages of zpkt daw: Rust answers as Python does, and never goes down.

python -m tests.daw.fuzz_pages_in_rust 0 40        the seeds; needs ZPKT_WORDS_DOOR (test_words_in_rust.py)

Where Python stops with an error of its own (the app says 500), Rust has to answer something.
"""

from __future__ import annotations

import collections
import contextlib
import http.client
import json
import random
import socket
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from tests.daw import test_pages_in_rust as pages

VALUES = [
    None,
    True,
    3,
    -1.5,
    "",
    "x",
    "é🥁",
    [],
    [3],
    {},
    {"do": "mute"},
    {"do": "mute", "track": "Hats"},
    "2026-12-01",
    [[]],
    "a" * 3000,
]
LOGS = ["shadow.jsonl", "transcripts.jsonl", "live-edits.jsonl", "plans/locked.json", "plans/tryout.jsonl",
        "examples/decisions.jsonl", "examples/answers.jsonl", "projects.json"]  # fmt: skip
PATHS = ["/daw/examples/next.json", "/daw/examples/answer", "/daw/examples/read", "/daw/examples/undo", "/daw/plans/next.json",
         "/daw/plans/answer", "/daw/plans/step", "/daw/plans/undo", "/daw/plans/again", "/daw/sheet/next.json",
         "/daw/sheet/answer", "/daw/sheet/undo", "/daw/examples/none"]  # fmt: skip


def bent(dice: random.Random, value: Any) -> Any:
    """The same thing with a value of another kind somewhere in it."""
    if dice.random() < 0.25 or not isinstance(value, dict | list) or not value:
        return dice.choice(VALUES)
    if isinstance(value, list):
        at = dice.randrange(len(value))
        return [*value[:at], bent(dice, value[at]), *value[at + 1 :]]
    key = dice.choice(list(value))
    if dice.random() < 0.3:
        return {k: v for k, v in value.items() if k != key}
    return value | {key: bent(dice, value[key])}


def damage(dice: random.Random, folder: Path) -> list[str]:
    """The same damage to the logs of both."""
    done = []
    for name in LOGS:
        files = [folder / who / "daw" / name for who in ("python", "rust")]
        if not files[0].exists() or dice.random() < 0.4:
            continue
        rows = files[0].read_text().splitlines()
        for _ in range(dice.randint(1, 4)):
            at, how = dice.randrange(len(rows)), dice.random()
            with contextlib.suppress(ValueError):
                if how < 0.6:
                    rows[at] = json.dumps(bent(dice, json.loads(rows[at])))
                elif how < 0.75:
                    rows[at] = rows[at][: dice.randint(0, len(rows[at]))]  # as a power cut leaves it
                else:
                    rows.insert(at, dice.choice(["", "null", "[]", "3", "{}", '"x"', "{", "\ufeff{}"]))
        text = "\n".join(rows) + dice.choice(["\n", "\n", ""])
        for file in files:
            file.write_text(text)
        done.append(name)
    return done


def main(first: int, last: int) -> int:
    asked = wrong = crashed = 0
    lenient = collections.Counter[str]()
    for seed in range(first, last):
        dice, patch = random.Random(seed), pytest.MonkeyPatch()
        folder = Path(tempfile.mkdtemp())
        patch.setattr(pages, "SEED", seed)
        pages.written(folder, patch)
        both = pages.Both(folder, patch)
        ids = ["t0", "t3", "nobody"]
        for turn in range(30):
            if turn == 12:
                done = damage(dice, folder)
            path = dice.choice(PATHS)
            looks = path.endswith(".json") or dice.random() < 0.1
            if looks:
                body, path = (
                    None,
                    path + dice.choice(["", "?aside=1", f"?skip={dice.choice(ids)}", "?skip=,,%20", "?x=1"]),
                )
            else:
                body = bent(dice, {"id": dice.choice(ids), "answer": dice.choice(["approved", "no edit", "keep", "neither"]),
                                   "edits": [{"do": "level", "track": "Hats", "by": -3}], "steps": [{"text": "hats 3 dB down"}],
                                   "good": [0], "written": "hats down 2 dB", "words": "", "text": "mute the clap", "heard": None,
                                   "edit": {"do": "mute", "track": "Clap"}, "skip": [], "aside": False})  # fmt: skip
            if path.endswith(("undo", "again")) and body is not None:
                body = {}  # nobody reads it
            asked += 1
            at = len(both.pairs)
            try:
                got = both.ask("GET" if looks else "POST", path, body)
            except Exception as why:  # Python's own error: the app says 500, and Rust still has to answer
                crashed += 1
                code = raw(both, "GET" if looks else "POST", path, body)
                if not 200 <= code < 600:
                    wrong += 1
                    print(seed, turn, path, body, f"{type(why).__name__}: {why}", "Rust says", code)
                continue
            ids += (
                [value["id"] for value in got.values() if isinstance(value, dict) and isinstance(value.get("id"), str)]
                if isinstance(got, dict)
                else []
            )
            what, want, have = both.pairs[at]
            if turn >= 12 and want[0] == 400 and have[0] in (200, 409):
                lenient[str(want[1])[:90]] += 1  # a damaged row stops Python, and Rust passes over it
                break
            if want != have:
                wrong += 1
                where, a, b = next(pages.apart(want, have))
                print(
                    f"{seed} {turn} {json.dumps(what)[:300]} after {done if turn >= 12 else []}\n  at {where}\n  python {a!r:.300}\n  rust   {b!r:.300}"
                )
                break
        for _ in range(20):
            noise(dice, both)
        assert raw(both, "GET", "/daw/plans/next.json", None) in (200, 400, 500), "the server went down"
        both.rust.end()
        patch.undo()
    print(f"seeds {first} to {last}: {asked} asked, {crashed} Python's own errors, {wrong} differ")
    print(f"where Python gave up on a damaged log: {dict(lenient)}")
    return min(wrong, 1)


def raw(both: pages.Both, method: str, path: str, body: Any) -> int:
    link = http.client.HTTPConnection(urllib.parse.urlsplit(both.url).netloc, timeout=20)
    try:
        link.request(method, path, None if body is None else json.dumps(body), both.head)
        return link.getresponse().status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        link.close()


def noise(dice: random.Random, both: pages.Both) -> None:
    """Bytes that are no request, or one that is cut off."""
    host = urllib.parse.urlsplit(both.url)
    good = f"POST /daw/plans/step HTTP/1.1\r\nHost: {host.netloc}\r\nCookie: {both.head['Cookie']}\r\nContent-Length: 12\r\n\r\n".encode()
    sent = bytearray(good + b'{"text": "x"}')
    for _ in range(dice.randint(1, 6)):
        at = dice.randrange(len(sent))
        sent[at : at + dice.randint(0, 5)] = bytes(dice.randrange(256) for _ in range(dice.randint(0, 5)))
    with (
        socket.create_connection((host.hostname or "", host.port or 0), timeout=5) as link,
        contextlib.suppress(OSError),
    ):
        link.sendall(bytes(sent[: dice.randint(0, len(sent))]))
        link.shutdown(socket.SHUT_WR)
        link.settimeout(5)
        while link.recv(4096):
            pass


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
