"""zpkt.daw: Live plays nothing behind a plug-in whose output stays under -100 dB (`host.live_silence`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from zpkt.daw import host
from zpkt.daw.host import SILENCE_BLOCK as B

LIVE = json.loads((Path(__file__).parent / "data" / "live_silence.json").read_text())
LOUD, QUIET = 3e-5, 5e-6


def blocks(levels: list[float], right: list[float] | None = None) -> np.ndarray:
    """Stereo audio whose blocks hold these levels (the right side its own, if given)."""
    left = np.repeat(np.asarray(levels, dtype=np.float32), B)
    return np.stack([left, np.repeat(np.asarray(right if right is not None else levels, dtype=np.float32), B)])


def pattern(audio: np.ndarray) -> str:
    count = audio.shape[1] // B
    return "".join("#" if np.abs(audio[:, k * B : (k + 1) * B]).any() else "." for k in range(count))


@pytest.mark.parametrize("case", sorted(LIVE["cases"]))
def test_the_rule_is_live_s_block_for_block(case: str) -> None:
    """A lab probe of 287 blocks at set levels through a VST3 and a VST2 plug-in: the fixture holds what each
    plug-in gave per block and which blocks Live's export played as nothing."""
    measured = LIVE["cases"][case]
    assert pattern(host.live_silence(blocks(measured["left"], measured["right"]))) == measured["silent"]


def test_a_quiet_block_is_silence_when_the_two_before_it_were_quiet() -> None:
    audio = blocks([LOUD, QUIET, QUIET, QUIET, QUIET, LOUD, QUIET, LOUD, QUIET, QUIET, QUIET])
    out = host.live_silence(audio)
    assert pattern(out) == "###..#####."
    assert np.array_equal(out[:, : 3 * B], audio[:, : 3 * B])  # what is heard is untouched


def test_a_render_that_starts_quiet_starts_silent() -> None:
    assert pattern(host.live_silence(blocks([QUIET, QUIET, LOUD, QUIET, QUIET, QUIET]))) == "..###."


def test_one_loud_sample_on_one_side_is_a_loud_block() -> None:
    audio = blocks([LOUD] + [QUIET] * 8)
    audio[1, 4 * B + 7] = 1e-5  # the threshold itself is loud
    assert pattern(host.live_silence(audio)) == "###.###.."


def test_nothing_is_copied_when_nothing_is_quiet() -> None:
    audio = blocks([LOUD] * 4)
    assert host.live_silence(audio) is audio


def test_the_blocks_are_counted_in_the_plug_in_s_own_time() -> None:
    """A plug-in with a delay: Live decides on the blocks the plug-in gives, then takes the delay out, so in the
    song's time the silence starts that much before a block's edge (measured on Dist COLDFIRE, 95 samples)."""

    class Delayed:
        latency = 95

        def process(self, fed: np.ndarray | None = None, *, frames: int, **_more: Any) -> np.ndarray:
            out = np.zeros((2, frames), dtype=np.float32)
            if fed is not None:  # not the silence it is run on before the render (`host.lead_in`)
                out[:, self.latency :] = fed[:, : frames - self.latency]
            return out

    hosted = host.HostedVst3.__new__(host.HostedVst3)
    hosted.rate, hosted.fx = 44100, Delayed()
    audio = blocks([LOUD] * 4 + [QUIET] * 6)
    out = hosted.run(audio, frames=audio.shape[1], tempo=120.0, start_beat=0.0)
    heard = np.flatnonzero(np.abs(out).max(axis=0))
    # The quiet part reaches the plug-in's output at sample 4 * 512 + 95, inside its block 4; blocks 5 and 6 are
    # quiet throughout, so its block 7 is the first silent one, and that is the song's sample 7 * 512 - 95.
    assert heard[-1] == 7 * B - 95 - 1
