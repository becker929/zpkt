"""zpkt.ableton_live.render.export with the AppleScript, the GUI and the time selection faked."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from typer.testing import CliRunner

from zpkt.ableton_live import render, rig, session, sweep, timeops, ui
from zpkt.ableton_live.cli import app
from zpkt.ableton_live.session import Guard
from zpkt.ableton_live.transport import McpResult, MockTransport


class FakeExportDialog:
    """Plays export_audio.applescript: per try, write the file or not, then succeed or fail."""

    def __init__(self, monkeypatch, tries, dialogs=()):
        self.tries, self.dialogs, self.calls = list(tries), list(dialogs), []
        self.selected, self.closed, self.parked = [], 0, 0
        monkeypatch.setattr(ui, "osa_file", self.osa_file)
        monkeypatch.setattr(ui, "dialogs", lambda: self.dialogs.pop(0) if self.dialogs else 0)
        monkeypatch.setattr(ui, "close_dialogs", self.close)
        monkeypatch.setattr(ui, "park_cursor", self.park)
        monkeypatch.setattr(timeops, "select", lambda client, start, length: self.selected.append((start, length)))
        monkeypatch.setattr(render.time, "sleep", lambda s: None)
        monkeypatch.setattr(session.time, "sleep", lambda s: None)
        self.log: list[str] = []  # what Live's log says since the export began (never this Mac's own log)
        self.keys: list[str] = []
        monkeypatch.setattr(rig, "log_size", lambda: 0)
        monkeypatch.setattr(rig, "log_since", lambda offset=None: self.log)
        monkeypatch.setattr(rig, "press", self.keys.append)

    def osa_file(self, path, *args, timeout):
        self.calls.append((path, args))
        writes, fails = self.tries.pop(0)
        if writes:
            Path(args[0]).write_bytes(b"RIFF")
        if fails:
            raise ui.UiError('System Events got an error: Can\'t get window "Export Audio/Video" (-1728)')
        return args[0]

    def close(self):
        self.closed += 1

    def park(self):
        self.parked += 1


def test_export_selects_the_range_runs_the_script_and_parks(monkeypatch, tmp_path):
    fake = FakeExportDialog(monkeypatch, [(True, False)], dialogs=[1, 1, 0])
    out = tmp_path / "renders" / "all.wav"
    assert render.export(MockTransport(), out, 0.0, 40.0) == [out]
    assert fake.selected == [(0.0, 40.0)]
    assert fake.calls == [(render.SCRIPT, (str(out), "WAV", "32", "44100", "0", "Main", "-1"))]
    assert fake.parked == 1 and render.SCRIPT.exists()


def test_an_export_refused_while_samples_decode_is_answered_and_asked_again(monkeypatch, tmp_path):
    fake = FakeExportDialog(monkeypatch, [(False, True), (False, True), (True, False)], dialogs=[1, 1, 0])
    fake.log.append("info: Exception: Some samples are not ready yet, as they are still decoding. Operation cancelled.")
    out = tmp_path / "all.wav"
    assert render.export(MockTransport(), out, tries=1) == [out]  # the waits are not tries
    assert fake.keys == ["return", "return"] and len(fake.calls) == 3


def test_without_a_range_live_keeps_its_own(monkeypatch, tmp_path):
    fake = FakeExportDialog(monkeypatch, [(True, False)])
    render.export(MockTransport(), tmp_path / "desk.aif", bits=24)
    assert fake.selected == [] and fake.calls[0][1][1:3] == ("AIFF", "24")


def test_a_script_error_after_the_file_landed_is_a_success(monkeypatch, tmp_path, rig):
    FakeExportDialog(monkeypatch, [(True, True)], dialogs=[1, 0])
    assert render.export(MockTransport(), tmp_path / "all.wav", 0.0, 8.0) == [tmp_path / "all.wav"]
    row = json.loads((rig.data_dir / "bench.jsonl").read_text())
    assert row["step"] == "export_script_error_files_ok" and row["files"] == 1


def test_retries_only_when_nothing_was_written(monkeypatch, tmp_path):
    fake = FakeExportDialog(monkeypatch, [(False, True), (True, False)])
    assert render.export(MockTransport(), tmp_path / "all.wav", 0.0, 8.0) == [tmp_path / "all.wav"]
    assert fake.closed == 1 and len(fake.calls) == 2 and len(fake.selected) == 2


def test_the_quick_pace_is_for_the_first_try_only(monkeypatch, tmp_path):
    fake = FakeExportDialog(monkeypatch, [(False, True), (True, False)])
    out = tmp_path / "all.wav"
    assert render.export(MockTransport(), out, 0.0, 8.0, pace="quick") == [out]
    steady = (str(out), "WAV", "32", "44100", "0", "Main", "-1")
    assert [args for _script, args in fake.calls] == [(*steady, "quick"), steady]  # it gave up: the next is steady
    with pytest.raises(ValueError, match="steady or quick"):
        render.export(MockTransport(), tmp_path / "other.wav", pace="fast")


def test_a_range_as_the_export_dialogs_fields_read_it():
    assert render.dialog_range(0.0, 192.0) == "1,1,1,48,0,0"  # the whole of a 48-bar song
    assert render.dialog_range(32.0, 64.0) == "9,1,1,16,0,0"
    assert render.dialog_range(5.25, 2.5) == "2,2,2,0,2,2"  # bar 2 beat 2, the second sixteenth; 2 beats 2 sixteenths
    assert render.dialog_range(6.0, 9.0, 3, 4) == "3,1,1,3,0,0"  # three quarters to the bar
    assert render.dialog_range(0.0, 1 / 3) is None  # off the sixteenth grid: the fields cannot say it
    assert render.dialog_range(0.0, 12.0, 6, 8) is None  # a bar in eighths


def test_a_range_the_sets_file_stores_is_checked_in_the_dialog_and_not_selected(monkeypatch, tmp_path):
    four_four = McpResult(status="ok", result=[4, 4])
    fake = FakeExportDialog(monkeypatch, [(True, False)])
    out = tmp_path / "all.wav"
    assert render.export(MockTransport([four_four]), out, 32.0, 64.0, pace="quick", stored=True) == [out]
    plain = (str(out), "WAV", "32", "44100", "0", "Main", "-1")
    assert fake.selected == [] and [args for _script, args in fake.calls] == [(*plain, "quick", "9,1,1,16,0,0")]

    class Differs(FakeExportDialog):  # the dialog offers another range: the script exports nothing and says so
        def osa_file(self, path, *args, timeout):
            if len(args) == 9:
                self.calls.append((path, args))
                raise ui.UiError("range: the dialog offers 1,1,1,48,0,0, not 9,1,1,16,0,0")
            return super().osa_file(path, *args, timeout=timeout)

    fake = Differs(monkeypatch, [(True, False)])
    out = tmp_path / "again.wav"
    assert render.export(MockTransport([four_four]), out, 32.0, 64.0, pace="quick", stored=True) == [out]
    assert fake.selected == [(32.0, 64.0)]  # the next try selects the range, as an export always did
    assert [len(args) for _script, args in fake.calls] == [9, 7]

    fake = FakeExportDialog(monkeypatch, [(True, False)])  # a range the fields cannot say is selected at once
    out = tmp_path / "odd.wav"
    assert render.export(MockTransport([four_four]), out, 0.0, 1 / 3, stored=True) == [out]
    assert fake.selected == [(0.0, 1 / 3)] and len(fake.calls[0][1]) == 7
    with pytest.raises(ValueError, match="stored"):
        render.export(MockTransport(), tmp_path / "none.wav", stored=True)


def test_a_quick_export_waits_until_lives_temporary_file_is_gone(monkeypatch, tmp_path):
    fake = FakeExportDialog(monkeypatch, [(True, False)])
    (tmp_path / "AbletonTmp-0007").write_bytes(b"old")  # left by an export long ago: not this one's
    os.utime(tmp_path / "AbletonTmp-0007", (1, 1))
    writing = tmp_path / "AbletonTmp-0000"
    writing.write_bytes(b"RIFF")
    looks = []

    def sleep(seconds):
        looks.append(seconds)
        if len(looks) == 3:
            writing.unlink()  # Live renamed it: the file is whole

    monkeypatch.setattr(render.time, "sleep", sleep)
    assert render.export(MockTransport(), tmp_path / "all.wav", pace="quick") == [tmp_path / "all.wav"]
    assert looks == [0.05, 0.05, 0.05] and len(fake.calls) == 1


def test_nothing_written_stops_and_still_parks(monkeypatch, tmp_path):
    fake = FakeExportDialog(monkeypatch, [(False, True), (False, True)])
    with pytest.raises(Guard, match="nothing written after 2 tries"):
        render.export(MockTransport(), tmp_path / "all.wav")
    assert fake.parked == 1


def test_a_dialog_left_open_stops(monkeypatch, tmp_path):
    FakeExportDialog(monkeypatch, [(False, True)], dialogs=[1])
    with pytest.raises(Guard, match="dialog stayed open"):
        render.export(MockTransport(), tmp_path / "all.wav")


def test_refuses_an_existing_target_and_bad_arguments(monkeypatch, tmp_path):
    fake = FakeExportDialog(monkeypatch, [])
    (tmp_path / "all Kick.wav").write_bytes(b"old")
    with pytest.raises(Guard, match="target not empty, all Kick.wav"):
        render.export(MockTransport(), tmp_path / "all.wav", mode="Kick")
    (tmp_path / "take.wav").write_bytes(b"old")
    with pytest.raises(Guard, match="target not empty, take.wav"):
        render.export(MockTransport(), tmp_path / "take.wav")
    with pytest.raises(ValueError, match="writes"):
        render.export(MockTransport(), tmp_path / "x.mp3")
    with pytest.raises(ValueError, match="both"):
        render.export(MockTransport(), tmp_path / "y.wav", 0.0)
    assert fake.calls == []


def test_only_the_exact_names_an_export_writes_count(monkeypatch, tmp_path):
    for name in ("allegro.wav", "all_old.wav", "all.aif", "all Kick.wav", "pattern_00.wav"):
        (tmp_path / name).write_bytes(b"old")
    fake = FakeExportDialog(monkeypatch, [(True, False)])
    assert render.export(MockTransport(), tmp_path / "all.wav", 0.0, 8.0) == [tmp_path / "all.wav"]
    assert len(fake.calls) == 1


def test_cli_export_puts_bare_names_in_the_renders_folder(monkeypatch, rig):
    seen = {}

    def export(client, out, start, length, **kw):
        seen.update(out=out, start=start, length=length, **kw)
        return [out]

    monkeypatch.setattr(render, "export", export)
    result = CliRunner().invoke(
        app, ["ableton_live", "export", "take.wav", "--start", "8", "--length", "32", "--bits", "24"]
    )
    assert result.exit_code == 0 and result.stdout.strip() == str(rig.renders_dir / "take.wav")
    assert seen == {
        "out": rig.renders_dir / "take.wav",
        "start": 8.0,
        "length": 32.0,
        "mode": "Main",
        "bits": 24,
        "sample_rate": 44100,
    }
    bad = CliRunner().invoke(app, ["ableton_live", "export", "take.wav", "--start", "8"])
    assert bad.exit_code == 2


class FakeRenderDialog(FakeExportDialog):
    """As FakeExportDialog, but the file it writes is audio: `seconds` at `level` (NaN for garbage)."""

    def __init__(self, monkeypatch, seconds, level=0.1):
        super().__init__(monkeypatch, [(True, False)])
        self.seconds, self.level = seconds, level

    def osa_file(self, path, *args, timeout):
        self.calls.append((path, args))
        sf.write(args[0], np.full((int(self.seconds * 44100), 2), self.level), 44100, subtype="FLOAT")
        return args[0]


def test_with_the_tempo_a_render_of_the_wrong_length_silence_or_nan_is_refused(monkeypatch, tmp_path):
    out = tmp_path / "ok.wav"
    FakeRenderDialog(monkeypatch, seconds=6.0)  # 16 beats at 160
    assert render.export(MockTransport(), out, 0.0, 16.0, tempo=160.0) == [out]
    for name, seconds, level, said in (
        ("short.wav", 5.0, 0.1, r"short\.wav: 5\.000 s long, expected 6\.000 s"),
        ("silent.wav", 6.0, 0.0, r"silent\.wav: silent"),
        ("nan.wav", 6.0, float("nan"), r"nan\.wav: has NaN"),
    ):
        FakeRenderDialog(monkeypatch, seconds=seconds, level=level)
        with pytest.raises(Guard, match=f"render refused: {said}"):
            render.export(MockTransport(), tmp_path / name, 0.0, 16.0, tempo=160.0)
        assert (tmp_path / name).exists()  # left for a person to look at
    FakeRenderDialog(monkeypatch, seconds=6.0, level=0.0)
    assert render.export(MockTransport(), tmp_path / "rest.wav", 0.0, 16.0, tempo=160.0, silent_ok=True)
    FakeRenderDialog(monkeypatch, seconds=6.0, level=0.0)  # one file per track: an empty track may be silent
    assert render.export(MockTransport(), tmp_path / "all.wav", 0.0, 16.0, tempo=160.0, mode="All Individual Tracks")
    FakeRenderDialog(monkeypatch, seconds=5.0)  # without the tempo the length is not known: not checked
    assert render.export(MockTransport(), tmp_path / "free.wav", 0.0, 16.0) == [tmp_path / "free.wav"]


def test_a_disk_too_full_refuses_the_export_before_the_dialog(monkeypatch, tmp_path):
    usage = shutil.disk_usage(tmp_path)
    free = {"bytes": 400 * 2**20}
    monkeypatch.setattr(sweep.shutil, "disk_usage", lambda p: usage._replace(free=free["bytes"]))
    fake = FakeExportDialog(monkeypatch, [(True, False)])
    with pytest.raises(Guard, match="only 400 MB is free.*needs 500 MB"):
        render.export(MockTransport(), tmp_path / "all.wav", 0.0, 16.0)
    assert fake.calls == [] and fake.parked == 0  # refused before the dialog
    # twice the render's size when that is more than the floor: an hour of 32-bit stereo is ~1.2 GB, 2.4 GB needed
    assert render.render_bytes(3600.0) == 3600 * 44100 * 2 * 4
    free["bytes"] = 2 * 2**30
    render.room_for(tmp_path, render.render_bytes(600.0))  # 600 s: ~404 MB needed, under the 2 GB free
    with pytest.raises(Guard, match="only 2.0 GB is free.*needs 2.4 GB"):
        render.room_for(tmp_path, render.render_bytes(3600.0))
    with pytest.raises(Guard, match="needs 2.4 GB"):
        render.export(MockTransport(), tmp_path / "long.wav", 0.0, 9600.0, tempo=160.0)
