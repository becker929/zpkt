"""Random taps, slow models, broken answers and other programs, all at once on one song (zpkt.daw.chat, zpkt.app.chat_page).

python -m tests.daw.fuzz_chat_at_once 0 200 --pages 3 --more outside,fails,back

What is real: the page's jobs, the chat, its book, `zpkt daw set`, saving and opening versions. Invented: the model, and the
renderer. **Its sound is noise that only one state of the song has.** So a sound that is taken for another state's is found.

`outside`: another program sets edits meanwhile. `fails`: a command goes wrong now and then. `back`: versions are opened.

The promises are in `World.broken`. A run answers the ones that did not hold."""

from __future__ import annotations

import argparse
import collections
import contextlib
import copy
import hashlib
import json
import multiprocessing
import os
import random
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from tests.daw.chat_song import KEY, OpenRouter, a_song
from zpkt.ableton_live import config
from zpkt.app.chat_page import ChatPage
from zpkt.daw import chat, edits, runs
from zpkt.daw.model import PROJECT, Project, ProjectError

Row = dict[str, Any]
NAME = "Secret name"
RATE = 2000
LONGEST_S = 60.0  # a job that takes longer has no end
MESSAGES = ["hats down 3 dB", "hats down 2 dB", "kick up 2 dB", "mute the pad", "clap down 1 dB", "make the kick bigger",
            "make the clap warmer", "give me 4 options for the pad", "why is the kick there", "hats down !cut", "pad down !500"]  # fmt: skip


def noise(data: Row, frames: int) -> np.ndarray:
    seed = int(hashlib.sha256(json.dumps(data["tracks"], sort_keys=True).encode()).hexdigest()[:8], 16)
    return (np.random.default_rng(seed).random((frames, 2), dtype=np.float32) - 0.5) * 0.5


class World:
    """One song with its stand-ins. `slow`: the longest that a model or a render takes. `fails`: how often a command does."""

    def __init__(self, folder: Path, seed: int = 0, slow: float = 0.03, fails: float = 0.0) -> None:
        self.dice, self.slow, self.fails = random.Random(seed), slow, fails
        self.key, self.renders, self.outside = folder / "key.txt", folder / "renders", list[str]()
        self.key.write_text(KEY)
        self.renders.mkdir()
        self.song = a_song(folder, NAME)
        self.first, self.model = self.file.read_bytes(), OpenRouter(self.says)

    @property
    def file(self) -> Path:
        return self.song.dir / PROJECT

    def data(self) -> Row:
        data: Row = json.loads(self.file.read_bytes())
        return data

    def nap(self, most: float) -> None:
        time.sleep(self.dice.random() * most)

    def says(self, body: Row) -> str:
        text = body["messages"][-1]["content"]
        text = text if isinstance(text, str) else text[-1]["text"]
        self.nap(self.slow)
        message = text.split("\n")[0].lower()
        if "!" in message:
            return "!" + str(message.split("!")[1])
        if message.startswith("why"):
            return "It holds the song together."
        by = 1 + int(hashlib.sha256(text.encode()).hexdigest()[:4], 16) % 40 / 10  # each way of a vague one is another
        track = next((name for name in ("Hats", "Clap", "Pad") if name.lower() in message), "Kick")
        return json.dumps({"do": "level", "track": track, "by": -round(by, 1)})

    def run(self, argv: Sequence[str], hears: chat.Hears) -> int:
        if argv[0] == "hear":
            return 1  # as without the program in Rust
        if self.dice.random() < self.fails:
            hears("it went wrong")
            return 1
        if argv[0] == "set":
            self.nap(0.01)
            return chat.here(argv, hears)
        song = Project(self.song.dir, self.data())  # as the real one: it is read once, at the start
        variant = next((arg.partition("=")[2] for arg in argv if arg.startswith("--variant=")), "")
        for line in variant.split("; ") if variant else []:
            song = Project(song.dir, copy.deepcopy(song.data))
            edits.change(song, line)
        self.nap(self.slow)
        file = self.renders / f"{time.time_ns()}-{threading.get_ident()}.wav"
        sf.write(file, noise(song.data, round(song.end_beat() * 60 / song.tempo * RATE)), RATE, subtype="FLOAT")
        hears(f"Main [{variant}]: {file}" if variant else f"Main: {file}")
        return 0

    def talk(self) -> chat.Chat:
        return chat.Chat(lambda: runs.find(NAME), run=self.run, door=self.model.door(self.key))

    def other(self, line: str) -> None:
        """Another program sets an edit, such as an agent's `zpkt daw set`."""
        if chat.here(["set", str(self.song.dir), line], lambda _line: None) == 0:
            self.outside.append(line)

    # ---- the promises ----------------------------------------------------------------------------------------------------

    def broken(self, talk: chat.Chat, opened: bool = False) -> list[str]:
        """The promises that don't hold, once nobody is at work. `opened`: a version was, and it brings edits of its own."""
        out = list[str]()
        try:
            held = collections.Counter(self.data().get("edits", []))
        except ValueError:
            return ["the song's file can be read"]
        told = collections.Counter(line for turn in talk.book.turns() if chat.stands(turn) for line in turn["lines"])
        told += collections.Counter(self.outside)
        if not opened and told - held:
            out.append("an edit that was made is in the song")
        if not opened and held - told:
            out.append("the song has no edit that nobody made")
        states = {chat._mark(data): data for data in map(Path.read_bytes, [*talk.book.songs.glob("*.json"), self.file])}
        sounds = {row["of"]: Path(row["file"]) for row in talk.book.rows() if row["type"] == "sound"}
        for mark in states.keys() & sounds.keys():
            if sounds[mark].is_file():
                sound = sf.read(sounds[mark], dtype="float32", always_2d=True)[0]
                if not np.allclose(sound, noise(json.loads(states[mark]), len(sound)), atol=1e-6):
                    out.append("a sound is of the song that it is told to be of")
                    break
        if not opened and not self.outside:
            self.fails = 0.0
            with contextlib.suppress(ProjectError):
                while True:
                    talk.undo()
            if self.file.read_bytes() != self.first and len(talk.book.turns()) < chat.UNDOS:
                out.append("to take all back gives the first song, to the last letter")
        return out


def follow(page: ChatPage, job: int) -> Row:
    """The last news of a job."""
    news, until = list[Row](), time.monotonic() + LONGEST_S
    while time.monotonic() < until:
        got = page.news(job, len(news), 5.0)
        news += got["news"]
        if got["done"]:
            return news[-1]
    return {"what": "never"}


def somebody(page: ChatPage, dice: random.Random, more: set[str], found: Callable[[str], object], steps: int) -> None:
    """A person at one page: each step is a tap that the page has."""
    cards = dict[int, Row]()
    for _ in range(steps):
        time.sleep(dice.random() * 0.1)
        what = dice.choice(
            ["say"] * 5 + ["keep"] * 4 + ["open"] * 2 + ["now"] * 2 + ["save"] + ["back"] * ("back" in more)
        )
        with contextlib.suppress(ProjectError):  # a refusal with a reason is an answer
            if what == "say":
                message = dice.choice(MESSAGES)
                end = follow(page, page.say(NAME, message))
            elif what == "keep" and (some := [card for card in cards.values() if len(card["keys"]) > 1]):
                card = dice.choice(some)
                message, name = card["message"], dice.choice(card["keys"])["key"]
                end = follow(page, page.keep(NAME, card["id"], name, []))
                if end["what"] == "done" and end["take"]["used"] != name:
                    found("a pick puts in what was picked")
            else:
                if what == "open":
                    cards |= {card["id"]: card for card in page.open(NAME)["takes"]}
                elif what == "now":
                    page.now(NAME, 5.0)
                elif what == "save":
                    page.talk(NAME).save(f"mix {dice.random()}")
                elif what == "back" and (saved := page.versions(NAME)["versions"]):
                    page.put_back(NAME, dice.choice(saved)["n"])
                continue
            if end["what"] == "never":
                found("every job ends")
            elif end["what"] == "done":
                cards[end["take"]["id"]] = end["take"]
                if end["take"]["message"] != message:
                    found("an answer is to the message that was sent")


def one(folder: Path, seed: int, pages: int = 2, more: Sequence[str] = (), steps: int = 6) -> list[str]:
    """One run. It answers the promises that did not hold."""
    world, asked, out = World(folder, seed, fails=0.15 if "fails" in more else 0.0), set(more), list[str]()
    page = ChatPage(lambda _name: world.talk())
    was, threading.excepthook = threading.excepthook, lambda why: out.append(f"no fault in zpkt: {why.exc_value!r}")

    def outside() -> None:
        dice = random.Random(seed * 100 + 99)
        for _ in range(4):
            time.sleep(dice.random() * 0.25)
            world.other(f"{dice.choice(['Hats', 'Kick', 'Clap'])}.pan=0.{dice.randrange(1, 99)}")

    try:
        all_ = [threading.Thread(target=somebody, args=(page, random.Random(seed * 100 + n), asked, out.append, steps)) for n in range(pages)]  # fmt: skip
        all_ += [threading.Thread(target=outside)] * ("outside" in asked)
        for thread in all_:
            thread.start()
        for thread in all_:
            thread.join(2 * LONGEST_S)
        out += ["every job ends"] * any(thread.is_alive() for thread in all_)
        talk = page.talk(NAME)
        talk._get_old()
        out += world.broken(talk, "back" in asked)
    finally:
        threading.excepthook = was
        world.model.close()
    return list(dict.fromkeys(out))


def _alone(asked: tuple[int, int, list[str]]) -> list[str]:
    seed, pages, more = asked
    with tempfile.TemporaryDirectory(prefix="zpkt-at-once-", ignore_cleanup_errors=True) as folder:
        os.environ |= {"ZPKT_DATA_DIR": f"{folder}/rig", "ZPKT_RIG_CONFIG": f"{folder}/rig.toml", "ZPKT_DAW_CHAT": "true",
                       "ZPKT_DAW_CHAT_KEY": f"{folder}/key.txt", "ZPKT_DAW_KEEP": "off"}  # fmt: skip
        config.rig.cache_clear()
        return one(Path(folder), seed, pages, more)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("first", type=int)
    parser.add_argument("last", type=int)
    parser.add_argument("--pages", type=int, default=2)
    parser.add_argument("--more", default="", help="outside,fails,back")
    args = parser.parse_args()
    seeds, more = range(args.first, args.last), [word for word in args.more.split(",") if word]
    with multiprocessing.get_context("fork").Pool(2 * (os.cpu_count() or 1), maxtasksperchild=20) as pool:
        found = pool.map(_alone, [(seed, args.pages, more) for seed in seeds], chunksize=1)
    bad = {seed: broken for seed, broken in zip(seeds, found, strict=True) if broken}
    for promise, times in collections.Counter(p for broken in bad.values() for p in broken).most_common():
        print(f"{times} x not so: {promise}. Seeds {[seed for seed, broken in bad.items() if promise in broken][:8]}")
    print(f"{len(seeds)} runs, {len(bad)} with a fault")


if __name__ == "__main__":
    main()
