#!/usr/bin/env python3
"""CDP runner CLI capturing multi-modal packets for the 120 /daw/chat usability scenarios.

Reuses tools/qa/container/cdp.py against a running `zpkt pages` + Chromium CDP target.
Per scenario directory `<out-dir>/<scenario_id>/`, writes:
  - before.png         (screenshot right before fault injection)
  - after.png          (screenshot after fault injection / probe action)
  - filmstrip.png      (6-frame 3x2 action contact sheet when --high-freq is enabled)
  - hf_telemetry.json  (high-frequency 60Hz frame-pacing, causality, trajectories, pixel diffs)
  - metrics.json       (PerformanceObserver longtasks, CLS, click-to-paint, CDP metrics, console errors)
  - dom_audit.json     (raw DOM snapshot + ux_oracles + HF deterministic evaluation; NO ground truth)
  - ground_truth.json  (ground-truth label, category, severity, expected_description — kept separate)
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
CONTAINER_DIR = USABILITY_DIR.parent / "container"
for _p in (str(USABILITY_DIR), str(CONTAINER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from cdp import BrowserController, CDPClient  # noqa: E402
from filmstrip import DEFAULT_OFFSETS_MS, capture_filmstrip  # noqa: E402
from hf_telemetry import (  # noqa: E402
    evaluate_hf_telemetry,
    mark_hf_post_inject,
    mark_hf_probe_start,
    start_hf_recorder,
    stop_hf_recorder,
)
from jank_scenarios import SCENARIOS, Scenario, filter_scenarios  # noqa: E402
from ux_oracles import (  # noqa: E402
    OracleFinding,
    collect_perf_metrics,
    evaluate_dom_audit,
    install_perf_observers,
    measure_click_to_paint,
    reset_perf_observers,
    run_dom_audit,
)

# JS snippets to put /daw/chat cleanly into each of the 9 base UI states before before.png
STATE_SETUP_JS: dict[str, str] = {
    "idle": r"""(() => {
      document.documentElement.setAttribute("data-theme", "light");
      const tabChat = document.getElementById("tab-chat");
      if (tabChat && tabChat.getAttribute("aria-selected") !== "true") tabChat.click();
      for (const id of ["versions", "newsong", "reference"]) {
        const d = document.getElementById(id);
        if (d && d.open) d.close();
      }
      return true;
    })()""",
    "multi_take": r"""(() => {
      document.documentElement.setAttribute("data-theme", "light");
      const tabChat = document.getElementById("tab-chat");
      if (tabChat && tabChat.getAttribute("aria-selected") !== "true") tabChat.click();
      if (!document.querySelector("#list .take.qa-synth")) {
        const list = document.getElementById("list");
        if (list) {
          const card = document.createElement("article");
          card.className = "take qa-synth";
          card.innerHTML = `
            <div class="what"><div>Tighter kick transient on bars 1-4</div><small>1.2s</small></div>
            <div class="place">
              <button type="button" class="play" aria-label="Play" aria-pressed="false">▶</button>
              <div class="wave"><canvas width="320" height="68"></canvas><div class="head"></div></div>
              <div class="far"><button type="button" class="step">‹</button><button type="button" aria-pressed="true">Bars 1-4</button><button type="button">Bars 5-8</button><button type="button" class="step">›</button></div>
            </div>
            <div class="keys">
              <button type="button" class="key" data-key="now" aria-pressed="false"><span>Before</span></button>
              <button type="button" class="key" data-key="after" aria-pressed="true"><span>After</span><i></i></button>
            </div>
            <div class="keep"><p class="in">After is in the song</p><button type="button" class="use">Keep</button></div>
            <div class="why"><input type="text" placeholder="Why this one?"><button type="button">Note</button></div>
          `;
          list.prepend(card);
          const c = card.querySelector(".wave canvas");
          if (c) {
            const ctx = c.getContext("2d");
            ctx.fillStyle = "#333";
            for (let x = 2; x < 318; x += 4) {
              const h = 10 + ((x * 17) % 44);
              ctx.fillRect(x, (68 - h) / 2, 2, h);
            }
          }
        }
      }
      return true;
    })()""",
    "playing": r"""(() => {
      document.documentElement.setAttribute("data-theme", "light");
      const tabChat = document.getElementById("tab-chat");
      if (tabChat && tabChat.getAttribute("aria-selected") !== "true") tabChat.click();
      if (!document.querySelector("#list .take.qa-synth")) {
        const list = document.getElementById("list");
        if (list) {
          const card = document.createElement("article");
          card.className = "take qa-synth";
          card.innerHTML = `
            <div class="what"><div>Brighter hi-hats on bars 1-4</div><small>0.9s</small></div>
            <div class="place">
              <button type="button" class="play" aria-label="Stop" aria-pressed="true">■</button>
              <div class="wave"><canvas width="320" height="68"></canvas><div class="head" style="transform:translateX(96px)"></div></div>
              <div class="far"><button type="button" class="step">‹</button><button type="button" aria-pressed="true">Bars 1-4</button><button type="button">Bars 5-8</button><button type="button" class="step">›</button></div>
            </div>
            <div class="keys">
              <button type="button" class="key" data-key="now" aria-pressed="false"><span>Before</span></button>
              <button type="button" class="key" data-key="after" aria-pressed="true"><span>After</span><i></i></button>
            </div>
            <div class="keep"><p class="in">After is in the song</p><button type="button" class="use">Keep</button></div>
          `;
          list.prepend(card);
          const c = card.querySelector(".wave canvas");
          if (c) {
            const ctx = c.getContext("2d");
            ctx.fillStyle = "#333";
            for (let x = 2; x < 318; x += 4) {
              const h = 12 + ((x * 23) % 42);
              ctx.fillRect(x, (68 - h) / 2, 2, h);
            }
          }
        }
      } else {
        const p = document.querySelector("#list .take.qa-synth .play");
        if (p) p.setAttribute("aria-pressed", "true");
        const h = document.querySelector("#list .take.qa-synth .head");
        if (h) h.style.transform = "translateX(48px)";
      }
      const head = document.querySelector("#list .take.qa-synth .head");
      const playBtn = document.querySelector("#list .take.qa-synth .play");
      const wave = document.querySelector("#list .take.qa-synth .wave");
      if (head && wave) {
        let px = 48;
        let lastT = performance.now();
        head.style.transform = "translateX(48px)";
        let lastTf = head.style.transform;
        const advance = (now) => {
          if (!head.isConnected) return;
          if (head.style.transform !== lastTf || head.style.left !== "" || head.style.display === "none") return;
          if (playBtn && (playBtn.getAttribute("aria-pressed") !== "true" || playBtn.classList.contains("busy"))) return;
          if (wave.querySelectorAll(".head").length > 1) return;
          const dt = Math.min(0.1, Math.max(0, (now - lastT) / 1000));
          lastT = now;
          const maxW = Math.max(120, (wave.clientWidth || 320) - 4);
          px = (px + 60 * dt) % maxW;
          head.style.transform = `translateX(${px.toFixed(1)}px)`;
          lastTf = head.style.transform;
          window.__zpktPlayRaf = requestAnimationFrame(advance);
        };
        if (window.__zpktPlayRaf) cancelAnimationFrame(window.__zpktPlayRaf);
        window.__zpktPlayRaf = requestAnimationFrame(advance);
      }
      return true;
    })()""",
    "song_tab": r"""(() => {
      document.documentElement.setAttribute("data-theme", "light");
      const tabWhole = document.getElementById("tab-whole");
      if (tabWhole) tabWhole.click();
      return true;
    })()""",
    "clip_dialog": r"""(async () => {
      document.documentElement.setAttribute("data-theme", "light");
      const tabWhole = document.getElementById("tab-whole");
      if (tabWhole) tabWhole.click();
      for (let i = 0; i < 20; i++) {
        const firstClip = document.querySelector("#tlrows .rg, #tlrows .clip");
        if (firstClip) {
          firstClip.click();
          await new Promise((r) => setTimeout(r, 150));
          return true;
        }
        await new Promise((r) => setTimeout(r, 60));
      }
      return true;
    })()""",
    "versions_modal": r"""(() => {
      document.documentElement.setAttribute("data-theme", "light");
      const btn = document.getElementById("shelf");
      const dlg = document.getElementById("versions");
      if (btn && dlg && !dlg.open) btn.click();
      if (dlg && !dlg.open) dlg.showModal();
      return true;
    })()""",
    "new_song_modal": r"""(() => {
      document.documentElement.setAttribute("data-theme", "light");
      const btn = document.getElementById("new-btn");
      const dlg = document.getElementById("newsong");
      if (btn && dlg && !dlg.open) btn.click();
      if (dlg && !dlg.open) dlg.showModal();
      return true;
    })()""",
    "reference_modal": r"""(() => {
      document.documentElement.setAttribute("data-theme", "light");
      const btn = document.getElementById("ref-btn");
      const dlg = document.getElementById("reference");
      if (btn && dlg && !dlg.open) btn.click();
      if (dlg && !dlg.open) dlg.showModal();
      return true;
    })()""",
    "dark_mode": r"""(() => {
      document.documentElement.setAttribute("data-theme", "dark");
      const tabChat = document.getElementById("tab-chat");
      if (tabChat && tabChat.getAttribute("aria-selected") !== "true") tabChat.click();
      return true;
    })()""",
}


def parse_viewport(spec: str) -> tuple[int, int]:
    """Parse 'WxH' viewport string like '430x932' into (width, height)."""
    parts = spec.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"Invalid viewport '{spec}': expected WxH (e.g. 430x932)")
    w, h = int(parts[0]), int(parts[1])
    if w <= 0 or h <= 0:
        raise ValueError(f"Viewport dimensions must be positive: {spec}")
    return (w, h)


def wait_for_chat_ready(cdp: Any, timeout: float = 10.0) -> bool:
    """Wait until /daw/chat DOM (#app and #song) has mounted."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            ready = cdp.evaluate('!!(document.getElementById("app") && document.getElementById("song"))')
            if ready:
                return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


def capture_single_scenario(
    cdp: Any,
    scenario: Scenario,
    out_dir: Path,
    *,
    base_url: str = "http://127.0.0.1:8787/daw/chat",
    viewport: tuple[int, int] = (430, 932),
    settle_ms: int = 180,
    high_freq: bool = True,
    filmstrip_offsets_ms: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Execute one scenario against a CDP client and write its multi-modal packet."""
    packet_dir = out_dir / scenario.id
    packet_dir.mkdir(parents=True, exist_ok=True)
    vw, vh = viewport

    with contextlib.suppress(Exception):
        cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": vw, "height": vh, "deviceScaleFactor": 2, "mobile": True},
        )
    with contextlib.suppress(Exception):
        cdp.send(
            "Emulation.setEmulatedMedia",
            {
                "features": [
                    {
                        "name": "prefers-color-scheme",
                        "value": "dark" if scenario.state == "dark_mode" else "light",
                    }
                ]
            },
        )

    cdp.navigate(base_url)
    wait_for_chat_ready(cdp, timeout=10.0)
    time.sleep(0.15)

    # Clear prior console errors/exceptions before this scenario
    if hasattr(cdp, "exceptions") and isinstance(cdp.exceptions, list):
        cdp.exceptions.clear()
    if hasattr(cdp, "console_errors") and isinstance(cdp.console_errors, list):
        cdp.console_errors.clear()

    # Transition into clean base UI state
    setup_js = STATE_SETUP_JS.get(scenario.state, STATE_SETUP_JS["idle"])
    cdp.evaluate(setup_js)
    time.sleep(0.12)

    # Install + reset perf observers right before capturing baseline
    install_perf_observers(cdp)
    reset_perf_observers(cdp)

    before_png = cdp.screenshot_png()
    (packet_dir / "before.png").write_bytes(before_png)

    # Apply fault injection (for jank scenarios) or leave untouched (for good scenarios)
    probe_click_ms: float | None = None
    hf_data: dict[str, Any] = {}
    hf_findings: list[OracleFinding] = []
    filmstrip_meta: dict[str, Any] | None = None

    if high_freq:
        start_hf_recorder(cdp)

        def _run_action() -> None:
            nonlocal probe_click_ms
            if scenario.inject_js:
                cdp.evaluate(scenario.inject_js)
                mark_hf_post_inject(cdp)
                if scenario.probe_action:
                    mark_hf_probe_start(cdp, scenario.probe_action)
                    probe_click_ms = measure_click_to_paint(cdp, scenario.probe_action)
            else:
                mark_hf_post_inject(cdp)

        offsets: Sequence[int]
        if filmstrip_offsets_ms is not None:
            offsets = filmstrip_offsets_ms
        elif settle_ms <= 20:
            offsets = (0, 1, 2, 3, 4, 5)
        else:
            offsets = DEFAULT_OFFSETS_MS

        fs_res = capture_filmstrip(
            cdp,
            packet_dir,
            frame0_png=before_png,
            offsets_ms=offsets,
            action_fn=_run_action,
        )
        after_png = fs_res["last_frame_png"]
        (packet_dir / "after.png").write_bytes(after_png)

        hf_data = stop_hf_recorder(cdp)
        pixel_diffs = list(fs_res.get("pixel_diffs") or [])
        hf_findings = evaluate_hf_telemetry(
            hf_data,
            scenario.state,
            scenario.probe_action,
            pixel_diffs=pixel_diffs,
        )
        filmstrip_meta = {
            "path": "filmstrip.png",
            "frame_count": fs_res.get("frame_count", 0),
            "timestamps_ms": fs_res.get("timestamps_ms", []),
            "max_changed_pixels_pct": fs_res.get("max_changed_pixels_pct", 0.0),
            "stitch_info": fs_res.get("stitch_info", {}),
        }
        # IMPORTANT: hf_telemetry.json contains ONLY factual observations + deterministic HF findings.
        hf_payload = {
            "scenario_id": scenario.id,
            "state": scenario.state,
            "probe_action": scenario.probe_action,
            "hf_data": hf_data,
            "pixel_diffs": pixel_diffs,
            "filmstrip": filmstrip_meta,
            "hf_findings": [f.to_dict() for f in hf_findings],
        }
        (packet_dir / "hf_telemetry.json").write_text(json.dumps(hf_payload, indent=2) + "\n", encoding="utf-8")
    else:
        if scenario.inject_js:
            cdp.evaluate(scenario.inject_js)
            if scenario.probe_action:
                probe_click_ms = measure_click_to_paint(cdp, scenario.probe_action)
            # Allow async layout shifts / repaints to settle
            time.sleep(max(0.05, settle_ms / 1000.0))
        else:
            time.sleep(0.08)

        after_png = cdp.screenshot_png()
        (packet_dir / "after.png").write_bytes(after_png)

    dom_snapshot = run_dom_audit(cdp)
    perf_metrics = collect_perf_metrics(cdp)
    if probe_click_ms is not None and perf_metrics.get("click_to_paint_ms") is None:
        perf_metrics["click_to_paint_ms"] = probe_click_ms

    cdp_perf = cdp.get_metrics() if hasattr(cdp, "get_metrics") else {}
    exceptions = list(getattr(cdp, "exceptions", []) or [])
    console_errors = list(getattr(cdp, "console_errors", []) or [])

    audit_result = evaluate_dom_audit(
        dom_snapshot,
        perf_metrics,
        extra_findings=hf_findings if high_freq else None,
    )
    oracle_audit_dict = audit_result.to_dict()
    if high_freq:
        oracle_audit_dict["hf_findings"] = [f.to_dict() for f in hf_findings]

    metrics_payload = {
        "scenario_id": scenario.id,
        "state": scenario.state,
        "viewport": {"width": vw, "height": vh},
        "perf": perf_metrics,
        "cdp_metrics": {
            k: cdp_perf[k]
            for k in ("JSHeapUsedSize", "Nodes", "JSEventListeners", "LayoutCount", "RecalcStyleCount")
            if k in cdp_perf
        },
        "probe_action": scenario.probe_action,
        "high_freq": high_freq,
        "console_error_count": len(console_errors),
        "exception_count": len(exceptions),
        "console_errors": console_errors[:10],
        "exceptions": exceptions[:10],
    }

    # IMPORTANT: dom_audit.json contains ONLY factual observations + deterministic oracle findings.
    # It NEVER includes ground_truth fields (label, category, expected_description).
    dom_audit_payload = {
        "scenario_id": scenario.id,
        "state": scenario.state,
        "snapshot": dom_snapshot,
        "oracle_audit": oracle_audit_dict,
    }

    (packet_dir / "metrics.json").write_text(json.dumps(metrics_payload, indent=2) + "\n", encoding="utf-8")
    (packet_dir / "dom_audit.json").write_text(json.dumps(dom_audit_payload, indent=2) + "\n", encoding="utf-8")
    (packet_dir / "ground_truth.json").write_text(
        json.dumps(scenario.ground_truth(), indent=2) + "\n",
        encoding="utf-8",
    )

    return {
        "id": scenario.id,
        "state": scenario.state,
        "packet_dir": str(packet_dir),
        "high_freq": high_freq,
        "oracle_jank_detected": audit_result.jank_detected,
        "oracle_score": audit_result.score,
        "oracle_finding_count": len(audit_result.findings),
        "hf_finding_count": len(hf_findings),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Capture multi-modal usability packets for the 120 /daw/chat jank scenarios via CDP.",
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8787/daw/chat", help="Target /daw/chat URL")
    parser.add_argument("--cdp-port", type=int, default=9222, help="Chromium remote debugging port")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for scenario packets")
    parser.add_argument("--viewport", default="430x932", help="Mobile viewport WxH (default: 430x932)")
    parser.add_argument("--only", choices=["jank", "good"], default=None, help="Capture only jank or good scenarios")
    parser.add_argument("--categories", default="", help="Comma-separated defect category filter")
    parser.add_argument("--scenarios", default="", help="Comma-separated explicit scenario IDs")
    parser.add_argument("--limit", type=int, default=None, help="Max number of scenarios to capture")
    parser.add_argument("--settle-ms", type=int, default=180, help="Post-injection settle delay in ms")
    parser.add_argument(
        "--high-freq",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Capture high-frequency time-series telemetry + 6-frame filmstrip.png (default: True)",
    )
    parser.add_argument("--isolated-contexts", action="store_true", help="Spawn fresh BrowserContext per scenario")
    args = parser.parse_args(argv)

    viewport = parse_viewport(args.viewport)
    selected = filter_scenarios(
        only=args.only,
        categories=[c.strip() for c in args.categories.split(",") if c.strip()] or None,
        ids=[s.strip() for s in args.scenarios.split(",") if s.strip()] or None,
        limit=args.limit,
    )
    if not selected:
        print("No scenarios matched filter.", file=sys.stderr)
        return 1

    args.out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    t0 = time.monotonic()

    if args.isolated_contexts:
        browser = BrowserController(port=args.cdp_port)
        try:
            for idx, sc in enumerate(selected, 1):
                ctx_id, tgt_id, ws_url = browser.create_isolated_page("about:blank")
                cdp = CDPClient(port=args.cdp_port, ws_url=ws_url)
                try:
                    rec = capture_single_scenario(
                        cdp,
                        sc,
                        args.out_dir,
                        base_url=args.base_url,
                        viewport=viewport,
                        settle_ms=args.settle_ms,
                        high_freq=args.high_freq,
                    )
                    results.append(rec)
                    print(
                        f"[{idx}/{len(selected)}] {sc.id} ({sc.state}) "
                        f"oracle_score={rec['oracle_score']} findings={rec['oracle_finding_count']}",
                        flush=True,
                    )
                finally:
                    cdp.close()
                    browser.close_isolated_page(ctx_id, tgt_id)
        finally:
            browser.close()
    else:
        cdp = CDPClient(port=args.cdp_port)
        try:
            for idx, sc in enumerate(selected, 1):
                rec = capture_single_scenario(
                    cdp,
                    sc,
                    args.out_dir,
                    base_url=args.base_url,
                    viewport=viewport,
                    settle_ms=args.settle_ms,
                    high_freq=args.high_freq,
                )
                results.append(rec)
                print(
                    f"[{idx}/{len(selected)}] {sc.id} ({sc.state}) "
                    f"oracle_score={rec['oracle_score']} findings={rec['oracle_finding_count']}",
                    flush=True,
                )
        finally:
            cdp.close()

    manifest = {
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_url": args.base_url,
        "viewport": {"width": viewport[0], "height": viewport[1]},
        "high_freq": bool(args.high_freq),
        "total_catalog": len(SCENARIOS),
        "captured_count": len(results),
        "elapsed_s": round(time.monotonic() - t0, 2),
        "packets": results,
    }
    (args.out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Captured {len(results)} packets into {args.out_dir} in {manifest['elapsed_s']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
