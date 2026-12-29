"""zpkt.daw.chat in Rust (zpkt-daw/crates/zpkt-chat) against Python's: the same sentences, edits and answers go through each
part of both, and the same conversations through both commands. The model is invented, and answers both alike."""

from __future__ import annotations

import argparse
import contextlib
import io
import itertools
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.daw.chat_ported import newer
from tests.daw.chat_song import KEY, OpenRouter, Says, a_song
from tests.daw.test_chat import level, lines
from tests.daw.test_offline import SERVER
from tests.daw.words_door import sentences
from zpkt.ableton_live import config
from zpkt.daw import chat, chat_checks, chat_cli, chat_ears, chat_words, edits, offline, openrouter, runs, say_several
from zpkt.daw.model import Project, ProjectError

Row = dict[str, Any]
REPO = Path(__file__).parents[2]
PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
DOOR = Path(PROGRAM).parent / "examples" / "chat_door"
pytestmark = [
    pytest.mark.skipif(not PROGRAM or not DOOR.exists(), reason="ZPKT_RUST_PROGRAM names no program"),
    pytest.mark.skipif(bool(newer()), reason=f"changed in Python since the port: {', '.join(newer())}"),
]


# ---- the parts -----------------------------------------------------------------------------------------------------------


class Door:
    def __init__(self) -> None:
        self.runs = subprocess.Popen([DOOR], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def ask(self, call: str, **more: Any) -> Any:
        assert self.runs.stdin and self.runs.stdout
        self.runs.stdin.write(json.dumps({"call": call, **more}) + "\n")
        self.runs.stdin.flush()
        return json.loads(self.runs.stdout.readline())["done"]


@pytest.fixture
def door() -> Iterator[Door]:
    one = Door()
    yield one
    assert one.runs.stdin and one.runs.stdout
    one.runs.stdin.close()
    one.runs.wait(timeout=10)
    one.runs.stdout.close()


def as_json(value: Any) -> Any:
    return json.loads(json.dumps(value))


SONGS: list[list[str]] = [
    [], ["Tops.on=false", "Pad.on@ 0:off 48:on"], ["Hats.volume=-70dB", "Clap.pan=-0.3"], ["Hats: cut 0 96", "Pad.send1=-3dB"],
    ["Kick: cut 48 64", "Hats: cut 48 64", "Clap: cut 48 64", "Pad: cut 48 64"],
]  # fmt: skip


@pytest.fixture
def songs(tmp_path: Path) -> list[Project]:
    song = a_song(tmp_path)
    return [edits.apply(song, some) for some in SONGS]


def of(song: Project) -> Row:
    return {"dir": str(song.dir), "data": song.data}


def test_the_rules_are_the_same() -> None:
    assert (REPO / "zpkt-daw/crates/zpkt-chat/src/rules.txt").read_text() == chat_words.RULES


def test_the_song_is_told_alike(door: Door, songs: list[Project]) -> None:
    for song in songs:
        state = chat_words.state(song)
        assert door.ask("song", project=of(song)) == [as_json(state), chat_words.told(state)]


MESSAGES = [
    "make the drop bigger", "can you make the kick punchier?", "darker intro", "thin the pad", "kick and clap tighter", "a bit more",
    "mute the pad, the drop feels empty", "what is in bars 9 to 12?", "mute all vocals, and the kick up 1 dB",
    "Kick down 1 dB. Mute the clap in bar 9. Pad down 1 dB.", "the pad up 1 dB in the break", "all hats down 2 dB in bars 17 to 24",
    "no, only 2 dB down", "hats down 2 dB in total", "hats down 2 dB, kick down 3 dB", "pad 30% left", "tops down 2 dB",
    "make bars 9 – 12 and 13-16 warmer; then fade out from 20 to 24\nand back", "drop the hats 2 dB in the second verse",
]  # fmt: skip
BEFORE: list[list[Row]] = [
    [],
    [{"message": "hats down 2 in bars 13 to 16", "edits": [level("Hats", -2, 13, 16)], "said": "", "kept": "after"}],
    [{"message": "bigger", "edits": [], "said": "", "kept": "A", "versions": [{"name": "A", "edits": [level("Kick", 2)]}]},
     {"message": "how loud is it?", "edits": [], "said": "Quite."}, {"message": "pad é up", "edits": [level("Pad", 1)], "said": "", "kept": "before"}],
]  # fmt: skip


def test_a_message_is_understood_alike(door: Door, songs: list[Project]) -> None:
    for n, text in enumerate([*MESSAGES, *sentences()]):
        song, before = songs[n % len(songs)], BEFORE[n % 3]
        state = chat_words.state(song)
        its, roles = chat_checks.song_of(state), {t["role"] for t in state["tracks"]}
        (*earlier, last) = chat_words.question(text, before, state)
        want = [chat_checks.vague(its, text), chat_checks.left_out(its, text, [], roles), [earlier, last[1]],
                chat_words.parts_of(text), chat_words.sentences(text), offline.why_not(its, text)]  # fmt: skip
        assert door.ask("text", project=of(song), text=text, before=before) == as_json(want), text


RAWS: list[Row] = [
    level("Hats", -2, 13, 16), level("kick", 1), level("Snare", -3), level("Tops", -2), level("Main", -1), level("Pad", 40),
    {"do": "level", "track": "Pad", "to": -6}, {"do": "level", "track": "Pad", "to": {"halfway": ["Kick", "Clap"]}},
    {"do": "level", "tracks": {"role": ["hats", "clap"]}, "by": -2}, {"do": "mute", "tracks": {"role": "vocal"}, "bars": [13, 16]},
    {"do": "mute", "tracks": {"silent_in": [9, 12]}}, {"do": "mute", "tracks": {"colour": "red"}},
    {"do": "level", "tracks": {"quieter_than": "Clap", "leave_out": "loudest"}, "by": 1}, {"do": "level", "tracks": {"only": "2 quietest", "but_not": ["Pad"]}, "by": 1},
    {"do": "level", "tracks": {"sends_to": "Reverb"}, "by": 1.5}, {"do": "level", "tracks": {"plays_in": [9, 12]}, "by": -1, "bars": [9, 12]},
    {"do": "mute", "track": "Kick", "bars": [13, 16]}, {"do": "unmute", "track": "Kick"}, {"do": "unmute", "track": "Pad", "bars": [1, 24]},
    {"do": "eq", "track": "Pad", "band": "hp", "hz": 200}, {"do": "eq", "track": "Pad", "band": "hp", "hz": 200, "bars": [1, 24]},
    {"do": "eq", "track": "Pad", "band": "bell", "hz": 330, "db": -12, "bars": [13, 16]}, {"do": "eq", "track": "Main", "band": "highshelf", "hz": 8000, "db": 2},
    {"do": "pan", "track": "Pad", "side": "right", "far": 30, "unit": "%"}, {"do": "pan", "track": "Hats", "side": "left", "far": 100, "bars": [9, 16]},
    {"do": "send", "track": "Hats", "return": "Reverb", "to": -10}, {"do": "send", "track": "Pad", "return": "Reverb", "by": 3, "bars": [9, 12]},
    {"do": "send_off", "track": "Pad", "return": "Reverb"}, {"do": "send", "track": "Pad", "return": "Echo", "to": -3},
    {"do": "cut", "track": "Clap", "bars": [9, 10]}, {"do": "copy", "track": "Clap", "bars": [9, 10], "goal": 1}, {"do": "move", "track": "Clap", "bars": [9, 10], "goal": 3},
    {"do": "fade_out", "track": "Pad", "bars": [21, 24]}, {"do": "fade_in", "track": "Hats", "bars": [1, 4]}, {"do": "fade", "track": "Kick", "from": -10, "to": 0, "bars": [1, 8]},
    {"do": "tempo", "to": 130}, {"do": "level", "track": "Pad"}, {"do": "level", "track": "Pad", "by": "2"}, {"do": "mute", "track": "Kick", "bars": [30, 40]}, {"track": "A"},
    {"do": "level", "track": "Hats", "by": -2, "bars": "13-16"}, {"do": "level", "track": ["Hats", "Kick"], "by": -2}, {"do": "mute", "track": "Kick", "bars": 9},
]  # fmt: skip


def of_edits(
    song: Project, text: str, raws: list[Row], before: list[Row], last: list[int] | None, one_of: bool
) -> list[Row]:
    state, out = chat_words.state(song), list[Row]()
    its, into = chat_checks.song_of(state), {t["name"]: t.get("into") for t in state["tracks"]}
    for raw in raws:
        try:
            made = chat_words.edits_of(raw, state)
            done, written = chat_words.tried(song, made)
        except ProjectError as why:
            out.append({"no": str(why), "never": isinstance(why, chat_words.Never)})
            continue
        after = chat_words.state(done)
        both = [(raw, edit) for edit in made]
        found = chat_checks.doubts(its, text, both, before, into, one_of=one_of)
        at = [next(n for n, edit in enumerate(made) if edit is one) for one, _why in found]
        out.append(as_json({
            "made": made, "lines": written, "words": chat_words.in_words(made, state, after),
            "plain": [chat_words.in_plain(edit) for edit in made], "place": chat_words.place_of(made, after, last),
            "hush": chat_ears.unheard(made, state, after), "said": chat_checks.as_said(its, text, made),
            "doubts": [[n, why] for n, (_edit, why) in zip(at, found, strict=True)],
        }))  # fmt: skip
    return out


def test_an_edit_becomes_the_same_and_is_doubted_alike(door: Door, songs: list[Project]) -> None:
    for n, text in enumerate([*MESSAGES, "hats down 2 dB in bars 13 to 16", "hats down 2 dB", "a bit less than that"]):
        for song, before in itertools.product(songs[n % 2 :: 2], BEFORE):
            last = [[15, 18], None, [9, 12]][n % 3]
            want = of_edits(song, text, RAWS, before, last, one_of := n % 5 == 1)
            got = door.ask("edits", project=of(song), text=text, edits=RAWS, before=before, last=last, one_of=one_of)
            for raw, own, other in zip(RAWS, want, got, strict=True):
                assert other == own, (text, raw)


def test_the_messages_with_known_edits_are_doubted_alike(door: Door) -> None:
    held = json.loads((REPO / "scripts/data/several_asks.json").read_text())
    for ask in held["asks"]:
        song = held["songs"][ask["song"]]
        names = [t["name"] for t in song["tracks"] if t["kind"] != "return"]
        returns = [t["name"] for t in song["tracks"] if t["kind"] == "return"]
        sections = {name: (first, last) for name, (first, last) in song["sections"].items()}
        its = say_several.Song([*names, "Main"], returns, song["bars"], sections)
        row = {"tracks": its.tracks, "returns": returns, "bars": song["bars"], "sections": song["sections"]}
        want = [edit for edit in ask["want"] if edit["do"] not in ("knob", "ask", "cannot", "tempo")]
        changed = [[{k: v for k, v in edit.items() if k != "bars"} for edit in want],
                   [{**edit, "by": -9} if "by" in edit else edit for edit in want], [{**edit, "track": "Nobody"} for edit in want]]  # fmt: skip
        for made in [want, *changed]:
            found = chat_checks.doubts(its, ask["say"], [(edit, edit) for edit in made])
            told = [[next(n for n, edit in enumerate(made) if edit is one), why] for one, why in found]
            assert door.ask("doubts", song=row, text=ask["say"], edits=made) == told, ask["say"]


def test_an_answer_is_read_alike(door: Door) -> None:
    whole = lines(level("A {x}", -2, 1, 2), {"do": "mute", "track": "B"})
    fenced = f"Here it is:\n```json\n[{whole.replace(chr(10), ',')}]\n```\nDone."
    given = ["", "There is no cowbell [yet], so no.", '{"track":"A"}', '{"edits":[{"do":"mute","track":"A {x}"}]}', fenced,
             '{"do":"mute","track":"A"}\n{"do":"mute","tra\n{"do":"mute","track":"C"}', "é [1, 2] {} NaN",
             '{"do":"level","track":"A","by":-2,"by":3}', '{"do":"level","track":"A","by":"-2 dB","bars":[1,2,3]}']  # fmt: skip
    for text in [*given, *(whole[:n] for n in range(len(whole))), *(fenced[n:] for n in range(len(fenced)))]:
        try:
            want = as_json([list(part) if isinstance(part, tuple) else part for part in chat_words.read(text)])
        except (ValueError, OverflowError):
            continue
        assert door.ask("read", text=text) == want, text


def test_why_a_song_cannot_be_played_is_told_alike(door: Door) -> None:
    for why in ("the edited place does not come before the song: Fill has a stage that only Live can make\n"
                "zpkt daw cannot play 1 track of this song yet, so nothing was rendered.\n  Fill: a stretched audio clip, Auto Filter\n"
                "Give each device a stand-in in the project's substitutes.json, or switch it off with `zpkt daw set`.",
                "one\n  the disk is full  \n", ""):  # fmt: skip
        assert door.ask("short", text=why) == chat_ears.short(why)


# ---- whole conversations -------------------------------------------------------------------------------------------------


class Side:
    """A song of its own, a made-up model of its own, and `zpkt daw chat` on them. `folder` is all that differs."""

    def __init__(self, folder: Path, says: Says) -> None:
        self.folder, self.model = folder, OpenRouter(says)
        self.model.server.handle_error = lambda *_: None  # type: ignore[method-assign]  # who asked may hang up
        folder.mkdir()
        (folder / "key.txt").write_text(KEY)
        self.env = {"ZPKT_DATA_DIR": str(folder / "rig-data"), "ZPKT_RIG_CONFIG": str(folder / "rig.toml"),
                    "ZPKT_CONFIG_DIR": str(folder / "config"), "ZPKT_DAW_KEEP": "off", "ZPKT_DAW_CHAT": "true",
                    "ZPKT_DAW_CHAT_KEY": str(folder / "key.txt")}  # fmt: skip
        with self.here():
            self.song = a_song(folder)

    @contextlib.contextmanager
    def here(self) -> Iterator[None]:
        was = {name: os.environ.get(name) for name in self.env}
        os.environ.update(self.env)
        config.rig.cache_clear()
        try:
            yield
        finally:
            for name, value in was.items():
                os.environ.pop(name) if value is None else os.environ.update({name: value})
            config.rig.cache_clear()

    def run(self, argv: list[str], typed: str = "") -> tuple[int, str]:
        raise NotImplementedError

    def plain(self, text: str) -> str:
        """Without what differs from run to run: where it is, when it was, and how long it took."""
        text = text.replace(str(self.folder.resolve()), "HERE").replace(str(self.folder), "HERE")
        text = re.sub(r"\b[0-9a-f]{8}\b", "PLACE", text)
        text = re.sub(r"HERE/\S*/(?:runs|trips|renders|cache)/\S+?\.(wav|flac)", r"A RENDER.\1", text)
        text = re.sub(r"\w+Error: [^\"\n]*nowhere\.wav[^\"\n]*", "no file /nowhere.wav", text)  # each in its own words
        text = re.sub(r"\[Errno \d+\] Connection refused|Connection refused \(os error \d+\)", "nobody is there", text)
        return re.sub(r"\d+\.\d\d s\b", "N s", text)

    def held(self) -> Row:
        """What is on the disk: the song, what the chat wrote down, and its sounds."""
        home = self.folder / "rig-data" / "daw" / "chat"
        rows = [json.loads(line) for file in sorted(home.glob("*.jsonl")) for line in file.read_text().splitlines()]
        for row in rows:
            row.pop("t")
            row["seconds"] = sorted(row.get("seconds") or {})
            for name in ("song", "song_before", "file"):
                row[name] = bool(row.get(name))
        data = Project.load(self.song.dir).data
        state = re.sub(r"\b[0-9a-f]{16}\b", "MARK", self.plain(json.dumps(rows, sort_keys=True)))
        kept = sorted(self.plain(str(file)) for file in home.rglob("*") if file.is_file())
        modes = {oct(file.stat().st_mode & 0o777) for file in home.glob("*.jsonl")}
        return {"edits": data.get("edits"), "tracks": self.plain(json.dumps(data["tracks"], sort_keys=True)),
                "rows": json.loads(state), "files": kept, "modes": modes, "spent": json.loads((home / "spent.json").read_text())
                if (home / "spent.json").exists() else None}  # fmt: skip


class Python(Side):
    def run(self, argv: list[str], typed: str = "") -> tuple[int, str]:
        out = io.StringIO()
        port, real = self.model.server.server_address[1], openrouter.Door
        given = iter(typed.splitlines())

        def line(_prompt: str) -> str:
            try:
                return next(given)
            except StopIteration:
                raise EOFError from None

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), self.here(), pytest.MonkeyPatch.context() as m:  # fmt: skip
            m.setattr("builtins.input", line)
            m.setattr(openrouter, "Door", lambda key: real(key, "127.0.0.1", port, plain=True))
            m.delenv(chat.SESSION, raising=False)
            try:
                code = chat_cli.run(_parsed(["chat", "Secret name", *argv]), lambda: runs.find("Secret name"))
            except ProjectError as why:
                print(why)
                code = 1
        said = re.sub(
            r"(?m)^(?:.* s: \d+ jobs, .*|Main: .*\.wav|first, beats .*)\n", "", out.getvalue()
        )  # a render in this process, beside the chat
        return code, self.plain(said)


def _parsed(argv: list[str]) -> argparse.Namespace:
    given = argparse.ArgumentParser()
    given.add_argument("command")
    given.add_argument("project")
    given.add_argument("words", nargs="*")
    for name in ("undo", "new", "show", "quiet"):
        given.add_argument(f"--{name}", action="store_true")
    given.add_argument("--keep")
    given.add_argument("--json", action="store_true", dest="as_json")
    return given.parse_args(argv)


class Rust(Side):
    def run(self, argv: list[str], typed: str = "") -> tuple[int, str]:
        env = {**os.environ, **self.env, "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off",
               "ZPKT_CHAT_STAND_IN": str(self.model.server.server_address[1])}  # fmt: skip
        done = subprocess.run([PROGRAM, "daw", "chat", "Secret name", *argv], env=env, input=typed, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)  # fmt: skip
        return done.returncode, self.plain(done.stdout.replace("> ", ""))


Steps = list[list[str] | str]  # a command line, or the lines of a typed conversation


def both(folder: Path, says: Callable[[], Says], steps: Steps, prepared: Callable[[Side], None] | None = None) -> Row:
    """The same steps on both sides. After each of them all has to be the same."""
    sides = [Python(folder / "python", says()), Rust(folder / "rust", says())]
    told = list[str]()
    try:
        for side in sides:
            if prepared:
                prepared(side)
        for step in steps:
            outs = []
            for side in sides:
                code, out = side.run([], step) if isinstance(step, str) else side.run([*step, "--quiet"] if "--show" not in step and "--undo" not in step else step)  # fmt: skip
                bodies = sorted(json.dumps(body, sort_keys=True) for body in side.model.asked)
                outs.append(
                    {"code": code, "out": _still(out), "asked": bodies, "keys": set(side.model.keys), **side.held()}
                )
            for name in outs[0]:
                assert outs[1][name] == outs[0][name], (step, name)
            told.append(outs[0]["out"])
        return {"told": told, **sides[0].held(), "asked": sides[0].model.asked}
    finally:
        for side in sides:
            side.model.close()


def _still(out: str) -> str:
    """JSON that the command printed, without its times. And no empty line at the end."""
    try:
        row = json.loads(out)
    except ValueError:
        return out.rstrip()
    row["seconds"] = sorted(row["seconds"])
    return json.dumps(row, sort_keys=True)


def always(text: str) -> Callable[[], Says]:
    return lambda: lambda _body: text


def in_turn(*answers: str) -> Callable[[], Says]:
    def fresh() -> Says:
        given = iter(answers)
        return lambda _body: next(given)

    return fresh


def by_part(body: Row) -> str:
    part = body["messages"][-1]["content"]
    part = part if isinstance(part, str) else part[-1]["text"]
    part = part.partition("YOUR PART: ")[2]
    return "!400" if part.startswith("Mute") else lines(level(part.split()[0], -1))


def by_way(body: Row) -> str:
    way = body["messages"][-1]["content"]
    way = way if isinstance(way, str) else way[-1]["text"]
    way = way.partition("YOUR WAY: ")[2]
    by, track = (2, "Kick") if "plainest" in way else (3, "Pad") if "what plays when" in way else (1.5, "Clap")
    return lines(level(track, by, 13, 16))


def quick_fails(body: Row) -> str:
    return lines(level("Hats", -2)) if "claude" in body["model"] else "!429"


def put_right(body: Row) -> str:
    return (
        lines(level("Clap", -3))
        if "claude" in body["model"]
        else lines(level("Hats", -2)) + '\n{"do":"level","track":"Clap","by"'
    )


def muted(side: Side) -> None:
    edits.change(side.song, "Hats.on=false")
    side.song.save()


def without_a_file(side: Side) -> None:
    side.song.data["tracks"][3]["clips"][0]["file"] = "/nowhere.wav"
    side.song.save()


def changed_by_hand(side: Side) -> None:
    side.song.data["tracks"][0]["name"] = "--clear"
    side.song.save()


def without_internet(side: Side) -> None:
    """Nobody answers at OpenRouter's address, and there is a small model on this machine."""
    side.model.close()
    bin_ = side.folder / "bin"
    bin_.mkdir()
    (side.folder / "small.gguf").write_text("a model")
    (side.folder / "answer").write_text(json.dumps({"edits": [level("Hats", -2)]}))
    (bin_ / "llama-server").write_text(SERVER.format(python=sys.executable, home=str(side.folder)))
    (bin_ / "llama-server").chmod(0o755)
    side.env |= {"ZPKT_DAW_CHAT_OFFLINE": str(side.folder / "small.gguf"), "PATH": f"{bin_}:{os.environ['PATH']}"}


HATS = lines(level("Hats", -6, 13, 16), {"do": "mute", "track": "Kick", "bars": [13, 16]})
TALKS: dict[str, tuple[Callable[[], Says], Steps, Callable[[Side], None] | None]] = {
    "an edit, its undo and its show": (in_turn(HATS, lines(level("Kick", -2)), "Fine."), [
        ["hats down 6 dB and no kick in bars 13 to 16"], ["kick", "down", "2"], ["is it good?"], ["--undo"], ["--undo"], ["--undo"],
        ["--show", "hats down 2 dB in bars 9 to 12"]], None),
    "as JSON": (always(HATS), [["--json", "hats down 6 dB and no kick in bars 13 to 16"]], None),
    "versions": (lambda: by_way, [["make bars 13 to 16 bigger"], ["--keep", "b"], ["--keep", "now"], ["--keep", "A"], ["--keep", "x"], ["and less?"]], None),
    "versions that were asked for": (lambda: by_way, [["versions: kick up in bars 13 to 16"], ["--show", "versions: kick up"]], None),
    "before and after": (always(HATS), [["hats down 6 dB in bars 13 to 16"], ["--keep", "before"], ["--keep", "after"], ["--keep", "A"], ["--new"], ["--keep", "before"]], None),
    "in parts": (lambda: by_part, [["Kick down 1 dB. Clap down 1 dB. Pad down 1 dB."], ["Kick down 1 dB. Mute the clap in bar 9. Pad down 1 dB."]], None),
    "the stronger model answers": (lambda: quick_fails, [["hats down 2 dB"]], None),
    "nobody answers": (always("!cut"), [["hats down 2 dB"]], None),
    "the key is no good": (always("!401"), [["hats down 2 dB"]], None),
    "no money": (always("!402"), [["hats down 2 dB"]], None),
    "an error that repeats the key": (always("!500"), [["hats down 2 dB"]], None),
    "too long": (always("!length"), [["hats down 2 dB"]], None),
    "an error in the middle": (always("!error"), [["hats down 2 dB"]], None),
    "put right": (lambda: put_right, [["hats down 2, clap down 3"]], None),
    "not put right": (always(lines(level("Hats", -2), {"do": "tempo", "to": 130}) + '\n{"do":"level","tra'), [["hats down 2, and faster"]], None),
    "careful": (always("Yes."), [["careful: Is it good? Say so. Or not."]], None),
    "like that already": (always(lines({"do": "unmute", "track": "Kick"})), [["bring the kick back"]], None),
    "nothing to say": (always(""), [["hats down 2 dB"]], None),
    "no such track": (always(lines({"do": "mute", "tracks": {"role": "vocal"}, "bars": [13, 16]}, level("Snare", -3), level("kick", 1, 13, 16))),
                      [["mute all vocals in bars 13 to 16, snare down 3, and the kick up 1 dB there"]], None),
    "doubted": (always(lines({"do": "level", "tracks": {"role": ["hats", "clap"]}, "by": -2})), [["hats and claps down 2 dB in bars 13 to 16"]], None),
    "nobody hears it": (always(lines(level("Hats", -2, 13, 16))), [["hats down 2 dB in bars 13 to 16"]], muted),
    "no version is heard": (always(lines(level("Hats", 2, 13, 16))), [["make bars 13 to 16 bigger"]], muted),
    "no sound": (always(lines(level("Hats", -2))), [["hats down 2"]], without_a_file),
    "a name like an option": (always(lines(level("--clear", -1))), [["turn that track down"]], changed_by_hand),
    "an EQ of some bars": (always(lines({"do": "eq", "track": "Pad", "band": "bell", "hz": 330, "db": -12, "bars": [13, 16]})),
                           [["cut the mud on the pad in bars 13 to 16"], ["--undo"]], None),
    "without internet": (always("Yes."), [["hats down 2 dB"], ["everything but the kick 2 dB down"], ["make the drop bigger"], ["hats down 3 dB"],
        ["careful: hats down 2 dB"], ["--json", "hats down 2 dB"], "hats down 2 dB"], without_internet),
    "typed": (always(lines(level("Kick", -2))), [
        "help\nsaved\nsave as one\nsave\nkick down 2\na\nb\nc\nopen 1\nsaved\nopen 7\nopen the hats\nundo\nundo\nshow hats up\nnew\nnow\nquit",
        "undo\nkeep before"], None),
}  # fmt: skip


@pytest.mark.parametrize("name", TALKS)
def test_a_conversation_goes_the_same_way(tmp_path: Path, name: str) -> None:
    says, steps, prepared = TALKS[name]
    both(tmp_path, says, steps, prepared)
