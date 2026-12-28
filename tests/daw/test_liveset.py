"""zpkt.daw: a project written back into a Live set, and read back without Live."""

from __future__ import annotations

import copy
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.ableton_live import als
from zpkt.daw import cli, edits, importer, liveset, plan, runs
from zpkt.daw.model import Project, sha

RATE = 44100
MODEL = Path(importer.__file__).with_name("static") / "model.xml"

MIDI_CLIP = (
    '<MidiClip Id="0" Time="0"><CurrentStart Value="0" /><CurrentEnd Value="4" /><Loop><LoopStart Value="0" />'
    '<LoopEnd Value="4" /><StartRelative Value="0" /><LoopOn Value="false" /><OutMarker Value="4" />'
    '<HiddenLoopStart Value="0" /><HiddenLoopEnd Value="4" /></Loop><Name Value="riff" /><Envelopes><Envelopes />'
    '</Envelopes><Disabled Value="false" /><Notes><KeyTracks><KeyTrack Id="0"><Notes>'
    '<MidiNoteEvent Time="0" Duration="1" Velocity="100" OffVelocity="64" NoteId="1" />'
    '<MidiNoteEvent Time="2" Duration="1" Velocity="80" OffVelocity="64" NoteId="2" IsEnabled="false" />'
    '</Notes><MidiKey Value="60" /></KeyTrack></KeyTracks><NoteIdGenerator><NextId Value="3" /></NoteIdGenerator>'
    "</Notes></MidiClip>"
)


def a_set(folder: Path) -> tuple[Path, Path]:
    """A small set made of the package's own model track: an audio track with a clip, a MIDI track with a clip,
    a bus with a Limiter of Live's, a return and the main. Answers the set and the file its clip plays."""
    wav = folder / "ramp.wav"
    sf.write(wav, np.linspace(0.1, 0.9, 4 * RATE, dtype=np.float32), RATE, subtype="FLOAT")  # 8 beats at 120
    model = ET.parse(MODEL).getroot()
    shell, clip = model.find("AudioTrack"), model.find("AudioClip")
    assert shell is not None and clip is not None
    serial = iter(range(1, 100000))

    def track(tag: str, ident: int, name: str) -> ET.Element:
        new = copy.deepcopy(shell)
        new.tag = tag
        new.set("Id", str(ident))
        for e in als.pointee_elements(new):
            e.set("Id", str(next(serial)))
        for path, value in (
            ("Name/EffectiveName", name), ("Name/UserName", name), ("TrackGroupId", "-1"),
            ("DeviceChain/AudioOutputRouting/Target", "AudioOut/Main"), ("DeviceChain/Mixer/Speaker/Manual", "true"),
        ):  # fmt: skip
            found = new.find(path)
            assert found is not None
            found.set("Value", value)
        sends = new.find("DeviceChain/Mixer/Sends")
        assert sends is not None
        sends.remove(sends[1])  # one return
        return new

    audio, midi, bus, ret = (
        track("AudioTrack", 1, "au"), track("MidiTrack", 2, "mi"), track("AudioTrack", 3, "bus"),
        track("ReturnTrack", 4, "A-echo"),
    )  # fmt: skip
    one = copy.deepcopy(clip)
    for path, value in (
        ("CurrentEnd", "4"), ("Loop/LoopEnd", "2"), ("Loop/OutMarker", "2"), ("Loop/HiddenLoopEnd", "2"),
        ("IsWarped", "false"), ("SampleRef/FileRef/Path", str(wav)), ("Name", "ramp"),
    ):  # fmt: skip
        found = one.find(path)
        assert found is not None
        found.set("Value", value)
    events = audio.find("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events")
    assert events is not None
    events.append(one)
    sequencer = midi.find("DeviceChain/MainSequencer")
    assert sequencer is not None
    sequencer.append(
        ET.fromstring(
            f"<ClipTimeable><ArrangerAutomation><Events>{MIDI_CLIP}</Events></ArrangerAutomation></ClipTimeable>"
        )
    )
    devices = bus.find("DeviceChain/DeviceChain/Devices")
    assert devices is not None
    devices.append(ET.fromstring('<Limiter Id="0"><On><Manual Value="true" /></On><UserName Value="" /></Limiter>'))
    root = ET.fromstring(
        '<Ableton MajorVersion="5" MinorVersion="12.0" Creator="test"><LiveSet><NextPointeeId Value="100000" />'
        "<Tracks /><MainTrack><Name><EffectiveName Value='Main' /></Name><DeviceChain><Mixer><Tempo>"
        "<Manual Value='120' /></Tempo><Volume><Manual Value='1' /></Volume><Pan><Manual Value='0' /></Pan></Mixer>"
        "<DeviceChain><Devices /></DeviceChain></DeviceChain></MainTrack></LiveSet></Ableton>"
    )
    tracks = root.find("LiveSet/Tracks")
    assert tracks is not None
    for one_track in (audio, midi, bus, ret):
        tracks.append(one_track)
    path = folder / "song.als"
    als.save(ET.ElementTree(root), path)
    return path, wav


@pytest.fixture(autouse=True)
def every_plugin_hosted() -> Any:
    plan.use_trust(None)
    yield
    plan.use_trust(None)


def test_a_set_written_as_it_is_reads_back_as_the_project(tmp_path: Path) -> None:
    source, _wav = a_set(tmp_path)
    project = importer.from_als(source, tmp_path / "proj")
    made = liveset.export(project, tmp_path / "copy.als")
    assert made["written"] == {} and made["left"] == []
    back = liveset.verify(project, made["set"])
    assert back["differences"] == [] and (back["tracks"], back["clips"], back["devices"]) == (5, 2, 1)


def test_the_projects_edits_are_in_the_written_set_and_the_engine_renders_both_the_same(tmp_path: Path) -> None:
    source, wav = a_set(tmp_path)
    before = sha(source.read_bytes())
    project = importer.from_als(source, tmp_path / "proj")
    edits.keep(
        project,
        [
            "au: cut 1 2", "au: copy 0 1 to 6", "au.volume=-6dB", "au.pan=-0.5", "au.send1=-12dB", "bus.on=off",
            "bus/Limiter.on=off", "mi: notes 4 8 60@0+1 64@1+1v90", "mi: copy 0 2 to 10", "+track New audio after=au",
            f"New: audio 2 {wav} length=2 gain=-3dB", "New/+device utility gain=-6dB", "au/+device eq bell=1000,-3,2",
            "+track Keys midi out=bus", "Keys: notes 0 2 48@0+1",
        ],
    )  # fmt: skip
    out = tmp_path / "out" / "edited.als"
    made = liveset.export(project, out)
    assert made["written"] == {
        "faders and balances": 2, "sends": 1, "new devices": 2, "clips written": 7, "clips taken out": 1,
        "new tracks": 2, "track switches": 1, "device switches": 1,
    }  # fmt: skip
    assert sha(source.read_bytes()) == before  # the source set is never touched
    with pytest.raises(RuntimeError, match="there already"):
        liveset.export(project, out)
    with pytest.raises(RuntimeError, match="there already"):
        liveset.export(project, source)
    # in the set: the new track right behind au under the project's own number, the clips in order, the notes
    root = als.load(out).getroot()
    assert root is not None
    names = [
        t.findtext("Name/EffectiveName") or t.find("Name/EffectiveName").get("Value")
        for t in root.find("LiveSet/Tracks")
    ]  # type: ignore[union-attr]
    assert names == ["au", "New", "mi", "bus", "Keys", "A-echo"]
    keys = next(t for t in root.iter("MidiTrack") if t.get("Id") == str(project.track("Keys")["id"]))
    assert keys.find("DeviceChain/AudioOutputRouting/Target").get("Value") == "AudioOut/Track.3/TrackIn"  # type: ignore[union-attr]
    times = [c.get("Time") for c in root.iter("AudioClip")]
    assert times == ["0", "2", "6", "2"] and len({c.get("Id") for c in list(root.iter("AudioClip"))[:3]}) == 3
    # read back without Live: the same project, and the renderer makes the same samples from either. The MIDI tracks
    # have no instrument, so Main would need Live: then every track that needs none is compared.
    back = liveset.verify(project, out, null=True)
    assert back["differences"] == [] and back["null"]["compared"] == "tracks"
    assert {r["track"] for r in back["null"]["rows"]} == {"au", "New", "A-echo"} and "Main" in back["null"][
        "needs_live"
    ]
    assert all(r["residual_db"] == float("-inf") for r in back["null"]["rows"])
    edits.keep(project, ["mi.on=off", "Keys.on=off"])
    out = tmp_path / "out" / "edited2.als"
    liveset.export(project, out)
    back = liveset.verify(project, out, null=True)
    assert back["differences"] == []
    (row,) = back["null"]["rows"]
    assert back["null"]["compared"] == "Main" and row["residual_db"] == float("-inf") and row["peak"] > 0.1
    assert not row["same_job"]  # made from the written set's own data, not taken from the project's cache
    # a difference is found and named
    other = Project(project.dir, copy.deepcopy(project.data))
    other.track("au")["volume"] = 0.25
    other.track("New")["clips"][0]["gain"] = 1.0
    said = liveset.differences(other, importer.from_als(out, tmp_path / "again"))
    assert len(said) == 2 and "au: volume" in said[0] and "differs in gain" in said[1]


def test_substitutes_are_written_in_the_place_of_lives_devices(tmp_path: Path) -> None:
    source, _wav = a_set(tmp_path)
    project = importer.from_als(source, tmp_path / "proj")
    eq = {"device": "Eq8", "channels": 0, "scale": 1.0, "gain_db": -2.0, "adaptive": False, "factor": 1.12,
          "shelves": False, "legacy": False, "bands_b": [],
          "bands": [{"mode": 3, "freq": 500.0, "gain": -4.0, "q": 1.5}]}  # fmt: skip
    table = [{"track": "bus", "index": 0, "tag": "Limiter", "with": [{"name": "EQ Eight", "native": eq}]}]
    (project.dir / "substitutes.json").write_text(json.dumps(table))
    made = liveset.export(project, tmp_path / "subs.als", substitutes=True)
    assert made["written"] == {"substitutes": 1} and made["left"] == []
    back = importer.from_als(made["set"], tmp_path / "back")
    (device,) = back.track("bus")["devices"]
    assert device["tag"] == "Eq8" and device["native"] == eq
    assert liveset.verify(project, made["set"], substitutes=True)["differences"] == []
    assert liveset.verify(project, made["set"])["differences"]  # without them the project has a Limiter there
    # a device that does nothing in the song is switched off; one the writer cannot make yet is said and stays
    table = [
        {"track": "bus", "index": 0, "tag": "Limiter", "with": []},
        {"track": "au", "index": 0, "tag": "Limiter", "with": []},
    ]
    (project.dir / "substitutes.json").write_text(json.dumps(table))
    made = liveset.export(project, tmp_path / "off.als", substitutes=True)
    assert len(made["left"]) == 1 and "au: Limiter at 0 is not there" in made["left"][0]
    assert not importer.from_als(made["set"], tmp_path / "back2").track("bus")["devices"][0]["on"]
    assert liveset.verify(project, made["set"], substitutes=True, left=made["left"])["differences"] == []


def test_the_command_writes_a_set_and_says_what_it_did(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, _wav = a_set(tmp_path)
    monkeypatch.setattr(runs, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(cli.logbook, "checked", lambda *_a, **_k: None)
    (tmp_path / "home").mkdir()
    importer.from_als(source, tmp_path / "proj")
    with pytest.raises(SystemExit) as done:
        cli.main(["set", str(tmp_path / "proj"), "au: cut 1 2"])
    with pytest.raises(SystemExit) as done:
        cli.main(["export-set", str(tmp_path / "proj"), str(tmp_path / "cli.als"), "--null"])
    said = capsys.readouterr().out
    assert done.value.code == 0 and (tmp_path / "cli.als").is_file()
    assert "2 clips written" in said and "as the project" in said and "the same samples" in said
    assert "Not checked: whether Live opens the file" in said


def test_a_set_written_into_another_folder_names_its_files_by_their_whole_path(tmp_path: Path) -> None:
    source, wav = a_set(tmp_path)
    tree = als.load(str(source))
    for ref in tree.iter("FileRef"):  # as Live saves a set whose samples are in its own project folder
        for path, value in (("RelativePathType", "3"), ("RelativePath", wav.name), ("Path", "/gone/" + wav.name)):
            found = ref.find(path)
            assert found is not None
            found.set("Value", value)
    source.unlink()
    als.save(tree, source, overwrite=False)
    project = importer.from_als(source, tmp_path / "proj")

    def refs(file: Path) -> set[tuple[str | None, ...]]:
        return {
            tuple(e.get("Value") if (e := ref.find(p)) is not None else None for p in ("RelativePathType", "Path"))
            for ref in als.load(str(file)).iter("FileRef")
            if (kind := ref.find("RelativePathType")) is not None and kind.get("Value") in ("0", "3")
        }

    beside = liveset.export(project, tmp_path / "beside.als")["set"]
    assert refs(Path(beside)) == {("3", "/gone/" + wav.name)}  # in the set's own folder: as it was
    away = liveset.export(project, tmp_path / "elsewhere" / "away.als")["set"]
    assert refs(Path(away)) == {("0", str(wav))}
