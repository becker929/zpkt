#!/usr/bin/env python3
"""Pure-stdlib unittest suite for tools/qa/audio (capture + listen_oracles).

Zero pytest, zero numpy/scipy. Generates synthetic WAV fixtures in a temporary
directory and verifies every oracle catches its target defect with zero false
positives.
"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

_AUDIO_DIR = Path(__file__).resolve().parent
if str(_AUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(_AUDIO_DIR))

import capture  # noqa: E402
import listen_oracles  # noqa: E402

SAMPLE_RATE = 44100


def _write_stereo_wav(path: Path, left: list[float], right: list[float], rate: int = SAMPLE_RATE) -> Path:
    """Write normalized [-1.0, 1.0] stereo float lists as 16-bit signed PCM WAV."""
    n = min(len(left), len(right))
    buf = bytearray(n * 4)
    for i in range(n):
        lv = max(-32768, min(32767, round(left[i] * 32767.0)))
        rv = max(-32768, min(32767, round(right[i] * 32767.0)))
        struct.pack_into("<hh", buf, i * 4, lv, rv)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(buf)
    return path


def _sine_samples(freq_hz: float, duration_s: float, amp: float = 0.25, rate: int = SAMPLE_RATE) -> list[float]:
    n = round(duration_s * rate)
    omega = 2.0 * math.pi * freq_hz / rate
    return [amp * math.sin(omega * i) for i in range(n)]


class FakeCDPClient:
    """In-memory duck-typed CDP client for testing WebAudioTap without Chromium."""

    def __init__(self, wav_bytes: bytes) -> None:
        self.wav_bytes = wav_bytes
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.evaluated: list[str] = []
        self.recording = False
        self.cleared = False

    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
        del timeout
        payload = dict(params or {})
        self.sent.append((method, payload))
        if method == "Page.addScriptToEvaluateOnNewDocument":
            return {"identifier": "tap-script-1"}
        return {}

    def evaluate(self, expression: str, await_promise: bool = True, timeout: float = 15.0) -> Any:
        del await_promise, timeout
        self.evaluated.append(expression)
        if ".clear()" in expression:
            self.cleared = True
            return True
        if ".start()" in expression:
            self.recording = True
            return True
        if ".stop()" in expression:
            self.recording = False
            return True
        if ".status()" in expression:
            return {
                "installed": True,
                "recording": self.recording,
                "sampleRate": SAMPLE_RATE,
                "channels": 2,
                "bufferedFrames": SAMPLE_RATE,
                "bufferedSeconds": 1.0,
                "droppedFrames": 0,
                "contextsTapped": 1,
            }
        if "drainWavBase64" in expression:
            return base64.b64encode(self.wav_bytes).decode("ascii")
        return None


class ListenOraclesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_clean_sine_passes_with_zero_false_positives(self) -> None:
        sig = _sine_samples(440.0, 1.0, amp=0.25)
        wav = _write_stereo_wav(self.tmp / "clean_sine.wav", sig, sig)

        rep = listen_oracles.analyze_wav(wav, expect_playing=True)
        self.assertTrue(rep.passed, msg=rep.summary)
        self.assertEqual(rep.issues, [])
        self.assertFalse(rep.silence.is_silent)
        self.assertFalse(rep.silence.unexpected_silence)
        self.assertGreater(rep.silence.active_fraction, 0.95)
        self.assertAlmostEqual(rep.silence.rms_dbfs, -15.05, delta=0.35)
        self.assertFalse(rep.clipping.is_clipped)
        self.assertEqual(rep.clipping.full_scale_samples, 0)
        self.assertFalse(rep.clicks.has_clicks)
        self.assertEqual(rep.clicks.click_count, 0)
        self.assertFalse(rep.stereo.is_unbalanced)
        self.assertFalse(rep.stereo.one_channel_dead)
        self.assertAlmostEqual(rep.stereo.pan_index, 0.0, delta=0.01)
        self.assertGreater(rep.stereo.correlation, 0.99)
        self.assertEqual(rep.spectral.dominant_band, "mid")
        self.assertGreater(rep.spectral.band_ratios["mid"], 0.9)
        self.assertAlmostEqual(rep.spectral.spectral_centroid_hz, 440.0, delta=35.0)
        self.assertEqual(rep.envelope.num_buckets, 20)
        # Round-trip JSON serialization must work cleanly.
        parsed = json.loads(rep.to_json())
        self.assertTrue(parsed["passed"])

    def test_clean_sub_and_high_sines_have_correct_bands_and_no_false_clicks(self) -> None:
        sub = _sine_samples(55.0, 0.8, amp=0.3)
        sub_wav = _write_stereo_wav(self.tmp / "sub.wav", sub, sub)
        rep_sub = listen_oracles.analyze_wav(sub_wav, expect_playing=True)
        self.assertTrue(rep_sub.passed, msg=rep_sub.summary)
        self.assertEqual(rep_sub.spectral.dominant_band, "sub")
        self.assertGreater(rep_sub.spectral.band_ratios["sub"], 0.7)
        self.assertFalse(rep_sub.clicks.has_clicks)

        hi = _sine_samples(6000.0, 0.8, amp=0.3)
        hi_wav = _write_stereo_wav(self.tmp / "high.wav", hi, hi)
        rep_hi = listen_oracles.analyze_wav(hi_wav, expect_playing=True)
        self.assertTrue(rep_hi.passed, msg=rep_hi.summary)
        self.assertEqual(rep_hi.spectral.dominant_band, "high")
        self.assertGreater(rep_hi.spectral.band_ratios["high"], 0.9)
        self.assertFalse(rep_hi.clicks.has_clicks)

    def test_silent_wav_flagged_only_when_playing_expected(self) -> None:
        zeros = [0.0] * SAMPLE_RATE
        wav = _write_stereo_wav(self.tmp / "silent.wav", zeros, zeros)

        rep_playing = listen_oracles.analyze_wav(wav, expect_playing=True)
        self.assertFalse(rep_playing.passed)
        self.assertTrue(rep_playing.silence.is_silent)
        self.assertTrue(rep_playing.silence.unexpected_silence)
        self.assertEqual(rep_playing.silence.active_fraction, 0.0)
        self.assertEqual([i.code for i in rep_playing.issues], ["unexpected_silence"])
        self.assertFalse(rep_playing.clipping.is_clipped)
        self.assertFalse(rep_playing.clicks.has_clicks)
        self.assertFalse(rep_playing.stereo.is_unbalanced)

        rep_stopped = listen_oracles.analyze_wav(wav, expect_playing=False)
        self.assertTrue(rep_stopped.passed, msg=rep_stopped.summary)
        self.assertTrue(rep_stopped.silence.is_silent)
        self.assertFalse(rep_stopped.silence.unexpected_silence)

    def test_hard_clipped_wav_detected(self) -> None:
        raw = _sine_samples(440.0, 0.8, amp=2.5)
        clipped = [max(-1.0, min(1.0, s)) for s in raw]
        wav = _write_stereo_wav(self.tmp / "clipped.wav", clipped, clipped)

        rep = listen_oracles.analyze_wav(wav, expect_playing=True)
        self.assertFalse(rep.passed)
        self.assertTrue(rep.clipping.is_clipped)
        self.assertGreaterEqual(rep.clipping.max_consecutive_full_scale, 3)
        self.assertGreater(rep.clipping.clipped_runs, 0)
        self.assertGreaterEqual(rep.clipping.peak_sample_16, 32766)
        self.assertIn("clipping", [i.code for i in rep.issues])
        self.assertFalse(rep.silence.is_silent)
        self.assertFalse(rep.stereo.is_unbalanced)

    def test_injected_click_discontinuity_detected_without_other_false_positives(self) -> None:
        sig = _sine_samples(440.0, 1.0, amp=0.18)
        click_idx = SAMPLE_RATE // 2  # 0.500 s
        # Inject an 0.8-amplitude discontinuity (single-sample click spike).
        sig_click = list(sig)
        sig_click[click_idx] = min(0.99, sig_click[click_idx] + 0.8)
        wav = _write_stereo_wav(self.tmp / "click.wav", sig_click, sig_click)

        rep = listen_oracles.analyze_wav(wav, expect_playing=True)
        self.assertFalse(rep.passed)
        self.assertTrue(rep.clicks.has_clicks)
        self.assertGreaterEqual(rep.clicks.click_count, 1)
        self.assertAlmostEqual(rep.clicks.events[0].time_s, 0.5, delta=0.005)
        self.assertGreaterEqual(rep.clicks.max_jump, 0.75)
        self.assertEqual([i.code for i in rep.issues], ["click_discontinuity"])
        self.assertFalse(rep.clipping.is_clipped)
        self.assertFalse(rep.silence.is_silent)
        self.assertFalse(rep.stereo.is_unbalanced)

    def test_hard_left_panned_wav_detected(self) -> None:
        left = _sine_samples(440.0, 0.8, amp=0.3)
        right = [0.0] * len(left)
        wav = _write_stereo_wav(self.tmp / "hard_left.wav", left, right)

        rep = listen_oracles.analyze_wav(wav, expect_playing=True)
        self.assertFalse(rep.passed)
        self.assertTrue(rep.stereo.is_unbalanced)
        self.assertTrue(rep.stereo.one_channel_dead)
        self.assertLess(rep.stereo.pan_index, -0.95)
        self.assertEqual([i.code for i in rep.issues], ["one_channel_dead"])
        self.assertFalse(rep.clipping.is_clipped)
        self.assertFalse(rep.clicks.has_clicks)

    def test_envelope_tracks_start_and_clean_stop(self) -> None:
        n_lead = int(0.3 * SAMPLE_RATE)
        n_mid = int(0.4 * SAMPLE_RATE)
        n_tail = int(0.3 * SAMPLE_RATE)
        tone = _sine_samples(440.0, 0.4, amp=0.25)[:n_mid]
        # Short 4ms fade in/out so boundaries do not inject synthetic clicks.
        fade = int(0.004 * SAMPLE_RATE)
        for i in range(fade):
            w = i / fade
            tone[i] *= w
            tone[-(i + 1)] *= w
        sig = [0.0] * n_lead + tone + [0.0] * n_tail
        wav = _write_stereo_wav(self.tmp / "envelope.wav", sig, sig)

        rep = listen_oracles.analyze_wav(wav, expect_playing=True)
        self.assertTrue(rep.passed, msg=rep.summary)
        self.assertIsNotNone(rep.envelope.start_s)
        self.assertIsNotNone(rep.envelope.end_s)
        assert rep.envelope.start_s is not None
        assert rep.envelope.end_s is not None
        self.assertAlmostEqual(rep.envelope.start_s, 0.3, delta=0.06)
        self.assertAlmostEqual(rep.envelope.end_s, 0.7, delta=0.06)
        self.assertTrue(rep.envelope.stops_cleanly)
        self.assertAlmostEqual(rep.silence.active_fraction, 0.4, delta=0.08)

    def test_before_after_minus_6db_diff_and_other_directions(self) -> None:
        before_sig = _sine_samples(440.0, 0.8, amp=0.5)
        after_sig = _sine_samples(440.0, 0.8, amp=0.25)  # -6.02 dB
        silent_sig = [0.0] * len(before_sig)
        bright_sig = _sine_samples(5000.0, 0.8, amp=0.5)

        before_wav = _write_stereo_wav(self.tmp / "before.wav", before_sig, before_sig)
        after_wav = _write_stereo_wav(self.tmp / "after_m6.wav", after_sig, after_sig)
        silent_wav = _write_stereo_wav(self.tmp / "after_mute.wav", silent_sig, silent_sig)
        bright_wav = _write_stereo_wav(self.tmp / "after_bright.wav", bright_sig, bright_sig)

        diff = listen_oracles.compare_wavs(
            before_wav,
            after_wav,
            expected_direction="quieter",
            expected_delta_db=-6.0,
            tolerance_db=0.5,
        )
        self.assertTrue(diff.passed, msg=diff.summary)
        self.assertTrue(diff.audibly_changed)
        self.assertEqual(diff.direction, "quieter")
        self.assertAlmostEqual(diff.delta_rms_dbfs, -6.02, delta=0.25)

        # Identical pair must be detected as unchanged and fail if quieter was expected.
        same = listen_oracles.compare_wavs(before_wav, before_wav, expected_direction="quieter")
        self.assertFalse(same.audibly_changed)
        self.assertEqual(same.direction, "unchanged")
        self.assertFalse(same.passed)

        # Mute pair must be detected as muted.
        muted = listen_oracles.compare_wavs(before_wav, silent_wav, expected_direction="muted")
        self.assertTrue(muted.passed, msg=muted.summary)
        self.assertEqual(muted.direction, "muted")

        # Spectral shift with equal loudness must still register as audibly brighter.
        brighter = listen_oracles.compare_wavs(before_wav, bright_wav, expected_direction="brighter")
        self.assertTrue(brighter.passed, msg=brighter.summary)
        self.assertTrue(brighter.audibly_changed)
        self.assertGreater(brighter.delta_centroid_hz, 3000.0)

    def test_cli_analyze_and_compare_json(self) -> None:
        s1 = _sine_samples(440.0, 0.5, amp=0.4)
        s2 = _sine_samples(440.0, 0.5, amp=0.2)
        w1 = _write_stereo_wav(self.tmp / "c1.wav", s1, s1)
        w2 = _write_stereo_wav(self.tmp / "c2.wav", s2, s2)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = listen_oracles._cli(["analyze", str(w1), "--expect-playing", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["passed"])

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = listen_oracles._cli(
                [
                    "compare",
                    str(w1),
                    str(w2),
                    "--expected-direction",
                    "quieter",
                    "--expected-delta-db",
                    "-6.0",
                    "--json",
                ]
            )
        self.assertEqual(rc2, 0)
        diff_data = json.loads(buf2.getvalue())
        self.assertTrue(diff_data["passed"])


class AudioCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_webaudio_tap_js_is_strictly_observational(self) -> None:
        # Respect contrib/docs/sound.md: tap must never synthesize or filter sound.
        forbidden = (
            "createOscillator",
            "createBiquadFilter",
            "createWaveShaper",
            "createDynamicsCompressor",
            "createConvolver",
            "createDelay",
        )
        for token in forbidden:
            self.assertNotIn(token, capture.WEBAUDIO_TAP_JS)
        self.assertIn("window.__qaAudioTap", capture.WEBAUDIO_TAP_JS)
        self.assertIn("AudioNode.prototype.connect", capture.WEBAUDIO_TAP_JS)

    def test_pulse_virtual_sink_lifecycle_and_chromium_env(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[:2] == ["pulseaudio", "--check"]:
                return subprocess.CompletedProcess(cmd, 1, "", "")
            if cmd[:3] == ["pactl", "list", "short"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:2] == ["pactl", "load-module"]:
                return subprocess.CompletedProcess(cmd, 0, "42\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(capture.subprocess, "run", side_effect=fake_run):
            sink = capture.PulseVirtualSink("qa_sink", runtime_dir=self.tmp / "run", env={})
            monitor = sink.start()
            self.assertEqual(monitor, "qa_sink.monitor")
            self.assertEqual(sink.module_id, "42")
            c_env = sink.chromium_env({"DISPLAY": ":99"})
            self.assertEqual(c_env["PULSE_SINK"], "qa_sink")
            self.assertEqual(c_env["DISPLAY"], ":99")
            sink.stop()
            self.assertIsNone(sink.module_id)

        self.assertTrue(any(c[:2] == ["pulseaudio", "--start"] for c in calls))
        self.assertTrue(any("module-null-sink" in c and "sink_name=qa_sink" in c for c in calls))
        self.assertTrue(any(c[:3] == ["pactl", "unload-module", "42"] for c in calls))

    def test_pulse_audio_recorder_command_and_capture(self) -> None:
        out_wav = self.tmp / "pulse_clip.wav"
        sig = _sine_samples(440.0, 0.25, amp=0.25)
        rec = capture.PulseAudioRecorder("qa_sink", rate=SAMPLE_RATE, channels=2)
        cmd = rec.build_command(1.5, out_wav)
        self.assertEqual(cmd[:7], ["ffmpeg", "-y", "-loglevel", "error", "-f", "pulse", "-i"])
        self.assertEqual(cmd[7], "qa_sink.monitor")
        self.assertIn("pcm_s16le", cmd)

        def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            _write_stereo_wav(Path(argv[-1]), sig, sig)
            return subprocess.CompletedProcess(argv, 0, "", "")

        with mock.patch.object(capture.subprocess, "run", side_effect=fake_run):
            res = rec.record_window(0.25, out_wav)
        self.assertEqual(res.backend, "pulseaudio")
        self.assertEqual(res.channels, 2)
        self.assertEqual(res.sample_rate, SAMPLE_RATE)
        self.assertAlmostEqual(res.duration_s, 0.25, delta=0.01)

    def test_rolling_audio_recorder_snapshot_stitches_segments(self) -> None:
        ring_dir = self.tmp / "ring"
        s1 = _sine_samples(440.0, 0.2, amp=0.25)
        s2 = _sine_samples(440.0, 0.2, amp=0.25)
        p1 = _write_stereo_wav(ring_dir / "audio_ring_00.wav", s1, s1)
        p2 = _write_stereo_wav(ring_dir / "audio_ring_01.wav", s2, s2)
        # Ensure deterministic mtime order (p1 older than p2).
        os.utime(p1, (1000.0, 1000.0))
        os.utime(p2, (1002.0, 1002.0))

        rolling = capture.RollingAudioRecorder(ring_dir, sink_name="qa_sink")
        snap_wav = self.tmp / "snapshot.wav"
        res = rolling.snapshot(snap_wav)
        self.assertTrue(snap_wav.is_file())
        self.assertAlmostEqual(res.duration_s, 0.4, delta=0.01)
        rep = listen_oracles.analyze_wav(snap_wav, expect_playing=True)
        self.assertFalse(rep.silence.is_silent)

    def test_webaudio_tap_fallback_writes_analyzable_wav(self) -> None:
        sig = _sine_samples(440.0, 0.5, amp=0.25)
        src_wav = _write_stereo_wav(self.tmp / "tap_src.wav", sig, sig)
        fake_cdp = FakeCDPClient(src_wav.read_bytes())

        tap = capture.WebAudioTap(fake_cdp)
        script_id = tap.install()
        self.assertEqual(script_id, "tap-script-1")
        self.assertEqual(fake_cdp.sent[0][0], "Page.addScriptToEvaluateOnNewDocument")

        out_wav = self.tmp / "tap_out.wav"
        res = tap.record_window(0.5, out_wav, sleep_fn=lambda _s: None)
        self.assertEqual(res.backend, "webaudio_tap")
        self.assertTrue(out_wav.is_file())
        rep = listen_oracles.analyze_wav(out_wav, expect_playing=True)
        self.assertTrue(rep.passed, msg=rep.summary)

    def test_transcode_audio_to_mp3_and_flac_when_ffmpeg_present(self) -> None:
        if shutil.which("ffmpeg") is None:
            self.skipTest("ffmpeg not installed on host")
        sig = _sine_samples(440.0, 0.3, amp=0.25)
        src_wav = _write_stereo_wav(self.tmp / "src.wav", sig, sig)
        mp3 = capture.transcode_audio(src_wav, self.tmp / "src.mp3")
        flac = capture.transcode_audio(src_wav, self.tmp / "src.flac")
        self.assertTrue(mp3.is_file() and mp3.stat().st_size > 100)
        self.assertTrue(flac.is_file() and flac.stat().st_size > 100)

    def test_auto_record_window_falls_back_to_webaudio_tap(self) -> None:
        sig = _sine_samples(440.0, 0.25, amp=0.25)
        src_wav = _write_stereo_wav(self.tmp / "fb_src.wav", sig, sig)
        fake_cdp = FakeCDPClient(src_wav.read_bytes())
        out_wav = self.tmp / "fb_out.wav"

        with (
            mock.patch.object(capture, "is_pulseaudio_available", return_value=False),
            mock.patch.object(capture.time, "sleep", return_value=None),
        ):
            res = capture.record_window(0.25, out_wav, backend="auto", cdp=fake_cdp)
        self.assertEqual(res.backend, "webaudio_tap")
        self.assertTrue(out_wav.is_file())


if __name__ == "__main__":
    unittest.main()
