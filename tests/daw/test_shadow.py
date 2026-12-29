"""zpkt.daw.shadow: an agent's edit needs a prompt, and the small model's own edits come back as options."""

from __future__ import annotations

import json
import shlex
import stat
import threading
from collections.abc import Callable
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from scripts.score_plain_edits import ASKS, made_up

from zpkt.ableton_live import config
from zpkt.daw import cli, runs, say, shadow, workers
from zpkt.daw.model import Project

Answer = Callable[[str], dict[str, Any]]


@pytest.fixture
def song(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setenv("ZPKT_EDIT_MODEL_SHADOW", "true")
    config.rig.cache_clear()
    project = made_up(json.loads(ASKS.read_text())["song"], tmp_path / "asks")
    project.save()
    runs.register(project)
    return project


def answers(monkeypatch: pytest.MonkeyPatch, answer: Answer) -> None:
    """A model of the second form that answers with this."""
    monkeypatch.setattr(say, "the_rigs", lambda *_a, **_k: lambda text, _form: json.dumps({"edits": [answer(text)]}))


def level(track: str, **by: float) -> Answer:
    return lambda _text: {"do": "level", "track": track, **by}


def run(*argv: str) -> Any:
    with pytest.raises(SystemExit) as end:
        cli.main(list(argv))
    return end.value.code


def noted() -> list[dict[str, Any]]:
    file = runs.home() / "shadow.jsonl"
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


@pytest.mark.parametrize(
    "argv",
    [
        ["set", "asks", "Hats.volume=-9dB"],
        ["render", "asks", "--variant", "Hats.volume=-9dB"],
        ["render", "asks", "--vary", "Hats.volume=-9dB,-12dB"],
        ["set", "asks", "Hats.volume=-9dB", "--prompt", " "],
    ],
)
def test_an_edit_without_a_prompt_is_refused_and_shown_how(song: Project, argv: list[str]) -> None:
    code = run(*argv)
    assert "needs --prompt" in code and "--prompt 'lower the hats by 3 dB'" in code and "asks" in code
    assert not Project.load(song.dir).data.get("edits") and noted() == []


def test_looking_needs_no_prompt(song: Project) -> None:
    assert not run("list") and not run("status") and not run("set", "asks") and not run("set", "asks", "Hats: clips")


def test_the_example_in_a_refusal_works(song: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    answers(monkeypatch, level("Hats", by=-3))
    again = shlex.split(run("set", "asks", "Hats.volume=-9dB").split("As in: ")[1])
    assert again[:2] == ["zpkt", "daw"] and not run(*again[2:])


def test_the_models_edit_is_an_option_and_is_not_applied(
    song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers(monkeypatch, level("Hats", by=-3))
    was = song.track("Hats")["volume"]
    assert not run("set", "asks", "Clap.volume=-1dB", "--prompt", "lower the hats by 3 dB")
    told = capsys.readouterr().out
    assert told.index("1 edit(s)") < told.index("the edit model's options (not applied):")
    (line,) = noted()[0]["options"][0]["lines"]
    assert line.startswith("Hats.volume=") and line in told and f"--variant {line}" in told
    kept = Project.load(song.dir)
    assert kept.data["edits"] == ["Clap.volume=-1dB"] and kept.track("Hats")["volume"] == was
    (row,) = noted()
    assert row["did"] == [["Clap.volume=-1dB"]] and row["kept"] and row["worked"] and row["edits_before"] == []
    hats = next(t for t in row["mix"]["tracks"] if t["name"] == "Hats")
    assert 10 ** (hats["db"] / 20) == pytest.approx(was, rel=2e-3)  # as it was before the edit
    assert row["mix"]["tempo"] == song.tempo and row["mix"]["bars"] == 96 and "model" in row
    assert "lower the Hats by 3 dB" in row["options"][0]["read"] and json.loads(row["options"][0]["answer"])
    assert stat.S_IMODE((runs.home() / "shadow.jsonl").stat().st_mode) == 0o600


def test_an_option_that_is_the_agents_own_edit_says_so(
    song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The model is asked about the song as it was before the edit: "by 3 dB" is not taken off twice."""
    answers(monkeypatch, level("Hats", by=-3))
    line = say.understood(song, "lower the hats by 3 dB", say.the_rigs(config.rig()), "")
    assert not run("set", "asks", *line, "--prompt", "lower the hats by 3 dB")
    assert "the same as yours" in capsys.readouterr().out


def test_each_prompt_gets_its_own_answer(
    song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers(monkeypatch, level("Hats", by=-3))
    both = ["--prompt", "lower the hats by 3 dB", "--prompt", "make it warmer"]
    assert not run("set", "asks", "Hats.volume=-9dB", *both)
    told = capsys.readouterr().out
    assert '2. "make it warmer"\n     none: which track?' in told
    assert [set(row) & {"lines", "said"} for row in noted()[0]["options"]] == [{"lines"}, {"said"}]


def test_without_a_model_the_edit_is_made_and_the_prompt_is_kept(
    song: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    assert not run("set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    assert "the edit model gave no options: no model" in capsys.readouterr().out
    assert Project.load(song.dir).data["edits"] == ["Hats.volume=-9dB"]
    assert noted()[0]["prompts"] == ["lower the hats by 3 dB"]


def test_a_slow_model_does_not_hold_the_daw_up(
    song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    held = threading.Event()
    monkeypatch.setattr(shadow, "WAIT_S", 0.05)
    monkeypatch.setattr(say, "the_rigs", lambda *_a, **_k: lambda *_: str(held.wait(30)))
    assert not run("set", "asks", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    held.set()
    assert "not done in time" in capsys.readouterr().out


def test_an_edit_that_fails_still_shows_the_option(
    song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers(monkeypatch, level("Hats", by=-3))
    assert run("set", "asks", "Hatz.volume=-9dB", "--prompt", "lower the hats by 3 dB")
    assert "Hats.volume=" in capsys.readouterr().out
    assert not noted()[0]["worked"] and not noted()[0]["kept"]


def test_json_stays_json(song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    answers(monkeypatch, level("Hats", by=-3))
    monkeypatch.setattr(cli, "_rendered", lambda _args, _argv: print('{"files": {}}'))
    assert not run("render", "asks", "--variant", "Hats.volume=-9dB", "--prompt", "lower the hats by 3 dB", "--json")
    told = json.loads(capsys.readouterr().out)
    assert told["files"] == {} and told["edit_model"][0]["prompt"] == "lower the hats by 3 dB"
    assert "answer" not in told["edit_model"][0]  # what the model said word for word is only written down


def test_who_keeps_the_plugins_open_does_not_ask_again(song: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workers, "hired", lambda _size: None)
    monkeypatch.setattr(cli, "_rendered", lambda _args, _argv: 0)
    assert not run("render", "asks", "--variant", "Hats.volume=-9dB") and noted() == []


@pytest.mark.parametrize("more", [[], ["--json"]])
def test_who_keeps_the_plugins_open_asks_for_the_quick_door(
    song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], more: list[str]
) -> None:
    """The model is asked beside the render, and its options are what the door gets last."""
    answers(monkeypatch, level("Hats", by=-3))
    env, seen = {"CLAUDE_CODE_SESSION_ID": "the-doors-own"}, []
    monkeypatch.setattr(workers, "hired", lambda _size: None)
    monkeypatch.setattr(workers, "asker", env)
    monkeypatch.setattr(workers, "last_word", None)
    monkeypatch.setattr(shadow.asked, "place", lambda *_a, env: seen.append(env))
    monkeypatch.setattr(cli, "_rendered", lambda _args, _argv: print('{"files": {}}'))
    edit = ["render", "asks", "--variant", "Hats.volume=-9dB"]
    assert "needs --prompt" in run(*edit) and workers.last_word is None
    assert not run(*edit, "--prompt", "lower the hats by 3 dB", *more)
    now = capsys.readouterr().out
    assert workers.last_word is not None and "edit_model" not in now and "options" not in now
    monkeypatch.setattr(workers, "asker", None)  # the next render may be under way
    told = workers.last_word()
    assert "Hats.volume=" in told and seen == [env] and len(noted()) == 1
    if more:
        assert now == "" and json.loads(told)["files"] == {} and json.loads(told)["edit_model"]
    else:
        assert "the edit model's options" in told


@pytest.mark.parametrize("argv", [["render", "asks", "--exact"], ["status"], ["render", "asks", "--on-its-own"]])
def test_what_needs_a_process_of_its_own_goes_back_to_the_quick_door(
    song: Project, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    monkeypatch.setattr(workers, "hired", lambda _size: None)
    monkeypatch.setattr(workers, "asker", {})
    with pytest.raises(workers.NotHere):
        cli.main(argv)


def test_it_is_off_unless_the_rig_says_so(song: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZPKT_EDIT_MODEL_SHADOW")
    monkeypatch.setenv("ZPKT_RIG_CONFIG", "/nowhere/rig.toml")
    config.rig.cache_clear()
    assert not run("set", "asks", "Hats.volume=-9dB") and noted() == []


def test_a_server_that_holds_the_model_is_asked() -> None:
    got: list[dict[str, Any]] = []

    class Door(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"model_path": "/models/small.gguf"}).encode())

        def do_POST(self) -> None:
            got.append({"path": self.path, **json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"content": ' {"edits": []} '}).encode())

        def log_message(self, *_: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Door)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert say.served(f"http://127.0.0.1:{server.server_port}")("words", {"type": "object"}) == '{"edits": []}'
        rig = replace(config.rig(), edit_model_url=f"http://127.0.0.1:{server.server_port}/")
        assert say.whose(rig) == "/models/small.gguf"
    finally:
        server.shutdown()
        server.server_close()
    assert got[0]["path"] == "/completion" and got[0]["prompt"] == "words" and got[0]["json_schema"]
    with pytest.raises(say.ProjectError, match="no answer from the edit model"):
        say.served(f"http://127.0.0.1:{server.server_port}", 1)("words", {})
    assert say.whose(rig) == rig.edit_model_url  # nobody there to say more


def in_song_spec(text: str) -> str:
    """A model of the first form. Asked in the other one it answers with a command of its own all the same."""
    ops = {
        "lower the Hats by 3 dB": {"track": "Hats", "volume_db": -3, "pan": 0.0},
        "set the Clap to -7 dB": {"track": "Clap", "volume_db": -7},
        "pan the Hats 30% left": {"track": "Hats", "pan": -0.3},
    }
    return json.dumps({"ops": [{"op": "set_mix", **next((v for k, v in ops.items() if k in text), {"track": "Hats"})}]})


def in_daws_own(text: str) -> str:
    edits = {
        "lower the Hats by 3 dB": {"do": "level", "track": "Hats", "by": -3},
        "set the Clap to -7 dB": {"do": "level", "track": "Clap", "to": -7},
        "mute the Clap": {"do": "mute", "track": "Clap"},
    }
    return json.dumps({"edits": [next((v for k, v in edits.items() if k in text), {"do": "cannot"})]})


@pytest.mark.parametrize(
    ("model", "form"), [(in_song_spec, "song spec"), (in_daws_own, "zpkt daw"), (lambda _text: '{"ops":[]}', None)]
)
def test_the_form_follows_the_model_that_answers(
    song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], model: Any, form: str | None
) -> None:
    """The setting is for the first form, and somebody loaded another model on the server since."""
    monkeypatch.setenv("ZPKT_EDIT_MODEL_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("ZPKT_EDIT_MODEL_PROMPT", "Convert the edit.")
    config.rig.cache_clear()
    asked: list[str] = []

    def answered(text: str, _form: dict[str, Any]) -> str:
        asked.append(text)
        return str(model(text))

    monkeypatch.setattr(say, "whose", lambda _rig: "loaded.gguf")
    monkeypatch.setattr(say, "the_rigs", lambda *_a, **_k: answered)
    edit = ["set", "asks", "Kick.volume=-9dB", "--prompt", "lower the hats by 3 dB"]
    assert not run(*edit) and not run(*edit)
    told, (row, again) = capsys.readouterr().out, noted()
    (option,) = row["options"]
    if form is None:  # its words are not taken for an answer
        assert "does not read what zpkt daw writes" in option["failed"] and "form" not in row
        assert "the edit model gave no options" in told and "answer" not in option
        return
    assert row["form"] == form and option["lines"] == ["Hats.volume=-7.5dB"]
    assert again["options"][0]["lines"] == option["lines"]
    assert sum("mute the Clap" in text for text in asked) == 2  # each form once, and not again for this model
