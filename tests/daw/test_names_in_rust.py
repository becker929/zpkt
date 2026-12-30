"""Tracks get other names, go into groups and go away (`zpkt-project/src/names.rs`), and the sound tells whether it is right.

Built and named by CI, as for test_rust_program.py: `ZPKT_RUST_PROGRAM` is the program."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tests.daw.chat_song import a_song
from tests.daw.test_liveset import a_set
from zpkt.ableton_live import config
from zpkt.daw import edits, importer, liveset, plan, runs, substitute
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.render import Render

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")
NAME = "night"
TRADED = {"Kick": "Hats", "Hats": "Kick", "Pad": "Warm pad", "Tops": "Top group", "Reverb": "Hall"}
KNOBS = {
    "device": "Compressor2", "ratio": 4.0, "attack": 5.0, "release": 80.0, "knee": 0.0, "peak": True, "look": 0, "gain": 0.0,
    "makeup": False, "wet": 1.0, "key_cut": None, "threshold": 0.05,
}  # fmt: skip


@pytest.fixture
def song(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    """The chat's song, with a pad that the kick ducks, a send, and tracks that hold nothing."""
    for name, value in {"ZPKT_PROGRAM": PROGRAM, "ZPKT_RIG_CONFIG": str(tmp_path / "rig.toml"), "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "off"}.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    config.rig.cache_clear()
    plan.use_trust(None)
    made = a_song(tmp_path, NAME)
    pad = made.track("Pad")
    pad["devices"] = [
        {"index": 0, "name": "Squeeze", "kind": "live", "tag": "Compressor2", "on": True, "native": dict(KNOBS), "xml": "",
         "automated": False, "role": "audio", "print": "squeeze", "key": {"track": 1, "tap": "PreFxOut"}},
    ]  # fmt: skip
    made.save()
    return made


def zpkt(*words: str, code: int = 0) -> str:
    env = {**os.environ, "ZPKT_DAW_RUST": "on"}
    ran = subprocess.run([PROGRAM, "daw", *words], env=env, capture_output=True, text=True)
    assert ran.returncode == code, ran.stdout + ran.stderr
    return ran.stdout + ran.stderr


def now(song: Project) -> Project:
    return Project.load(song.dir)


def names(song: Project) -> list[str]:
    return [track["name"] for track in now(song).tracks]


def rendered(track: str = "Main") -> tuple[np.ndarray, int]:
    """The sound, and how many of its parts had to be made."""
    said = json.loads(zpkt("render", NAME, "--json", *(["--track", track] if track != "Main" else [])))
    return sf.read(said["files"][track]["file"])[0], said["counts"]["jobs"] - said["counts"]["cached"]


def jobs(project: Project) -> set[str]:
    """What a render would make, by its fingerprints."""
    ours = Render(project)
    ours.post(ours.project.track("Main"))
    return set(ours.jobs)


def test_new_names_change_no_sound_and_make_nothing_again(song: Project) -> None:
    was, _made = rendered()
    before = jobs(now(song))
    zpkt("set", NAME, f"+names {json.dumps(TRADED)}", "Clap.name=Snap")
    assert names(song) == ["Hats", "Kick", "Snap", "Warm pad", "Top group", "Hall", "Main"]
    after, made = rendered()
    assert np.array_equal(was, after) and made == 0 and jobs(now(song)) == before


def test_an_edit_after_a_new_name_is_about_the_new_one(song: Project) -> None:
    kick = now(song).track("Kick")["id"]
    zpkt("set", NAME, f"+names {json.dumps(TRADED)}", "Hats.volume=-20dB")
    assert next(t for t in now(song).tracks if t["id"] == kick)["volume"] == pytest.approx(0.1)
    # The same lines, made once more from the start, make the same song: so an import does.
    again = edits.apply(song, now(song).data["edits"])
    assert again.data["tracks"] == now(song).data["tracks"]


def test_a_stand_in_finds_its_track_by_the_name_in_the_set(song: Project) -> None:
    rows = [{"track": "Pad", "tag": "Compressor2", "index": 0, "with": [{"name": "Ours", "native": {**KNOBS, "threshold": 0.01}}]}]  # fmt: skip
    (song.dir / substitute.FILE).write_text(json.dumps(rows))
    was, _made = rendered()
    zpkt("set", NAME, '+names {"Pad":"Clap","Clap":"Pad"}')
    said = zpkt("render", NAME, "--json")
    assert "left out" not in said and np.array_equal(rendered()[0], was)
    heard = list[str]()
    stood = substitute.applied(now(song), heard.append)
    assert not heard and [d["name"] for d in stood.track("Clap")["devices"]] == ["Ours"]
    zpkt("set", "--", NAME, "-track Clap")
    assert "left out" not in zpkt("render", NAME, "--json")
    substitute.applied(now(song), heard.append)
    assert not heard


def test_what_holds_nothing_goes_and_nobody_hears_it(song: Project) -> None:
    zpkt("set", NAME, "+group Spare", "+track Noise audio out=Spare", "+track Bell midi", "+track Drum bus audio")
    zpkt("set", NAME, "+track Loose audio out=Drum bus", "Pad.name=Warm pad")
    was, _made = rendered()
    assert (
        zpkt("set", "--", NAME, "-empty").splitlines()[-1].strip()
        == '-tracks ["Spare","Noise","Bell","Drum bus","Loose"]'
    )
    assert names(song) == ["Kick", "Hats", "Clap", "Warm pad", "Tops", "Reverb", "Main"]
    after, made = rendered()
    assert np.array_equal(was, after) and made == 0
    assert "no track is empty" in zpkt("set", "--", NAME, "-empty", code=1)


def test_what_goes_is_not_heard_and_the_rest_is(song: Project) -> None:
    """The song without a track sounds as with the track switched off, and the others play on past a group that went."""
    zpkt("save", NAME, "all")
    zpkt("set", NAME, "Hats.on=false", "Clap.on=false")
    off, _made = rendered()
    zpkt("open", NAME, "all")
    zpkt("set", "--", NAME, "-track Tops")
    assert names(song) == ["Kick", "Pad", "Reverb", "Main"]
    assert np.array_equal(rendered()[0], off)
    zpkt("open", NAME, "all")
    was, _made = rendered()
    zpkt("set", "--", NAME, "-group Tops")
    assert names(song) == ["Kick", "Hats", "Clap", "Pad", "Reverb", "Main"]
    assert np.abs(rendered()[0] - was).max() < 1e-6  # the group added its two first, so the last digits differ
    zpkt("open", NAME, "all")
    zpkt("set", NAME, "Kick.on=false")
    no_kick, _made = rendered()
    zpkt("open", NAME, "all")
    zpkt("set", "--", NAME, "-track Kick")  # the pad is ducked by nothing now
    assert now(song).track("Pad")["devices"][0]["key"]["track"] is None
    assert np.array_equal(rendered()[0], no_kick)


def test_a_group_moves_what_is_in_it(song: Project) -> None:
    was, _made = rendered()
    zpkt("set", NAME, "+group Low", "Kick.group=Low", "Pad.group=Low")
    assert names(song) == ["Low", "Kick", "Pad", "Hats", "Clap", "Tops", "Reverb", "Main"]
    assert np.abs(rendered()[0] - was).max() < 1e-6
    zpkt("save", NAME, "grouped")
    zpkt("set", NAME, "Low.on=false")
    low_off, _made = rendered()
    zpkt("open", NAME, "grouped")
    zpkt("set", NAME, "Kick.group=none", "Low.on=false")  # the kick plays past the group again
    kick_back, _made = rendered()
    zpkt("set", NAME, "Kick.on=false")
    assert np.array_equal(rendered()[0], low_off) and np.abs(kick_back - low_off).max() > 0.1


def test_an_older_version_brings_the_old_names_back(song: Project) -> None:
    zpkt("save", NAME, "as it was")
    old = names(song)
    zpkt("set", "--", NAME, f"+names {json.dumps(TRADED)}", "-track Warm pad")
    zpkt("open", NAME, "as it was")
    assert names(song) == old


def test_python_tries_the_same_lines(song: Project) -> None:
    lines = ["+group Low", "Kick.group=Low", '-tracks ["Pad"]', "-group Tops", "Hats.name=Tss"]
    tried = edits.apply(song, lines)
    zpkt("set", "--", NAME, *lines)
    assert tried.data["tracks"] == now(song).data["tracks"]
    assert edits.variants([], ["; ".join(lines)]) == [("; ".join(lines), lines)]
    with pytest.raises(ProjectError, match="two tracks would be called"):
        edits.apply(song, ["Kick.name=pad"])


def test_a_live_set_gets_the_names_and_keeps_them_when_it_is_read_again(song: Project, tmp_path: Path) -> None:
    source, _wav = a_set(tmp_path)
    made = importer.from_als(source, tmp_path / "from a set", "live one")
    runs.register(made)
    zpkt("set", "live one", "au.name=Sung", "Sung.volume=-6dB")
    now_ = runs.find("live one")
    back = liveset.verify(now_, liveset.export(now_, tmp_path / "copy.als")["set"])
    assert back["differences"] == []
    now_.data["source"]["sha"] = "another"  # as if the set had been saved since
    now_.save()
    assert "importing it again" in zpkt("set", "--", "live one", "-track mi")
    again = runs.find("live one")
    assert again.track("Sung")["was"] == "au" and again.data["deleted"] == ["mi"]
    with pytest.raises(ProjectError, match="fewer tracks"):
        liveset.export(again, tmp_path / "other.als")


def test_every_line_that_is_made_in_rust_is_known_as_one() -> None:
    for line in [
        "+names {}",
        "+group A",
        "-group A b",
        "-track A",
        '-tracks ["a/b"]',
        "-empty",
        "Fills 4.name=A",
        "A . group = none",
    ]:
        assert edits.IN_RUST.match(line), line
    for line in [
        "-track A.volume=1",
        "+track A audio",
        "A/EQ.name=3",
        "Kick.volume=1",
        "-empty.volume=1",
        "+names.on=true",
    ]:
        assert not edits.IN_RUST.match(line), line
