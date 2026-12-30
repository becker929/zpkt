"""`zpkt daw hear` (zpkt-words/src/hear.rs): the numbers against zpkt.audio's calibrated meters and against sounds whose answer
is known, the words of a question, and questions in the chat (zpkt.daw.chat_hears)."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import json
import os
import random
import re
import sqlite3
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw.chat_song import RATE, TEMPO, TRACKS
from tests.daw.test_chat import Ask, ask, lines, song  # noqa: F401  (ask and song are fixtures)
from tests.daw.test_chat_kinds import DATA
from tests.daw.test_rest import lacking_song
from tests.daw.words_door import DOOR, Rust
from zpkt.ableton_live import config
from zpkt.audio.meters import loudness, target
from zpkt.daw import chat, chat_ears, chat_hears, chat_words, edits
from zpkt.daw.model import Project

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
pytestmark = pytest.mark.skipif(not (PROGRAM and DOOR), reason="ZPKT_RUST_PROGRAM or ZPKT_WORDS_DOOR names no program")
Row = dict[str, Any]
BAR = round(4 * 60 / TEMPO * RATE)


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZPKT_DAW_KEEP", "off")
    monkeypatch.setenv("ZPKT_DAW_RUST", "on")
    monkeypatch.setenv("ZPKT_DATA_DIR", str(config.rig().data_dir))


def hear(song: Project, words: str, *said: str) -> Row:
    argv = [PROGRAM, "daw", "hear", "--json", *(f"--said={one}" for one in said), "--", str(song.dir), words]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return dict(json.loads(done.stdout.splitlines()[-1]))


def measured() -> Row:
    """The numbers of the last question, as the audio log has them: not rounded."""
    with sqlite3.connect(config.rig().data_dir / "audio-log.sqlite") as log:
        (numbers,) = log.execute(
            "SELECT numbers FROM readings WHERE detail='question' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return dict(json.loads(numbers))


def plays(song: Project, track: str, sound: np.ndarray) -> None:
    """The track plays this and nothing else, from the first bar on."""
    file = song.dir / f"{track}.wav"
    sf.write(file, sound, RATE, subtype="FLOAT")
    own = song.track(track)
    own["clips"], own["volume"], own["sends"] = [], 1.0, [0.0]
    edits.change(song, f"{track}: audio 0 {file}")
    song.save()


def tone(hz: float, db: float, bars: int = 8) -> np.ndarray:
    return 10 ** (db / 20) * np.sin(2 * np.pi * hz * np.arange(bars * BAR) / RATE)


def test_what_cannot_be_played_yet_is_named_and_the_rest_is_measured(tmp_path: Path) -> None:
    song = lacking_song(tmp_path / "song")
    gone = "That is without Hats, which zpkt daw can't play yet."
    assert gone in hear(song, "how loud is the mix?")["text"]
    assert gone in hear(song, "how loud are the tops?")["text"]  # the group that it is in
    assert "zpkt daw" not in hear(song, "how loud is the kick?")["text"]
    assert hear(song, "how loud are the hats?")["failed"] == "zpkt daw can't play Hats yet"


def test_what_a_track_plays_is_told_from_its_sound(song: Project) -> None:
    """Three layers of one kick on tracks with other names, and an old kick on the track of that name."""
    beat, at = BAR // 4, np.arange(BAR // 4) / RATE
    for name, hz, db in (("Hats", 50, -6), ("Clap", 90, -14)):  # both play into Tops
        plays(song, name, np.tile(10 ** (db / 20) * np.sin(2 * np.pi * hz * at) * np.exp(-25 * at), 8 * 4))
    noise = np.random.default_rng(1).normal(0, 0.1, beat) * np.exp(-90 * at)
    noise = np.diff(noise, prepend=0.0)
    plays(song, "Pad", np.tile(np.roll(noise, beat // 2), 8 * 4))
    done = subprocess.run(
        [PROGRAM, "daw", "parts", str(song.dir), "--json"], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    told = {" + ".join(row["tracks"]): row for row in json.loads(done.stdout.splitlines()[-1])["parts"]}
    layers = told["Hats + Clap"]
    assert (layers["kind"], layers["beat"], layers["into"], layers["bars"]) == (
        "kick",
        "on every beat",
        "Tops",
        [[1, 8]],
    )
    assert (told["Pad"]["kind"], told["Pad"]["beat"]) == ("hats", "between the beats")
    said = subprocess.run([PROGRAM, "daw", "parts", str(song.dir), "90"], capture_output=True, text=True, timeout=60)
    assert said.returncode == 1 and "90 are no bars of this song" in said.stderr


def test_what_a_muted_track_would_play_is_told_too(song: Project) -> None:
    """Three layers of one kick behind a muted bus. One of them is muted itself as well, and one in some bars only."""
    at = np.arange(BAR // 4) / RATE
    like = {**song.track("Kick"), "clips": [], "group": 40, "out": "group", "volume": 1.0, "sends": [0.0]}
    song.data["tracks"][4:4] = [
        *({**like, "id": 41 + n, "name": name} for n, name in enumerate(("Fill 9", "Air 1", "Air 2"))),
        {**like, "id": 40, "name": "Low", "kind": "group", "group": -1, "out": "main"},
    ]
    for name, hz, db in (("Fill 9", 50, -6), ("Air 1", 90, -14), ("Air 2", 100, -16)):
        plays(song, name, np.tile(10 ** (db / 20) * np.sin(2 * np.pi * hz * at) * np.exp(-25 * at), 8 * 4))
    whole = (song.dir / "project.json").read_bytes

    def layers() -> list[dict[str, Any]]:
        argv = [PROGRAM, "daw", "parts", str(song.dir), "--json"]
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        rows = json.loads(done.stdout.splitlines()[-1])["parts"]
        return [row for row in rows if "Fill 9" in row["tracks"]]

    names = {"Fill 9", "Air 1", "Air 2"}
    (on,) = layers()
    assert (set(on["tracks"]), on["kind"], on["beat"], on["muted"]) == (names, "kick", "on every beat", [])
    switched(song, Low=False, Air_1=False)
    was = whole()
    (off,) = layers()
    assert (set(off["tracks"]), off["kind"], off["beat"], off["bars"]) == (names, "kick", "on every beat", [[1, 8]])
    assert set(off["muted"]) == names and set(off["by"]) == {"Low", "Air 1"}
    assert whole() == was
    # with one layer off, the others are heard as they are, and the whole kick is told behind them
    switched(song, Low=True)
    heard, all_ = layers()
    assert set(heard["tracks"]) == {"Fill 9", "Air 2"} and heard["muted"] == []
    assert set(all_["tracks"]) == names and all_["muted"] == all_["by"] == ["Air 1"]
    # where the switch is drawn, each stretch is told by itself
    switched(song, Air_1=True)
    for name in names:
        song.track(name)["moves"] = {"on": [[0, 1], [16, 0]]}
    song.save()
    heard, all_ = layers()
    assert (heard["bars"], heard["muted"]) == ([[1, 4]], [])
    assert (all_["bars"], set(all_["muted"]), all_["kind"]) == ([[5, 8]], names, "kick")


def test_a_kick_that_is_split_into_bands_is_one_kick(song: Project) -> None:
    """The kick of HW003: lows, mids and highs on three tracks with other names, routed into a track that is called a kick, while
    another group holds them. The lows roll on between the beats. One track beside them is turned down, and plays a kick too."""
    t = np.arange(8 * BAR) / RATE
    beat = BAR / RATE / 4
    at = t % beat
    turn = 2 * np.pi * (45 * at + 5.5 * (1 - np.exp(-45 * at)))
    click = 0.3 * np.random.default_rng(3).normal(0, 1, len(t)) * np.exp(-200 * at)
    whole = np.tanh(6 * (np.sin(turn) * np.exp(-1.5 * at) + click))
    power, hz = np.fft.rfft(whole), np.fft.rfftfreq(len(t), 1 / RATE)
    low, mid, high = (
        np.fft.irfft(power * ((hz >= a) & (hz < b)), len(t)) for a, b in ((0, 110), (110, 2500), (2500, RATE))
    )
    rolls = 0.35 + 0.65 * np.clip(np.sin(2 * np.pi * (4 * at / beat)), 0, 1)  # four swells in a beat
    like = {**song.track("Kick"), "clips": [], "group": 60, "volume": 1.0, "sends": [0.0], "out": "track:51"}
    song.data["tracks"][4:4] = [
        {**like, "id": 61, "name": "Fills 4"}, {**like, "id": 62, "name": "Atmosphere 1"}, {**like, "id": 63, "name": "Atmosphere 2"},
        {**like, "id": 64, "name": "Atmosphere 3", "out": "group"},
        {**like, "id": 51, "name": "Song kick", "group": 50, "out": "group"},
        {**like, "id": 50, "name": "Kick bus", "kind": "group", "group": -1, "out": "main"},
        {**like, "id": 60, "name": "Collage", "kind": "group", "group": -1, "out": "main"},
    ]  # fmt: skip
    for name, sound in (
        ("Fills 4", mid),
        ("Atmosphere 1", low * rolls),
        ("Atmosphere 2", high),
        ("Atmosphere 3", 0.5 * whole),
    ):
        plays(song, name, 0.5 * sound)
    song.track("Atmosphere 3")["volume"] = 10 ** (-70 / 20)
    switched(song, Kick_bus=False, Song_kick=False, Fills_4=False)
    was = (song.dir / "project.json").read_bytes()
    argv = [PROGRAM, "daw", "parts", str(song.dir), "1-8"]
    done = subprocess.run([*argv, "--json"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    rows = json.loads(done.stdout.splitlines()[-1])["parts"]
    (one,) = [row for row in rows if "Fills 4" in row["tracks"]]
    assert set(one["tracks"]) == set(one["muted"]) == {"Fills 4", "Atmosphere 1", "Atmosphere 2"}
    assert (one["kind"], one["beat"], one["bars"], one["into"]) == ("kick", "on every beat", [[1, 8]], "Song kick")
    assert set(one["by"]) == {"Fills 4", "Song kick", "Kick bus"} and one["down"] == []
    (other,) = [row for row in rows if "Atmosphere 3" in row["tracks"]]
    assert (other["tracks"], other["by"], other["down"]) == (["Atmosphere 3"], [], ["Atmosphere 3"])
    said = subprocess.run(argv, capture_output=True, text=True, timeout=60).stdout
    assert "Atmosphere 3 is turned all the way down" in said and "Atmosphere 3 is muted" not in said
    assert (song.dir / "project.json").read_bytes() == was


def test_what_plays_is_told_without_a_track_that_cannot_be_played(tmp_path: Path) -> None:
    song = lacking_song(tmp_path / "song")
    done = subprocess.run(
        [PROGRAM, "daw", "parts", str(song.dir), "--json"], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    names = {name for row in json.loads(done.stdout.splitlines()[-1])["parts"] for name in row["tracks"]}
    assert "Kick" in names and "Hats" not in names


# ---- the numbers --------------------------------------------------------------------------------------------------------


def test_loudness_and_peak_are_those_of_the_calibrated_meters(song: Project) -> None:
    noise = np.random.default_rng(3).normal(0, 0.08, (8 * BAR, 2)) * np.linspace(0.2, 1, 8 * BAR)[:, None]
    plays(song, "Pad", noise)
    said = hear(song, "how loud is the pad in bars 3 to 6?")["text"]
    whole, _rate = sf.read(song.dir / "Pad.wav")
    part = whole[2 * BAR : 6 * BAR]
    lufs, peak = loudness.integrated(part, RATE), target.window_true_peak(whole, RATE, 2 * BAR, 6 * BAR)
    got = measured()
    assert got["lufs"] == pytest.approx(lufs, abs=0.01) and got["true_peak_db"] == pytest.approx(peak, abs=0.15)
    assert said == f"Pad alone is at {lufs:.1f} LUFS in bars 3 to 6, with peaks at {got['true_peak_db']:.1f} dBTP."


def test_a_bass_at_a_known_distance_covers_a_kick(song: Project) -> None:
    half = BAR // 2  # half a second, and a hit of 170 ms, as a kick at 120 BPM has it
    hits = tone(55, -12) * (np.arange(8 * BAR) % half < half // 3)
    for apart in (6.0, -9.0):
        plays(song, "Kick", hits)
        plays(song, "Pad", tone(52, -12 + apart))  # it plays between the hits too, and that is no answer
        got = hear(song, "does the pad mask the kick in bars 1 to 8?")
        assert -measured()["over_the_others_db"] == pytest.approx(apart, abs=1.0)  # a hit reads a bit weaker (HIT)
        if apart > 0:
            assert "Pad covers it most around 50 Hz" in got["text"] or "around 55 Hz" in got["text"]
            [offer] = got["offer"]
            assert (offer["track"], offer["band"], offer["db"], offer["bars"]) == ("Pad", "bell", -4, [1, 8])
            assert got["again"]["what"] == "under"
        else:
            assert "more from 30 to 120 Hz than Pad" in got["text"] and not got["offer"]


def test_each_band_and_the_width_are_known(song: Project) -> None:
    plays(song, "Pad", tone(3000, -20) + tone(100, -20))
    got = hear(song, "is the pad harsh?")
    assert "From 2 to 6 kHz is 50% of Pad's energy" in got["text"] and got["offer"][0]["hz"] == 3000
    assert "for your ears" in got["text"]
    left_only = np.stack([tone(1000, -20), 0.5 * tone(1000, -20)], axis=1)  # middle 0.75, side 0.25: -9.5 dB
    plays(song, "Pad", left_only)
    hear(song, "how wide is the pad?")
    assert measured()["side_minus_mid_db"] == pytest.approx(-9.54, abs=0.05)


def test_a_question_leaves_the_song_and_its_renders_alone(song: Project) -> None:
    subprocess.run([PROGRAM, "daw", "render", str(song.dir)], check=True, capture_output=True)
    was = (song.dir / "project.json").read_bytes(), sorted((song.dir / "renders").iterdir())
    for words in ("what's the loudest track?", "how strong is the kick?", "what's harsh in bars 1 to 8?"):
        assert hear(song, words)["text"]
    assert was == ((song.dir / "project.json").read_bytes(), sorted((song.dir / "renders").iterdir()))
    records = [json.loads(file.read_text()) for file in (song.dir / "runs").glob("*-render*.json")]
    assert sum("files" in record["result"] for record in records) == 1 and len(records) > 3


def test_what_is_not_there_is_said(song: Project) -> None:
    song.track("Pad")["on"] = False
    song.save()
    said = hear(song, "how loud is the pad in bars 1 to 4?")["text"]
    assert said == "Pad can't be heard in bars 1 to 4: it is muted. No other track that is heard there is called a pad."
    assert "has only 24 bars" in hear(song, "how loud is the kick in bars 40 to 48?")["failed"]
    assert "Pad" not in hear(song, "what is the loudest track?")["text"]


@pytest.fixture(scope="module")
def door() -> Iterator[Rust]:
    rust = Rust()
    yield rust
    rust.end()


# ---- what can be heard --------------------------------------------------------------------------------------------------


def behind(song: Project) -> None:
    """Two kicks more: "Thud" plays into "Kick 2", which is an audio track as well, and that into the bus "Low"."""
    like = {**song.track("Kick"), "clips": [], "group": -1, "volume": 1.0, "sends": [0.0]}
    song.data["tracks"][4:4] = [
        {**like, "id": 21, "name": "Thud", "out": "track:22"},
        {**like, "id": 22, "name": "Kick 2", "out": "track:23"},
        {**like, "id": 23, "name": "Low", "kind": "group", "out": "main"},
    ]
    plays(song, "Thud", tone(60, -6, 16))
    plays(song, "Kick 2", tone(50, -8, 16))


def switched(song: Project, **on: bool) -> None:
    for name, value in on.items():
        song.track(name.replace("_", " "))["on"] = value
    song.save()


def test_a_track_counts_only_where_all_that_it_plays_into_is_on(song: Project) -> None:
    behind(song)
    loudest = "what's the loudest track in bars 1 to 8?"
    assert "Thud" in hear(song, loudest)["text"]
    switched(song, Kick_2=False)
    said = hear(song, loudest)["text"]
    assert "Thud" not in said and "Kick 2" not in said and "Kick " in said
    switched(song, Kick_2=True, Low=False)
    for words in (loudest, "is the kick too loud in bars 1 to 8?", "what masks the pad in bars 1 to 8?"):
        said = hear(song, words)["text"]
        assert "Thud" not in said and "Kick 2" not in said
    hear(song, "is it boomy in bars 1 to 8?")
    assert {name for name, _ in measured()["shares"]} <= {"Kick", "Hats", "Pad", "Reverb"}
    switched(song, Low=True)
    song.track("Low")["volume"] = 1e-4
    song.save()
    assert "Thud" not in hear(song, loudest)["text"]


def test_where_a_bus_is_muted_for_some_bars_only_the_rest_counts(song: Project) -> None:
    behind(song)
    rising = np.concatenate([tone(60, -20, 8), tone(60, -6, 8)])
    plays(song, "Thud", rising)
    song.track("Low")["moves"] = {"on": [[0, 1], [32, 0]]}  # off from bar 9 on
    song.save()
    hear(song, "how loud is the thud in bars 1 to 16?")
    assert measured()["lufs"] < -20
    hear(song, "what's the loudest track in bars 1 to 16?")
    assert dict(measured()["lufs"])["Thud"] < -20
    assert "Low is muted" in hear(song, "how loud is the thud in bars 9 to 16?")["text"]


def test_why_nobody_hears_it_and_who_plays_that_there(song: Project) -> None:
    behind(song)
    plays(song, "Kick", tone(55, -12, 8))
    switched(song, Kick_2=False, Low=False)
    said = hear(song, "how strong is the thud in bars 1 to 8?")["text"]
    assert said.startswith("Thud can't be heard in bars 1 to 8: Kick 2 and Low are muted. ")
    said = hear(song, "does the pad mask kick 2 in bars 1 to 8?")["text"]
    assert said.startswith(
        "Kick 2 can't be heard in bars 1 to 8: Kick 2 and Low are muted. The kick there comes from Kick. When"
    )
    assert "than Pad" in said
    # where nothing else is called a kick, it says what has the low end
    plays(song, "Pad", tone(70, -12, 16))
    said = hear(song, "how strong is the kick's low end in bars 9 to 12?")["text"]
    assert "No other track that is heard there is called a kick." in said
    assert "The low end there, 30 to 120 Hz, is mostly Pad (" in said
    # an edit is never made of another track than the one that was named
    got = hear(song, "bring kick 2 to -12 LUFS in bars 1 to 8")
    assert got["text"].endswith("The kick there comes from Kick.") and not got["edits"]


def test_the_chat_and_the_measuring_go_by_one_rule(song: Project) -> None:
    behind(song)
    names = [track["name"] for track in song.tracks if track["kind"] in ("audio", "midi")]
    for off in ({}, {"Low": False}, {"Kick_2": False}, {"Tops": False}, {"Tops": True, "Hats": False}):
        switched(song, **off)
        heard = {t["name"] for t, row in zip(song.tracks, chat_ears.heard(song), strict=True) if row["bars"]}
        hear(song, "what's the loudest track?")
        assert {name for name, _ in measured()["lufs"]} == heard & set(names)


def test_who_is_heard_is_the_same_in_python(door: Rust, song: Project) -> None:
    """Tracks into tracks, into buses and round in circles, sends to returns that go into a bus, switches and faders."""
    chance, whole = random.Random(29), json.dumps(song.data)
    for n in range(200):
        song.data = json.loads(whole)
        *tracks, _main = song.data["tracks"]
        for track in tracks:
            into = [f"track:{other['id']}" for other in tracks if other is not track]
            track["out"] = chance.choice(["main", "main", track["out"], *chance.sample(into, 2), "none"])
            track["on"], track["volume"] = chance.random() < 0.8, chance.choice([1.0, 0.5, 0.5, 0.5, 1e-4])
            track["sends"] = [chance.choice([0.0, 0.0, 0.3])]
            if chance.random() < 0.3:
                bar = 4 * chance.randint(1, 20)
                track["moves"] = {"on": [[0, chance.randint(0, 1)], [bar, chance.randint(0, 1)]]}
        want = [[chat_ears.spans(row["bars"]), row["why"], row["empty"]] for row in chat_ears.heard(song)]
        assert door.ask("heard", project={"dir": str(song.dir), "data": song.data}) == want, n


# ---- the words ----------------------------------------------------------------------------------------------------------


NAMES = [("Kick", "audio"), ("Kick Top", "audio"), ("Bass", "midi"), ("Lead", "midi"), ("Hats", "audio"), ("Pad", "midi"),
         ("Drop FX", "audio"), ("Reverb", "return"), ("Main", "main")]  # fmt: skip
MIX = {"tempo": 128, "bars": 128, "tracks": [{"name": n, "kind": k, "db": -6, "pan": 0, "sends": []} for n, k in NAMES]}
SAID = ["the drop is bars 33 to 64", "intro is 1-16"]


@pytest.mark.parametrize(
    ("words", "want"),
    [
        ("how loud is the drop?", "loud [] [33, 64]"),
        ("Is the kick louder than in the intro?", "than ['Kick'] None ['Kick'] [1, 16]"),
        ("is the bass louder than the kick in the drop?", "than ['Bass'] [33, 64] ['Kick'] [33, 64]"),
        ("does the bass mask the kick?", "under ['Kick'] None ['Bass']"),
        ("is the kick getting buried by the bass in the drop?", "under ['Kick'] [33, 64] ['Bass']"),
        ("is the bass fighting the kick?", "under ['Kick'] None ['Bass']"),
        ("does the lead cut through the pads in bars 40 to 48?", "under ['Lead'] [40, 48] ['Pad']"),
        ("how much low end does the kick have against the bass?", "under ['Kick'] None ['Bass']"),
        ("how powerful is the kick in the drop?", "under ['Kick'] [33, 64] []"),
        ("what's harsh in bars 40 to 48?", "tone [] [40, 48] harsh"),
        ("why is the drop so muddy?", "tone [] [33, 64] mud"),
        ("what is the loudest track in the drop?", "ranking [] [33, 64]"),
        ("is the low end mono?", "wide [] None"),
        ("bring the drop to -8 LUFS", "reach [] [33, 64] -8.0"),
        ("can you get the kick to -12 lufs in the drop", "reach ['Kick'] [33, 64] -12.0"),
        ("how loud is the verse?", "Which bars is the verse? For example: the verse is bars 33 to 64"),
        ("can you make the kick louder than the bass?", ""),
        ("could the hats be brighter?", ""),
        ("cut the mud on the bass in the drop", ""),
        ("is the pad going through the reverb?", ""),
        ("which section starts at bar 89?", ""),
        ("the drop is bars 33 to 64", ""),
    ],
)
def test_the_words_of_a_question(door: Rust, words: str, want: str) -> None:
    got = door.ask("hear", mix=MIX, text=words, said=SAID)
    assert _told(got) == want


def _told(got: Row | None) -> str:
    if not got or "open" in got:
        return str(got["open"]) if got else ""
    more = [str(got[name]) for name in ("other", "there", "tone", "lufs") if name in got]
    return " ".join([got["what"], str(got["tracks"]), str(got["bars"]), *more])


def test_a_question_goes_on_from_the_one_before(door: Rust) -> None:
    def after(words: str, *said: str) -> str:
        return _told(door.ask("hear", mix=MIX, text=words, said=[*said]))

    assert after("and in the intro?", *SAID, "how loud is the drop?") == "loud [] [1, 16]"
    assert after("what about the bass?", *SAID, "how loud is the kick in the drop?") == "loud ['Bass'] [33, 64]"
    assert after("33 to 64", "how loud is the drop?") == "loud [] [33, 64]"
    assert (
        after("the drop is bars 33 to 64", "does the bass mask the kick in the drop?")
        == "under ['Kick'] [33, 64] ['Bass']"
    )
    assert after("33 to 64", "hats down 2 dB") == after("and in the intro?", *SAID, "hats down 2 dB") == ""
    assert after("is the kick still buried?", "bass down 2 dB in bars 33 to 48") == "under ['Kick'] [33, 48] []"


def test_everyday_messages_are_no_questions(door: Rust) -> None:
    """All made-up messages of scripts/data go where they always went, but for the one that asks for a loudness."""
    found = list[str]()
    for name in ("agent_asks", "planner_asks", "several_asks"):
        held = json.loads((DATA / f"{name}.json").read_text())
        for one in held["asks"]:
            words = str(one.get("ask") or one["say"])
            given = held["songs"].get(one["song"]) or next(iter(held["songs"].values()))
            mix = {**given, "tracks": [{"sends": [], **t} for t in given["tracks"]]}
            found += [words] if door.ask("hear", mix=mix, text=words, said=[]) else []
    assert found == ["How loud is the kick right now?"]


# ---- in the chat --------------------------------------------------------------------------------------------------------


@pytest.fixture
def rust(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZPKT_DAW_CHAT_PROGRAM", PROGRAM)
    config.rig.cache_clear()


def test_the_chat_answers_offers_and_measures_again(ask: Ask, rust: None, song: Project) -> None:
    beat = BAR // 4
    plays(song, "Kick", tone(55, -12, 24) * (np.arange(24 * BAR) % beat < beat // 3))
    plays(song, "Pad", tone(52, -8, 24))
    one, server = ask(lambda _b: lines({"do": "level", "track": "Hats", "by": -1}))
    turn = one.say("does the pad mask the kick in bars 9 to 16?")
    assert turn.ok and turn.here and "Say yes and I take 4 dB off Pad" in turn.said and not turn.edits
    assert "edits" not in Project.load(song.dir).data and not server.asked  # nobody was asked, and nothing was made
    yes = one.say("yes")
    assert yes.changed == [f"Pad EQ at {turn.offer[0]['hz']:g} Hz, -4 dB in bars 9 to 16"] and yes.before and yes.after
    then, now = (float(m[1]) for said in (turn.said, yes.said) if (m := re.search(r"by ([\d.]+) dB\.", said)))
    assert yes.said.startswith("Now: ") and now < then - 2 and not server.asked
    one.say("hats down 1 dB")
    [sent] = server.asked
    told = json.dumps(sent["messages"])
    assert "answered by measuring" in told and "Say yes" not in told and "Now:" not in told  # no number of it leaves
    assert str(turn.offer[0]["hz"]) not in told and "by a size that was measured" in told
    one.undo(), one.undo()
    assert "edits" not in Project.load(song.dir).data


def test_the_chat_brings_a_part_to_a_loudness(ask: Ask, rust: None, song: Project) -> None:
    one, server = ask(lambda _b: "")
    turn = one.say("bring bars 9 to 16 to -14 LUFS")
    assert turn.ok and "Now: Bars 9 to 16 are at -14.0 LUFS" in turn.said and not server.asked
    assert turn.edits[0]["track"] == "Main" and turn.edits[0]["bars"] == [9, 16]
    loud = one.say("bring bars 9 to 16 to -4 LUFS")
    assert "so it clips" in loud.said and "is the most without clipping" in loud.said
    assert one.say("is the drop louder than bars 1 to 8?").said.startswith("Which bars is the drop?")
    assert "LUFS" in one.say("9 to 16").said and not server.asked


def test_without_rust_a_question_goes_to_the_model(ask: Ask, song: Project) -> None:
    one, server = ask(lambda _b: "I can't hear it.")
    assert one.say("does the pad mask the kick?").said == "I can't hear it." and len(server.asked) == 1


def test_a_yes_is_only_a_yes() -> None:
    assert all(chat_hears.YES.fullmatch(text) for text in ("yes", "Yes!", "ok do it", "yeah, go ahead", "yes please"))
    assert not any(
        chat_hears.YES.fullmatch(text) for text in ("yes but 2 dB", "no", "yesterday", "", "do it to the hats")
    )


def test_what_was_measured_stays_here() -> None:
    row = {"message": "m", "edits": [{"do": "eq", "track": "Bass", "band": "bell", "hz": 55, "db": -3.5, "bars": [1, 8]}],
           "said": "7.1 dB", "here": True, "kept": "after"}  # fmt: skip
    told = chat_words._came_of(row)
    assert "Bass" in told and "55" not in told and "3.5" not in told and "7.1" not in told
    assert "7.1" not in chat_words._came_of({**row, "edits": []})


def test_an_old_turn_can_still_be_read() -> None:
    assert not chat._turn({"message": "m", "t": 1.0, "type": "turn"}).here


def test_the_song_has_the_tracks_that_are_asked_about() -> None:
    assert {"Kick", "Pad"} <= TRACKS.keys()
