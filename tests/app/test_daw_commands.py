"""The DAW of our own as two agent tools: a render with the renderer and an edit of a project, neither through Live."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.app.test_ask_tools import call
from tests.daw.test_liveset import a_set
from zpkt.app import daw_commands, daw_program
from zpkt.app.bus import Command
from zpkt.audio import audiolog
from zpkt.daw import importer, plan, runs, say, workers
from zpkt.daw.model import Project


@pytest.fixture()
def song(asked, tmp_path: Path) -> Project:
    source, _wav = a_set(tmp_path)
    project = importer.from_als(source, tmp_path / "proj")
    runs.register(project)
    yield project
    plan.use_trust(None)


@pytest.fixture(autouse=True)
def nobody_hired(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app keeps its plug-ins open from its first render on: not for the tests after these."""
    monkeypatch.setattr(workers, "hired", None)


PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
RUST = pytest.param("rust", marks=pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program"))


@pytest.fixture(params=["python", RUST])
def renderer(request: pytest.FixtureRequest, asked: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Who renders for the app: itself, or the `zpkt` program with the plug-ins that it keeps open."""
    monkeypatch.setenv("ZPKT_DAW_RUST", "on" if request.param == "rust" else "off")
    if request.param == "rust":
        monkeypatch.setenv("ZPKT_PROGRAM", PROGRAM)
        monkeypatch.setenv("ZPKT_PYTHON", "off")
        monkeypatch.setenv("ZPKT_DAW_KEEP", "on")
    yield request.param
    if request.param == "rust":
        subprocess.run([PROGRAM, "daw", "keep", "--stop"], check=True, capture_output=True)


def test_the_command_that_python_installs_is_not_the_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "zpkt"
    monkeypatch.setenv("ZPKT_PROGRAM", str(file))
    monkeypatch.delenv("ZPKT_DAW_RUST", raising=False)
    assert daw_program.program() is None
    file.write_text('#!/bin/sh\nexec /there/zpkt "$@"\n')
    assert daw_program.program() == file
    monkeypatch.setenv("ZPKT_DAW_RUST", "off")
    assert daw_program.program() is None
    monkeypatch.delenv("ZPKT_DAW_RUST")
    file.write_text("#!/there/bin/python\nimport sys\nfrom zpkt.start import main\n")
    assert daw_program.program() is None


def level(file: str) -> float:
    return float(np.abs(sf.read(file)[0]).max())


def test_an_agent_renders_in_the_engine_and_the_measurement_is_in_the_audio_log(
    asked, song: Project, renderer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    said_before = len(asked.rig.live.calls)
    told = list[dict[str, Any]]()
    monkeypatch.setattr(asked.ask.gate, "tell", lambda _session, event: told.append(event))
    code, reply = call(asked, "daw_render", {"project": "song", "what": "au", "bars": [1, 1]})
    assert code == 200 and reply["ok"] and "Live was not used" in reply["by"]
    (made,) = reply["files"]
    assert made["what"] == "au" and made["bars"] == [1.0, 1.0] and Path(made["file"]).is_file()
    assert "lufs" in made and "peak_db" in made  # the short sheet, as a bounce's
    log = audiolog.AudioLog(runs.config.rig().data_dir / audiolog.FILE)
    assert [what for what, *_rest in log.whats("song")] == ["au"]  # the measurement is in the audio log
    # edits given to a render are tried and not kept
    loud = level(made["file"])
    code, quiet = call(
        asked, "daw_render", {"project": "song", "what": "au", "bars": [1, 1], "edits": ["au.volume=-6dB"]}
    )
    assert code == 200 and quiet["kept"] is False
    assert level(quiet["files"][0]["file"]) == pytest.approx(loud * 10 ** (-6 / 20), rel=1e-3)
    # the chat got a player with the edited bars before the render was done: a file of its own, and the edited sound
    (heard,) = told
    assert heard["type"] == "heard" and heard["name"] == "The edited place: au, bars 1 to 1"
    assert "_first_" in heard["file"] and level(heard["file"]) == pytest.approx(
        level(quiet["files"][0]["file"]), rel=0.05
    )
    assert Project.load(song.dir).data.get("edits", []) == []
    # a track only Live can play is named, and nothing is sent to Live
    code, no = call(asked, "daw_render", {"project": "song", "what": "mix"})
    assert code == 409 and "mi" in no["missing"] and "bounce_audio" not in no["error"]
    code, no = call(asked, "daw_render", {"project": "song", "what": "nope"})
    assert code == 422
    code, no = call(asked, "daw_render", {"what": "au"})  # the desk's set has no project
    assert code == 400 and "name the 'project'" in no["error"]
    assert len(asked.rig.live.calls) == said_before  # nothing was said to Live in all of this


def test_an_edit_is_heard_before_a_render_is_asked_for(
    asked, song: Project, renderer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = list[dict[str, Any]]()
    monkeypatch.setattr(asked.ask.gate, "tell", lambda _session, event: told.append(event))
    monkeypatch.setattr(daw_commands, "stood_in", {})
    ours = Project.load(song.dir)  # the mix without the track that only Live can play
    ours.data["tracks"] = [t for t in ours.tracks if t["name"] in ("au", "Main")]
    ours.save()
    call(asked, "daw_edit", {"project": "song", "lines": ["au.volume=-1dB"]})
    assert told == []  # nothing was rendered yet, so no plug-in is open
    assert call(asked, "daw_render", {"project": "song"})[0] == 200
    told.clear()
    code, reply = call(asked, "daw_edit", {"project": "song", "lines": ["au.volume=-6dB"]})
    assert code == 200 and reply["kept"] == 1
    (heard,) = told
    assert heard["name"].startswith("The edited place: bars 1 to ") and Path(heard["file"]).is_file()
    told.clear()
    code, reply = call(asked, "daw_render", {"project": "song"})
    assert code == 200 and told == []  # it was heard already
    assert level(heard["file"]) == pytest.approx(level(reply["files"][0]["file"]), rel=0.05)
    monkeypatch.setattr(daw_commands, "Render", lambda *_args, **_how: 1 / 0)
    monkeypatch.setenv("ZPKT_PROGRAM", "/bin/false")
    code, reply = call(asked, "daw_edit", {"project": "song", "lines": ["au.volume=-7dB"]})
    assert code == 200 and reply["kept"] == 1  # a sound that cannot be made does not lose the edit


def test_an_agent_edits_the_project_and_the_set_stays_as_it_was(asked, song: Project) -> None:
    source = Path(song.data["source"]["als"])
    before = source.read_bytes()
    code, reply = call(asked, "daw_edit", {"project": "song", "lines": ["au.volume=-6dB", "au: cut 1 2"]})
    assert code == 200 and reply["kept"] == 2 and reply["edits"] == ["au.volume=-6dB", "au: cut 1 2"]
    kept = Project.load(song.dir)
    assert kept.track("au")["volume"] == pytest.approx(10 ** (-6 / 20)) and len(kept.track("au")["clips"]) == 2
    code, reply = call(asked, "daw_edit", {"project": "song", "lines": ["au.pan=0.5", "nope.volume=-6dB"]})
    assert code == 422 and reply["kept"] == 0  # a wrong line keeps nothing of its batch
    assert Project.load(song.dir).data["edits"] == ["au.volume=-6dB", "au: cut 1 2"]
    assert source.read_bytes() == before
    assert call(asked, "daw_edit", {"project": "song", "lines": []})[0] == 400


def test_in_shadow_mode_an_agents_edit_needs_a_prompt_and_gets_the_models_options(
    asked, song: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daw_commands.shadow, "on", lambda: True)
    answer = json.dumps({"edits": [{"do": "level", "track": "au", "by": -3}]})
    monkeypatch.setattr(say, "the_rigs", lambda *_a, **_k: lambda *_: answer)
    ask = {"project": "song", "lines": ["au.volume=-6dB"]}
    code, no = call(asked, "daw_edit", ask)
    assert code == 400 and "needs 'prompts'" in no["error"]
    code, no = call(asked, "daw_render", {"project": "song", "what": "au", "edits": ["au.volume=-6dB"]})
    assert code == 400 and "needs 'prompts'" in no["error"]
    assert Project.load(song.dir).data.get("edits", []) == []
    chats = list[str]()
    monkeypatch.setattr("zpkt.daw.asked.place", lambda _prompts, session, env: chats.append(session))
    code, reply = call(asked, "daw_edit", {**ask, "prompts": ["lower au by 3 dB"]})
    assert len(chats) == 1 and chats[0]  # the person's words are looked for in the chat that made the call
    (option,) = reply["edit_model"]
    assert code == 200 and option["lines"][0].startswith("au.volume=") and not option["same_as_yours"]
    assert Project.load(song.dir).data["edits"] == ["au.volume=-6dB"]  # the option was not applied
    assert call(asked, "daw_render", {"project": "song", "what": "au", "bars": [1, 1]})[0] == 200  # no edit in it
    # the person on the page is no agent
    page = asked.rig.desk.bus.submit(Command("daw.edit", "you", {"project": "song", "lines": ["au.volume=-7dB"]}))
    assert page[0] == 200 and "edit_model" not in page[1]
