"""What a time taken on a busy computer says about a free one (scripts/yardstick.py, scripts/yardstick_curve.py)."""

import json
from pathlib import Path

import numpy as np
import pytest


@pytest.fixture
def scripts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    monkeypatch.setenv("ZPKT_EDIT_MODEL_SHADOW", "false")


def taken(bend: float) -> list[dict[str, float]]:
    """An edit of 2 s at six loads, three times each, that slows down more and more (or, below 0, less and less)."""
    rng, out = np.random.default_rng(3), list[dict[str, float]]()
    for load in range(6):
        for _ in range(3):
            all_cores = 1 + 0.35 * load + rng.normal(0, 0.02)
            x = max(0.0, all_cores - 1)
            time = 2 * (1 + (0.3 if bend > 0 else 1.3) * x + bend * x * x) * (1 + rng.normal(0, 0.02))
            out.append({"load": load, "one": 1 + 0.02 * load, "all": all_cores, "place": time / 4, "song": time})
    return out


@pytest.mark.usefixtures("scripts")
@pytest.mark.parametrize("bend", [0.6, -0.3])
def test_a_curve_says_better_than_plain_scaling_what_a_free_computer_needs(bend: float) -> None:
    from yardstick_curve import compare

    ways, best = compare(taken(bend), "song")
    plain = min(half for name, half, _most in ways if name.startswith("plain"))
    assert best.miss < min(0.05, plain) and abs(best.free / 2 - 1) < 0.06
    slower = best.slower(np.linspace(0.5, best.most, 50))
    assert slower[0] == 1 and (np.diff(slower) >= -1e-9).all()


@pytest.mark.usefixtures("scripts")
def test_the_curve_is_used_as_far_as_it_was_measured(tmp_path: Path) -> None:
    from yardstick import Taken, Yard
    from yardstick_curve import compare

    yard = object.__new__(Yard)
    yard.book, yard.best = tmp_path / "yardstick.json", {"one": 1.0, "all": 1.0}
    busy, busier = Taken(1.04, 1.7, 0, ""), Taken(1.4, 9.0, 0, "")
    assert yard.free(2.0, [busy]) == pytest.approx((2 / 1.7, 2 / 1.04))  # nothing was measured
    curves = {what: compare(taken(0.6), what)[1].__dict__ for what in ("place", "song")}
    (tmp_path / "yardstick-curve.json").write_text(json.dumps({"curves": curves}))
    low, high = yard.free(2 * (1 + 0.3 * 0.7 + 0.6 * 0.49), [busy])
    assert 1.8 < low < 2.0 < high < 2.2
    assert yard.free(9.0, [busier]) == pytest.approx((1.0, 9 / 1.4))  # busier than any load it has seen


@pytest.mark.usefixtures("scripts")
def test_a_model_that_trains_is_seen() -> None:
    from yardstick import Taken, gpu_busy, wired

    said = '"PerformanceStatistics" = {"In use system memory"=9,"Device Utilization %"=93,"Renderer Utilization %"=91}'
    assert gpu_busy(said) == 93 and gpu_busy("") is None
    stat = "Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages wired down:                  655360.\n"
    assert wired(stat) == 10.0 and wired("") is None
    assert "graphics processor is 93% busy" in Taken(0.004, 0.01, 0.5, "", 93.0).told()
