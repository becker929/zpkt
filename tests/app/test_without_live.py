"""The app that runs without Ableton Live (`zpkt app --without-live`): it never asks for Live, says so to every command
that needs it, and gives the assistant the tools of the DAW of our own."""

from __future__ import annotations

import dataclasses
import json
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import zpkt.app
from tests import live_watch
from tests.app.conftest import free_port, make_settings
from tests.daw.test_liveset import a_set
from zpkt.ableton_live import config
from zpkt.app import adapters, songbuild
from zpkt.app import desk as desk_module
from zpkt.app.adapters.agents import AgentsAdapter
from zpkt.app.ask import tools
from zpkt.app.bus import Command
from zpkt.app.connections import WITHOUT_LIVE
from zpkt.daw import importer, plan, runs, workers


@pytest.fixture
def alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The app as `zpkt app --without-live` makes it, on real connections, with every way to Live watched."""
    monkeypatch.setattr(workers, "hired", None)
    port = free_port()
    reached = live_watch.watch(monkeypatch, allowed={port})
    desk = desk_module.Desk(dataclasses.replace(make_settings(tmp_path), live=False, http_port=port))
    context = adapters.AppContext(desk.bus, desk, desk.settings)
    ask = AgentsAdapter(context, data_dir=tmp_path / "ask", providers={}, home=tmp_path)
    made = [*adapters.create(["web", "studio", "daw"], context), ask]
    for one in made:
        one.start()
    yield SimpleNamespace(desk=desk, ask=ask, reached=reached, url=f"http://127.0.0.1:{port}")
    for one in made:
        one.stop()
    plan.use_trust(None)


def get(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=20) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_nothing_asks_for_live(alone: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desk_module, "SUPERVISE_S", 0.01)
    kinds = alone.desk.bus.kinds()
    for kind in kinds:
        spec = alone.desk.bus.table[kind]
        who = (spec.callers or ("you",))[0]
        code, reply = alone.desk.bus.submit(Command(kind, who, {}, approval="user"))
        if spec.touches_live:
            assert code == 409 and WITHOUT_LIVE in reply["error"], kind
    assert len(kinds) > 100
    for path in ("/app/", "/desk/", "/daw/", "/line/", "/rounds/", "/app/ask/", "/api/state", "/api/arrangement"):
        get(alone.url + path)
    time.sleep(0.1)  # what a supervisor would have used to look at Live
    assert alone.reached == []
    assert json.loads(get(alone.url + "/api/state")[1])["live"] == WITHOUT_LIVE  # what the pages show


def test_the_assistant_renders_and_edits_without_live(alone: Any, tmp_path: Path) -> None:
    source, _wav = a_set(tmp_path)
    runs.register(importer.from_als(source, tmp_path / "proj"))
    gate = alone.ask.ask.gate

    def call(tool: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return gate.call("s1", gate.token("s1"), tool, args)

    assert [t.name for t in gate.tools()] == list(tools.WITHOUT_LIVE)
    assert not any(alone.desk.bus.table[t.kind].touches_live for t in gate.tools())
    assert call("daw_edit", {"project": "song", "lines": ["au.volume=-6dB"]})[0] == 200
    code, reply = call("daw_render", {"project": "song", "what": "au", "bars": [1, 1]})
    assert code == 200 and Path(reply["files"][0]["file"]).is_file()
    assert call("measure_audio", {"file": reply["files"][0]["file"]})[0] in (200, 403)  # 403: outside the home folder
    code, reply = call("daw_render", {"project": "song"})
    assert code == 409 and "mi" in reply["missing"]
    for tool in ("bounce_audio", "change_live", "propose_live", "ability_any"):
        code, reply = call(tool, {})
        assert code == 404 and "daw_render" in reply["error"], tool
    assert "song" in alone.ask.song_now() and "without Ableton Live" in alone.ask.song_now()
    assert alone.reached == []


def test_the_guide_names_only_tools_that_are_there(alone: Any) -> None:
    guide = alone.ask.ask.guide
    named = {t.name for t in tools.TOOLS if f"`{t.name}`" in guide}
    assert {"daw_render", "daw_edit", "measure_audio"} <= named <= set(tools.WITHOUT_LIVE)


def test_the_setting_and_the_flag_both_switch_live_off(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[tuple[list[str], bool]] = []

    def create(names: list[str], context: adapters.AppContext) -> list[Any]:
        made.append((names, context.settings.live))
        raise adapters.AdapterError("far enough")

    monkeypatch.setattr(adapters, "create", create)
    for value, flags in (("", []), ("", ["--without-live"]), ("false", [])):
        monkeypatch.setenv("ZPKT_APP_LIVE", value)
        config.rig.cache_clear()
        with pytest.raises(SystemExit):
            zpkt.app.main([*flags, "--port", str(free_port())])
    assert made == [
        (["web", "api", "agents", "listen", "studio", "daw"], True),
        (["web", "api", "agents", "studio", "daw"], False),
        (["web", "api", "agents", "studio", "daw"], False),
    ]


def test_app_live_is_true_or_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "rig.toml"
    file.write_text("app_live = false\n")
    assert config.load({}, file).app_live is False
    assert config.load({"ZPKT_APP_LIVE": "1"}, file).app_live is True
    with pytest.raises(ValueError, match="app_live is true or false"):
        config.load({"ZPKT_APP_LIVE": "maybe"}, file)


def test_a_song_build_says_how_to_go_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZPKT_APP_LIVE", "0")
    config.rig.cache_clear()
    spec = tmp_path / "spec.json"
    spec.write_text("{}")
    with pytest.raises(songbuild.BuildFailed, match="--motl"):
        songbuild.run(spec, tmp_path / "out")
