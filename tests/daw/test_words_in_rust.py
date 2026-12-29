# ruff: noqa: B023  (every lambda here is called at once)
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
from typing import Any

import pytest
from scripts.score_plain_edits import ASKS, made_up

from tests.daw.words_door import DOOR, Rust, sentences
from zpkt.daw import adapters, by_agent, orders, plans_tryout, say, say_daw, say_several, words
from zpkt.daw import edits as daw_edits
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
    numbers = [[n.value, n.unit, n.way, n.step, n.signed, sorted(n.near), sorted(n.about)] for n in said.numbers]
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
    messages = [
        *SENTENCES,
        *(pick.choice([". ", ", ", " and ", "\n- "]).join(pick.sample(SENTENCES, 3)) for _ in range(150)),
    ]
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
            for some in (
                edits,
                edits[:1],
                [*edits[1:], {"do": "level", "track": "Kick", "by": -3}],
                [orders.ASK_AMOUNT],
            ):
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
            out.append(
                (edit, [orders.plain(edit), orders.sentence(edit), by_agent.who(edit)], rust.ask("plain", edit=edit))
            )
            out.append((edit, held(lambda: orders.checked(edit, mix)), rust.ask("checked", edit=edit, mix=mix)))
            made = held(lambda: orders.lines(song, [edit]))
            out.append((edit, made, rust.ask("lines", project=sent(song), edits=[edit])))
            if made:
                want = held(lambda: plainly(orders.of_lines(song, made, mix)))
                out.append((made, want, rust.ask("of_lines", project=sent(song), lines=made, mix=mix)))
    differ(out)


def test_mutes_one_after_the_other_are_the_same(rust: Rust, songs: list[Project]) -> None:
    """Each mute, or its end, is made in the song as the ones before it left it."""
    pick, out = random.Random(7), []
    for song in songs:
        now, bars = song, max(2, int(song.end_beat() // 4) + 2)
        for _ in range(40):
            where = sorted(pick.sample(range(1, bars + 1), 2))
            edit = {"do": pick.choice(["mute", "mute", "unmute"]), "track": pick.choice(song.data["tracks"])["name"]}
            edit |= {"bars": where} if pick.random() < 0.9 else {}
            made = held(lambda now=now, edit=edit: orders.lines(now, [edit]))
            out.append((edit, made, rust.ask("lines", project=sent(now), edits=[edit])))
            if isinstance(made, list):
                now = daw_edits.apply(now, made)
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
            out.append(
                {
                    "op": "set_mix",
                    "track": track,
                    "pan": {"left": -1, "right": 1, "center": 0}[e["side"]] * e.get("far", 1),
                }
            )
        elif e["do"] == "send":
            out.append({"op": "set_mix", "track": track, "send_space": size})
        elif e["do"] == "eq":
            kind = {"hp": "high_pass", "lp": "low_pass", "bell": "peak", "ls": "low_shelf", "hs": "high_shelf"}[
                e["band"]
            ]
            out.append(
                {
                    "op": "add_effect",
                    "track": track,
                    "kind": "eq",
                    "eq_type": kind,
                    "hz": e["hz"],
                    "gain_db": e.get("db", 0),
                }
            )
        elif e["do"].startswith("fade"):
            what = "Pan" if e["do"] == "fade_pan" else "Volume"
            points = [[1, e.get("from", -60)], [9, e.get("to", 0)]]
            out.append({"op": "add_mixer_automation", "track": track, "param": what, "bars": [1, 8], "points": points})
        else:
            out.append(
                {"op": {"tempo": "set_tempo", "mute": "remove_effect"}.get(e["do"], "add_track"), "track": track}
            )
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
        want = [
            adapters.mute_or_cut_beside(text, "mute"),
            adapters.mute_or_cut_beside(text, "cut"),
            adapters.masters_name(text, names),
        ]
        out.append((text, want, rust.ask("adapters", text=text, names=names)))
    differ(out)


LINES = [
    "Hats.volume=-7.5dB", "Hats.volume=0.5", "Hats.volume=-inf", "Hats.pan=0", "Hats.pan=-0.30", "Hats.on=TRUE", "Hats.on=no",
    "Clap.send1=-12dB", "Clap.send1=-inf", "Clap.send9=-12dB", "Clap.send1=0.2", "Hats.volume@", "Hats.volume@ 0:-4.5dB",
    "Hats.volume@ 0:-4.5dB 64:-4.5dB 64:-7.5dB 96:-7.5dB 96:-4.5dB", "Clap.on@ 0:off 64:on", "Clap.on@ 32:off 64:on",
    "Hats.volume@ 0:-4dB 16:-8dB", "Hats.volume@ 16:x", "Hats.volume@ 0:-6dB 62:-6dB 62:-9dB 96:-9dB 96:-6dB",
    "Riser: move 288 320 to 256", "Riser: copy 288 320 to 257", "Riser: cut 1 4", "Riser: cut 0 16", "Riser: clips",
    "Pad/+device eq bell=300,-3", "Pad/+device eq hp=80", "Pad/+device eq hp=80,2", "Pad/+device eq bell=300,-3 beats=128-192", "Pad/+device eq hp=80 beats=130-192", "Pad/+device eq hp=80 bell=1000,-3,2",
    "Pad/+device utility gain=-6dB at=0", "Pad/+device comp ratio=4 attack=10", "Pad/+device drive drive=9dB", "Pad/+device from=Bass/2", "Pad/+device from=Bass/Dist COLDFIRE at=1",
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
            out.append(
                (line, [orders.plain(edit), orders.sentence(edit), by_agent.who(edit)], rust.ask("plain", edit=edit))
            )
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
                out.append(
                    (
                        edit,
                        [orders.plain(want), orders.sentence(want), by_agent.who(want)],
                        rust.ask("plain", edit=want),
                    )
                )
    differ(out)


SECTIONS = {
    "Intro": (1, 16),
    "Build": (17, 32),
    "Drop": (33, 48),
    "Breakdown": (49, 56),
    "Drop 2": (57, 72),
    "Outro": (73, 80),
}
DEVICES = {"Hats": {"ValhallaSupermassive": ["Mix", "Feedback", "DelayWarp"], "EQ": []}, "Clap": {"ValhallaSupermassive": ["Mix"]},
           "Bass": {"Decapitator": ["Drive", "Low Cut Frequency"]}}  # fmt: skip
KNOBS = {"ValhallaSupermassive (vst2)": {"Mix": 0, "Feedback": 3, "DelayWarp": 99}, "Decapitator (vst2)": {"Drive": 1}}
SAYS = ["in the drop", "in the second drop", "in bars 9 to 16", "in the last 4 bars of the drop", "", "", "in both drops", "from bar 33 on",
        "everywhere", "in the first half of the breakdown", "one bar before the build", "in the last bar", "in drop 2"]  # fmt: skip
DOES = ["hats down 3 dB", "kick up two and a half dB", "pull the bass", "pan the ride thirty left", "ride 20% right", "mute everything but the kick",
        "lose the clap", "high-pass the pad at two hundred and fifty", "cut 3 dB at 300 Hz on the vox", "less reverb on the clap, 4 dB",
        "master up 1", "fade the pad out", "fade the hats in from -20 dB", "hats supermassive mix to 30%", "decapitator drive to 40",
        "tempo to 130", "bring the ride back", "3 dB, no, make that 2 off the hats", "leave the kick alone", "all the drums down 2 dB",
        "copy the clap to bar 57", "solo the bass", "the othr hats up 1", "add a riser", "make the kik louder", "remove the pad"]  # fmt: skip


def several_songs(songs: list[Project]) -> list[tuple[Project, say_several.Song]]:
    out = []
    for song in songs:
        there = {t["name"] for t in song.data["tracks"]}
        devices = {track: held for track, held in DEVICES.items() if track in there}
        for track in song.data["tracks"]:
            for device in devices.get(track["name"], {}):
                track["devices"].append({"name": device, "kind": "vst2", "index": 5, "tag": "PluginDevice", "on": True, "xml": "",
                                         "automated": False})  # fmt: skip
        bars = say_several.song_of(song).bars
        sections = {name: place for name, place in SECTIONS.items() if place[1] <= bars}
        out += [(song, say_several.song_of(song, sections, devices)), (song, say_several.song_of(song))]
    return out


def of_several(song: say_several.Song, project: Project, message: str, pick: random.Random) -> str:
    """An answer for a message: the edits that `orders` reads in it, some of them bent, and one that is made up."""
    edits = [dict(edit) for row in orders.taken(project, message) for edit in row["edits"]][:6]
    names = [*song.tracks, *song.returns, "Master", "Nobody"]
    for edit in edits:
        edit.pop("unit", None)
        if pick.random() < 0.3:
            edit["bars"] = pick.choice(
                [[33, 48], [45, 48], [57, 72], [9, 16], [1, song.bars], [16, 16], [49, 52], [9, 8], [1.5, 2]]
            )
        if pick.random() < 0.15 and "track" in edit:
            edit["track"] = pick.choice(names)
        if pick.random() < 0.1:
            edits = bent(edits, pick)
    made_up_ones: list[Any] = [
        {"do": pick.choice(["mute", "cut", "unmute", "fade_out"]), "track": pick.choice(names), "bars": [33, 48]},
        {"do": pick.choice(["mute", "cut", "unmute"]), "track": pick.choice(names)},
        {"do": "level", "track": pick.choice(names), pick.choice(["by", "to"]): pick.choice([-3, 3, 2, 1, -1, 2.5, -2])},
        {"do": "pan", "track": pick.choice(names), "side": pick.choice(["left", "right", "center"]), "far": pick.choice([30, 20, 0.3])},
        {"do": "pan", "track": "Ride", "side": "left"}, {"do": "tempo", "to": 130}, {"do": "fade_in", "track": "Hats", "bars": [33, 48], "to": -20},
        {"do": "knob", "track": "Hats", "device": "ValhallaSupermassive", "knob": pick.choice(["Mix", "Feedback"]), "to": 30},
        {"do": "knob", "track": "Bass", "device": "Decapitator", "knob": "Drive", pick.choice(["to", "by"]): 40},
        {"do": "ask", "for": pick.choice(["amount", "meaning"]), "part": message[:12]}, {"do": "cannot", "part": "add a riser"},
        {"do": "eq", "track": "Pad", "band": "hp", "hz": 250}, {"do": "eq", "track": "Vox chop", "band": "bell", "hz": 300, "db": -3},
        {"do": "copy", "track": "Clap", "bars": [33, 48], "goal": 57}, {"do": "level", "track": "Hats"}, {"do": "dance"}, 3,
        {"do": "level", "track": "Hats", "by": "3"}, {"do": "level", "track": "Hats", "by": -3, "why": "x"},
    ]  # fmt: skip
    edits += pick.sample(made_up_ones, pick.randint(0, 3))
    return json.dumps({"edits": edits}) if pick.random() < 0.98 else "no JSON"


def several(rust: Rust, project: Project, song: say_several.Song, message: str, answer: str) -> tuple[Any, Any]:
    """What becomes of an answer, with and without a project, here and there."""

    def shown(read: say_several.Reading) -> Any:
        return plainly(
            [[[one.edit, one.lines, one.why, say_several.as_said(one.edit)] for one in read.made], read.open]
        )

    as_row = {"song": plainly(dataclasses.asdict(song)), "text": message, "answer": answer}
    want = [
        held(lambda: shown(say_several.checked(song, message, answer))),
        held(lambda: shown(say_several.reading(project, song, message, answer, KNOBS))),
    ]
    return want, [rust.ask("several", **as_row), rust.ask("several", **as_row, project=sent(project), knobs=KNOBS)]


def messages_of(pick: random.Random, n: int) -> list[str]:
    out = [text for text in SENTENCES if len(text) < 300]
    for _ in range(n):
        parts = [f"{pick.choice(DOES)} {pick.choice(SAYS)}".strip() for _ in range(pick.randint(1, 3))]
        out.append(
            (pick.choice(SAYS) + ": " if pick.random() < 0.2 else "")
            + pick.choice([", ", " and ", ". ", "; "]).join(parts)
        )
    return out


CALLED = [["in", "V1", "CH1", "V2", "CH2", "Solo gtr", "A", "out"], ["Intro", "Verse", "Pre", "Chorus", "Verse 2", "Pre 2", "Chorus 2", "End"],
          ["first drop", "break 1", "DROP 2 real", "Break II", "Drop III", "Outro"], ["Build up", "Drop", "Breakdown", "Buildup 2", "2nd drop"],
          ["INTRO", "Pre-Chorus", "Pre-Chorus 2", "Hook", "Bridge", "hook 2", "1", "2"], ["A", "B", "A2", "C", "rest", "Turn", "Peak time"],
          ["Main groove", "Main groove 2", "the big loop", "Interlude", "mid", "Middle 8"]]  # fmt: skip
PLACES = ["{0}", "the {0}", "the first {1}", "the second {1}", "both {1}s", "the last {1}", "{1} 2", "{1} two", "every {1}", "all {1}s", "the {1} ii", "the first 8 bars of {0}", "the end of {0} until the {1}", "the {0} and the {1}",
          "the last 4 bars of the {0}", "the first half of {0}", "the bar before {0}", "the ninth bar of the {1}", "the next 4 bars", "{0} again",
          "the third and fourth bars of {0}", "bars 9 to 16", "the {1} part", "section {0}", "{1}:", "the {1}rs", "the new spot"]  # fmt: skip
SHORTER = ["ch", "chorus", "chours", "ch2", "v", "verse", "vs 1", "pre", "prechorus", "drop", "drp", "build", "buildup", "break", "brk", "breakdwon",
           "hook", "bridge", "solo", "intro", "opening", "outro", "ending", "end", "a", "A", "B", "in", "out", "IN", "rest", "loop", "middle"]  # fmt: skip


def placed(pick: random.Random) -> tuple[say_several.Song, str, str]:
    """A song whose sections have names as people give them, a message with places in it, and an answer with such bars."""
    names, at, sections = pick.choice(CALLED), 1, dict[str, tuple[int, int]]()
    for name in names:
        sections[name] = (at, at + pick.choice([4, 8, 8, 16]) - 1)
        at = sections[name][1] + 1
    song = say_several.Song(
        ["Kick", "Hats", "Solo guitar", "Glockenspiel", "Lead vox", "Main"], ["Hall"], at - 1, sections, {}
    )

    def place() -> str:
        name = pick.choice(names)
        short = pick.choice([*SHORTER, name.lower(), name.split()[0]])
        return pick.choice(PLACES).format(pick.choice([name, name.lower(), name.upper(), short]), short)

    does = ["mute the kick", "drop the hats", "hats down 3", "kick up 1 dB", "copy the hats", "the glock 30 left", "take the solo guitar out",
            "and the lead's vox 2 dB up", "pan the kick 20 right, no, left", "the hats the same on the other side", "add a tuba",
            "just the kick, everything else muted", "only the hats and also the glock, the rest out", "mute everything but the kick, both the hats and my lead vox",
            "shelve 2 dB onto the hats at 9k", "then pull that copy down 4 dB", "kill the hats in bars 17 and 18, bring them back for 19 and 20 three dB louder",
            "the hats muted in the break, and delete their clips", "and that down 4 dB in the whole song",
            "and there delete also the clips of the hats", "is there a kick", "in that part the hats down 3", "over those bars, kick up 1 dB", "hats down 3 there"]  # fmt: skip
    parts = [
        f"{pick.choice(does)} {pick.choice(['in ', 'for ', '', 'from ', 'to '])}{place()}"
        for _ in range(pick.randint(1, 3))
    ]
    if pick.random() < 0.3:
        parts.append(pick.choice(does))
    text = pick.choice([", ", " and ", "\n- ", ". ", " - ", "\n", "; "]).join(parts)
    text = text.upper() if pick.random() < 0.05 else text
    gaps = [(b + 1, a - 1) for _, b in sections.values() for a, _ in sections.values() if b + 1 < a]
    places = [*sections.values(), (1, at - 1), (9, 16), (17, 18), (19, 20), (at - 4, at - 1), pick.choice(gaps)]
    edits: list[Any] = []
    for _ in range(pick.randint(1, 4)):
        first, last = pick.choice(places)
        moved = pick.choice([0, 0, 0, 4, -4, 8, -1, 1])
        bars = pick.choice(
            [
                [first, last],
                [last + moved, last],
                [first, first + moved],
                [first + moved, last + moved],
                [first - 1, first - 1],
            ]
        )
        track = pick.choice(song.tracks)
        edits.append(pick.choice([
            {"do": "mute", "track": track, "bars": bars}, {"do": "level", "track": track, "by": -3, "bars": bars}, {"do": "level", "track": track, "by": 1},
            {"do": "copy", "track": track, "bars": bars, "goal": pick.choice(places)[0]}, {"do": "cut", "track": track, "bars": bars},
            {"do": "pan", "track": track, "side": pick.choice(["left", "right"]), "far": pick.choice([30, 20])},
            {"do": "level", "track": track, "by": pick.choice([-4, 3])}, {"do": "move", "track": track, "bars": bars, "goal": pick.choice(places)[0]},
            {"do": "eq", "track": track, "band": pick.choice(["bell", "hs"]), "hz": 9000, "db": 2}, {"do": "unmute", "track": track, "bars": bars},
            {"do": "cannot", "part": "add a tuba"}, {"do": "ask", "for": "meaning", "part": pick.choice(parts)}]))  # fmt: skip
    return song, text, json.dumps({"edits": edits})


def places_of(rust: Rust, pick: random.Random, typed: Callable[[str], str] = str) -> list[tuple[Any, Any, Any]]:
    song, text, answer = placed(pick)
    text = typed(text)
    row, read = plainly(dataclasses.asdict(song)), say_several.Message(song, text)
    found = plainly([read.text, read.sections, [a for a, _b in read.spots], read.hits])

    def reading() -> Any:
        got = say_several.checked(song, text, answer)
        return plainly([[[one.edit, one.lines, one.why, say_several.as_said(one.edit)] for one in got.made], got.open])

    return [
        ((text, list(song.sections)), found, rust.ask("message", song=row, text=text)),
        ((text, row["sections"], answer), held(reading), rust.ask("several", song=row, text=text, answer=answer)),
    ]


def test_a_place_is_found_the_same_by_any_name_of_a_section(rust: Rust) -> None:
    pick = random.Random(9)
    differ([pair for _ in range(600) for pair in places_of(rust, pick)])


def test_what_a_message_leaves_open_is_open_in_both(rust: Rust, songs: list[Project]) -> None:
    copy = {"do": "copy", "track": "Bass", "bars": [33, 36], "goal": 45}
    down, said = {"do": "level", "track": "Bass", "by": -4}, "copy the bass from bars 33 to 36 to bar 45"
    loud, alone = {"do": "level", "track": "Clap", "by": 3}, "bars 23 and 24: just the clap, everything else muted"
    muted = {"do": "mute", "track": "Clap", "bars": [17, 32]}
    asks: list[tuple[str, list[Any], str]] = [
        (f"{said}, then pull that copy down 4 dB", [copy, down], "where the copy is"),
        (f"{said}, and bring it down 4 dB in the whole song", [copy, down], ""),
("kill the clap in bars 17 and 18, bring it back for 19 and 20 three dB louder", [{**muted, "bars": [17, 18]}, {"do": "unmute", "track": "Clap", "bars": [19, 20]}, loud], "names a place"),
        (alone, [{**muted, "bars": [23, 24]}], "what stays"),
        ("shelve 2 dB onto the hats at 9k", [{"do": "eq", "track": "Hats", "band": "bell", "hz": 9000, "db": 2}], "or a bell"),
    ]  # fmt: skip
    project, song = several_songs(songs)[0]
    for message, edits, why in asks:
        want, got = several(rust, project, song, message, json.dumps({"edits": edits}))
        assert why in str(want), message
        assert want == got, message


def test_a_message_with_several_edits_is_held_to_its_words_the_same(rust: Rust, songs: list[Project]) -> None:
    pick, out, held_songs = random.Random(7), [], several_songs(songs)
    for n, message in enumerate(messages_of(pick, 700)):
        project, song = held_songs[n % len(held_songs)]
        want, got = several(rust, project, song, message, answer := of_several(song, project, message, pick))
        out.append(((message, answer), want, got))
        seen = say_several.shown(song, message)
        asked = plainly(
            [[[m["role"], m["content"]] for m in say_several.messages(seen, message)], say_several.schema(seen)]
        )
        out.append((message, asked, rust.ask("several_asked", song=plainly(dataclasses.asdict(song)), text=message)))
        out.append((message, say_several.plainly(message), rust.ask("plainly", text=message)))
    differ(out)
