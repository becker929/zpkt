"""zpkt.daw.versions and zpkt.daw.renders: a version holds no sound and opens as it was, and old renders go only when asked."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw.chat_song import a_song
from zpkt.daw import cli, edits, places, renders, runs, substitute, tidy, versions
from zpkt.daw.model import PROJECT, Project, ProjectError

NAME = "Secret name"
RUST = os.environ.get("ZPKT_RUST_PROGRAM", "")
Said = pytest.CaptureFixture[str]


@pytest.fixture
def song(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setenv("ZPKT_DAW_KEEP", "off")
    return a_song(tmp_path)


BY = "python"  # who does the commands. What they leave is read by Python either way


def zpkt(*argv: str) -> None:
    """A command, as somebody types it. One that fails says why and ends with that."""
    if BY == "rust":
        ran = subprocess.run(
            [RUST, "daw", *argv],
            capture_output=True,
            text=True,
            env={**os.environ, "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off"},
        )
        print(ran.stdout, end="")
        if ran.returncode:
            raise ProjectError(ran.stderr)
        return
    try:
        cli.main(argv)
    except SystemExit as end:
        if end.code:
            raise ProjectError(str(end.code)) from None


def held(project: Project) -> bytes:
    return (project.dir / PROJECT).read_bytes()


def edit(project: Project, *lines: str) -> None:
    edits.keep(Project.load(project.dir), lines)


def sound(folder: Path, what: str) -> np.ndarray:
    [file] = [f for f in folder.glob("*.wav") if what in f.name]
    return np.asarray(sf.read(file)[0])


# ---- versions --------------------------------------------------------------------------------------------------------


def test_a_version_is_small_and_opens_to_the_last_letter(song: Project, capsys: Said) -> None:
    edit(song, "Kick.volume=-6dB")
    was = held(song)
    zpkt("save", NAME, "kick down")
    edit(song, "Hats.on=false", "Pad: cut 16 32")
    changed = held(song)
    zpkt("open", NAME, "kick down")
    assert held(song) == was
    said = capsys.readouterr().out
    assert 'saved as version 1 "kick down"' in said and 'what was there is version 2 "before opening 1"' in said
    zpkt("open", NAME, "2")
    assert held(song) == changed
    assert "what was there" not in capsys.readouterr().out  # version 1 has it already
    zpkt("versions", NAME)
    assert [line[:3] for line in capsys.readouterr().out.splitlines()] == ['1 "', '2 "']
    assert [row["now"] for row in versions.listed(song)] == [False, True]
    size = sum(f.stat().st_size for f in (song.dir / "versions").iterdir())
    assert size < len(was) / 4 and not list(song.dir.rglob("*.wav")) and not list(song.dir.rglob("*.tmp"))


def test_the_same_song_is_kept_once(song: Project) -> None:
    first = versions.save(song)
    assert first["new"] and first["n"] == 1
    assert versions.save(song) == {**first, "new": False}
    assert versions.save(song, "a name")["n"] == 2
    assert not versions.save(song, "a name")["new"]


@pytest.mark.parametrize("name", ["now", "12", "x" * 81])
def test_a_name_that_means_something_else_is_refused(song: Project, name: str) -> None:
    with pytest.raises(ProjectError):
        versions.save(song, name)


def test_a_version_that_is_not_there_changes_nothing(song: Project) -> None:
    versions.save(song, "one")
    was = held(song)
    with pytest.raises(ProjectError, match="there is no version two"):
        versions.put_back(song, "two")
    assert held(song) == was


def test_a_damaged_version_is_refused(song: Project) -> None:
    import gzip

    versions.save(song, "one")
    file = song.dir / "versions/0001.gz"
    text = gzip.decompress(file.read_bytes())
    file.write_bytes(gzip.compress(text.replace(b'"Kick"', b'"Kock"', 1)))
    was = held(song)
    with pytest.raises(ProjectError, match="damaged"):
        versions.put_back(song, "one")
    assert held(song) == was
    file.write_bytes(b"nothing")
    assert versions.listed(song) == []
    assert versions.save(song)["new"]


def with_a_set(song: Project, tmp_path: Path) -> Path:
    als = tmp_path / "song.als"
    als.write_bytes(b"one")
    song.data["source"] = {"als": str(als), "sha": versions.sha(b"one"), "creator": "x"}
    song.save()
    return als


def test_a_set_that_was_saved_since_does_not_mix_into_a_version(
    song: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    als = with_a_set(song, tmp_path)
    was = held(song)
    versions.save(song, "one")
    edit(song, "Kick.volume=-6dB")
    als.write_bytes(b"two")
    done = versions.put_back(song, "one")
    assert done["saved"]["name"] == "before opening 1" and "the Live set was changed" in done["notes"][0]

    def imported(*_: Any) -> Project:
        raise AssertionError("it was imported again")

    monkeypatch.setattr(cli, "_again", imported)
    opened = cli._current(NAME)
    assert opened.data["tracks"] == json.loads(was)["tracks"]
    assert [row["now"] for row in versions.listed(song)] == [True, False]
    assert not versions.save(song)["new"]
    edit(song, "Hats.on=false")
    versions.save(song, "two")
    assert versions.taken(song, "two")[1].data["source"] == json.loads(was)["source"]  # still the set it came from


def test_an_old_version_whose_set_has_changed_can_not_be_made_again(song: Project, tmp_path: Path) -> None:
    als = with_a_set(song, tmp_path)
    song.data["version"] = 9
    song.save()
    versions.save(song, "old")
    with pytest.raises(ProjectError, match="Open it once"):
        versions.taken(song, "old")
    als.write_bytes(b"two")
    for way in (versions.taken, versions.put_back):
        with pytest.raises(ProjectError, match="can't be made as it was"):
            way(song, "old")


def test_stand_ins_come_back_with_their_states(song: Project, tmp_path: Path) -> None:
    state = tmp_path / "fit.state"
    state.write_bytes(b"first fit")
    table = [
        {"track": "Kick", "index": 0, "tag": "Limiter", "with": [{"name": "L", "path": "/L.vst3", "state": str(state)}]}
    ]
    file = song.dir / substitute.FILE
    file.write_text(json.dumps(table))
    versions.save(song, "one")
    state.write_bytes(b"second fit")
    assert versions.save(song)["new"]  # it does not sound the same
    file.unlink()
    versions.put_back(song, "one")
    [row] = substitute.table(song)
    assert Path(row["with"][0]["state"]).read_bytes() == b"first fit"
    assert [r["name"] for r in versions.listed(song) if r["now"]] == ["one"]
    _row, _project, rows, _notes = versions.taken(song, "2")
    assert Path(rows[0]["with"][0]["state"]).read_bytes() == b"second fit"


def test_a_sound_that_changed_is_named(song: Project, tmp_path: Path) -> None:
    versions.save(song, "one")
    kick, hats = (tmp_path / "private folder" / f"{name}.wav" for name in ("Kick", "Hats"))
    os.utime(kick, (1, 1))
    hats.unlink()
    assert versions.put_back(song, "one")["notes"] == [f"{hats} is not there any more", f"{kick} was changed since"]


def test_a_version_is_rendered_and_the_song_stays(song: Project, capsys: Said) -> None:
    versions.save(song, "loud")
    edit(song, "Kick.volume=-30dB")
    was = held(song)
    zpkt("render", NAME)
    now = sound(song.dir / "renders", "Main")
    zpkt("compare", NAME, "loud")
    assert held(song) == was
    said = capsys.readouterr().out
    assert "only in loud: nothing\nonly in now:\n  Kick.volume=-30dB" in said and "Main [version 1]: " in said
    files = [f for f in (song.dir / "renders").glob("*.wav")]
    assert len(files) == 2
    other = next(x for f in files if not np.array_equal(x := np.asarray(sf.read(f)[0]), now))
    zpkt("open", NAME, "loud")
    zpkt("render", NAME)
    assert len(list((song.dir / "renders").glob("*.wav"))) == 2  # the same sound has the same name
    assert np.abs(other).max() > np.abs(now).max()


def test_a_version_takes_no_other_edits(song: Project) -> None:
    versions.save(song, "one")
    with pytest.raises(ProjectError, match="rendered as it is"):
        zpkt("render", NAME, "--version", "one", "--variant", "Kick.on=false")


# ---- exports ---------------------------------------------------------------------------------------------------------


def test_an_export_stays_and_nothing_is_written_over(song: Project, tmp_path: Path, capsys: Said) -> None:
    versions.save(song, "a/b")
    zpkt("export", NAME, "--version", "a/b")
    zpkt("export", NAME)
    zpkt("export", NAME)
    names = sorted(f.name for f in (song.dir / "exports").iterdir())
    assert len(names) == 3 and names[0].startswith(f"{NAME} - a-b 20") and names[2].endswith((" (2).wav", ".wav"))
    [render] = (song.dir / "renders").glob("*.wav")
    for name in names:  # their sound: each file also has the second it was written in
        assert np.array_equal(sf.read(song.dir / "exports" / name)[0], sf.read(render)[0])
    out = tmp_path / "out.wav"
    zpkt("export", NAME, str(out))
    was = out.read_bytes()
    with pytest.raises(ProjectError, match="is there already"):
        zpkt("export", NAME, str(out))
    zpkt("export", NAME, str(tmp_path))
    assert out.read_bytes() == was and len(list(tmp_path.glob(f"{NAME}*.wav"))) == 1
    assert f"exported: {out}" in capsys.readouterr().out


# ---- old renders -----------------------------------------------------------------------------------------------------


def a_render(song: Project, n: int, *more: str, at: float | None = None) -> list[Path]:
    """What a render leaves: its files and its record. `n` tells their sound."""
    at = at or 1_000_000.0 + n * 100
    files = [song.dir / f"renders/{what}_0-96_{n:08x}.wav" for what in ("Main", *more)]
    first = song.dir / f"renders/Main_first_{n:08x}.wav"
    for file in (*files, first):
        file.write_bytes(b"x" * 1000)
        os.utime(file, (at + 1, at + 1))
    record = {"began": at, "result": {"files": {f.stem: {"file": str(f)} for f in files}}}
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(at))
    (song.dir / "runs").mkdir(exist_ok=True)
    (song.dir / f"runs/{stamp}-render.json").write_text(json.dumps(record))
    return files


def left(song: Project) -> set[str]:
    return {f.name for f in (song.dir / "renders").iterdir()}


def test_the_latest_five_stay_whatever_they_are_made_of(song: Project, capsys: Said) -> None:
    all_of = [a_render(song, n, *(["Kick", "Hats"] if n == 3 else [])) for n in range(8)]
    a_render(song, 7, at=1_000_900.0)  # once more: it is the same sound
    before = left(song)
    zpkt("renders", NAME)
    said = capsys.readouterr().out
    assert left(song) == before and "18 file(s)" in said and "can go: 6 file(s)" in said and "--clear" in said
    assert "only be made again where its song was saved" in said
    zpkt("renders", NAME, "--clear")
    assert left(song) == {f.name for files in all_of[3:] for f in files} | {
        f"Main_first_{n:08x}.wav" for n in range(3, 8)
    }
    assert "deleted 6 file(s)" in capsys.readouterr().out


def test_what_is_still_needed_stays(song: Project) -> None:
    files = [a_render(song, n)[0] for n in range(12)]
    (song.dir / "renders/my own.wav").write_bytes(b"x")
    os.utime(song.dir / "renders/my own.wav", (1, 1))
    for file in files[:2]:
        file.write_bytes((song.dir.parent / "private folder/Kick.wav").read_bytes())
        os.utime(file, (1_000_001.0 + files.index(file) * 100,) * 2)
    edit(song, f"Pad: audio 90 {files[0]}")
    versions.save(Project.load(song.dir), "with it")
    versions.put_back(song, versions.save(song, "again")["n"])
    edit(song, "Pad: cut 90 96", f"Hats: audio 90 {files[1]}")
    chat = runs.home() / "chat"
    chat.mkdir(parents=True)
    turns = [{"type": "turn", "song": str(files[n]), "song_before": str(files[n - 1])} for n in (3, 5, 6)]
    (chat / "a.jsonl").write_text("".join(json.dumps(row) + "\n" for row in [*turns, {"type": "undo", "of": 1}]) + "{")
    why = {Path(row["file"]).name: row["stays"] for row in renders.found(song)}
    assert [why[f.name] for f in files] == ["a song plays it"] * 2 + [""] * 2 + ["the chat offers it"] * 3 + [
        "latest"
    ] * 5
    assert why["my own.wav"] and not why["Main_first_00000000.wav"]


def test_fewer_renders_than_that_all_stay(song: Project) -> None:
    for n in range(5):
        a_render(song, n)
    (song.dir / "renders/Old_0-96_aaaaaaaa.wav").write_bytes(b"x")
    assert renders.clear(song) == []


def test_nothing_goes_by_itself_until_it_is_turned_on(song: Project, capsys: Said) -> None:
    old = [a_render(song, n)[0].name for n in range(8)]
    tidy.trim(song)
    assert set(old) < left(song)
    zpkt("renders", "--keep", "5")
    assert "only deleted with --clear" in capsys.readouterr().out
    now = time.time()
    new = [a_render(song, 20 + n, at=now + 10 * n)[0].name for n in range(7)]
    tidy.trim(song)
    assert left(song) >= {*old, *new[2:]} and not left(song) & set(new[:2])
    zpkt("renders", "--keep", "all")
    assert places.settings() == {}


def test_a_render_lets_the_old_ones_go(song: Project) -> None:
    zpkt("renders", "--keep", "2")
    for db in range(1, 5):
        edit(song, f"Kick.volume=-{db}dB")
        zpkt("render", NAME)
        time.sleep(1.1)  # a run's name has seconds
    assert len(left(song)) == 2


@pytest.mark.parametrize("argv", [["--clear"], ["--keep", "0"], ["--keep", "x"]])
def test_a_wrong_line_deletes_nothing(song: Project, argv: list[str]) -> None:
    a_render(song, 1)
    with pytest.raises(ProjectError):
        zpkt("renders", *argv)
    assert places.settings() == {} and len(left(song)) == 2


# ---- while plug-ins are kept open --------------------------------------------------------------------------------------


@pytest.mark.skipif(not RUST, reason="ZPKT_RUST_PROGRAM names no program")
def test_versions_are_compared_by_open_plug_ins(tmp_path: Path) -> None:
    """The program that keeps them open renders both, says nothing of an edited place, and lets old renders go."""
    from tests.daw import songs, toy

    both = [tmp_path / "effect", tmp_path / "synth"]
    for folder in both:
        folder.mkdir()
    song = songs.song(tmp_path / "song", 4, toys=(toy.build(both[0]), toy.build(both[1], instrument=True)))
    env = {**os.environ, "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "on"}

    def said(*argv: str) -> str:
        ran = subprocess.run([RUST, "daw", argv[0], str(song.dir), *argv[1:]], capture_output=True, text=True, env=env)
        assert not ran.returncode, ran.stderr
        return ran.stdout

    track = next(t["name"] for t in song.tracks if t["kind"] not in ("main", "return"))
    try:
        said("save", "one")
        said("render")
        said("set", f"{track}.volume=-20dB")
        now = said("render")
        assert "first, beats" in now
        told = said("compare", "one")
        assert "first, beats" not in told and f"only in now:\n  {track}.volume=-20dB" in told
        files = [Path(line.partition(": ")[2]) for line in told.splitlines() if line.startswith("Main")]
        assert len(files) == 2 and files[0] != files[1]
        fresh = [Path(line.partition(": ")[2]) for argv in (["--version", "one"], []) for line in
                 said("render", "--exact", "--fresh", *argv).splitlines() if line.startswith("Main")]  # fmt: skip
        for file, alone in zip(files, fresh, strict=True):
            one, other = (np.asarray(sf.read(f)[0]) for f in (file, alone))
            assert np.abs(one - other).max() < 1e-5
        subprocess.run([RUST, "daw", "renders", "--keep", "2"], check=True, env=env)
        made = list[Path]()
        for db in range(1, 6):
            said("set", f"{track}.volume=-{db}dB")
            made += [Path(line[6:]) for line in said("render").splitlines() if line.startswith("Main: ")]
            time.sleep(1.1)
        end = time.time() + 30
        while any(f.is_file() for f in made[:3]) and time.time() < end:
            time.sleep(0.5)  # it lets them go once nobody waits
        assert [f.is_file() for f in made] == [False] * 3 + [True] * 2
        assert all(f.is_file() for f in files)  # those are from before it was turned on
    finally:
        subprocess.run([RUST, "daw", "keep", "--stop"], env=env, capture_output=True)
