"""Garbled messages, asked of Python and of Rust: the same reading, the same edits, the same refusal.

Where a number is so large that Python stops with an OverflowError, Rust only has to answer. Not tried: the Turkish i with
and without its dot, which only Python takes for a letter from a to z, and "true" as a number in a model's answer.

python -m tests.daw.fuzz_words_in_rust 0 3000        the seeds; needs ZPKT_WORDS_DOOR (test_words_in_rust.py)
"""

from __future__ import annotations

import dataclasses
import json
import random
import re
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.score_plain_edits import made_up

from tests.daw.test_words_in_rust import (
    GIVEN,
    SENTENCES,
    messages_of,
    of_several,
    piece,
    places_of,
    plainly,
    sent,
    several,
    several_songs,
    step,
    told,
)
from tests.daw.test_words_in_rust import (
    held as held_or_no,
)
from tests.daw.words_door import Rust
from zpkt.daw import orders, plans_tryout, say_daw, say_several, words

LETTERS = "0123456789.,;:-+%/=()'\"\n\t éüßſ–—−½²٣三🥁\u200b\u00a0\x00\\#~&"
PARTS = ["1e400", "-0", "0.0000001", "999999999999999", "3.5.2", "bars 0 to 0", "bar 9 to 4", "bars 1-999999", "-inf dB",
         "+ 3", "3dB", "3 d B", "hz", "20 kHz", "0 hz", "1:2", "twice", "half", "a third", "10 %", "it", "both", "all but", "not",
         "don't", "except the hats", "and", "then", "again", "back", "to where it was", "HATS", "hAtS", "the the", "Kick 2"]  # fmt: skip


TOO_LARGE = "too large for Python"


def held(work: Callable[[], Any]) -> Any:
    try:
        return held_or_no(work)
    except OverflowError:
        return TOO_LARGE


def as_told(value: Any) -> Any:
    """A bar past what 64 bits hold is refused by both, and Rust names another one."""
    return re.sub(r"bar [\d.e+]+ is after", "bar X is after", json.dumps(value))


def garbled(dice: random.Random, text: str) -> str:
    for _ in range(dice.randint(0, 5)):
        at = dice.randint(0, len(text))
        cut = min(len(text), at + dice.randint(1, 9))
        how = dice.random()
        if how < 0.3:
            text = (
                text[:at]
                + (letter := dice.choice(LETTERS)) * dice.choice([1, 1, 1, 2, 3 if letter.isdigit() else 40])
                + text[at:]
            )
        elif how < 0.6:
            text = f"{text[:at]} {dice.choice(PARTS)} {text[at:]}"
        elif how < 0.75:
            text = text[:at] + text[cut:]
        elif how < 0.85:
            text = text[:at] + text[at:cut].swapcase() + text[cut:]
        else:
            text = (
                text[:at] + " ".join(dice.sample(text.split() or [""], min(2, len(text.split() or [""])))) + text[at:]
            )
    return text[:260]


def main(first: int, last: int) -> int:
    folder = Path(tempfile.mkdtemp())
    songs = [made_up(GIVEN["song"], folder / "asks"), orders.song_of(plans_tryout.SONG)]
    rust, wrong, asked = Rust(), 0, 0
    many = several_songs([*songs, songs[0]])
    messages = messages_of(random.Random(first), 300)

    def same(what: Any, want: Any, got: Any) -> None:
        nonlocal wrong, asked
        asked += 1
        if want != TOO_LARGE and as_told(want) != as_told(got):
            wrong += 1
            if wrong <= 8:
                print(f"{what!r}\n  python {str(want)[:600]}\n  rust   {str(got)[:600]}")

    def one(seed: int) -> None:
        dice = random.Random(seed)
        for what, want, got in places_of(rust, dice, lambda text: garbled(dice, text) if seed % 2 else text):
            same((seed, "places", what), want, got)
        song = dice.choice(songs)
        text = garbled(dice, dice.choice(SENTENCES if dice.random() < 0.7 else messages))
        said = held(lambda: words.read(song, text))
        same(
            (seed, "read", text),
            told(said) if isinstance(said, words.Said) else said,
            rust.ask("read", project=sent(song), text=text),
        )
        about, whole = dice.choice([[], [], ["Kick"]]), dice.random() < 0.2
        rows = held(lambda: [piece(r) for r in orders.taken(song, text, about, whole)])
        same(
            (seed, "taken", text), rows, rust.ask("taken", project=sent(song), text=text, about=about, all_of_it=whole)
        )
        if isinstance(said, words.Said):
            edits = [e for row in rows for e in row["edits"]] if isinstance(rows, list) else []
            for edit in edits:
                name = dice.choice(list(edit))
                if dice.random() < 0.3 and name != "do":
                    size = isinstance(edit[name], int | float)
                    edit[name] = dice.choice(
                        [0, -1, 1e9, 0.5, None, [], {}] if size else ["x", "Hats", "left", "", "A-Reverb"]
                    )
            answer = json.dumps({"edits": edits})
            if dice.random() < 0.15:
                at = dice.randint(0, len(answer))
                answer = answer[:at] + dice.choice(["", "}", "NaN", '"', "\\u00e9"]) + answer[at + dice.randint(0, 3) :]
            want = held(lambda: [step(s) for s in say_daw.steps(said, answer, song.tempo)])
            same((seed, "steps", text, answer), want, rust.ask("steps", project=sent(song), text=text, answer=answer))
        project, wide = dice.choice(many)
        message = garbled(dice, dice.choice(messages))
        answer = held(lambda: of_several(wide, project, message, dice))
        got = held(lambda: several(rust, project, wide, message, answer))
        if TOO_LARGE not in (answer, got):
            same((seed, "several", message, answer), *got)
        same((seed, "plainly", message), say_several.plainly(message), rust.ask("plainly", text=message))
        as_row = plainly(dataclasses.asdict(wide))
        seen = say_several.shown(wide, message)
        wants = plainly(
            [[[m["role"], m["content"]] for m in say_several.messages(seen, message)], say_several.schema(seen)]
        )
        same((seed, "asked", message), wants, rust.ask("several_asked", song=as_row, text=message))

    for seed in range(first, last):
        one(seed)
    rust.end()
    print(f"seeds {first} to {last}: {asked} asked, {wrong} differ")
    return min(wrong, 1)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
