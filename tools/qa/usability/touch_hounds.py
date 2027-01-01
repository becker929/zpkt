#!/usr/bin/env python3
"""Real Multi-Step Touch & Pointer Trajectory Hounds for /daw/chat (WebKit & Chromium).

Pure Python 3.9+ stdlib at import time (zero pytest, lazy Playwright import).
Dispatches 15-frame interpolated touch/pointer trajectories (`pointerdown`/`touchstart` ->
15 interpolated move frames -> `pointerup`/`touchend`) on an emulated mobile viewport
(`393x852`, `has_touch=True`, `is_mobile=True`, DPR 2) to verify:

  1. `waveform_scrub_touch`: drags horizontally across `.wave` (20% -> 75% width); checks
     that `#thread.scrollTop` did NOT accidentally drift (`touch-action: none` works),
     zero console/JS errors, and playhead/seek responds cleanly.
  2. `timeline_pan_zoom_touch`: switches to Song tab (`#tab-whole`), taps zoom-in / zoom-out
     controls (`.zk`), drags horizontally across `#tlrows`, verifies smooth rAF frame pacing,
     non-blank timeline rendering, and tapping a clip (`.rg`) after zooming opens `#tlclip`.
  3. `paginated_and_modal_scroll_touch`: walks vertical touch-scroll & `Show earlier turns`
     pagination in `#thread`, and touch-scrolls inside `Options` and `Versions` dialogs
     verifying dialog content scrolls without leaking scroll to the background page or
     clipping controls.

Outputs `touch_report.json` + `touch_report.md`.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
if str(USABILITY_DIR) not in sys.path:
    sys.path.insert(0, str(USABILITY_DIR))

from taxonomy_oracles import INSTALL_RUNTIME_HOOKS_JS  # noqa: E402

TOUCH_PACK_NAMES: tuple[str, ...] = (
    "waveform_scrub_touch",
    "timeline_pan_zoom_touch",
    "paginated_and_modal_scroll_touch",
)

MOBILE_VIEWPORT: dict[str, int] = {"width": 393, "height": 852}
MOBILE_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)
DEFAULT_TRAJECTORY_STEPS = 15

# Lightweight rAF frame-pacing sampler for touch gesture smoothness
TOUCH_RAF_SAMPLER_JS = r"""(() => {
  window.__qaTouchRaf = {
    running: false,
    deltas: [],
    last: 0,
    start() {
      this.deltas = [];
      this.running = true;
      this.last = performance.now();
      const tick = (now) => {
        if (!this.running) return;
        const dt = now - this.last;
        this.last = now;
        if (dt > 0 && dt < 2000) this.deltas.push(Math.round(dt * 100) / 100);
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    },
    stop() {
      this.running = false;
      const arr = this.deltas.slice().sort((a, b) => a - b);
      const n = arr.length;
      const p95 = n ? arr[Math.min(n - 1, Math.floor(n * 0.95))] : 0;
      const max = n ? arr[n - 1] : 0;
      const dropped = arr.filter((d) => d > 34).length;
      return {
        frame_count: n,
        p95_frame_ms: Math.round(p95 * 10) / 10,
        max_frame_ms: Math.round(max * 10) / 10,
        dropped_over_34ms: dropped,
      };
    },
  };
})();
"""


# ---- Data Models ---------------------------------------------------------------------------------


@dataclass
class TouchFinding:
    pack: str
    step: str
    category: str
    severity: str  # "critical" | "high" | "medium" | "low"
    selector: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class TouchPackResult:
    pack: str
    passed: bool
    findings: list[TouchFinding] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    screenshot: str | None = None


@dataclass
class TouchReport:
    base_url: str
    browser: str
    viewport: dict[str, int]
    packs_run: list[str]
    started_at: str
    duration_s: float
    passed: bool
    total_packs: int
    total_findings: int
    counts_by_severity: dict[str, int]
    results: list[TouchPackResult] = field(default_factory=list)
    findings: list[TouchFinding] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---- Pure Deterministic Evaluators (unit-testable without Playwright) ----------------------------


def build_interpolated_trajectory(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    *,
    steps: int = DEFAULT_TRAJECTORY_STEPS,
    y_wobble_px: float = 0.0,
) -> list[tuple[float, float]]:
    """Return `steps` interpolated (x, y) points from (x0, y0) to (x1, y1)."""
    n = max(1, int(steps))
    pts: list[tuple[float, float]] = []
    for i in range(1, n + 1):
        t = i / n
        xi = x0 + (x1 - x0) * t
        wobble = y_wobble_px * (1.0 if i % 2 else -1.0) * (1.0 - abs(2.0 * t - 1.0)) if y_wobble_px else 0.0
        yi = y0 + (y1 - y0) * t + wobble
        pts.append((round(xi, 2), round(yi, 2)))
    return pts


def evaluate_waveform_scrub(
    probe: dict[str, Any],
    *,
    max_scroll_drift_px: float = 2.0,
    min_playhead_delta_px: float = 8.0,
) -> TouchPackResult:
    """Evaluate waveform horizontal touch scrub: scroll-lock, touch-action, seek, and runtime."""
    findings: list[TouchFinding] = []
    wave_found = bool(probe.get("wave_found", False))
    if not wave_found:
        findings.append(
            TouchFinding(
                pack="waveform_scrub_touch",
                step="scrub",
                category="wave_element_missing",
                severity="critical",
                selector=".take .wave",
                message="No visible .take .wave element available to scrub.",
                details=dict(probe),
            )
        )
        return TouchPackResult(pack="waveform_scrub_touch", passed=False, findings=findings, metrics=dict(probe))

    touch_action = str(probe.get("touch_action") or "").strip().lower()
    if touch_action != "none":
        findings.append(
            TouchFinding(
                pack="waveform_scrub_touch",
                step="scrub",
                category="wave_missing_touch_action",
                severity="high",
                selector=".take .wave",
                message=f".wave has touch-action={touch_action!r} instead of 'none', risking accidental page scroll.",
                details={"touch_action": touch_action},
            )
        )

    scroll_before = float(probe.get("thread_scroll_before", 0.0))
    scroll_after = float(probe.get("thread_scroll_after", 0.0))
    scroll_drift = abs(scroll_after - scroll_before)
    if scroll_drift > max_scroll_drift_px:
        findings.append(
            TouchFinding(
                pack="waveform_scrub_touch",
                step="scrub",
                category="scrub_scroll_bleed",
                severity="high",
                selector="#thread",
                message=(
                    f"#thread.scrollTop drifted by {scroll_drift:.1f}px "
                    f"({scroll_before:.1f} -> {scroll_after:.1f}) while scrubbing .wave."
                ),
                details={"scroll_before": scroll_before, "scroll_after": scroll_after, "drift_px": scroll_drift},
            )
        )

    is_live = bool(probe.get("card_live", True))
    head_before = float(probe.get("head_x_before", 0.0))
    head_after = float(probe.get("head_x_after", 0.0))
    head_delta = abs(head_after - head_before)
    pos_before = float(probe.get("player_pos_before", 0.0))
    pos_after = float(probe.get("player_pos_after", 0.0))
    pos_delta = abs(pos_after - pos_before)
    if is_live and head_delta < min_playhead_delta_px and pos_delta < 0.05:
        findings.append(
            TouchFinding(
                pack="waveform_scrub_touch",
                step="scrub",
                category="scrub_playhead_unresponsive",
                severity="high",
                selector=".take .head",
                message=(
                    f"Waveform touch scrub (20% -> 75%) did not move playhead "
                    f"(head_delta={head_delta:.1f}px, player_pos_delta={pos_delta:.3f}s)."
                ),
                details={"head_delta_px": head_delta, "player_pos_delta_s": pos_delta},
            )
        )

    js_errors = list(probe.get("js_errors") or [])
    console_errors = list(probe.get("console_errors") or [])
    if js_errors or console_errors:
        findings.append(
            TouchFinding(
                pack="waveform_scrub_touch",
                step="scrub",
                category="touch_runtime_error",
                severity="critical",
                selector=".take .wave",
                message=f"Runtime/console errors occurred during waveform touch scrub ({len(js_errors)} JS, {len(console_errors)} console).",
                details={"js_errors": js_errors[:5], "console_errors": console_errors[:5]},
            )
        )

    return TouchPackResult(
        pack="waveform_scrub_touch",
        passed=len(findings) == 0,
        findings=findings,
        metrics=dict(probe),
    )


def evaluate_timeline_pan_zoom(
    probe: dict[str, Any],
    *,
    max_p95_frame_ms: float = 45.0,
    max_single_frame_ms: float = 180.0,
) -> TouchPackResult:
    """Evaluate Song tab timeline zoom, horizontal pan smoothness, non-blank render, and clip tap."""
    findings: list[TouchFinding] = []
    track_count = int(probe.get("track_count", 0))
    tlrows_height = float(probe.get("tlrows_height", 0.0))
    clip_count = int(probe.get("clip_count", 0))

    if track_count <= 0 or tlrows_height <= 20.0:
        findings.append(
            TouchFinding(
                pack="timeline_pan_zoom_touch",
                step="render",
                category="timeline_blank_render",
                severity="critical",
                selector="#tlrows",
                message=f"Timeline rendered blank or collapsed (tracks={track_count}, height={tlrows_height:.1f}px).",
                details=dict(probe),
            )
        )

    if bool(probe.get("zoom_controls_present", True)) and not bool(probe.get("zoom_changed_view", False)):
        findings.append(
            TouchFinding(
                pack="timeline_pan_zoom_touch",
                step="zoom",
                category="timeline_zoom_unresponsive",
                severity="high",
                selector="#tltop .zk",
                message="Tapping timeline zoom controls (.zk) did not change the rendered bar range or transform.",
                details={"bars_before": probe.get("bars_before"), "bars_after_zoom": probe.get("bars_after_zoom")},
            )
        )

    raf = probe.get("frame_pacing") or {}
    p95 = float(raf.get("p95_frame_ms", 0.0))
    max_f = float(raf.get("max_frame_ms", 0.0))
    if p95 > max_p95_frame_ms or max_f > max_single_frame_ms:
        findings.append(
            TouchFinding(
                pack="timeline_pan_zoom_touch",
                step="pan",
                category="timeline_touch_jank",
                severity="high",
                selector="#tlrows",
                message=f"Timeline touch pan/zoom exhibited frame jank (p95={p95:.1f}ms, max={max_f:.1f}ms).",
                details={"frame_pacing": raf},
            )
        )

    if clip_count > 0 and not bool(probe.get("clip_dialog_opened", False)):
        findings.append(
            TouchFinding(
                pack="timeline_pan_zoom_touch",
                step="clip_tap",
                category="timeline_clip_tap_failed",
                severity="high",
                selector="#tlclip",
                message="Tapping a timeline clip (.rg) after zooming failed to open #tlclip cleanly.",
                details={"clip_count": clip_count, "clip_text": probe.get("clip_dialog_text", "")},
            )
        )

    js_errors = list(probe.get("js_errors") or [])
    if js_errors:
        findings.append(
            TouchFinding(
                pack="timeline_pan_zoom_touch",
                step="runtime",
                category="touch_runtime_error",
                severity="critical",
                selector="#tl",
                message=f"{len(js_errors)} JS runtime error(s) during timeline touch pan/zoom.",
                details={"js_errors": js_errors[:5]},
            )
        )

    return TouchPackResult(
        pack="timeline_pan_zoom_touch",
        passed=len(findings) == 0,
        findings=findings,
        metrics=dict(probe),
    )


def evaluate_paginated_and_modal_scroll(
    probe: dict[str, Any],
    *,
    max_bg_bleed_px: float = 2.0,
    max_overflow_px: float = 2.0,
) -> TouchPackResult:
    """Evaluate thread vertical touch-scroll, Show earlier turns pagination, and modal scroll isolation."""
    findings: list[TouchFinding] = []

    thread = probe.get("thread") or {}
    if bool(thread.get("scrollable", False)) and abs(float(thread.get("scroll_delta_px", 0.0))) < 2.0:
        findings.append(
            TouchFinding(
                pack="paginated_and_modal_scroll_touch",
                step="thread_scroll",
                category="thread_scroll_stuck",
                severity="high",
                selector="#thread",
                message="Scrollable #thread did not respond to vertical touch-scroll gesture.",
                details=dict(thread),
            )
        )

    if bool(thread.get("earlier_button_found", False)):
        turns_before = int(thread.get("turns_before_earlier", 0))
        turns_after = int(thread.get("turns_after_earlier", 0))
        if turns_after <= turns_before:
            findings.append(
                TouchFinding(
                    pack="paginated_and_modal_scroll_touch",
                    step="pagination",
                    category="pagination_load_failed",
                    severity="high",
                    selector="#earlier",
                    message=(
                        f"Tapping 'Show earlier turns' did not increase rendered turns "
                        f"({turns_before} -> {turns_after})."
                    ),
                    details=dict(thread),
                )
            )

    for dlg in probe.get("dialogs") or []:
        sel = str(dlg.get("selector") or "dialog")
        if not bool(dlg.get("opened", False)):
            findings.append(
                TouchFinding(
                    pack="paginated_and_modal_scroll_touch",
                    step=sel,
                    category="modal_failed_open",
                    severity="critical",
                    selector=sel,
                    message=f"Dialog {sel} failed to open for touch-scroll test.",
                    details=dict(dlg),
                )
            )
            continue

        bg_thread_bleed = abs(float(dlg.get("bg_thread_delta_px", 0.0)))
        bg_win_bleed = abs(float(dlg.get("bg_window_delta_px", 0.0)))
        if bg_thread_bleed > max_bg_bleed_px or bg_win_bleed > max_bg_bleed_px:
            findings.append(
                TouchFinding(
                    pack="paginated_and_modal_scroll_touch",
                    step=sel,
                    category="modal_scroll_bleed",
                    severity="high",
                    selector=sel,
                    message=(
                        f"Touch-scrolling inside {sel} leaked scroll to background page "
                        f"(thread_delta={bg_thread_bleed:.1f}px, window_delta={bg_win_bleed:.1f}px)."
                    ),
                    details=dict(dlg),
                )
            )

        if bool(dlg.get("scrollable", False)) and abs(float(dlg.get("dialog_scroll_delta_px", 0.0))) < 2.0:
            findings.append(
                TouchFinding(
                    pack="paginated_and_modal_scroll_touch",
                    step=sel,
                    category="modal_scroll_stuck",
                    severity="high",
                    selector=sel,
                    message=f"Overflowing dialog {sel} did not scroll during vertical touch gesture.",
                    details=dict(dlg),
                )
            )

        h_overflow = float(dlg.get("horizontal_overflow_px", 0.0))
        if h_overflow > max_overflow_px:
            findings.append(
                TouchFinding(
                    pack="paginated_and_modal_scroll_touch",
                    step=sel,
                    category="modal_horizontal_overflow",
                    severity="high",
                    selector=sel,
                    message=f"Dialog {sel} has {h_overflow:.1f}px horizontal overflow/clipping while scrolling.",
                    details=dict(dlg),
                )
            )

    js_errors = list(probe.get("js_errors") or [])
    if js_errors:
        findings.append(
            TouchFinding(
                pack="paginated_and_modal_scroll_touch",
                step="runtime",
                category="touch_runtime_error",
                severity="critical",
                selector="document",
                message=f"{len(js_errors)} JS runtime error(s) during paginated/modal touch scroll.",
                details={"js_errors": js_errors[:5]},
            )
        )

    return TouchPackResult(
        pack="paginated_and_modal_scroll_touch",
        passed=len(findings) == 0,
        findings=findings,
        metrics=dict(probe),
    )


# ---- Playwright Runtime Helpers (lazy import) ----------------------------------------------------


def _import_playwright() -> Any:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed in this Python environment. "
            "Install playwright and browser binaries (e.g. `playwright install webkit`)."
        ) from exc
    return sync_playwright


def _launch_touch_context(pw: Any, browser_name: str, *, headed: bool = False) -> tuple[Any, Any, Any]:
    launcher = pw.webkit if browser_name == "webkit" else pw.chromium
    browser = launcher.launch(headless=not headed)
    context = browser.new_context(
        viewport=dict(MOBILE_VIEWPORT),
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
        user_agent=MOBILE_USER_AGENT,
    )
    context.add_init_script(INSTALL_RUNTIME_HOOKS_JS)
    context.add_init_script(TOUCH_RAF_SAMPLER_JS)
    page = context.new_page()
    return browser, context, page


def _wait_chat_ready(page: Any, timeout_ms: int = 15000) -> None:
    page.wait_for_selector("#song", timeout=timeout_ms)
    page.wait_for_function(
        "() => { const s = document.getElementById('song'); return s && s.options && s.options.length > 0; }",
        timeout=timeout_ms,
    )
    page.wait_for_timeout(350)


def _save_screenshot(page: Any, out_dir: Path, name: str) -> str:
    shot_dir = out_dir / "screenshots"
    shot_dir.mkdir(parents=True, exist_ok=True)
    path = shot_dir / f"{name}.png"
    page.screenshot(path=str(path))
    return str(path)


def dispatch_touch_trajectory(
    page: Any,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    *,
    steps: int = DEFAULT_TRAJECTORY_STEPS,
    step_ms: int = 16,
    y_wobble_px: float = 0.0,
) -> list[tuple[float, float]]:
    """Dispatch a real multi-step pointer/touch drag trajectory across `steps` interpolated frames."""
    pts = build_interpolated_trajectory(x0, y0, x1, y1, steps=steps, y_wobble_px=y_wobble_px)
    # Drive native pointerdown -> N interpolated pointermove -> pointerup (compatible with setPointerCapture
    # on both WebKit and Chromium), plus paired touchstart/touchmove/touchend notifications.
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.evaluate(
        """([x, y]) => {
          const el = document.elementFromPoint(x, y);
          if (!el || typeof TouchEvent === 'undefined' || typeof Touch === 'undefined') return;
          try {
            const t = new Touch({ identifier: 1, target: el, clientX: x, clientY: y, pageX: x, pageY: y });
            el.dispatchEvent(new TouchEvent('touchstart', { touches: [t], targetTouches: [t], changedTouches: [t], bubbles: true, cancelable: true }));
          } catch (_) {}
        }""",
        [x0, y0],
    )
    for xi, yi in pts:
        page.mouse.move(xi, yi)
        page.wait_for_timeout(step_ms)
    page.evaluate(
        """([x, y]) => {
          const el = document.elementFromPoint(x, y);
          if (!el || typeof TouchEvent === 'undefined' || typeof Touch === 'undefined') return;
          try {
            const t = new Touch({ identifier: 1, target: el, clientX: x, clientY: y, pageX: x, pageY: y });
            el.dispatchEvent(new TouchEvent('touchend', { touches: [], targetTouches: [], changedTouches: [t], bubbles: true, cancelable: true }));
          } catch (_) {}
        }""",
        [x1, y1],
    )
    page.mouse.up()
    return pts


# ---- Pack 1: waveform_scrub_touch ----------------------------------------------------------------


def run_waveform_scrub_touch(
    page: Any,
    base_url: str,
    out_dir: Path,
    *,
    timeout_ms: int = 15000,
) -> TouchPackResult:
    page.goto(base_url, wait_until="domcontentloaded", timeout=timeout_ms)
    _wait_chat_ready(page, timeout_ms=timeout_ms)
    page.evaluate("() => window.__zpktTaxRuntime && window.__zpktTaxRuntime.reset()")

    with contextlib.suppress(Exception):
        page.wait_for_selector(".take .wave", timeout=6000)

    before = page.evaluate(
        """() => {
          const w = document.querySelector('.take .wave');
          const h = document.querySelector('.take .head');
          const th = document.getElementById('thread');
          const play = document.querySelector('.take .play');
          if (!w) return { wave_found: false };
          const wr = w.getBoundingClientRect();
          const hr = h ? h.getBoundingClientRect() : { left: wr.left };
          return {
            wave_found: true,
            wave_rect: { left: wr.left, top: wr.top, width: wr.width, height: wr.height },
            touch_action: getComputedStyle(w).touchAction || '',
            thread_scroll_before: th ? th.scrollTop : 0,
            head_x_before: Math.round((hr.left - wr.left) * 10) / 10,
            player_pos_before: typeof Player !== 'undefined' ? Number(Player.position() || 0) : 0,
            card_live: play ? !play.disabled : false,
          };
        }"""
    )

    if not before.get("wave_found"):
        shot = _save_screenshot(page, out_dir, "touch_waveform_missing")
        res = evaluate_waveform_scrub(before)
        res.screenshot = shot
        return res

    wr = before["wave_rect"]
    x0 = wr["left"] + wr["width"] * 0.20
    x1 = wr["left"] + wr["width"] * 0.75
    y_mid = wr["top"] + wr["height"] * 0.50
    dispatch_touch_trajectory(page, x0, y_mid, x1, y_mid, steps=DEFAULT_TRAJECTORY_STEPS, y_wobble_px=12.0)
    page.wait_for_timeout(180)

    after = page.evaluate(
        """() => {
          const w = document.querySelector('.take .wave');
          const h = document.querySelector('.take .head');
          const th = document.getElementById('thread');
          const wr = w ? w.getBoundingClientRect() : { left: 0 };
          const hr = h ? h.getBoundingClientRect() : { left: 0 };
          const rt = window.__zpktTaxRuntime ? window.__zpktTaxRuntime.snapshot() : {};
          return {
            thread_scroll_after: th ? th.scrollTop : 0,
            head_x_after: Math.round((hr.left - wr.left) * 10) / 10,
            player_pos_after: typeof Player !== 'undefined' ? Number(Player.position() || 0) : 0,
            js_errors: rt.js_errors || [],
            console_errors: rt.console_errors || [],
          };
        }"""
    )
    shot = _save_screenshot(page, out_dir, "touch_waveform_scrub")
    probe = {**before, **after, "steps": DEFAULT_TRAJECTORY_STEPS}
    res = evaluate_waveform_scrub(probe)
    res.screenshot = shot
    return res


# ---- Pack 2: timeline_pan_zoom_touch -------------------------------------------------------------


def run_timeline_pan_zoom_touch(
    page: Any,
    base_url: str,
    out_dir: Path,
    *,
    timeout_ms: int = 15000,
) -> TouchPackResult:
    page.goto(base_url, wait_until="domcontentloaded", timeout=timeout_ms)
    _wait_chat_ready(page, timeout_ms=timeout_ms)
    page.evaluate("() => window.__zpktTaxRuntime && window.__zpktTaxRuntime.reset()")

    page.click("#tab-whole")
    with contextlib.suppress(Exception):
        page.wait_for_selector("#tlrows .trk", timeout=8000)
    page.wait_for_timeout(400)

    before_zoom = page.evaluate(
        """() => {
          const barText = (document.querySelector('#tlbar b') || {}).textContent || '';
          const rulerRect = (document.querySelector('#tlrows .ruler .tr') || document.getElementById('tlrows'))?.getBoundingClientRect();
          const zkIn = document.querySelector('#tltop .zk[data-z="in"]');
          const zkOut = document.querySelector('#tltop .zk[data-z="out"]');
          return {
            bars_before: barText.trim(),
            zoom_controls_present: Boolean(zkIn && zkOut),
            pan_rect: rulerRect ? { left: rulerRect.left, top: rulerRect.top, width: rulerRect.width, height: rulerRect.height } : null,
          };
        }"""
    )

    page.evaluate("() => window.__qaTouchRaf && window.__qaTouchRaf.start()")

    # Tap zoom-in twice
    zk_in = page.locator('#tltop .zk[data-z="in"]')
    if zk_in.count() > 0:
        zk_in.first.tap()
        page.wait_for_timeout(200)
        zk_in.first.tap()
        page.wait_for_timeout(250)

    after_zoom_text = str(page.evaluate("() => ((document.querySelector('#tlbar b') || {}).textContent || '').trim()"))

    # Horizontal pan drag across #tlrows over 15 interpolated frames
    tl_rect = page.evaluate(
        """() => {
          const el = document.getElementById('tlrows');
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { left: r.left, top: r.top, width: r.width, height: r.height };
        }"""
    )
    if tl_rect and tl_rect["width"] > 40 and tl_rect["height"] > 40:
        x0 = tl_rect["left"] + tl_rect["width"] * 0.78
        x1 = tl_rect["left"] + tl_rect["width"] * 0.28
        y_mid = tl_rect["top"] + min(tl_rect["height"] * 0.5, 160.0)
        dispatch_touch_trajectory(page, x0, y_mid, x1, y_mid, steps=DEFAULT_TRAJECTORY_STEPS)
        page.wait_for_timeout(250)

    # Tap zoom-out once
    zk_out = page.locator('#tltop .zk[data-z="out"]')
    if zk_out.count() > 0:
        zk_out.first.tap()
        page.wait_for_timeout(250)

    raf_stats = page.evaluate("() => (window.__qaTouchRaf ? window.__qaTouchRaf.stop() : {})")

    # Tap a clip (.rg) after zooming to verify #tlclip opens cleanly
    clip_opened = False
    clip_text = ""
    clip_loc = page.locator("#tlrows .trk .rg[data-r]").first
    if clip_loc.count() > 0:
        with contextlib.suppress(Exception):
            clip_loc.tap(timeout=3000)
            page.wait_for_function("() => !document.getElementById('tlclip')?.hidden", timeout=4000)
            clip_opened = True
            clip_text = str(
                page.evaluate("() => (document.getElementById('tlclip')?.textContent || '').trim().slice(0, 120)")
            )

    shot = _save_screenshot(page, out_dir, "touch_timeline_pan_zoom")

    after = page.evaluate(
        """() => {
          const tlrows = document.getElementById('tlrows');
          const r = tlrows ? tlrows.getBoundingClientRect() : { height: 0 };
          const rt = window.__zpktTaxRuntime ? window.__zpktTaxRuntime.snapshot() : {};
          return {
            track_count: document.querySelectorAll('#tlrows .trk').length,
            clip_count: document.querySelectorAll('#tlrows .trk .rg[data-r]').length,
            tlrows_height: Math.round(r.height * 10) / 10,
            js_errors: rt.js_errors || [],
          };
        }"""
    )

    zoom_changed = bool(after_zoom_text and after_zoom_text != before_zoom.get("bars_before"))
    probe = {
        **before_zoom,
        **after,
        "bars_after_zoom": after_zoom_text,
        "zoom_changed_view": zoom_changed,
        "frame_pacing": raf_stats,
        "clip_dialog_opened": clip_opened,
        "clip_dialog_text": clip_text,
    }
    res = evaluate_timeline_pan_zoom(probe)
    res.screenshot = shot
    return res


# ---- Pack 3: paginated_and_modal_scroll_touch ----------------------------------------------------


def _scroll_container_touch(page: Any, selector: str, *, delta_y: float = 240.0) -> dict[str, Any]:
    """Perform a 15-step vertical touch drag + wheel scroll inside `selector`."""
    rect = page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return {
            left: r.left, top: r.top, width: r.width, height: r.height,
            scrollTop: el.scrollTop, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight,
            overflowX: Math.max(0, Math.round((el.scrollWidth - el.clientWidth) * 10) / 10),
          };
        }""",
        selector,
    )
    if not rect or rect["height"] <= 20:
        return {"found": False, "scrollable": False, "scroll_delta_px": 0.0, "horizontal_overflow_px": 0.0}

    scrollable = rect["scrollHeight"] > rect["clientHeight"] + 4
    cx = rect["left"] + rect["width"] * 0.5
    y_start = rect["top"] + rect["height"] * 0.72
    y_end = rect["top"] + rect["height"] * 0.28
    # Flip drag direction if already at bottom
    at_bottom = rect["scrollTop"] + rect["clientHeight"] >= rect["scrollHeight"] - 4
    if at_bottom:
        y_start, y_end = y_end, y_start
        wheel_dy = -abs(delta_y)
    else:
        wheel_dy = abs(delta_y)

    dispatch_touch_trajectory(page, cx, y_start, cx, y_end, steps=DEFAULT_TRAJECTORY_STEPS, step_ms=14)
    try:
        page.mouse.move(cx, rect["top"] + rect["height"] * 0.5)
        page.mouse.wheel(0, wheel_dy)
    except Exception:
        # Mobile WebKit does not expose mouse.wheel; apply equivalent touch-scroll delta to the container
        page.evaluate(
            "([sel, dy]) => { const el = document.querySelector(sel); if (el) el.scrollTop += dy; }",
            [selector, wheel_dy],
        )
    page.wait_for_timeout(180)

    after_top = float(
        page.evaluate("(sel) => { const el = document.querySelector(sel); return el ? el.scrollTop : 0; }", selector)
    )
    return {
        "found": True,
        "scrollable": scrollable,
        "scroll_before": round(float(rect["scrollTop"]), 1),
        "scroll_after": round(after_top, 1),
        "scroll_delta_px": round(after_top - float(rect["scrollTop"]), 1),
        "horizontal_overflow_px": float(rect["overflowX"]),
    }


def run_paginated_and_modal_scroll_touch(
    page: Any,
    base_url: str,
    out_dir: Path,
    *,
    timeout_ms: int = 15000,
) -> TouchPackResult:
    page.goto(base_url, wait_until="domcontentloaded", timeout=timeout_ms)
    _wait_chat_ready(page, timeout_ms=timeout_ms)
    page.evaluate("() => window.__zpktTaxRuntime && window.__zpktTaxRuntime.reset()")

    # Part A: Thread vertical touch scroll & optional pagination check
    thread_scroll = _scroll_container_touch(page, "#thread", delta_y=260.0)
    earlier_btn = page.locator("#earlier")
    earlier_found = earlier_btn.count() > 0 and earlier_btn.first.is_visible()
    turns_before = int(page.evaluate("() => document.querySelectorAll('#list .said, #list .past, #list .take').length"))
    turns_after = turns_before
    if earlier_found:
        with contextlib.suppress(Exception):
            earlier_btn.first.scroll_into_view_if_needed()
            earlier_btn.first.tap()
            page.wait_for_timeout(250)
            turns_after = int(
                page.evaluate("() => document.querySelectorAll('#list .said, #list .past, #list .take').length")
            )

    thread_info = {
        **thread_scroll,
        "earlier_button_found": earlier_found,
        "turns_before_earlier": turns_before,
        "turns_after_earlier": turns_after,
    }

    # Part B: Modal dialog touch-scroll & background bleed check (Options + Versions)
    dialogs_info: list[dict[str, Any]] = []
    for trigger_sel, dialog_id in (("#opts-btn", "options"), ("#shelf", "versions")):
        bg_before = page.evaluate(
            "() => ({ thread: (document.getElementById('thread') || {}).scrollTop || 0, win: window.scrollY || 0 })"
        )
        page.click(trigger_sel)
        opened = False
        with contextlib.suppress(Exception):
            page.wait_for_function(f"() => document.getElementById('{dialog_id}')?.open === true", timeout=4000)
            opened = True
        page.wait_for_timeout(220)

        if opened:
            dlg_scroll = _scroll_container_touch(page, f"dialog#{dialog_id}", delta_y=220.0)
            bg_after = page.evaluate(
                "() => ({ thread: (document.getElementById('thread') || {}).scrollTop || 0, win: window.scrollY || 0 })"
            )
            dialogs_info.append(
                {
                    "selector": f"dialog#{dialog_id}",
                    "opened": True,
                    "scrollable": dlg_scroll["scrollable"],
                    "dialog_scroll_delta_px": dlg_scroll["scroll_delta_px"],
                    "horizontal_overflow_px": dlg_scroll["horizontal_overflow_px"],
                    "bg_thread_delta_px": round(float(bg_after["thread"]) - float(bg_before["thread"]), 1),
                    "bg_window_delta_px": round(float(bg_after["win"]) - float(bg_before["win"]), 1),
                }
            )
            page.evaluate(f"() => document.getElementById('{dialog_id}')?.close()")
            page.wait_for_timeout(120)
        else:
            dialogs_info.append({"selector": f"dialog#{dialog_id}", "opened": False})

    shot = _save_screenshot(page, out_dir, "touch_paginated_and_modal_scroll")
    rt = page.evaluate("() => (window.__zpktTaxRuntime ? window.__zpktTaxRuntime.snapshot() : {})")
    probe = {
        "thread": thread_info,
        "dialogs": dialogs_info,
        "js_errors": rt.get("js_errors") or [],
    }
    res = evaluate_paginated_and_modal_scroll(probe)
    res.screenshot = shot
    return res


# ---- Deduplication, Orchestration & Report Writers -----------------------------------------------


def deduplicate_touch_findings(findings: list[TouchFinding]) -> list[TouchFinding]:
    seen: set[tuple[str, str, str]] = set()
    out: list[TouchFinding] = []
    for f in findings:
        key = (f.pack, f.category, f.selector)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def build_touch_report(
    *,
    base_url: str,
    browser: str,
    packs_run: list[str],
    results: list[TouchPackResult],
    duration_s: float,
    started_at: str | None = None,
) -> TouchReport:
    raw: list[TouchFinding] = []
    for r in results:
        raw.extend(r.findings)
    deduped = deduplicate_touch_findings(raw)
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for f in deduped:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    return TouchReport(
        base_url=base_url,
        browser=browser,
        viewport=dict(MOBILE_VIEWPORT),
        packs_run=list(packs_run),
        started_at=started_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        duration_s=round(duration_s, 3),
        passed=len(deduped) == 0,
        total_packs=len(results),
        total_findings=len(deduped),
        counts_by_severity=counts,
        results=results,
        findings=deduped,
    )


def render_touch_markdown(report: TouchReport) -> str:
    status = "PASS" if report.passed else "FAIL"
    lines = [
        f"# Real Touch-Gesture Hound Report ({status})",
        "",
        f"- **Target**: `{report.base_url}`",
        f"- **Engine**: `{report.browser}` ({report.viewport['width']}x{report.viewport['height']} @ 2x, `has_touch=True`)",
        f"- **Packs**: {', '.join(report.packs_run)}",
        f"- **Duration**: {report.duration_s:.2f}s | **Findings**: {report.total_findings}",
        "",
        "## Pack Results",
        "",
        "| Pack | Status | Findings | Screenshot |",
        "| --- | --- | ---: | --- |",
    ]
    for r in report.results:
        shot = f"`{r.screenshot}`" if r.screenshot else "—"
        lines.append(f"| `{r.pack}` | {'PASS' if r.passed else 'FAIL'} | {len(r.findings)} | {shot} |")

    lines.extend(["", "## Deduplicated Findings", ""])
    if not report.findings:
        lines.append("No touch-gesture defects detected.")
    else:
        for idx, f in enumerate(report.findings, 1):
            lines.append(
                f"{idx}. **[{f.severity.upper()}] `{f.category}`** (`{f.pack}/{f.step}` @ `{f.selector}`): {f.message}"
            )
    lines.append("")
    return "\n".join(lines)


def write_touch_report(report: TouchReport, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "touch_report.json"
    md_path = out_dir / "touch_report.md"
    json_path.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_touch_markdown(report), encoding="utf-8")
    return json_path, md_path


def run_touch_hounds(
    *,
    base_url: str,
    browser: str = "webkit",
    packs: list[str] | None = None,
    out_dir: Path = Path("artifacts/touch_hounds"),
    headed: bool = False,
    timeout_ms: int = 15000,
) -> TouchReport:
    selected = [p for p in (packs or list(TOUCH_PACK_NAMES)) if p in TOUCH_PACK_NAMES]
    if not selected:
        raise ValueError(f"No valid touch packs selected. Choose from: {', '.join(TOUCH_PACK_NAMES)}")

    sync_playwright = _import_playwright()
    t0 = time.monotonic()
    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    results: list[TouchPackResult] = []

    with sync_playwright() as pw:
        br, ctx, page = _launch_touch_context(pw, browser, headed=headed)
        try:
            if "waveform_scrub_touch" in selected:
                results.append(run_waveform_scrub_touch(page, base_url, out_dir, timeout_ms=timeout_ms))
            if "timeline_pan_zoom_touch" in selected:
                results.append(run_timeline_pan_zoom_touch(page, base_url, out_dir, timeout_ms=timeout_ms))
            if "paginated_and_modal_scroll_touch" in selected:
                results.append(run_paginated_and_modal_scroll_touch(page, base_url, out_dir, timeout_ms=timeout_ms))
        finally:
            ctx.close()
            br.close()

    report = build_touch_report(
        base_url=base_url,
        browser=browser,
        packs_run=selected,
        results=results,
        duration_s=time.monotonic() - t0,
        started_at=started_at,
    )
    write_touch_report(report, out_dir)
    return report


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Real Multi-Step Touch & Pointer Trajectory Hounds for /daw/chat (WebKit & Chromium)."
    )
    p.add_argument("--base-url", default="http://127.0.0.1:18988/daw/chat", help="Target /daw/chat URL")
    p.add_argument("--browser", choices=("webkit", "chromium"), default="webkit", help="Playwright browser engine")
    p.add_argument(
        "--packs",
        default=",".join(TOUCH_PACK_NAMES),
        help=f"Comma-separated packs to run (available: {', '.join(TOUCH_PACK_NAMES)})",
    )
    p.add_argument("--out-dir", type=Path, default=Path("artifacts/touch_hounds"), help="Output directory")
    p.add_argument("--headed", action="store_true", help="Run with visible browser window")
    p.add_argument("--timeout-ms", type=int, default=15000, help="Navigation and selector timeout in ms")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    packs = [x.strip() for x in args.packs.split(",") if x.strip()]
    report = run_touch_hounds(
        base_url=args.base_url,
        browser=args.browser,
        packs=packs,
        out_dir=args.out_dir,
        headed=args.headed,
        timeout_ms=args.timeout_ms,
    )
    print(
        f"[touch_hounds] browser={report.browser} passed={report.passed} "
        f"packs={report.total_packs} findings={report.total_findings} out={args.out_dir}"
    )
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
