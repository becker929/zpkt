"""zpkt.daw without Live and without plug-ins: the project, the plan, the render's own arithmetic and cache, the
verdicts, the trust file, the run records and the progress page."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.app.adapters import daw as daw_adapter
from zpkt.app.mounts import Request
from zpkt.daw import cli, edits, lacks, parts, plan, runs, trust, validate
from zpkt.daw.model import MAIN_ID, Project, ProjectError, fingerprint
from zpkt.daw.render import NeedsLive, Render, clip_frame, edge_fade, expand_notes, pan_gains

RATE = 44100
TEMPO = 120.0  # a beat is 22050 frames


def clip(file: Path, start: float, end: float, **more: Any) -> dict[str, Any]:
    return {
        "kind": "audio", "file": str(file), "start": start, "end": end, "from_s": 0.0, "to_s": 0.0, "gain": 1.0,
        "pitch": 0, "fade_in": 0, "fade_out": 0, "plain": True, **more,
    }  # fmt: skip


def track(ident: int, name: str, kind: str = "audio", **more: Any) -> dict[str, Any]:
    return {
        "id": ident, "name": name, "kind": kind, "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True,
        "sends": [], "clips": [], "devices": [], "xml": f"xml-{ident}", "flags": [], **more,
    }  # fmt: skip


def device(index: int, kind: str, name: str, **more: Any) -> dict[str, Any]:
    return {"index": index, "kind": kind, "name": name, "tag": name, "on": True, "automated": False,
            "xml": f"dev-{name}-{index}", **more}  # fmt: skip


@pytest.fixture
def project(tmp_path: Path) -> Project:
    ones = tmp_path / "ones.wav"
    sf.write(ones, np.ones((RATE, 2), dtype=np.float32), RATE, subtype="FLOAT")
    p = Project.new(tmp_path / "proj", "song", TEMPO)
    p.data["tracks"] = [
        track(1, "a", clips=[clip(ones, 1.0, 2.0)], volume=0.5),
        track(2, "b", clips=[clip(ones, 0.0, 1.0, edge_in=False, edge_out=False)]),
        track(MAIN_ID, "Main", "main", out="none"),
    ]
    p.save()
    return p


@pytest.fixture(autouse=True)
def all_trusted() -> Any:
    plan.use_trust(None)
    yield
    plan.use_trust(None)


def test_a_project_is_saved_and_loaded_with_its_blobs(project: Project) -> None:
    name = project.put(b"state")
    again = Project.load(project.dir)
    assert again.blob(name) == b"state"
    assert again.track("a")["volume"] == 0.5
    assert [t["name"] for t in again.feeders(again.main)] == ["a", "b"]
    assert again.end_beat() == 2.0


def test_a_fingerprint_follows_what_it_is_made_of() -> None:
    assert fingerprint("x", [1, 2.0], {"a": 1}) == fingerprint("x", [1, 2.0], {"a": 1})
    assert fingerprint("x", [1, 2.0], {"a": 1}) != fingerprint("x", [1, 2.0], {"a": 2})


def test_a_clip_edge_falls_on_the_next_whole_sample() -> None:
    assert clip_frame(1.0, 120.0, RATE) == 22050
    assert clip_frame(1.0, 153.0, RATE) == 17295  # 17294.1 frames: Live starts on the sample after


def test_the_edge_fade_is_four_milliseconds_and_rises_from_nothing() -> None:
    fade = edge_fade(RATE)
    assert len(fade) == 176 and fade[0] == 0.0
    assert np.all(np.diff(fade) >= 0) and 0.99 < fade[-1] < 1.0


def test_the_balance_is_unity_in_the_middle() -> None:
    assert pan_gains(0.0) == pytest.approx((1.0, 1.0))
    assert pan_gains(1.0) == pytest.approx((0.0, 2**0.5), abs=1e-9)


def test_main_is_the_tracks_placed_faded_and_summed(project: Project) -> None:
    done = Render(project, 0.0, 2.0, rate=RATE).run(["Main"])
    audio, rate = sf.read(done["files"]["Main"], dtype="float32")
    assert rate == RATE and len(audio) == RATE  # two beats at 120
    assert audio[1000, 0] == 1.0  # b, hard edges, at full level
    assert audio[22050, 0] == 0.0  # a begins with Live's fade
    assert audio[22050 + 5000, 0] == pytest.approx(0.5)  # a, behind its fader
    assert audio[-1, 0] < 0.01  # and ends with the fade
    assert done["counts"]["live"] == 0


def test_every_job_carries_a_beat_past_the_range_and_what_goes_out_is_cut_to_it(project: Project) -> None:
    from zpkt.daw.render import TAIL_BEATS, beats_to_frames

    render = Render(project, 0.0, 1.0, rate=RATE)  # track a's clip starts at beat 1: right after the range
    asked, tail = beats_to_frames(1.0, TEMPO, RATE), beats_to_frames(TAIL_BEATS, TEMPO, RATE)
    assert (render.asked_end, render.end, render.asked_frames, render.frames) == (1.0, 2.0, asked, asked + tail)
    done = render.run(["Main", "a"])
    held = render.load(done["fingerprints"]["a"])  # what a stage of Live's would be given: it goes on after the range
    assert held.shape[1] == asked + tail and np.abs(held[:, :asked]).max() == 0 and np.abs(held[:, asked:]).max() > 0
    assert render.heard(done["fingerprints"]["a"]).shape[1] == asked and render.heard(None).shape == (2, asked)
    for name in ("Main", "a"):  # the file somebody asked for is the range, named by it
        assert sf.info(done["files"][name]).frames == asked and "_0-1_" in done["files"][name].name
    assert Render(project, 0.0, 1.0, rate=RATE, tail=0.0).frames == asked  # a lab's probe carries none
    assert Render(project, rate=RATE).asked_end == project.end_beat()


def test_a_range_is_cut_out_of_the_whole_song_and_another_range_asks_for_nothing_new(project: Project) -> None:
    """Over the whole song a job's fingerprint does not know the range: what was made for one range serves the
    next, and the range is the same samples as that stretch of the whole."""
    whole = Render(project, 0.0, 2.0, rate=RATE).run(["Main"])
    first = Render(project, 1.0, 2.0, rate=RATE, whole=True)
    done = first.run(["Main"])
    audio, _rate = sf.read(done["files"]["Main"], dtype="float32")
    full, _rate = sf.read(whole["files"]["Main"], dtype="float32")
    assert len(audio) == RATE // 2 and np.array_equal(audio, full[RATE // 2 :])
    second = Render(project, 0.0, 1.0, rate=RATE, whole=True)
    again = second.run(["Main"])
    assert (
        again["fingerprints"]["Main"] == done["fingerprints"]["Main"]
        and again["counts"]["cached"] == again["counts"]["jobs"]
    )
    assert again["files"]["Main"] != done["files"]["Main"]  # each range its own file
    cold = Render(project, 1.0, 2.0, rate=RATE)
    assert cold.run(["Main"])["fingerprints"]["Main"] != done["fingerprints"]["Main"]
    project.track("a")["clips"][0]["end"] = 4000.0  # a set too long to be a song keeps its ranges apart
    assert not Render(project, 0.0, 2.0, rate=RATE, whole=True).whole


def test_a_second_render_comes_from_the_cache_and_an_edit_redoes_only_what_follows(project: Project) -> None:
    first = Render(project, 0.0, 2.0, rate=RATE).run(["Main"])
    again = Render(project, 0.0, 2.0, rate=RATE).run(["Main"])
    assert again["counts"]["cached"] == again["counts"]["jobs"] == first["counts"]["jobs"]
    assert again["fingerprints"] == first["fingerprints"]
    project.track("a")["volume"] = 0.25
    edited = Render(project, 0.0, 2.0, rate=RATE).run(["Main"])
    assert edited["fingerprints"] != first["fingerprints"]
    assert edited["counts"]["jobs"] - edited["counts"]["cached"] == 2  # a's fader and the sum; the clips are kept


def test_a_muted_track_is_left_out(project: Project) -> None:
    project.track("b")["on"] = False
    done = Render(project, 0.0, 2.0, rate=RATE).run(["Main"])
    audio, _ = sf.read(done["files"]["Main"], dtype="float32")
    assert not audio[: RATE // 2].any()


def test_what_a_song_lacks_is_named_by_track_and_device(project: Project) -> None:
    devices = [device(0, "live", "GlueCompressor"), device(1, "vst2", "LFOTool"), device(2, "live", "AutoFilter2")]
    project.track("a")["devices"] = devices
    project.track("b")["clips"][0]["plain"] = False
    with pytest.raises(NeedsLive) as stopped:
        Render(project, 0.0, 2.0, rate=RATE, merge=False).run(["Main"])
    assert stopped.value.missing["b"] == ["a stretched audio clip"]
    assert "Glue Compressor" in stopped.value.missing["a"] and "LFOTool" not in str(stopped.value)
    assert "cannot play 2 tracks" in str(stopped.value) and "substitutes.json" in str(stopped.value)
    assert "ableton" not in str(stopped.value).lower()


def test_the_plan_cuts_a_chain_where_the_owner_changes() -> None:
    t = track(1, "t", devices=[
        device(0, "live", "Eq8"), device(1, "vst2", "LFOTool"), device(2, "pass", "meter"),
        device(3, "vst3", "Serum 2"), device(4, "live", "Utility"), device(5, "vst2", "Off", on=False),
    ])  # fmt: skip
    assert [(s["by"], s["devices"]) for s in plan.stages(t)] == [("live", [0]), ("ours", [1, 3]), ("live", [4])]
    plan.use_trust({"LFOTool (vst2)"})  # Serum is not trusted: it goes to Live with what follows it
    assert [(s["by"], s["devices"]) for s in plan.stages(t)] == [("live", [0]), ("ours", [1]), ("live", [3, 4])]


def test_a_warped_clip_or_an_automated_plug_in_is_lives() -> None:
    t = track(1, "t", clips=[{"kind": "audio", "plain": False}])
    assert plan.source(t) == "live" and plan.stages(t)[0]["source"]
    assert not plan.hosted(device(0, "vst2", "LFOTool", automated=True))


def test_looped_midi_notes_are_played_out() -> None:
    notes = [[36, 0.0, 0.25, 100], [38, 1.0, 0.25, 90]]
    c = {"kind": "midi", "start": 4.0, "end": 8.0, "loop_start": 0.0, "loop_end": 2.0, "start_rel": 0.0,
         "loop_on": True, "notes": notes}  # fmt: skip
    played = expand_notes([c], 4.0, 8.0)
    assert [(n[0], n[1]) for n in played] == [(36, 0.0), (38, 1.0), (36, 2.0), (38, 3.0)]


def test_a_note_past_the_loops_end_is_never_heard_and_one_before_it_only_on_the_way_in() -> None:
    notes = [[36, 0.0, 0.25, 100], [38, 1.0, 0.25, 90], [40, 2.0, 0.25, 80], [41, 2.5, 0.25, 80]]
    c = {"kind": "midi", "start": 4.0, "end": 8.0, "loop_start": 1.0, "loop_end": 2.0, "start_rel": -1.0,
         "loop_on": True, "notes": notes}  # fmt: skip
    # the way in from clip beat 0, then the loop from 1 to 2 three times: the notes on 2 and 2.5 are behind its end
    assert [(n[0], n[1]) for n in expand_notes([c], 4.0, 8.0)] == [(36, 0.0), (38, 1.0), (38, 2.0), (38, 3.0)]
    once = {**c, "loop_on": False, "loop_start": 0.0, "start_rel": 0.0}
    assert [n[0] for n in expand_notes([once], 4.0, 8.0)] == [36, 38, 40, 41]  # not looped: all of it


def test_the_null_test_finds_the_same_a_shift_and_a_difference() -> None:
    rng = np.random.default_rng(1)
    ref = rng.standard_normal((2, 20000)).astype(np.float32) * 0.1
    assert validate.compare(ref, ref.copy())["verdict"] == "exact"
    shifted = np.roll(ref, 3, axis=1)
    assert validate.compare(ref, shifted)["shift"] != 0
    other = rng.standard_normal((2, 20000)).astype(np.float32) * 0.1
    assert validate.compare(ref, other)["verdict"] == "differs"
    assert validate.compare(np.zeros((2, 100), np.float32), np.zeros((2, 100), np.float32))["verdict"] == "exact"


def test_trust_takes_every_check_passing_and_a_person_can_overrule(tmp_path: Path) -> None:
    file = tmp_path / "trust.json"
    row = {"device": "LFOTool", "kind": "vst2", "track": "t", "index": 1, "start": 0.0, "end": 32.0}
    trust.update([{**row, "verdict": "exact"}], file)
    assert trust.trusted(file) == {"LFOTool (vst2)"}
    trust.update([{**row, "track": "u", "verdict": "differs"}], file)
    assert trust.trusted(file) == set() and trust.load(file)["LFOTool (vst2)"]["worst"] == "differs"
    trust.set_override("LFOTool (vst2)", True, file)
    assert trust.trusted(file) == {"LFOTool (vst2)"}
    trust.set_override("LFOTool (vst2)", None, file)
    assert trust.trusted(file) == set()


def test_a_run_is_written_down_and_a_failure_says_why(project: Project, tmp_path: Path) -> None:
    book = tmp_path / "projects.json"
    runs.register(project, book)
    assert runs.find("song", book).dir == project.dir
    with pytest.raises(KeyError, match="no project"):
        runs.find("other", book)
    with runs.Run(project, "render") as run:
        run.echo = False
        run.log("one")
        run.result(files=1)
    with pytest.raises(RuntimeError), runs.Run(project, "check") as run:
        run.echo = False
        raise RuntimeError("Live quit")
    by = {r["what"]: r for r in runs.recent(project)}
    assert by["render"]["state"] == "done" and by["render"]["result"] == {"files": 1}
    assert by["render"]["lines"][0].endswith("one")
    assert by["check"]["state"] == "failed" and "Live quit" in by["check"]["error"]


def test_a_project_on_an_unplugged_disk_is_back_in_the_list_when_the_disk_is(project: Project, tmp_path: Path) -> None:
    book, disk = tmp_path / "projects.json", tmp_path / "disk"
    disk.mkdir()
    (disk / "project.json").write_text("{}")
    book.write_text(json.dumps({"on the disk": str(disk)}))
    disk.rename(tmp_path / "unplugged")
    assert runs.projects(book) == {}
    runs.register(project, book)  # another project is imported meanwhile
    assert set(runs.projects(book)) == {"song"}
    (tmp_path / "unplugged").rename(disk)
    assert set(runs.projects(book)) == {"song", "on the disk"}
    assert [f.name for f in tmp_path.glob(".projects*")] == []


def test_a_run_whose_process_is_gone_reads_as_stopped(project: Project) -> None:
    run = runs.Run(project, "render")
    run.record["pid"] = 0
    run._write()
    assert runs.recent(project)[0]["state"] == "stopped"


def test_the_progress_page_reads_the_runs(project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runs, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(trust, "path", lambda: tmp_path / "home" / "trust.json")
    runs.register(project)
    with runs.Run(project, "render") as run:
        run.echo = False
    mount = daw_adapter.DawMount()

    def get(rest: str, method: str = "GET") -> Any:
        return mount.handle(Request(method, "/daw" + rest, rest, {}, lambda _n: None, None))

    state = json.loads(get("/state.json").body)
    assert state["projects"][0]["name"] == "song" and state["projects"][0]["runs"][0]["state"] == "done"
    assert state["projects"][0]["totals"]["tracks"] == 3
    assert b"zpkt daw" in get("/").body
    assert get("/", "POST").code == 405 and get("/other").code == 404


def test_the_progress_page_answers_json_a_browser_reads(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runs, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(trust, "path", lambda: tmp_path / "home" / "trust.json")
    runs.register(project)
    silence = float("-inf")  # the difference from Live is digital silence: Python writes it as -Infinity
    check = {"track": "a", "verdict": "exact", "residual_db": silence, "at": "2026-12-27 10:20"}
    (project.dir / validate.LEDGER).write_text(json.dumps({"a|0-32": check}, indent=1))
    assert validate.ledger(project)["a|0-32"]["residual_db"] == silence
    with runs.Run(project, "check") as run:
        run.echo = False
        run.result(tracks=[{"residual_fitted_db": silence, "residual_shifted_db": float("nan")}])
    request = Request("GET", "/daw/state.json", "/state.json", {}, lambda _n: None, None)
    body = daw_adapter.DawMount().handle(request).body

    def refuse(constant: str) -> None:
        raise ValueError(f"{constant} is not JSON")

    state = json.loads(body, parse_constant=refuse)["projects"][0]
    assert state["checks"] == [
        {"what": "a", "plugin": False, "song": False, "warm": False, "cold_db": None, "range": "0-32",
         "verdict": "exact", "residual_db": None, "at": "2026-12-27 10:20"}
    ]  # fmt: skip
    assert state["runs"][0]["result"] == {"tracks": [{"residual_fitted_db": None, "residual_shifted_db": None}]}


def test_the_command_line_reads_its_arguments() -> None:
    args = cli.parse_args(["render", "song", "--track", "a", "--track", "b", "--end", "32", "--no-live"])
    assert (args.track, args.start, args.end, args.no_live) == (["a", "b"], 0.0, 32.0, True)
    assert cli._door(args) is None and cli._door(cli.parse_args(["render", "song"])) is None  # Live is not asked
    assert (
        cli._door(cli.parse_args(["render", "song", "--ableton-live"])) is not None
    )  # unless the render is told to go
    assert cli.parse_args(["trust", "Serum 2 (vst3)", "--ours"]).ours


def test_two_clips_that_touch_are_crossfaded_before_the_seam(project: Project, tmp_path: Path) -> None:
    rise = tmp_path / "rise.wav"  # every sample its own value, so a sample says where in the file it came from
    sf.write(
        rise, np.repeat(np.linspace(0.1, 0.9, 2 * RATE, dtype=np.float32)[:, None], 2, axis=1), RATE, subtype="FLOAT"
    )
    ones = project.track("b")["clips"][0]["file"]
    project.track("a")["on"] = False
    fade = edge_fade(RATE)

    # A clip cut in two: the later half fades in from the file's own run-up while the earlier fades out.
    project.track("b")["clips"] = [clip(rise, 0.0, 1.0, to_s=0.5), clip(rise, 1.0, 2.0, from_s=0.5, to_s=1.0)]
    audio, _ = sf.read(Render(project, 0.0, 2.0, rate=RATE).run(["Main"])["files"]["Main"], dtype="float32")
    whole, _ = sf.read(rise, dtype="float32")
    assert np.abs(audio[200:43000, 0] - whole[200:43000, 0]).max() < 1e-6  # through the cut as if it were not there

    # The later clip starts at its file's first sample: a ramp up to that sample stands for the missing run-up.
    project.track("b")["clips"] = [clip(Path(ones), 0.0, 1.0), clip(Path(ones), 1.0, 2.0)]
    audio, _ = sf.read(Render(project, 0.0, 2.0, rate=RATE).run(["Main"])["files"]["Main"], dtype="float32")
    assert audio[0, 0] == 0.0  # the first clip fades in
    assert audio[22050, 0] == 1.0  # the second starts at full level
    assert audio[22050 - 88, 0] == pytest.approx((1 - fade[88]) + fade[88] * 88 / 176, abs=1e-6)
    assert audio[22050 - 1, 0] == pytest.approx((1 - fade[175]) + fade[175] * 175 / 176, abs=1e-6)

    # A render that stops at the seam still hears the later clip coming.
    project.track("b")["clips"] = [clip(Path(ones), 0.0, 1.0), clip(rise, 1.0, 2.0, from_s=0.5, to_s=1.0)]
    audio, _ = sf.read(Render(project, 0.0, 1.0, rate=RATE).run(["Main"])["files"]["Main"], dtype="float32")
    assert audio[22050 - 88, 0] == pytest.approx((1 - fade[88]) + fade[88] * whole[22050 - 88, 0], abs=1e-6)


def test_the_fade_out_begins_at_the_first_sample_after_the_exact_end_less_four_milliseconds(
    project: Project, tmp_path: Path
) -> None:
    ones = project.track("b")["clips"][0]["file"]
    project.data["tempo"] = 153.0  # 0.7 beats is 12105.88 samples: the clip ends between two samples
    project.track("b")["clips"] = [clip(Path(ones), 5.9, 6.6)]
    project.track("a")["on"] = False
    done = Render(project, 0.0, 8.0, rate=RATE).run(["Main"])
    audio, _ = sf.read(done["files"]["Main"], dtype="float32")
    first, last = clip_frame(5.9, 153.0, RATE), clip_frame(6.6, 153.0, RATE)
    assert last - first == 12106
    assert audio[last - 1, 0] == 0.0  # the fade is over one sample before the clip is
    assert audio[last - 178, 0] == 1.0 and audio[last - 176, 0] < 1.0

    project.data["tempo"] = 160.0  # 4.25 beats is 70284.375 samples: the file is read up to the sample before the end
    project.track("b")["clips"] = [clip(Path(ones), 0.0, 4.25, to_s=4.25 * 0.375)]
    long = tmp_path / "long.wav"
    sf.write(long, np.ones((2 * RATE, 2), dtype=np.float32), RATE, subtype="FLOAT")
    project.track("b")["clips"][0]["file"] = str(long)
    audio, _ = sf.read(Render(project, 0.0, 8.0, rate=RATE).run(["Main"])["files"]["Main"], dtype="float32")
    last = clip_frame(4.25, 160.0, RATE)
    assert last == 70285 and audio[last - 1, 0] == 0.0 and audio[last - 178, 0] == 1.0 and 0 < audio[last - 2, 0] < 0.01


def test_a_fader_at_its_bottom_is_silence(project: Project) -> None:
    project.track("b")["volume"] = 0.0003162277571  # -70 dB on Live's fader, which Live plays as nothing
    project.track("a")["on"] = False
    assert Render(project, 0.0, 2.0, rate=RATE).post(project.main) is None


def test_a_plug_in_of_ours_behind_a_stage_of_lives_is_given_to_live(project: Project) -> None:
    project.track("a")["devices"] = [device(0, "live", "Eq8"), device(1, "vst2", "LFOTool")]
    merged = Render(project, 0.0, 2.0, rate=RATE)
    merged.pre(project.track("a"))
    assert sorted(j["kind"] for j in merged.jobs.values()) == ["clips", "live"]  # and as one stage: one track
    assert next(j["devices"] for j in merged.jobs.values() if j["kind"] == "live") == [0, 1]
    apart = Render(project, 0.0, 2.0, rate=RATE, merge=False)
    apart.pre(project.track("a"))
    assert sorted(j["kind"] for j in apart.jobs.values()) == ["clips", "live", "ours"]


def test_one_trip_to_live_takes_every_stage_it_can_wire_together(project: Project) -> None:
    project.track("a")["devices"] = [device(0, "live", "Eq8")]
    project.main["devices"] = [device(0, "live", "Limiter")]
    render = Render(project, 0.0, 2.0, rate=RATE)
    order = render.needed([render.post(project.main)])
    for fp in order:
        if render.jobs[fp]["kind"] == "clips":
            render._light(render.jobs[fp])
    todo = [fp for fp in order if not render.path(fp).exists()]
    assert sorted(j["track_name"] for j in render._wave(todo)) == ["Main", "a"]  # Main hears a through Live


def test_fresh_takes_nothing_from_the_cache(project: Project) -> None:
    first = Render(project, 0.0, 2.0, rate=RATE).run(["Main"])
    again = Render(project, 0.0, 2.0, rate=RATE, salt="now").run(["Main"])
    assert again["counts"]["cached"] == 0 and again["fingerprints"] != first["fingerprints"]


def test_only_an_audio_device_may_stand_on_an_audio_track() -> None:
    import xml.etree.ElementTree as ET

    from zpkt.daw import importer

    serum = ET.fromstring(
        "<PluginDevice><PluginDesc><Vst3PluginInfo><DeviceType Value='1'/></Vst3PluginInfo></PluginDesc></PluginDevice>"
    )
    reverb = ET.fromstring(
        "<PluginDevice><PluginDesc><Vst3PluginInfo><DeviceType Value='2'/></Vst3PluginInfo></PluginDesc></PluginDevice>"
    )
    assert importer.role(serum) == "instrument" and importer.role(reverb) == "audio"
    assert importer.role(ET.fromstring("<Operator/>")) == "instrument"
    assert importer.role(ET.fromstring("<MidiArpeggiator/>")) == "midi"
    assert importer.role(ET.fromstring("<Eq8/>")) == "audio"


def test_a_project_is_imported_again_when_its_set_has_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import gzip

    from zpkt.daw import cli, runs

    def write(tempo: int) -> None:
        xml = f"<Ableton><LiveSet><Tracks/><MainTrack><DeviceChain><Mixer><Tempo><Manual Value='{tempo}'/></Tempo></Mixer></DeviceChain></MainTrack></LiveSet></Ableton>"
        (tmp_path / "s.als").write_bytes(gzip.compress(xml.encode()))

    monkeypatch.setattr(runs, "home", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir()
    write(120)
    with pytest.raises(SystemExit):
        cli.main(["import", str(tmp_path / "s.als"), "--to", str(tmp_path / "p")])
    assert cli._current("s").tempo == 120
    write(140)
    assert cli._current("s").tempo == 140


def test_an_edit_changes_the_project_and_is_kept_in_it(project: Project) -> None:
    from zpkt.daw import edits

    project.save()
    edits.keep(project, ["a.volume=-6dB", "b.pan=-1", "b.on=off"])
    again = Project.load(project.dir)
    assert again.track("a")["volume"] == pytest.approx(0.501187)
    assert again.track("b")["pan"] == -1.0 and again.track("b")["on"] is False
    assert again.data["edits"] == ["a.volume=-6dB", "b.pan=-1", "b.on=off"]
    with pytest.raises(RuntimeError):
        edits.change(project, "nobody.volume=1")
    with pytest.raises(RuntimeError):
        edits.change(project, "a.colour=red")


def test_variants_share_one_run_and_what_they_have_in_common(project: Project) -> None:
    from zpkt.daw import edits

    render = Render(project, 0.0, 2.0, rate=RATE)
    wanted = edits.variants(["a.volume=0.25,0.125"], ["as is"])
    assert [label for label, _ in wanted] == ["as is", "a.volume=0.25", "a.volume=0.125"]
    forks = [render.fork(edits.apply(project, lines)) for _label, lines in wanted]
    made = [fork.post(fork.project.main) for fork in forks]
    assert len(set(made)) == 3 and project.track("a")["volume"] == 0.5  # the project itself is untouched
    done = render.run([], extra=[fp for fp in made if fp])
    clips = [j for j in render.jobs.values() if j["kind"] == "clips"]
    assert len(clips) == 2 and done["counts"]["jobs"] == 2 + 3 + 3  # two clips once, three faders, three sums
    levels = [float(np.abs(render.load(fp)).sum()) for fp in made if fp]
    assert levels[0] > levels[1] > levels[2]


def test_a_check_of_silence_earns_no_trust(tmp_path: Path) -> None:
    silent = np.zeros((2, 100), dtype=np.float32)
    result = validate.compare(silent, silent)
    assert validate.judge(result, result) == "silent"
    row = {"device": "Verb", "kind": "vst3", "track": "a", "index": 0, "start": 0.0, "end": 4.0, "verdict": "silent"}
    book = trust.update([row], tmp_path / "trust.json")
    assert book["Verb (vst3)"]["ours"] is False and book["Verb (vst3)"]["worst"] == "unchecked"
    book = trust.update([{**row, "track": "b", "verdict": "exact"}], tmp_path / "trust.json")
    assert book["Verb (vst3)"]["ours"] is True


def test_patch_sets_are_named_after_their_folder(tmp_path: Path) -> None:
    from zpkt.daw import livepatch

    here, there = livepatch.patch_names(tmp_path / "a"), livepatch.patch_names(tmp_path / "b")
    assert len({*here, *there}) == 4 and all(livepatch.is_patch(n) for n in (*here, *there))
    assert not livepatch.is_patch("song_x") and not livepatch.is_patch(None)


def test_a_copied_track_keeps_pointing_at_itself() -> None:
    import xml.etree.ElementTree as ET

    from zpkt.daw import livepatch

    track = ET.fromstring(
        "<MidiTrack Id='1'><A><Target Value='AudioOut/Track.1/DeviceIn.0.R0,ChainIn'/></A>"
        "<B><Target Value='AudioIn/Track.12/PostFxOut'/></B><C><Target Value='AudioOut/Main'/></C></MidiTrack>"
    )
    builder = object.__new__(livepatch.Builder)
    builder.next_id, builder.next_track = 5000, 1003
    assert builder._fresh(track) == "1003"
    values = [e.get("Value") for e in track.iter("Target")]
    assert values == ["AudioOut/Track.1003/DeviceIn.0.R0,ChainIn", "AudioIn/Track.12/PostFxOut", "AudioOut/Main"]


def test_a_patch_set_stores_its_range_as_its_time_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import xml.etree.ElementTree as ET
    from types import SimpleNamespace

    from zpkt.daw import livepatch

    root = ET.fromstring(  # as the song's file left it: the whole song selected
        "<Ableton><LiveSet><NextPointeeId Value='7'/><TimeSelection><AnchorTime Value='0'/>"
        "<OtherTime Value='192'/></TimeSelection></LiveSet></Ableton>"
    )
    saved: list[Path] = []
    monkeypatch.setattr(livepatch.als, "save", lambda _tree, path, overwrite: saved.append(path))
    builder = object.__new__(livepatch.Builder)
    builder.root, builder.tree, builder.live = root, ET.ElementTree(root), root.find("LiveSet")
    builder.next_id, builder.render = 40, SimpleNamespace(start=32.0, end=96.5)  # type: ignore[assignment]
    builder.save(tmp_path / "p.als")
    # A set just opened offers its export dialog the selection its file stores: the door selects nothing.
    stored = [e.get("Value") for e in root.iter() if e.tag in ("AnchorTime", "OtherTime")]
    assert stored == ["32", "96.5"] and saved == [tmp_path / "p.als"]


def test_a_file_of_the_cache_is_played_to_live_only_where_it_holds_sound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the song has nothing playing into a stage, Live's devices rest. A clip of digital silence is not
    nothing to them, so the clips that stand for a cached file leave the silent blocks out, and each starts where
    the song's own clip starts: on that sample Live wakes the stage's devices."""
    import xml.etree.ElementTree as ET
    from types import SimpleNamespace

    from zpkt.daw import livepatch

    block, rate, tempo = livepatch.GAP_BLOCK, 44100, 120.0
    audio = np.zeros((2, 20 * block), dtype=np.float32)
    audio[0, 3 * block + 7] = 0.5  # one sample in block 3,
    audio[:, 4 * block : 5 * block] = 0.1  # all of block 4,
    audio[1, 11 * block - 1] = -0.2  # and the last sample of block 10
    file = tmp_path / "f.wav"
    sf.write(file, audio.T, rate, subtype="FLOAT")
    builder = object.__new__(livepatch.Builder)
    builder.render = SimpleNamespace(  # type: ignore[assignment]
        start=8.0, end=8.0 + 20 * block / (60.0 / tempo * rate), frames=20 * block, rate=rate, tempo=tempo,
        load=lambda _fp: audio, playing=lambda _fp: playing,
    )  # fmt: skip
    # The song's clips: one that starts two samples before the first sound, one that ended before the last.
    playing = [(3 * block + 5, 6 * block), (8 * block, 9 * block)]
    spans = [(3 * block + 5, 5 * block), (11 * block - 1, 11 * block)]
    builder.clip = ET.parse(Path(livepatch.__file__).with_name("static") / "model.xml").getroot().find("AudioClip")
    monkeypatch.setattr(livepatch.Builder, "_wav", lambda _self, _fp: file)
    assert builder._sounding("x") == spans  # the clip's first sample; sound no clip explains, its own first
    clips = builder._audio_clips("x")
    assert [c.get("Id") for c in clips] == ["0", "1"]
    per_beat = 60.0 / tempo * rate
    for clip, (first, after) in zip(clips, spans, strict=True):
        start, end = float(clip.get("Time") or 0), float(clip.find("CurrentEnd").get("Value"))  # type: ignore[union-attr]
        # Live starts a clip on the first whole sample at or after its beat and ends it on the sample before its end.
        assert int(np.ceil((start - 8.0) * per_beat)) == first and int(np.ceil((end - 8.0) * per_beat)) == after
        assert float(clip.find("Loop/LoopStart").get("Value")) == first / rate  # type: ignore[union-attr]
        assert float(clip.find("Loop/LoopEnd").get("Value")) == after / rate  # type: ignore[union-attr]
        assert clip.find("Fades/FadeInLength").get("Value") == "0"  # type: ignore[union-attr]
    playing = [(0, 20 * block)]  # one clip of the song over all of it: a stretch never starts before the last ended
    assert builder._sounding("x") == [(0, 5 * block), (5 * block, 11 * block)]
    monkeypatch.setattr(livepatch, "STANDIN_GAPS", False)
    (whole,) = builder._audio_clips("x")
    assert float(whole.get("Time") or 0) == 8.0 and float(whole.find("Loop/LoopStart").get("Value")) == 0.0  # type: ignore[union-attr]
    audio[:] = 0.0
    monkeypatch.setattr(livepatch, "STANDIN_GAPS", True)
    assert builder._audio_clips("x") == []  # a silent file plays nothing


def test_a_job_knows_where_the_songs_clips_play_into_it(project: Project) -> None:
    """Track a plays over the second beat and b over the first: what each is heard through knows that, and what
    hears both (Main) hears one unbroken stretch. Past the range a job keeps its beat of tail."""
    half = RATE // 2  # a beat at 120
    render = Render(project, 0.0, 2.0, rate=RATE)
    a, b, main = (render.post(project.track(name)) for name in ("a", "b", "Main"))
    assert render.playing(a) == [(half, 2 * half)] and render.playing(b) == [(0, half)]
    assert render.playing(main) == [(0, 2 * half)]
    late = Render(project, 1.5, 2.0, rate=RATE)
    assert late.playing(late.post(project.track("a"))) == [(0, half // 2)]  # the clip began before the range
    assert late.post(project.track("b")) is None or late.playing(late.post(project.track("b"))) == []


def test_our_render_is_judged_among_several_takes_of_lives() -> None:
    rng = np.random.default_rng(3)
    dry = rng.standard_normal((2, RATE)).astype(np.float32) * 0.2

    def take(seed: int) -> np.ndarray:  # the same sound with a motion of its own: no two takes share their samples
        wobble = np.random.default_rng(seed).standard_normal((2, RATE)).astype(np.float32) * 0.05
        return dry + wobble

    takes = [take(1), take(2), take(3)]
    ours, itself = validate.among(take(9), takes, RATE)
    assert len(ours["to_takes"]) == 3 and len(itself["pairs"]) == 3  # each take of Live's, and each pair of them
    assert itself["residual_db"] == max(p["residual_db"] for p in itself["pairs"]) > validate.CLOSE_DB
    assert itself["band_max_db"] == max(p["band_max_db"] for p in itself["pairs"])  # Live at its furthest from Live
    assert itself["envelope"] == min(p["envelope"] for p in itself["pairs"])
    assert ours["band_max_db"] == float(np.median([t["band_max_db"] for t in ours["to_takes"]]))  # ours: the middle
    assert validate.judge(ours, itself).startswith("same sound")
    louder, itself = validate.among(take(9) * 2.0, takes, RATE)  # 6 dB up in every band: not the same sound
    assert validate.judge(louder, itself).startswith("differs")
    # A plug-in Live repeats to the sample is judged by the samples: one take of Live's that ours equals is enough.
    exact, itself = validate.among(takes[1], [takes[1], takes[1]], RATE)
    assert validate.judge(exact, itself) == "exact" and itself["residual_db"] == float("-inf")
    near, itself = validate.among(take(9), [takes[1], takes[1]], RATE)
    assert validate.judge(near, itself) == "differs"


def test_a_check_asks_live_for_as_many_takes_as_it_is_told_and_every_second_is_a_second_export(
    project: Project,
) -> None:
    project.data["tracks"][0]["devices"] = [device(0, "vst3", "d", path="/x.vst3", role="audio")]
    render = Render(project, 0.0, 2.0, rate=RATE)
    jobs = render.plugin_check(project.track("a"), 0, None, 3)
    assert list(jobs) == ["ours", "live", "live2", "live3"] and len(set(jobs.values())) == 4
    assert [render.jobs[jobs[k]]["take"] for k in ("live", "live2", "live3")] == [0, 1, 2]
    # Each take waits for the one before: another trip, so another load of Live's.
    assert jobs["live"] in render.jobs[jobs["live2"]]["deps"] and jobs["live2"] in render.jobs[jobs["live3"]]["deps"]
    assert list(render.plugin_check(project.track("a"), 0)) == ["ours", "live", "live2"]


def test_a_plugin_with_a_motion_of_its_own_gets_more_takes_before_it_is_called_different(
    project: Project, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Three takes say little about how far a plug-in's own motion carries it. Ours outside their spread is not
    yet a difference: Live is asked for five, and the ten pairs decide."""
    from zpkt.daw import trust

    monkeypatch.setattr(trust, "FILE", tmp_path / "trust.json", raising=False)
    monkeypatch.setattr(trust, "update", lambda _results: None)
    project.data["tracks"][0]["devices"] = [device(0, "vst3", "d", path="/x.vst3", role="audio")]
    dry = np.random.default_rng(3).standard_normal((2, 3 * RATE)).astype(np.float32) * 0.2
    levels = {"ours": 1.26, 0: 1.0, 1: 1.0, 2: 1.0, 3: 1.26, 4: 0.8}  # the motion: 2 dB up, 2 dB down

    def take(which: Any, frames: int) -> np.ndarray:
        wobble = np.random.default_rng(7 + list(levels).index(which)).standard_normal((2, frames)) * 0.02
        return (dry[:, :frames] * levels[which] + wobble).astype(np.float32)

    class Hosted(Render):  # our own render of the plug-in is there already: no plug-in is loaded in a test
        def plugin_check(self, *args: Any, **more: Any) -> dict[str, str]:
            jobs = super().plugin_check(*args, **more)
            if not self.have(jobs["ours"]):
                self.keep(jobs["ours"], take("ours", self.frames))
            return jobs

    asked: list[list[int]] = []

    class Door:
        def close(self) -> None:
            pass

        def run(self, jobs: list[dict[str, Any]], render: Render) -> None:
            asked.append([job["take"] for job in jobs])
            for job in jobs:
                render.keep(job["fp"], take(job["take"], render.frames))

    monkeypatch.setattr(validate, "Render", Hosted)
    (found,) = validate.plugins(project, ["a"], 0.0, 2.0, live=Door(), rate=RATE)["results"]
    assert asked == [[0], [1], [2], [3], [4]]  # three takes, and two more when ours lay outside them
    assert found["takes"] == 5 and len(found["live_itself"]["pairs"]) == 10
    assert found["verdict"].startswith("same sound")
    levels["ours"] = 4.0  # 12 dB up: outside twice the spread of five takes too (their furthest pair: 4 dB)
    asked.clear()
    (found,) = validate.plugins(project, ["a"], 0.0, 3.0, live=Door(), rate=RATE)["results"]
    assert len(asked) == 5 and found["takes"] == 5 and found["verdict"].startswith("differs")
    levels.update({"ours": 1.0, 3: 1.0, 4: 1.0})  # within three takes: no more are asked for
    asked.clear()
    (found,) = validate.plugins(project, ["a"], 0.0, 4.0, live=Door(), rate=RATE)["results"]
    assert asked == [[0], [1], [2]] and found["takes"] == 3 and found["verdict"].startswith("same sound")


def test_two_unrelated_takes_of_lives_are_judged_by_their_bands_alone() -> None:
    ours = {"residual_db": 4.5, "band_max_db": 0.19, "envelope": 0.52}
    assert validate.judge(ours, {"residual_db": 1.3, "band_max_db": 0.17, "envelope": 0.93}).startswith("same sound")
    assert validate.judge(ours, {"residual_db": -14.0, "band_max_db": 0.17, "envelope": 0.93}).startswith("differs")
    loud = {"residual_db": 2.9, "band_max_db": 7.5, "envelope": 1.0}
    assert validate.judge(loud, {"residual_db": 1.3, "band_max_db": 0.17, "envelope": 0.93}).startswith("differs")


def test_saving_the_set_again_does_not_change_a_fingerprint() -> None:
    from zpkt.daw import importer

    before = b'<PluginDevice Id="3"><VstPreset Id="541"><Buffer>abcd</Buffer></VstPreset><TakeCounter Value="5" /></PluginDevice>'
    after = b'<PluginDevice Id="3"><VstPreset Id="543"><Buffer>abcd</Buffer></VstPreset><TakeCounter Value="6" /></PluginDevice>'
    other = b'<PluginDevice Id="3"><VstPreset Id="541"><Buffer>abce</Buffer></VstPreset><TakeCounter Value="5" /></PluginDevice>'
    assert importer.stable(before) == importer.stable(after) != importer.stable(other)
    zipped = b'<ProcessorState>\n\t0100504B0304140008080800950C9B5D0000\n\t1111</ProcessorState><LastSelectedTimeableIndex Value="3" />'
    rezipped = b'<ProcessorState>\n\t0100504B03041400080808004E0C9B5D0000\n\t1111</ProcessorState><LastSelectedTimeableIndex Value="9" />'
    assert importer.stable(zipped) == importer.stable(rezipped) != importer.stable(zipped.replace(b"1111", b"1112"))


def test_the_sound_before_a_fader_is_kept_as_a_note(project: Project) -> None:
    project.track("a")["devices"] = [device(0, "live", "Eq8")]  # the stage is Live's; the track's fader is at 0.5

    class Door:
        def close(self) -> None:
            pass

        def run(self, jobs: list[dict[str, Any]], render: Render) -> None:
            for job in jobs:  # Live plays the stage with the fader on: its export is the sound after the fader
                after = next(fp for fp, j in render.jobs.items() if j["kind"] == "fader" and j["deps"] == [job["fp"]])
                render.keep(after, np.full((2, render.frames), 0.25, dtype=np.float32))
                render.link(job["fp"], after, 0.5, 0.5)

    render = Render(project, 0.0, 2.0, rate=RATE, live=Door())
    assert render.run(["Main"])["counts"]["live"] == 1
    stage = render.pre(project.track("a"))
    assert stage is not None and not render.path(stage).exists() and (render.cache / f"{stage}.link").exists()
    assert np.allclose(render.load(stage), 0.5)  # the sound after the fader, divided by the fader's gains


def test_sound_that_live_made_earlier_is_named(project: Project) -> None:
    class Door:
        def close(self) -> None:
            pass

        def run(self, jobs: list[dict[str, Any]], render: Render) -> None:
            for job in jobs:
                render.keep(job["fp"], np.full((2, render.frames), 0.25, dtype=np.float32))

    project.track("a")["devices"] = [device(0, "live", "GlueCompressor")]
    Render(project, 0.0, 2.0, rate=RATE, live=Door()).run(["Main"])
    later = Render(project, 0.0, 2.0, rate=RATE)  # no Live: the sound of before is in the cache
    done = later.run(["Main", "b"])
    assert lacks.borrowed(later, [done["fingerprints"]["Main"]]) == {"a": ["Glue Compressor"]}
    assert lacks.borrowed(later, [done["fingerprints"]["b"], None]) == {}


def test_without_live_every_plug_in_is_hosted_but_those_a_person_set_aside(project: Project) -> None:
    names = ("Checked", "New", "Refused")
    project.track("a")["devices"] = [device(i, "vst3", name) for i, name in enumerate(names)]
    trust.set_override("Checked (vst3)", True)
    trust.set_override("Refused (vst3)", False)
    assert plan.alone(project) == ["New (vst3)"]
    assert [plan.hosted(d) for d in project.track("a")["devices"]] == [True, True, False]
    assert parts._hostable(project.track("a")["devices"][2])
    assert not plan.hosted(project.track("a")["devices"][2])  # asking that changed nothing


def test_only_what_a_missing_goal_needs_is_made(project: Project) -> None:
    render = Render(project, 0.0, 2.0, rate=RATE)
    render.run(["Main"])
    clips = next(fp for fp, j in render.jobs.items() if j["kind"] == "clips" and j["track_name"] == "b")
    render.path(clips).unlink()  # what Main was made of is gone, Main itself is there
    again = Render(project, 0.0, 2.0, rate=RATE)
    done = again.run(["Main"])
    assert done["counts"]["cached"] == done["counts"]["jobs"] and not again.path(clips).exists()
    project.track("b")["volume"] = 0.5  # now Main has to be made again, and needs it
    edited = Render(project, 0.0, 2.0, rate=RATE)
    edited.run(["Main"])
    assert edited.path(clips).exists()


def test_a_fresh_run_leaves_nothing_in_the_cache_and_tidy_keeps_the_newest(project: Project) -> None:
    from zpkt.daw import tidy

    kept = Render(project, 0.0, 2.0, rate=RATE)
    kept.run(["Main"])
    before = sorted(f.name for f in kept.cache.iterdir())
    fresh = Render(project, 0.0, 2.0, rate=RATE, salt="once")
    fresh.run(["Main"])
    assert len(list(fresh.cache.iterdir())) > len(before)
    fresh.discard()
    assert sorted(f.name for f in kept.cache.iterdir()) == before
    for stamp in ("20260101-000000", "20260102-000000"):
        (project.dir / "refs" / stamp).mkdir(parents=True)
        (project.dir / "refs" / stamp / "Main.wav").write_bytes(b"x" * 10)
    (project.dir / "patch" / "123").mkdir(parents=True)
    (project.dir / "patch" / "123" / "x a.wav").write_bytes(b"x" * 10)
    done = tidy.tidy(project, cache_gb=0.0)
    assert [d.name for d in (project.dir / "refs").iterdir()] == ["20260102-000000"]
    assert not (project.dir / "patch" / "123").exists() and not list(kept.cache.iterdir())
    assert done["freed"]["patch"] == 10 and done["freed"]["refs"] == 10 and done["left"]["renders"] > 0


def test_what_was_not_used_for_the_longest_leaves_the_cache_first(tmp_path: Path) -> None:
    import os

    from zpkt.daw import tidy

    for age, name in enumerate(("old-live.wav", "ours-a.npy", "ours-b.npy", "new-live.wav")):
        (tmp_path / name).write_bytes(b"x" * 1000)
        os.utime(tmp_path / name, (1000 + age, 1000 + age))
    assert tidy._trim([tmp_path], 2500 / 1e9) == 2000  # the two oldest go, Live's or ours
    assert sorted(f.name for f in tmp_path.iterdir()) == ["new-live.wav", "ours-b.npy"]
    assert tidy._trim([tmp_path], 1500 / 1e9) == 1000 and [f.name for f in tmp_path.iterdir()] == ["new-live.wav"]


def test_a_file_that_gets_its_name_while_the_cache_is_trimmed_is_no_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from zpkt.daw import tidy

    (tmp_path / "a.npy").write_bytes(b"x" * 1000)
    (tmp_path / "b.2499-1.tmp.npy").write_bytes(b"x" * 1000)
    listed = list(os.scandir(tmp_path))
    (tmp_path / "b.2499-1.tmp.npy").rename(tmp_path / "b.npy")
    with monkeypatch.context() as patched:
        patched.setattr(os, "scandir", lambda _folder: listed)
        assert tidy._trim([tmp_path], 0.0) == 1000
    assert [f.name for f in tmp_path.iterdir()] == ["b.npy"]


def test_a_copy_of_a_set_finds_what_the_original_made_and_a_new_version_empties_the_cache(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from zpkt.daw import places

    monkeypatch.setattr(runs, "home", lambda: tmp_path / "home")
    places.set_fast(tmp_path / "fast")
    versions = {"Live": "12.4 (1)"}
    monkeypatch.setattr(places, "versions", lambda _project: versions)
    Render(project, 0.0, 2.0, rate=RATE).run(["Main"])
    copy = Project.new(tmp_path / "copy", "copy", TEMPO)
    copy.data["tracks"] = project.data["tracks"]
    copy.save()
    again = Render(copy, 0.0, 2.0, rate=RATE).run(["Main"])
    assert again["counts"]["cached"] == again["counts"]["jobs"] > 0  # all of it from the other project's cache
    assert places.current(copy) and any(places.cache(copy).iterdir())  # the same Live: the cache stays
    versions = {"Live": "12.5 (1)"}
    said: list[str] = []
    assert not places.current(copy, said.append) and not any(places.cache(copy).iterdir())
    assert said == ["cache emptied: Live changed version since it was filled"] and places.current(copy)
    assert any(places.cache(project).iterdir())  # the original's cache is its own
    # ... and what the old Live made there is not borrowed back: it is made again
    fresh = Render(copy, 0.0, 2.0, rate=RATE).run(["Main"])
    assert fresh["counts"]["cached"] == 0
    (places.cache(project).parent / "versions.json").unlink()  # nobody knows what filled it
    assert places.elsewhere(copy) == {}


def test_jobs_for_live_wait_in_one_line_and_go_in_one_trip(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from zpkt.daw import lab, queue

    monkeypatch.setattr(runs, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(runs, "find", lambda _name: project)
    trips = []

    def fake(_project: Project, cases: dict, out: Path, rate: int = 44100, inputs: dict | None = None) -> dict:
        if any("bad" in name for name in cases):
            raise RuntimeError("Live refused the set")
        trips.append(sorted(cases))
        return {name: out / f"x {name}.wav" for name in cases}

    monkeypatch.setattr(lab, "run", fake)
    a = queue.add(project, {"one": [], "two": []}, who="agent a")
    b = queue.add(project, {"one": []}, who="agent b")
    assert queue.result(a) is None and [j["who"] for j in queue.status()["waiting"]] == ["agent a", "agent b"]
    assert queue.step(lambda _line: None) == 2 and trips == [["q0_one", "q0_two", "q1_one"]]  # both jobs, one trip
    assert set(queue.wait(a, 1)["files"]) == {"one", "two"} and queue.wait(b, 1)["files"]["one"].endswith("q1_one.wav")
    c, d = queue.add(project, {"bad": []}), queue.add(project, {"fine": []})
    queue.step(lambda _line: None)  # the set fails: each job alone, and only the bad one hears why
    assert "Live refused" in queue.wait(c, 1)["error"] and "files" in queue.wait(d, 1) and not queue.waiting()
    with pytest.raises(ValueError, match="letters and digits"):
        queue.add(project, {"not a name": []})


def test_a_result_with_nan_is_refused(project: Project) -> None:
    render = Render(project, 0.0, 2.0, rate=RATE)
    render.run(["Main"])
    main = render.post(project.main)
    assert main is not None
    render.settle()
    bad = np.zeros((2, render.frames), dtype=np.float32)
    bad[0, 5] = np.nan
    np.save(render.path(main), bad)
    with pytest.raises(RuntimeError, match="NaN"):
        Render(project, 0.0, 2.0, rate=RATE).write("Main", main)


def test_a_song_check_has_every_stem_made_even_those_live_summed_on_its_way(project: Project) -> None:
    project.track("a")["devices"] = [device(0, "live", "Eq8")]
    project.main["devices"] = [device(0, "live", "Limiter")]

    class Door:
        def close(self) -> None:
            pass

        def run(self, jobs: list[dict[str, Any]], render: Render) -> None:
            for job in jobs:  # one trip does both stages; the sums between them stay inside Live
                render.keep(job["fp"], np.full((2, render.frames), 0.25, dtype=np.float32))

    render = Render(project, 0.0, 2.0, rate=RATE, live=Door())
    assert render.run(["Main"])["counts"]["waves"] == 1
    stems = validate.stem_goals(render)
    assert len(stems) == 2 and not all(render.have(fp) for fp in stems)  # Main is there; the stem of "a" is not
    render.run(["Main"], extra=stems)
    assert [float(render.load(fp).max()) for fp in stems] == [0.125, 1.0]


def test_a_warm_check_asks_live_for_each_of_its_stages_again_from_files(project: Project) -> None:
    """After an edit a stage of Live's hears its inputs from the cache's files, not from other tracks of the same
    patch set. The warm check makes that happen for every stage in one trip and holds each against Live's own
    stem."""
    project.track("a")["devices"] = [device(0, "live", "Eq8")]
    project.main["devices"] = [device(0, "live", "Limiter")]
    trips: list[list[dict[str, Any]]] = []

    class Door:
        def close(self) -> None:
            pass

        def run(self, jobs: list[dict[str, Any]], render: Render) -> None:
            trips.append([{**job, "fed": [render.have(dep) for dep in job["deps"]]} for job in jobs])
            for job in jobs:  # the limiter comes out lower when it hears a file: the difference to be found
                level = 0.2 if job.get("take") and job["track_name"] == "Main" else 0.25
                render.keep(job["fp"], np.full((2, render.frames), level, dtype=np.float32))

    with pytest.raises(RuntimeError, match="whole-song check first"):
        validate.warm(project, 0.0, 2.0, live=Door(), rate=RATE)
    refs = project.dir / "refs" / "20261227-120000"
    refs.mkdir(parents=True)
    for name, level in (("main.wav", 0.25), ("s a.wav", 0.125)):  # Live's own: a's stem is behind its fader
        sf.write(refs / name, np.full((RATE, 2), level, dtype=np.float32), RATE, subtype="FLOAT")
    with pytest.raises(RuntimeError, match="whole-song check first"):  # files that do not say what they are of
        validate.warm(project, 0.0, 2.0, live=Door(), rate=RATE)
    (refs / validate.RANGE).write_text(json.dumps(validate._range(project, 0.0, 2.0, RATE)))
    with pytest.raises(RuntimeError, match="whole-song check first"):  # Live's own export of another range
        validate.warm(project, 0.0, 4.0, live=Door(), rate=RATE)
    trips.clear()
    validation = {"song|Main|0-2": {"residual_db": -132.0, "verdict": "exact"}}
    (project.dir / validate.LEDGER).write_text(json.dumps(validation))
    done = validate.warm(project, 0.0, 2.0, live=Door(), rate=RATE)
    cold, again = trips
    assert [job["track_name"] for job in again] == ["a", "Main"]
    assert again[0]["take"] == again[1]["take"] and again[0]["take"] % 2 == 0  # a fresh export, never asked before
    assert all(job["fed"] and all(job["fed"]) for job in again)  # every input was a file by then
    assert not all(all(job["fed"]) for job in cold)  # from an empty cache Main heard "a" inside the patch set
    found = {r["track"]: r for r in done["results"]}
    assert found["a"]["verdict"] == "exact" and found["Main"]["verdict"] == "differs"
    assert found["Main"]["cold_db"] == -132.0 and found["Main"]["warm"] and found["a"]["cold_db"] is None
    book = validate.ledger(project)
    assert book["warm|Main|0-2"]["residual_db"] == found["Main"]["residual_db"] and "song|Main|0-2" in book


def test_a_newer_export_of_lives_own_replaces_the_older_of_the_same_range(project: Project) -> None:
    refs = project.dir / "refs"
    for name, note in (("1", (0.0, 2.0)), ("2", (0.0, 2.0)), ("3", (0.0, 1.0)), ("4", None), ("5", (0.0, 2.0))):
        (refs / name).mkdir(parents=True)
        if note:
            (refs / name / validate.RANGE).write_text(json.dumps(validate._range(project, *note, RATE)))
    validate.only(project, refs / "5", 0.0, 2.0, RATE)
    assert sorted(f.name for f in refs.iterdir()) == ["3", "5"]  # another range stays; one that says nothing goes


def test_two_renders_writing_the_same_sound_each_move_their_own_file(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two renders of one project (two runs, or one right after another that was cut short) can be saving the
    same sound at once. Each writes a file of its own and moves it into place; with one shared name the second
    found its file already moved, and its render failed."""
    import threading

    render = Render(project, 0.0, 4.0, rate=RATE)
    both, save, failed = threading.Barrier(2, timeout=10), np.save, []

    def held(file: Path, audio: np.ndarray) -> None:
        save(file, audio)
        both.wait()  # both files are written before either is moved

    def one() -> None:
        try:
            render._save("same", np.ones((2, 8), dtype=np.float32))
        except Exception as exc:  # a thread's error is not the test's unless it is carried over
            failed.append(exc)

    monkeypatch.setattr(np, "save", held)
    writers = [threading.Thread(target=one) for _ in range(2)]
    for w in writers:
        w.start()
    for w in writers:
        w.join()
    assert not failed
    assert np.load(render.cache / "same.npy").shape == (2, 8) and not list(render.cache.glob("*.tmp.npy"))


def test_a_track_with_the_id_nought_is_not_taken_for_main(project: Project) -> None:
    """Live gives the main track no id, and a set made by code may well have a track with the id 0 (Mossy's first
    track has it). The two once shared it: a song check that planned the stems first then found no Main at all."""
    project.data["tracks"].insert(0, track(0, "empty", "midi"))
    project.save()
    render = Render(project, 0.0, 2.0, rate=RATE)
    assert validate.stem_goals(render) and render.post(project.track("empty")) is None
    main = render.post(project.main)
    assert main is not None and render.jobs[main]["kind"] == "mix"
    assert project.track(0)["name"] == "empty" and project.track(MAIN_ID)["name"] == "Main"


def test_a_render_without_a_trip_brings_the_song_back_after_one_that_stayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--stay` leaves the patch set in front. The next render without it opens the song again, also when it takes
    everything from the cache and never goes to Live (it did not, once, and the patch set stayed in front)."""
    from zpkt.ableton_live import app_transport, session
    from zpkt.daw import livepatch

    note = tmp_path / "stayed.json"
    live = {"front": "lab_dawpatch_abc123_a"}
    opened: list[str] = []
    monkeypatch.setattr(livepatch, "_stayed", lambda: note)
    monkeypatch.setattr(session, "front_set", lambda: (live["front"], False))
    monkeypatch.setattr(
        session, "open_set", lambda _client, name, **_more: (opened.append(name), live.update(front=name))
    )
    monkeypatch.setattr(app_transport, "via_app", lambda _who: object())

    door = livepatch.Door(restore=False)
    door.front = "song_x"  # what was in front before its wave
    door.close()
    assert json.loads(note.read_text()) == {"song": "song_x"} and opened == []
    door = livepatch.Door(restore=False)
    door.front = "song_y"  # a second render that stays keeps the first one's song
    door.close()
    assert json.loads(note.read_text()) == {"song": "song_x"}

    livepatch.Door().close()  # no wave of its own
    assert opened == ["song_x"] and not note.exists()
    livepatch.Door().close()  # nothing was left behind: nothing is opened
    assert opened == ["song_x"]

    note.write_text(json.dumps({"song": "song_x"}))
    live["front"] = "another_song"  # a person opened something else in between: their set stays
    livepatch.Door().close()
    assert opened == ["song_x"] and not note.exists()


def test_a_rig_can_keep_caches_and_trip_files_on_a_fast_disk(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from zpkt.daw import places, tidy

    monkeypatch.setattr(runs, "home", lambda: tmp_path / "home")
    assert places.fast() is None and places.cache(project) == project.dir / "cache"  # as it always was
    assert places.trips(project) == project.dir / "patch"
    first = Render(project, 0.0, 2.0, rate=RATE)
    made = first.post(project.main)
    first.run(["Main"])
    first.settle()
    old = sorted(f.name for f in (project.dir / "cache").iterdir())
    assert old

    places.set_fast(tmp_path / "ssd", gb=1.0)
    here = places.cache(project)
    assert here.parent.parent == tmp_path / "ssd" and here.parent.name.startswith("song-") and here.name == "cache"
    assert places.trips(project) == here.parent / "patch"
    said: list[str] = []
    again = Render(project, 0.0, 2.0, rate=RATE, log=said.append)  # the cache it had comes along, once
    assert sorted(f.name for f in here.iterdir()) == old and not any((project.dir / "cache").iterdir())
    assert "moving the cache" in said[0] and again.have(made)
    assert again.run(["Main"])["counts"]["cached"] == again.run(["Main"])["counts"]["jobs"]
    Render(project, 0.0, 2.0, rate=RATE, log=said.append)
    assert sum("moving the cache" in line for line in said) == 1  # nothing to move the second time

    other = tmp_path / "ssd" / "other-12345678" / "cache"  # another project's cache shares the budget
    other.mkdir(parents=True)
    (other / "stale.npy").write_bytes(b"0" * 2000)
    os.utime(other / "stale.npy", (1, 1))
    assert tidy.trim_fast(budget_gb=sum(f.stat().st_size for f in here.iterdir()) / 1e9) == 2000
    assert not (other / "stale.npy").exists() and sorted(f.name for f in here.iterdir()) == old

    places.set_fast(None)
    assert places.fast() is None and places.cache(project) == project.dir / "cache"


def test_substitutes_stand_in_for_live_s_devices(project: Project, tmp_path: Path) -> None:
    import struct

    from zpkt.daw import host, plan, substitute

    blob = bytes(range(256)) * 3 + b"\x01"
    assert substitute._unjuce(host._juce_b64(blob)) == blob
    xml = f"<VST3PluginState><IComponent>{host._juce_b64(b'proc')}</IComponent></VST3PluginState>".encode()
    assert substitute.states(b"VC2!" + struct.pack("<I", len(xml)) + xml) == (b"proc", b"")
    assert substitute.states(b"plain") == (b"plain", b"")

    track = project.data["tracks"][0]
    live = {"kind": "live", "tag": "Limiter", "name": "Limiter", "on": True, "index": 7, "xml": "x", "automated": False}
    glue = {**live, "tag": "GlueCompressor", "index": 8}
    track["devices"] = [live, glue]
    assert substitute.applied(project) is project  # no table, nothing changes
    state = tmp_path / "s.state"
    state.write_bytes(b"plain")
    rows = [
        {
            "track": track["name"],
            "index": 7,
            "tag": "Limiter",
            "with": [{"name": "A", "path": "/a.vst3", "state": str(state)}] * 2,
        },
        {"track": track["name"], "index": 8, "tag": "GlueCompressor", "with": []},
        {"track": track["name"], "index": 8, "tag": "Roar", "with": []},
    ]
    (project.dir / substitute.FILE).write_text(json.dumps(rows))
    said: list[str] = []
    made = substitute.applied(project, said.append).data["tracks"][0]["devices"]
    assert [d["kind"] for d in made] == ["vst3", "vst3", "live"] and made[2]["on"] is False
    assert len({d["index"] for d in made}) == 3 and all(plan.hosted(d) for d in made[:2])
    assert project.blob(made[0]["state"]) == b"plain" and len(said) == 1 and "Roar" in said[0]
    assert [d["kind"] for d in project.data["tracks"][0]["devices"]] == [
        "live",
        "live",
    ]  # the project itself is as it was


def test_an_edit_may_name_a_device_that_has_a_substitute(project: Project) -> None:
    from zpkt.daw import substitute

    project.track("a")["devices"] = [device(7, "live", "Limiter"), device(8, "live", "Roar")]
    rows = [
        {"track": "a", "index": 7, "tag": "Limiter", "with": [{"name": "Stand", "native": {"device": "StereoGain"}}]},
        {"track": "a", "index": 8, "tag": "Roar", "with": [{"name": "Gone", "path": "/a.vst3", "state": "/no.state"}]},
    ]
    (project.dir / substitute.FILE).write_text(json.dumps(rows))
    said: list[str] = []

    def chain(*lines: str) -> list[tuple[str, bool]]:
        return [(d["name"], d["on"]) for d in substitute.edited(project, lines, said.append).track("a")["devices"]]

    assert chain("a.volume=-6dB") == [("Stand", True), ("Roar", True)]
    assert len(said) == 1 and "/no.state is not there" in said[0]  # its file is gone: the device is still missing
    assert chain("a/Limiter.on=false") == [("Limiter", False), ("Roar", True)]  # off, and so is its stand-in
    assert chain("a/Stand.on=false") == [("Stand", False), ("Roar", True)]


def test_a_substitute_can_be_chains_side_by_side_of_live_s_own_devices(project: Project) -> None:
    import xml.etree.ElementTree as ET

    from zpkt.daw import host, native, plan, substitute

    track = project.data["tracks"][0]
    track["devices"] = [
        {"kind": "live", "tag": "Roar", "name": "Roar", "on": True, "index": 1, "xml": "x", "automated": False}
    ]
    utility = native.read(ET.fromstring("<StereoGain />"))
    assert utility is not None
    half, quarter = {**utility, "gain": 0.5}, {**utility, "gain": 0.25}
    chains = [
        [{"name": "Utility", "native": half}, {"name": "Utility", "native": half}],
        [],
        [{"name": "Utility", "native": quarter}],
    ]
    row = {"track": track["name"], "index": 1, "tag": "Roar", "with": [{"name": "Rack", "parallel": chains}]}
    (project.dir / substitute.FILE).write_text(json.dumps([row]))
    (made,) = substitute.applied(project).data["tracks"][0]["devices"]
    assert made["kind"] == "parallel" and plan.hosted(made)
    inner = [d for chain in made["parallel"] for d in chain]
    assert len({d["index"] for d in inner} | {made["index"]}) == 4 and len({d["print"] for d in inner}) == 2
    audio = np.linspace(-0.5, 0.5, 64, dtype=np.float32) * np.ones((2, 1), dtype=np.float32)
    with host.open_device(made, project.dir / "blobs", 44100) as fx:
        out = fx.run(audio, frames=64, tempo=120.0, start_beat=0.0)
    assert np.allclose(out, audio * 1.5, atol=1e-7)  # a quarter twice over, the sound as it came, and a quarter


def _mixer_xml(volume: float, pan: float, moved: str = "") -> bytes:
    """A track's XML with its fader and balance, and an envelope on the part called `moved`."""
    envelope = (
        "<AutomationEnvelope Id='0'><EnvelopeTarget><PointeeId Value='{}' /></EnvelopeTarget><Automation><Events>"
        "<FloatEvent Id='0' Time='0' Value='1' /><FloatEvent Id='1' Time='4' Value='0.5' /></Events></Automation>"
        "</AutomationEnvelope>"
    ).format({"Volume": 11, "Pan": 12}.get(moved, 0))
    return (
        f"<AudioTrack><DeviceChain><Mixer><Volume><Manual Value='{volume}' /><AutomationTarget Id='11' /></Volume>"
        f"<Pan><Manual Value='{pan}' /><AutomationTarget Id='12' /></Pan></Mixer></DeviceChain>"
        f"<AutomationEnvelopes><Envelopes>{envelope if moved else ''}</Envelopes></AutomationEnvelopes></AudioTrack>"
    ).encode()


class StemDoor:
    """Live rendering a whole track: a constant that already has the set's fader in it."""

    def close(self) -> None:
        pass

    def run(self, jobs: list[dict[str, Any]], render: Render) -> None:
        for job in jobs:
            render.keep(job["fp"], np.full((2, render.frames), 0.5, dtype=np.float32))


def _stem(project: Project, lines: list[str]) -> tuple[list[float], list[str]]:
    """Left and right of track a with these edits, and what the render said."""
    said: list[str] = []
    render = Render(edits.apply(project, lines), 0.0, 2.0, rate=RATE, live=StemDoor(), log=said.append)
    fp = render.post(render.project.track("a"))
    render.run(["a"])
    return [round(float(x), 5) for x in render.heard(fp)[:, 0]], said


def test_a_fader_edit_is_heard_on_a_track_that_live_renders_whole(project: Project) -> None:
    a = project.track("a")
    a.update(flags=["track delay"], volume=0.5, pan=0.0, xml=project.put(_mixer_xml(0.5, 0.0)))
    assert _stem(project, [])[0] == [0.5, 0.5]
    assert _stem(project, ["a.volume=0.25"])[0] == [0.25, 0.25]  # half of what the set has
    left, right = pan_gains(0.5)
    assert _stem(project, ["a.pan=0.5"])[0] == [round(0.5 * left, 5), round(0.5 * right, 5)]
    assert _stem(project, ["a.volume=-inf"])[0] == [0.0, 0.0]


def test_a_fader_edit_that_cannot_be_heard_is_said(project: Project) -> None:
    a = project.track("a")
    a.update(flags=["mixer automation"], volume=0.5, xml=project.put(_mixer_xml(0.5, 0.0, "Volume")))
    heard, said = _stem(project, ["a.volume=0.25"])
    assert heard == [0.5, 0.5] and "a: its volume is automated in the set, so the edit of it is not heard" in said
    heard, said = _stem(project, ["a.pan=1"])  # the balance is not automated: its edit is made
    assert heard[0] == 0.0 and heard[1] > 0.7 and not [s for s in said if "not heard" in s]
    a.update(flags=["frozen"], volume=0.0, xml=project.put(_mixer_xml(0.0, 0.0)))
    assert [s for s in _stem(project, ["a.volume=0.5"])[1] if "raise it in Live" in s]


def test_the_arrangement_is_edited_a_line_each(project: Project, tmp_path: Path) -> None:
    import soundfile as sf

    from zpkt.daw import edits
    from zpkt.daw.render import expand_notes

    file = tmp_path / "ramp.wav"
    sf.write(file, np.linspace(0.0, 1.0, 4 * 44100, dtype=np.float32), 44100, subtype="FLOAT")  # 8 beats at 120
    audio = {**project.track("a"), "name": "au", "id": 90, "kind": "audio", "clips": [], "devices": []}
    midi = {**audio, "name": "mi", "id": 91, "kind": "midi"}
    project.data["tracks"] += [audio, midi]
    project.data["tempo"] = 120.0
    project.save()
    edits.keep(project, [f"au: audio 4 {file} gain=-6dB", "au: cut 6 8", "au: move 8 12 to 16", "au: clips"])
    clips = project.track("au")["clips"]
    assert [(c["start"], c["end"], c["from_s"], c["to_s"]) for c in clips] == [(4, 6, 0, 1), (16, 20, 2, 4)]
    assert clips[0]["edge_out"] and clips[0]["gain"] == pytest.approx(0.501187) and project.track("au")["clips_edited"]
    assert "au: clips" not in project.data["edits"] and len(edits.listed(project.track("au"))) == 2
    edits.keep(project, ["mi: notes 0 4 60@0+1 64@3+2v90", "mi: copy 2 4 to 8", "mi: cut 0 1"])
    assert expand_notes(project.track("mi")["clips"], 0.0, 12.0) == [[64, 3.0, 1.0, 90.0], [64, 9.0, 1.0, 90.0]]
    other = {**midi, "name": "mi 2", "id": 92, "clips": []}
    project.data["tracks"].append(other)
    edits.keep(project, ["mi: copy 3 4 to 12 until 15.5", "mi: copy 8 16 to 8 on mi 2"])  # the last one is cut there
    played = expand_notes(project.track("mi")["clips"], 11.0, 20.0)
    assert played == [[64, 1.0, 1.0, 90.0], [64, 2.0, 1.0, 90.0], [64, 3.0, 1.0, 90.0], [64, 4.0, 0.5, 90.0]]
    assert [n[1] for n in expand_notes(project.track("mi 2")["clips"], 0.0, 20.0)] == [9, 12, 13, 14, 15]
    edits.keep(project, ["au: copy 16 18 to 0 until 16"])
    assert [c["start"] for c in project.track("au")["clips"]] == [0, 2, 4, 6, 8, 10, 12, 14, 16]
    for bad in ("mi: copy 0 4 to 8 on au", "mi: copy 0 4 to 8 on nobody", "mi: copy 0 4 to 8 until 8", "mi: copy 0 4 to 8 til 9",
                "mi: copy 0 0.001 to 0 until 900", "mi: move 0 4 to 8 until 16"):  # fmt: skip
        with pytest.raises(RuntimeError):
            edits.change(project, bad)
    looped = {"kind": "audio", "warped": True, "loop": True, "rel": 1.0, "from_s": 0.0, "to_s": 4.0, "start": 0.0,
              "end": 16.0, "pitch": 0.0}  # fmt: skip
    assert edits.part(looped, 5.0, 9.0, 120.0)["rel"] == 2.0  # five beats on, in a loop of four that began at 1
    for bad in ("mi: audio 0 " + str(file), "au: move 1 2", "au: notes 0 4 x", "nobody: cut 0 1", "au: audio 0 no.wav"):
        with pytest.raises(RuntimeError):
            edits.change(project, bad)


def test_a_compressor_is_added_with_its_own_settings_and_none_of_its_models(project: Project) -> None:
    """The song's first Compressor is the model. Here it ducks to another track, which the new one must not."""
    import xml.etree.ElementTree as ET

    from zpkt.daw import native

    knobs = {"Threshold": 0.1, "Ratio": 3, "Attack": 1, "Release": 80, "AutoReleaseControlOnOff": "false", "Gain": 0,
             "GainCompensation": "true", "DryWet": 1, "Model": 1, "Knee": 6, "LookAhead": 2, "LogEnvelope": "true",
             "SideChainEq_On": "true", "SideChainEq_Mode": 5, "SideChainEq_Freq": 80, "SideChainEq_Q": 0.7}  # fmt: skip
    side = (
        '<SideChain><OnOff><Manual Value="true"/></OnOff><RoutedInput><Routable><Target Value="AudioIn/Track.1/PostFxOut"/>'
        "</Routable></RoutedInput></SideChain>"
    )
    xml = "".join(f'<{k}><Manual Value="{v}"/></{k}>' for k, v in knobs.items())
    dev = f'<Compressor2 Id="1"><On><Manual Value="true"/></On>{xml}{side}</Compressor2>'.encode()
    was = native.read(ET.fromstring(dev))
    assert was and was["keyed"]
    project.track("b")["devices"] = [device(0, "live", "Compressor2", xml=project.put(dev), native=was)]
    line = "a/+device comp threshold=-20dB ratio=8 attack=0.5 release=60 knee=0 gain=6dB wet=0.5"
    made = edits.apply(project, [line]).track("a")["devices"][-1]
    assert made["native"] == {
        "device": "Compressor2", "threshold": pytest.approx(0.1), "ratio": 8.0, "attack": 0.5, "release": 60.0, "knee": 0.0,
        "peak": False, "look": 0, "gain": 6.0, "makeup": False, "wet": 0.5, "key_cut": None,
    } and "key" not in made and plan.hosted(made)  # fmt: skip
    project.track("b")["on"] = False
    levels = []
    for some in ([], [line.replace(" gain=6dB", "")]):
        done = Render(edits.apply(project, some), 0.0, 2.0, rate=RATE).run(["Main"])
        levels.append(float(sf.read(done["files"]["Main"], dtype="float32")[0][RATE - 2000, 0]))
    assert levels[1] < 0.85 * levels[0]
    for bad in ("ratio=0.5", "wet=2", "attack=0", "threshold=loud", "look=1", "ratio"):
        with pytest.raises(ProjectError, match=r"a/.device comp"):
            edits.change(project, f"a/+device comp {bad}")


def test_a_saturator_is_added_for_drive_and_for_clipping(project: Project) -> None:
    """Python writes it into the song and has no sound for it. The program in Rust plays it with a stand-in."""
    import xml.etree.ElementTree as ET

    knobs = {"Type": 6, "PreDrive": 3, "PostDrive": -1, "DryWet": 0.2, "Oversampling": "false", "PostClip": "true",
             "ColorOn": "true", "PreDcFilter": "true"}  # fmt: skip
    xml = "".join(f'<{k}><Manual Value="{v}"/></{k}>' for k, v in knobs.items())
    dev = f'<Saturator Id="1"><On><Manual Value="true"/></On>{xml}</Saturator>'.encode()
    with pytest.raises(ProjectError, match="no track of this song has a Saturator"):
        edits.change(project, "a/+device drive drive=6dB")
    project.track("b")["devices"] = [device(0, "live", "Saturator", xml=project.put(dev), native=None)]
    made = edits.apply(project, ["a/+device drive drive=6dB type=hard out=-2.5dB"]).track("a")["devices"][-1]
    held = {one.tag: one.find("Manual") for one in ET.fromstring(project.blob(made["xml"]))}
    assert {name: one.get("Value") for name, one in held.items() if one is not None} == {
        "On": "true", "Type": "5", "PreDrive": "6.0", "PostDrive": "-2.5", "DryWet": "1.0", "Oversampling": "true",
        "PostClip": "false", "ColorOn": "false", "PreDcFilter": "false",
    }  # fmt: skip
    assert made["tag"] == "Saturator" and made["on"] and made.get("native") is None
    for bad in ("drive=40dB", "out=1dB", "type=warm", "wet=2", "clip=on"):
        with pytest.raises(ProjectError, match=r"a/.device drive"):
            edits.change(project, f"a/+device drive {bad}")


def test_a_track_and_a_device_are_added_a_line_each_and_the_engine_plays_them(project: Project, tmp_path: Path) -> None:
    import xml.etree.ElementTree as ET

    from zpkt.daw import importer, livepatch, native, parts

    project.data["tracks"][:0] = [track(5, "grp", "group"), track(6, "in", group=5, out="group"), track(7, "bus")]
    project.data["tracks"].insert(-1, track(8, "ret", "return"))
    for t in project.data["tracks"]:
        t["sends"] = [] if t["kind"] in ("return", "main") else [0.0]
    edits.keep(project, ["+track Hats 2 audio", "+track Lead midi after=in out=bus", "+track In2 audio out=grp"])
    names = [t["name"] for t in project.data["tracks"]]
    assert names == ["grp", "in", "Lead", "In2", "bus", "a", "b", "Hats 2", "ret", "Main"]  # returns and main stay last
    lead, in2, hats = project.track("Lead"), project.track("In2"), project.track("Hats 2")
    assert (lead["group"], lead["out"], in2["group"], in2["out"], hats["out"]) == (5, "track:7", 5, "group", "main")
    assert len({t["id"] for t in project.data["tracks"]}) == 10 and hats["sends"] == [0.0] and hats["added"]
    # a new track plays: a file on it, a Utility and an EQ Eight of the renderer's own behind it
    ones = project.track("a")["clips"][0]["file"]
    edits.keep(
        project, [f"Hats 2: audio 1 {ones} length=1", "Hats 2/+device utility gain=-6dB", "a.on=off", "b.on=off"]
    )
    edits.keep(project, ["Hats 2/+device eq bell=1000,-3,2 hs=8000,2 gain=-1dB at=0"])
    eq, utility = project.track("Hats 2")["devices"]
    assert (eq["tag"], utility["tag"], eq["index"], utility["index"]) == ("Eq8", "StereoGain", 5001, 5000)
    assert utility["native"]["gain"] == pytest.approx(0.501187) and plan.hosted(eq) and eq["added"]
    assert [b["mode"] for b in eq["native"]["bands"]] == [3, 5] and eq["native"]["gain_db"] == -1.0
    # each has the XML Live loads it from, and that reads back as the same device
    assert native.read(ET.fromstring(project.blob(utility["xml"]))) == utility["native"]
    render = Render(project, 0.0, 2.0, rate=RATE)
    done = render.run(["Main"])
    audio, _rate = sf.read(done["files"]["Main"], dtype="float32")
    assert np.abs(audio[: RATE // 2 - 400]).max() == 0.0 and abs(float(audio[RATE - 2000, 0]) - 0.4467) < 0.02
    # a copy of a device of another track: its own number there, its XML its own
    again = Project.load(project.dir)
    edits.keep(again, ["a/+device from=Hats 2/StereoGain", "a/+device from=Hats 2/5001 at=0"])
    assert [d["tag"] for d in again.track("a")["devices"]] == ["Eq8", "StereoGain"]
    assert again.data["edits"][-2:] == ["a/+device from=Hats 2/StereoGain", "a/+device from=Hats 2/5001 at=0"]
    chain = ET.fromstring("<Devices><Eq8 Id='0'/><Eq8 Id='3'/></Devices>")
    placed = livepatch.added_device(again, again.track("a")["devices"][1], chain)
    assert placed.get("Id") == "4" and importer.role(placed) == "audio"
    assert (
        parts.is_part("+track x midi")
        and edits.variants([], ["+track x midi; x.volume=-6dB"])[0][1][0] == "+track x midi"
    )
    again.track("b")["devices"] = [
        device(0, "live", "Reverb", xml=again.put(b"<Reverb><On><Manual Value='true'/></On></Reverb>"))
    ]
    for bad in (
        "+track a audio",  # the name is taken
        "+track x group",
        "+track x audio after=ret",
        "+track x audio out=nobody",
        "a/+device from=b/Reverb",  # only Live can run it
        "a/+device utility gain=+60dB",
        "a/+device eq bell=5",
        "a/+device eq bell=100,0,1,2",
        "a/+device eq bell=100,3 beats=8-4",
        "a/+device eq bell=100,3 beats=8-8.05",  # no time to fade in and out
        "a/+device utility gain=-6dB beats=4-8",
        "a/+device utility at=9",
        "Lead/+device utility",  # a MIDI track with no instrument: no sound to work on
        "a/+device chorus",
        "a/+device comp ratio=4",  # no Compressor in this song to take as a model
    ):
        with pytest.raises(RuntimeError):
            edits.change(again, bad)
