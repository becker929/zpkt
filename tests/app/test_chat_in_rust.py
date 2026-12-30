"""The chat page and the homepage as the zpkt program serves them (zpkt-daw/crates/zpkt-chat). The tests of Python's own chat
page run on the Rust server, on a phone too. No Python runs beside it: `ZPKT_PYTHON=off`. The model is invented."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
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
from tests.daw.chat_song import KEY, OpenRouter, Says, a_song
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
    with served(tmp_path, monkeypatch, of_python.answer) as one:
        yield one


@contextlib.contextmanager
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, says: Says, **more: str) -> Iterator[Any]:
    """The page, and a model that says this. `more`: of the environment."""
    for name, value in {"CONFIG_DIR": tmp_path / "config", "RIG_CONFIG": tmp_path / "rig.toml", "DAW_KEEP": "off",
                        "DAW_CHAT_KEY": tmp_path / "key.txt", "DAW_CHAT": "true",
                        "PAGE_SECRET_FILE": tmp_path / "page-secret"}.items():  # fmt: skip
        monkeypatch.setenv(f"ZPKT_{name}", str(value))
    (tmp_path / "key.txt").write_text(KEY)
    config.rig.cache_clear()
    a_song(tmp_path)
    model = OpenRouter(says)
    pages = Pages({"ZPKT_CHAT_STAND_IN": str(model.server.server_address[1]), **more})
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


NAMES = ["Tighter low end", "tighter low end.", "A kick with far more weight and less boom in every bar", "", "🥁 Boom"]


def named(body: dict[str, Any]) -> str:
    """Each version with a name, some of them odd ones."""
    text = body["messages"][-1]["content"]
    if "ways" not in text:
        rows = [{"do": "name", "says": "Softer hats"}, {"do": "level", "track": "Hats", "by": -6, "bars": [17, 20]}]
        return "\n".join(json.dumps(row) for row in rows)
    way = re.search(r"make only option (\d+) of", text)
    n = int(way[1]) if way else 0
    name = [{"do": "name", "says": NAMES[n % len(NAMES)]}] if NAMES[n % len(NAMES)] else []
    return "\n".join(json.dumps(row) for row in [*name, {"do": "level", "track": "Kick", "by": -n / 2}])


def said(app: Any, text: str) -> dict[str, Any]:
    job = of_python.ask(app, "/say", {"song": of_python.SONG, "text": text})["job"]
    take: dict[str, Any] = of_python.follow(app, job)[-1]["take"]
    return take


def test_versions_have_the_names_that_the_model_gives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with served(tmp_path, monkeypatch, named) as app:
        of_python.ask(app, "/open", {"song": of_python.SONG})
        take = said(app, "hats 6 dB down in bars 17 to 20")
        assert [key["name"] for key in take["keys"]] == ["Before", "Softer hats"] and not take["left_out"]
        assert "Give what you make a name" in app.model.asked[0]["messages"][0]["content"][0]["text"]

        take = said(app, "twelve ways to change the kick in bars 1 to 8")
        names = [key["name"] for key in take["keys"]]
        assert [key["key"] for key in take["keys"]] == ["now", *"ABCDEFGHIJKL"] and len(set(names)) == 13
        assert {"Tighter low end", "Tighter low end 2", "🥁 Boom"} <= set(names) and max(map(len, names)) <= 28
        assert any(name.startswith("Kick") for name in names)  # zpkt names what the model didn't
        kept = of_python.ask(app, "/keep", {"song": of_python.SONG, "id": take["id"], "name": "L", "heard": []})
        kept = of_python.follow(app, kept["job"])[-1]["take"]
        assert kept["used"] == "L" and [key["name"] for key in kept["keys"]] == names
        assert [key["name"] for key in of_python.ask(app, "/open", {"song": of_python.SONG})["takes"][-1]["keys"]] == names  # fmt: skip

        said(app, "like tighter low end, but less")
        told = str(app.model.asked[-1]["messages"])
        assert 'Version A, \\"' in told or 'Version A, "' in told  # the model knows which one that is


@pytest.mark.browser
@pytest.mark.parametrize("viewport", PHONES, ids=lambda v: str(v["width"]))
def test_many_versions_with_long_names_can_be_read_on_a_phone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, browser: Any, viewport: Any
) -> None:
    with served(tmp_path, monkeypatch, named) as app:
        pg = browser.new_context(viewport=viewport).new_page()
        pg.goto(app.url + of_python.PAGE)
        pg.locator(".play:enabled").wait_for()
        box = pg.get_by_label("What should change?")
        box.fill("twelve ways to change the kick in bars 1 to 8")
        box.press("Enter")
        pg.locator(".list .key[data-key=L]:enabled").wait_for(timeout=60_000)
        rows = pg.locator(".list .key")
        assert rows.count() == 13 and pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
        cut = "all => all.filter(b => b.offsetHeight < 44 || b.firstChild.scrollWidth > b.firstChild.clientWidth).map(b => b.textContent)"  # fmt: skip
        assert rows.evaluate_all(cut) == []  # each name is there to its last letter
        seen = "key => { const r = document.querySelector(`.list [data-key=${key}]`).getBoundingClientRect(), l = document.querySelector('.list').getBoundingClientRect(); return r.top >= l.top - 1 && r.bottom <= l.bottom + 1; }"  # fmt: skip
        assert pg.evaluate(seen, "now") and not pg.evaluate(seen, "L")
        for _ in range(12):  # the arrows go through all of them, and the list goes along
            pg.keyboard.press("ArrowRight")
        pg.wait_for_function("Player.on === 'now'")
        pg.keyboard.press("ArrowLeft")
        pg.wait_for_function("Player.on === 'L'")
        assert pg.evaluate(seen, "L") and pg.evaluate(seen, "now")  # the song as it was stays in sight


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


@of_the_port
def test_the_script_for_the_mac_tells_whether_python_starts(app: Any, tmp_path: Path) -> None:
    """scripts/chat_without_python.sh. The tests beside this one start Python too, so only a Python that it has to find counts."""
    env = {**os.environ, "ZPKT": PROGRAM, "ZPKT_PYTHON": "off", "ZPKT_DAW_RUST": "on", "ZPKT_CHAT_STAND_IN": str(app.model.server.server_address[1])}  # fmt: skip
    ask = ["bash", str(REPO / "scripts/chat_without_python.sh"), "Secret name", app.url]
    apple = tmp_path / "bin" / "afconvert"  # it answers with some sound
    apple.parent.mkdir()
    apple.write_text('#!/bin/sh\n[ "$(head -c 4 "$5")" = fLaC ] && head -c 40000 /dev/urandom >"$6"\n')
    apple.chmod(0o755)
    env["PATH"] = f"{apple.parent}:{env['PATH']}"
    good = subprocess.run(ask, env=env, capture_output=True, text=True, timeout=90).stdout
    checks = [line for line in good.splitlines() if line.startswith(("PASS", "FAIL"))]
    assert len(checks) == 10 and all(line.startswith("PASS") for line in checks[:-1]), good
    assert "4 tracks are heard in the song" in good and "not made yet" in good
    assert "PASS  Apple's decoder reads sound from it, 40000 bytes" in good
    apple.write_text('#!/bin/sh\nhead -c 40000 /dev/zero >"$6"\n')  # what it did with every sound on December 29, 2026
    wrapped = tmp_path / "wrapped"  # a zpkt that asks Python first
    wrapped.write_text(
        f'#!/bin/sh\n{sys.executable} -c "import time; time.sleep(1)" zpkt-tests-own\nexec {PROGRAM} "$@"\n'
    )
    wrapped.chmod(0o755)
    bad = subprocess.run([*ask, "hats 6 dB down"], env={**env, "ZPKT": str(wrapped)}, capture_output=True, text=True, timeout=90)  # fmt: skip
    assert bad.returncode == 1 and "FAIL  no Python of zpkt started" in bad.stdout, bad.stdout
    assert "FAIL  Apple's decoder reads sound from it" in bad.stdout, bad.stdout
    assert "zpkt-tests-own" in bad.stdout.partition("started meanwhile:")[2]
    assert 'PASS  the model answers "Kick 1 dB down"' in good, good  # the first one that is heard
    lost = subprocess.run([*ask[:2], "No such song", app.url], env=env, capture_output=True, text=True, timeout=90)
    assert lost.returncode == 1 and "FAIL  the song's track view answers" in lost.stdout, lost.stdout
