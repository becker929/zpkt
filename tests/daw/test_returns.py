"""Sends and returns as Live plays them (zpkt.daw.returns): a return that plays into a track is late there, a
return set to "Pre" takes the sender before its fader, and Live is asked once how late."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.ableton_live import als
from zpkt.daw import logbook, plan, returns
from zpkt.daw.model import MAIN_ID, Project
from zpkt.daw.render import Render

RATE = 44100
TEMPO = 120.0  # a beat is 22050 frames


def track(ident: int, name: str, kind: str = "audio", **more: Any) -> dict[str, Any]:
    return {
        "id": ident, "name": name, "kind": kind, "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True,
        "sends": [], "clips": [], "devices": [], "xml": f"xml-{ident}", "flags": [], **more,
    }  # fmt: skip


def clip(file: Path) -> dict[str, Any]:
    return {
        "kind": "audio", "file": str(file), "start": 0.0, "end": 2.0, "from_s": 0.0, "to_s": 0.0, "gain": 1.0,
        "pitch": 0, "fade_in": 0, "fade_out": 0, "plain": True, "edge_in": False, "edge_out": False,
    }  # fmt: skip


@pytest.fixture(autouse=True)
def all_trusted() -> Any:
    plan.use_trust(None)
    yield
    plan.use_trust(None)


@pytest.fixture
def project(tmp_path: Path) -> Project:
    """A sender, a bus, a return that plays into the bus, and the main."""
    rng = np.random.default_rng(3)
    noise = tmp_path / "noise.wav"
    sf.write(noise, (rng.standard_normal((RATE, 2)) * 0.1).astype(np.float32), RATE, subtype="FLOAT")
    p = Project.new(tmp_path / "proj", "song", TEMPO)
    p.data["tracks"] = [
        track(1, "sender", clips=[clip(noise)], sends=[0.5], volume=0.5, pan=-1.0),
        track(2, "bus"),
        track(3, "echo", "return", out="track:2", sends=[0.0]),
        track(MAIN_ID, "Main", "main", out="none"),
    ]
    p.save()
    return p


def sound(render: Render, name: str) -> np.ndarray:
    fp = render.post(render.project.track(name))
    assert fp is not None
    render.run([name])
    return render.load(fp)


def test_a_return_that_plays_into_a_track_is_late_there(project: Project) -> None:
    project.data["late"] = {"key": returns.key(project), "3": {str(RATE): 5}}
    sender = sound(Render(project, 0.0, 2.0, rate=RATE), "sender")
    bus = sound(Render(project, 0.0, 2.0, rate=RATE), "bus")
    assert not bus[:, :5].any()
    np.testing.assert_allclose(bus[:, 5:], sender[:, :-5] * 0.5, atol=1e-7)
    echo = sound(Render(project, 0.0, 2.0, rate=RATE), "echo")  # the return's own sound is not moved
    np.testing.assert_allclose(echo, sender * 0.5, atol=1e-7)


def test_a_return_that_plays_into_the_main_is_on_time(project: Project) -> None:
    project.track("echo")["out"] = "main"
    project.track("sender")["out"] = "none"
    render = Render(project, 0.0, 2.0, rate=RATE)
    np.testing.assert_allclose(sound(render, "Main"), sound(render, "echo"), atol=1e-7)
    assert not [j for j in render.jobs.values() if j["kind"] == "late"]


def test_a_delay_measured_for_other_devices_does_not_count(project: Project) -> None:
    project.data["late"] = {"key": returns.key(project), "3": {str(RATE): 5}}
    assert returns.known(project, project.track("echo"), RATE) == 5
    assert returns.known(project, project.track("echo"), 48000) is None  # Live counts its delays a rate each
    project.track("bus")["devices"] = [{"index": 0, "kind": "live", "name": "Limiter", "on": True, "print": "x"}]
    assert returns.known(project, project.track("echo"), RATE) is None
    said: list[str] = []
    render = Render(project, 0.0, 2.0, rate=RATE, log=said.append)
    assert not [j for j in render.jobs.values() if j["kind"] == "late"] and render._input(project.track("bus"))
    assert any("has not been measured" in line for line in said)


def test_a_return_set_to_pre_takes_the_sender_before_its_fader(project: Project) -> None:
    project.track("echo")["out"] = "main"
    after = sound(Render(project, 0.0, 2.0, rate=RATE), "echo")
    project.track("echo")["pre"] = True
    render = Render(project, 0.0, 2.0, rate=RATE)
    before = sound(render, "echo")
    plain = render.load(render.pre(project.track("sender")))  # before the fader at 0.5 and the balance to the left
    np.testing.assert_allclose(before, plain * 0.5, atol=1e-7)
    assert not after[1].any() and before[1].any()
    project.track("sender")["on"] = False  # a track that is switched off sends nothing, before the fader either
    assert Render(project, 0.0, 2.0, rate=RATE).post(project.track("echo")) is None


def mixer(volume: float = 0.7, send: str = returns.SEND_OFF) -> str:
    return (
        f'<Mixer><Sends><TrackSendHolder Id="0"><Send><Manual Value="{send}" /></Send></TrackSendHolder></Sends>'
        f'<Speaker><Manual Value="false" /></Speaker><Volume><Manual Value="{volume}" /></Volume>'
        '<Pan><Manual Value="0.3" /></Pan></Mixer>'
    )


def a_set(path: Path) -> Path:
    def one(tag: str, ident: int, name: str, devices: str = "") -> str:
        return (
            f'<{tag} Id="{ident}"><Name><EffectiveName Value="{name}" /><UserName Value="{name}" /></Name>'
            f"<DeviceChain>{mixer(send='0.25')}<DeviceChain><Devices>{devices}</Devices></DeviceChain></DeviceChain>"
            f"</{tag}>"
        )

    limiter = '<Limiter Id="0"><On><Manual Value="true" /></On></Limiter>'
    xml = (
        '<Ableton MajorVersion="5" MinorVersion="12.0" Creator="test"><LiveSet><Tracks>'
        + one("AudioTrack", 1, "sender")
        + one("AudioTrack", 2, "bus", limiter)
        + one("ReturnTrack", 3, "A-echo")
        + "</Tracks><MainTrack><DeviceChain><DeviceChain><Devices>"
        + limiter
        + "</Devices></DeviceChain></DeviceChain></MainTrack></LiveSet></Ableton>"
    )
    als.save(ET.ElementTree(ET.fromstring(xml)), path)
    return path


class Door:
    """Stands for Live: writes the stems of the copy, with the return 7 samples late in the bus."""

    def __init__(self, late: int = 7, level: float = 1.0) -> None:
        self.asked: list[str] = []
        self.late, self.level = late, level

    def spare(self, names: tuple[str, str]) -> str:
        return names[0]

    def export(self, project: Project, name: str, start: float, end: float, rate: int, out: Path) -> None:
        self.asked.append(name)
        root = als.load(Path(project.data["source"]["als"]).parent / f"{name}.als").getroot()
        assert not [on for on in root.iter("On") if on.find("Manual").get("Value") != "false"]  # type: ignore[union-attr]
        names = [t.find("Name/EffectiveName").get("Value") for t in root.findall("LiveSet/Tracks/*")]  # type: ignore[union-attr]
        sends = [t.find(".//Send/Manual").get("Value") for t in root.findall("LiveSet/Tracks/*")]  # type: ignore[union-attr]
        assert names == ["p1", "p2", "p3"] and sends == ["1", returns.SEND_OFF, returns.SEND_OFF]
        bus = root.findall("LiveSet/Tracks/*")[1]
        assert bus.find(".//Volume/Manual").get("Value") == "1"  # type: ignore[union-attr]
        assert bus.find(".//Speaker/Manual").get("Value") == "true"  # type: ignore[union-attr]
        frames = int((end - start) * 60.0 / project.tempo * rate)
        noise = np.random.default_rng(5).standard_normal((frames, 2)) * 0.1 * self.level
        late = np.zeros_like(noise)
        late[self.late :] = noise[: frames - self.late]
        for file, audio in (("p1", noise), ("A-p3", noise), ("p2", late)):  # Live puts a return's letter first
            sf.write(out.with_name(f"{out.stem} {file}.wav"), audio, rate, subtype="FLOAT")


def test_live_is_asked_once_how_late_a_return_is(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from zpkt.audio import audiolog

    book = audiolog.AudioLog(tmp_path / "audio.db")
    monkeypatch.setattr(logbook, "_log", lambda _file=None: book)
    project.data["source"] = {"als": str(a_set(tmp_path / "song_x.als"))}
    project.save()
    door, said = Door(), []
    render = Render(project, 0.0, 2.0, rate=RATE, live=door, log=said.append)
    assert render._input(project.track("bus"))
    assert [j["samples"] for j in render.jobs.values() if j["kind"] == "late"] == [7]
    assert any("echo plays into bus 7 samples late" in line for line in said)
    assert Project.load(project.dir).data["late"]["3"] == {str(RATE): 7}
    again = Project.load(project.dir)
    assert returns.known(again, again.track("echo"), RATE) == 7
    other = Render(again, 0.0, 2.0, rate=RATE, live=door)
    assert other._input(again.track("bus")) and len(door.asked) == 1  # the project knows: Live is not asked again
    assert not list((project.dir / "patch").glob("late-*"))  # the stems are gone once they are read
    kept = [r for r in book.readings("song_x", "echo") if r["detail"] == "delay"]
    assert [r["numbers"]["late_samples"] for r in kept] == [7]


def test_an_answer_that_does_not_add_up_is_no_answer(project: Project, tmp_path: Path) -> None:
    project.data["source"] = {"als": str(a_set(tmp_path / "song_x.als"))}
    project.save()
    said: list[str] = []
    render = Render(project, 0.0, 2.0, rate=RATE, live=Door(level=0.0), log=said.append)  # nothing came out
    assert render._input(project.track("bus")) and not [j for j in render.jobs.values() if j["kind"] == "late"]
    assert any("could not be measured" in line for line in said) and "late" not in Project.load(project.dir).data
    with pytest.raises(returns.NotMeasured):
        returns.measure(project, RATE, Door(late=returns.SPAN + 50))  # later than a return is looked for


def test_the_track_that_is_sent_is_not_on_the_returns_way_out(project: Project) -> None:
    made = returns.plan(project)
    assert made["senders"] == {"3": 1} and (made["start"], made["end"]) == (0.0, returns.WINDOW)
    project.track("sender")["out"] = "track:2"  # plays into the bus as well: still not on the way from the bus out
    assert returns.plan(project)["senders"] == {"3": 1}
    project.track("sender")["clips"] = []
    with pytest.raises(returns.NotMeasured):
        returns.plan(project)


def test_the_progress_page_says_how_late_a_return_is(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from zpkt.app.adapters import daw as daw_adapter
    from zpkt.app.mounts import Request
    from zpkt.daw import runs, trust

    monkeypatch.setattr(runs, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(trust, "path", lambda: tmp_path / "home" / "trust.json")
    runs.register(project)

    def late() -> Any:
        reply = daw_adapter.DawMount().handle(
            Request("GET", "/daw/state.json", "/state.json", {}, lambda _n: None, None)
        )
        return json.loads(reply.body)["projects"][0]["late"]

    assert late() == [{"name": "echo", "into": "bus", "samples": None}]
    returns.keep(project, {3: 68}, RATE)
    assert late() == [{"name": "echo", "into": "bus", "samples": 68}]
