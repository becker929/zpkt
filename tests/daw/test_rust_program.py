"""`zpkt daw` in Rust against Python: random edits on made-up songs, by the program itself, with its plug-ins kept open.
Each is heard at the edited place, rendered and proved, with no Python (scripts/daw_monkey.py)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from zpkt.daw import lacks

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
MONKEY = Path(__file__).parents[2] / "scripts/daw_monkey.py"

pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


@pytest.mark.parametrize("seed", [2, 7, 203, 301])
def test_random_edits_sound_as_python_renders_them(seed: int) -> None:
    asked = [
        str(MONKEY),
        "--kept",
        "--seed",
        str(seed),
        "--songs",
        "1",
        "--edits",
        "4",
        "--seconds",
        "60",
        "--program",
        PROGRAM,
    ]
    ran = subprocess.run([sys.executable, *asked], capture_output=True, text=True, timeout=240)
    assert ran.returncode == 0, ran.stdout[-3000:] + ran.stderr[-3000:]
    assert "quick within" in ran.stdout, ran.stdout


def test_what_is_still_python_says_so_when_python_is_off(tmp_path: Path) -> None:
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off"}
    known = subprocess.run([PROGRAM, "daw", "list"], env=env, capture_output=True, text=True)
    assert (known.returncode, known.stdout) == (
        0,
        "no projects yet: zpkt daw new NAME --tempo 128, or zpkt daw import SET\n",
    )
    still = subprocess.run([PROGRAM, "daw", "speed"], env=env, capture_output=True, text=True)
    assert still.returncode == 1 and "still done in Python" in still.stderr


def test_a_command_that_it_does_not_know_goes_to_python(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    program, python = Path(shutil.copy(PROGRAM, tmp_path / "bin/zpkt")), tmp_path / "bin/python"
    env = {name: value for name, value in os.environ.items() if name not in ("ZPKT_DAW_RUST", "ZPKT_PYTHON")}

    def said(*words: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([program, "daw", *words], env=env, capture_output=True, text=True)

    alone = said("sing", "hello")
    assert alone.returncode == 2 and "invalid choice: 'sing'" in alone.stderr
    python.write_text('#!/bin/sh\necho "$*"\n')
    python.chmod(0o755)
    assert said("sing", "hello").stdout == "-P -m zpkt.cli daw sing hello\n"
    assert "usage: zpkt daw" in said("--help").stdout


def test_a_rack_says_that_its_pads_hold_plug_ins_open(tmp_path: Path) -> None:
    """What open plug-ins make is only close, so it is made again to prove the song. A Drum Rack said nothing of those
    in its pads, and passed for exact."""
    from tests.daw import songs, toy

    both = [tmp_path / "effect", tmp_path / "synth"]
    for folder in both:
        folder.mkdir()
    song = songs.song(tmp_path / "song", 4, toys=(toy.build(both[0]), toy.build(both[1], instrument=True)))
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "on"}  # fmt: skip
    try:
        ran = subprocess.run([PROGRAM, "daw", "render", str(song.dir)], env=env, capture_output=True, text=True)
    finally:
        subprocess.run([PROGRAM, "daw", "keep", "--stop"], env=env, capture_output=True)
    rack = next(line for line in ran.stdout.splitlines() if "the slowest, Drums" in line)
    assert "kept open, rendered: toy" in rack


def test_the_rest_of_a_song_is_played_as_python_plays_it(tmp_path: Path) -> None:
    """`--rest` leaves out what can't be played yet, names it, and the others sound the same (zpkt.daw.lacks). Without
    the stand-ins of zpkt's own, which only Rust has for a stretched clip."""
    from tests.daw.test_rest import heard, lacking_song

    song = lacking_song(tmp_path / "song")
    sound, told = heard(song, "--rest", "--no-substitutes", "--variant=Kick.volume=-10dB")
    shutil.rmtree(song.dir / "cache")
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "off"}  # fmt: skip
    asked = [PROGRAM, "daw", "render", str(song.dir), "--no-substitutes", "--rest", "--variant=Kick.volume=-10dB"]
    ran = subprocess.run([*asked, "--json"], env=env, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    answer = json.loads(ran.stdout)
    assert {k: answer[k] for k in ("left_out", "played_without")} == {
        k: told[k] for k in ("left_out", "played_without")
    }
    [file] = [row["file"] for row in answer["files"].values()]
    assert np.abs(sf.read(file)[0] - sound).max() < 1e-6
    lines = subprocess.run(asked, env=env, capture_output=True, text=True).stdout.splitlines()
    assert lacks.Without(told["left_out"], told["played_without"]).lines() == [
        line for line in lines if line.startswith((lacks.LEFT_OUT, lacks.PLAYED_WITHOUT))
    ]
    refused = subprocess.run(asked[:5], env=env, capture_output=True, text=True)
    assert refused.returncode and "cannot play 3 tracks" in refused.stdout + refused.stderr
    stood = subprocess.run([*asked[:4], "--rest", "--json"], env=env, capture_output=True, text=True)
    assert json.loads(stood.stdout)["left_out"] == {"Hats": ["Erosion"]}  # zpkt plays the stretched clip itself


def test_after_an_undo_the_plug_ins_hear_the_song_as_it_is_again(tmp_path: Path) -> None:
    """The song of before comes from the cache, so nothing plays it. The next edit then found the plug-ins with the
    edited song, and had to wait until they had played all of this one."""
    from tests.daw import chat_song, toy

    song = chat_song.a_song(tmp_path)
    (tmp_path / "toy").mkdir()
    made = toy.device(toy.build(tmp_path / "toy"), song.dir / "blobs", feedback=0.3)
    main = next(track for track in song.data["tracks"] if track["name"] == "Main")
    on = song.put(b"<PluginDevice><On><Manual Value='true'/></On></PluginDevice>")
    main["devices"] = [{**made, "automated": False, "role": "audio", "print": "toy", "xml": on}]
    song.save()
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "on"}  # fmt: skip
    keeper = subprocess.Popen([PROGRAM, "daw", "keep"], env=env, stdout=subprocess.PIPE, text=True)
    out = keeper.stdout
    assert out is not None

    def warm(*flags: str) -> str:
        ran = subprocess.run([PROGRAM, "daw", "render", str(song.dir), *flags], env=env, capture_output=True, text=True)
        assert ran.returncode == 0, ran.stdout + ran.stderr
        return next(line for line in out if line.startswith("warm: "))

    try:
        assert out.readline().startswith("keeping plug-ins open")
        warm()
        warm("--variant", "Pad.volume=-5dB")
        assert "1 once more" in warm()
        assert "0 once more" in warm()
    finally:
        subprocess.run([PROGRAM, "daw", "keep", "--stop"], env=env, capture_output=True)
        keeper.wait(timeout=20)


def test_no_more_marks_are_kept_than_allowed(tmp_path: Path) -> None:
    """Each mark in a song is a process. Every render with other plug-ins left its own, and nobody counted all of them: after four on
    a Mac there were 286 (December 29, 2026)."""
    from tests.daw import chat_song, toy

    song = chat_song.a_song(tmp_path)
    (tmp_path / "toy").mkdir()
    built = toy.build(tmp_path / "toy")
    on = song.put(b"<PluginDevice><On><Manual Value='true'/></On></PluginDevice>")
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "on",
           "ZPKT_DAW_MARKS": "5"}  # fmt: skip
    keeper = subprocess.Popen([PROGRAM, "daw", "keep"], env=env, stdout=subprocess.PIPE, text=True)
    out = keeper.stdout
    assert out is not None

    def processes() -> int:
        """Those that hold the plug-in: one for each that is open, and its marks."""
        maps = [Path("/proc") / pid / "maps" for pid in os.listdir("/proc") if pid.isdigit()]
        return sum(_holds(file, str(built)) for file in maps)

    try:
        for n in range(1, 4):
            for track in song.data["tracks"][: 2 if n % 2 else 3]:  # other plug-ins each time
                made = toy.device(built, song.dir / "blobs", feedback=n / 10 + track["id"] / 100)
                track["devices"] = [{**made, "automated": False, "role": "audio", "print": "toy", "xml": on}]
            song.save()
            ran = subprocess.run([PROGRAM, "daw", "render", str(song.dir)], env=env, capture_output=True, text=True)
            assert ran.returncode == 0, ran.stdout + ran.stderr
            assert any(line.startswith("warm: ") for line in out)
        assert next(line for line in out if " are kept, " in line).startswith("5 marks of ")
        until = time.monotonic() + 10
        while (many := processes()) > 8 + 5:  # seven plug-ins were opened, and one waits for new settings
            assert time.monotonic() < until, many
            time.sleep(0.1)
        assert many > 5
    finally:
        subprocess.run([PROGRAM, "daw", "keep", "--stop"], env=env, capture_output=True)
        keeper.wait(timeout=20)


def _holds(file: Path, plug: str) -> bool:
    try:
        return plug in file.read_text()
    except OSError:  # it has ended, or is another's
        return False


def test_a_cache_stays_small_while_plug_ins_are_kept_open(tmp_path: Path) -> None:
    """The caches were trimmed only once nobody asked for anything. A test that asked without a pause filled a disk with 23 GB."""
    from tests.daw import chat_song

    song, home = chat_song.a_song(tmp_path), tmp_path / "data/daw"
    home.mkdir(parents=True)
    gb = 0.02
    (home / "settings.json").write_text(json.dumps({"fast_dir": str(tmp_path / "fast"), "fast_gb": gb}))
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "on"}  # fmt: skip
    held, made = list[int](), 0
    try:
        for n in range(12):
            its = [f"--variant=Kick.volume=-{n + 1}.{more}dB" for more in range(3)]
            into = ["--into", str(tmp_path / f"into{n}")] if n % 2 else []
            ran = subprocess.run([PROGRAM, "daw", "render", str(song.dir), *into, *its], env=env, capture_output=True, text=True)  # fmt: skip
            assert ran.returncode == 0, ran.stderr
            held.append(sum(file.stat().st_size for file in (tmp_path / "fast").rglob("cache/*.npy")))
            made += 3 * 2 * 4 * 24 * 44100  # the master of each variant: 24 bars of a second
    finally:
        subprocess.run([PROGRAM, "daw", "keep", "--stop"], env=env, capture_output=True)
    assert made > 4 * gb * 1e9 and max(held) <= 1.5 * gb * 1e9, held


def test_an_earlier_state_of_a_song_is_heard_as_it_was(tmp_path: Path) -> None:
    """`--state FILE`: with an edit on it, while the song itself has gone on. Python and Rust."""
    from tests.daw.chat_song import a_song
    from tests.daw.test_rest import heard
    from zpkt.daw import edits

    song = a_song(tmp_path / "song")
    earlier = tmp_path / "earlier.json"
    shutil.copy(song.dir / "project.json", earlier)
    quieter, _ = heard(song, "--variant=Kick.volume=-10dB")
    edits.change(song, "Pad.on=false")
    song.save()
    now = (song.dir / "project.json").read_bytes()
    asked = ["--rest", "--variant=Kick.volume=-10dB", f"--state={earlier}"]
    sound, _ = heard(song, *asked)
    assert np.abs(sound - quieter).max() < 1e-6 and np.abs(heard(song, *asked[:2])[0] - quieter).max() > 1e-3
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "off"}  # fmt: skip
    program = [PROGRAM, "daw", "render", str(song.dir)]
    ran = subprocess.run([*program, *asked, "--json"], env=env, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    [file] = [row["file"] for row in json.loads(ran.stdout)["files"].values()]
    assert np.abs(sf.read(file)[0] - quieter).max() < 1e-6 and (song.dir / "project.json").read_bytes() == now
    for text, why in (("{", "is no state of a song"), ('{"name": "another"}', "is no earlier state of Secret name")):
        earlier.write_text(text)
        ran = subprocess.run([*program, f"--state={earlier}"], env=env, capture_output=True, text=True)
        assert ran.returncode == 1 and f"earlier.json {why}" in ran.stdout + ran.stderr
