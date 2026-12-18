import numpy as np

from zpkt.audio import centre

SR = 48000


def tone(hz: float, s: float = 1.0) -> np.ndarray:
    return 0.3 * np.sin(2 * np.pi * hz * np.arange(int(s * SR)) / SR)


def level(y: np.ndarray, hz: float) -> float:
    spec = np.abs(np.fft.rfft(y * np.hanning(len(y))))
    return float(20 * np.log10(spec[round(hz * len(y) / SR)] + 1e-12))


def test_strip_keeps_the_middle_and_drops_what_is_panned() -> None:
    mid, left = tone(440.0), tone(1500.0)
    x = np.stack([mid + left, mid], axis=1)
    plain, y = x.mean(axis=1), centre.strip(x, SR)
    assert len(y) == len(plain)
    assert abs(level(y, 440.0) - level(plain, 440.0)) < 1.0
    assert level(y, 1500.0) < level(plain, 1500.0) - 30.0


def test_wide_finds_when_a_sound_sits_at_the_side() -> None:
    mid, left = tone(440.0, 2.0), tone(1500.0, 2.0)
    left[: SR // 2] = 0.0
    left[SR:] = 0.0
    found = centre.wide(np.stack([mid + left, mid], axis=1), SR)
    assert len(found) == 1
    assert abs(found[0][0] - 0.5) < 0.03 and abs(found[0][1] - 1.0) < 0.03
