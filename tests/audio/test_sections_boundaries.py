"""Section boundaries, graded builds and the 8-bar phase test (zpkt#225), on siggen.section_track."""

import pytest

from zpkt.audio.meters import sections as SE
from zpkt.audio.meters import siggen

SR = 44100


def _structure(step_db=3.0, **kw):
    x, truth = siggen.section_track(SR, 140.0, step_db=step_db)
    return SE.structure(SE.bar_table(x, SR, 140.0, SE.anchor(x, SR)), **kw), truth


def test_planted_boundaries_exactly():
    st, truth = _structure()
    assert [d["bar"] for d in st["boundaries"]] == truth["boundaries"]
    assert {d["kind"] for d in st["boundaries"]} == {"cliff"}
    by = {d["bar"]: d for d in st["boundaries"]}
    assert by[25]["jump_db"] < 0 < by[33]["jump_db"]  # the break goes down, the return comes up
    assert by[9]["band"] == "sub_20_120" and by[17]["band"] == "bite_1k_3k2"


def test_min_jump_sets_the_smallest_step():
    st, _ = _structure(step_db=1.5)
    assert 37 not in [d["bar"] for d in st["boundaries"]]
    st, _ = _structure(step_db=1.5, min_jump_db=1.2)
    assert 37 in [d["bar"] for d in st["boundaries"]]


def test_graded_build_is_a_ramp_not_a_boundary():
    st, truth = _structure()
    rp = [r for r in st["ramps"] if r["band"] == truth["ramp_band"]]
    assert len(rp) == 1
    assert rp[0]["bars"][0] == pytest.approx(truth["ramp"][0], abs=1) and rp[0]["bars"][1] == truth["ramp"][1]
    assert rp[0]["change_db"] > SE.MIN_JUMP_DB


def test_steady_loop_has_no_boundaries():
    x = siggen.tempo_track(SR, 140.0, bars=32, bass="eighths")
    st = SE.structure(SE.bar_table(x, SR, 140.0, SE.anchor(x, SR)))
    assert st["boundaries"] == [] and st["ramps"] == []


def test_phase_test():
    on = SE.phase_test(list(range(9, 128, 8)), 128)
    assert on["best_phase"] == 0 and on["on_best_phase"] == 15 and on["p_value"] < 0.001
    assert set(on["intervals"]) == {8}
    mixed = [4, 11, 19, 30, 46, 53, 70, 85, 99, 118]
    assert SE.phase_test(mixed, 128)["p_value"] > 0.1
    assert SE.phase_test(mixed, 128) == SE.phase_test(mixed, 128)  # fixed seed: reproducible
    assert SE.phase_test([], 64)["p_value"] is None
