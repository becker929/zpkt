"""What Live never saves, found in the file (`als.faults`), and the start of Live's crash report (`als crash`)."""

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET

import pytest
from planted import FIXTURE
from typer.testing import CliRunner

from zpkt.ableton_live import als
from zpkt.ableton_live.als import crash
from zpkt.ableton_live.cli import app


def clip(at, end, more=""):
    return (
        f'<AudioClip Id="{at}" Time="{at}"><CurrentStart Value="{at}" /><CurrentEnd Value="{end}" />{more}</AudioClip>'
    )


def track(ident, name, *, tag="AudioTrack", group=-1, out="AudioOut/Main", clips="", sends=1, devices="", volume=1):
    holders = "".join(f'<TrackSendHolder Id="{i}" />' for i in range(sends))
    return (
        f'<{tag} Id="{ident}"><LomId Value="0" /><Name><EffectiveName Value="{name}" /></Name>'
        f'<TrackGroupId Value="{group}" /><DeviceChain><AudioOutputRouting><Target Value="{out}" />'
        f'</AudioOutputRouting><Mixer><Sends>{holders}</Sends><Volume><Manual Value="{volume}" /><MidiControllerRange>'
        '<Min Value="0" /><Max Value="2" /></MidiControllerRange></Volume></Mixer><MainSequencer><ClipSlotList>'
        f'<ClipSlot Id="0" /></ClipSlotList><Sample><ArrangerAutomation><Events>{clips}</Events></ArrangerAutomation>'
        f"</Sample></MainSequencer><DeviceChain><Devices>{devices}</Devices></DeviceChain></DeviceChain></{tag}>"
    )


def a_set(*tracks):
    return ET.fromstring(
        f"<Ableton><LiveSet><Tracks>{''.join(tracks)}{track(90, 'A', tag='ReturnTrack')}</Tracks></LiveSet></Ableton>"
    )


NOTES = (
    '<Notes><KeyTracks><KeyTrack Id="0"><Notes><MidiNoteEvent Time="0" Duration="{long}" NoteId="1" />'
    '<MidiNoteEvent Time="1" Duration="1" NoteId="{second}" /></Notes><MidiKey Value="60" /></KeyTrack></KeyTracks>'
    '<NoteIdGenerator><NextId Value="{next}" /></NoteIdGenerator></Notes>'
)
GROUPED = (track(1, "g", tag="GroupTrack"), track(2, "in", group=1, out="AudioOut/GroupTrack"), track(3, "after"))


def test_sets_that_live_saved_and_sound_ones_have_none():
    assert als.faults(als.load(FIXTURE).getroot()) == []
    assert als.faults(a_set(*GROUPED)) == []
    assert als.faults(a_set(track(1, "t", clips=clip(0, 4) + clip(4, 8)))) == []
    assert als.faults(a_set(track(1, "t", clips=clip(0, 4, NOTES.format(long=1, second=2, next=3))))) == []


@pytest.mark.parametrize(
    ("tracks", "said"),
    [
        ([track(1, "t", out="AudioOut/GroupTrack")], "t: plays into a group, and is in none"),
        ([GROUPED[0], GROUPED[2], GROUPED[1]], "in: is in group 1, and does not stand among that group's tracks"),
        ([track(1, "t"), track(1, "u")], "2 tracks have the number 1"),
        ([track(1, "t", sends=2)], "t: has 2 sends, and the set has 1 returns"),
        (
            [track(1, "t"), track(2, "u").replace("</ClipSlotList>", '<ClipSlot Id="1" /></ClipSlotList>')],
            "u: has 2 clip slots (MainSequencer), and the set's tracks have 1",
        ),
        ([track(1, "t", out="AudioOut/Track.7/TrackIn")], "t: AudioOut/Track.7/TrackIn names a track the set has not"),
        (
            [track(1, "t", out="AudioOut/Track.1/DeviceIn.0.R0,ChainIn", devices='<Limiter Id="0" />')],
            "t: AudioOut/Track.1/DeviceIn.0.R0,ChainIn names a rack, and a Limiter is there",
        ),
        ([track(1, "t", clips=clip(0, 5) + clip(4, 8))], "t: the clips at beats 0 and 4 lie over each other"),
        ([track(1, "t", clips=clip(4, 8) + clip(0, 4))], "t: the clip at beat 0 stands behind a later one"),
        ([track(1, "t", clips=clip(4, 4))], "t: the clip at beat 4 has no length"),
        ([track(1, "t", volume=3)], "t: Volume is 3, and goes from 0 to 2"),
        (
            [track(1, "t", clips=clip(0, 4, NOTES.format(long=2, second=2, next=3)))],
            "t: in the clip at beat 0 notes of pitch 60 lie over each other",
        ),
        (
            [track(1, "t", clips=clip(0, 4, NOTES.format(long=1, second=1, next=3)))],
            "t: in the clip at beat 0 notes share a number",
        ),
        (
            [track(1, "t", clips=clip(0, 4, NOTES.format(long=1, second=2, next=2)))],
            "t: in the clip at beat 0 the next note's number is not above 2",
        ),
        (
            [track(1, "t", clips=clip(0, 4, '<LomId Value="8" />') + clip(4, 8, '<LomId Value="8" />'))],
            "Live's number 8 for scripts is on 2 objects",
        ),
    ],
)
def test_each_fault_is_named(tracks, said):
    assert als.faults(a_set(*tracks)) == [said]


def test_the_check_against_a_source_counts_only_what_is_new(tmp_path):
    tree = als.load(FIXTURE)
    tree.getroot().find("LiveSet/Tracks")[0].find("DeviceChain/Mixer/Volume/Manual").set("Value", "9")
    source = als.save(tree, tmp_path / "source.als")
    assert als.check(source).problems == []
    assert any("worth a look" in line and "Volume is 9" in line for line in als.check(source).lines)
    assert als.check(als.save(tree, tmp_path / "same.als"), source).problems == []
    assert any("Volume is 9" in p for p in als.check(source, FIXTURE).problems)


def test_the_top_of_the_newest_crash_report(tmp_path, monkeypatch):
    monkeypatch.setattr(crash, "REPORTS", tmp_path)
    assert "no crash report" in CliRunner().invoke(app, ["als", "crash"]).stdout
    body = {
        "captureTime": "2026-12-28 11:30:00", "exception": {"type": "EXC_BAD_ACCESS", "signal": "SIGSEGV"},
        "termination": {"namespace": "SIGNAL", "indicator": "Segmentation fault: 11"}, "faultingThread": 1,
        "threads": [{"frames": []}, {"name": "Main", "frames": [
            {"imageIndex": 0, "symbol": "load()"}, {"imageIndex": 1, "imageOffset": 255}]}],
        "usedImages": [{"name": "Live"}, {"name": "Some Plugin"}],
    }  # fmt: skip
    for name, when in (("Live-1.ips", 1), ("Live-2.ips", 2), ("Other-3.ips", 3)):
        (tmp_path / name).write_text(json.dumps({"app_name": "Live", "app_version": "12"}) + "\n" + json.dumps(body))
        os.utime(tmp_path / name, (when, when))
    shown = CliRunner().invoke(app, ["als", "crash"]).stdout.splitlines()
    assert shown[0] == "Live-2.ips: Live 12, 2026-12-28 11:30:00"
    assert "EXC_BAD_ACCESS SIGSEGV" in shown and "thread 1 Main" in shown
    assert shown[-2:] == ["  Live  load()", "  Some Plugin  0xff"]
    every = CliRunner().invoke(app, ["als", "crash", "--all"]).stdout.splitlines()
    assert every == [f"Live-{n}.ips: 12, Live load() < Some Plugin 0xff" for n in (2, 1)]  # the same place both times
