"""scripts/session_names.py: sessions that were typed before the song's tracks got new names. No song is played here."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from scripts import session_names, sessions

from zpkt.daw.model import Project

DATA = Path(sessions.FILE).parent
HELD, TABLE = json.loads((DATA / "hw003-dec29.json").read_text()), DATA / "hw003-names.json"


def test_a_name_changes_wherever_it_is_one_and_a_word_stays() -> None:
    names = session_names.Names({"kick": "Old kick", "Fills 4": "Kick mid", "Fills 1": "Eggman"}, {"rumble"})
    row = {
        "id": "Fills 4", "say": "Mute the kick and Fills 4, not Fills 11", "here": {"solo": "Fills 4"}, "answers": ['{"do": "mute", "track": "kick"}'],
        "must": [{"any": [[{"plays": ["kick", "rumble"]}, {"says": "kick"}]]}], "lines": ["kick.on@ 0:on 32:off", "-empty"],
        "right": {"edits": [{"do": "mute", "track": "rumble"}, {"do": "mute", "track": "Fills 1"}, {"do": "mute", "track": {"listed": 1}}]},
    }  # fmt: skip
    assert names.put(row) == {
        "id": "Fills 4", "say": "Mute the kick and Kick mid, not Fills 11", "here": {"solo": "Kick mid"}, "answers": ['{"do": "mute", "track": "Old kick"}'],
        "must": [{"any": [[{"plays": ["Old kick"]}, {"says": "kick"}]]}], "lines": ["Old kick.on@ 0:on 32:off", "-empty"],
        "right": {"edits": [{"do": "mute", "track": "Eggman"}, {"do": "mute", "track": {"listed": 1}}]},
    }  # fmt: skip


def a_song(*tracks: tuple[int, str, int], groups: tuple[int, ...] = ()) -> Project:
    rows = [{"id": n, "name": name, "group": inside, "kind": "group" if n in groups else "audio"} for n, name, inside in tracks]  # fmt: skip
    return Project(Path("/nowhere"), {"tracks": rows})


def test_the_names_are_read_from_the_song_by_the_number_of_a_track() -> None:
    old = a_song((1, "kick", 3), (2, "fx kit", 4), (3, "Low", -1), (4, "FX", 5), (5, "All", -1), (6, "noise", 4), groups=(3, 4, 5))  # fmt: skip
    now = a_song((1, "Old kick", 3), (2, "Closed hats", -1), (3, "Low", -1), (7, "New", -1), groups=(3,))
    names = session_names.Names.between([old], now)
    assert names.new == {"kick": "Old kick", "fx kit": "Closed hats"} and names.gone == {"FX", "All", "noise"}
    # The groups are gone, and what stays in them isn't deleted with them.
    assert names.lines(old) == ["-group FX", "-group All", '-tracks ["noise"]', '+names {"kick": "Old kick", "fx kit": "Closed hats"}']  # fmt: skip
    assert names.lines(now) == []


def test_every_message_of_hw003_has_a_right_answer_with_the_new_names() -> None:
    held, names = session_names.marked(HELD, TABLE), session_names.of_file(TABLE)
    old = {*names.new, *names.gone}
    text: Any = [step for some in ("sessions", "goals") for row in session_names.put(held[some], names) for step in [*row["steps"], *row.get("must", [])] if "open" not in step]  # fmt: skip
    said = json.dumps([{k: v for k, v in step.items() if k not in ("say", "then", "else")} for step in text])
    assert not [name for name in old if f'"{name}"' in said]
    ids = {step["id"] for row in held["sessions"] for step in row["steps"] if "say" in step}
    left = json.loads(TABLE.read_text())["left_out"]
    assert ids.isdisjoint(left) and len(ids) == 34 - len(left)


def test_a_song_with_its_old_names_is_told(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    song = a_song((1, "kick", -1))

    class Fake:
        names, held = session_names.Names(), b""

        class talk:
            open = _put_back = staticmethod(lambda _what: None)

        @staticmethod
        def song(_data: bytes) -> Project:
            return song

    from argparse import Namespace

    with pytest.raises(sessions.Stopped, match="old names"):
        sessions.with_names(Namespace(names=TABLE, project="HW003"), Fake(), HELD)  # type: ignore[arg-type]
