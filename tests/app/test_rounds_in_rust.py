"""Listening rounds in Rust (zpkt-daw/crates/zpkt-words, `rounds` and `flac`) beside zpkt.app.rounds: the same command lines
leave the same files and say the same, and the page plays and picks without zpkt's app. The program is built as
tests/daw/test_words_in_rust.py says. No phone is told: `security` and `curl` are two small scripts of the test's own."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.app.test_daw_examples_page import raw
from tests.daw.words_door import DOOR, Rust
from zpkt import cli
from zpkt.ableton_live import config
from zpkt.app import rounds
from zpkt.app.bus import Command

pytestmark = pytest.mark.skipif(not DOOR, reason="ZPKT_WORDS_DOOR names no program")
Row = dict[str, Any]
SPEC: Row = {"question": " Which kick? ", "bars": [1, 2], "stage": "drums", "focus": ["Kick 1"],
             "versions": {"A": {"reveal": " as it was "}, "B": {"reveal": "warped", "changed": "warp "}}}  # fmt: skip


class Two:
    """The same songs twice: what Rust writes, and what Python writes."""

    def __init__(self, folder: Path, patch: pytest.MonkeyPatch) -> None:
        self.folder, self.patch = folder, patch
        self.told = list[tuple[Any, ...]]()
        tools = folder / "tools"
        tools.mkdir()
        for name, does in (("security", "echo a-topic"), ("curl", f"cat >> {folder}/curl.txt")):
            (tools / name).write_text(f"#!/bin/sh\n{does}\n")
            (tools / name).chmod(0o755)
        patch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
        patch.setenv("ZPKT_CONFIG_DIR", str(folder / "config"))
        for who in ("rust", "python"):
            song = folder / who / "projects/HW900"
            song.mkdir(parents=True)
            (song / "project.toml").write_text(
                'title = "Invented"\nstep = "drums"\n[steps.drums]\nset = "song_HW900_drums"\n[steps.mix]\n'
            )
            (song.parent / "not a song").mkdir()

        def notify(*a: Any) -> threading.Thread:
            thread = threading.Thread(target=lambda: self.told.append(a))
            thread.start()
            return thread

        patch.setattr(rounds, "notify", notify)

    def turn(self, who: str) -> None:
        self.patch.setenv("ZPKT_SETS_DIR", str(self.folder / who / "sets"))
        self.patch.setenv("ZPKT_DATA_DIR", str(self.folder / who / "data"))
        config.rig.cache_clear()

    def both(self, *argv: str) -> tuple[int, str, str]:
        """What Rust says to a command line, which is what Python says."""
        self.turn("rust")
        done = subprocess.run([DOOR, *argv], capture_output=True, text=True, timeout=30, check=False)
        self.turn("python")
        out, err = io.StringIO(), io.StringIO()
        self.patch.setattr(sys, "argv", ["zpkt", "daw", *argv])
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), pytest.raises(SystemExit) as end:
            cli.main()
        got, want = (done.returncode, done.stdout, done.stderr), (end.value.code, out.getvalue(), err.getvalue())
        assert [self.plain(x) for x in got] == [self.plain(x) for x in want], argv
        return got

    def plain(self, text: Any) -> Any:
        """Without the folder and the times, which no two runs share."""
        for who in ("rust", "python"):
            text = text.replace(str(self.folder / who), "FOLDER") if isinstance(text, str) else text
        return re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", "THEN", text) if isinstance(text, str) else text

    def files(self, who: str) -> dict[str, Any]:
        out = dict[str, Any]()
        for file in sorted((self.folder / who).rglob("*")):
            if file.is_file():
                name = str(file.relative_to(self.folder / who))
                if file.suffix == ".flac":  # packed in another way, and the same samples
                    data, rate = sf.read(str(file), dtype="int16", always_2d=True)
                    sound = file.read_bytes()
                    if (
                        len(data) >= 4096
                    ):  # the first frame says its length and rate as libFLAC says them: Apple's decoder needs it
                        assert sound[sound.index(b"\xff\xf8", 38) + 2] == (0xCA if rate == 48_000 else 0xCB if rate == 96_000 else 0xC9)  # fmt: skip
                    out[name] = (rate, sf.info(str(file)).subtype, data.tobytes())
                else:
                    out[name] = file.read_bytes() if file.suffix == ".wav" else self.plain(file.read_text())
        return out


@pytest.fixture
def two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Two]:
    yield Two(tmp_path, monkeypatch)
    config.rig.cache_clear()


def mixes(folder: Path) -> list[str]:
    """Sounds of every kind that a round may be handed: loud, quiet, short, one side, 24 bits, another rate."""
    rng = np.random.default_rng(3)
    t = np.arange(30_000) / 44_100
    tone = np.stack([np.sin(t * 700) * 0.9, np.sin(t * 700 + 0.2) * 0.8], 1)
    made = {
        "tone": (tone, 44_100, "FLOAT"),
        "noise": (rng.uniform(-1.2, 1.2, (9_001, 2)), 48_000, "FLOAT"),
        "silence": (np.zeros((4_410, 2)), 44_100, "PCM_24"),
        "one side": (tone[:, :1] * 0.01, 44_100, "PCM_16"),
        "short": (rng.uniform(-1, 1, (3, 2)), 44_100, "DOUBLE"),
        "steps": (np.sign(np.sin(t * 90))[:, None] * np.ones(2), 96_000, "PCM_24"),
        "apart": (np.stack([tone[:, 0], -tone[:, 0]], 1), 44_100, "PCM_16"),
        "long": (np.repeat(rng.uniform(-0.3, 0.3, (6_000, 2)), 100, 0), 44_100, "FLOAT"),  # blocks past 127
    }
    for name, (data, rate, kind) in made.items():
        sf.write(str(folder / f"{name}.wav"), data, rate, subtype=kind)
    return [str(folder / f"{name}.wav") for name in made]


def test_the_same_lines_leave_the_same_rounds(two: Two, tmp_path: Path) -> None:
    spec, note = tmp_path / "spec.json", tmp_path / "note.json"

    def new(name: str, **more: Any) -> None:
        spec.write_text(json.dumps({**SPEC, "focus": [], **more}))
        two.both("round", "new", name, str(spec))

    sounds = mixes(tmp_path)
    note.write_text(json.dumps({"edits": ["Kick.volume=-6dB"], "by": "another", "ü": 1.0}))
    for name in ("song_HW900_drums", "song_of_none"):
        new(name)
        two.both("round", "read", name, "0")
        two.both("round", "ready", name, "0")  # nothing taken
        two.both("round", "take", name, "0", "A", sounds[0], "--note", str(note))
        two.both("round", "ready", name, "0")  # B is not
        two.both("round", "take", name, "0", "C", sounds[0])
        for _ in sounds:
            new(name, versions={"A": {"reveal": "x"}})
        for n, sound in enumerate(sounds, 1):
            two.both("round", "take", name, str(n), "A", sound)
            two.both("round", "take", name, str(n), "A", sound)  # again
        two.both("round", "take", name, "0", "B", sounds[1])
        two.both("round", "ready", name, "0", "--url", 'https://x.test/r?a="1"')
        two.both("round", "ready", name, "1")
        code, out, _ = two.both("round", "read", name, "0")
        assert code == 0 and json.loads(out)["state"] == "ready"
    got, want = two.files("rust"), two.files("python")
    assert list(got) == list(want) and len(got) > 60
    assert [name for name in got if got[name] != want[name]] == []
    text = (tmp_path / "curl.txt").read_text()
    said = re.findall(r'^(?:data-binary|header) = "(.*)"$', text, re.M)
    assert [line for line in said if line.startswith("Title: ")] == [f"Title: {told[0]}" for told in two.told]
    assert [line for line in said if "Which kick?" in line] == [told[1].replace("\n", "\\n") for told in two.told]
    assert [line for line in said if line.startswith("Click")] == ['Click: https://x.test/r?a=\\"1\\"'] * 2
    assert text.count('url = "https://ntfy.sh/a-topic"') == len(two.told) == 4


def test_what_cannot_be_is_refused_in_the_same_words(two: Two, tmp_path: Path) -> None:
    spec = tmp_path / "spec.json"
    wrong: list[Row] = [
        {"question": " "}, {"question": 3}, {"bars": [0, 2]}, {"bars": [2, 1]}, {"bars": [1, 513]}, {"bars": [1.0, 2]},
        {"bars": [True, 2]}, {"bars": "12"}, {"versions": {}}, {"versions": ["A"]}, {"versions": {"A": {}}},
        {"versions": {"B": {"reveal": "x"}, "A": {"reveal": "y"}}}, {"versions": {"A": {"reveal": " "}}},
        {"versions": {k: {"reveal": k} for k in "ABCDEFGHIJ"}}, {"focus": ["../x"]}, {"focus": "Kick"}, {"focus": [1]},
        {"stage": None, "focus": None}, {"stage": 3}, {"versions": {"A": {"reveal": "x", "changed": 7}}},
    ]  # fmt: skip
    for more in wrong:
        spec.write_text(json.dumps({**SPEC, **more}))
        two.both("round", "new", "song_a", str(spec))
    spec.write_text(json.dumps(SPEC))
    two.both("round", "new", "song_b", str(spec))
    sf.write(str(tmp_path / "mix.wav"), np.zeros((10, 2)), 44_100)
    two.both("round", "take", "song_b", "0", "A", str(tmp_path / "mix.wav"))  # a focus track is missing
    two.both("round", "read", "song_b", "7")
    for who in ("rust", "python"):
        two.turn(who)
        picked = rounds.folder("song_b", 0) / "verdict.json"
        picked.write_text(json.dumps({"pick": "B", "why": "more air", "at": "2026-12-28T10:00:00", "who": "you"}))
    two.both("round", "read", "song_b", "0", "--wait")
    two.both("round", "take", "song_b", "0", "A", str(tmp_path / "mix.wav"))
    assert two.files("rust") == two.files("python")
    for argv in (["read", "song_b"], ["read", "song_b", "x"], ["new", "song_b", "/none.json"], ["take", "song_b", "0"]):
        two.turn("rust")
        done = subprocess.run([DOOR, "round", *argv], capture_output=True, text=True, timeout=30, check=False)
        assert done.returncode == 1 and done.stdout == "" and re.fullmatch(r"zpkt daw round: .+\n", done.stderr)


def test_the_page_plays_and_picks_without_the_app(two: Two, tmp_path: Path) -> None:
    sound = mixes(tmp_path)[0]
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({**SPEC, "focus": []}))
    for name in ("song_a", "song_HW900_drums"):  # the page shows the second, which changed last
        two.both("round", "new", name, str(spec))
        for key in "AB":
            two.both("round", "take", name, "0", key, sound)
        two.both("round", "ready", name, "0")
    two.turn("rust")
    server = Rust(dict(os.environ))
    page = SimpleNamespace(url=f"http://127.0.0.1:{server.ask('serve', port=0)}")
    code, body, headers = raw(page, "GET", "/rounds/", {})
    assert code == 200 and b"set=${encodeURIComponent(r.set)}" in body
    own = {"Cookie": headers["Set-Cookie"].split(";")[0], "Origin": page.url}

    def ask(kind: str, code: int = 200, head: dict[str, str] = own, **args: Any) -> Row:
        got = raw(page, "POST", "/api/command", head, {"kind": kind, "args": args})
        assert got[0] == code, got
        return json.loads(got[1])

    desk: Any = SimpleNamespace(settings=SimpleNamespace(set_name="song_HW900_drums"))

    def same(got: Row, how: Any, **args: Any) -> None:
        two.turn("python")
        want = how(desk, Command(kind="x", args=args, who="you"))[1]
        assert json.loads(two.plain(json.dumps(got))) == json.loads(two.plain(json.dumps(want)))
        two.turn("rust")

    shown = ask("round.read")
    same(shown, rounds.read)
    assert "reveal" not in json.dumps(shown["round"]["versions"])
    for name, kind in (("mix.wav", "audio/wav"), ("mix.flac", "audio/flac")):
        code, body, headers = raw(page, "GET", f"/rounds/audio/000/A/{name}?set=song_HW900_drums", own)
        assert (code, headers["Content-Type"]) == (200, kind)
        assert body == (tmp_path / "rust/projects/HW900/steps/drums/rounds/000/A" / name).read_bytes()
    for name in ("000/A/take.json", "000/A/../A/mix.wav", "0/A/mix.wav", "000/J/mix.wav", "000/A/mix.wav?set=none"):
        assert raw(page, "GET", f"/rounds/audio/{name}", own)[0] == 404, name

    pick = {"n": 0, "set": "song_HW900_drums", "pick": "B", "why": " more air ", "stats": {"switches": 3}}
    for args in ({"n": 5}, {"n": "0"}, {"pick": "C"}, {"why": "x" * 2001}, {"why": 3}, {"stats": [1]}):
        ask("round.verdict", 400, **{**pick, **args})
    ask("round.take", 400, n=0, key="A")
    assert ask("round.verdict", 401, {}, **pick)["error"]  # only the page itself picks
    ask("round.verdict", 403, {**own, "Origin": "https://evil.example"}, **pick)
    same(ask("round.verdict", **pick), rounds.verdict, **pick)
    same(ask("round.read"), rounds.read)
    ask("round.verdict", 400, **pick)  # once
    assert ask("round.read", set="song_a")["round"]["state"] == "ready"  # the other set's round is as it was
    server.end()
    assert two.files("rust") == two.files("python")
