"""The chat page and the homepage as the zpkt program serves them (zpkt-daw/crates/zpkt-chat). The tests of Python's own chat
page run on the Rust server, on a phone too. No Python runs beside it: `ZPKT_PYTHON=off`. The model is invented."""

from __future__ import annotations

import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.app import test_chat_page as of_python
from tests.app.test_daw_examples_page import PHONES, raw
from tests.daw.chat_ported import newer
from tests.daw.chat_song import KEY, OpenRouter, a_song
from zpkt.ableton_live import config
from zpkt.daw import runs

REPO = Path(__file__).parents[2]
PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")
of_the_port = pytest.mark.skipif(bool(newer()), reason=f"changed in Python since the port: {', '.join(newer())}")


class Pages:
    """`zpkt pages`. No Python may start, unless `env` says so."""

    def __init__(self, env: dict[str, str], *ports: str, program: str = PROGRAM) -> None:
        env = {"ZPKT_PYTHON": "off", "ZPKT_DAW_RUST": "on", **env}
        self.runs = subprocess.Popen(
            [program, "pages", "0", *ports], stdout=subprocess.PIPE, text=True, env={**os.environ, **env}
        )
        assert self.runs.stdout
        self.url = self.runs.stdout.readline().split()[-1].rstrip("/")

    def end(self) -> None:
        assert self.runs.stdout
        self.runs.terminate()
        self.runs.wait(timeout=30)
        self.runs.stdout.close()


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for name, value in {"CONFIG_DIR": tmp_path / "config", "RIG_CONFIG": tmp_path / "rig.toml", "DAW_KEEP": "off",
                        "DAW_CHAT_KEY": tmp_path / "key.txt", "DAW_CHAT": "true",
                        "PAGE_SECRET_FILE": tmp_path / "page-secret"}.items():  # fmt: skip
        monkeypatch.setenv(f"ZPKT_{name}", str(value))
    (tmp_path / "key.txt").write_text(KEY)
    config.rig.cache_clear()
    a_song(tmp_path)
    model = OpenRouter(of_python.answer)
    pages = Pages({"ZPKT_CHAT_STAND_IN": str(model.server.server_address[1])})
    find = SimpleNamespace(find=lambda _mark: tmp_path)
    app = SimpleNamespace(url=pages.url, page=SimpleNamespace(sounds=find), model=model)
    save = lambda song, name: of_python.ask(app, "/save", {"song": song, "name": name})  # noqa: E731
    app.page.talk = lambda song: SimpleNamespace(save=lambda name: save(song, name))
    yield app
    pages.end()
    model.close()
    config.rig.cache_clear()


@of_the_port
def test_nobody_but_the_page_can_send_a_message(app: Any) -> None:
    of_python.test_nobody_but_the_page_can_send_a_message(app)


@of_the_port
def test_an_edit_that_nobody_hears_says_so(app: Any) -> None:
    of_python.test_an_edit_that_nobody_hears_says_so(app)


@of_the_port
def test_a_message_is_heard_before_and_after_and_either_one_is_kept(app: Any) -> None:
    of_python.test_a_message_is_heard_before_and_after_and_either_one_is_kept(app)
    assert set(app.model.keys) == {f"Bearer {KEY}"}


@of_the_port
def test_a_vague_one_has_versions_and_the_pick_is_noted_on_this_machine_only(app: Any) -> None:
    of_python.test_a_vague_one_has_versions_and_the_pick_is_noted_on_this_machine_only(app)


@of_the_port
def test_a_version_is_saved_and_opened_and_nothing_is_lost(app: Any) -> None:
    of_python.test_a_version_is_saved_and_opened_and_nothing_is_lost(app)


@of_the_port
def test_what_changes_nothing_says_why(app: Any) -> None:
    of_python.test_what_changes_nothing_says_why(app)


@of_the_port
@pytest.mark.browser
@pytest.mark.parametrize("viewport", PHONES, ids=lambda v: str(v["width"]))
def test_an_edit_is_made_heard_and_taken_back_on_a_phone(app: Any, browser: Any, viewport: Any) -> None:
    of_python.test_an_edit_is_made_heard_and_taken_back_on_a_phone(app, browser, viewport)


@of_the_port
@pytest.mark.browser
def test_a_version_is_saved_and_opened_on_a_phone(app: Any, browser: Any) -> None:
    of_python.test_a_version_is_saved_and_opened_on_a_phone(app, browser)


@of_the_port
@pytest.mark.browser
def test_every_edit_can_be_undone_with_a_tap(app: Any, browser: Any) -> None:
    of_python.test_every_edit_can_be_undone_with_a_tap(app, browser)


@of_the_port
def test_versions_that_come_while_the_first_one_loads_can_be_heard_too(app: Any, browser: Any) -> None:
    of_python.test_versions_that_come_while_the_first_one_loads_can_be_heard_too(app, browser)


@of_the_port
def test_the_bars_that_have_sound_are_measured(app: Any) -> None:
    of_python.test_the_bars_that_have_sound_are_measured(app)


@of_the_port
@pytest.mark.browser
def test_a_silent_part_says_so_and_a_tap_goes_to_the_next_sound(app: Any, browser: Any) -> None:
    of_python.test_a_silent_part_says_so_and_a_tap_goes_to_the_next_sound(app, browser)


@of_the_port
@pytest.mark.browser
def test_the_page_notices_that_the_phone_paused_the_sound(app: Any, browser: Any) -> None:
    of_python.test_the_page_notices_that_the_phone_paused_the_sound(app, browser)


@of_the_port
def test_a_tap_on_play_makes_a_new_connection_to_the_speaker(app: Any, browser: Any) -> None:
    of_python.test_a_tap_on_play_makes_a_new_connection_to_the_speaker(app, browser)


ON_THE_PAGE = [
    "test_bars_that_you_ask_for_play_in_the_open_card",
    "test_each_meaning_of_a_message_has_its_name_before_the_pick",
    "test_each_track_alone_has_a_key",
    "test_tracks_alone_go_one_after_another",
    "test_the_song_is_a_tab_beside_the_chat",
    "test_the_song_tab_follows_an_edit_its_undo_and_a_version",
    "test_the_music_goes_on_when_you_come_back_from_another_app",
    "test_a_clock_that_stands_still_is_no_sound",
    "test_a_sound_that_the_phone_cut_is_asked_for_again",
]


@of_the_port
@pytest.mark.browser
@pytest.mark.parametrize("name", ON_THE_PAGE)
def test_the_page_does_the_same(app: Any, browser: Any, name: str) -> None:
    getattr(of_python, name)(app, browser)


@of_the_port
@pytest.mark.browser
def test_a_song_of_many_tracks_can_be_read_on_a_phone(app: Any, browser: Any) -> None:
    of_python.test_a_song_of_many_tracks_can_be_read_on_a_phone(app, browser, 56)


@of_the_port
def test_the_answer_plays_what_you_listen_to(app: Any) -> None:
    of_python.test_the_answer_plays_what_you_listen_to(app)


@of_the_port
def test_the_sounds_of_tracks_alone_are_the_pages(app: Any) -> None:
    of_python.test_the_sounds_of_tracks_alone_are_the_pages(app)


@of_the_port
def test_the_whole_song_is_told_and_only_when_it_changed(app: Any) -> None:
    of_python.test_the_whole_song_is_told_and_only_when_it_changed(app)


# ---- what is no port: these hold whatever Python's chat has meanwhile ------------------------------------------------------


def test_a_message_becomes_an_edit_with_no_python(app: Any) -> None:
    of_python.ask(app, "/open", {"song": of_python.SONG})
    job = of_python.ask(app, "/say", {"song": of_python.SONG, "text": "hats 6 dB down in bars 17 to 20"})["job"]
    take = of_python.follow(app, job)[-1]["take"]
    assert take["failed"] == take["no_sound"] == take["silent"] == "" and take["used"] == "after"
    assert set(take["sounds"]) == set(take["whole"]) == {"before", "after"}
    assert [line.split(".")[0] for line in runs.find(of_python.SONG).data["edits"]] == ["Hats"]


def test_a_question_about_the_sound_is_answered_here(app: Any) -> None:
    """With no Python and no model: nothing leaves the machine."""
    of_python.ask(app, "/open", {"song": of_python.SONG})
    job = of_python.ask(app, "/say", {"song": of_python.SONG, "text": "how loud is the pad in bars 3 to 6?"})["job"]
    take = of_python.follow(app, job)[-1]["take"]
    assert "LUFS in bars 3 to 6" in take["said"] and not take["failed"] and not take["by"] and not app.model.asked


REPORT = """<h2>In &amp; out</h2><table><tr><th>Project</th><th class=x>DAW</th><th>BPM</th><th>Last saved</th><th>Maturity</th>
<th>Fit</th><th>What is in it</th><th>Notes</th></tr>
<tr><td><b>One &lt;3</b></td><td>Live</td><td>128</td><td>2026-12-01</td><td>about 40%</td><td>good</td><td>drums &middot; bass</td><td></td></tr>
<tr><td>It's "two"</td><td></td><td></td><td></td><td>100%</td><td></td><td></td><td>done</td></tr>
<tr><td>Three</td><td>Live</td><td>140</td><td></td><td>?</td><td></td><td></td><td></td></tr></table>
<h2>Other</h2><table><tr><th>Name</th></tr><tr><td>no project</td></tr></table>"""


@pytest.fixture
def studio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Python's homepage, and a home folder with a report and two of its pages."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for file, text in {"music-inventory/report.html": REPORT, "music-inventory/server.py": "", "hw003/server.py": ""}.items():  # fmt: skip
        (tmp_path / file).parent.mkdir(exist_ok=True)
        (tmp_path / file).write_text(text)
    spec = importlib.util.spec_from_file_location("studio_in_rust", REPO / "contrib/studio/studio.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "studio_in_rust", module)
    spec.loader.exec_module(module)
    monkeypatch.setenv("ZPKT_STUDIO", str(REPO / "contrib/studio/studio.py"))
    monkeypatch.setenv("ZPKT_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ZPKT_PAGE_SECRET_FILE", str(tmp_path / "page-secret"))
    return module


@pytest.mark.parametrize("on", ["true", "false"])
def test_the_homepage_is_the_same(studio: Any, monkeypatch: pytest.MonkeyPatch, on: str) -> None:
    pages = Pages({"ZPKT_DAW_CHAT": on})
    code, body, headers = raw(pages, "GET", "/", {})
    pages.end()
    there = [site for site in studio.SITES if site.file.is_file()]
    want = studio.Home(there, studio.INVENTORY / "report.html", chat=lambda: on == "true").page()
    assert code == 200 and body.decode() == want and "One &lt;3" in want and len(there) >= 2
    assert ("/daw/chat" in want) is (on == "true") and headers["Content-Type"] == "text/html; charset=utf-8"


def test_without_a_studio_the_first_page_is_the_chat(tmp_path: Path) -> None:
    env = {"ZPKT_STUDIO": str(tmp_path / "none.py"), "ZPKT_PAGE_SECRET_FILE": str(tmp_path / "s")}
    for on, there in (("true", b"<title>Chat</title>"), ("false", b"Python")):
        pages = Pages({**env, "ZPKT_DAW_CHAT": on}, "8")
        code, body, _headers = raw(pages, "GET", "/", {"Accept": "text/html"})
        pages.end()
        assert there in body and code == (200 if on == "true" else 502)


def free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return int(one.getsockname()[1])


def test_the_app_starts_when_a_person_opens_one_of_its_pages_and_ends_by_itself(tmp_path: Path) -> None:
    """The program is beside a Python here, as in the environment of a checkout."""
    port, bin_ = free_port(), tmp_path / "bin"
    bin_.mkdir()
    shutil.copy(PROGRAM, bin_ / "zpkt")
    (bin_ / "python").write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    (bin_ / "python").chmod(0o755)
    env = {"ZPKT_PYTHON": "on", "ZPKT_APP_LIVE": "false", "ZPKT_DAW_CHAT": "true", "ZPKT_APP_IDLE_S": "1.5", "ZPKT_CONFIG_DIR": str(tmp_path / "config"),
           "ZPKT_PAGE_SECRET_FILE": str(tmp_path / "page-secret"), "ZPKT_DATA_DIR": str(tmp_path / "data"),
           "ZPKT_SETS_DIR": str(tmp_path / "sets")}  # fmt: skip

    def runs_there() -> bool:
        with socket.socket() as one:
            return one.connect_ex(("127.0.0.1", port)) == 0

    def until(there: bool) -> None:
        end = time.monotonic() + 15
        while runs_there() is not there and time.monotonic() < end:
            time.sleep(0.05)
        assert runs_there() is there

    pages = Pages(env, str(port), program=str(bin_ / "zpkt"))
    try:
        for path in ("/", "/daw/chat", "/daw/examples", "/rounds/"):
            assert raw(pages, "GET", path, {"Accept": "text/html"})[0] == 200
        # A page that was left open asks for news. That starts nothing.
        assert raw(pages, "GET", "/app/state.json", {})[0] == 502 and not runs_there()
        code, body, _headers = raw(pages, "GET", "/app/", {"Accept": "text/html,*/*"})
        assert code == 200 and b"<html" in body and runs_there()
        until(False)  # nobody asked for a while
        assert raw(pages, "GET", "/app/", {"Accept": "text/html"})[0] == 200 and runs_there()
    finally:
        pages.end()
    until(False)  # it ends with the pages
