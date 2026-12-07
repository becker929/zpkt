"""The audio log (zpkt.app.audiolog) and the fingerprints it keeps measurements by (zpkt.live.soundstate): what is
measured once is known, bar by bar, while the track is unchanged, and out of date once it changes. On FakeLive, with
the Export dialog stood in (tests/app/test_bounce.py)."""

from __future__ import annotations

import numpy as np
import pytest

from tests.app.test_bounce import SR, ask, exports, tone  # noqa: F401  (exports is a fixture)
from zpkt.app import audiolog
from zpkt.audio.meters import loudness
from zpkt.live import soundstate


def a_synth(rig):
    """A MIDI track of the fake set with one clip of a few notes over bars 5 to 8."""
    rig.live.run(
        "import Live\nt = song.create_midi_track(-1)\nt.name = 'Synth'\nc = t.create_midi_clip(16.0, 16.0)\n"
        "c.add_new_notes(tuple(Live.Clip.MidiNoteSpecification(pitch=60 + i, start_time=float(i), duration=1.0,"
        " velocity=100) for i in range(4)))"
    )
    track = rig.track("Synth")
    return track, track.arrangement_clips[-1]


# ---- loudness from blocks --------------------------------------------------------------------------------------------


def test_the_loudness_of_bars_from_their_blocks_is_the_loudness_of_the_audio():
    rng = np.random.default_rng(1)
    bar_s = 1.5
    quiet, loud = tone(220, 0.05, 4 * bar_s), tone(880, 0.4, 4 * bar_s) * (1 + 0.3 * rng.standard_normal(1))
    mono = np.concatenate([quiet, loud])
    x = np.column_stack([mono, mono * 0.8])
    bars = audiolog.bar_blocks(x, SR, 9, bar_s)
    assert sorted(bars) == list(range(9, 17))
    assert all(len(p) == 15 for p, _ in bars.values())  # 1.5 s of 100 ms blocks
    whole = audiolog.gated([[p for b in sorted(bars) for p in bars[b][0]]])
    assert whole["lufs"] == pytest.approx(loudness.integrated(x, SR), abs=0.2)
    second = audiolog.gated([[p for b in range(13, 17) for p in bars[b][0]]])
    assert second["lufs"] == pytest.approx(loudness.integrated(x[int(6 * SR) :], SR), abs=0.2)
    assert audiolog.gated([[1e-12] * 20])["silent"] is True


# ---- fingerprints --------------------------------------------------------------------------------------------------


def test_a_fingerprint_changes_with_the_sound_and_only_with_it(rig):
    track, _ = a_synth(rig)
    before = soundstate.states(rig.desk.conn)
    assert before == soundstate.states(rig.desk.conn)  # the same set reads the same
    assert before["spans"][track.name] == [16.0, 32.0] and before["spans"]["Kick bus"] is None
    rig.live.run(
        "import Live\nc = [t for t in song.tracks if t.name == 'Synth'][0].arrangement_clips[-1]\n"
        "c.add_new_notes((Live.Clip.MidiNoteSpecification(pitch=72, start_time=8.0, duration=1.0, velocity=90),))"
    )
    after = soundstate.states(rig.desk.conn)
    assert after["tracks"][track.name] != before["tracks"][track.name] and after["mix"] != before["mix"]
    assert all(after["tracks"][n] == h for n, h in before["tracks"].items() if n != track.name)  # the others, not
    track.mixer_device.volume.value = 0.5
    assert soundstate.states(rig.desk.conn)["tracks"][track.name] != after["tracks"][track.name]
    mix = soundstate.states(rig.desk.conn)["mix"]
    rig.track("mon A").mute = not rig.track("mon A").mute  # the monitor's tracks are never part of the mix
    assert soundstate.states(rig.desk.conn)["mix"] == mix


# ---- bounce, log, known ------------------------------------------------------------------------------------------


def test_a_bounce_is_logged_and_known_until_the_track_changes(rig, exports):  # noqa: F811
    track, _ = a_synth(rig)
    code, got = ask(rig, "audio.known", {"what": track.name})
    assert code == 200 and got["known"][0]["bars"] == [5, 8] and "unknown" in got["known"][0], got
    code, got = ask(rig, "render.bounce", {"what": track.name})  # no bars: where its clips are
    assert code == 200 and got["files"][0]["bars"] == [5, 8], got
    assert (exports[-1]["start"], exports[-1]["length"]) == (16.0, 16.0)
    sheet = got["files"][0]
    # the same again: nothing changed, so that bounce, with no export
    code, again = ask(rig, "render.bounce", {"what": track.name})
    assert code == 200 and len(exports) == 1 and again["nothing_changed"] is True
    assert again["files"][0]["file"] == sheet["file"] and again["files"][0]["lufs"] == sheet["lufs"]
    assert "unchanged_since" in again["files"][0]
    # known without a bounce, as loud as the bounce said, and for part of its bars too
    code, got = ask(rig, "audio.known", {"what": track.name})
    (one,) = got["known"]
    assert one["loudness"]["lufs"] == pytest.approx(sheet["lufs"], abs=0.3) and one["loudness"]["bars_known"] == 4
    assert one["readings"][0]["source"] == "bounce" and one["readings"][0]["numbers"]["lufs"] == sheet["lufs"]
    part = ask(rig, "audio.known", {"what": track.name, "bars": [6, 12]})[1]["known"][0]["loudness"]
    assert part["bars_known"] == 3 and part["bars_missing"] == [[9, 12]] and set(part["by_bar_lufs"]) == {"6", "7", "8"}
    # a change to the track: what was measured is out of date, and a bounce exports again
    track.mixer_device.volume.value = 0.3
    one = ask(rig, "audio.known", {"what": track.name})[1]["known"][0]
    assert "loudness" not in one and one["out_of_date"]["loudness"]["lufs"] == pytest.approx(sheet["lufs"], abs=0.3)
    assert ask(rig, "render.bounce", {"what": track.name})[0] == 200 and len(exports) == 2
    # the list: every track, where its clips are, what is current
    rows = {r["what"]: r for r in ask(rig, "audio.known")[1]["tracks"]}
    assert rows[track.name]["clips_bars"] == [5, 8] and rows[track.name]["current"] is True
    assert "mix" in rows and not any(w.startswith("mon ") for w in rows)


def test_every_measurement_goes_into_the_log(rig, exports):  # noqa: F811
    _, got = ask(rig, "render.bounce", {"what": ["mix", "Kick bus"], "bars": [1, 8]})
    mix, kick = (f["file"] for f in got["files"])
    assert ask(rig, "render.measure", {"file": mix, "detail": "spectrum", "bars": [2, 3]})[0] == 200
    assert ask(rig, "render.measure", {"file": mix, "against": kick})[0] == 200
    log = rig.desk.audio_log
    name = rig.desk.settings.set_name
    details = [r["detail"] for r in log.readings(name, "mix", limit=10)]
    assert details == ["summary against", "summary", "spectrum", "summary"]  # newest first; the bounce's is last
    spectrum = log.readings(name, "mix", detail="spectrum")[0]
    assert (
        spectrum["bars"] == [2, 3]
        and spectrum["source"] == "measure"
        and len(spectrum["numbers"]["third_octaves_db"]) > 20
    )
    assert (
        log.readings(name, "mix", detail="spectrum")[0]["state"]
        == log.readings(name, "mix", source="bounce")[0]["state"]
    )  # a bounce's measurements are of the sound the bounce was
    assert [r["detail"] for r in log.readings(name, "Kick bus", limit=10)] == ["summary", "summary"]
