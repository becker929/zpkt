"""zpkt-daw/crates/zpkt-words against the Python that it takes the place of: the same edits and the same refusals for every
open sentence of the repo.

    cargo build --release --manifest-path zpkt-daw/Cargo.toml -p zpkt-words --example words_door
    ZPKT_WORDS_DOOR=zpkt-daw/target/release/examples/words_door pytest tests/daw/test_words_in_rust.py
"""

from __future__ import annotations

import dataclasses
import json
import math
import random
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from scripts.score_plain_edits import ASKS, made_up

from tests.daw.words_door import DOOR, Rust, sentences
from zpkt.daw import adapters, by_agent, orders, plans_tryout, say, say_daw, words
from zpkt.daw.model import Project, ProjectError

pytestmark = pytest.mark.skipif(not DOOR, reason="ZPKT_WORDS_DOOR names no program")
SENTENCES = sentences()
GIVEN = json.loads(ASKS.read_text())
Row = dict[str, Any]


@pytest.fixture(scope="module")
def rust() -> Iterator[Rust]:
    program = Rust()
    yield program
    program.end()


@pytest.fixture(scope="module")
def songs(tmp_path_factory: pytest.TempPathFactory) -> list[Project]:
    """The song of the open asks, the one of the try-out, and one where faders move and names are alike."""
    folder = tmp_path_factory.mktemp("songs")
    asks = made_up(GIVEN["song"], folder / "asks")
    moving = made_up(GIVEN["song"], folder / "moving")
    names = {"Hats": "HiHats_2", "Ride": "Hats closed", "Pad": "Café pad", "Bass": "Bass", "Clap": "Clap; 2"}
    for track in moving.data["tracks"]:
        track["name"] = names.get(track["name"], track["name"])
        if track["name"] in ("Bass", "Kick"):
            track["moves"] = {"volume": [[-63072000.0, 0.5], [0.0, 0.5], [64.0, 0.25], [128.0, 1.0]],
                              "on": [[-63072000.0, True], [32.0, False], [64.0, True]]}  # fmt: skip
            track["send_moves"] = {"0": [[-63072000.0, 0.0], [16.0, 0.1], [160.0, 0.0002]]}
    return [asks, orders.song_of(plans_tryout.SONG), moving]


def held(work: Callable[[], Any]) -> Any:
    """What Python answers, or its refusal in the form of the Rust program."""
    try:
        return work()
    except ProjectError as why:
        kind = {say.Unclear: "unclear", say.CannotYet: "cannot"}.get(type(why), "project")
        return {"no": kind, "why": str(why)}
    except (KeyError, ValueError, TypeError, IndexError):
        return {"no": "form"}


def plainly(value: Any) -> Any:
    return json.loads(json.dumps(value))


def sent(project: Project) -> Row:
    return {"dir": str(project.dir), "data": project.data}


def told(said: words.Said) -> Row:
    numbers = [
        [n.value, n.unit, n.way, n.step, n.signed, sorted(n.near), sorted(n.about)] for n in said.numbers
    ]
    return plainly({**dataclasses.asdict(said), "numbers": numbers, "words": sorted(said.words)})


def step(one: say.Step) -> list[Any]:
    def size(x: float | None) -> Any:
        return "-inf" if x is not None and math.isinf(x) else x

    return plainly([one.do, one.track, size(one.to), size(one.by), one.bars, one.send, one.db, size(one.begin), one.what,
                    one.band, one.back, one.goal])  # fmt: skip


def piece(row: Row) -> Row:
    return plainly({"text": row["text"], "was": row["was"], "why": row["why"], "edits": row["edits"], "wants": orders.wants(row),
                    "names": orders.names_of(row["said"]), "rows": [r["whole"] for r in row["rows"]]})  # fmt: skip


def differ(pairs: list[tuple[Any, Any, Any]]) -> None:
    wrong = [(what, want, got) for what, want, got in pairs if want != got]
    lines = [f"{what!r}\n  python {want}\n  rust   {got}" for what, want, got in wrong[:12]]
    assert not wrong, f"{len(wrong)} of {len(pairs)} differ:\n" + "\n".join(lines)


def test_a_sentence_is_read_the_same(rust: Rust, songs: list[Project]) -> None:
    differ(
        [
            (text, held(lambda: told(words.read(song, text))), rust.ask("read", project=sent(song), text=text))
            for song in songs
            for text in SENTENCES
        ]
    )


def test_it_can_mean_the_same(rust: Rust, songs: list[Project]) -> None:
    def rows(song: Project, text: str) -> Any:
        some = orders.readings(song, words.read(song, text))
        return plainly([[r["edits"], r["lines"], r["speaks"], r["sure"]] for r in some])

    differ(
        [
            (text, held(lambda: rows(song, text)), rust.ask("readings", project=sent(song), text=text))
            for song in songs
            for text in SENTENCES
            if len(text) < 200
        ]
    )


def test_a_message_comes_apart_the_same(rust: Rust, songs: list[Project]) -> None:
    pick = random.Random(4)
    messages = [*SENTENCES, *(pick.choice([". ", ", ", " and ", "\n- "]).join(pick.sample(SENTENCES, 3)) for _ in range(150))]
    out = []
    for song in songs:
        for n, text in enumerate(messages):
            about, all_of_it = (["Kick"] if n % 3 == 0 else []), n % 4 == 0
            want = held(lambda: [piece(row) for row in orders.taken(song, text, about, all_of_it)])
            out.append((text, want, rust.ask("taken", project=sent(song), text=text, about=about, all_of_it=all_of_it)))
            out.append((text, sorted(orders.known_words(text)), rust.ask("known_words", text=text)))
    differ(out)


def test_right_edits_make_the_same_pairs_to_train_on(rust: Rust, songs: list[Project]) -> None:
    out = []
    pick = random.Random(5)
    for song in songs:
        for text in SENTENCES:
            edits = [edit for row in orders.taken(song, text) for edit in row["edits"]]
            for some in (edits, edits[:1], [*edits[1:], {"do": "level", "track": "Kick", "by": -3}], [orders.ASK_AMOUNT]):
                if some and pick.random() < 0.5:
                    want = held(lambda: plainly(orders.examples_of(song, text, some)))
                    out.append((text, want, rust.ask("examples_of", project=sent(song), text=text, edits=some)))
    differ(out)


def edits_of(song: Project) -> list[orders.Edit]:
    """Every edit that the open sentences ask for."""
    return [edit for text in SENTENCES for row in orders.taken(song, text) for edit in row["edits"]]


def test_an_edit_has_the_same_words_and_lines(rust: Rust, songs: list[Project]) -> None:
    out: list[tuple[Any, Any, Any]] = []
    for song in songs:
        mix = plainly(say.mix_of(song))
        out.append(("mix", mix, rust.ask("mix_of", project=sent(song))))
        for edit in edits_of(song):
            out.append((edit, [orders.plain(edit), orders.sentence(edit), by_agent.who(edit)], rust.ask("plain", edit=edit)))
            out.append((edit, held(lambda: orders.checked(edit, mix)), rust.ask("checked", edit=edit, mix=mix)))
            made = held(lambda: orders.lines(song, [edit]))
            out.append((edit, made, rust.ask("lines", project=sent(song), edits=[edit])))
            if made:
                want = held(lambda: plainly(orders.of_lines(song, made, mix)))
                out.append((made, want, rust.ask("of_lines", project=sent(song), lines=made, mix=mix)))
    differ(out)


def test_an_answer_of_the_model_is_taken_or_refused_the_same(rust: Rust, songs: list[Project]) -> None:
    """Right answers and wrong ones: those of one sentence are given to others too, with a number or a side changed."""
    pick, out = random.Random(6), []
    for song in songs:
        answers = {text: orders.readings(song, said) for text in SENTENCES
                   if len(text) < 200 and isinstance(said := held(lambda t=text: words.read(song, t)), words.Said)}  # fmt: skip
        every = [row["edits"] for rows in answers.values() for row in rows]
        for text, rows in answers.items():
            said = words.read(song, text)
            some = [row["edits"] for row in rows[:6]] + pick.sample(every, 6)
            some += [bent(edits, pick) for edits in list(some)]
            for edits in some:
                answer = json.dumps({"edits": edits})
                want = held(lambda: [step(s) for s in say_daw.steps(said, answer, song.tempo)])
                out.append(((text, answer), want, rust.ask("steps", project=sent(song), text=text, answer=answer)))
            out.append((text, held(lambda: plainly([say_daw.prompt(song, said), say_daw.schema(said), say.schema(said),
                        say.prompt(song, said, "FIRST")])), rust.ask("asked", project=sent(song), text=text)))  # fmt: skip
    differ(out)


def bent(edits: list[orders.Edit], pick: random.Random) -> list[orders.Edit]:
    """An answer that is a little wrong."""
    out = [dict(edit) for edit in edits]
    edit = pick.choice(out)
    sizes = [name for name, value in edit.items() if isinstance(value, int | float)]
    if sizes:
        name = pick.choice(sizes)
        edit[name] = pick.choice([-edit[name], edit[name] + 1, edit[name] / 100])
    else:
        edit["do"] = pick.choice(["mute", "cut", "copy", "fade_out", "unmute", "send_off", "tempo", "ask", "cannot"])
    return out


def as_ops(edits: list[orders.Edit]) -> list[Row]:
    """The same answer in the commands of the first form."""
    out = []
    for e in edits:
        track, size = e.get("track"), e.get("to", e.get("by", 0))
        if e["do"] == "level":
            out.append({"op": "set_mix", "track": track, "volume_db": size} | ({"pan": 0.0} if size == -3 else {}))
        elif e["do"] == "pan":
            out.append({"op": "set_mix", "track": track, "pan": {"left": -1, "right": 1, "center": 0}[e["side"]] * e.get("far", 1)})
        elif e["do"] == "send":
            out.append({"op": "set_mix", "track": track, "send_space": size})
        elif e["do"] == "eq":
            kind = {"hp": "high_pass", "lp": "low_pass", "bell": "peak", "ls": "low_shelf", "hs": "high_shelf"}[e["band"]]
            out.append({"op": "add_effect", "track": track, "kind": "eq", "eq_type": kind, "hz": e["hz"], "gain_db": e.get("db", 0)})
        elif e["do"].startswith("fade"):
            what = "Pan" if e["do"] == "fade_pan" else "Volume"
            points = [[1, e.get("from", -60)], [9, e.get("to", 0)]]
            out.append({"op": "add_mixer_automation", "track": track, "param": what, "bars": [1, 8], "points": points})
        else:
            out.append({"op": {"tempo": "set_tempo", "mute": "remove_effect"}.get(e["do"], "add_track"), "track": track})
    return out


def test_so_is_one_in_the_first_form(rust: Rust, songs: list[Project]) -> None:
    out = []
    for song in songs:
        for text in SENTENCES:
            if len(text) > 200 or not isinstance(said := held(lambda t=text: words.read(song, t)), words.Said):
                continue
            for row in orders.readings(song, said)[:5]:
                answer = json.dumps({"ops": as_ops(row["edits"])})
                want = held(lambda: [step(s) for s in say.steps(song, said, answer)])
                got = rust.ask("steps", project=sent(song), text=text, answer=answer, first=True)
                out.append(((text, answer), want, got))
    differ(out)


def test_a_sentence_becomes_the_same_lines_in_whole(rust: Rust, songs: list[Project]) -> None:
    """All of `zpkt daw say`, with a model that answers one of the first things that the sentence can mean."""
    out = []
    for song in songs:
        for n, text in enumerate(SENTENCES):
            said = held(lambda t=text: words.read(song, t))
            rows = orders.readings(song, said) if isinstance(said, words.Said) and len(text) < 200 else []
            answer = json.dumps({"edits": rows[min(n % 3, len(rows) - 1)]["edits"]} if rows else {})
            rust.model = lambda _text, _form, answer=answer: answer
            want = held(lambda: say.understood(song, text, lambda _text, _form: answer, ""))
            out.append(((text, answer), want, rust.ask("understood", project=sent(song), text=text)))
    differ(out)


def test_an_unknown_song_gets_the_same_stand_in(rust: Rust) -> None:
    out = []
    for text in SENTENCES:
        for more in ([], ["Hats closed", "Kick 1", "kick 1", "Main", "Verb bus"]):
            mix = orders.stand_in(text, more)
            out.append((text, plainly(mix), rust.ask("stand_in", text=text, more=more)))
        out.append((text, plainly(orders.song_of(mix).data), rust.ask("song", mix=mix)))
        names = ["Master hall", "Kick"] if "a" in text else ["Kick"]
        want = [adapters.mute_or_cut_beside(text, "mute"), adapters.mute_or_cut_beside(text, "cut"), adapters.masters_name(text, names)]
        out.append((text, want, rust.ask("adapters", text=text, names=names)))
    differ(out)


LINES = [
    "Hats.volume=-7.5dB", "Hats.volume=0.5", "Hats.volume=-inf", "Hats.pan=0", "Hats.pan=-0.30", "Hats.on=TRUE", "Hats.on=no",
    "Clap.send1=-12dB", "Clap.send1=-inf", "Clap.send9=-12dB", "Clap.send1=0.2", "Hats.volume@", "Hats.volume@ 0:-4.5dB",
    "Hats.volume@ 0:-4.5dB 64:-4.5dB 64:-7.5dB 96:-7.5dB 96:-4.5dB", "Clap.on@ 0:off 64:on", "Clap.on@ 32:off 64:on",
    "Hats.volume@ 0:-4dB 16:-8dB", "Hats.volume@ 16:x", "Hats.volume@ 0:-6dB 62:-6dB 62:-9dB 96:-9dB 96:-6dB",
    "Riser: move 288 320 to 256", "Riser: copy 288 320 to 257", "Riser: cut 1 4", "Riser: cut 0 16", "Riser: clips",
    "Pad/+device eq bell=300,-3", "Pad/+device eq hp=80", "Pad/+device eq hp=80,2", "Pad/+device eq hp=80 bell=1000,-3,2",
    "Pad/+device utility gain=-6dB at=0", "Pad/+device from=Bass/2", "Pad/+device from=Bass/Dist COLDFIRE at=1",
    "Ride.volume@ 0:-12dB 128:-12dB 160:-6dB", "Bass/0:Synth.Cutoff=0.4", "Bass/Comp.on=false", "Bass/Comp.on=ON",
    "Bass/Comp.Threshold=-18dB", "Kick bus/EQ Eight.Bands.3/ParameterA/Gain@ 0:0 16:6", "Verb/Supermassive.param0@ 0:0 16:1",
    "Verb/Supermassive.on@ 0:off 32:on", "Bass: notes 32 36 36@0+0.5 43@1+0.25v90", "Hats: audio 32 /path/hit.wav length=4",
    "+track Hats2 audio", "+track Hats 2 midi after=Hats", "nothing", "a=b", "Hats@ 0:1", "Snare/Verb.param1@", ".on@ 0:off",
]  # fmt: skip


def test_an_edit_line_is_told_the_same(rust: Rust, songs: list[Project]) -> None:
    out = []
    for song in songs:
        mix = plainly(say.mix_of(song))
        for line in LINES:
            edit = plainly(orders.of_line(line, mix))
            out.append((line, edit, rust.ask("of_line", text=line, mix=mix)))
            out.append((line, [orders.plain(edit), orders.sentence(edit), by_agent.who(edit)], rust.ask("plain", edit=edit)))
            want = held(lambda: plainly(orders.of_lines(song, [line], mix)))
            out.append((line, want, rust.ask("of_lines", project=sent(song), lines=[line], mix=mix)))
    differ(out)


FROM_A_PAGE = [
    None, 3, {}, {"do": "dance"}, {"do": "level", "track": "Hats"}, {"do": "level", "track": "Hats", "by": -3, "to": 2},
    {"do": "level", "track": "Hats", "by": "3"}, {"do": "level", "track": "Hats", "by": True}, {"do": "level", "track": "Hats", "by": -3.0},
    {"do": "level", "track": "Hats", "by": 50000}, {"do": "level", "track": "Nobody", "by": 1}, {"do": "level", "by": 1},
    {"do": "level", "track": "Hats", "by": 1, "bars": [9, 8]}, {"do": "level", "track": "Hats", "by": 1, "bars": [1, 9999]},
    {"do": "level", "track": "Hats", "by": 1, "bars": [1.0, 2]}, {"do": "level", "track": "Hats", "by": 1, "bars": [1, 4]},
    {"do": "pan", "track": "Hats", "side": "up"}, {"do": "pan", "track": "Hats", "side": 3}, {"do": "pan", "track": "Hats", "side": "left", "far": None},
    {"do": "send", "track": "Hats", "return": "Nowhere", "to": 1}, {"do": "eq", "track": "Hats", "band": "bell", "hz": 300},
    {"do": "eq", "track": "Hats", "band": "hp"}, {"do": "fade", "track": "Hats"}, {"do": "fade", "track": "Hats", "bars": [1, 2]},
    {"do": "move", "track": "Hats", "bars": [1, 2]}, {"do": "move", "track": "Hats", "bars": [1, 2], "goal": 0},
    {"do": "move", "track": "Hats", "bars": [1, 2], "goal": 9.0}, {"do": "cut", "track": "Hats"}, {"do": "other", "text": "  a \n b "},
    {"do": "other", "text": ""}, {"do": "agent", "part": "add a riser", "wants": "a new part"}, {"do": "mute", "track": "Hats", "by": 3},
    {"do": "notes", "track": "New one", "bars": [1, 900]}, {"do": "tempo"}, {"do": "tempo", "to": 128.5}, {"do": "ask", "for": "money"},
    {"do": "remove", "track": "Pad", "device": "Reverb"}, {"do": "knob", "track": "Kick", "device": "Comp", "knob": "Threshold", "to": -18},
    {"do": "device_off", "track": "Kick", "device": "Comp"}, {"do": "draw", "track": "Lead", "what": "level", "bars": [9, 16]},
    {"do": "knob", "track": "Kick", "device": "Comp", "knob": "Mix", "by": -5, "unit": "%"}, {"do": "track", "track": "Riser"},
    {"do": "line", "line": "Hats.volume@ 0:1"}, {"do": "cannot"}, {"do": "cannot", "part": "x"},
]  # fmt: skip


def test_what_a_page_sends_is_checked_the_same(rust: Rust, songs: list[Project]) -> None:
    out = []
    for mix in [*(plainly(say.mix_of(song)) for song in songs), plainly(orders.stand_in("the hats"))]:
        for edit in FROM_A_PAGE:
            want = held(lambda: orders.checked(edit, mix))
            out.append((edit, want, rust.ask("checked", edit=edit, mix=mix)))
            if "no" not in want:
                out.append((edit, [orders.plain(want), orders.sentence(want), by_agent.who(want)], rust.ask("plain", edit=want)))
    differ(out)
