"""Reading a kit's pads from a Drum Rack preset (zpkt.engine.kits), on a made-up preset shaped as Live's."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from tests.engine import fakes
from zpkt.engine import kits


def test_a_pad_s_pitch_is_128_minus_its_receiving_note_and_its_sample_is_the_zone_for_velocity_100(
    tmp_path: Path,
) -> None:
    lib = fakes.library(tmp_path)
    kit = kits.resolve("Test Core Kit", [lib])
    assert sorted(kit.pads) == [36, 37, 38, 39, 42, 46]  # ReceivingNote 92 is the kick on 36, as in the 909 Core Kit
    kick = kit.pads[36]
    assert kick.name == "Bass Drum"
    assert kick.sample is not None and kick.sample.source == lib / "Samples/Drums/kick-hard.wav"  # key 60, 64-127
    assert not kick.sample.trimmed


def test_samples_are_found_in_the_library_not_at_the_build_machine_s_paths(tmp_path: Path) -> None:
    lib = fakes.library(tmp_path)
    kit = kits.resolve("test core kit.adg", [lib])  # any case, with or without .adg
    for pad in kit.pads.values():
        if pad.sample is not None:
            assert pad.sample.source.is_file() and str(pad.sample.source).startswith(str(lib))


def test_a_drum_sampler_a_trimmed_zone_a_synth_pad_and_effects(tmp_path: Path) -> None:
    kit = kits.resolve("Test Core Kit", [fakes.library(tmp_path)])
    clap, zap, snare, open_hat = kit.pads[39], kit.pads[37], kit.pads[38], kit.pads[46]
    assert clap.sample is not None and clap.sample.source.name == "clap.wav"
    assert zap.sample is None and any("Operator" in n and "silent" in n for n in zap.notes)
    assert snare.sample is not None and snare.notes == ["its effects: Saturator"]
    assert open_hat.sample is not None and (open_hat.sample.start, open_hat.sample.end) == (100, 1999)
    left = kit.left_out([37, 38])
    assert left[0].startswith("each pad's own processing")
    assert "pad 38 (Snare): its effects: Saturator" in left and not any("pad 36" in x for x in left)


def test_chokes_are_the_choke_groups_among_the_pitches_played(tmp_path: Path) -> None:
    kit = kits.resolve("Test Core Kit", [fakes.library(tmp_path)])
    assert kit.chokes([36, 42, 46]) == [[42, 46]]
    assert kit.chokes([36, 42]) == []  # a group of one cuts nothing off


def test_a_kit_wrapped_in_an_instrument_rack_plays_its_drum_rack_and_says_what_is_around_it(tmp_path: Path) -> None:
    kit = kits.resolve("Test Core Kit", [fakes.library(tmp_path, wrapped=True)])
    assert 36 in kit.pads
    assert any("around its Drum Rack: Saturator" in x for x in kit.ignored)


def test_a_missing_kit_or_a_file_that_is_not_a_preset_is_a_kit_error(tmp_path: Path) -> None:
    lib = fakes.library(tmp_path)
    with pytest.raises(kits.KitError, match="no kit called 'Nope Kit'"):
        kits.resolve("Nope Kit", [lib])
    bad = lib / "Racks" / "Drum Racks" / "Bad Kit.adg"
    bad.write_bytes(b"not gzip")
    with pytest.raises(kits.KitError, match="not a Drum Rack preset"):
        kits.resolve("Bad Kit", [lib])


def test_a_missing_sample_leaves_the_pad_silent_and_says_so(tmp_path: Path) -> None:
    lib = fakes.library(tmp_path)
    (lib / "Samples/Drums/closed.wav").unlink()
    kit = kits.resolve("Test Core Kit", [lib])
    assert kit.pads[42].sample is None and any("not in the library" in n for n in kit.pads[42].notes)


def test_the_converted_file_s_name_has_no_spaces_and_changes_with_the_frames(tmp_path: Path) -> None:
    src = fakes.wav(tmp_path / "Kick 909 Tune11.wav")
    whole, cut = kits.Sample(src), kits.Sample(src, 10, 99)
    assert " " not in whole.file_name() and whole.file_name().startswith("kick-909-tune11-")
    assert whole.file_name() != cut.file_name()


def test_the_core_library_is_inside_the_rig_s_live_app(monkeypatch: pytest.MonkeyPatch) -> None:
    from zpkt.ableton_live import config

    monkeypatch.setenv("ZPKT_LIVE_APP", "Ableton Live 12 Suite")
    config.rig.cache_clear()
    try:
        assert kits.core_library() == Path(
            "/Applications/Ableton Live 12 Suite.app/Contents/App-Resources/Core Library"
        )
    finally:
        config.rig.cache_clear()


def test_a_pad_s_tune_volume_and_pan_add_up_from_its_chains_its_sampler_and_its_zone(tmp_path: Path) -> None:
    lib = tmp_path / "Core Library"
    fakes.wav(lib / "Samples" / "a.wav")
    fakes.wav(lib / "Samples" / "b.wav")
    root, rack = fakes.drum_rack()
    zone = {"name": "A", "rel": "Samples/a.wav", "root": 58, "detune": 50, "volume": 0.5, "pan": 0.25}
    fakes.pad(rack, 36, parts=[zone], pad_mixer=(0.5, 0.5), chain_mixer=(1.0, 0.5),
              player={"transpose": -3, "fine": 25, "volume": -6, "pan": 0.25})  # fmt: skip
    fakes.pad(rack, 39, drum_cell="Samples/b.wav", player={"transpose": 2, "detune": -50, "volume": -12, "pan": -0.3})
    fakes.save(root, lib / "Racks" / "Drum Racks" / "Level Kit.adg")
    kit = kits.resolve("Level Kit", [lib])
    a, b = kit.pads[36], kit.pads[39]
    # -3 semitones and 25 cents on the Simpler, the note 60 two above the zone's root 58, and 50 cents on the zone
    assert a.tune == pytest.approx(-0.25)
    # the pad's chain at half gain, the rack's chain at unity, the Simpler at -6 dB, the zone at half gain
    assert a.volume_db == pytest.approx(-6.0 + 2 * 20 * math.log10(0.5))
    assert a.pan == 1.0  # 0.5 + 0.5 + 0.25 + 0.25, clamped
    assert (b.tune, b.volume_db, b.pan) == (pytest.approx(1.5), -12.0, pytest.approx(-0.3))
    shown = kit.summary([36, 39])["pads"]
    assert shown["39"]["tune"] == 1.5 and shown["39"]["volume_db"] == -12.0


def test_a_preset_that_sets_no_level_leaves_its_pads_at_zero_and_left_out_says_what_is_not_played(
    tmp_path: Path,
) -> None:
    kit = kits.resolve("Test Core Kit", [fakes.library(tmp_path)])
    assert all((p.tune, p.volume_db, p.pan) == (0.0, 0.0, 0.0) for p in kit.pads.values())
    said = kit.left_out([36])[0]
    assert "but its tuning, volume and pan" in said and "envelopes" in said
