#!/usr/bin/env python3
"""Pure-stdlib WAV PCM listening oracles for zpkt QA.

No numpy, no scipy, no pytest. Inspects captured WAV files and emits a structured
Audio Hearing Report (JSON + plain-English summary) checking:
  1. Silence & active-sound timing (detects unexpected silence while Player.playing)
  2. Clipping / distortion (peak dBFS + consecutive full-scale sample runs >= 32766)
  3. Click / pop / discontinuity spikes (first-difference local-energy spike ratio)
  4. Spectral balance (sub/low/mid/high energy ratios via pure-Python radix-2 FFT)
  5. L/R stereo balance & correlation (catches broken mono/panning or dead channels)
  6. 50 ms time-series RMS envelope (verifies timely start, clean stop, audible change)
  7. Before-vs-After diff check (verifies audible change in the expected direction)
"""

from __future__ import annotations

import argparse
import array
import cmath
import json
import math
import struct
import sys
import wave
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DB_FLOOR = -120.0
FULL_SCALE_16 = 32768.0
CLIP_THRESHOLD_16 = 32766
BAND_EDGES_HZ: tuple[tuple[str, float, float], ...] = (
    ("sub", 20.0, 80.0),
    ("low", 80.0, 250.0),
    ("mid", 250.0, 4000.0),
    ("high", 4000.0, 20000.0),
)


def _linear_to_dbfs(value: float, floor: float = DB_FLOOR) -> float:
    if value <= 0.0:
        return floor
    return max(floor, 20.0 * math.log10(value))


def _read_wav_pcm(path: Path) -> tuple[list[float], list[float], int, int, int]:
    """Read a PCM WAV file and return (left, right, sample_rate, channels, sampwidth).

    Normalized samples are floats in [-1.0, 1.0]. Mono files return identical left/right
    views while preserving `channels == 1` in metadata.
    """
    with wave.open(str(path), "rb") as w:
        channels = w.getnchannels()
        sampwidth = w.getsampwidth()
        rate = w.getframerate()
        nframes = w.getnframes()
        raw = w.readframes(nframes)

    if channels < 1:
        raise ValueError(f"Unsupported channel count {channels} in {path}")
    if sampwidth not in (1, 2, 3, 4):
        raise ValueError(f"Unsupported WAV sample width {sampwidth} bytes in {path}")

    if sampwidth == 2:
        samples = array.array("h")
        samples.frombytes(raw)
        if sys.byteorder != "little":
            samples.byteswap()
        scale = 1.0 / 32768.0
        if channels == 1:
            mono = [s * scale for s in samples]
            return mono, mono, rate, channels, sampwidth
        left = [s * scale for s in samples[0::channels]]
        right = [s * scale for s in samples[1::channels]]
        return left, right, rate, channels, sampwidth

    if sampwidth == 1:
        scale = 1.0 / 128.0
        if channels == 1:
            mono = [(b - 128) * scale for b in raw]
            return mono, mono, rate, channels, sampwidth
        left = [(b - 128) * scale for b in raw[0::channels]]
        right = [(b - 128) * scale for b in raw[1::channels]]
        return left, right, rate, channels, sampwidth

    if sampwidth == 3:
        scale = 1.0 / 8388608.0
        stride = 3 * channels
        left_out: list[float] = []
        right_out: list[float] = []
        for off in range(0, len(raw), stride):
            v0 = int.from_bytes(raw[off : off + 3], "little", signed=True) * scale
            left_out.append(v0)
            if channels > 1:
                v1 = int.from_bytes(raw[off + 3 : off + 6], "little", signed=True) * scale
                right_out.append(v1)
        if channels == 1:
            return left_out, left_out, rate, channels, sampwidth
        return left_out, right_out, rate, channels, sampwidth

    # 32-bit signed PCM
    count = len(raw) // 4
    ints = struct.unpack(f"<{count}i", raw)
    scale = 1.0 / 2147483648.0
    if channels == 1:
        mono = [s * scale for s in ints]
        return mono, mono, rate, channels, sampwidth
    left = [s * scale for s in ints[0::channels]]
    right = [s * scale for s in ints[1::channels]]
    return left, right, rate, channels, sampwidth


def _fft_radix2(samples: Sequence[float]) -> list[complex]:
    """Iterative Cooley-Tukey radix-2 FFT for power-of-two real input length."""
    n = len(samples)
    if n == 0 or (n & (n - 1)) != 0:
        raise ValueError(f"FFT length must be a positive power of 2, got {n}")
    bits = n.bit_length() - 1
    data = [complex(0.0, 0.0)] * n
    for i in range(n):
        rev = 0
        x = i
        for _ in range(bits):
            rev = (rev << 1) | (x & 1)
            x >>= 1
        data[rev] = complex(samples[i], 0.0)

    size = 2
    while size <= n:
        half = size // 2
        step = -2.0 * math.pi / size
        w_step = cmath.exp(complex(0.0, step))
        for start in range(0, n, size):
            w = complex(1.0, 0.0)
            for k in range(half):
                u = data[start + k]
                v = data[start + k + half] * w
                data[start + k] = u + v
                data[start + k + half] = u - v
                w *= w_step
        size <<= 1
    return data


@dataclass
class Issue:
    code: str
    severity: str  # "error" | "warning"
    message: str


@dataclass
class SilenceReport:
    rms_dbfs: float
    active_fraction: float
    is_silent: bool
    unexpected_silence: bool
    first_active_s: float | None
    last_active_s: float | None
    threshold_dbfs: float


@dataclass
class ClippingReport:
    peak_linear: float
    peak_dbfs: float
    peak_sample_16: int
    full_scale_samples: int
    max_consecutive_full_scale: int
    clipped_runs: int
    is_clipped: bool


@dataclass
class ClickEvent:
    time_s: float
    channel: str
    jump: float
    spike_ratio: float


@dataclass
class ClickReport:
    has_clicks: bool
    click_count: int
    max_jump: float
    max_spike_ratio: float
    events: list[ClickEvent] = field(default_factory=list)


@dataclass
class SpectralReport:
    band_ratios: dict[str, float]
    band_dbfs: dict[str, float]
    spectral_centroid_hz: float
    dominant_band: str


@dataclass
class StereoReport:
    left_rms_dbfs: float
    right_rms_dbfs: float
    balance_db: float
    pan_index: float
    correlation: float
    is_unbalanced: bool
    one_channel_dead: bool


@dataclass
class EnvelopeBucket:
    t_s: float
    rms_dbfs: float
    peak_dbfs: float


@dataclass
class EnvelopeReport:
    bucket_ms: float
    num_buckets: int
    active_buckets: int
    start_s: float | None
    end_s: float | None
    min_active_dbfs: float | None
    max_dbfs: float
    stops_cleanly: bool
    buckets: list[EnvelopeBucket] = field(default_factory=list)


@dataclass
class AudioHearingReport:
    path: str
    duration_s: float
    sample_rate: int
    channels: int
    sample_width_bytes: int
    total_frames: int
    silence: SilenceReport
    clipping: ClippingReport
    clicks: ClickReport
    spectral: SpectralReport
    stereo: StereoReport
    envelope: EnvelopeReport
    issues: list[Issue]
    passed: bool
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)


@dataclass
class BeforeAfterDiffReport:
    before_path: str
    after_path: str
    before_rms_dbfs: float
    after_rms_dbfs: float
    delta_rms_dbfs: float
    before_peak_dbfs: float
    after_peak_dbfs: float
    delta_peak_dbfs: float
    band_delta_ratios: dict[str, float]
    delta_centroid_hz: float
    waveform_diff_rms_dbfs: float
    audibly_changed: bool
    direction: str
    expected_direction: str | None
    expected_delta_db: float | None
    tolerance_db: float
    matches_expectation: bool
    passed: bool
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)


def _compute_envelope(
    left: list[float],
    right: list[float],
    rate: int,
    *,
    bucket_ms: float = 50.0,
    active_threshold_dbfs: float = -60.0,
) -> EnvelopeReport:
    n = len(left)
    step = max(1, round(rate * bucket_ms / 1000.0))
    buckets: list[EnvelopeBucket] = []
    active_vals: list[float] = []
    start_s: float | None = None
    end_s: float | None = None
    max_dbfs = DB_FLOOR

    for i in range(0, n, step):
        end = min(n, i + step)
        count = end - i
        if count <= 0:
            continue
        sum_sq = 0.0
        peak = 0.0
        for j in range(i, end):
            lv = left[j]
            rv = right[j]
            sum_sq += 0.5 * (lv * lv + rv * rv)
            al = abs(lv)
            ar = abs(rv)
            if al > peak:
                peak = al
            if ar > peak:
                peak = ar
        rms = math.sqrt(sum_sq / count)
        rms_db = round(_linear_to_dbfs(rms), 2)
        peak_db = round(_linear_to_dbfs(peak), 2)
        t_s = round(i / rate, 4)
        buckets.append(EnvelopeBucket(t_s=t_s, rms_dbfs=rms_db, peak_dbfs=peak_db))
        if rms_db > max_dbfs:
            max_dbfs = rms_db
        if rms_db > active_threshold_dbfs:
            active_vals.append(rms_db)
            if start_s is None:
                start_s = t_s
            end_s = round(end / rate, 4)

    stops_cleanly = bool(buckets) and buckets[-1].rms_dbfs <= active_threshold_dbfs
    return EnvelopeReport(
        bucket_ms=bucket_ms,
        num_buckets=len(buckets),
        active_buckets=len(active_vals),
        start_s=start_s,
        end_s=end_s,
        min_active_dbfs=min(active_vals) if active_vals else None,
        max_dbfs=round(max_dbfs, 2),
        stops_cleanly=stops_cleanly,
        buckets=buckets,
    )


def _detect_clipping(
    left: list[float],
    right: list[float],
    channels: int,
    *,
    clip_threshold_16: int = CLIP_THRESHOLD_16,
    min_clip_run: int = 3,
) -> ClippingReport:
    thresh_lin = clip_threshold_16 / FULL_SCALE_16
    ch_list = [left] if channels == 1 else [left, right]
    peak_linear = 0.0
    full_scale_samples = 0
    max_run = 0
    clipped_runs = 0
    total_samples = 0

    for ch in ch_list:
        total_samples += len(ch)
        run = 0
        for s in ch:
            a = abs(s)
            if a > peak_linear:
                peak_linear = a
            if a >= thresh_lin:
                full_scale_samples += 1
                run += 1
                if run > max_run:
                    max_run = run
            else:
                if run >= min_clip_run:
                    clipped_runs += 1
                run = 0
        if run >= min_clip_run:
            clipped_runs += 1

    peak_16 = min(32768, round(peak_linear * FULL_SCALE_16))
    is_clipped = (
        clipped_runs > 0 or max_run >= min_clip_run or full_scale_samples >= max(10, int(0.001 * total_samples))
    )
    return ClippingReport(
        peak_linear=round(peak_linear, 6),
        peak_dbfs=round(_linear_to_dbfs(peak_linear), 2),
        peak_sample_16=peak_16,
        full_scale_samples=full_scale_samples,
        max_consecutive_full_scale=max_run,
        clipped_runs=clipped_runs,
        is_clipped=is_clipped,
    )


def _detect_clicks(
    left: list[float],
    right: list[float],
    rate: int,
    channels: int,
    *,
    min_jump: float = 0.15,
    min_spike_ratio: float = 6.0,
    window_ms: float = 10.0,
    coalesce_ms: float = 5.0,
) -> ClickReport:
    """Detect harsh sample-to-sample jumps / pops via local first-difference spike ratio."""
    ch_pairs = [("M", left)] if channels == 1 else [("L", left), ("R", right)]
    half_win = max(16, round(rate * window_ms / 2000.0))
    guard = 2
    coalesce_frames = max(1, round(rate * coalesce_ms / 1000.0))
    events: list[ClickEvent] = []
    max_jump = 0.0
    max_ratio = 0.0

    for label, ch in ch_pairs:
        n = len(ch)
        if n < 4:
            continue
        diffs = [0.0] * n
        # Prefix sum of |diffs| enables O(1) local baseline lookup around any candidate jump.
        prefix = [0.0] * (n + 1)
        candidates: list[int] = []
        acc = 0.0
        for i in range(1, n):
            d = abs(ch[i] - ch[i - 1])
            diffs[i] = d
            acc += d
            prefix[i + 1] = acc
            if d > max_jump:
                max_jump = d
            if d >= min_jump:
                candidates.append(i)

        last_event_idx = -coalesce_frames * 2
        for idx in candidates:
            d = diffs[idx]
            lo = max(1, idx - half_win)
            hi = min(n - 1, idx + half_win)
            g_lo = max(lo, idx - guard)
            g_hi = min(hi, idx + guard)
            total_sum = prefix[hi + 1] - prefix[lo]
            guard_sum = prefix[g_hi + 1] - prefix[g_lo]
            bg_count = (hi - lo + 1) - (g_hi - g_lo + 1)
            local_mean = ((total_sum - guard_sum) / bg_count) if bg_count > 0 else 0.0
            ratio = d / max(local_mean, 1e-4)
            if ratio > max_ratio:
                max_ratio = ratio
            if ratio >= min_spike_ratio:
                if idx - last_event_idx <= coalesce_frames:
                    # Keep the strongest impulse in the same short burst.
                    if events and events[-1].channel == label and d > events[-1].jump:
                        events[-1] = ClickEvent(
                            time_s=round(idx / rate, 5),
                            channel=label,
                            jump=round(d, 4),
                            spike_ratio=round(ratio, 2),
                        )
                else:
                    events.append(
                        ClickEvent(
                            time_s=round(idx / rate, 5),
                            channel=label,
                            jump=round(d, 4),
                            spike_ratio=round(ratio, 2),
                        )
                    )
                    last_event_idx = idx

    events.sort(key=lambda e: e.time_s)
    return ClickReport(
        has_clicks=len(events) > 0,
        click_count=len(events),
        max_jump=round(max_jump, 4),
        max_spike_ratio=round(max_ratio, 2),
        events=events[:50],
    )


def _compute_spectral(left: list[float], right: list[float], rate: int, *, fft_size: int = 4096) -> SpectralReport:
    n = len(left)
    zero_ratios = {name: 0.0 for name, _, _ in BAND_EDGES_HZ}
    zero_db = {name: DB_FLOOR for name, _, _ in BAND_EDGES_HZ}
    if n < 32 or rate <= 0:
        return SpectralReport(
            band_ratios=zero_ratios,
            band_dbfs=zero_db,
            spectral_centroid_hz=0.0,
            dominant_band="none",
        )

    size = fft_size
    while size > n and size > 64:
        size //= 2
    if n < size:
        # Zero-pad very short clips to a valid radix-2 length.
        pad = size - n
        mono = [0.5 * (left[i] + right[i]) for i in range(n)] + [0.0] * pad
        starts = [0]
    else:
        mono = [0.5 * (left[i] + right[i]) for i in range(n)]
        max_frames = 8
        span = n - size
        if span <= 0:
            starts = [0]
        else:
            count = min(max_frames, max(1, n // size))
            starts = [round(k * span / max(1, count - 1)) for k in range(count)] if count > 1 else [0]

    window = [0.5 * (1.0 - math.cos(2.0 * math.pi * i / (size - 1))) for i in range(size)]
    win_energy = sum(w * w for w in window)
    half = size // 2
    avg_power = [0.0] * (half + 1)

    for s0 in starts:
        frame = [mono[s0 + i] * window[i] for i in range(size)]
        spec = _fft_radix2(frame)
        norm = 1.0 / (size * win_energy)
        for k in range(half + 1):
            c = spec[k]
            p = (c.real * c.real + c.imag * c.imag) * norm
            if 0 < k < half:
                p *= 2.0
            avg_power[k] += p

    inv_frames = 1.0 / len(starts)
    for k in range(half + 1):
        avg_power[k] *= inv_frames

    band_energy: dict[str, float] = {name: 0.0 for name, _, _ in BAND_EDGES_HZ}
    freq_step = rate / size
    weighted_freq = 0.0
    total_energy = 0.0
    for k in range(1, half + 1):
        freq = k * freq_step
        p = avg_power[k]
        total_energy += p
        weighted_freq += freq * p
        for name, lo_hz, hi_hz in BAND_EDGES_HZ:
            if lo_hz <= freq < hi_hz:
                band_energy[name] += p
                break

    band_sum = sum(band_energy.values())
    if band_sum <= 1e-18:
        return SpectralReport(
            band_ratios=zero_ratios,
            band_dbfs=zero_db,
            spectral_centroid_hz=0.0,
            dominant_band="none",
        )

    ratios = {name: round(val / band_sum, 4) for name, val in band_energy.items()}
    band_dbfs = {name: round(_linear_to_dbfs(math.sqrt(val)), 2) for name, val in band_energy.items()}
    dominant = max(ratios.items(), key=lambda kv: kv[1])[0]
    centroid = round(weighted_freq / total_energy, 1) if total_energy > 1e-18 else 0.0
    return SpectralReport(
        band_ratios=ratios,
        band_dbfs=band_dbfs,
        spectral_centroid_hz=centroid,
        dominant_band=dominant,
    )


def _compute_stereo(
    left: list[float],
    right: list[float],
    *,
    silence_threshold_dbfs: float = -60.0,
    unbalanced_pan_threshold: float = 0.35,
    unbalanced_db_threshold: float = 6.0,
) -> StereoReport:
    n = len(left)
    if n == 0:
        return StereoReport(
            left_rms_dbfs=DB_FLOOR,
            right_rms_dbfs=DB_FLOOR,
            balance_db=0.0,
            pan_index=0.0,
            correlation=0.0,
            is_unbalanced=False,
            one_channel_dead=False,
        )

    sum_l2 = 0.0
    sum_r2 = 0.0
    sum_lr = 0.0
    for i in range(n):
        lv = left[i]
        rv = right[i]
        sum_l2 += lv * lv
        sum_r2 += rv * rv
        sum_lr += lv * rv

    rms_l = math.sqrt(sum_l2 / n)
    rms_r = math.sqrt(sum_r2 / n)
    l_db = _linear_to_dbfs(rms_l)
    r_db = _linear_to_dbfs(rms_r)
    balance_db = r_db - l_db
    denom = rms_l + rms_r
    pan_index = ((rms_r - rms_l) / denom) if denom > 1e-12 else 0.0
    corr_denom = math.sqrt(sum_l2 * sum_r2)
    correlation = (sum_lr / corr_denom) if corr_denom > 1e-18 else 0.0

    l_active = l_db > silence_threshold_dbfs
    r_active = r_db > silence_threshold_dbfs
    one_dead = l_active != r_active
    any_active = l_active or r_active
    is_unbalanced = any_active and (
        one_dead or abs(pan_index) > unbalanced_pan_threshold or abs(balance_db) > unbalanced_db_threshold
    )

    return StereoReport(
        left_rms_dbfs=round(l_db, 2),
        right_rms_dbfs=round(r_db, 2),
        balance_db=round(balance_db, 2),
        pan_index=round(pan_index, 4),
        correlation=round(correlation, 4),
        is_unbalanced=is_unbalanced,
        one_channel_dead=one_dead,
    )


def analyze_wav(
    wav_path: Path | str,
    *,
    expect_playing: bool | None = None,
    silence_threshold_dbfs: float = -60.0,
    bucket_ms: float = 50.0,
    min_clip_run: int = 3,
    click_min_jump: float = 0.15,
    click_min_spike_ratio: float = 6.0,
) -> AudioHearingReport:
    """Analyze a captured WAV file and produce an Audio Hearing Report."""
    path = Path(wav_path)
    left, right, rate, channels, sampwidth = _read_wav_pcm(path)
    nframes = len(left)
    duration_s = (nframes / rate) if rate > 0 else 0.0

    if nframes > 0:
        sum_sq = sum(0.5 * (left[i] * left[i] + right[i] * right[i]) for i in range(nframes))
        overall_rms = math.sqrt(sum_sq / nframes)
    else:
        overall_rms = 0.0
    overall_rms_dbfs = round(_linear_to_dbfs(overall_rms), 2)

    envelope = _compute_envelope(
        left,
        right,
        rate,
        bucket_ms=bucket_ms,
        active_threshold_dbfs=silence_threshold_dbfs,
    )
    active_fraction = (envelope.active_buckets / envelope.num_buckets) if envelope.num_buckets > 0 else 0.0
    is_silent = overall_rms_dbfs <= silence_threshold_dbfs or active_fraction < 0.01
    unexpected_silence = bool(expect_playing) and is_silent

    silence = SilenceReport(
        rms_dbfs=overall_rms_dbfs,
        active_fraction=round(active_fraction, 4),
        is_silent=is_silent,
        unexpected_silence=unexpected_silence,
        first_active_s=envelope.start_s,
        last_active_s=envelope.end_s,
        threshold_dbfs=silence_threshold_dbfs,
    )
    clipping = _detect_clipping(left, right, channels, min_clip_run=min_clip_run)
    clicks = _detect_clicks(
        left,
        right,
        rate,
        channels,
        min_jump=click_min_jump,
        min_spike_ratio=click_min_spike_ratio,
    )
    spectral = _compute_spectral(left, right, rate)
    stereo = _compute_stereo(left, right, silence_threshold_dbfs=silence_threshold_dbfs)

    issues: list[Issue] = []
    if unexpected_silence:
        issues.append(
            Issue(
                code="unexpected_silence",
                severity="error",
                message=f"Expected live audio while playing, but captured clip is silent ({overall_rms_dbfs:.1f} dBFS).",
            )
        )
    if clipping.is_clipped:
        issues.append(
            Issue(
                code="clipping",
                severity="error",
                message=(
                    f"Hard clipping detected: peak {clipping.peak_dbfs:.2f} dBFS, "
                    f"{clipping.full_scale_samples} full-scale samples "
                    f"(max run {clipping.max_consecutive_full_scale}, {clipping.clipped_runs} runs)."
                ),
            )
        )
    if clicks.has_clicks:
        first_t = clicks.events[0].time_s
        issues.append(
            Issue(
                code="click_discontinuity",
                severity="error",
                message=(
                    f"Detected {clicks.click_count} click/pop discontinuity event(s) "
                    f"(first at {first_t:.3f}s, max jump {clicks.max_jump:.3f}, "
                    f"spike ratio {clicks.max_spike_ratio:.1f}x)."
                ),
            )
        )
    if stereo.one_channel_dead:
        dead_side = "right" if stereo.left_rms_dbfs > stereo.right_rms_dbfs else "left"
        issues.append(
            Issue(
                code="one_channel_dead",
                severity="error",
                message=(
                    f"Broken stereo image: {dead_side} channel is silent "
                    f"(L={stereo.left_rms_dbfs:.1f} dBFS, R={stereo.right_rms_dbfs:.1f} dBFS)."
                ),
            )
        )
    elif stereo.is_unbalanced:
        issues.append(
            Issue(
                code="stereo_unbalanced",
                severity="error",
                message=(
                    f"Severe L/R stereo imbalance: pan={stereo.pan_index:+.2f}, "
                    f"R-L={stereo.balance_db:+.1f} dB (L={stereo.left_rms_dbfs:.1f}, R={stereo.right_rms_dbfs:.1f} dBFS)."
                ),
            )
        )

    passed = not any(i.severity == "error" for i in issues)
    status_word = "PASS" if passed else "FAIL"
    if is_silent:
        sound_desc = f"silent ({overall_rms_dbfs:.1f} dBFS)"
    else:
        sound_desc = (
            f"active ({overall_rms_dbfs:.1f} dBFS RMS, peak {clipping.peak_dbfs:.1f} dBFS, "
            f"{active_fraction * 100:.0f}% active, dominant {spectral.dominant_band} band, "
            f"centroid {spectral.spectral_centroid_hz:.0f} Hz, pan {stereo.pan_index:+.2f})"
        )
    issue_desc = "; ".join(i.message for i in issues) if issues else "no audio defects detected"
    summary = f"[{status_word}] {path.name} ({duration_s:.2f}s @ {rate} Hz, {channels}ch): {sound_desc} — {issue_desc}."

    return AudioHearingReport(
        path=str(path),
        duration_s=round(duration_s, 4),
        sample_rate=rate,
        channels=channels,
        sample_width_bytes=sampwidth,
        total_frames=nframes,
        silence=silence,
        clipping=clipping,
        clicks=clicks,
        spectral=spectral,
        stereo=stereo,
        envelope=envelope,
        issues=issues,
        passed=passed,
        summary=summary,
    )


def compare_wavs(
    before_wav: Path | str,
    after_wav: Path | str,
    *,
    expected_direction: str | None = None,
    expected_delta_db: float | None = None,
    tolerance_db: float = 1.5,
) -> BeforeAfterDiffReport:
    """Compare Before vs After captured clips to verify audible change and direction."""
    before_path = Path(before_wav)
    after_path = Path(after_wav)
    rep_b = analyze_wav(before_path)
    rep_a = analyze_wav(after_path)

    lb, rb, _, _, _ = _read_wav_pcm(before_path)
    la, ra, _, _, _ = _read_wav_pcm(after_path)
    overlap = min(len(lb), len(la))
    if overlap > 0:
        diff_sq = 0.0
        for i in range(overlap):
            dl = la[i] - lb[i]
            dr = ra[i] - rb[i]
            diff_sq += 0.5 * (dl * dl + dr * dr)
        diff_rms = math.sqrt(diff_sq / overlap)
    else:
        diff_rms = 0.0
    diff_rms_dbfs = round(_linear_to_dbfs(diff_rms), 2)

    delta_rms = round(rep_a.silence.rms_dbfs - rep_b.silence.rms_dbfs, 2)
    delta_peak = round(rep_a.clipping.peak_dbfs - rep_b.clipping.peak_dbfs, 2)
    band_deltas = {
        name: round(rep_a.spectral.band_ratios.get(name, 0.0) - rep_b.spectral.band_ratios.get(name, 0.0), 4)
        for name, _, _ in BAND_EDGES_HZ
    }
    delta_centroid = round(rep_a.spectral.spectral_centroid_hz - rep_b.spectral.spectral_centroid_hz, 1)

    max_band_delta = max((abs(v) for v in band_deltas.values()), default=0.0)
    audibly_changed = (
        rep_b.silence.is_silent != rep_a.silence.is_silent
        or abs(delta_rms) >= 0.5
        or diff_rms_dbfs > -45.0
        or max_band_delta >= 0.05
    )

    if not rep_b.silence.is_silent and rep_a.silence.is_silent:
        direction = "muted"
    elif rep_b.silence.is_silent and not rep_a.silence.is_silent:
        direction = "unmuted"
    elif delta_rms >= 0.5:
        direction = "louder"
    elif delta_rms <= -0.5:
        direction = "quieter"
    elif audibly_changed:
        if delta_centroid >= 150.0:
            direction = "brighter"
        elif delta_centroid <= -150.0:
            direction = "darker"
        else:
            direction = "timbre_changed"
    else:
        direction = "unchanged"

    matches = True
    if expected_direction is not None:
        exp = expected_direction.lower()
        if exp == "changed":
            matches = matches and audibly_changed
        elif exp == "brighter":
            matches = matches and (delta_centroid > 50.0 or band_deltas.get("high", 0.0) > 0.03)
        elif exp == "darker":
            matches = matches and (delta_centroid < -50.0 or band_deltas.get("high", 0.0) < -0.03)
        elif exp == "quieter":
            matches = matches and (direction in ("quieter", "muted"))
        else:
            matches = matches and (direction == exp)

    if expected_delta_db is not None:
        matches = matches and (abs(delta_rms - expected_delta_db) <= tolerance_db)

    status_word = "PASS" if matches else "FAIL"
    exp_note = ""
    if expected_direction is not None or expected_delta_db is not None:
        parts = []
        if expected_direction is not None:
            parts.append(f"direction={expected_direction}")
        if expected_delta_db is not None:
            parts.append(f"delta={expected_delta_db:+.1f}±{tolerance_db:.1f} dB")
        exp_note = f" (expected {', '.join(parts)})"

    summary = (
        f"[{status_word}] Before→After ({before_path.name} → {after_path.name}): "
        f"{direction}, RMS {rep_b.silence.rms_dbfs:.1f} → {rep_a.silence.rms_dbfs:.1f} dBFS "
        f"(delta {delta_rms:+.2f} dB), diff RMS {diff_rms_dbfs:.1f} dBFS, "
        f"centroid delta {delta_centroid:+.0f} Hz{exp_note}."
    )

    return BeforeAfterDiffReport(
        before_path=str(before_path),
        after_path=str(after_path),
        before_rms_dbfs=rep_b.silence.rms_dbfs,
        after_rms_dbfs=rep_a.silence.rms_dbfs,
        delta_rms_dbfs=delta_rms,
        before_peak_dbfs=rep_b.clipping.peak_dbfs,
        after_peak_dbfs=rep_a.clipping.peak_dbfs,
        delta_peak_dbfs=delta_peak,
        band_delta_ratios=band_deltas,
        delta_centroid_hz=delta_centroid,
        waveform_diff_rms_dbfs=diff_rms_dbfs,
        audibly_changed=audibly_changed,
        direction=direction,
        expected_direction=expected_direction,
        expected_delta_db=expected_delta_db,
        tolerance_db=tolerance_db,
        matches_expectation=matches,
        passed=matches,
        summary=summary,
    )


def _cli(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pure-stdlib WAV PCM listening oracles for zpkt QA.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_an = sub.add_parser("analyze", help="Analyze a single captured WAV file.")
    p_an.add_argument("wav", help="Path to WAV file.")
    p_an.add_argument("--expect-playing", action="store_true", help="Fail if the captured clip is silent.")
    p_an.add_argument("--json", action="store_true", help="Emit full JSON report instead of plain summary.")

    p_cmp = sub.add_parser("compare", help="Compare Before vs After captured WAV clips.")
    p_cmp.add_argument("before", help="Before WAV path.")
    p_cmp.add_argument("after", help="After WAV path.")
    p_cmp.add_argument(
        "--expected-direction",
        choices=("louder", "quieter", "muted", "unmuted", "changed", "brighter", "darker", "unchanged"),
        default=None,
    )
    p_cmp.add_argument("--expected-delta-db", type=float, default=None)
    p_cmp.add_argument("--tolerance-db", type=float, default=1.5)
    p_cmp.add_argument("--json", action="store_true")

    args = ap.parse_args(list(argv) if argv is not None else None)
    if args.cmd == "analyze":
        rep = analyze_wav(args.wav, expect_playing=args.expect_playing)
        print(rep.to_json() if args.json else rep.summary)
        return 0 if rep.passed else 1
    if args.cmd == "compare":
        diff = compare_wavs(
            args.before,
            args.after,
            expected_direction=args.expected_direction,
            expected_delta_db=args.expected_delta_db,
            tolerance_db=args.tolerance_db,
        )
        print(diff.to_json() if args.json else diff.summary)
        return 0 if diff.passed else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
