"""`zpkt ableton_live checkpoint ...`: checkpoints, the whole mix of the open set, saved (zpkt.ableton_live.state): take one, compare it, put it back."""

from __future__ import annotations

import json
import time

import typer

from zpkt.ableton_live.cli_options import DIRECT, HOST, PORT, connect, front_set
from zpkt.ableton_live.transport import LiveClient

checkpoint_app = typer.Typer(
    help="Checkpoints: the whole mix of the open set, saved. Take one, compare it, put it back.", no_args_is_help=True
)


def register(app: typer.Typer) -> None:
    app.add_typer(checkpoint_app, name="checkpoint")
    app.add_typer(checkpoint_app, name="state", hidden=True)  # its name before 28 December 2026 (docs/words.md)


@checkpoint_app.command("take")
def checkpoint_take(
    name: str = typer.Argument(..., help="The checkpoint's name (or a .json path)."),
    only: list[str] = typer.Option(None, "--only", help="Only these tracks (repeatable)."),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
    host: str = HOST,
    port: int | None = PORT,
    direct: bool = DIRECT,
) -> None:
    """Every mixer and device value of the front set -> sets_dir/state/<set>/NAME.json."""
    from zpkt.ableton_live import state as S

    set_name = front_set()
    t0 = time.monotonic()
    st = S.take(connect(LiveClient, host, port, changes=False, direct=direct, keep=True), only)
    p = S.save(st, S.path_for(set_name, name), set_name)
    tracks, values, seconds = len(st["tracks"]), len(S.flatten(st)), round(time.monotonic() - t0, 1)
    if as_json:
        print(json.dumps({"path": str(p), "tracks": tracks, "values": values, "seconds": seconds}))
        return
    print(f"{p}  ({tracks} tracks, {values} values, {seconds:.1f} s)")


@checkpoint_app.command("diff")
def checkpoint_diff(
    a: str = typer.Argument(..., help="A checkpoint's name or .json, or a recipe .json with a 'desk'."),
    b: str = typer.Argument(None, help="Another one; default: Live now."),
    ignore: list[str] = typer.Option(None, "--ignore", help="Skip keys starting with this (e.g. 'mon '), repeatable."),
    full: bool = typer.Option(False, "--full", help="Every row, not the collapsed summary."),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
    host: str = HOST,
    port: int | None = PORT,
    direct: bool = DIRECT,
) -> None:
    """What differs between A and B (or Live now). Only tracks A holds are read from Live. Exit 1 if anything does."""
    from zpkt.ableton_live import state as S

    set_name = front_set() if b is None or not b.endswith(".json") or not a.endswith(".json") else ""
    sa = S.load(S.path_for(set_name, a))
    if b is None:
        sb = S.take(connect(LiveClient, host, port, changes=False, direct=direct, keep=True), only=list(sa["tracks"]))
    else:
        sb = S.load(S.path_for(set_name, b))
    rows = S.diff(sa, sb, tuple(ignore or ()))
    n = len(S.flatten(sa))
    if as_json:
        print(json.dumps({"values": n, "differ": len(rows), "rows": [list(r) for r in rows]}, default=str))
    else:
        print(f"{n} values in A, {len(rows)} differ")
        print(S.summarize(rows, limit=10**6 if full else 60))
    if rows:
        raise typer.Exit(1)


@checkpoint_app.command("put")
def checkpoint_put(
    name: str = typer.Argument(..., help="A checkpoint's name or .json (a recipe with a 'desk' works too)."),
    only: list[str] = typer.Option(None, "--only", help="Only these tracks (repeatable)."),
    direct: bool = DIRECT,
    host: str = HOST,
    port: int | None = PORT,
) -> None:
    """Write a checkpoint's raw values into Live, read them back; exit 1 with what still differs."""
    from zpkt.ableton_live import hold
    from zpkt.ableton_live import state as S

    set_name = front_set()
    st = S.load(S.path_for(set_name, name))
    with hold.using_live(f"zpkt ableton_live checkpoint put {name}"):
        rows = S.put(connect(LiveClient, host, port, direct=direct, keep=True), st, only)
    print("put, Live matches" if not rows else f"{len(rows)} differ after put:\n{S.summarize(rows)}")
    if rows:
        raise typer.Exit(1)


@checkpoint_app.command("ls")
def checkpoint_ls(as_json: bool = typer.Option(False, "--json", help="Print the list as JSON.")) -> None:
    """The checkpoints kept for the front set, newest first."""
    from zpkt.ableton_live import state as S

    d = S.folder(front_set())
    files = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if d.exists() else []
    if as_json:
        print(json.dumps([{"name": p.stem, "path": str(p), "modified": p.stat().st_mtime} for p in files]))
        return
    print(
        "\n".join(f"{p.stem:30s} {time.strftime('%Y-%m-%d %H:%M', time.localtime(p.stat().st_mtime))}" for p in files)
        or f"none in {d}"
    )
