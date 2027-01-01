"""Pure-stdlib unittest suite for the containerized Xvfb chaos QA harness (zero pytest)."""

from __future__ import annotations

import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

QA_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(QA_DIR))
sys.path.insert(0, str(QA_DIR / "container"))

import pool  # noqa: E402
from coverage import (  # noqa: E402
    CoverageTracker,
    compute_next_wave_bias,
    merge_coverage,
    merge_intervals,
    normalize_route,
    subtract_intervals,
)
from mock_model import plan_reply  # noqa: E402
from proxy import FaultProfile  # noqa: E402


class TestCoverageEngine(unittest.TestCase):
    def test_route_normalization(self) -> None:
        self.assertEqual(normalize_route("/daw/chat/songs.json"), "songs")
        self.assertEqual(normalize_route("/daw/chat/sound/abc.flac?bars=1-4"), "sound.flac")
        self.assertEqual(normalize_route("/daw/chat/sound/abc.json?tempo=128"), "sound.json")
        self.assertEqual(normalize_route("/daw/chat/outline/xyz.json"), "outline")
        self.assertEqual(normalize_route("/daw/chat/put-back"), "put-back")
        self.assertEqual(normalize_route("/daw/chat/reference?song=demo"), "reference")
        self.assertEqual(normalize_route("/static/other.css"), "")

    def test_interval_math_and_v8_merging(self) -> None:
        self.assertEqual(merge_intervals([[10, 20], [15, 30], [40, 50]]), [[10, 30], [40, 50]])
        self.assertEqual(subtract_intervals([[0, 100]], [[20, 40], [80, 90]]), [[0, 20], [40, 80], [90, 100]])

        c1 = CoverageTracker()
        c1.ingest_v8(
            [
                {
                    "url": "http://127.0.0.1:8900/daw/chat/chat.js",
                    "functions": [
                        {
                            "ranges": [
                                {"startOffset": 0, "endOffset": 100, "count": 1},
                                {"startOffset": 50, "endOffset": 100, "count": 0},
                            ]
                        }
                    ],
                }
            ]
        )
        c2 = CoverageTracker()
        c2.ingest_v8(
            [
                {
                    "url": "http://127.0.0.1:8900/daw/chat/chat.js",
                    "functions": [
                        {
                            "ranges": [
                                {"startOffset": 0, "endOffset": 100, "count": 1},
                                {"startOffset": 0, "endOffset": 50, "count": 0},
                            ]
                        }
                    ],
                }
            ]
        )
        c1.record_state_action("idle", "send_simple")
        c2.record_route_outcome("send", "ok_2xx")
        c2.record_model_mode("malformed_jsonl")
        c2.record_process_fault("sigkill_mid_turn")
        c2.record_oracle("hard_faults")

        merged = merge_coverage([c1.to_dict(), c2.to_dict()], total_actions=200, wall_s=36.0)
        self.assertEqual(merged["v8_scripts"]["chat.js"]["pct"], 100.0)
        self.assertEqual(merged["actions_per_hr"], 20000)
        bias = compute_next_wave_bias(merged)
        self.assertGreater(bias["action_weights"]["stop_midflight"], bias["action_weights"]["send_simple"])


class TestProxyAndMockModel(unittest.TestCase):
    def test_fault_profile_records_canonical_buckets(self) -> None:
        fp = FaultProfile(seed=42)
        fp.configure(error_503_rate=1.0, target_prefix="/daw/chat/whole")
        _, fault = fp.decide("/daw/chat/whole?song=a")
        self.assertEqual(fault, "503")
        _, other = fp.decide("/daw/chat/send")
        self.assertEqual(other, "")

        fp.record({"path": "/daw/chat/whole?song=a", "status": 503, "fault": "503"})
        fp.record({"path": "/daw/chat/send", "status": 200, "fault": "delay"})
        snap = fp.snapshot_route_outcomes()
        self.assertEqual(snap["whole|injected_503"], 1)
        self.assertEqual(snap["send|slow_delay"], 1)
        self.assertEqual(snap["send|ok_2xx"], 1)

    def test_mock_model_plans_single_and_multi_reading(self) -> None:
        rng = random.Random(1)
        reply, mode = plan_reply("bass down 3 dB", "deepseek", rng)
        self.assertEqual(mode, "clean_single")
        self.assertEqual(json.loads(reply)["track"], "Bass")

        multi, m_mode = plan_reply("make it punchier", "deepseek", rng)
        self.assertEqual(m_mode, "multi_reading")
        self.assertIn('"do": "reading"', multi)


class TestPoolGuardrails(unittest.TestCase):
    def test_disk_headroom_and_bundle_dedup_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_root = Path(td)
            # Impossibly high threshold must trip the guardrail cleanly
            with self.assertRaises(RuntimeError):
                pool.check_disk_headroom(out_root, min_root_gib=1e9, min_out_gib=1.0)

            # Duplicate failure signatures prune heavy artifacts while keeping result.json
            seen: set[str] = set()
            kept: list[str] = []
            for idx in (1, 2):
                inst = out_root / f"run-{idx}"
                inst.mkdir()
                (inst / "result.json").write_text("{}", encoding="utf-8")
                (inst / "ring_00.mp4").write_bytes(b"video")
                res = {
                    "instance_id": f"run-{idx}",
                    "passed": False,
                    "oracle_trips": [{"oracle": "liveness", "detail": "same hang"}],
                }
                pool.enforce_bundle_cap(out_root, res, seen, kept, max_bundles=5)

            self.assertTrue((out_root / "run-1" / "ring_00.mp4").is_file())
            self.assertFalse((out_root / "run-2" / "ring_00.mp4").exists())
            self.assertTrue((out_root / "run-2" / "result.json").is_file())


if __name__ == "__main__":
    unittest.main()
