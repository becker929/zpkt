"""One project: `zpkt audio` offers every meter command."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from signals import SR, mix, write
from typer.testing import CliRunner

from zpkt.audio.cli import app
from zpkt.audio.meters import cli as meters_cli

BIN = Path(sys.executable).parent


def test_zpkt_audio_runs_every_meter_command(tmp_path, capsys) -> None:
    runner = CliRunner()
    listed = runner.invoke(app, ["--help"], env={"COLUMNS": "200"}).output
    for name in meters_cli.commands():
        assert f" {name} " in listed, name
    path = write(tmp_path / "x.wav", mix(3.0), SR, "PCM_16")
    via_audio = runner.invoke(app, ["bitdepth", str(path)])
    assert via_audio.exit_code == 0, via_audio.output
    meters_cli.main(["bitdepth", str(path)])
    assert json.loads(via_audio.output) == json.loads(capsys.readouterr().out)
    usage = runner.invoke(app, ["target", str(path)])
    assert (
        usage.exit_code == 2
        and "zpkt audio target: error: the following arguments are required: --refs" in usage.output
    )
