import numpy as np

from zpkt.audio import consonants

SR = 48000


def syllable(hiss: float) -> np.ndarray:
    """60 ms of hiss, 200 ms of a 220 Hz vowel, 40 ms of quiet."""
    rng = np.random.default_rng(1)
    t = np.arange(int(0.2 * SR)) / SR
    return np.concatenate(
        [hiss * rng.standard_normal(int(0.06 * SR)), 0.4 * np.sin(2 * np.pi * 220 * t), np.zeros(int(0.04 * SR))]
    )


def rms(y: np.ndarray) -> float:
    return float(np.sqrt(np.mean(y**2)))


def test_parts_find_the_vowel_and_lift_leaves_it_alone() -> None:
    x = np.concatenate([syllable(0.02), syllable(0.08)])
    ps = consonants.parts(x, SR, [("tat", 0.0, 0.3), ("tat", 0.3, 0.6)])
    assert abs(ps[0]["vowel"] - 0.06) < 0.015 and abs(ps[0]["coda"] - 0.26) < 0.015
    assert ps[1]["crisp_in"] > ps[0]["crisp_in"] + 6
    y = consonants.lift(x, SR, ps, 6.0)
    a, b = int(0.01 * SR), int(0.05 * SR)
    assert abs(20 * np.log10(rms(y[a:b]) / rms(x[a:b])) - 6.0) < 0.5
    v0, v1 = int(0.1 * SR), int(0.2 * SR)
    assert np.allclose(y[v0:v1], x[v0:v1])


def test_borrow_lays_the_crispest_start_over_the_others() -> None:
    x = np.concatenate([syllable(0.02), syllable(0.08)])
    ps = consonants.parts(x, SR, [("ta", 0.0, 0.3), ("ta", 0.3, 0.6)])
    y = consonants.borrow(x, SR, ps, mix=1.0)
    a, b = int(0.01 * SR), int(0.05 * SR)
    assert rms(y[a:b]) > 3 * rms(x[a:b])
    assert np.allclose(y[int(0.3 * SR) :], x[int(0.3 * SR) :])  # the donor itself is untouched
    assert np.allclose(y[int(0.1 * SR) : int(0.2 * SR)], x[int(0.1 * SR) : int(0.2 * SR)])


def test_spelled_says_where_a_syllable_has_consonants() -> None:
    assert consonants.spelled("ba") == (True, False)
    assert consonants.spelled("is") == (False, True)
    assert consonants.spelled("love") == (True, True)
    assert consonants.spelled("yeah") == (True, False)
    assert consonants.spelled("true") == (True, False)
    assert consonants.spelled("me") == (True, False)
    assert consonants.spelled("i'm") == (False, True)


def test_borrow_never_turns_a_silent_donor_up() -> None:
    x = np.concatenate([syllable(0.02), syllable(0.08)])
    ps = consonants.parts(x, SR, [("ta", 0.0, 0.3), ("ta", 0.3, 0.6)])
    quiet = np.concatenate([syllable(0.02), syllable(0.08)]) * 1e-6
    y = consonants.borrow(x, SR, ps, donor=quiet, donor_parts=consonants.parts(quiet, SR, [("ta", 0.0, 0.3)]))
    assert np.allclose(y, x)


def test_place_sets_a_piece_after_a_quiet_gap() -> None:
    x = np.full(SR, 0.2)
    y = consonants.place(x, SR, 0.5, np.full(int(0.02 * SR), 0.7), clear_from=0.45)
    assert np.allclose(y[: int(0.45 * SR)], 0.2)
    assert np.allclose(y[int(0.46 * SR) : int(0.5 * SR)], 0.0)
    assert abs(y[int(0.51 * SR)] - 0.7) < 1e-9
    assert np.allclose(y[int(0.52 * SR) + 1 :], 0.2)


def test_insert_makes_room_and_covers_nothing() -> None:
    x = np.full(SR, 0.2)
    y = consonants.insert(x, SR, 0.5, np.full(int(0.02 * SR), 0.7), before_s=0.05, after_s=0.01)
    assert len(y) == len(x) + int(0.08 * SR)
    assert np.allclose(y[: int(0.5 * SR)], 0.2) and np.allclose(y[int(0.58 * SR) + 1 :], 0.2)
    assert np.allclose(y[int(0.5 * SR) : int(0.55 * SR)], 0.0)
    assert abs(y[int(0.56 * SR)] - 0.7) < 1e-9
