"""Render the arrangement to files through Live's Export Audio/Video dialog, by keystrokes.

This is the "keys" method of zpkt.ableton_live.export.export, which also has the "menu" method (no keystrokes, Main only),
for when a macOS prompt could take the keys. export_audio.applescript (package data) drives the dialog and the Save
panel: it opens the dialog with Cmd+Shift+R, sets the rendered
track, file type, bit depth and sample rate, turns MP3 off, types the file name and waits for the
file. The range is the arrangement's time selection, made by timeops.select, so the script never
types into the range sliders. An export costs about 13 s plus 0.1 s per second of audio, most of
the fixed part the dialog's own waiting (ableton_live/docs/probe-packing-findings.md).

Real-time takes through a resampling track are in zpkt.ableton_live.record; checks on the written audio
are in zpkt.ableton_live.audio. Every export first refuses when the disk has too little room (`room_for`: Live fails or
crashes when it cannot write), and an export told the tempo (`tempo`) refuses a written file that is the wrong
length, silent, NaN or unreadable (zpkt.ableton_live.audio.check_audio), instead of handing it on.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from zpkt.ableton_live import audio, bench, sweep, timeops, ui
from zpkt.ableton_live.session import stop
from zpkt.ableton_live.transport import McpTransport

SCRIPT = Path(__file__).with_name("export_audio.applescript")
FILE_TYPES = {".wav": "WAV", ".aif": "AIFF", ".aiff": "AIFF", ".flac": "FLAC"}
MIN_FREE_BYTES = 500 * 2**20  # never export with less free than this, however short the render
MULTI_MODES = ("All Individual Tracks", "Selected Tracks Only")  # one file per track: some may rightly be silent


def render_bytes(seconds: float, *, bits: int = 32, sample_rate: int = 44100, channels: int = 2) -> int:
    """About how big a render of `seconds` is."""
    return int(max(0.0, seconds) * sample_rate * channels * bits / 8)


def room_for(out_dir: Path, estimate_bytes: int, *, free: Callable[[Path], int] = sweep.free_bytes) -> None:
    """Refuse (Guard) an export when the disk under `out_dir` has less free than twice the render's size (the file,
    and the copy or move some callers make) or MIN_FREE_BYTES, whichever is more. Recordings have their own check,
    zpkt.ableton_live.sweep.make_room, which also sweeps."""
    need = max(2 * int(estimate_bytes), MIN_FREE_BYTES)
    have = free(Path(out_dir))
    if have < need:
        stop(
            f"export refused: only {sweep.size(have)} is free on the disk of {out_dir}, and this render needs "
            f"{sweep.size(need)} (twice its size, at least {sweep.size(MIN_FREE_BYTES)}). Free some space "
            "(`zpkt ableton_live sweep` shows what zpkt.ableton_live can delete) and render again"
        )


def verify(
    files: list[Path], length_beats: float, tempo: float, *, silent_ok: bool = False
) -> list[dict[str, float | bool]]:
    """Refuse (Guard) unless every written file is readable, has frames, is finite, lasts the range asked for and
    is not silent (unless `silent_ok`). The message names the file and what was wrong; the file is left for a
    person to look at."""
    seconds = audio.expected_seconds(length_beats, tempo)
    try:
        return [audio.check_audio(f, seconds=seconds, silent_ok=silent_ok) for f in files]
    except audio.AudioError as exc:
        stop(f"render refused: {exc}")


def export(
    client: McpTransport,
    out: Path,
    start_beat: float | None = None,
    length_beats: float | None = None,
    *,
    mode: str = "Main",
    bits: int = 32,
    sample_rate: int = 44100,
    tries: int = 2,
    tempo: float | None = None,
    silent_ok: bool = False,
    pace: str = "steady",
    stored: bool = False,
) -> list[Path]:
    """Export [start_beat, start_beat + length_beats) and return the files Live wrote.

    Without a range the dialog keeps Live's own: the time selection, which in a set just opened is the one its
    file stores (measured 27 December 2026: not the loop brace, and not the end of the last clip).

    `stored` says that the set's file stores this very range as its time selection and that the set was just
    opened. Nothing is then selected: selecting takes a second and leaves the set with changes, which Live asks
    about before it opens the next set (3 to 5 s). The script reads the range the dialog offers and exports
    nothing if it is another (`dialog_range`); the next try selects the range as always. A range the dialog's
    fields cannot say (off the sixteenth grid, a bar that is not in quarters) is selected as always.
    `mode` is "Main", a track's name (Live adds " <name>" to the file name), "All Individual
    Tracks" or "Selected Tracks Only" (one file per track, `out` as the prefix).

    The target must be new: exporting over files makes Live trash the old ones and rename the new
    ones. If the script fails but the files landed and no dialog is left, that is a success (the
    error comes from the window-closing race); it retries only when nothing was written. The
    pointer is parked afterwards, since the script clicks the Save panel with cliclick.

    `pace` is how the script waits for the dialogs: "steady" waits a fixed time after each step (7 s an export),
    "quick" asks the interface whether it is ready (the script's `ready`: 5 s for an export that took 10 s) and
    gives up without saving where steady would go on blind. Only the first try is quick: the next is steady. After
    a quick script the export waits until Live's temporary file is gone from the folder, where the steady script
    waits a second.

    Before anything, `room_for` refuses a disk too full for the render. With a range and the set's `tempo`, each
    written file is verified (`verify`): the wrong length, silence (unless `silent_ok`; a mode with one file per
    track allows it, since a track may be empty), NaN or an unreadable file stop the run.
    """
    out = Path(out).absolute()
    if out.suffix.lower() not in FILE_TYPES:
        raise ValueError(f"{out.name}: export writes {sorted(FILE_TYPES)}")
    if (start_beat is None) != (length_beats is None):
        raise ValueError("give both start_beat and length_beats, or neither")
    if pace not in ("steady", "quick"):
        raise ValueError(f"pace is steady or quick, not {pace!r}")
    out.parent.mkdir(parents=True, exist_ok=True)
    seconds = audio.expected_seconds(length_beats, tempo) if tempo and length_beats is not None else 0.0
    room_for(out.parent, render_bytes(seconds, bits=bits, sample_rate=sample_rate))
    if clash := sorted(f.name for f in out.parent.iterdir() if _ours(f, out, mode)):
        stop(f"export: target not empty, {', '.join(clash)} already in {out.parent}")
    args = [str(out), FILE_TYPES[out.suffix.lower()], str(bits), str(sample_rate), "0", mode, "-1"]
    expect = ""
    if stored:
        if start_beat is None or length_beats is None:
            raise ValueError("stored: give the range the set's file stores")
        numerator, denominator = client.run("result = [song.signature_numerator, song.signature_denominator]")
        expect = dialog_range(start_beat, length_beats, int(numerator), int(denominator)) or ""
    error = ""
    from zpkt.ableton_live import rig  # here, not at the top: rig imports this module's neighbours

    attempt, waited, mark = -1, 0, rig.log_size()
    try:
        while attempt + 1 < tries:
            attempt += 1
            t0 = time.time()
            quick = pace == "quick" and attempt == 0
            trusted = bool(expect) and attempt == 0  # the file's own selection, checked in the dialog
            if start_beat is not None and length_beats is not None and not trusted:
                timeops.select(client, start_beat, length_beats)
            try:
                tail = ["quick" if quick else "steady", expect] if trusted else (["quick"] if quick else [])
                ui.osa_file(SCRIPT, *args, *tail, timeout=900)
                ok = True
            except ui.UiError as exc:
                ok, error = False, str(exc)[-400:]
                if trusted and "range: the dialog offers" in error:
                    bench.timing("export_stored_range_differs", time.time() - t0, err=error[-120:])
                elif quick:
                    bench.timing("export_quick_gave_up", time.time() - t0, err=error[-120:])
            if quick and ok:
                _wait_for_live_to_finish_writing(out.parent, since=t0 - 1)
            written = _written(out, mode, since=t0 - 1)
            if written and ok:
                _wait_for_dialogs_to_close(written)
            elif written:  # the script erred, but the render landed
                time.sleep(3)
                if ui.dialogs():
                    ui.close_dialogs()
                if ui.dialogs():
                    stop(f"export: wrote {len(written)} file(s) but a dialog stayed open: {error}")
                bench.timing("export_script_error_files_ok", time.time() - t0, files=len(written), err=error[-120:])
            if written:
                if tempo and length_beats is not None:
                    verify(written, length_beats, tempo, silent_ok=silent_ok or mode in MULTI_MODES)
                return written
            ui.close_dialogs()
            left = ui.dialogs()
            if left and waited < DECODING_WAITS and any(DECODING in line for line in rig.log_since(mark)):
                # A set that was only just opened: Live refuses to export while it still decodes its samples, in a
                # message box of its own that only a key answers. Answer it, give Live time and ask again; the
                # wait is not one of the tries.
                rig.press("return")
                waited, attempt, mark = waited + 1, attempt - 1, rig.log_size()
                bench.timing("export_waited_for_samples", time.time() - t0)
                time.sleep(DECODING_WAIT_S)
                continue
            if left:
                stop(f"export: failed and a dialog stayed open: {error}")
        stop(f"export: nothing written after {tries} tries: {error}")
    finally:
        ui.park_cursor()


DECODING = "Some samples are not ready yet"  # what Live's log says when it refuses an export for this
DECODING_WAITS, DECODING_WAIT_S = 30, 10.0  # up to five minutes for a long set's samples


def dialog_range(start_beat: float, length_beats: float, numerator: int = 4, denominator: int = 4) -> str | None:
    """[start_beat, start_beat + length_beats) as the export dialog's six fields read it, "bar,beat,sixteenth,
    bars,beats,sixteenths" (beats 32 to 96 of a 4/4 set: "9,1,1,16,0,0"), or None where the fields cannot say it:
    a range off the sixteenth grid, or a bar that is not counted in quarters."""
    if denominator != 4 or numerator < 1 or start_beat < 0 or length_beats <= 0:
        return None
    sixteenths = [start_beat * 4, length_beats * 4]
    if any(abs(x - round(x)) > 1e-6 for x in sixteenths):
        return None
    start, length = (round(x) for x in sixteenths)
    bar = numerator * 4  # sixteenths in a bar
    fields = [start // bar + 1, start % bar // 4 + 1, start % 4 + 1, length // bar, length % bar // 4, length % 4]
    return ",".join(str(n) for n in fields)


def _ours(f: Path, out: Path, mode: str) -> bool:
    """Is `f` a name this export writes? Main writes `out` itself; the other modes add " <track>"
    to its stem. Exact names only: "all.wav" must not claim "allegro.wav" or "all_old.wav"."""
    if f.suffix != out.suffix:
        return False
    return f.stem == out.stem or (mode != "Main" and f.stem.startswith(out.stem + " "))


def _written(out: Path, mode: str, since: float) -> list[Path]:
    """Files of this export (see _ours), new since `since`."""
    return sorted(f for f in out.parent.iterdir() if _ours(f, out, mode) and f.stat().st_mtime >= since)


def _wait_for_live_to_finish_writing(folder: Path, since: float, timeout_s: float = 30.0) -> None:
    """Live writes each file of an export as AbletonTmp-NNNN in the target folder and renames it once it is whole
    (watched 27 December 2026). So while one made since `since` is there, the export has not finished."""
    deadline = time.monotonic() + timeout_s
    while any(f.stat().st_mtime >= since for f in folder.glob("AbletonTmp-*")):
        if time.monotonic() > deadline:
            stop(f"export: Live's temporary file stayed in {folder} for {timeout_s:g} s after the dialogs closed")
        time.sleep(0.05)


def _wait_for_dialogs_to_close(written: list[Path], timeout_s: float = 60.0) -> None:
    """The progress and Export windows close a moment after the file lands."""
    deadline = time.monotonic() + timeout_s
    while ui.dialogs():
        if time.monotonic() > deadline:
            stop(f"export: wrote {len(written)} file(s) but a dialog stayed open for {timeout_s:g} s")
        time.sleep(0.5)
