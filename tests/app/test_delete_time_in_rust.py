"""Delete time and keep only bars in `zpkt daw chat` (`zpkt-chat/src/time.rs`, `zpkt-project/src/time.rs`).

Proves:
- Kept bars render the same audio before and after `-time but`, and `-time` closes up cleanly.
- Undo restores `project.json` to the exact byte, also with another program's edit in between (via `as_before`).
- "keep only bars ...", "delete bars ...", "clear bars ..." need no model; "cut bars ..." offers both.
- Named parts and standing rules move with `-time`, and the model hears that bar numbers changed.
- Python's `edits.py` delegates `-time` and `-time but` to Rust cleanly.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tests.app.test_chat_in_rust import PROGRAM
from tests.app.test_several_models_in_rust import SONG, Page, level, lines, page, song  # noqa: F401
from zpkt.daw import edits, runs

pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


def rust_env() -> dict[str, str]:
    return {**os.environ, "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off"}


def render_wav(song_dir: Path, start: float, end: float, out_dir: Path) -> np.ndarray:
    out_dir.mkdir(parents=True, exist_ok=True)
    run = subprocess.run(
        [PROGRAM, "daw", "render", str(song_dir), "--start", str(start), "--end", str(end), "--into", str(out_dir)],
        env=rust_env(),
        capture_output=True,
        text=True,
        check=True,
    )
    main = next(line.split(": ", 1)[1].strip() for line in run.stdout.splitlines() if line.startswith("Main: "))
    audio, _rate = sf.read(main, always_2d=True)
    return np.asarray(audio, dtype=np.float64)


def run_set(song_dir: Path, *edit_lines: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PROGRAM, "daw", "set", "--", str(song_dir), *edit_lines],
        env=rust_env(),
        capture_output=True,
        text=True,
    )


def test_kept_bars_sound_the_same_and_undo_is_byte_exact(page: Page, tmp_path: Path) -> None:  # noqa: F811
    project_dir = runs.find(SONG).dir
    before_bytes = song()
    before_audio = render_wav(project_dir, 48.0, 80.0, tmp_path / "before")

    take = page.say("deepseek", "keep only bars 13 to 20")
    assert page.models.told == {"deepseek": [], "claude": [], "lfm3": []}
    assert take["used"] == "after" and take["song_bars"] == 8 and take["silent"] == ""
    assert set(take["sounds"]) == {"before", "after"}
    assert "The song has 8 bars now, and had 24." in str(take["replies"])
    assert lines() == ["-time but 48 80"]

    after_audio = render_wav(project_dir, 0.0, 32.0, tmp_path / "after")
    assert before_audio.shape == after_audio.shape
    # Beyond the 10 ms clip-edge fade from the preceding bar, kept audio is bit-identical
    diff = float(np.max(np.abs(before_audio[441:] - after_audio[441:])))
    assert diff < 1e-6, f"kept bars differed after edge by {diff}"

    undone = page.pick(take, "before")
    assert undone["what"] == "done" and undone["take"]["song_bars"] == 24
    assert song() == before_bytes


def test_undo_replays_later_edits_and_refuses_unmappable_ones(page: Page) -> None:  # noqa: F811
    project_dir = runs.find(SONG).dir
    before_bytes = song()

    take = page.say("deepseek", "keep only bars 13 to 20")
    assert take["used"] == "after" and take["song_bars"] == 8

    # Another program edits the shortened song: bar 2 (beats 4..8) was bar 14 (beats 52..56)
    res = run_set(project_dir, "Kick: cut 4 8", "Kick.volume=-3dB")
    assert res.returncode == 0, res.stderr

    undone = page.pick(take, "before")
    assert undone["what"] == "done" and undone["take"]["song_bars"] == 24
    assert lines() == ["Kick: cut 52 56", "Kick.volume=-3dB"]

    # Put back to original and test refusal when a later edit cannot map back
    (project_dir / "project.json").write_bytes(before_bytes)
    take2 = page.say("deepseek", "keep only bars 13 to 20")
    assert take2["song_bars"] == 8
    res = run_set(project_dir, "Kick.volume@ 0:1 4:0.5")
    assert res.returncode == 0, res.stderr
    short_bytes = song()

    refused = page.pick(take2, "before")
    assert refused["what"] == "failed" and "was made for the shorter song" in refused["why"]
    assert song() == short_bytes


def test_delete_clear_and_cut_bars_behave_as_decided(page: Page, tmp_path: Path) -> None:  # noqa: F811
    project_dir = runs.find(SONG).dir
    before_bytes = song()
    before_tail = render_wav(project_dir, 64.0, 96.0, tmp_path / "tail_before")

    # "delete bars 9 to 16" closes up without asking a model
    deleted = page.say("deepseek", "delete bars 9 to 16")
    assert page.models.told == {"deepseek": [], "claude": [], "lfm3": []}
    assert deleted["used"] == "after" and deleted["song_bars"] == 16 and lines() == ["-time 32 64"]
    assert "clear bars 9 to 16" in str(deleted["replies"])
    after_tail = render_wav(project_dir, 32.0, 64.0, tmp_path / "tail_after")
    assert before_tail.shape == after_tail.shape
    assert float(np.max(np.abs(before_tail[441:] - after_tail[441:]))) < 1e-6
    assert page.pick(deleted, "before")["take"]["song_bars"] == 24
    assert song() == before_bytes

    # "clear bars 9 to 16" leaves silence, keeps length
    cleared = page.say("deepseek", "clear bars 9 to 16")
    assert cleared["used"] == "after" and cleared["song_bars"] == 24
    assert all(": cut 32 64" in line for line in lines()) and len(lines()) == 4
    silence = render_wav(project_dir, 32.0, 64.0, tmp_path / "cleared")
    assert float(np.max(np.abs(silence))) < 1e-5
    assert page.pick(cleared, "before")["what"] == "done" and song() == before_bytes

    # "cut bars 9 to 16" offers both without asking a model
    both = page.say("deepseek", "cut bars 9 to 16")
    assert page.models.told == {"deepseek": [], "claude": [], "lfm3": []}
    assert both["used"] == "now" and [k["key"] for k in both["keys"]] == ["now", "A", "B"]
    assert song() == before_bytes and set(both["sounds"]) == {"now", "A", "B"}
    pick_a = page.pick(both, "A")
    assert pick_a["what"] == "done" and pick_a["take"]["song_bars"] == 16 and lines() == ["-time 32 64"]
    pick_b = page.pick(both, "B")
    assert (
        pick_b["what"] == "done"
        and pick_b["take"]["song_bars"] == 24
        and all(": cut 32 64" in line for line in lines())
    )
    pick_now = page.pick(both, "now")
    assert pick_now["what"] == "done" and song() == before_bytes

    # Single-track cut and vague time go to the model
    page.models.say["deepseek"] = lambda _: json.dumps({"do": "cut", "track": "Clap", "bars": [9, 16]})
    clap_cut = page.say("deepseek", "cut the clap in bars 9 to 16")
    assert len(page.models.told["deepseek"]) == 1 and clap_cut["song_bars"] == 24
    assert lines() == ["Clap: cut 32 64"]

    page.models.say["deepseek"] = lambda _: json.dumps({"do": "keep_only", "bars": [13, 20]})
    vague = page.say("deepseek", "keep only around bar 13 to 20")
    assert len(page.models.told["deepseek"]) == 2 and vague["song_bars"] == 8


def test_named_parts_rules_and_since_follow_deleted_time(page: Page) -> None:  # noqa: F811
    page.models.say["deepseek"] = lambda _: "Noted."
    page.say("deepseek", "the drop is bars 17 to 24. From now on never touch bars 17 to 24")
    page.say("deepseek", "delete bars 9 to 16")

    page.models.say["deepseek"] = lambda _: level("Kick", -2)
    page.say("deepseek", "make the kick louder in the drop")
    messages = json.dumps(page.models.told["deepseek"][-1]["messages"])
    assert "The drop is bars 9 to 16." in messages, messages
    assert "bar 17 is bar 9 now" in messages, messages
    assert "never touch bars 9 to 16" in messages, messages


def test_python_edits_delegates_time_to_rust(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setenv("ZPKT_PROGRAM", PROGRAM)
    monkeypatch.setenv("ZPKT_DAW_RUST", "on")
    project = runs.find(SONG)
    kept = edits.change(project, "-time but 48 80")
    assert kept == "-time but 48 80" and project.end_beat() == 32.0
    kept2 = edits.change(project, "-time 16 32")
    assert kept2 == "-time 16 32" and project.end_beat() == 16.0
