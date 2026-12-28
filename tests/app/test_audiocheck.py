"""The checks of the Listen chain, and the checks of those checks: the test tone (400 Hz, its peak 8 dB under full
scale) measured back from itself, from the app's stream by a plain client, and from the page's player in WebKit; the
audio log; and `zpkt app check-audio` with nothing asked of Live. The capture is made up and no sound is heard."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from tests.app.conftest import wait_for
from tests.app.test_listen import listening  # noqa: F401  (the fixture)
from zpkt.app import audiocheck
from zpkt.app.listen import log as audio_log
from zpkt.app.listen import probe


def test_the_tone_measures_as_itself_and_faults_are_named():
    for rate in (44100, 48000):
        m = probe.measure(probe.tone(rate, 1.0), rate)
        assert (m["hz"], m["peak_db"], m["rms_db"], m["holes"], m["balance_db"]) == (400.0, -8.0, -11.01, 0, 0.0)
        assert m["pure"] > 0.999 and probe.tone_faults(m) == []
    assert probe.tone_faults(probe.measure(probe.tone(48000, 1.0, hz=440.0), 48000)) == ["440 Hz, not 400"]
    quiet = probe.measure(probe.tone(48000, 1.0, dbfs=-20.0), 48000)
    assert probe.tone_faults(quiet) == ["a peak of -20 dBFS, not -8", "an RMS of -23.01 dBFS, not -11.01"]
    assert probe.tone_faults(quiet, level=False) == []
    assert probe.tone_faults(probe.measure(bytes(48000 * 4), 48000)) == ["silence"]
    holed = bytearray(probe.tone(48000, 1.0))
    holed[40000:42000] = bytes(2000)  # 500 frames of nothing: a dropout of about 10 ms
    faults = probe.tone_faults(probe.measure(bytes(holed), 48000))
    assert any("hole" in f for f in faults)
    one_side = bytearray(probe.tone(48000, 1.0))
    one_side[2::4], one_side[3::4] = bytes(48000), bytes(48000)  # the right channel silent
    assert probe.measure(bytes(one_side), 48000)["balance_db"] == 0.0  # nothing to compare: said as no difference
    assert probe.measure(b"", 48000)["seconds"] == 0.0


def test_the_tone_listener_keeps_time_and_loops_without_a_click():
    t = probe.ToneListener(44100)
    pcm = b"".join(t.get() for _ in range(60))  # 1.2 s: over the join of its one second
    m = probe.measure(pcm, 44100)
    assert probe.tone_faults(m) == [] and m["seconds"] == pytest.approx(1.2, abs=0.01)


def test_the_tone_file_is_the_tone(tmp_path):
    import soundfile as sf

    path = probe.write_wav(tmp_path / "deep" / "tone.wav", 44100, 2.0)
    data, rate = sf.read(str(path), dtype="int16")
    assert rate == 44100 and data.shape == (88200, 2)
    assert probe.tone_faults(probe.measure(data.tobytes(), rate)) == []


def test_the_stream_gives_the_tone_to_a_plain_client_and_the_log_says_so(listening):  # noqa: F811
    rate, pcm = audiocheck.read_stream(listening.rig.url, 1.0, tone_on=True)
    assert rate == 48000 and probe.tone_faults(probe.measure(pcm, rate)) == []
    assert listening.source.streams == []  # no capture ran for it
    with urllib.request.urlopen(listening.rig.url + "/app/listen/stream.pcm?tone=1&rate=44100", timeout=10) as r:
        assert r.headers["X-Audio-Format"] == "s16le;rate=44100;channels=2"
        assert probe.tone_faults(probe.measure(r.read(44100 * 4), 44100)) == []
    with pytest.raises(urllib.error.HTTPError) as bad:
        urllib.request.urlopen(listening.rig.url + "/app/listen/stream.pcm?tone=1&rate=8000", timeout=10)
    assert bad.value.code == 400

    # the capture's own stream, and what the log kept of all of it
    rate, pcm = audiocheck.read_stream(listening.rig.url, 0.5)
    assert rate == 48000 and len(pcm) == 24000 * 4

    def events():
        code, body = listening.rig.get("/app/listen/log")
        assert code == 200
        return [e["event"] for e in body["events"]]

    assert wait_for(lambda: "listener left" in events() and events().count("tone ended") == 2)
    kept = events()
    assert kept.count("tone started") == 2 and "capture started" in kept and "listener joined" in kept
    assert kept.index("capture started") < kept.index("listener joined") < kept.index("listener left")
    assert wait_for(lambda: "capture stopped" in events())  # nobody listens: the capture ends, and the log says why


def test_the_log_keeps_one_peak_a_second(monkeypatch):
    kept = audio_log.AudioLog()
    now = [1000.0]
    monkeypatch.setattr(audio_log.time, "time", lambda: now[0])
    kept.heard(probe.tone(48000, 0.02))
    kept.heard(bytes(960 * 4))
    now[0] = 1001.2
    kept.heard(bytes(960 * 4))
    now[0] = 1002.5
    kept.heard(bytes(4))
    assert kept.read()["levels"] == [[1000.0, -8.0], [1001.0, -120.0]]
    assert audio_log.peak_db(b"") == -120.0 and audio_log.peak_db(b"\x00\x80") == 0.0


@pytest.mark.browser  # it opens a WebKit of its own
def test_check_audio_passes_its_own_stages_and_names_the_first_break(listening, capsys, monkeypatch):  # noqa: F811
    pytest.importorskip("playwright.sync_api")
    said = []
    stages = {s.name: s for s in audiocheck.check(listening.rig.url, live=False, say=said.append)}
    if stages["browser-tone"].state == "skipped":
        pytest.skip("WebKit is not available")
    assert [s.name for s in said] == list(audiocheck.STAGES)
    assert {n: s.state for n, s in stages.items() if s.state != "skipped"} == {
        "tone": "ok", "stream-tone": "ok", "browser-tone": "ok", "log": "ok",
    }  # fmt: skip
    heard = stages["browser-tone"].found
    assert (heard["hz"], heard["holes"]) == (400.0, 0) and abs(heard["peak_db"] + 8.0) <= 0.1, heard
    assert heard["stats"]["mode"] == "pcm"

    # the command: the same without the browser, as words and as JSON
    assert audiocheck.main(["--web", listening.rig.url, "--no-live", "--no-browser"]) == 0
    out = capsys.readouterr().out
    assert (
        "ok       stream-tone   400 Hz, peak -8 dBFS" in out and "Sound gets from Live to the page. Not checked:" in out
    )
    assert audiocheck.main(["--web", listening.rig.url, "--no-live", "--no-browser", "--json"]) == 0
    assert [s["name"] for s in json.loads(capsys.readouterr().out)] == list(audiocheck.STAGES)

    # a stream that is not the tone is a failure of that stage, by name
    monkeypatch.setattr(audiocheck, "read_stream", lambda *a, **k: (48000, probe.tone(48000, 1.0, hz=440.0)))
    assert audiocheck.main(["--web", listening.rig.url, "--no-live", "--no-browser"]) == 1
    assert "The sound's way breaks at: stream-tone. 440 Hz, not 400" in capsys.readouterr().out


@pytest.mark.browser  # so does this one
def test_the_check_page_says_what_it_hears(listening):  # noqa: F811
    pytest.importorskip("playwright.sync_api")
    try:
        page = audiocheck.Browser(listening.rig.url)
    except Exception as exc:
        pytest.skip(f"WebKit is not available: {str(exc)[:80]}")
    try:
        pg = page.page
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        assert pg.locator("#verdict").inner_text() == "Tap Listen"
        page.tone(True)
        assert pg.locator("#tone").get_attribute("aria-pressed") == "true"
        page.listen()
        pg.wait_for_selector("#verdict.ok")
        assert pg.locator("#verdict").inner_text() == "The tone arrives as sent: 400 Hz, −8 dBFS"
        assert pg.locator("#hz").inner_text() == "400.0" and pg.locator("#peak").inner_text() == "-8.0"
        assert (
            "tone started" in pg.locator("#maclog").inner_text()
            and "tone on=true" in pg.locator("#pagelog").inner_text()
        )
        # the tone off: the capture's stream plays through the same player, with no new tap
        page.tone(False)
        pg.wait_for_function("document.querySelector('#verdict').textContent === 'Sound from Live'")
        assert pg.evaluate("zpktListen.state") == "on" and "capturing" in pg.locator("#source").inner_text()
        assert pg.evaluate("document.documentElement.scrollHeight <= innerHeight") and errors == []
    finally:
        page.close()
