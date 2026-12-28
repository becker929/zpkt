"""What a render's files are named after stays the same.

A job's fingerprint names its file in the cache. If the code is rearranged and a fingerprint changes, every song has
to be made again, and what only Live can make costs a trip to Live. So the fingerprints of a made-up song with every
kind of job in it are written down here, and so is what the importer reads from a set.

When one of these is meant to change (a new ENGINE, a job that is described in another way), write down the new ones.
"""

from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
from typing import Any, NotRequired, get_args, get_origin, get_type_hints

import pytest

from zpkt.daw import importer, jobs, plan
from zpkt.daw.model import MAIN_ID, Project, fingerprint
from zpkt.daw.render import Render

RATE = 44100
FILE = "/a song/hit.wav"


def audio(start: float, end: float, **more: Any) -> dict[str, Any]:
    return {
        "kind": "audio", "name": "hit", "file": FILE, "start": start, "end": end, "warped": False, "mode": 0,
        "from_s": 0.0, "to_s": 1.0, "gain": 1.0, "pitch": 0.0, "fade_in": 0.0, "fade_out": 0.0, "edge_in": True,
        "edge_out": True, "fades": True, "loop": False, "rel": 0.0, "bpm": None, "at_s": 0.0, "free": False,
        "stretchable": False, "plain": True, **more,
    }  # fmt: skip


def midi(*notes: list[float]) -> dict[str, Any]:
    return {"kind": "midi", "name": "", "start": 0.0, "end": 8.0, "loop_start": 0.0, "loop_end": 4.0, "start_rel": 0.0,
            "loop_on": True, "notes": list(notes)}  # fmt: skip


def device(index: int, kind: str, name: str, **more: Any) -> dict[str, Any]:
    return {"kind": kind, "tag": name, "name": name, "on": True, "index": index, "xml": f"xml {name}",
            "print": f"print {name}", "automated": False, "role": "audio", **more}  # fmt: skip


def track(ident: int, name: str, kind: str = "audio", **more: Any) -> dict[str, Any]:
    return {
        "id": ident, "name": name, "kind": kind, "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True,
        "sends": [], "clips": [], "devices": [], "xml": f"xml {name}", "print": f"print {name}", "flags": [], **more,
    }  # fmt: skip


@pytest.fixture
def song(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setattr(os.path, "getmtime", lambda _file: 1.0)  # a clip's file counts by its place, time and size
    monkeypatch.setattr(os.path, "getsize", lambda _file: 2)
    monkeypatch.setattr(plan, "_trusted", None)
    simpler = {"file": FILE, "start": 0, "end": 9, "root": 60, "transpose": 0.0, "volume_db": 0.0, "velocity": 0.4,
               "fade_out_ms": 1.0, "snap": False}  # fmt: skip
    pad = {"name": "kick", "note": 36, "plays": 60, "volume": 1.0, "simpler": simpler, "devices": []}
    keyed = {"device": "Compressor2", "keyed": True, "key_cut": 90.0}
    p = Project.new(tmp_path / "song", "song", 120.0)
    p.data["tracks"] = [
        track(1, "Kick", "midi", clips=[midi([36, 0.0, 1.0, 100.0])], group=5, out="group", sends=[0.5, 0.25],
              devices=[device(0, "live", "DrumGroupDevice", role="instrument", rack={"pads": [pad]}),
                       device(1, "vst3", "EQ", path="/p", state="s", controller="c")]),
        track(2, "Bass", "midi", clips=[midi([40, 0.0, 1.0, 90.0])], volume=0.5, sends=[0.0, 1.0],
              devices=[device(0, "vst3", "Synth", role="instrument", path="/p", state="s", controller="c"),
                       device(1, "live", "Compressor2", native=keyed, key={"track": 1, "tap": "PostFxOut"}),
                       device(2, "live", "Limiter", key={"track": 1, "tap": "TrackOut"}),
                       device(3, "pass", "zpkt loudness")]),
        track(3, "Hits", clips=[audio(0.0, 2.0), audio(2.0, 4.0, warped=False), audio(5.0, 6.0, edge_in=False,
              fade_in=0.01)], pan=-0.5, out="track:4"),
        track(4, "Bus", devices=[device(0, "live", "Saturator"), device(1, "vst2", "Clip", path="/p", state="s")]),
        track(5, "Drums", "group", devices=[device(0, "live", "Eq8", native={"device": "Eq8", "bands": []})]),
        track(10, "Loop", clips=[audio(0.0, 4.0, warped=True, loop=True, bpm=120.0, free=True, fades=False)]),
        track(6, "Stretched", clips=[audio(0.0, 4.0, warped=True, plain=False)], devices=[device(0, "live", "Roar")]),
        track(7, "Late", clips=[audio(0.0, 4.0)], flags=["track delay"], volume=0.5, xml=p.put(b"<AudioTrack />")),
        track(8, "Space", "return", pre=False, devices=[device(0, "vst3", "Verb", path="/p", state="s")]),
        track(9, "Echo", "return", pre=True),
        track(MAIN_ID, "Main", "main", out="none", devices=[device(0, "live", "GlueCompressor")]),
    ]  # fmt: skip
    return p


def jobs_of(render: Render) -> dict[str, dict[str, Any]]:
    for t in render.project.tracks:
        render.pre(t)
        render.post(t)
    return render.jobs


def test_every_job_of_a_song_keeps_its_fingerprint(song: Project) -> None:
    jobs = jobs_of(Render(song, 0.0, 8.0, rate=RATE))
    assert {j["kind"] for j in jobs.values()} == {"clips", "mix", "fader", "refader", "ours", "live"}
    assert {f"{j['kind']} {j['track_name']}": fp for fp, j in jobs.items()} == {
        "ours Kick": "1cdf26160659db2c8dc29bedc1541236",
        "ours Bass": "6841d66a01b15219cad79563a15c66f1",
        "live Bass": "eaf140d83683d1b03a62eb570a6c4046",
        "fader Bass": "54e36ad30a2e7108fc900a092734da8a",
        "clips Hits": "5f31e99ed5009c18f4b62ad6d2dbe108",
        "fader Hits": "ab3ffe160a3c19211033a6ab00b9ce3a",
        "live Bus": "b42cece228844d14bca13c6ce21cf449",
        "ours Drums": "42a5891818bd46249d8d03dd8dd35ab5",
        "clips Loop": "e2cddf4c8bfb64743cf9bc32e3549846",
        "live Stretched": "d9d8e4458fda0d24b1ae57019f43557a",
        "clips Late": "8e9a4472dbb34562425bf2f7a92c3c9c",
        "live Late": "ef6da0c5a547c15744e36fee47fcafd9",
        "refader Late": "8e8afce78b5c49b36e1a730f9f74fd0b",
        "mix Space": "47a95ffaa217f4f0de0f3fba1b69ac1d",
        "ours Space": "977d89334b11cd42f0332a6d6682d92d",
        "mix Echo": "156aea6b84167b0451c49daf2a2edd1f",
        "mix Main": "4fb0ace2767cc153dbcc98da30ebdbc7",
        "live Main": "e3d80d2474b086fd36e708eaf3476b84",
    }
    checks = Render(song, 0.0, 8.0, rate=RATE)
    asked = [checks.plugin_check(song.track("Bus"), 1), checks.reference(song.track("Stretched"))]
    whole = jobs_of(Render(song, 0.0, 8.0, rate=RATE, whole=True, merge=False))
    assert fingerprint(asked, sorted(whole)) == "c08fb2057b33b1071cee951313eadee3"


SET = """<Ableton Creator="made up"><LiveSet><NextPointeeId Value="9" /><Tracks>
<AudioTrack Id="1"><Name><EffectiveName Value="Hits" /></Name><TrackGroupId Value="-1" /><DeviceChain>
  <AudioOutputRouting><Target Value="AudioOut/Main" /></AudioOutputRouting>
  <Mixer><Volume><Manual Value="0.5" /></Volume><Pan><Manual Value="-0.25" /></Pan><Speaker><Manual Value="true" />
    </Speaker><Sends><TrackSendHolder Id="0"><Send><Manual Value="0.5" /></Send></TrackSendHolder></Sends></Mixer>
  <MainSequencer><Sample><ArrangerAutomation><Events>{clips}</Events></ArrangerAutomation></Sample></MainSequencer>
  <DeviceChain><Devices>
    <PluginDevice Id="1"><On><Manual Value="true" /></On><PluginDesc><Vst3PluginInfo Id="0"><Name Value="EQ" />
      <DeviceType Value="2" /><Preset><Vst3Preset Id="1"><ProcessorState>0A0B</ProcessorState>
      <ControllerState>0C</ControllerState></Vst3Preset></Preset></Vst3PluginInfo></PluginDesc></PluginDevice>
    <PluginDevice Id="2"><On><Manual Value="false" /></On><PluginDesc><VstPluginInfo Id="0"><PlugName Value="Clip" />
      <Path Value="/vst/Clip.vst" /><Preset><VstPreset Id="3"><Type Value="1178747752" /><ProgramNumber Value="2" />
      <Buffer>FF00</Buffer></VstPreset></Preset></VstPluginInfo></PluginDesc></PluginDevice>
    <Compressor2 Id="3"><On><Manual Value="true" /></On><SideChain><OnOff><Manual Value="true" /></OnOff><RoutedInput>
      <Routable><Target Value="AudioIn/Track.2/PostFxOut" /></Routable></RoutedInput></SideChain></Compressor2>
  </Devices></DeviceChain></DeviceChain></AudioTrack>
<MidiTrack Id="2"><Name><EffectiveName Value="Kick" /></Name><DeviceChain>
  <MainSequencer><ClipTimeable><ArrangerAutomation><Events>
    <MidiClip Id="0" Time="4"><Name Value="k" /><CurrentEnd Value="8" /><Loop><LoopStart Value="0" /><LoopEnd Value="4" />
      <StartRelative Value="0" /><LoopOn Value="true" /></Loop><Notes><KeyTracks><KeyTrack Id="0"><MidiKey Value="36" />
      <Notes><MidiNoteEvent Time="1" Duration="0.5" Velocity="100" /><MidiNoteEvent Time="0" Duration="0.5"
      Velocity="90" /><MidiNoteEvent Time="2" Duration="1" Velocity="80" IsEnabled="false" /></Notes></KeyTrack>
      </KeyTracks></Notes></MidiClip>
    <MidiClip Id="1" Time="8"><CurrentEnd Value="9" /><Disabled Value="true" /></MidiClip>
  </Events></ArrangerAutomation></ClipTimeable></MainSequencer>
  <DeviceChain><Devices><DrumGroupDevice Id="4"><On><Manual Value="true" /></On><Branches><DrumBranch Id="0">
    <Name><EffectiveName Value="808" /></Name><BranchInfo><ReceivingNote Value="92" /><SendingNote Value="60" /></BranchInfo>
    <MixerDevice><Volume><Manual Value="0.75" /></Volume></MixerDevice><DeviceChain><MidiToAudioDeviceChain><Devices>
      <OriginalSimpler Id="0"><Globals><PlaybackMode Value="1" /></Globals><VolumeAndPan><OneShotEnvelope>
        <SustainMode><Manual Value="0" /></SustainMode></OneShotEnvelope></VolumeAndPan><Player><MultiSampleMap>
        <SampleParts><MultiSamplePart Id="0"><SampleRef><FileRef><Path Value="/a/kick.wav" /></FileRef></SampleRef>
        <SampleEnd Value="99" /></MultiSamplePart></SampleParts></MultiSampleMap></Player></OriginalSimpler>
      <StereoGain Id="1"><On><Manual Value="true" /></On></StereoGain>
    </Devices></MidiToAudioDeviceChain></DeviceChain></DrumBranch></Branches></DrumGroupDevice></Devices></DeviceChain>
</DeviceChain></MidiTrack>
<ReturnTrack Id="3"><Name><EffectiveName Value="Space" /></Name><DeviceChain /></ReturnTrack>
</Tracks><SendsPre><SendPreBool Id="0" Value="true" /></SendsPre><MainTrack><DeviceChain><Mixer><Tempo>
<Manual Value="126" /></Tempo></Mixer></DeviceChain></MainTrack></LiveSet></Ableton>"""


def sample(start: float, end: float, more: str = "", file: str = "/a/hit.wav") -> str:
    return (
        f'<AudioClip Id="0" Time="{start}"><Name Value="hit" /><CurrentEnd Value="{end}" /><SampleRef><FileRef>'
        f'<Path Value="{file}" /></FileRef></SampleRef><Loop><LoopStart Value="0.5" /><LoopEnd Value="1.5" /></Loop>'
        f"{more}</AudioClip>"
    )


def drawn(length: float) -> str:
    return f'<Fades><IsDefaultFadeIn Value="false" /><FadeInLength Value="{length}" /></Fades>'


def marked(bpm: float) -> str:
    return f'<WarpMarkers><WarpMarker SecTime="0" BeatTime="0" /><WarpMarker SecTime="60" BeatTime="{bpm}" /></WarpMarkers>'


def test_each_kind_of_job_holds_what_its_class_says(song: Project) -> None:
    """`Render._job` makes a job from what it is given, so mypy cannot see that nothing is missing: this does."""
    song.data["tracks"][-3]["out"] = "track:4"  # the return called Space into a track: its sound comes late there
    song.track("Bass")["send_moves"] = {"1": [[0.0, 0.5], [8.0, 1.0]]}  # an envelope on what it sends to Echo
    render = Render(song, 0.0, 8.0, rate=RATE)
    render._late = lambda _ret, _into: 64  # type: ignore[method-assign]  # as measured in Live
    made = jobs_of(render)
    render.plugin_check(song.track("Bus"), 1)
    classes = {get_args(get_type_hints(c)["kind"])[0]: c for c in get_args(jobs.Job)}
    assert {j["kind"] for j in made.values()} == set(classes)
    for job in made.values():
        says = get_type_hints(classes[job["kind"]], include_extras=True)
        may = {k for k, v in says.items() if get_origin(v) is NotRequired}
        assert set(says) - may <= set(job) <= set(says), job["kind"]


def test_what_the_importer_reads_from_a_set_stays_the_same(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importer, "VST3_DIRS", (str(tmp_path / "vst3"),))  # the same whatever plug-ins are installed
    (tmp_path / "vst3" / "EQ.vst3").mkdir(parents=True)
    warped = '<IsWarped Value="true" />'
    clips = [
        sample(4, 8),
        sample(0, 4, warped),  # no markers: Live's
        sample(8, 9, '<PitchCoarse Value="1" />'),
        sample(9, 10, drawn(0.0133)),
        sample(10, 11, drawn(0.1)),  # a whole number of samples: Live's
        sample(11, 11.001),  # shorter than its fades: Live's
        sample(12, 13, file="/a/no-suffix"),
        sample(13, 14, '<Disabled Value="true" />'),  # left out
        sample(14, 15, '<Fade Value="false" />'),
        sample(15, 16, warped + marked(126)),  # at the song's tempo: nothing is stretched
        sample(16, 17, warped + marked(120)),  # stretched: Live's
    ]
    als = tmp_path / "made up.als"
    als.write_bytes(gzip.compress(SET.replace("{clips}", "".join(clips)).encode()))
    project = importer.from_als(als, tmp_path / "set")
    hits, kick, space, _main = project.tracks
    assert [(c["start"], c["kind"] == "audio" and c["plain"]) for c in hits["clips"]] == [
        (0.0, False), (4.0, True), (8.0, True), (9.0, True), (10.0, False), (11.0, False), (12.0, False),
        (14.0, True), (15.0, True), (16.0, False),
    ]  # fmt: skip
    assert [d["kind"] for d in hits["devices"]] == ["vst3", "vst2", "live"]
    assert kick["devices"][0]["rack"]["pads"][0]["simpler"]["file"] == "/a/kick.wav" and space["pre"]
    read = json.dumps([project.tempo, project.tracks]).replace(str(tmp_path), "")
    assert fingerprint(read) == "acbfc9ad6dac4b1ee006a93a940890b0"  # the keys' order too: project.json is the same file
