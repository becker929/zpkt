"""`zpkt ableton_live als ...`: a saved Live set read offline: the self-checks, a device's parameters, the mix it holds."""

from __future__ import annotations

import json
from pathlib import Path

import typer

app = typer.Typer(help="Check Live set files offline.", no_args_is_help=True)


@app.command("check")
def als_check(
    file: Path = typer.Argument(..., help="The .als to check."),
    against: Path = typer.Option(None, "--against", help="The set it was made from: also show what changed."),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """Run the self-checks a .als must pass before Live loads it. Exit 1 on a problem."""
    from zpkt.ableton_live import als

    report = als.check(file, against)
    print(
        json.dumps({"ok": not report.problems, "lines": report.lines, "problems": report.problems})
        if as_json
        else report
    )
    if report.problems:
        raise typer.Exit(1)


@app.command("crash")
def als_crash(
    every: bool = typer.Option(False, "--all", help="A line for every report: when, and where in Live it was."),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """The start of Live's latest crash report: what went wrong and where. Reads a file; Live is not touched."""
    from zpkt.ableton_live.als import crash

    found = crash.reports()
    if not found:
        print(json.dumps([]) if as_json else "no crash report of Live's on this Mac")
        return
    lines = [crash.line(f) for f in found] if every else crash.top(found[0])
    print(json.dumps(lines) if as_json else "\n".join(lines))


@app.command("params")
def als_params(
    file: Path = typer.Argument(..., help="The .als to read."),
    track: str = typer.Argument(..., help="Track name."),
    device: str = typer.Argument(..., help="Device XML tag, e.g. Reverb or StereoGain."),
    index: int = typer.Option(0, "--index", help="Which device with that tag (-1: the last)."),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """List a device's automatable parameters: tag, event kind, value and range."""
    from zpkt.ableton_live import als

    rows = als.list_params(file, track, device, index)
    print(json.dumps(rows) if as_json else "\n".join(rows))


@app.command("mix")
def als_mix(
    file: Path = typer.Argument(..., help="A saved set (.als) or a name in the rig's sets folder."),
    against: Path = typer.Option(None, "--against", help="Another saved set: show only what differs (B = FILE)."),
    ignore: list[str] = typer.Option(None, "--ignore", help="Skip keys starting with this (e.g. 'mon '), repeatable."),
    full: bool = typer.Option(False, "--full", help="Every row, not the collapsed summary."),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """The mix a saved set holds (faders, sends, mutes, devices), offline; with --against, what differs.
    Live is not touched. Exit 1 if --against finds a difference."""
    from zpkt.ableton_live import als, config
    from zpkt.ableton_live import state as S

    def resolve(p: Path) -> Path:
        return p if p.exists() else config.rig().set_path(str(p).removesuffix(".als"))

    b: S.State = als.mix_state(resolve(file))  # type: ignore[assignment]  # the state's shape, in .als units
    if against is None:
        lines = als.mix_lines(b)
        print(json.dumps(lines) if as_json else "\n".join(lines))
        return
    a: S.State = als.mix_state(resolve(against))  # type: ignore[assignment]
    rows = S.diff(a, b, tuple(ignore or ()))
    if as_json:
        print(
            json.dumps({"values": len(S.flatten(a)), "differ": len(rows), "rows": [list(r) for r in rows]}, default=str)
        )
    else:
        print(
            f"{len(S.flatten(a))} values in A ({resolve(against).name}), {len(rows)} differ in B ({resolve(file).name})"
        )
        print(S.summarize(rows, limit=10**6 if full else 60))
    if rows:
        raise typer.Exit(1)


@app.command("automate")
def als_automate(
    file: Path = typer.Argument(..., help="The saved set (.als) to start from; it is not changed."),
    out: Path = typer.Argument(..., help="The new .als to write (must not exist)."),
    spec: Path = typer.Option(..., "--spec", help="JSON: a list of writes (see zpkt.ableton_live.als.automate)."),
    undo: Path = typer.Option(None, "--undo", help="Also write OUT's undo here: apply it with --spec to go back."),
) -> None:
    """Write Arrangement automation into a copy of a set: ramps and steps over bounded bar ranges (zpkt#226).

    Each write is {"track", "device": "Mixer" | [tag, index] | ["plugin", name], "param", "bars": [first, last],
    "points": [[beat from the first bar, value], ...], "shape": "ramp"|"steps", "units": "raw"|"shown"}. An undo
    entry is {"track", "device", "param", "restore": <the envelope before>}. The copy must pass `als check`
    against FILE or nothing is written. Load OUT in Live yourself, on a copy of the set."""
    from zpkt.ableton_live import als
    from zpkt.ableton_live.als import automate as A

    tree = als.load(file)
    back = []
    for w in json.loads(spec.read_text()):
        target = (w["track"], w["device"], w["param"])
        if "restore" in w:
            A.restore(tree, *target, w["restore"])
            continue
        got = A.write(
            tree,
            *target,
            int(w["bars"][0]),
            int(w["bars"][1]),
            w["points"],
            shape=w.get("shape", "ramp"),
            units=w.get("units", "raw"),
        )
        back.append({"track": w["track"], "device": w["device"], "param": w["param"], "restore": got["before"]})
        print(f"{w['track']} / {w['param']}: bars {w['bars'][0]}-{w['bars'][1]}, {len(w['points'])} points")
    tmp = out.with_name(out.name + ".check.als")
    als.save(tree, tmp)
    report = als.check(tmp, file)
    if report.problems:
        tmp.unlink()
        print(report)
        raise typer.Exit(1)
    tmp.rename(out)
    if undo:
        undo.write_text(json.dumps(list(reversed(back))))
    print(f"wrote {out}" + (f" (undo: {undo})" if undo else ""))
