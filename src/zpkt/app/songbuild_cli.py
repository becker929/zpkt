"""`zpkt build ...`: build a song from a spec through the app, as an agent (zpkt.app.songbuild)."""

from __future__ import annotations

import json
from pathlib import Path

import typer

app = typer.Typer(help=__doc__, no_args_is_help=True)


@app.command()
def check(spec: Path) -> None:
    """Check a song spec; prints its problems, or the song it would make."""
    from zpkt.app import songbuild

    data = json.loads(spec.read_text())
    problems = songbuild.check(data)
    if problems:
        print("\n".join(f"- {p}" for p in problems))
        raise typer.Exit(1)
    print(f"ok: {songbuild.song_name(data)}")


@app.command("run")
def run(spec: Path, out: Path = typer.Option(..., help="Folder for build.json and the bounced WAVs.")) -> None:
    """Build the spec's song (song_mossy_<id>) through the running app as the agent, bounce it, copy the files to
    OUT. Stops at the first step that fails; OUT/build.json says which."""
    from zpkt.app import songbuild

    try:
        data = songbuild.run(spec, out)
    except (songbuild.SpecError, songbuild.BuildFailed) as exc:
        print(f"build failed: {exc}")
        raise typer.Exit(1) from exc
    print(json.dumps({"song": data.get("song"), "files": [f.get("copied") for f in data.get("files", [])]}))


def main() -> None:
    app()
