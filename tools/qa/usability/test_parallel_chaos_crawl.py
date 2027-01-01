"""Pure-stdlib unittest suite for Wave 4.3 (parallel_chaos.py) & Wave 4.4 (whole_app_crawl.py).

ZERO pytest anywhere.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
if str(USABILITY_DIR) not in sys.path:
    sys.path.insert(0, str(USABILITY_DIR))

from parallel_chaos import (  # noqa: E402
    AsymmetricMockLfm3,
    AsymmetricMockOpenRouter,
    InvariantResult,
    ModelScript,
    assert_byte_exact_pick_and_undo,
    assert_fanout_all_enabled_tiers,
    assert_idempotent_retry_under_fanout,
    assert_local_commands_never_fanout,
    assert_reload_reconnect_mid_stream,
    assert_selective_stop_mid_flight,
    assert_zero_double_pass_on,
    build_parallel_chaos_report,
    write_parallel_chaos_reports,
)
from whole_app_crawl import (  # noqa: E402
    CrawlCellResult,
    build_crawl_report,
    classify_route_response,
    estimate_remaining_bugs_capture_recapture,
    extract_internal_links,
    render_crawl_markdown,
    run_whole_app_crawl,
)


def _post_json(url: str, payload: dict[str, Any], timeout: float = 5.0) -> tuple[int, str, str]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), str(resp.headers.get("Content-Type") or ""), resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return int(exc.code), str(exc.headers.get("Content-Type") or ""), exc.read().decode("utf-8")


class TestAsymmetricMockServers(unittest.TestCase):
    def test_mock_openrouter_valid_sse_500_slow_and_hang(self) -> None:
        mock = AsymmetricMockOpenRouter(port=0)
        port = mock.start()
        try:
            url = f"http://127.0.0.1:{port}/api/v1/chat/completions"

            # Fast valid SSE response
            mock.set_script("deepseek", ModelScript(latency_s=0.04, mode="valid"))
            t0 = time.monotonic()
            code, ctype, body = _post_json(
                url,
                {
                    "model": "deepseek/deepseek-v4.1-flash-1214",
                    "stream": True,
                    "messages": [{"role": "user", "content": "make the bass punchier"}],
                },
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(code, 200)
            self.assertIn("text/event-stream", ctype)
            self.assertIn("data: [DONE]", body)
            self.assertIn("Bass", body)
            self.assertGreaterEqual(elapsed, 0.03)

            # Scripted HTTP 500 for claude
            mock.set_script("claude", ModelScript(latency_s=0.02, mode="http_500", error_message="boom 500"))
            code500, _, body500 = _post_json(
                url,
                {
                    "model": "anthropic/claude-sonnet-5.6",
                    "stream": True,
                    "messages": [{"role": "user", "content": "raise hats"}],
                },
            )
            self.assertEqual(code500, 500)
            self.assertIn("boom 500", body500)

            # Slow stream mode
            mock.set_script("slow-model", ModelScript(latency_s=0.12, mode="slow_stream"))
            t_slow = time.monotonic()
            code_s, _, body_s = _post_json(
                url,
                {
                    "model": "slow-model",
                    "stream": True,
                    "messages": [{"role": "user", "content": "boost kick"}],
                },
            )
            self.assertEqual(code_s, 200)
            self.assertIn("data: [DONE]", body_s)
            self.assertGreaterEqual(time.monotonic() - t_slow, 0.08)

            # Interruptible hang mode (short 0.25s hang completes cleanly)
            mock.set_script("hang-model", ModelScript(mode="hang", hang_s=0.25))
            t_hang = time.monotonic()
            code_h, _, body_h = _post_json(
                url,
                {
                    "model": "hang-model",
                    "stream": True,
                    "messages": [{"role": "user", "content": "make the bass punchier"}],
                },
            )
            self.assertEqual(code_h, 200)
            self.assertIn(": keepalive", body_h)
            self.assertIn("data: [DONE]", body_h)
            self.assertGreaterEqual(time.monotonic() - t_hang, 0.20)

            self.assertEqual(len(mock.snapshot_requests()), 4)
        finally:
            mock.stop()

    def test_mock_lfm3_40ms_and_500(self) -> None:
        mock = AsymmetricMockLfm3(port=0, latency_s=0.04)
        port = mock.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as resp:
                self.assertEqual(json.loads(resp.read().decode("utf-8"))["status"], "ok")
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/props", timeout=3) as resp:
                self.assertIn("lfm3", json.loads(resp.read().decode("utf-8"))["model_path"])

            t0 = time.monotonic()
            code, _, body = _post_json(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                {"messages": [{"role": "user", "content": "raise Bass by 2 dB"}]},
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(code, 200)
            self.assertGreaterEqual(elapsed, 0.03)
            self.assertLess(elapsed, 1.0)
            parsed = json.loads(body)
            content = json.loads(parsed["choices"][0]["message"]["content"])
            self.assertEqual(content["edits"][0]["track"], "Bass")

            # Legacy /completion endpoint
            code_c, _, body_c = _post_json(
                f"http://127.0.0.1:{port}/completion",
                {"prompt": "lower hats"},
            )
            self.assertEqual(code_c, 200)
            self.assertIn("Hats", json.loads(body_c)["content"])

            # Error mode
            mock.set_behavior(latency_s=0.01, mode="http_500")
            code_err, _, _ = _post_json(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                {"messages": [{"role": "user", "content": "raise Bass"}]},
            )
            self.assertEqual(code_err, 500)
            self.assertEqual(len(mock.snapshot_requests()), 3)
        finally:
            mock.stop()


class TestParallelChaosInvariants(unittest.TestCase):
    def test_invariant_1_fanout_all_enabled_tiers(self) -> None:
        resp = {
            "id": 42,
            "job": 1001,
            "jobs": [
                {"to": "lfm3", "job": 1001},
                {"to": "deepseek", "job": 1002},
                {"to": "claude", "job": 1003},
                {"to": "smart", "job": 1004},
            ],
        }
        ok, reason, _ = assert_fanout_all_enabled_tiers(
            resp, ["lfm3", "deepseek", "claude", "smart"], b'{"v":1}', b'{"v":1}'
        )
        self.assertTrue(ok, reason)

        # Premature auto-apply must fail
        ok2, reason2, _ = assert_fanout_all_enabled_tiers(
            resp, ["lfm3", "deepseek", "claude", "smart"], b'{"v":1}', b'{"v":2}'
        )
        self.assertFalse(ok2)
        self.assertIn("prematurely", reason2.lower())

        # Missing tier must fail
        ok3, reason3, _ = assert_fanout_all_enabled_tiers(
            {"id": 42, "jobs": [{"to": "lfm3", "job": 1}]}, ["lfm3", "deepseek"], b"a", b"a"
        )
        self.assertFalse(ok3)
        self.assertIn("Missing", reason3)

    def test_invariant_2_zero_double_pass_on(self) -> None:
        clean_take = {
            "replies": [
                {"by": "lfm3", "state": "failed", "passed": ""},
                {"by": "deepseek", "state": "done", "passed": ""},
                {"by": "claude", "state": "done", "passed": ""},
            ]
        }
        ok, reason, _ = assert_zero_double_pass_on(clean_take, ["lfm3", "deepseek", "claude"])
        self.assertTrue(ok, reason)

        dup_take = {
            "replies": [
                {"by": "lfm3", "state": "failed", "passed": "deepseek"},
                {"by": "deepseek", "state": "done"},
                {"by": "deepseek", "state": "done"},
            ]
        }
        ok2, reason2, _ = assert_zero_double_pass_on(dup_take, ["lfm3", "deepseek"])
        self.assertFalse(ok2)
        self.assertIn("Duplicate", reason2)

    def test_invariant_3_selective_stop_mid_flight(self) -> None:
        take = {
            "replies": [
                {"by": "deepseek", "state": "stopped", "made": []},
                {"by": "lfm3", "state": "done", "made": [{"do": "level", "track": "Bass", "by": 2}]},
            ]
        }
        ok, reason, _ = assert_selective_stop_mid_flight(take, "deepseek", "lfm3")
        self.assertTrue(ok, reason)

        bad_take = {
            "replies": [
                {"by": "deepseek", "state": "thinking"},
                {"by": "lfm3", "state": "done"},
            ]
        }
        ok2, _, _ = assert_selective_stop_mid_flight(bad_take, "deepseek", "lfm3")
        self.assertFalse(ok2)

    def test_invariant_4_reload_reconnect_mid_stream(self) -> None:
        open_resp = {
            "jobs": [
                {"job": 10, "id": 77, "to": "lfm3", "text": "make the bass punchier"},
                {"job": 11, "id": 77, "to": "deepseek", "text": ""},
            ]
        }
        ok, reason, _ = assert_reload_reconnect_mid_stream(open_resp, 77, ["lfm3", "deepseek"], [], [])
        self.assertTrue(ok, reason)

        ok2, reason2, _ = assert_reload_reconnect_mid_stream(
            open_resp, 77, ["lfm3", "deepseek"], [{"text": "TypeError"}], []
        )
        self.assertFalse(ok2)
        self.assertIn("console errors", reason2)

    def test_invariant_5_idempotent_retry_under_fanout(self) -> None:
        r1 = {"id": 9, "job": 100, "jobs": [{"to": "lfm3", "job": 100}, {"to": "deepseek", "job": 101}]}
        r2 = {"id": 9, "job": 100, "jobs": [{"to": "lfm3", "job": 100}, {"to": "deepseek", "job": 101}]}
        ok, reason, _ = assert_idempotent_retry_under_fanout(r1, r2)
        self.assertTrue(ok, reason)

        r3 = {"id": 10, "job": 102, "jobs": [{"to": "lfm3", "job": 102}]}
        ok2, _, _ = assert_idempotent_retry_under_fanout(r1, r3)
        self.assertFalse(ok2)

    def test_invariant_6_local_commands_never_fanout(self) -> None:
        resps = {
            "show aliases": {"id": 1, "jobs": [{"to": "lfm3", "job": 1}]},
            "cut bars 5 to 8": {"id": 2, "jobs": [{"to": "lfm3", "job": 2}]},
            "solo Bass": {"id": 3, "jobs": [{"to": "lfm3", "job": 3}]},
        }
        ok, reason, _ = assert_local_commands_never_fanout(resps)
        self.assertTrue(ok, reason)

        bad = dict(resps)
        bad["solo Bass"] = {"id": 3, "jobs": [{"to": "lfm3", "job": 3}, {"to": "deepseek", "job": 4}]}
        ok2, _, _ = assert_local_commands_never_fanout(bad)
        self.assertFalse(ok2)

    def test_invariant_7_byte_exact_pick_and_undo(self) -> None:
        orig = b'{"tracks":[{"name":"Bass","gain":0.0}]}'
        picked = b'{"tracks":[{"name":"Bass","gain":2.0}]}'
        ok, reason, _ = assert_byte_exact_pick_and_undo(orig, picked, orig)
        self.assertTrue(ok, reason)

        ok2, _, _ = assert_byte_exact_pick_and_undo(orig, orig, orig)
        self.assertFalse(ok2)

        ok3, _, _ = assert_byte_exact_pick_and_undo(orig, picked, picked)
        self.assertFalse(ok3)

    def test_report_writing(self) -> None:
        report = build_parallel_chaos_report(
            base_url="http://127.0.0.1:8787/daw/chat",
            song="demo",
            results=[
                InvariantResult("fanout_all_enabled_tiers", True, 120.5, {"job_count": 4}),
                InvariantResult("zero_double_pass_on", False, 80.0, {}, "duplicate reply"),
            ],
        )
        self.assertEqual(report["total"], 2)
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["failed"], 1)
        self.assertFalse(report["all_passed"])
        with tempfile.TemporaryDirectory() as td:
            jpath, mpath = write_parallel_chaos_reports(report, Path(td))
            self.assertTrue(jpath.is_file())
            self.assertTrue(mpath.is_file())
            self.assertIn("duplicate reply", mpath.read_text(encoding="utf-8"))


class TestChapmanCaptureRecapture(unittest.TestCase):
    def test_partial_overlap_exact_chapman_formula(self) -> None:
        # n1 = 10, n2 = 8, m = 4 -> union = 14
        # N_hat = (11 * 9) / 5 - 1 = 99/5 - 1 = 18.8
        # Var = (11 * 9 * 6 * 4) / (25 * 6) = 2376 / 150 = 15.84
        # SE = sqrt(15.84) = 3.9799497...
        a = [f"bug_{i}" for i in range(10)]
        b = [f"bug_{i}" for i in range(6, 14)]  # overlap: 6,7,8,9 -> m=4
        est = estimate_remaining_bugs_capture_recapture(a, b)
        self.assertEqual(est.n1, 10)
        self.assertEqual(est.n2, 8)
        self.assertEqual(est.overlap_m, 4)
        self.assertEqual(est.union_count, 14)
        self.assertAlmostEqual(est.estimated_total_n, 18.8, places=3)
        self.assertAlmostEqual(est.variance, 15.84, places=3)
        self.assertAlmostEqual(est.std_error, math.sqrt(15.84), places=2)
        self.assertAlmostEqual(est.estimated_remaining, 4.8, places=3)
        self.assertGreaterEqual(est.ci_95_low, est.union_count)
        self.assertGreater(est.ci_95_high, est.estimated_total_n)

    def test_zero_overlap(self) -> None:
        a = ["a1", "a2", "a3"]
        b = ["b1", "b2"]
        est = estimate_remaining_bugs_capture_recapture(a, b)
        # N_hat = (4 * 3) / 1 - 1 = 11.0, union = 5, remaining = 6.0
        self.assertEqual(est.overlap_m, 0)
        self.assertAlmostEqual(est.estimated_total_n, 11.0, places=3)
        self.assertAlmostEqual(est.estimated_remaining, 6.0, places=3)

    def test_full_overlap(self) -> None:
        a = [
            {"route": "/daw/chat", "domain": "layout_geometry", "category": "horizontal_overflow", "selector": "body"},
            {"route": "/", "domain": "visual_media", "category": "low_text_contrast", "selector": "a.chat"},
        ]
        est = estimate_remaining_bugs_capture_recapture(a, list(a))
        self.assertEqual(est.overlap_m, 2)
        self.assertEqual(est.union_count, 2)
        self.assertAlmostEqual(est.estimated_total_n, 2.0, places=3)
        self.assertAlmostEqual(est.variance, 0.0, places=4)
        self.assertAlmostEqual(est.estimated_remaining, 0.0, places=3)
        self.assertAlmostEqual(est.ci_95_low, 2.0, places=3)
        self.assertAlmostEqual(est.ci_95_high, 2.0, places=3)

    def test_empty_sets(self) -> None:
        est = estimate_remaining_bugs_capture_recapture([], [])
        self.assertEqual(est.union_count, 0)
        self.assertAlmostEqual(est.estimated_total_n, 0.0, places=3)
        self.assertAlmostEqual(est.estimated_remaining, 0.0, places=3)


class TestWholeAppCrawl(unittest.TestCase):
    def test_extract_internal_links(self) -> None:
        html = """
        <html><body>
          <a href="/daw/chat">Chat</a>
          <a href="/rounds/">Rounds</a>
          <a href="/custom-studio/">Studio</a>
          <a href="/daw/chat">Duplicate</a>
          <a href="#top">Anchor</a>
          <a href="javascript:void(0)">JS</a>
          <a href="https://example.com/offsite">Offsite</a>
          <a href="/static/app.css">CSS</a>
        </body></html>
        """
        links = extract_internal_links(html, "http://127.0.0.1:8787")
        self.assertEqual(links, ["/daw/chat", "/rounds/", "/custom-studio/"])

    def test_classify_route_response(self) -> None:
        cls, _ = classify_route_response(
            "/daw/chat", 200, "text/html; charset=utf-8", "<!doctype html><html><body>ok</body></html>"
        )
        self.assertEqual(cls, "reachable_html")

        cls404, _ = classify_route_response("/ask/", 404, "text/plain", "not found")
        self.assertEqual(cls404, "intentional_404_unmounted")

        cls_html404, _ = classify_route_response("/broken", 404, "text/html", "<html><h1>404 Error</h1></html>")
        self.assertEqual(cls_html404, "broken_html_page")

        cls500, _ = classify_route_response("/line/", 500, "text/html", "<html>Internal Error</html>")
        self.assertEqual(cls500, "broken_html_page")

        cls_redir, _ = classify_route_response("/", 302, "text/plain", "")
        self.assertEqual(cls_redir, "redirect")

        cls_json, _ = classify_route_response("/api/status", 200, "application/json", '{"ok":true}')
        self.assertEqual(cls_json, "non_html_asset")

    def test_live_http_crawl_and_report_aggregation(self) -> None:
        class CrawlHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/":
                    body = b'<!doctype html><html><body><a href="/daw/chat">Chat</a><a href="/studio-extra/">Extra</a></body></html>'
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path in ("/daw/chat", "/studio-extra/"):
                    body = b"<!doctype html><html><body><main>Page OK</main></body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/line/":
                    body = b"<html><body>500 crash</body></html>"
                    self.send_response(500)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    body = b"not found"
                    self.send_response(404)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        srv = ThreadingHTTPServer(("127.0.0.1", 0), CrawlHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                report = run_whole_app_crawl(
                    origin=f"http://127.0.0.1:{port}",
                    out_dir=Path(td),
                    http_only=True,
                    findings_a=["f1", "f2", "f3"],
                    findings_b=["f2", "f3", "f4"],
                )
                self.assertIn("/studio-extra/", report["reachable_routes"])
                self.assertIn("/daw/chat", report["reachable_routes"])
                self.assertIn("/ask/", report["intentional_404_routes"])
                self.assertIn("/line/", report["broken_routes"])
                self.assertIn("capture_recapture", report)
                self.assertEqual(report["capture_recapture"]["overlap_m"], 2)
                self.assertTrue((Path(td) / "crawl_report.json").is_file())
                md_text = (Path(td) / "crawl_report.md").read_text(encoding="utf-8")
                self.assertIn("Dual-Engine Capture-Recapture", md_text)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_build_crawl_report_deduplicates_findings(self) -> None:
        dup_finding = {
            "route": "/daw/chat",
            "domain": "layout_geometry",
            "category": "horizontal_overflow",
            "selector": "body",
        }
        cells = [
            CrawlCellResult(
                "/daw/chat", "mobile", 430, 932, "light", False, 88.0, 1, {"layout_geometry": 1}, [dup_finding]
            ),
            CrawlCellResult(
                "/daw/chat", "mobile", 430, 932, "dark", False, 88.0, 1, {"layout_geometry": 1}, [dup_finding]
            ),
        ]
        rep = build_crawl_report(
            origin="http://127.0.0.1:8787",
            route_probes=[
                {"path": "/daw/chat", "status_code": 200, "classification": "reachable_html", "reason": "OK"}
            ],
            cell_results=cells,
        )
        self.assertEqual(rep["summary"]["unique_finding_count"], 1)
        self.assertIn("Viewport x Theme Matrix", render_crawl_markdown(rep))


class TestCLISmoke(unittest.TestCase):
    def test_parallel_chaos_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(USABILITY_DIR / "parallel_chaos.py"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--project-json", proc.stdout)

    def test_whole_app_crawl_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(USABILITY_DIR / "whole_app_crawl.py"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--origin", proc.stdout)


if __name__ == "__main__":
    unittest.main()
