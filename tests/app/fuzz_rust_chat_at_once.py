"""The chat page of the zpkt program in Rust, with its own renderer: random taps from two pages, and what goes wrong beside it.

ZPKT_RUST_PROGRAM=.../zpkt python -m tests.app.fuzz_rust_chat_at_once 0 40 --with stop

`--with outside`: another `zpkt daw set` edits the song meanwhile. `--with stop`: the program is stopped at some moment. The model
is invented. At the end the song has to hold just the edits that the chat's book says are in it, and the others' own."""

from __future__ import annotations

import argparse
import collections
import contextlib
import json
import multiprocessing
import os
import random
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from tests.app import test_chat_page as page
from tests.app.test_chat_in_rust import PROGRAM, Pages
from tests.daw.chat_song import KEY, OpenRouter, a_song
from zpkt.ableton_live import config

RUST = {"ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off"}  # the program does it all by itself
MESSAGES = ["hats down", "mute the pad please", "bigger kick", "hats quieter there", "make it bigger"]


def turns(book: Path) -> list[dict[str, Any]]:
    out = list[dict[str, Any]]()
    for line in book.read_text().splitlines() if book.is_file() else []:
        with contextlib.suppress(ValueError):  # it was stopped in the middle of the last one
            row = json.loads(line)
            if row["type"] == "turn":
                out = [*(turn for turn in out if turn["id"] != row["id"]), row]
    return out


def tapping(app: Any, dice: random.Random, steps: int) -> None:
    cards = dict[int, Any]()

    def last(path: str, **asked: Any) -> Any:
        return page.follow(app, page.ask(app, path, {"song": page.SONG, **asked})["job"])[-1]

    for _ in range(steps):
        what = dice.choice(["say", "say", "keep", "open", "now"])
        if what == "say" and (end := last("/say", text=dice.choice(MESSAGES)))["what"] == "done":
            cards[end["take"]["id"]] = end["take"]
        elif what == "keep" and (some := [card for card in cards.values() if len(card["keys"]) > 1]):
            card = dice.choice(some)
            last("/keep", id=card["id"], name=dice.choice(card["keys"])["key"], heard=[])
        elif what == "open":
            cards |= {card["id"]: card for card in page.ask(app, "/open", {"song": page.SONG})["takes"]}
        elif what == "now":
            page.ask(app, "/now?song=Secret%20name")


def one(folder: Path, seed: int, beside: str = "", steps: int = 4) -> list[str]:
    """What is wrong at the end of one run."""
    dice, out, others = random.Random(seed), list[str](), list[str]()
    song = a_song(folder)
    model = OpenRouter(lambda body: (time.sleep(dice.random() * 0.1), page.answer(body))[1])
    program = Pages({"ZPKT_CHAT_STAND_IN": str(model.server.server_address[1])})
    app = SimpleNamespace(url=program.url)
    page.page_of(app)

    def taps(n: int) -> None:
        try:
            tapping(app, random.Random(seed * 50 + n), steps)
        except (AssertionError, AttributeError, OSError) as why:
            if beside != "stop":
                out.append(f"the page got no answer: {why}")

    def sets() -> None:
        its = random.Random(seed * 50 + 49)
        for _ in range(4):
            time.sleep(its.random() * 0.4)
            line = f"{its.choice(['Hats', 'Kick', 'Clap'])}.pan=0.{its.randrange(1, 99)}"
            done = subprocess.run(
                [PROGRAM, "daw", "set", str(song.dir), line], capture_output=True, env={**os.environ, **RUST}
            )
            if done.returncode:
                out.append(f"another program could not edit the song: {done.stdout + done.stderr!r}")
            else:
                others.append(line)

    at_once = [threading.Thread(target=taps, args=(n,)) for n in range(2)] + [threading.Thread(target=sets)] * (beside == "outside")  # fmt: skip
    for thread in at_once:
        thread.start()
    if beside == "stop":
        time.sleep(0.1 + dice.random() * 1.5)
        program.runs.kill()
        program.runs.wait()
        subprocess.run(["pkill", "-9", "-f", str(folder)], check=False)  # and the commands that it had begun
    for thread in at_once:
        thread.join(120)
    out += ["a page waits for ever"] * any(thread.is_alive() for thread in at_once)
    if beside != "stop":
        program.end()
    model.close()
    book = next(iter((folder / "rig/daw/chat").glob("Secret*.jsonl")), Path())
    told = [line for turn in turns(book) if turn["kept"] not in ("now", "before") for line in turn["lines"]]
    held = json.loads((song.dir / "project.json").read_bytes()).get("edits", [])
    if collections.Counter(told + others) != collections.Counter(held):
        out.append("the song and the chat's book differ")
    return out


def _alone(asked: tuple[int, str]) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="zpkt-at-once-", ignore_cleanup_errors=True) as folder:
        names = {"DATA_DIR": "rig", "CONFIG_DIR": "config", "RIG_CONFIG": "rig.toml", "DAW_CHAT_KEY": "key.txt", "PAGE_SECRET_FILE": "secret"}  # fmt: skip
        os.environ |= {f"ZPKT_{name}": f"{folder}/{own}" for name, own in names.items()}
        os.environ |= {"ZPKT_DAW_CHAT": "true", "ZPKT_DAW_KEEP": "off"}
        (Path(folder) / "key.txt").write_text(KEY)
        config.rig.cache_clear()
        return one(Path(folder), *asked)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("first", type=int)
    parser.add_argument("last", type=int)
    parser.add_argument("--with", dest="beside", default="", choices=["", "outside", "stop"])
    args = parser.parse_args()
    seeds = range(args.first, args.last)
    with multiprocessing.get_context("fork").Pool(os.cpu_count(), maxtasksperchild=5) as pool:
        found = pool.map(_alone, [(seed, args.beside) for seed in seeds], chunksize=1)
    for seed, wrong in zip(seeds, found, strict=True):
        if wrong:
            print(f"seed {seed}: {'; '.join(wrong)}")
    print(f"{len(seeds)} runs, {sum(map(bool, found))} with a fault")


if __name__ == "__main__":
    main()
