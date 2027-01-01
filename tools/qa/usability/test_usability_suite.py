"""Pure-stdlib unittest suite for the Element-Size + 120-Scenario Jank Detection Benchmark.

Zero pytest! Run with:
    python3 -m unittest discover -s tools/qa/usability -p 'test_*.py' -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
if str(USABILITY_DIR) not in sys.path:
    sys.path.insert(0, str(USABILITY_DIR))

import capture_scenarios  # noqa: E402
import jank_scenarios  # noqa: E402
import judge_bench  # noqa: E402
import ux_oracles  # noqa: E402


def _make_clean_snapshot(width: float = 430.0, height: float = 932.0) -> dict[str, Any]:
    """Build a synthetic clean mobile /daw/chat DOM snapshot passing all oracles."""
    return {
        "viewport": {
            "width": width,
            "height": height,
            "scrollWidth": width,
            "scrollHeight": height,
            "devicePixelRatio": 2,
        },
        "theme": "light",
        "interactive": [
            {
                "selector": "a#home",
                "tag": "a",
                "id": "home",
                "role": "",
                "text": "Homepage",
                "disabled": False,
                "rect": {"x": 0.0, "y": 4.0, "width": 44.0, "height": 44.0, "right": 44.0, "bottom": 48.0},
                "parent_key": "div.mid:1",
                "z_index": "auto",
                "position": "static",
                "clipped_x": False,
            },
            {
                "selector": "button#new-btn",
                "tag": "button",
                "id": "new-btn",
                "role": "",
                "text": "+ New",
                "disabled": False,
                "rect": {"x": 220.0, "y": 4.0, "width": 64.0, "height": 44.0, "right": 284.0, "bottom": 48.0},
                "parent_key": "div.mid:1",
                "z_index": "auto",
                "position": "static",
                "clipped_x": False,
            },
            {
                "selector": "button#ref-btn",
                "tag": "button",
                "id": "ref-btn",
                "role": "",
                "text": "Ref",
                "disabled": False,
                "rect": {"x": 290.0, "y": 4.0, "width": 48.0, "height": 44.0, "right": 338.0, "bottom": 48.0},
                "parent_key": "div.mid:1",
                "z_index": "auto",
                "position": "static",
                "clipped_x": False,
            },
            {
                "selector": "button#shelf",
                "tag": "button",
                "id": "shelf",
                "role": "",
                "text": "Versions",
                "disabled": False,
                "rect": {"x": 344.0, "y": 4.0, "width": 74.0, "height": 44.0, "right": 418.0, "bottom": 48.0},
                "parent_key": "div.mid:1",
                "z_index": "auto",
                "position": "static",
                "clipped_x": False,
            },
            {
                "selector": "button#send",
                "tag": "button",
                "id": "send",
                "role": "",
                "text": "Send",
                "disabled": False,
                "rect": {"x": 366.0, "y": 868.0, "width": 52.0, "height": 52.0, "right": 418.0, "bottom": 920.0},
                "parent_key": "div#box:2",
                "z_index": "auto",
                "position": "static",
                "clipped_x": False,
            },
        ],
        "overflow_elements": [],
        "text_elements": [
            {
                "selector": "button#new-btn",
                "text": "+ New",
                "rect": {"x": 220.0, "y": 4.0, "width": 64.0, "height": 44.0, "right": 284.0, "bottom": 48.0},
                "color": "rgb(17, 17, 17)",
                "background_color": "rgb(255, 255, 255)",
                "font_size_px": 13.0,
                "font_weight": 600,
                "opacity": 1.0,
                "truncated": False,
                "scroll_width": 58.0,
                "client_width": 64.0,
            },
            {
                "selector": "div.what",
                "text": "Tighter kick transient on bars 1-4",
                "rect": {"x": 22.0, "y": 400.0, "width": 360.0, "height": 22.0, "right": 382.0, "bottom": 422.0},
                "color": "rgb(17, 17, 17)",
                "background_color": "rgb(255, 255, 255)",
                "font_size_px": 16.0,
                "font_weight": 400,
                "opacity": 1.0,
                "truncated": False,
                "scroll_width": 260.0,
                "client_width": 360.0,
            },
        ],
        "canvases": [
            {
                "selector": "canvas",
                "rect": {"x": 86.0, "y": 430.0, "width": 310.0, "height": 68.0, "right": 396.0, "bottom": 498.0},
                "pixel_width": 320,
                "pixel_height": 68,
                "non_empty_samples": 120,
                "unique_colors": 2,
            }
        ],
        "spinners": [],
        "body_works": False,
        "open_modals": [],
        "header": {"song": "qa_song", "about": "128 BPM · 8 bars", "active_tab": "chat"},
        "playhead": None,
        "player": {"playing": False, "wanted": False, "pos": 0.0},
    }


class TestJankScenarios(unittest.TestCase):
    def test_exact_counts_and_uniqueness(self) -> None:
        scenarios = jank_scenarios.SCENARIOS
        self.assertEqual(len(scenarios), 120)

        jank_list = [s for s in scenarios if s.label == "jank"]
        good_list = [s for s in scenarios if s.label == "good"]
        self.assertEqual(len(jank_list), 90)
        self.assertEqual(len(good_list), 30)

        ids = [s.id for s in scenarios]
        self.assertEqual(len(set(ids)), 120, "All 120 scenario IDs must be unique")

    def test_all_categories_and_states_represented(self) -> None:
        jank_cats = {s.category for s in jank_scenarios.JANK_SCENARIOS}
        self.assertEqual(jank_cats, set(jank_scenarios.JANK_CATEGORIES))
        self.assertGreaterEqual(len(jank_cats), 12)

        for cat in jank_scenarios.JANK_CATEGORIES:
            cat_count = sum(1 for s in jank_scenarios.JANK_SCENARIOS if s.category == cat)
            self.assertGreaterEqual(cat_count, 5, f"Category {cat} should have at least 5 scenarios")

        good_states = {s.state for s in jank_scenarios.GOOD_SCENARIOS}
        jank_states = {s.state for s in jank_scenarios.JANK_SCENARIOS}
        self.assertEqual(good_states, set(jank_scenarios.UI_STATES))
        self.assertEqual(jank_states, set(jank_scenarios.UI_STATES))

    def test_scenario_field_invariants_and_anti_leakage(self) -> None:
        forbidden_tokens = ("jank", "ground_truth", "injected_fault", "benchmark_bug")
        for s in jank_scenarios.SCENARIOS:
            self.assertIn(s.label, ("jank", "good"))
            self.assertIn(s.state, jank_scenarios.UI_STATES)
            self.assertIn(s.severity, jank_scenarios.VALID_SEVERITIES)
            self.assertTrue(s.expected_description.strip(), f"Empty description on {s.id}")

            if s.label == "good":
                self.assertEqual(s.category, "clean")
                self.assertEqual(s.severity, "none")
                self.assertIsNone(s.inject_js)
            else:
                self.assertIn(s.category, jank_scenarios.JANK_CATEGORIES)
                self.assertNotEqual(s.severity, "none")
                self.assertIsInstance(s.inject_js, str)
                assert s.inject_js is not None
                self.assertTrue(s.inject_js.strip().startswith("(() =>"))
                lowered = s.inject_js.lower()
                for tok in forbidden_tokens:
                    self.assertNotIn(tok, lowered, f"Scenario {s.id} leaks '{tok}' inside inject_js")

    def test_filter_scenarios(self) -> None:
        self.assertEqual(len(jank_scenarios.filter_scenarios(only="jank")), 90)
        self.assertEqual(len(jank_scenarios.filter_scenarios(only="good")), 30)
        tiny = jank_scenarios.filter_scenarios(categories=["tiny_tap_target"])
        self.assertGreaterEqual(len(tiny), 6)
        self.assertTrue(all(s.category == "tiny_tap_target" for s in tiny))
        self.assertEqual(len(jank_scenarios.filter_scenarios(limit=5)), 5)


class TestUxOracles(unittest.TestCase):
    def test_clean_snapshot_passes_with_perfect_score(self) -> None:
        snap = _make_clean_snapshot()
        metrics = {"longtasks": [{"duration": 42.0}], "cls": 0.02, "click_to_paint_ms": 31.0}
        result = ux_oracles.evaluate_dom_audit(snap, metrics)
        self.assertTrue(result.passed)
        self.assertFalse(result.jank_detected)
        self.assertEqual(result.score, 100.0)
        self.assertEqual(result.findings, [])

    def test_tap_target_size_oracle(self) -> None:
        snap = _make_clean_snapshot()
        snap["interactive"].append(
            {
                "selector": "button#tiny",
                "tag": "button",
                "id": "tiny",
                "role": "",
                "text": "x",
                "disabled": False,
                "rect": {"x": 10.0, "y": 10.0, "width": 24.0, "height": 22.0, "right": 34.0, "bottom": 32.0},
                "parent_key": "div#other:9",
            }
        )
        snap["interactive"].append(
            {
                "selector": "button#borderline",
                "tag": "button",
                "id": "borderline",
                "role": "",
                "text": "ok",
                "disabled": False,
                "rect": {"x": 60.0, "y": 10.0, "width": 40.0, "height": 44.0, "right": 100.0, "bottom": 54.0},
                "parent_key": "div#other:9",
            }
        )
        findings = ux_oracles.evaluate_tap_targets(snap)
        self.assertEqual(len(findings), 2)
        by_sel = {f.selector: f for f in findings}
        self.assertEqual(by_sel["button#tiny"].severity, "critical")
        self.assertEqual(by_sel["button#borderline"].severity, "medium")

        # Desktop viewport skips mobile tap-target check
        desktop_snap = _make_clean_snapshot(width=1280.0, height=800.0)
        desktop_snap["interactive"].append(snap["interactive"][-1])
        self.assertEqual(ux_oracles.evaluate_tap_targets(desktop_snap), [])

    def test_horizontal_overflow_oracle(self) -> None:
        snap = _make_clean_snapshot()
        snap["viewport"]["scrollWidth"] = 510.0
        snap["overflow_elements"] = [
            {
                "selector": "article.take",
                "rect": {"x": 12.0, "y": 100.0, "width": 480.0, "height": 200.0, "right": 492.0, "bottom": 300.0},
                "scroll_width": 480.0,
                "client_width": 406.0,
                "overflows_right": True,
                "overflows_left": False,
                "clips_child_x": True,
            }
        ]
        findings = ux_oracles.evaluate_horizontal_overflow(snap)
        self.assertEqual(len(findings), 2)
        self.assertEqual(findings[0].oracle, "horizontal_overflow")
        self.assertEqual(findings[0].severity, "critical")

    def test_element_overlap_oracle(self) -> None:
        snap = _make_clean_snapshot()
        # Shift #ref-btn left so it overlaps #new-btn (which ends at right=284.0)
        snap["interactive"][2]["rect"] = {
            "x": 260.0,
            "y": 4.0,
            "width": 48.0,
            "height": 44.0,
            "right": 308.0,
            "bottom": 48.0,
        }
        findings = ux_oracles.evaluate_element_overlaps(snap)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].oracle, "element_overlap")
        self.assertEqual(findings[0].severity, "critical")
        self.assertAlmostEqual(findings[0].details["overlap_width"], 24.0)

        # Adjacent touching buttons (x == prev right) must NOT flag overlap
        snap["interactive"][2]["rect"]["x"] = 284.0
        snap["interactive"][2]["rect"]["right"] = 332.0
        self.assertEqual(ux_oracles.evaluate_element_overlaps(snap), [])

    def test_contrast_and_text_readability_oracle(self) -> None:
        black = ux_oracles.parse_rgba("rgb(0, 0, 0)")
        white = ux_oracles.parse_rgba("#ffffff")
        assert black is not None and white is not None
        self.assertAlmostEqual(ux_oracles.contrast_ratio(black, white), 21.0, places=2)
        self.assertAlmostEqual(ux_oracles.contrast_ratio(white, white), 1.0, places=2)

        snap = _make_clean_snapshot()
        snap["text_elements"] = [
            {
                "selector": "span.zero-contrast",
                "text": "Unreadable",
                "color": "rgb(250, 250, 248)",
                "background_color": "rgb(255, 255, 255)",
                "font_size_px": 14.0,
                "font_weight": 400,
                "opacity": 1.0,
                "truncated": False,
                "scroll_width": 80.0,
                "client_width": 100.0,
            },
            {
                "selector": "span.invisible",
                "text": "Ghost",
                "color": "rgb(17, 17, 17)",
                "background_color": "rgb(255, 255, 255)",
                "font_size_px": 14.0,
                "font_weight": 400,
                "opacity": 0.02,
                "truncated": False,
                "scroll_width": 40.0,
                "client_width": 100.0,
            },
            {
                "selector": "button.key",
                "text": "Before",
                "color": "rgb(17, 17, 17)",
                "background_color": "rgb(255, 255, 255)",
                "font_size_px": 16.0,
                "font_weight": 700,
                "opacity": 1.0,
                "truncated": True,
                "scroll_width": 86.0,
                "client_width": 24.0,
            },
        ]
        findings = ux_oracles.evaluate_text_readability(snap)
        oracles_hit = {f.oracle for f in findings}
        self.assertEqual(oracles_hit, {"broken_contrast", "invisible_text", "text_truncation"})

    def test_performance_jank_oracle(self) -> None:
        metrics = {
            "longtasks": [{"startTime": 12.0, "duration": 265.0}],
            "cls": 0.31,
            "layout_shifts": [{"startTime": 50.0, "value": 0.31}],
            "click_to_paint_ms": 280.0,
        }
        findings = ux_oracles.evaluate_performance_jank(metrics)
        self.assertEqual(len(findings), 3)
        self.assertEqual(
            {f.oracle for f in findings},
            {"main_thread_jank", "layout_shift_cls", "click_to_paint_latency"},
        )
        self.assertTrue(all(f.severity == "critical" for f in findings))

        audit = ux_oracles.evaluate_dom_audit(_make_clean_snapshot(), metrics)
        self.assertTrue(audit.jank_detected)
        self.assertFalse(audit.passed)
        self.assertEqual(audit.score, 25.0)


class TestJudgeBench(unittest.TestCase):
    def _gt_120(self) -> dict[str, dict[str, Any]]:
        return {s.id: s.ground_truth() for s in jank_scenarios.SCENARIOS}

    def test_perfect_classifier_metrics(self) -> None:
        gts = self._gt_120()
        preds = [
            judge_bench.JudgePrediction(
                scenario_id=s.id,
                model="test/model",
                verdict=s.label,
                category=s.category,
                severity=s.severity,
                description=s.expected_description,
                latency_ms=400.0,
                cost_usd=0.002,
                prompt_tokens=1000,
                completion_tokens=60,
            )
            for s in jank_scenarios.SCENARIOS
        ]
        m = judge_bench.compute_model_metrics(preds, gts)
        self.assertEqual(m["evaluated"], 120)
        self.assertEqual(m["tp"], 90)
        self.assertEqual(m["tn"], 30)
        self.assertEqual(m["fp"], 0)
        self.assertEqual(m["fn"], 0)
        self.assertEqual(m["precision"], 1.0)
        self.assertEqual(m["recall"], 1.0)
        self.assertEqual(m["f1"], 1.0)
        self.assertEqual(m["false_positive_rate"], 0.0)
        self.assertEqual(m["category_accuracy"], 1.0)
        self.assertEqual(m["jank_category_accuracy"], 1.0)
        self.assertAlmostEqual(m["total_cost_usd"], 0.24, places=4)

    def test_mixed_confusion_matrix_math(self) -> None:
        # 90 jank (72 TP, 18 FN) + 30 good (6 FP, 24 TN)
        gts = self._gt_120()
        preds: list[judge_bench.JudgePrediction] = []
        jank_seen = 0
        good_seen = 0
        for s in jank_scenarios.SCENARIOS:
            if s.label == "jank":
                jank_seen += 1
                detected = jank_seen <= 72
                cat = s.category if jank_seen <= 54 else "wrong_cat"
                preds.append(
                    judge_bench.JudgePrediction(
                        scenario_id=s.id,
                        model="test/mixed",
                        verdict="jank" if detected else "good",
                        category=cat if detected else "clean",
                        severity="high" if detected else "none",
                        description="desc",
                        latency_ms=100.0 + jank_seen,
                        cost_usd=0.001,
                        prompt_tokens=500,
                        completion_tokens=40,
                    )
                )
            else:
                good_seen += 1
                is_fp = good_seen <= 6
                preds.append(
                    judge_bench.JudgePrediction(
                        scenario_id=s.id,
                        model="test/mixed",
                        verdict="jank" if is_fp else "good",
                        category="tiny_tap_target" if is_fp else "clean",
                        severity="low" if is_fp else "none",
                        description="desc",
                        latency_ms=200.0,
                        cost_usd=0.001,
                        prompt_tokens=500,
                        completion_tokens=40,
                    )
                )

        m = judge_bench.compute_model_metrics(preds, gts)
        self.assertEqual((m["tp"], m["fp"], m["tn"], m["fn"]), (72, 6, 24, 18))
        expected_prec = 72 / 78
        expected_rec = 72 / 90
        expected_f1 = 2 * expected_prec * expected_rec / (expected_prec + expected_rec)
        expected_fpr = 6 / 30
        self.assertAlmostEqual(m["precision"], expected_prec, places=4)
        self.assertAlmostEqual(m["recall"], expected_rec, places=4)
        self.assertAlmostEqual(m["f1"], expected_f1, places=4)
        self.assertAlmostEqual(m["false_positive_rate"], expected_fpr, places=4)
        self.assertAlmostEqual(m["jank_category_accuracy"], 54 / 72, places=4)
        # All-scenario category accuracy: 54 jank exact + 24 clean exact = 78 / 120
        self.assertAlmostEqual(m["category_accuracy"], 78 / 120, places=4)

    def test_parse_judge_response_variants(self) -> None:
        raw = '{"verdict": "jank", "category": "tiny_tap_target", "severity": "critical", "description": "Button is 22px."}'
        parsed, err = judge_bench.parse_judge_response(raw)
        self.assertFalse(err)
        self.assertEqual(parsed["verdict"], "jank")
        self.assertEqual(parsed["category"], "tiny_tap_target")

        fenced = 'Sure, here is my evaluation:\n```json\n{"verdict": "good", "category": "clean", "severity": "none", "description": "Clean."}\n```'
        parsed2, err2 = judge_bench.parse_judge_response(fenced)
        self.assertFalse(err2)
        self.assertEqual(parsed2["verdict"], "good")

        bad, err3 = judge_bench.parse_judge_response("not json at all")
        self.assertTrue(err3)
        self.assertEqual(bad["verdict"], "error")

    def test_no_ground_truth_leakage_in_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "jank_tiny_tap_header_new_btn"
            pdir.mkdir(parents=True)
            # Minimal valid 1x1 PNG header bytes
            png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            (pdir / "before.png").write_bytes(png_bytes)
            (pdir / "after.png").write_bytes(png_bytes)
            (pdir / "metrics.json").write_text(json.dumps({"state": "idle", "perf": {"cls": 0.0}}), encoding="utf-8")
            (pdir / "dom_audit.json").write_text(
                json.dumps({"state": "idle", "snapshot": _make_clean_snapshot()}),
                encoding="utf-8",
            )
            sentinel = "SUPER_SECRET_GROUND_TRUTH_SENTINEL_999"
            (pdir / "ground_truth.json").write_text(
                json.dumps({"id": "jank_tiny_tap_header_new_btn", "label": "jank", "expected_description": sentinel}),
                encoding="utf-8",
            )

            msgs = judge_bench.build_judge_messages(pdir)
            serialized = json.dumps(msgs)
            self.assertNotIn(sentinel, serialized)
            self.assertNotIn("ground_truth", serialized)
            self.assertIn("data:image/png;base64,", serialized)

    def test_budget_cap_and_secret_redaction(self) -> None:
        secret_key = "sk-or-v1-SECRET-NEVER-LEAK-THIS-TOKEN"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for sc in jank_scenarios.SCENARIOS[:5]:
                pdir = root / sc.id
                pdir.mkdir()
                (pdir / "before.png").write_bytes(b"\x89PNG\r\n\x1a\n")
                (pdir / "after.png").write_bytes(b"\x89PNG\r\n\x1a\n")
                (pdir / "metrics.json").write_text(json.dumps({"state": sc.state, "perf": {}}), encoding="utf-8")
                (pdir / "dom_audit.json").write_text(
                    json.dumps({"state": sc.state, "snapshot": _make_clean_snapshot()}),
                    encoding="utf-8",
                )
                (pdir / "ground_truth.json").write_text(json.dumps(sc.ground_truth()), encoding="utf-8")

            calls = 0

            def fake_caller(*, api_key: str, model: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise RuntimeError(f"Simulated error containing {api_key}")
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "verdict": "jank",
                                        "category": "tiny_tap_target",
                                        "severity": "critical",
                                        "description": "Small button.",
                                    }
                                )
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 500, "completion_tokens": 40, "cost": 0.60},
                }

            report = judge_bench.run_benchmark(
                packets_dir=root,
                models=["google/gemini-2.5-flash"],
                api_key=secret_key,
                max_dollars=1.0,
                caller=fake_caller,
            )
            # Call 1 costs $0.60, Call 2 errors ($0), Call 3 costs $0.60 -> total $1.20 >= $1.0 -> stops before Call 4
            self.assertEqual(calls, 3)
            self.assertTrue(report["budget_exhausted"])
            report_json = json.dumps(report)
            report_md = judge_bench.format_markdown_report(report)
            self.assertNotIn(secret_key, report_json)
            self.assertNotIn(secret_key, report_md)
            self.assertIn("Model Comparison", report_md)
            self.assertIn("FPR (Good)", report_md)


class _FakeCDP:
    """Minimal fake CDP client for testing capture_scenarios.capture_single_scenario offline."""

    def __init__(self) -> None:
        self.exceptions: list[dict[str, Any]] = []
        self.console_errors: list[dict[str, Any]] = []
        self.evals: list[str] = []

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return {}

    def navigate(self, url: str) -> None:
        return None

    def evaluate(self, expression: str, await_promise: bool = True) -> Any:
        self.evals.append(expression)
        if 'document.getElementById("app")' in expression:
            return True
        if "__zpktUxPerf.snapshot" in expression:
            return {"longtasks": [], "layout_shifts": [], "cls": 0.0, "click_to_paint_ms": 18.0, "raf_jank_frames": 0}
        if "DOM_AUDIT" in expression or "interactiveSel" in expression:
            return _make_clean_snapshot()
        return {"installed": True}

    def screenshot_png(self) -> bytes:
        return b"\x89PNG\r\n\x1a\nFAKEPNG"

    def get_metrics(self) -> dict[str, float]:
        return {"JSHeapUsedSize": 12_000_000.0, "Nodes": 240.0}


class TestCaptureScenarios(unittest.TestCase):
    def test_parse_viewport(self) -> None:
        self.assertEqual(capture_scenarios.parse_viewport("430x932"), (430, 932))
        with self.assertRaises(ValueError):
            capture_scenarios.parse_viewport("bad")

    def test_capture_single_scenario_writes_all_packet_files(self) -> None:
        cdp = _FakeCDP()
        sc = jank_scenarios.get_scenario("jank_tiny_tap_header_new_btn")
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            rec = capture_scenarios.capture_single_scenario(cdp, sc, out_dir, settle_ms=1)
            pdir = out_dir / sc.id
            for fname in ("before.png", "after.png", "metrics.json", "dom_audit.json", "ground_truth.json"):
                self.assertTrue((pdir / fname).is_file(), f"Missing {fname}")

            dom_audit = json.loads((pdir / "dom_audit.json").read_text(encoding="utf-8"))
            gt = json.loads((pdir / "ground_truth.json").read_text(encoding="utf-8"))
            self.assertNotIn("expected_description", dom_audit)
            self.assertNotIn("label", dom_audit)
            self.assertEqual(gt["label"], "jank")
            self.assertEqual(gt["category"], "tiny_tap_target")
            self.assertEqual(rec["id"], sc.id)

    def test_v3_oracles_canvas_coherence_occlusion_and_select_truncation(self) -> None:
        snap = _make_clean_snapshot()
        snap["canvases"] = [
            {
                "selector": "canvas#wave1",
                "rect": {"x": 10, "y": 100, "width": 320, "height": 68, "right": 330, "bottom": 168},
                "pixel_width": 320,
                "pixel_height": 68,
                "non_empty_samples": 0,
                "unique_colors": 0,
            }
        ]
        snap["hidden_canvases"] = [
            {"selector": "canvas#w2", "container": "div.wave", "invisible": True, "zero_size": False}
        ]
        snap["select_truncations"] = [
            {"selector": "select#song", "text": "song_HW003_drums", "text_width": 120.0, "available_width": 20.0}
        ]
        snap["occlusions"] = [
            {
                "target": "button.sprimary",
                "modal": "dialog#reference",
                "occluder": "div#vk-cover",
                "occluder_position": "fixed",
                "occluder_z": "2147483647",
            }
        ]
        snap["coherence"] = {
            "body_bg": "rgba(18, 18, 18, 1)",
            "header_bg": "rgba(255, 255, 255, 1)",
            "footer_bg": "rgba(18, 18, 18, 1)",
            "dark_theme": True,
            "tab_pane_mismatch": True,
            "active_tab": "song",
            "pane_whole_visible": False,
            "pane_chat_visible": True,
            "ref_badge_mismatch": True,
            "double_active_keys": [{"selector": "div.keys", "pressed_count": 2, "labels": ["Before", "After"]}],
        }
        res = ux_oracles.evaluate_dom_audit(snap)
        oracles = {f.oracle for f in res.findings}
        self.assertIn("blank_canvas", oracles)
        self.assertIn("text_truncation", oracles)
        self.assertIn("modal_collision", oracles)
        self.assertIn("stale_state", oracles)
        self.assertFalse(res.passed)


if __name__ == "__main__":
    unittest.main()
