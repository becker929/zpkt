#!/usr/bin/env python3
"""Pure-stdlib unittest suite for webkit_hounds.py and touch_hounds.py.

Runs with plain `python3 -m unittest` even when Playwright is NOT installed.
"""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

USABILITY_DIR = Path(__file__).resolve().parent
AUDIO_DIR = USABILITY_DIR.parent / "audio"
for _p in (str(USABILITY_DIR), str(AUDIO_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from listen_oracles import analyze_wav  # noqa: E402
from touch_hounds import (  # noqa: E402
    TOUCH_PACK_NAMES,
    TouchFinding,
    TouchPackResult,
    build_interpolated_trajectory,
    build_touch_report,
    evaluate_paginated_and_modal_scroll,
    evaluate_timeline_pan_zoom,
    evaluate_waveform_scrub,
    write_touch_report,
)
from webkit_hounds import (  # noqa: E402
    WEBKIT_PACK_NAMES,
    HoundFinding,
    WebKitStepRecord,
    build_webkit_report,
    evaluate_keyboard_shrink,
    evaluate_safe_area_and_dialog,
    evaluate_webkit_audio_unlock,
    write_webkit_report,
)


def _write_stereo_wav(
    path: Path,
    *,
    duration_s: float = 0.5,
    rate: int = 44100,
    freq_hz: float = 440.0,
    amplitude: float = 0.35,
) -> Path:
    """Synthesize a clean stereo 16-bit PCM WAV using stdlib only."""
    nframes = max(1, int(duration_s * rate))
    fade = min(400, nframes // 6)
    buf = bytearray()
    for i in range(nframes):
        env = 1.0
        if fade > 0:
            if i < fade:
                env = i / fade
            elif i >= nframes - fade:
                env = (nframes - 1 - i) / fade
        val = amplitude * env * math.sin(2.0 * math.pi * freq_hz * i / rate) if amplitude > 0 else 0.0
        sample = max(-32768, min(32767, round(val * 32767)))
        buf.extend(struct.pack("<hh", sample, sample))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(buf))
    return path


class TestKeyboardShrinkEvaluator(unittest.TestCase):
    def _clean_probe(self) -> dict:
        return {
            "target": "chat_input",
            "input_selector": "#in",
            "submit_selector": "#to .to.first",
            "shrunk": {
                "viewport_w": 393,
                "viewport_h": 490,
                "horizontal_overflow_px": 0.0,
                "window_scroll_y": 0.0,
                "short_class_stuck": True,
                "tabs_visible": False,
                "input": {
                    "found": True,
                    "visible": True,
                    "left": 12.0,
                    "top": 360.0,
                    "right": 381.0,
                    "bottom": 412.0,
                    "width": 369.0,
                    "height": 52.0,
                    "occluded": False,
                    "hit_selector": "textarea#in",
                },
                "submit": {
                    "found": True,
                    "visible": True,
                    "left": 12.0,
                    "top": 420.0,
                    "right": 120.0,
                    "bottom": 464.0,
                    "width": 108.0,
                    "height": 44.0,
                    "occluded": False,
                    "hit_selector": "button.to.first",
                },
            },
            "restored": {
                "viewport_w": 393,
                "viewport_h": 852,
                "horizontal_overflow_px": 0.0,
                "window_scroll_y": 0.0,
                "short_class_stuck": False,
                "tabs_visible": True,
            },
        }

    def test_clean_pass(self) -> None:
        res = evaluate_keyboard_shrink(self._clean_probe())
        self.assertTrue(res.passed)
        self.assertEqual(res.findings, [])

    def test_clipped_input_bottom_and_top(self) -> None:
        probe = self._clean_probe()
        probe["shrunk"]["input"]["bottom"] = 515.0
        res = evaluate_keyboard_shrink(probe)
        self.assertFalse(res.passed)
        self.assertIn("ios_keyboard_input_clipped", [f.category for f in res.findings])

        probe2 = self._clean_probe()
        probe2["shrunk"]["input"]["top"] = -18.0
        res2 = evaluate_keyboard_shrink(probe2)
        self.assertFalse(res2.passed)
        self.assertIn("ios_keyboard_input_clipped", [f.category for f in res2.findings])

    def test_obscured_submit_button(self) -> None:
        probe = self._clean_probe()
        probe["shrunk"]["submit"]["occluded"] = True
        probe["shrunk"]["submit"]["hit_selector"] = "div.overlay"
        res = evaluate_keyboard_shrink(probe)
        self.assertFalse(res.passed)
        self.assertIn("ios_keyboard_submit_occluded", [f.category for f in res.findings])

    def test_stuck_short_mode_and_hidden_tabs_on_restore(self) -> None:
        probe = self._clean_probe()
        probe["restored"]["tabs_visible"] = False
        probe["restored"]["short_class_stuck"] = True
        probe["restored"]["window_scroll_y"] = 48.0
        res = evaluate_keyboard_shrink(probe)
        self.assertFalse(res.passed)
        cats = {f.category for f in res.findings}
        self.assertIn("ios_keyboard_tabs_stuck_hidden", cats)
        self.assertIn("ios_keyboard_short_mode_stuck", cats)
        self.assertIn("ios_keyboard_stuck_scroll", cats)

    def test_horizontal_overflow_while_shrunk(self) -> None:
        probe = self._clean_probe()
        probe["shrunk"]["horizontal_overflow_px"] = 24.0
        res = evaluate_keyboard_shrink(probe)
        self.assertFalse(res.passed)
        self.assertIn("ios_keyboard_horizontal_overflow", [f.category for f in res.findings])


class TestWebKitAudioUnlockEvaluator(unittest.TestCase):
    def test_unlocked_audible_and_clean_stop_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            active_wav = _write_stereo_wav(Path(td) / "active.wav", duration_s=0.6, amplitude=0.35)
            stop_wav = _write_stereo_wav(Path(td) / "stop.wav", duration_s=0.4, amplitude=0.0)
            active_rep = analyze_wav(active_wav, expect_playing=True).to_dict()
            stop_rep = analyze_wav(stop_wav, expect_playing=False).to_dict()

            unlock = {
                "tap_installed": True,
                "ctx_state": "running",
                "sample_rate": 44100,
                "clock_delta_s": 1.18,
                "player_playing": True,
            }
            res = evaluate_webkit_audio_unlock(
                unlock,
                active_rep,
                stop_rep,
                active_wav=str(active_wav),
                stop_wav=str(stop_wav),
            )
            self.assertTrue(res.passed, f"Unexpected findings: {res.findings}")
            self.assertGreater(res.active_dsp["rms_dbfs"], -40.0)
            self.assertTrue(res.stop_dsp["is_silent"])

    def test_suspended_context_and_silent_wav_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            silent_wav = _write_stereo_wav(Path(td) / "silent.wav", duration_s=0.4, amplitude=0.0)
            active_rep = analyze_wav(silent_wav, expect_playing=True).to_dict()
            stop_rep = analyze_wav(silent_wav, expect_playing=False).to_dict()

            unlock = {
                "tap_installed": True,
                "ctx_state": "suspended",
                "sample_rate": 44100,
                "clock_delta_s": 0.0,
                "player_playing": False,
            }
            res = evaluate_webkit_audio_unlock(unlock, active_rep, stop_rep)
            self.assertFalse(res.passed)
            cats = {f.category for f in res.findings}
            self.assertIn("audio_context_not_running", cats)
            self.assertIn("webkit_silent_playback", cats)

    def test_frozen_clock_and_non_silent_stop_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tone_wav = _write_stereo_wav(Path(td) / "tone.wav", duration_s=0.4, amplitude=0.3)
            active_rep = analyze_wav(tone_wav, expect_playing=True).to_dict()
            stop_rep = analyze_wav(tone_wav, expect_playing=False).to_dict()

            unlock = {
                "tap_installed": True,
                "ctx_state": "running",
                "sample_rate": 44100,
                "clock_delta_s": 0.0,
                "player_playing": True,
            }
            res = evaluate_webkit_audio_unlock(unlock, active_rep, stop_rep)
            self.assertFalse(res.passed)
            cats = {f.category for f in res.findings}
            self.assertIn("audio_clock_frozen", cats)
            self.assertIn("webkit_stop_not_silent", cats)


class TestSafeAreaAndDialogEvaluator(unittest.TestCase):
    def test_clean_pass(self) -> None:
        probe = {
            "viewport_w": 393,
            "viewport_h": 852,
            "app_height": 852.0,
            "doc_overflow_y": 0.0,
            "dialogs": [
                {
                    "selector": "dialog#options",
                    "opened": True,
                    "rect": {
                        "left": 0.0,
                        "top": 220.0,
                        "right": 393.0,
                        "bottom": 852.0,
                        "width": 393.0,
                        "height": 632.0,
                    },
                    "escape_closed": True,
                    "backdrop_closed": True,
                }
            ],
        }
        res = evaluate_safe_area_and_dialog(probe)
        self.assertTrue(res.passed)

    def test_dvh_mismatch_and_dialog_close_failures(self) -> None:
        probe = {
            "viewport_w": 393,
            "viewport_h": 852,
            "app_height": 920.0,
            "doc_overflow_y": 40.0,
            "dialogs": [
                {
                    "selector": "dialog#versions",
                    "opened": True,
                    "rect": {
                        "left": -10.0,
                        "top": 200.0,
                        "right": 410.0,
                        "bottom": 852.0,
                        "width": 420.0,
                        "height": 652.0,
                    },
                    "escape_closed": False,
                    "backdrop_closed": False,
                }
            ],
        }
        res = evaluate_safe_area_and_dialog(probe)
        self.assertFalse(res.passed)
        cats = {f.category for f in res.findings}
        self.assertIn("webkit_dvh_mismatch", cats)
        self.assertIn("webkit_dialog_clipped", cats)
        self.assertIn("webkit_dialog_escape_failed", cats)
        self.assertIn("webkit_dialog_backdrop_failed", cats)


class TestTouchEvaluators(unittest.TestCase):
    def test_trajectory_interpolation(self) -> None:
        pts = build_interpolated_trajectory(40.0, 200.0, 300.0, 200.0, steps=15, y_wobble_px=10.0)
        self.assertEqual(len(pts), 15)
        self.assertAlmostEqual(pts[-1][0], 300.0, places=1)
        self.assertAlmostEqual(pts[-1][1], 200.0, places=1)
        self.assertTrue(any(abs(y - 200.0) > 1.0 for _, y in pts[:-1]))

    def test_waveform_scrub_clean_and_scroll_bleed(self) -> None:
        clean = {
            "wave_found": True,
            "touch_action": "none",
            "thread_scroll_before": 120.0,
            "thread_scroll_after": 120.0,
            "card_live": True,
            "head_x_before": 40.0,
            "head_x_after": 210.0,
            "player_pos_before": 1.0,
            "player_pos_after": 5.5,
            "js_errors": [],
            "console_errors": [],
        }
        self.assertTrue(evaluate_waveform_scrub(clean).passed)

        leaky = dict(clean, touch_action="auto", thread_scroll_after=195.0, head_x_after=40.5, player_pos_after=1.0)
        res = evaluate_waveform_scrub(leaky)
        self.assertFalse(res.passed)
        cats = {f.category for f in res.findings}
        self.assertIn("wave_missing_touch_action", cats)
        self.assertIn("scrub_scroll_bleed", cats)
        self.assertIn("scrub_playhead_unresponsive", cats)

    def test_timeline_pan_zoom_clean_and_defects(self) -> None:
        clean = {
            "track_count": 5,
            "tlrows_height": 420.0,
            "clip_count": 8,
            "zoom_controls_present": True,
            "zoom_changed_view": True,
            "bars_before": "Bars 1 to 16",
            "bars_after_zoom": "Bars 1 to 4",
            "frame_pacing": {"frame_count": 40, "p95_frame_ms": 18.2, "max_frame_ms": 28.0, "dropped_over_34ms": 0},
            "clip_dialog_opened": True,
            "clip_dialog_text": "Kick Bars 1 to 4",
            "js_errors": [],
        }
        self.assertTrue(evaluate_timeline_pan_zoom(clean).passed)

        broken = dict(
            clean,
            track_count=0,
            tlrows_height=0.0,
            zoom_changed_view=False,
            frame_pacing={"frame_count": 20, "p95_frame_ms": 62.0, "max_frame_ms": 220.0, "dropped_over_34ms": 5},
            clip_dialog_opened=False,
        )
        res = evaluate_timeline_pan_zoom(broken)
        self.assertFalse(res.passed)
        cats = {f.category for f in res.findings}
        self.assertIn("timeline_blank_render", cats)
        self.assertIn("timeline_zoom_unresponsive", cats)
        self.assertIn("timeline_touch_jank", cats)
        self.assertIn("timeline_clip_tap_failed", cats)

    def test_paginated_and_modal_scroll_clean_and_bleed(self) -> None:
        clean = {
            "thread": {
                "scrollable": True,
                "scroll_delta_px": -180.0,
                "earlier_button_found": True,
                "turns_before_earlier": 20,
                "turns_after_earlier": 32,
            },
            "dialogs": [
                {
                    "selector": "dialog#options",
                    "opened": True,
                    "scrollable": True,
                    "dialog_scroll_delta_px": 140.0,
                    "horizontal_overflow_px": 0.0,
                    "bg_thread_delta_px": 0.0,
                    "bg_window_delta_px": 0.0,
                }
            ],
            "js_errors": [],
        }
        self.assertTrue(evaluate_paginated_and_modal_scroll(clean).passed)

        bleed = {
            "thread": {
                "scrollable": True,
                "scroll_delta_px": 0.0,
                "earlier_button_found": True,
                "turns_before_earlier": 20,
                "turns_after_earlier": 20,
            },
            "dialogs": [
                {
                    "selector": "dialog#versions",
                    "opened": True,
                    "scrollable": True,
                    "dialog_scroll_delta_px": 0.0,
                    "horizontal_overflow_px": 18.0,
                    "bg_thread_delta_px": 95.0,
                    "bg_window_delta_px": 0.0,
                }
            ],
            "js_errors": [],
        }
        res = evaluate_paginated_and_modal_scroll(bleed)
        self.assertFalse(res.passed)
        cats = {f.category for f in res.findings}
        self.assertIn("thread_scroll_stuck", cats)
        self.assertIn("pagination_load_failed", cats)
        self.assertIn("modal_scroll_bleed", cats)
        self.assertIn("modal_scroll_stuck", cats)
        self.assertIn("modal_horizontal_overflow", cats)


class TestReportsAndCLI(unittest.TestCase):
    def test_webkit_report_writer_deduplicates(self) -> None:
        dup = HoundFinding("ios_keyboard_shrink", "chat_input", "ios_keyboard_input_clipped", "high", "#in", "clipped")
        report = build_webkit_report(
            base_url="http://127.0.0.1:18988/daw/chat",
            browser="webkit",
            packs_run=list(WEBKIT_PACK_NAMES),
            steps=[WebKitStepRecord("ios_keyboard_shrink", "chat_input", False, "shot.png", 1)],
            findings=[dup, dup],
            duration_s=1.23,
            audio={"active_wav": "a.wav", "stop_wav": "s.wav", "active_dsp": {"rms_dbfs": -14.2}},
        )
        self.assertEqual(report.total_findings, 1)
        with tempfile.TemporaryDirectory() as td:
            jpath, mpath = write_webkit_report(report, Path(td))
            data = json.loads(jpath.read_text(encoding="utf-8"))
            self.assertEqual(data["total_findings"], 1)
            md = mpath.read_text(encoding="utf-8")
            self.assertIn("WebKit & iOS Mobile Hound Report (FAIL)", md)
            self.assertIn("ios_keyboard_input_clipped", md)

    def test_touch_report_writer_deduplicates(self) -> None:
        dup = TouchFinding("waveform_scrub_touch", "scrub", "scrub_scroll_bleed", "high", "#thread", "drifted")
        res = TouchPackResult("waveform_scrub_touch", False, [dup, dup], screenshot="touch.png")
        report = build_touch_report(
            base_url="http://127.0.0.1:18988/daw/chat",
            browser="webkit",
            packs_run=list(TOUCH_PACK_NAMES),
            results=[res],
            duration_s=0.85,
        )
        self.assertEqual(report.total_findings, 1)
        with tempfile.TemporaryDirectory() as td:
            jpath, mpath = write_touch_report(report, Path(td))
            data = json.loads(jpath.read_text(encoding="utf-8"))
            self.assertEqual(data["total_findings"], 1)
            md = mpath.read_text(encoding="utf-8")
            self.assertIn("Real Touch-Gesture Hound Report (FAIL)", md)
            self.assertIn("scrub_scroll_bleed", md)

    def test_cli_help_without_playwright(self) -> None:
        for script in ("webkit_hounds.py", "touch_hounds.py"):
            proc = subprocess.run(
                [sys.executable, str(USABILITY_DIR / script), "--help"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"{script} --help failed: {proc.stderr}")
            self.assertIn("--base-url", proc.stdout)
            self.assertIn("--browser", proc.stdout)


if __name__ == "__main__":
    unittest.main()
