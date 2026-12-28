"""only_reads: the strict test the app's live.read uses before an agent's code runs."""

import pytest

from zpkt.ableton_live.agent import PRELUDE, for_exec, friendly, only_reads, writes
from zpkt.ableton_live.testing import FakeLive, hw002_like


@pytest.mark.parametrize(
    "code",
    [
        "result = song.tempo",
        "result = [t.name for t in song.tracks]",
        "result = song.view.selected_track.name",
        "result = song.tracks[0].clip_slots[0].clip.playing_position",
        "result = song.record_mode",
        "result = len(song.tracks)",
        "out = []\nfor t in song.tracks:\n    out.append(t.name)\nresult = out",
        "found = {}\nfor t in song.tracks:\n    found[t.name] = t.mute\nresult = json.dumps(found)",
        "result = [c.end_time for t in song.tracks for c in t.arrangement_clips]",
        "result = ' '.join(t.name for t in song.tracks).split('/')[0].replace('a', 'b')",
    ],
)
def test_plain_reads_pass(code):
    assert only_reads(code)


@pytest.mark.parametrize(
    "code",
    [
        "song.tempo = 90",
        "song.stop_playing()",
        "setattr(song, 'tempo', 90)",
        "getattr(song, 'stop_playing')()",
        "f = song.stop_playing\nf()",
        "[song.start_playing][0]()",
        "exec('song.tempo = 90')",
        "eval('1')",
        "song.__class__",
        "import os",
        "result = (",
        "for song.tempo in [130]: pass",
        "for song.tracks[0].mute, _x in [(1, 2)]: pass",
        "result = [0 for song.tempo in [130]]",
        "with thing() as song.tempo: pass",
        "clip.apply_note_modifications(notes)",
        "app.press_current_dialog_button(0)",
        "out = []\nout = song.tracks[0].clips\nout.append(1)",
        "out = {}\nfor out in song.tracks: out['mute'] = 1",
        "out = []\ndef f(out): out.clear()\nf(song)",
        "out = [song]\nout[0].tempo = 90",
        "json = song\njson.stop_playing()",
    ],
)
def test_anything_that_may_change_live_or_hides_what_it_does_is_refused(code):
    assert not only_reads(code)


def test_the_bypasses_are_ones_the_old_test_misses():
    assert not writes("setattr(song, 'tempo', 90)")
    assert not only_reads("setattr(song, 'tempo', 90)")


@pytest.mark.parametrize(
    "code", ["song.tempo", "result = param(tracks[0].devices[0], 'x').value", "print(song.tempo, len(song.tracks))"]
)
def test_what_exec_sends_for_a_read_is_still_a_read(code):
    """The app judges the whole of what it is sent, the helpers that `exec` puts in front included."""
    assert only_reads(for_exec(friendly(code)[0]))


def test_code_that_changes_live_or_selects_gets_every_helper():
    for code in ("set_norm(p, 0.5)", "select_track(tracks[0])"):
        assert for_exec(code).startswith(PRELUDE)


def test_print_shows_what_was_read_and_a_result_wins():
    with FakeLive(hw002_like()) as live:
        assert live.run(for_exec(friendly("print(song.tempo)\nprint('two', 2)")[0])) == f"{live.song.tempo}\ntwo 2"
        assert live.run(for_exec(friendly("print('no')\nresult = 5")[0])) == 5
