"""Several models, two pages, another program and a sudden stop, all at once on one song (zpkt-daw/crates/zpkt-chat/src/chat/pool.rs).

ZPKT_RUST_PROGRAM=.../zpkt ZPKT_SEEDS=0-200 pytest -n 4 tests/app/fuzz_several_models_in_rust.py

The models are invented: they answer late, with nothing, with broken lines, with a fault, or with many versions. The promises:
the song holds just what the cards say is in it, a pick puts in the very lines that were heard, a version keeps its name, each
question ends, a message goes from an unsure model to the next one and to nobody twice, and with everything taken out the song is the
first one again."""

from __future__ import annotations

import collections
import json
import os
import random
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.app import test_chat_in_rust as in_rust
from tests.app.fuzz_rust_chat_at_once import PROGRAM, RUST, turns
from tests.app.test_several_models_in_rust import SONG, UNSURE, Page, Row, level, lines, page, small, song
from zpkt.daw import runs

__all__ = ["page"]
FIRST, LAST = (int(n) for n in os.environ.get("ZPKT_SEEDS", "0-8").split("-"))
OUT = ("now", "before")
pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


def answers(dice: random.Random, small_one: bool) -> Callable[[str], str]:
    def one(_text: str) -> str:
        time.sleep(dice.random() * 0.5)
        track, by = dice.choice(["Kick", "Hats", "Clap", "Pad"]), dice.choice([-1, -2, -3, 2])
        if small_one:
            return dice.choice([small(track, by), small(track, by), "{", ""])
        many = "\n".join(
            json.dumps({"do": "reading", "says": f"way {n}"})
            + "\n"
            + level(track, -n, dice.choice(["Softer", f"No. {n}"]))
            for n in range(1, dice.randrange(3, 9))
        )
        return dice.choice([level(track, by), level(track, by, "Softer"), many, "No.", UNSURE, UNSURE, '{"do":"level","tr', level("Cowbell", 1), "!cut"])  # fmt: skip

    return one


def book() -> Path:
    return next(file for file in (runs.home() / "chat").glob("*.jsonl") if file.name != "picks.jsonl")


def held(outside: list[str]) -> str:
    """What is wrong with the song, or ""."""
    told = collections.Counter(line for turn in turns(book()) if turn["kept"] not in OUT for line in turn["lines"])
    has, told = collections.Counter(lines()), told + collections.Counter(outside)
    return "" if has == told else f"missing {told - has}, too many {has - told}"


def chains() -> list[str]:
    """What is wrong with the way that messages went from one model to the next."""
    wrong, order = list[str](), ["lfm3", "deepseek", "claude"]
    rows = [json.loads(line) for line in book().read_text().splitlines()]
    went = [(row["seq"], row["to"]) for row in rows if row["type"] == "ask" and "passed" in row]
    wrong += [f"{to} got message {seq} twice by itself" for (seq, to), n in collections.Counter(went).items() if n > 1]
    for turn in turns(book()):
        replies = turn.get("replies") or []
        for n, reply in enumerate(replies):
            if reply["state"] == "thinking":
                wrong.append(f"message {turn['id']} still waits for {reply['by']}")
            if to := reply.get("passed"):
                if reply["made"] if "made" in reply else reply["state"] != "passed":
                    wrong.append(f"{reply['by']} passed message {turn['id']} on, and has an edit of it")
                if order.index(to) <= order.index(reply["by"]) or not any(
                    after["by"] == to for after in replies[n + 1 :]
                ):
                    wrong.append(f"message {turn['id']} went from {reply['by']} to {to}, who has no answer after it")
    return wrong


def tapping(one: Page, dice: random.Random, steps: int, wrong: list[str], names: dict[tuple[int, str], str]) -> None:
    cards, going = dict[int, Row](), list[Row]()

    def see(take: Row) -> None:
        if take["rev"] >= cards.get(take["id"], take)["rev"]:
            cards[take["id"]] = take
        for key in take["keys"][1:]:
            name = names.setdefault((take["id"], key["key"]), key["name"])
            if key["key"] != "after" and name != key["name"]:
                wrong.append(f"a version changed its name from {name} to {key['name']}")

    for _ in range(steps):
        what, ready = dice.random(), [card for card in cards.values() if len(card["keys"]) > 1]
        if what < 0.5 or not ready:
            of, to = dice.choice([None, None, *cards]), dice.choice(["deepseek", "claude", "lfm3"])
            try:
                going.append({**one.send(to, dice.choice(["hats down 2 dB", "make the kick bigger"]), of), "to": to})
            except AssertionError as why:
                if "still at it" not in str(why) and "not here any more" not in str(why):
                    wrong.append(f"a message was refused: {why}")
        elif what < 0.6 and going:
            sent = dice.choice(going)
            one.ask("/stop", {"song": SONG, "id": sent["id"], "to": sent["to"]})
        elif what < 0.65:
            for take in one.takes():
                see(take)
        else:
            card = dice.choice(ready)
            name = dice.choice(card["keys"])["key"]
            before = {(turn["id"], v["name"]): v["lines"] for turn in turns(book()) for v in turn["versions"]}
            last = one.pick(card, name)
            if last["what"] == "done":
                see(last["take"])
                now = next((turn for turn in turns(book()) if turn["id"] == card["id"]), None)
                heard = before.get((card["id"], name))
                if heard and now and now["kept"] == name and heard != now["lines"]:
                    wrong.append(f"{name} was heard as {heard} and went in as {now['lines']}")
        for sent in [sent for sent in going if dice.random() < 0.4]:
            going.remove(sent)
            see(one.end(sent))
    for sent in going:
        see(one.end(sent))


@pytest.mark.parametrize("beside", ["pages", "outside", "stop"])
@pytest.mark.parametrize("seed", range(FIRST, LAST))
def test_no_promise_is_broken(tmp_path: Path, page: Page, seed: int, beside: str) -> None:
    dice, first, wrong, outside = random.Random(seed), song(), list[str](), list[str]()
    page.models.say = {"deepseek": answers(dice, False), "claude": answers(dice, False), "lfm3": answers(dice, True)}
    names = dict[tuple[int, str], str]()

    def taps(n: int) -> None:
        one = Page(page.app, page.models)
        one.keys = 1000 * n
        try:
            tapping(one, random.Random(seed * 10 + n), 8, wrong, names)
        except Exception as why:
            if beside != "stop":
                wrong.append(f"{type(why).__name__}: {why}"[:300])

    def sets() -> None:
        its = random.Random(seed * 10 + 9)
        for _ in range(5):
            time.sleep(its.random() * 0.8)
            line = f"{its.choice(['Hats', 'Kick', 'Clap'])}.pan=0.{its.randrange(1, 99)}"
            asked = [PROGRAM, "daw", "set", str(runs.find(SONG).dir), line]
            if subprocess.run(asked, capture_output=True, env={**os.environ, **RUST}).returncode == 0:
                outside.append(line)

    all_ = [threading.Thread(target=taps, args=(n,), daemon=True) for n in (1, 2)] + [threading.Thread(target=sets)] * (beside == "outside")  # fmt: skip
    for thread in all_:
        thread.start()
    if beside == "stop":
        time.sleep(0.3 + dice.random() * 3)
        _kill()
        for thread in all_:
            thread.join(60)
        _again(page)
        page.takes()
    for thread in all_:
        thread.join(120)
    assert not any(thread.is_alive() for thread in all_), "somebody waits for ever"
    assert not wrong, wrong
    assert not held(outside), held(outside)
    assert not chains(), chains()
    if beside == "pages":
        for take in sorted(page.takes(), key=lambda take: -take["land"]):
            if take["used"] not in OUT:
                assert page.pick(take, take["keys"][0]["key"])["what"] == "done"
        if all(turn["kept"] in ("", *OUT) for turn in turns(book())):
            assert song() == first


_pages: list[Any] = []


@pytest.fixture(autouse=True)
def seen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeps the program that serves the page, so that a run can stop it."""
    real = in_rust.Pages
    _pages.clear()

    def kept(env: dict[str, str], *ports: str) -> Any:
        _pages.append((real(env, *ports), env))
        return _pages[-1][0]

    monkeypatch.setattr(in_rust, "Pages", kept)


def _kill() -> None:
    program, _env = _pages[0]
    program.runs.kill()
    program.runs.wait()


def _again(page: Page) -> None:
    old, env = _pages[0]
    new = in_rust.Pages(env)
    old.runs.stdout.close()
    old.runs, page.app.url = new.runs, new.url
