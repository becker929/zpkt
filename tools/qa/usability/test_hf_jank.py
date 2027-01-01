"""Pure-stdlib unittest suite for High-Frequency (Time-Oriented) Jank Features.

Zero pytest! Run with:
    python3 -m unittest discover -s tools/qa/usability -p 'test_*.py' -v
"""

from __future__ import annotations

import json
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
if str(USABILITY_DIR) not in sys.path:
    sys.path.insert(0, str(USABILITY_DIR))

import capture_scenarios  # noqa: E402
import filmstrip  # noqa: E402
import hf_telemetry  # noqa: E402
import jank_scenarios  # noqa: E402
import judge_bench  # noqa: E402


def _make_clean_hf_data(state: str = "idle", probe_action: str | None = None) -> dict[str, Any]:
    """Build a synthetic clean high-frequency trace that should yield 0 findings."""
    is_playing = state == "playing"
    return {
        "elapsed_ms": 900.0,
        "frame_pacing": {
            "frame_count": 54,
            "dt_ms": [16.6] * 54,
            "p95_frame_ms": 17.2,
            "max_freeze_ms": 21.4,
            "dropped_frames_over_25ms": 0,
            "stall_bursts_over_100ms": 0,
        },
        "causality": {
            "probe_selector": probe_action,
            "target_exists": True,
            "target_enabled": True,
            "dom_mutations": 3 if probe_action else 0,
            "mutation_timestamps_ms": [12.0] if probe_action else [],
            "fetch_count": 0,
            "fetch_timestamps_ms": [],
            "focus_changed": False,
            "active_tab_before": "chat",
            "active_tab_after": "chat",
            "active_tab_changed": False,
            "open_modals_before": [],
            "open_modals_after": [],
            "modal_changed": False,
            "target_state_changed": bool(probe_action),
            "player_before": {"playing": is_playing, "wanted": is_playing, "pos": 1.0 if is_playing else 0.0},
            "player_after": {"playing": is_playing, "wanted": is_playing, "pos": 1.9 if is_playing else 0.0},
            "player_changed": False,
            "first_effect_ms": 12.0 if probe_action else None,
        },
        "playhead": {
            "selector": "div.head" if is_playing else "",
            "exists": is_playing,
            "visible": is_playing,
            "hidden": False,
            "sample_count": 22,
            "displacement_px": 54.0 if is_playing else 0.0,
            "px_per_sec": 60.0 if is_playing else 0.0,
            "monotonic": True,
            "out_of_bounds": False,
            "head_count": 1 if is_playing else 0,
            "duplicate_playheads": False,
            "ui_playing": is_playing,
            "player_playing": is_playing,
            "player_pos_delta": 0.9 if is_playing else 0.0,
            "positions_x": [48.0 + i * 2.5 for i in range(22)] if is_playing else [],
        },
        "anchors": {
            "user_scrolled": False,
            "cls": 0.0,
            "max_anchor_jump_px": 0.0,
            "worst_anchor": None,
            "per_anchor_max_jump_px": {"header": 0.0, "tabs": 0.0, "footer": 0.0, "list": 0.0},
        },
        "busy_liveness": {
            "stagnant_busy_ms": 0.0,
            "busy_still_active": False,
            "busy_selectors": [],
            "busy_sample_count": 0,
            "busy_progress_events": 0,
        },
    }


def _make_rect_png(
    width: int,
    height: int,
    bg_rgb: tuple[int, int, int],
    patch: tuple[int, int, int, int, tuple[int, int, int]] | None = None,
) -> bytes:
    """Create a valid 8-bit RGB PNG with optional colored rectangle (x0, y0, x1, y1, rgb)."""
    buf = bytearray(bytes(bg_rgb) * (width * height))
    if patch is not None:
        x0, y0, x1, y1, color = patch
        c_bytes = bytes(color)
        for y in range(max(0, y0), min(height, y1)):
            for x in range(max(0, x0), min(width, x1)):
                off = (y * width + x) * 3
                buf[off : off + 3] = c_bytes
    return filmstrip.encode_png_rgb(width, height, bytes(buf))


class TestHFTelemetryEvaluators(unittest.TestCase):
    def test_zero_false_positives_across_all_30_good_scenarios(self) -> None:
        self.assertEqual(len(jank_scenarios.GOOD_SCENARIOS), 30)
        clean_diffs = [
            {"frame_index": i, "timestamp_ms": i * 160, "changed_pixels_pct": 0.0, "delta_from_prev_pct": 0.0}
            for i in range(6)
        ]
        for sc in jank_scenarios.GOOD_SCENARIOS:
            self.assertIsNone(sc.inject_js)
            self.assertIsNone(sc.probe_action)
            hf = _make_clean_hf_data(state=sc.state, probe_action=sc.probe_action)
            findings = hf_telemetry.evaluate_hf_telemetry(
                hf,
                state=sc.state,
                probe_action=sc.probe_action,
                pixel_diffs=clean_diffs,
            )
            self.assertEqual(findings, [], f"False positive on {sc.id} ({sc.state}): {findings}")

    def test_unresponsive_control_detection_and_suppression(self) -> None:
        hf = _make_clean_hf_data(state="idle", probe_action="#tab-whole")
        hf["causality"].update(
            {
                "dom_mutations": 0,
                "fetch_count": 0,
                "active_tab_changed": False,
                "modal_changed": False,
                "player_changed": False,
                "target_state_changed": False,
            }
        )
        zero_diffs = [
            {"frame_index": 0, "timestamp_ms": 0, "changed_pixels_pct": 0.0},
            {"frame_index": 1, "timestamp_ms": 60, "changed_pixels_pct": 0.01},
            {"frame_index": 2, "timestamp_ms": 180, "changed_pixels_pct": 0.02},
        ]
        findings = hf_telemetry.evaluate_hf_telemetry(hf, "idle", "#tab-whole", pixel_diffs=zero_diffs)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].oracle, "unresponsive_control")
        self.assertEqual(findings[0].severity, "critical")
        self.assertEqual(findings[0].selector, "#tab-whole")

        # If pixels actually changed significantly (>= 0.05%), do NOT flag unresponsive
        changed_diffs = [
            {"frame_index": 0, "timestamp_ms": 0, "changed_pixels_pct": 0.0},
            {"frame_index": 1, "timestamp_ms": 60, "changed_pixels_pct": 1.25},
        ]
        self.assertEqual(hf_telemetry.evaluate_hf_telemetry(hf, "idle", "#tab-whole", pixel_diffs=changed_diffs), [])

        # If a DOM mutation occurred, do NOT flag unresponsive
        hf_mut = _make_clean_hf_data(state="idle", probe_action="#tab-whole")
        hf_mut["causality"]["dom_mutations"] = 1
        hf_mut["causality"]["target_state_changed"] = False
        self.assertEqual(hf_telemetry.evaluate_hf_telemetry(hf_mut, "idle", "#tab-whole", pixel_diffs=zero_diffs), [])

        # If the clicked control was disabled, do NOT flag unresponsive
        hf_dis = _make_clean_hf_data(state="idle", probe_action="#send")
        hf_dis["causality"].update({"target_enabled": False, "dom_mutations": 0, "target_state_changed": False})
        self.assertEqual(hf_telemetry.evaluate_hf_telemetry(hf_dis, "idle", "#send", pixel_diffs=zero_diffs), [])

        # Without probe_action, never flag unresponsive_control
        self.assertEqual(hf_telemetry.evaluate_hf_telemetry(hf, "idle", None, pixel_diffs=zero_diffs), [])

    def test_main_thread_stall_detection(self) -> None:
        hf = _make_clean_hf_data("idle")
        hf["frame_pacing"].update(
            {
                "max_freeze_ms": 265.0,
                "stall_bursts_over_100ms": 1,
                "dropped_frames_over_25ms": 2,
            }
        )
        findings = hf_telemetry.evaluate_hf_telemetry(hf, "idle")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].oracle, "main_thread_stall")
        self.assertEqual(findings[0].severity, "critical")

        # Single burst just over 100ms (e.g. 115ms) -> high severity
        hf2 = _make_clean_hf_data("idle")
        hf2["frame_pacing"].update({"max_freeze_ms": 115.0, "stall_bursts_over_100ms": 1})
        findings2 = hf_telemetry.evaluate_hf_telemetry(hf2, "idle")
        self.assertEqual(len(findings2), 1)
        self.assertEqual(findings2[0].severity, "high")

    def test_stuck_playhead_variants(self) -> None:
        # 1. Frozen playhead while playing
        hf_frozen = _make_clean_hf_data("playing")
        hf_frozen["playhead"].update({"displacement_px": 0.0, "px_per_sec": 0.0})
        f1 = hf_telemetry.evaluate_hf_telemetry(hf_frozen, "playing")
        self.assertEqual([f.oracle for f in f1], ["stuck_playhead"])
        self.assertEqual(f1[0].severity, "critical")

        # 2. Hidden playhead while playing
        hf_hidden = _make_clean_hf_data("playing")
        hf_hidden["playhead"].update({"visible": False, "hidden": True, "displacement_px": 0.0})
        f2 = hf_telemetry.evaluate_hf_telemetry(hf_hidden, "playing")
        self.assertEqual([f.oracle for f in f2], ["stuck_playhead"])
        self.assertIn("hidden", f2[0].message.lower())

        # 3. Out of waveform bounds
        hf_oob = _make_clean_hf_data("playing")
        hf_oob["playhead"].update({"out_of_bounds": True, "displacement_px": 20.0})
        f3 = hf_telemetry.evaluate_hf_telemetry(hf_oob, "playing")
        self.assertEqual([f.oracle for f in f3], ["stuck_playhead"])
        self.assertEqual(f3[0].severity, "high")

        # 4. Duplicate playheads
        hf_dup = _make_clean_hf_data("playing")
        hf_dup["playhead"].update({"head_count": 2, "duplicate_playheads": True, "displacement_px": 25.0})
        f4 = hf_telemetry.evaluate_hf_telemetry(hf_dup, "playing")
        self.assertEqual([f.oracle for f in f4], ["stuck_playhead"])
        self.assertIn("duplicate", f4[0].message.lower())

        # 5. Song-tab frozen playhead when UI play button is pressed
        hf_song = _make_clean_hf_data("song_tab")
        hf_song["playhead"].update(
            {
                "selector": "div#tlhead",
                "exists": True,
                "visible": True,
                "hidden": False,
                "ui_playing": True,
                "displacement_px": 0.0,
                "head_count": 1,
                "sample_count": 15,
            }
        )
        f5 = hf_telemetry.evaluate_hf_telemetry(hf_song, "song_tab")
        self.assertEqual([f.oracle for f in f5], ["stuck_playhead"])

    def test_layout_shift_anchor_jump_and_cls(self) -> None:
        # Catches CSS transform anchor jump even when Chromium CLS == 0
        hf = _make_clean_hf_data("multi_take")
        hf["anchors"].update({"max_anchor_jump_px": 140.0, "worst_anchor": "first_take", "cls": 0.0})
        f1 = hf_telemetry.evaluate_hf_telemetry(hf, "multi_take")
        self.assertEqual([f.oracle for f in f1], ["layout_shift_cls"])
        self.assertEqual(f1[0].severity, "critical")
        self.assertEqual(f1[0].selector, "first_take")

        # Suppressed when user scrolled (unless CLS >= 0.1)
        hf_scroll = _make_clean_hf_data("multi_take")
        hf_scroll["anchors"].update({"max_anchor_jump_px": 120.0, "user_scrolled": True, "cls": 0.0})
        self.assertEqual(hf_telemetry.evaluate_hf_telemetry(hf_scroll, "multi_take"), [])

        # Still fires on CLS >= 0.1 even if anchor jump is small
        hf_cls = _make_clean_hf_data("idle")
        hf_cls["anchors"].update({"max_anchor_jump_px": 2.0, "cls": 0.18})
        f2 = hf_telemetry.evaluate_hf_telemetry(hf_cls, "idle")
        self.assertEqual([f.oracle for f in f2], ["layout_shift_cls"])
        self.assertEqual(f2[0].severity, "high")

        # Suppressed when probe_action intentionally switched tabs/modals (and CLS < 0.1)
        hf_nav = _make_clean_hf_data("idle", probe_action="#tab-whole")
        hf_nav["causality"]["active_tab_changed"] = True
        hf_nav["anchors"].update({"max_anchor_jump_px": 45.0, "cls": 0.0})
        self.assertEqual(hf_telemetry.evaluate_hf_telemetry(hf_nav, "idle", probe_action="#tab-whole"), [])

    def test_stuck_loading_detection_and_suppression(self) -> None:
        hf = _make_clean_hf_data("idle")
        hf["busy_liveness"].update(
            {
                "stagnant_busy_ms": 820.0,
                "busy_still_active": True,
                "busy_selectors": ["div.ans.thinks"],
                "busy_sample_count": 20,
                "busy_progress_events": 0,
            }
        )
        f1 = hf_telemetry.evaluate_hf_telemetry(hf, "idle")
        self.assertEqual([f.oracle for f in f1], ["stuck_loading"])
        self.assertEqual(f1[0].severity, "critical")
        self.assertEqual(f1[0].selector, "div.ans.thinks")

        # Brief momentary spinner that finishes (< 200ms) -> 0 findings
        hf_brief = _make_clean_hf_data("idle")
        hf_brief["busy_liveness"].update(
            {
                "stagnant_busy_ms": 110.0,
                "busy_still_active": False,
                "busy_selectors": [],
                "busy_sample_count": 3,
                "busy_progress_events": 1,
            }
        )
        self.assertEqual(hf_telemetry.evaluate_hf_telemetry(hf_brief, "idle"), [])

    def test_js_probes_have_no_ground_truth_leak_tokens(self) -> None:
        for tok in ("ground_truth", "injected_fault", "benchmark_bug"):
            self.assertNotIn(tok, hf_telemetry.START_HF_RECORDER_JS.lower())
            self.assertNotIn(tok, hf_telemetry.STOP_HF_RECORDER_JS.lower())
        self.assertIn("__zpktHfRecorder", hf_telemetry.START_HF_RECORDER_JS)
        self.assertIn("__zpktHfRecorder", hf_telemetry.STOP_HF_RECORDER_JS)


class TestFilmstripAndPixelDiff(unittest.TestCase):
    def test_pixel_diff_accuracy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 40x50 = 2000 pixels
            p0 = root / "f0.png"
            p1 = root / "f1.png"
            p2 = root / "f2.png"
            # Identical frame 1, 25% changed (20x25 = 500 px) frame 2
            p0.write_bytes(_make_rect_png(40, 50, (240, 238, 230)))
            p1.write_bytes(_make_rect_png(40, 50, (240, 238, 230)))
            p2.write_bytes(_make_rect_png(40, 50, (240, 238, 230), patch=(0, 0, 20, 25, (20, 20, 20))))

            diffs = filmstrip.compute_pixel_diffs([p0, p1, p2], [0, 60, 180], use_ffmpeg=False)
            self.assertEqual(len(diffs), 3)
            self.assertEqual(diffs[0]["changed_pixels_pct"], 0.0)
            self.assertEqual(diffs[1]["changed_pixels_pct"], 0.0)
            self.assertAlmostEqual(diffs[2]["changed_pixels_pct"], 25.0, places=2)
            self.assertAlmostEqual(diffs[2]["delta_from_prev_pct"], 25.0, places=2)
            self.assertEqual(diffs[2]["timestamp_ms"], 180)

    def test_stitch_contact_sheet_ffmpeg_and_python_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            colors = [
                (230, 230, 230),
                (200, 100, 100),
                (100, 200, 100),
                (100, 100, 200),
                (220, 200, 80),
                (60, 60, 60),
            ]
            paths: list[Path] = []
            for idx, col in enumerate(colors):
                p = root / f"frame_{idx}.png"
                p.write_bytes(_make_rect_png(64, 128, col))
                paths.append(p)

            # 1. Pure-Python fallback
            py_out = root / "sheet_py.png"
            py_info = filmstrip.stitch_contact_sheet(
                paths,
                py_out,
                timestamps_ms=[0, 60, 180, 380, 620, 880],
                tile_size=(32, 64),
                use_ffmpeg=False,
            )
            self.assertTrue(py_info["stitched"])
            self.assertEqual(py_info["method"], "pure_python")
            self.assertTrue(py_out.is_file())
            self.assertEqual((py_info["width"], py_info["height"]), (96, 128))
            dec = filmstrip.decode_png_rgb(py_out.read_bytes())
            self.assertIsNotNone(dec)
            assert dec is not None
            self.assertEqual((dec[0], dec[1]), (96, 128))

            # 2. Real ffmpeg stitching (when ffmpeg is installed)
            if shutil.which("ffmpeg"):
                ff_out = root / "sheet_ff.png"
                ff_info = filmstrip.stitch_contact_sheet(
                    paths,
                    ff_out,
                    timestamps_ms=[0, 60, 180, 380, 620, 880],
                    tile_size=(100, 200),
                    use_ffmpeg=True,
                )
                self.assertTrue(ff_info["stitched"])
                self.assertEqual(ff_info["method"], "ffmpeg")
                self.assertTrue(ff_out.is_file())
                raw = ff_out.read_bytes()
                self.assertEqual(raw[:8], filmstrip.PNG_SIGNATURE)
                w, h = struct.unpack(">II", raw[16:24])
                # 3x2 grid of 100x200 tiles with padding=2, margin=2 -> ~308x406
                self.assertGreaterEqual(w, 300)
                self.assertLessEqual(w, 320)
                self.assertGreaterEqual(h, 400)
                self.assertLessEqual(h, 420)

    def test_capture_filmstrip_with_fake_cdp(self) -> None:
        class _PngCDP:
            def __init__(self) -> None:
                self.idx = 0

            def screenshot_png(self) -> bytes:
                self.idx += 1
                shade = min(255, self.idx * 35)
                return _make_rect_png(32, 64, (shade, shade, shade))

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            cdp = _PngCDP()
            action_called = False

            def _act() -> str:
                nonlocal action_called
                action_called = True
                return "done"

            res = filmstrip.capture_filmstrip(
                cdp,
                out_dir,
                offsets_ms=(0, 1, 2, 3, 4, 5),
                tile_size=(32, 64),
                action_fn=_act,
            )
            self.assertTrue(action_called)
            self.assertEqual(res["frame_count"], 6)
            self.assertTrue((out_dir / "filmstrip.png").is_file())
            self.assertEqual(len(res["pixel_diffs"]), 6)
            self.assertEqual(res["pixel_diffs"][0]["changed_pixels_pct"], 0.0)
            self.assertGreater(res["max_changed_pixels_pct"], 50.0)


class _FakeHFCDP:
    """Fake CDP client returning realistic HF telemetry and valid PNG bytes."""

    def __init__(self, hf_payload: dict[str, Any]) -> None:
        self.exceptions: list[dict[str, Any]] = []
        self.console_errors: list[dict[str, Any]] = []
        self.hf_payload = hf_payload
        self.frame_num = 0

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return {}

    def navigate(self, url: str) -> None:
        return None

    def evaluate(self, expression: str, await_promise: bool = True) -> Any:
        if 'document.getElementById("app")' in expression:
            return True
        if "__zpktHfRecorder.stop" in expression:
            return self.hf_payload
        if "__zpktHfRecorder" in expression and "markPostInject" in expression:
            return True
        if "__zpktHfRecorder" in expression and "markProbeStart" in expression:
            return {"exists": True, "enabled": True}
        if "__zpktHfRecorder" in expression:
            return {"started": True, "t0": 0.0}
        if "__zpktUxPerf.snapshot" in expression:
            return {"longtasks": [], "layout_shifts": [], "cls": 0.0, "click_to_paint_ms": 14.0, "raf_jank_frames": 0}
        if "__zpktUxPerf.measureClickToPaint" in expression:
            return 14.0
        if "interactiveSel" in expression:
            return {
                "viewport": {"width": 430.0, "height": 932.0, "scrollWidth": 430.0, "scrollHeight": 932.0},
                "theme": "light",
                "interactive": [],
                "overflow_elements": [],
                "text_elements": [],
                "canvases": [],
                "spinners": [],
                "body_works": False,
                "open_modals": [],
                "header": {"song": "qa", "about": "128 BPM", "active_tab": "chat"},
                "playhead": None,
                "player": None,
            }
        return {"installed": True}

    def screenshot_png(self) -> bytes:
        self.frame_num += 1
        return _make_rect_png(48, 96, (240, 238, 230))

    def get_metrics(self) -> dict[str, float]:
        return {"JSHeapUsedSize": 8_000_000.0, "Nodes": 180.0}


class TestIntegrationCaptureAndJudgeHF(unittest.TestCase):
    def test_capture_single_scenario_high_freq_writes_telemetry_and_filmstrip(self) -> None:
        sc = jank_scenarios.get_scenario("jank_unresponsive_tab_whole")
        hf_payload = _make_clean_hf_data(state=sc.state, probe_action=sc.probe_action)
        hf_payload["causality"].update(
            {
                "dom_mutations": 0,
                "fetch_count": 0,
                "active_tab_changed": False,
                "modal_changed": False,
                "player_changed": False,
                "target_state_changed": False,
            }
        )
        cdp = _FakeHFCDP(hf_payload)
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            rec = capture_scenarios.capture_single_scenario(cdp, sc, out_dir, settle_ms=1, high_freq=True)
            pdir = out_dir / sc.id
            for fname in (
                "before.png",
                "after.png",
                "filmstrip.png",
                "hf_telemetry.json",
                "metrics.json",
                "dom_audit.json",
                "ground_truth.json",
            ):
                self.assertTrue((pdir / fname).is_file(), f"Missing {fname}")

            dom_audit = json.loads((pdir / "dom_audit.json").read_text(encoding="utf-8"))
            hf_json = json.loads((pdir / "hf_telemetry.json").read_text(encoding="utf-8"))

            # Must detect unresponsive_control and expose hf_findings in oracle_audit
            hf_findings = dom_audit["oracle_audit"]["hf_findings"]
            self.assertEqual(len(hf_findings), 1)
            self.assertEqual(hf_findings[0]["oracle"], "unresponsive_control")
            self.assertTrue(rec["oracle_jank_detected"])
            self.assertEqual(rec["hf_finding_count"], 1)

            # Strictly zero ground-truth leakage
            for blob in (json.dumps(dom_audit), json.dumps(hf_json)):
                self.assertNotIn("expected_description", blob)
                self.assertNotIn(sc.expected_description, blob)
                self.assertNotIn('"label"', blob)

    def test_capture_single_scenario_no_high_freq_backwards_compatible(self) -> None:
        sc = jank_scenarios.get_scenario("good_idle_default")
        cdp = _FakeHFCDP(_make_clean_hf_data(state=sc.state))
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            rec = capture_scenarios.capture_single_scenario(cdp, sc, out_dir, settle_ms=1, high_freq=False)
            pdir = out_dir / sc.id
            self.assertTrue((pdir / "before.png").is_file())
            self.assertTrue((pdir / "after.png").is_file())
            self.assertFalse((pdir / "filmstrip.png").is_file())
            self.assertFalse((pdir / "hf_telemetry.json").is_file())
            self.assertFalse(rec["high_freq"])

    def test_judge_bench_high_freq_prompt_assembly_and_zero_leakage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "jank_stall_260ms_idle"
            pdir.mkdir(parents=True)
            png_bytes = _make_rect_png(32, 64, (240, 238, 230))
            (pdir / "before.png").write_bytes(png_bytes)
            (pdir / "after.png").write_bytes(png_bytes)
            (pdir / "filmstrip.png").write_bytes(_make_rect_png(96, 128, (220, 220, 220)))
            (pdir / "metrics.json").write_text(json.dumps({"state": "idle", "perf": {"cls": 0.0}}), encoding="utf-8")
            (pdir / "dom_audit.json").write_text(
                json.dumps({"state": "idle", "snapshot": {"viewport": {"width": 430, "height": 932}}}),
                encoding="utf-8",
            )
            hf_data = _make_clean_hf_data("idle")
            hf_data["frame_pacing"].update({"max_freeze_ms": 268.5, "stall_bursts_over_100ms": 1})
            hf_findings = [f.to_dict() for f in hf_telemetry.evaluate_hf_telemetry(hf_data, "idle")]
            (pdir / "hf_telemetry.json").write_text(
                json.dumps(
                    {
                        "scenario_id": "jank_stall_260ms_idle",
                        "state": "idle",
                        "hf_data": hf_data,
                        "pixel_diffs": [
                            {"frame_index": 0, "timestamp_ms": 0, "changed_pixels_pct": 0.0},
                            {"frame_index": 1, "timestamp_ms": 60, "changed_pixels_pct": 0.0},
                        ],
                        "filmstrip": {"timestamps_ms": [0, 60, 180, 380, 620, 880]},
                        "hf_findings": hf_findings,
                    }
                ),
                encoding="utf-8",
            )
            sentinel = "TOP_SECRET_GT_SENTINEL_HF_42"
            (pdir / "ground_truth.json").write_text(
                json.dumps({"id": "jank_stall_260ms_idle", "label": "jank", "expected_description": sentinel}),
                encoding="utf-8",
            )

            # 1. --high-freq without --hybrid: sends 1 filmstrip image + summary, NO hf_findings
            msgs_hf = judge_bench.build_judge_messages(pdir, include_oracle_findings=False, high_freq=True)
            serialized_hf = json.dumps(msgs_hf)
            user_text_hf = msgs_hf[1]["content"][0]["text"]
            self.assertNotIn(sentinel, serialized_hf)
            self.assertNotIn("ground_truth", serialized_hf)
            self.assertIn("high_frequency_temporal_summary", user_text_hf)
            self.assertIn("268.5", user_text_hf)
            self.assertNotIn('"hf_findings"', user_text_hf)
            img_parts = [p for p in msgs_hf[1]["content"] if p.get("type") == "image_url"]
            self.assertEqual(len(img_parts), 1, "Should send single compact filmstrip.png image")

            # 2. --high-freq + --hybrid: includes hf_findings
            msgs_hybrid = judge_bench.build_judge_messages(pdir, include_oracle_findings=True, high_freq=True)
            serialized_hybrid = json.dumps(msgs_hybrid)
            user_text_hybrid = msgs_hybrid[1]["content"][0]["text"]
            self.assertIn('"hf_findings"', user_text_hybrid)
            self.assertIn("main_thread_stall", user_text_hybrid)
            self.assertNotIn(sentinel, serialized_hybrid)

            # 3. Fallback to before.png + after.png if filmstrip.png is missing
            (pdir / "filmstrip.png").unlink()
            msgs_fallback = judge_bench.build_judge_messages(pdir, include_oracle_findings=False, high_freq=True)
            img_parts_fb = [p for p in msgs_fallback[1]["content"] if p.get("type") == "image_url"]
            self.assertEqual(len(img_parts_fb), 2)


if __name__ == "__main__":
    unittest.main()
