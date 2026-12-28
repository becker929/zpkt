"""References for a song of its own (zpkt.app.references): names, the cut and the level, the folder, the settings, and
the monitor switch that bypasses all of Main for them."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.ableton_live import config, monitor_tracks
from zpkt.app import references as R
from zpkt.app import songs
from zpkt.app.bus import BadRequest
from zpkt.app.desk import Settings

SR = 48000


def tone(seconds: float, db: float = -20.0, hz: float = 220.0, sr: int = SR) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    x = (10 ** (db / 20) * np.sin(2 * np.pi * hz * t)).astype(np.float32)
    return np.stack([x, x], axis=1)


def write(path: Path, x: np.ndarray, sr: int = SR) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), x, sr, subtype="PCM_24")
    return path


def test_upload_names_keep_a_plain_name_and_refuse_what_is_not_audio() -> None:
    assert R.upload_name("Some Track (Original Mix).wav") == "Some Track (Original Mix).wav"
    assert R.upload_name("../../etc/passwd.wav") == "passwd.wav"
    assert R.upload_name("C:\\Users\\x\\Track.FLAC") == "Track.flac"
    for bad in ("song.als", "noext", "", ".wav", "../.wav", "///"):
        with pytest.raises(BadRequest):
            R.upload_name(bad)


def test_library_files_are_plain_names_of_audio_in_the_library() -> None:
    write(R.library_dir() / "a.wav", tone(2))
    assert R.library_file("a.wav").name == "a.wav"
    for bad in ("../a.wav", "/etc/hosts", ".a.wav", "a.txt", "missing.wav", "", "a\0.wav"):
        with pytest.raises(BadRequest):
            R.library_file(bad)
    with pytest.raises(BadRequest):
        R.library_file(None)  # type: ignore[arg-type]


def test_ids_fill_the_first_gap() -> None:
    assert R.next_id([]) == "C1"
    assert R.next_id(["C1", "C3"]) == "C2"
    assert R.next_id(("C1", "C2")) == "C3"


def test_the_cut_is_the_loudest_thirty_seconds() -> None:
    x = np.concatenate([tone(40, -40), tone(30, -10), tone(20, -40)])
    a, b = R.loudest_cut(x, SR)
    assert a == 40 * SR and b - a == 30 * SR
    short = tone(12)
    assert R.loudest_cut(short, SR) == (0, len(short))


def test_matched_is_at_minus_14_unless_the_peak_says_quieter() -> None:
    y, _ = R.matched(tone(10, -30), SR)
    assert R.loudness(y, SR) == pytest.approx(-14.0, abs=0.1)
    # a square-ish, crushed signal: -14 LUFS would put its peak over -1 dBFS, so it stays under the ceiling
    spiky = tone(10, -40)
    spiky[:: SR // 4] = 0.9
    y, _ = R.matched(spiky, SR)
    assert R.peak_db(y) <= R.PEAK_CEILING_DB + 1e-3
    with pytest.raises(BadRequest):
        R.matched(np.zeros((SR * 5, 2), dtype=np.float32), SR)


def test_prepare_writes_the_cut_and_an_analysis_entry(tmp_path: Path) -> None:
    src = write(tmp_path / "in" / "Track.wav", np.concatenate([tone(5, -30), tone(35, -12)]))
    info = R.prepare(src, tmp_path / "out", "C1")
    wav = tmp_path / "out" / "C1.wav"
    assert sf.info(str(wav)).duration == pytest.approx(30.0, abs=0.01)
    assert info["id"] == "C1" and info["label"] == "Track" and info["kind"] == "ref"
    assert info["sections"]["drop"]["lufs"] == pytest.approx(-14.0, abs=0.2)
    R.write_analysis(tmp_path / "out", {"C1": info})
    assert set(R.read_analysis(tmp_path / "out")["sources"]) == {"C1"}


def test_mono_and_short_files_are_taken_and_silence_and_noise_are_not(tmp_path: Path) -> None:
    mono = tone(3)[:, :1]
    info = R.prepare(write(tmp_path / "m.wav", mono), tmp_path / "o", "C1")
    assert info["duration_s"] == pytest.approx(3.0, abs=0.01)
    with pytest.raises(BadRequest):
        R.prepare(write(tmp_path / "tiny.wav", tone(0.5)), tmp_path / "o", "C2")
    with pytest.raises(BadRequest):
        R.prepare(write(tmp_path / "s.wav", np.zeros((SR * 3, 2), np.float32)), tmp_path / "o", "C2")
    junk = tmp_path / "junk.wav"
    junk.write_bytes(b"RIFF....not a wave at all")
    with pytest.raises(BadRequest):
        R.prepare(junk, tmp_path / "o", "C2")


def test_a_broken_analysis_file_reads_as_none() -> None:
    folder = R.song_dir("song_x")
    folder.mkdir(parents=True)
    for text in ("", "[]", '{"sources": []}', "{not json"):
        (folder / "analysis.json").write_text(text)
        assert R.read_analysis(folder) == {"sources": {}}


def test_song_dir_refuses_names_that_leave_the_folder() -> None:
    for bad in ("", "../x", "a/b", ".hidden"):
        with pytest.raises(BadRequest):
            R.song_dir(bad)


def test_save_upload_names_and_checks_what_it_keeps() -> None:
    buf = io.BytesIO()
    sf.write(buf, tone(2), SR, format="WAV", subtype="PCM_16")
    data = buf.getvalue()
    a = R.save_upload("Tune.wav", io.BytesIO(data).read, len(data))
    b = R.save_upload("Tune.wav", io.BytesIO(data).read, len(data))
    assert (a, b) == ("Tune.wav", "Tune (2).wav")
    with pytest.raises(BadRequest):
        R.save_upload("short.wav", io.BytesIO(data[:10]).read, len(data))  # ended early
    with pytest.raises(BadRequest):
        R.save_upload("text.wav", io.BytesIO(b"hello").read, 5)  # not audio
    with pytest.raises(BadRequest):
        R.save_upload("big.wav", io.BytesIO(b"").read, R.MAX_UPLOAD + 1)
    assert sorted(p.name for p in R.library_dir().iterdir()) == ["Tune (2).wav", "Tune.wav"]  # no leftovers


def settings(tmp_path: Path, name: str = "HW002_home") -> Settings:
    return Settings(
        set_name=name,
        viz_dir=tmp_path / "viz",
        http_port=1,
        udp_port=2,
        meter_port=3,
        live_port=None,
        history_dir=tmp_path / "h",
        checkpoints_dir=tmp_path / "c" / name,
        surfaces_dir=tmp_path / "s" / name,
        pages_dir=tmp_path / "p" / name,
        align_beat=64.0,
        references=("C1", "C2", "C3", "C4"),
        reference_grids={"C1": (155.0, 19.0)},
    )


def test_a_song_of_its_own_has_its_own_references_and_the_desk_gets_its_back(tmp_path: Path) -> None:
    songs.remember("song_night", "Night", desk=False)
    folder = R.song_dir("song_night")
    R.write_analysis(folder, {"C2": {"id": "C2"}, "C1": {"id": "C1"}, "A": {"id": "A"}})
    home = settings(tmp_path)
    own = home.for_song("song_night")
    assert own.viz_dir == folder and own.align_beat == 0.0
    assert own.references == ("C1", "C2") and own.reference_grids == {}
    back = own.for_song("HW002_home")
    assert back.viz_dir == home.viz_dir and back.align_beat == 64.0
    assert back.references == home.references and back.reference_grids == home.reference_grids
    assert own.for_song("song_other").references == ()


def run_switch(main: list[str], main_all: bool, slot: str, saved: Any = None) -> tuple[dict[str, Any], list[Any]]:
    """switch_code run against a little fake of Live's song (no Live)."""

    def device(name: str) -> Any:
        return SimpleNamespace(name=name, parameters=[SimpleNamespace(value=1.0)])

    def track(name: str) -> Any:
        volume = SimpleNamespace(
            value=0.85, min=0.0, max=1.0, is_quantized=False, str_for_value=lambda v: "%.2f dB" % (60 * v - 50)
        )
        mixer = SimpleNamespace(volume=volume)
        return SimpleNamespace(name=name, solo=False, mute=True, mixer_device=mixer)

    devs = [device(n) for n in main]
    song = SimpleNamespace(
        tracks=[track("Kick"), track("mon C1")],
        return_tracks=[],
        master_track=SimpleNamespace(devices=devs),
    )
    code = monitor_tracks.switch_code(slot, "C1", 0.0, saved, None, main_all)
    scope: dict[str, Any] = {"song": song}
    exec(compile(code, "switch", "exec"), scope)
    return scope["result"], devs


def test_a_song_of_its_own_bypasses_all_of_main_but_the_meters_and_puts_it_back() -> None:
    main = ["Glue Compressor", "Limiter", "Limiter", "zpkt desk meter", "zpkt listen"]
    out, devs = run_switch(main, True, "C")
    assert [d.parameters[0].value for d in devs] == [0.0, 0.0, 0.0, 1.0, 1.0]
    assert set(out["main_saved"]) == {"0 Glue Compressor", "1 Limiter", "2 Limiter"}
    out["main_saved"]["2 Limiter"] = 0.0  # it was off before: it stays off
    back, devs = run_switch(main, True, "W", out["main_saved"])
    assert back == {"main_saved": None}
    assert [d.parameters[0].value for d in devs] == [1.0, 1.0, 0.0, 1.0, 1.0]


def test_hw002_still_bypasses_only_the_desk_devices() -> None:
    out, devs = run_switch(["desk Glue", "Limiter"], False, "C")
    assert [d.parameters[0].value for d in devs] == [0.0, 1.0]
    assert out["main_saved"] == {"desk Glue": 1.0}


def test_reference_commands_refuse_hw002_and_unknown_ids(tmp_path: Path) -> None:
    desk = SimpleNamespace(desk_song=True, settings=settings(tmp_path))
    cmd = SimpleNamespace(args={"file": "x.wav"})
    with pytest.raises(BadRequest):
        R.reference_add(desk, cmd)  # type: ignore[arg-type]
    own = SimpleNamespace(
        desk_song=False,
        settings=settings(tmp_path).for_song("song_y"),
        monitor_choice=lambda: {"slot": "W", "ref": "C1"},
    )
    for bad in ({"id": "C9"}, {"id": None}, {"id": ["C1"]}, {}):
        with pytest.raises(BadRequest):
            R.reference_use(own, SimpleNamespace(args=bad))  # type: ignore[arg-type]
        with pytest.raises(BadRequest):
            R.reference_remove(own, SimpleNamespace(args=bad))  # type: ignore[arg-type]


def test_the_library_lists_audio_only() -> None:
    write(R.library_dir() / "b.wav", tone(2))
    write(R.library_dir() / "a.wav", tone(1))
    (R.library_dir() / "notes.txt").write_text("x")
    (R.library_dir() / ".hidden.wav").write_bytes(b"")
    rows = R.library()
    assert [r["file"] for r in rows] == ["a.wav", "b.wav"]
    assert rows[0]["seconds"] == pytest.approx(1.0)
    assert config.rig().sets_dir.parent / "references" == R.library_dir()


def http(rig: Any, path: str, data: bytes, headers: dict[str, str]) -> tuple[int, Any]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(rig.url + path, data=data, method="POST", headers={"Origin": rig.url, **headers})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def command(rig: Any, kind: str, args: dict[str, Any]) -> tuple[int, Any]:
    body = json.dumps({"kind": kind, "args": args}).encode()
    return http(rig, "/api/command", body, {"Content-Type": "application/json"})


def test_upload_add_hear_and_remove_on_a_song_of_its_own(rig: Any) -> None:
    songs.remember("song_refs", "Refs", desk=False)
    rig.desk.use_song("song_refs")
    buf = io.BytesIO()
    sf.write(buf, np.concatenate([tone(4, -30), tone(31, -15)]), SR, format="WAV", subtype="PCM_16")
    code, out = http(rig, "/api/references/upload?name=My%20Ref.wav", buf.getvalue(), {})
    assert code == 200 and out["file"] == "My Ref.wav"
    code, out = http(rig, "/api/references/upload?name=x.exe", b"MZ", {})
    assert code == 400
    code, out = http(rig, "/api/references/upload?name=x.wav", b"", {})
    assert code == 400
    code, out = command(rig, "reference.list", {})
    assert code == 200 and [x["file"] for x in out["library"]] == ["My Ref.wav"] and out["references"] == []
    code, out = command(rig, "reference.add", {"file": "My Ref.wav"})
    assert code == 200, out
    assert out["id"] == "C1" and [x["id"] for x in out["references"]] == ["C1"]
    assert "mon C1" in monitor_tracks.track_names(rig.desk.conn)
    assert set(rig.desk.page_state()["gains"]) == {"C1"}
    code, out = command(rig, "render.measure", {"file": "C1"})
    assert code == 200, out
    assert out["file"] == str(R.song_dir("song_refs") / "C1.wav") and out["what"] == "My Ref (C1)"
    code, out = command(rig, "monitor.hear", {"hearing": "ref"})
    assert code == 200, out
    code, out = command(rig, "reference.remove", {"id": "C1"})
    assert code == 200, out
    assert out["references"] == [] and rig.desk.page_state()["gains"] == {}
    assert "mon C1" not in monitor_tracks.track_names(rig.desk.conn)


def test_a_spectrum_of_any_length_from_the_shortest_up() -> None:
    for n in (8191, 8192, 8193, 12000, 16384, 40000):
        out = R.band_db(np.sin(np.arange(n) / 10.0), 8000)
        assert len(out) == len(R.CENTERS) and all(np.isfinite(out))
