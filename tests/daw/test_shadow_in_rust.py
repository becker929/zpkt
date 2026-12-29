"""Shadow mode in zpkt-daw/crates/zpkt-words against Python's: the same words to the agent, and the same lines in both logs.

It runs as tests/daw/test_words_in_rust.py does. All that anybody says here is invented.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import random
import re
import stat
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from scripts.score_plain_edits import ASKS, made_up

from tests.daw.test_words_in_rust import differ, held, plainly, sent
from tests.daw.words_door import DOOR, Rust, sentences
from zpkt.ableton_live import config
from zpkt.daw import asked, cli, locked, orders, planlog, plans_tryout, runs, say_several
from zpkt.daw.model import Project

pytestmark = pytest.mark.skipif(not DOOR, reason="ZPKT_WORDS_DOOR names no program")
SESSION = "11111111-2222-3333-4444-555555555555"
T0 = 1_798_000_000
Row = dict[str, Any]


# ---- a model ---------------------------------------------------------------------------------------------------------


class Model(BaseHTTPRequestHandler):
    """A server that holds a model of the second form. It reads a few sentences."""

    several: Row = {}  # noqa: RUF012  (what a model of the third form says to anything)

    def do_GET(self) -> None:
        self.answer({"model_path": "/models/small.gguf"})

    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "messages" in asked:  # the third form, which this model does not read
            return self.answer({"choices": [{"message": {"content": json.dumps(self.several)}}]})
        text = asked["prompt"].lower()
        name = next((n for n in ("Clap", "Kick", "Bass") if n.lower() in text.rsplit("order", 1)[-1]), "Hats")
        by = next((n for n in (-7, -3, -2, -1, 2) if str(abs(n)) in text.rsplit("order", 1)[-1]), -3)
        edit: Row = {"do": "level", "track": name, "by": by}
        if "mute" in text:
            edit = {"do": "mute", "track": name}
        elif "set the clap" in text:
            edit = {"do": "level", "track": "Clap", "to": -7}
        self.answer({"content": json.dumps({"edits": [edit]})})

    def answer(self, value: Row) -> None:
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture
def model() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


# ---- two rigs, one for each --------------------------------------------------------------------------------------------


class Rigs:
    """The same person, home and song twice: zpkt's own files are apart."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch, url: str = "") -> None:
        self.patch, self.folder, self.url = monkeypatch, folder, url
        monkeypatch.setenv("HOME", str(folder / "home"))
        monkeypatch.setenv("ZPKT_EDIT_MODEL_URL", url)
        monkeypatch.setenv("ZPKT_ASK_DIR", str(folder / "ask"))
        for who in ("rust", "python"):
            self.turn(who)
            project = made_up(json.loads(ASKS.read_text())["song"], folder / who / "asks")
            project.save()
            runs.register(project)
        env = {k: v for k, v in os.environ.items() if k not in shadow_names()}
        self.rust = Rust(env | {"ZPKT_DATA_DIR": str(folder / "rust/data"), "ZPKT_EDIT_MODEL_SHADOW": "true"})

    def turn(self, who: str, on: bool = False) -> None:
        self.patch.setenv("ZPKT_DATA_DIR", str(self.folder / who / "data"))
        self.patch.setenv("ZPKT_EDIT_MODEL_SHADOW", "true" if on else "false")
        config.rig.cache_clear()

    def python(self, argv: list[str]) -> str:
        self.turn("python", on=True)
        return "".join(ran(argv)[1:])

    def in_rust(self, argv: list[str]) -> str:
        """The same command, with Python for the edit itself."""
        self.turn("rust")
        args = cli.parse_args(argv)
        errors = list[str]()

        def edit() -> Row:
            code, held, error = ran(argv)
            errors.append(error)
            return {"code": code, "held": held}

        self.rust.run = edit
        env = {name: os.environ[name] for name in shadow_names() if name in os.environ}
        got = self.rust.ask(
            "shadow", command=args.command, project_name=getattr(args, "project", ""), edit=getattr(args, "edit", []),
            vary=getattr(args, "vary", []), variant=getattr(args, "variant", []), prompt=getattr(args, "prompt", None) or [],
            clear=getattr(args, "clear", False), json=getattr(args, "as_json", False), argv=argv, env=env,
        )  # fmt: skip
        return got["why"] if isinstance(got, dict) else got + "".join(errors)

    def file(self, who: str, name: str) -> list[Row]:
        return logged(self.folder / who, name)


def shadow_names() -> tuple[str, ...]:
    return "ZPKT_APP_SESSION", "CLAUDE_CODE_SESSION_ID", "GEMINI_CLI"


def ran(argv: list[str]) -> tuple[int, str, str]:
    """The code of a command, what it printed, and why it stopped."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit) as end:
        cli.main(argv)
    code = end.value.code
    return (1, out.getvalue(), code) if isinstance(code, str) else (code or 0, out.getvalue(), "")


def logged(folder: Path, name: str) -> list[Row]:
    """A log without what no two runs share: times, ids that were made up, and the folder's own name."""
    file, ids = folder / "data/daw" / name, dict[str, str]()
    if not file.exists():
        return []
    text = file.read_text().replace(str(folder), "FOLDER")
    text = re.sub(r"\b[0-9a-f]{12}\b", lambda m: ids.setdefault(m[0], f"id{len(ids)}"), text)
    text = re.sub(r'"seconds": [\d.]+', '"seconds": 0', text)
    text = re.sub(r'"t": "\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4}"', '"t": "then"', text)
    return [json.loads(line) | {"": list(json.loads(line))} for line in text.splitlines()]  # "": the order of its names


def says(text: str, ident: str, n: float, **more: Any) -> None:
    """The person types a message in Claude Code."""
    file = Path.home() / f".claude/projects/-Users-me-zpkt/{SESSION}.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    row = {"type": "user", "uuid": ident, "timestamp": T0 + n, "message": {"content": text}, **more}
    tool = {"type": "user", "uuid": f"t{ident}", "timestamp": T0 + n,
            "message": {"content": [{"type": "tool_result", "content": "user"}]}}  # fmt: skip
    with file.open("a") as f:
        f.writelines(json.dumps(r) + "\n" for r in (row, tool))


# ---- the comparisons ---------------------------------------------------------------------------------------------------


def test_a_session_of_edits_is_told_and_written_down_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    rigs = Rigs(tmp_path, monkeypatch, model)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION)
    monkeypatch.setattr(cli, "_rendered", lambda _args, _argv: print('{"files": {"a": 1.0}}') or 0)
    monkeypatch.setattr(cli, "_again", lambda project, keep_edits: without_edits(project))

    def both(*argv: str) -> None:
        said = {"rust": rigs.in_rust(list(argv)), "python": rigs.python(list(argv))}
        got, want = (
            re.sub(r'"seconds": [\d.]+', "", text.replace(str(tmp_path / who), "")) for who, text in said.items()
        )
        assert got == want, argv

    says("hi there", "m0", 0)
    says("The drop doesn't hit. Hats are all over it, mail me at a@b.co", "m1", 1)
    both("set", "asks", "Hats.volume=-9dB")  # refused, and shown how
    both("set", "asks", "Hats.volume=-9dB", "--prompt", " ")
    both("set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    both(
        "set",
        "asks",
        "Kick.volume=-1dB",
        "Clap.on=false",
        "--prompt",
        "raise the kick by 2 dB",
        "--prompt",
        "mute the clap",
    )
    says("does the kick need a layer?", "m2", 2)
    says("less than that on the hats", "m3", 3)
    both(
        "set", "asks", "Hats.volume=-7dB", "--prompt", "lower the hats by 1 dB", "--prompt", "make it warmer; it's cold"
    )
    both(
        "render",
        "asks",
        "--variant",
        "Clap.volume=-3dB; Hats.pan=0.2",
        "--variant",
        "as is",
        "--prompt",
        "set it's level",
    )
    both("render", "asks", "--vary", "Hats.volume=-9dB,-12dB", "--prompt", "lower the hats by 2 dB", "--json")
    both("render", "asks", "--variant", "Hatz.volume=-3dB", "--prompt", "lower the hats by 3 dB")
    both("set", "asks", "Hatz.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    both("set", "asks", "Hats: clips")
    both("set", "asks")
    says("start over", "m4", 4)
    both("set", "asks", "--clear")
    both("set", "asks", "--clear")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    both("set", "asks", "Bass.volume=-4dB", "--prompt", "lower the bass by 2 dB")
    for who in ("rust", "python"):
        folder = tmp_path / who / "asks"
        without_edits(Project.load(folder))
    both("set", "asks", "Bass.volume=-5dB", "--prompt", "lower the bass by 3 dB")

    for name in ("shadow.jsonl", "plans/log.jsonl", "edit-model-forms.json"):
        got, want = (rigs.file(who, name) if "jsonl" in name else [json.loads(
            (tmp_path / who / "data/daw" / name).read_text())] for who in ("rust", "python"))  # fmt: skip
        assert len(got) == len(want) > 0
        differ([(f"{name}, line {n}", b, a) for n, (a, b) in enumerate(zip(got, want, strict=True))])
    assert len(rigs.file("python", "shadow.jsonl")) == 9
    for name in ("shadow.jsonl", "plans/log.jsonl", "plans"):
        modes = [stat.S_IMODE((tmp_path / who / "data/daw" / name).stat().st_mode) for who in ("rust", "python")]
        assert modes[0] == modes[1]

    for who in ("rust", "python"):  # each reads what the other wrote
        rigs.turn(who)
        env = os.environ | {"ZPKT_DATA_DIR": str(tmp_path / who / "data")}
        reader = Rust(env)
        assert reader.ask("records") == plainly(planlog.records())
        reader.end()
    rigs.rust.end()


def without_edits(project: Project) -> Project:
    project.data["edits"] = []
    project.save()
    return project


SEVERAL = {"edits": [{"do": "level", "for": "hats", "track": "Hats", "by": -3}, {"do": "mute", "for": "x", "track": "Clap"},
                     {"do": "ask", "part": "warmer", "for": "amount"}]}  # fmt: skip


def test_an_edit_in_words_is_said_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rigs = Rigs(tmp_path, monkeypatch, model)
    monkeypatch.setattr(cli, "_rendered", lambda _args, argv: print(json.dumps(argv)) or 0)
    called = list[tuple[Any, Any, Any]]()

    def both(*argv: str) -> None:
        rigs.turn("rust", on=True)
        got = subprocess.run([DOOR, *argv], capture_output=True, text=True, timeout=30, check=False)
        rigs.turn("python", on=True)
        want = ran(list(argv))
        said = [
            re.sub(r"in \d+\.\d\d s", "in no time", text)
            for text in (want[1] + want[2], got.stdout + got.stderr.rstrip("\n"))
        ]
        called.append((argv, (want[0], said[0]), (got.returncode, said[1])))

    more = ["--track", "Hats", "--track", "Main", "--hear", "16", "--play"]
    both("say", "asks", "lower", "the", "hats", "by", "3", "dB")
    both("say", "asks", "lower the hats by 3 dB", *more)
    both("say", "asks", "--lines", "it's the clap: 2 dB up")
    both("say", "asks", "make it warmer")
    both("say", "nothing", "lower the hats by 3 dB")
    forms = tmp_path / "rust/data/daw/edit-model-forms.json"
    for who in ("rust", "python"):  # and a model of the third form
        file = tmp_path / who / "data/daw/edit-model-forms.json"
        file.write_text(json.dumps({"/models/small.gguf": say_several.FIRST}))
    monkeypatch.setattr(Model, "several", SEVERAL)
    both("say", "asks", "hats 3 dB down, mute the clap, and make it warmer")
    monkeypatch.setattr(Model, "several", {"edits": SEVERAL["edits"][2:]})
    both("say", "asks", "make it warmer")
    monkeypatch.setattr(Model, "several", {"edits": 3})
    both("say", "asks", "make it warmer")
    rigs.rust.end()
    assert forms.exists()
    differ(called)
    assert "left out" in called[5][1][1] or "open: " in called[5][1][1]


def test_without_a_model_the_same_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rigs = Rigs(tmp_path, monkeypatch)
    argv = ["set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB"]
    assert rigs.in_rust(argv) == rigs.python(argv)
    assert rigs.file("rust", "shadow.jsonl") == rigs.file("python", "shadow.jsonl")
    rigs.rust.end()


WORDS = [
    "key sk-abcdefghijklmnop1234 there", "my password is hunter2, and token: abc", "call +1 (555) 123-4567 now",
    "see https://x.y/z?token=1 and https://x.y/z", "a@b.co", "eyJabc.def.ghi", "-----BEGIN KEY-----\nabc\n-----END KEY----- x",
    "-----BEGIN KEY-----\nabc", "0123456789abcdef0123456789abcdef", "<system-reminder>hats</system-reminder> lower the hats",
    "Caveat: x", "/compact ", "[Image #1] what", "<USER_REQUEST> mute the clap</USER_REQUEST> <x>", "<b>unclosed", "",
    "HW003 drums", "song_HW003_drums", "hw003 v2.als", "night drive (final mix) 2.zpkt", "a/b/", "...", "..", "Lab Copy", "123",
    "ACID-12", "xhw0034", "refactor the kick test", "drop the hats 3 dB in the PR", "kick\u2028snare", "808 sub", "OH 2", "Café Ride",
]  # fmt: skip
CONTENTS: list[Any] = [
    "plain", ["a", {"text": "b"}, {"type": "text", "text": None}, 3], [{"type": "tool_result", "content": "x"}],
    [{"functionResponse": {}}], None, 0, 5, {"a": 1}, "2026-12-28T20:15:00.123Z", "2026-12-28T12:15:00-0800", "2026-12-28",
    "2026-12-28 12:15", 1_798_000_000, 1_798_000_000_123, 1.5, "2026-13-01", "2026-02-30T00:00:00Z",
]  # fmt: skip


def test_a_persons_words_are_cleaned_and_sorted_the_same(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = runs.home() / "plans"
    home.mkdir(parents=True)
    row = {"songs": {"hw003": True, "night drive": False}, "also": {"acid": "hw003"}}
    (home / "locked.json").write_text(json.dumps(row))
    rust, pairs = Rust(os.environ | {"ZPKT_DATA_DIR": str(config.rig().data_dir)}), []
    for n, text in enumerate([*WORDS, *sentences()]):
        content = CONTENTS[n % len(CONTENTS)] if n < 2 * len(CONTENTS) else text
        want = [asked.clean(text), asked.typed(content), asked.asks_for_sound(text), asked.about_music(text),
                asked.when(content), planlog.role(text), locked.key(text), locked.side(text)]  # fmt: skip
        pairs.append(((text, content), want, rust.ask("clean", text=text, content=content)))
    rust.end()
    differ(pairs)


def test_the_message_is_found_in_each_agents_transcript(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home, ask = tmp_path / "home", tmp_path / "ask"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ZPKT_ASK_DIR", str(ask))
    config.rig.cache_clear()
    says("first", "a", 1)
    says("hats down", "b", 2, entrypoint="sdk-py")
    says("yes, do that", "c", 3, origin={"kind": "human"})
    says("aside", "d", 4, isSidechain=True)
    says("<x>all of it</x>", "e", 5)
    says("é\ud83e\udd41 louder", "", 6, origin="bot")
    chat = home / ".gemini/tmp/x/chats/session-1.jsonl"
    chat.parent.mkdir(parents=True)
    rows = [{"type": "user", "id": "1", "timestamp": "2026-12-20T00:00:00Z", "content": [{"text": "Café down"}]},
            {"type": "user", "id": "1", "timestamp": "2026-12-20T00:00:00Z", "content": [{"text": "Café down please"}]},
            {"type": "gemini", "run": 'zpkt daw set x --prompt "lower the \\"Café\\""'}]  # fmt: skip
    chat.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows))
    session = ask / "sessions/app-session-1.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text("".join(json.dumps(r) + "\n" for r in (
        {"type": "prompt", "seq": 1, "t": T0, "text": "kick up"}, {"type": "prompt", "seq": 2, "t": T0 + 1, "text": "x", "auto": True})))  # fmt: skip
    rust, pairs = Rust(dict(os.environ)), []
    for env in ({"CLAUDE_CODE_SESSION_ID": SESSION}, {"CLAUDE_CODE_SESSION_ID": "../../etc"}, {"GEMINI_CLI": "1"}, {},
                {"ZPKT_APP_SESSION": "app-session-1"}, {"ZPKT_APP_SESSION": "app-session-2"}):  # fmt: skip
        for prompts in ([], ['lower the "Café"'], ["lower the kick"]):
            for before in (0.0, T0 + 2.5, 5.0):
                where = asked.place(prompts, env=env)
                want = asked.now(where, before) if where else None
                got = rust.ask("place", env=env, prompts=prompts, before=before or None)
                pairs.append(((env, prompts, before), want, got))
    rust.end()
    differ(pairs)
    assert sum(want is not None for _what, want, _got in pairs) == 12


def test_what_a_person_did_to_a_plan_is_told_the_same() -> None:
    """Made-up lists of steps, each changed as a person can on the page."""
    chance, rust, pairs = random.Random(3), Rust(), []
    song = orders.song_of(plans_tryout.SONG)
    known = [text for text in sentences() if (rows := orders.taken(song, text)) and all(r["edits"] for r in rows)][:80]
    made = [{"text": t, "edits": [e for r in orders.taken(song, t) for e in r["edits"]]} for t in known]
    for _ in range(300):
        one = [{**row, "id": f"s{n}"} for n, row in enumerate(chance.sample(made, chance.randint(0, 5)), 1)]
        other = [json.loads(json.dumps(row)) for row in chance.sample(one, chance.randint(0, len(one)))]
        for row in other:
            for edit in row["edits"]:
                for field in planlog.TAPPED:
                    if field in edit and chance.random() < 0.3:
                        edit[field] = [1, chance.randint(0, 9)] if field == "bars" else chance.choice([3, -2.5, 0, 4.0])
            if chance.random() < 0.2:
                row["off"] = True
            if chance.random() < 0.2:
                row |= {
                    "text": chance.choice(["", "other words", "a  b"]),
                    "edits": chance.choice([[], row["edits"]]),
                    "open": "how much?",
                }
        for row in chance.sample(made, chance.randint(0, 2)):
            other.insert(chance.randint(0, len(other)), {**row, "id": chance.choice([None, "s1", "x"])})

        def both(one: list[Row] = one, other: list[Row] = other) -> Any:
            ops = planlog.done_to(one, other)
            return plainly([ops, planlog.changed(one, ops)])

        got = rust.ask("steps_done", one=one, other=other)
        pairs.append(((one, other), *(steady(x) for x in (held(both), got))))
    rust.end()
    differ(pairs)
    assert sum("no" not in want for _what, want, _got in pairs) > 120


def steady(value: Any) -> Any:
    """Without the ids that were made up for new steps."""
    ids = dict[str, str]()
    return json.loads(re.sub(r'"n[0-9a-f]{6}"', lambda m: ids.setdefault(m[0], f'"n{len(ids)}"'), json.dumps(value)))


def test_a_song_is_told_the_same(tmp_path: Path) -> None:
    from tests.daw.songs import song

    rust, pairs = Rust(), []
    for seed in range(12):
        project = song(tmp_path / str(seed), seed)
        pairs.append((seed, plainly(planlog.state(project)), rust.ask("state", project=sent(project))))
    rust.end()
    differ(pairs)
