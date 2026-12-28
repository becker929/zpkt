"""`zpkt build ...`: build a song from a spec through the app, as an agent (zpkt.app.songbuild), or render it with
MotL and no Live (`--motl`, zpkt.engine)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

app = typer.Typer(help=__doc__, no_args_is_help=True)


@app.command()
def check(
    spec: Path,
    motl: bool = typer.Option(
        False,
        "--motl",
        help="Check it for MotL (zpkt.engine): the MotL-only fields too, 64 tracks, 512 bars.",
    ),
    engine: bool = typer.Option(False, "--engine", hidden=True, help="The older name of --motl."),
) -> None:
    """Check a song spec; prints its problems, or the song it would make."""
    from zpkt.engine import spec as song_spec

    data = json.loads(spec.read_text())
    problems = song_spec.check(data, engine=motl or engine)
    if problems:
        print("\n".join(f"- {p}" for p in problems))
        raise typer.Exit(1)
    print(f"ok: {song_spec.song_name(data)}")


@app.command("run")
def run(
    spec: Path,
    out: Path = typer.Option(..., help="Folder for build.json and the bounced WAVs."),
    motl: str = typer.Option(
        "",
        help="Render with this MotL command (MotL's `song`, or `python3 -I .../targets/song.py`; `engine` takes "
        "a spec with no MotL-only field) in place of Live: no Live and no app. Its kits come from Live's Core "
        "Library; see zpkt.engine.",
    ),
    engine: str = typer.Option("", hidden=True, help="The older name of --motl."),
    library: list[Path] = typer.Option(
        [],
        help="With --motl: a library to find kits and their samples in (the Core Library of the rig's Live app "
        "when none is given). May be given more than once.",
    ),
    audio_log: Path | None = typer.Option(
        None, help="With --motl: the audio log to write the files' sheets to (the rig's when not given)."
    ),
) -> None:
    """Build the spec's song (song_mossy_<id>) through the running app as the agent, bounce it, copy the files to
    OUT. Stops at the first step that fails; OUT/build.json says which. With --motl, render it with that program
    instead (zpkt.engine): no Live, no app; OUT gets project.txt, the samples, the files and build.json."""
    from zpkt.app import songbuild
    from zpkt.engine.spec import BuildFailed, SpecError

    motl = motl or engine
    try:
        data = _motl(spec, out, motl, library, audio_log) if motl else songbuild.run(spec, out)
    except (SpecError, BuildFailed) as exc:
        print(f"build failed: {exc}")
        raise typer.Exit(1) from exc
    said = {"song": data.get("song"), "files": [f.get("copied") for f in data.get("files", [])]}
    if motl:
        said |= {"rendered_by": "engine", "skipped": len(data.get("skipped", [])), "took_s": data.get("took_s")}
    print(json.dumps(said))


def _motl(spec: Path, out: Path, command: str, library: list[Path], audio_log: Path | None) -> dict[str, Any]:
    import shlex

    from zpkt.ableton_live import config
    from zpkt.audio import audiolog
    from zpkt.engine import render

    log = audio_log if audio_log is not None else config.rig().data_dir / audiolog.FILE
    return render.run_file(spec, out, shlex.split(command), libraries=library or None, audio_log=log)


def main() -> None:
    app()
