"""The `zpkt ableton_live` command: drive Ableton Live from a shell.

    ableton_live — one-shot commands against the open set: exec, check, save, export, the mix state
               (zpkt.ableton_live.live_cli); `zpkt ableton_live exec` is short for it
    sound-test — an instrument, a riff, a render and its knobs for Zpkt web; song, sweep (zpkt.ableton_live.panel_cli)
    rig      — check the Live rig, and reset it when its state gets weird (zpkt.ableton_live.rig_cli)
    record   — record the output through a resampling track and export it
    ab       — A/B the mix against reference tracks; spectrum — show or hide the master Spectrum
    kit      — probe kits: many variants of a section in one export (zpkt.ableton_live.kit_cli)
    als      — a saved set offline: its checks, a device's parameters, its mix (zpkt.ableton_live.als_cli)
    library  — the WIP library: each track's place in the seven steps (zpkt.ableton_live.library, read-only)
    serum2   — Serum 2 presets: list, render offline, apply into a saved set (zpkt.ableton_live.serum2)
    build, execute — the first design: a ProjectConfig into LOM steps (zpkt.ableton_live.project_cli)

Each module named here parses its arguments and prints; the work is in the library.
"""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console

from zpkt.ableton_live import als_cli, kit_cli, project_cli
from zpkt.ableton_live.cli_options import DIRECT, connect
from zpkt.ableton_live.library.cli import app as library_app
from zpkt.ableton_live.live_cli import app as live_app
from zpkt.ableton_live.panel_cli import app as panel_app
from zpkt.ableton_live.panel_cli import song_app, sweep_command
from zpkt.ableton_live.rig_cli import app as rig_app
from zpkt.ableton_live.serum2.cli import app as serum2_app

app = typer.Typer(name="zpkt ableton_live", help="DAW control layer for Ableton Live.")
project_cli.register(app)
app.add_typer(live_app, name="ableton_live")
app.add_typer(library_app, name="library")
app.add_typer(serum2_app, name="serum2")
app.add_typer(als_cli.app, name="als")
app.add_typer(kit_cli.app, name="kit")
app.add_typer(panel_app, name="sound-test")
app.add_typer(panel_app, name="panel", hidden=True)  # its name before 28 December 2026 (docs/words.md)
app.add_typer(song_app, name="song")
app.command("sweep")(sweep_command)
app.add_typer(rig_app, name="rig")
console = Console()


@app.command()
def record(
    beats: int = typer.Option(64, "--beats", help="Number of beats to record."),
    output: str = typer.Option("render.mp3", "--output", help="Output file path (wav or mp3)."),
    arrangement: bool = typer.Option(
        False,
        "--arrangement",
        help="Render the set's existing arrangement from beat 0 instead of bouncing session slot-0 clips.",
    ),
    tail: float = typer.Option(4.0, "--tail", help="Extra beats recorded after --beats (arrangement mode)."),
    direct: bool = DIRECT,
    host: str = typer.Option("127.0.0.1", "--host", help="Ableton MCP server host."),
    port: int | None = typer.Option(
        None, "--port", help="Ableton MCP server port (default: the rig's live_port, 16619)."
    ),
) -> None:
    """Record Ableton output via resampling track and export."""
    from zpkt.ableton_live.record import record_arrangement, record_via_resampling
    from zpkt.ableton_live.transport import LiveClient

    output_path = Path(output)
    transport = connect(LiveClient, host, port, direct=direct)

    console.print(f"[bold]Recording {beats} beats → {output}[/bold]")
    # Pass the full name: the recorder picks WAV vs MP3 from the extension.
    try:
        if arrangement:
            result = record_arrangement(
                transport=transport,
                filename=output_path.name,
                duration_beats=float(beats),
                output_dir=str(output_path.parent),
                tail_beats=tail,
            )
        else:
            result = record_via_resampling(
                transport=transport,
                filename=output_path.name,
                duration_beats=float(beats),
                output_dir=str(output_path.parent),
            )
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None

    if result:
        console.print(f"[green]Exported: {result}[/green]")
    else:
        console.print("[red]Recording failed — check Ableton is running.[/red]")
        raise typer.Exit(1)


@app.command()
def ab(
    action: str = typer.Argument("toggle", help="toggle | next | status"),
    spectrum: bool = typer.Option(False, "--spectrum", help="Also show the master Spectrum."),
    direct: bool = DIRECT,
    host: str = typer.Option("127.0.0.1", "--host", help="Ableton MCP server host."),
    port: int | None = typer.Option(
        None, "--port", help="Ableton MCP server port (default: the rig's live_port, 16619)."
    ),
) -> None:
    """A/B the mix against the current reference track (tracks named "REF ...")."""
    from zpkt.ableton_live import ab as ab_mod
    from zpkt.ableton_live.transport import LiveClient

    transport = connect(LiveClient, host, port, changes=action != "status", direct=direct)
    actions = {
        "toggle": lambda: ab_mod.toggle(transport, spectrum=spectrum),
        "next": lambda: ab_mod.next_ref(transport),
        "status": lambda: ab_mod.status(transport),
    }
    if action not in actions:
        console.print(f"[red]unknown action {action!r}: use toggle, next or status[/red]")
        raise typer.Exit(2)
    try:
        print(json.dumps(actions[action]()))
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None


@app.command("spectrum")
def spectrum_cmd(
    show: bool = typer.Option(False, "--show", help="Always show; never hide."),
    direct: bool = DIRECT,
    host: str = typer.Option("127.0.0.1", "--host", help="Ableton MCP server host."),
    port: int | None = typer.Option(
        None, "--port", help="Ableton MCP server port (default: the rig's live_port, 16619)."
    ),
) -> None:
    """Toggle the master Spectrum analyzer in Live's detail view."""
    from zpkt.ableton_live import ab as ab_mod
    from zpkt.ableton_live.transport import LiveClient

    try:
        print(json.dumps(ab_mod.spectrum(connect(LiveClient, host, port, direct=direct), toggle=not show)))
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None


def main(args: list[str] | None = None, prog_name: str | None = None) -> None:
    """The `zpkt ableton_live` command. A failure nobody planned for ends in one line an agent can act on, not a traceback
    (set HANDS_TRACEBACK=1 to see it). `zpkt ableton_live` passes its arguments and the name to show in usage."""
    import os
    import sys

    from zpkt.terminal import use_plain_help

    use_plain_help()
    try:
        app(args=args, prog_name=prog_name)
    except Exception as exc:
        if os.environ.get("HANDS_TRACEBACK"):
            raise
        from zpkt.ableton_live.panel_cli import inside

        print(f"ERROR: {inside(exc)}", file=sys.stderr)
        sys.exit(1)
