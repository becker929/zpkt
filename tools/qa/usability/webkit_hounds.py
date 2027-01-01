#!/usr/bin/env python3
"""Playwright WebKit + iOS Keyboard Shrink + Read-Only WebAudio Capture Hounds for /daw/chat.

Pure Python 3.9+ stdlib at import time (zero pytest, lazy Playwright import).
Runs against a live `/daw/chat` URL using Playwright WebKit (or Chromium via `--browser`
for dual-engine comparison), emulating iPhone 15 Pro (393x852, DPR 2, mobile touch).

Injects `INSTALL_RUNTIME_HOOKS_JS` (10-domain runtime/fetch/form hooks),
`WEBAUDIO_TAP_JS` (strictly read-only PCM observation tap), and a passive
`AudioContext` state observer via `context.add_init_script(...)` before navigation.

4 WebKit-specific packs:
  1. `webkit_core_walk`: mobile light & dark across idle, Options, Versions, New Song,
     Reference, Song tab, Clip dialog — running `TAXONOMY_PROBE_JS` + `evaluate_taxonomy`.
  2. `ios_keyboard_shrink`: focuses key inputs (`#in`, `#vname`, `#nname`, `#rpath`, `#aalias`),
     shrinks viewport height `852 -> 490px` (simulating iOS virtual keyboard), verifies input
     & submit visibility, zero occlusion/overflow, and clean restore `490 -> 852px`.
  3. `webkit_audio_unlock_and_capture`: cold-loads `/daw/chat`, taps `.play`, verifies
     `AudioContext.state === "running"` (user-gesture unlock), captures 1.5s stereo WAV via
     `WEBAUDIO_TAP_JS`, taps Stop, captures 0.5s silence check, and evaluates both WAVs with
     `tools/qa/audio/listen_oracles.py`.
  4. `webkit_safe_area_and_dialog`: verifies `100dvh` height integrity, `<dialog>` top-layer
     bottom-sheet positioning, Escape close, and backdrop click close on WebKit.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import sys
import time
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
AUDIO_DIR = USABILITY_DIR.parent / "audio"
for _p in (str(USABILITY_DIR), str(AUDIO_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from capture import WEBAUDIO_TAP_JS  # noqa: E402
from listen_oracles import analyze_wav  # noqa: E402
from taxonomy_oracles import (  # noqa: E402
    INSTALL_RUNTIME_HOOKS_JS,
    TAXONOMY_PROBE_JS,
    evaluate_taxonomy,
)

WEBKIT_PACK_NAMES: tuple[str, ...] = (
    "webkit_core_walk",
    "ios_keyboard_shrink",
    "webkit_audio_unlock_and_capture",
    "webkit_safe_area_and_dialog",
)

IPHONE_15_PRO_VIEWPORT: dict[str, int] = {"width": 393, "height": 852}
IOS_KEYBOARD_SHRUNK_HEIGHT = 490
IPHONE_15_PRO_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)

# Passive read-only AudioContext observer: tracks created AudioContexts so QA can inspect
# `state`, `currentTime`, and `sampleRate` without modifying any audio graph or sound.
AUDIO_CONTEXT_OBSERVER_JS = r"""(() => {
  if (window.__qaAudioCtxObserver) return;
  const contexts = [];
  function wrapCtor(name) {
    const Orig = window[name];
    if (typeof Orig !== "function" || Orig.__qaWrapped) return;
    function ObservedAudioContext(...args) {
      const ctx = new Orig(...args);
      contexts.push(ctx);
      if (contexts.length > 8) contexts.shift();
      return ctx;
    }
    ObservedAudioContext.prototype = Orig.prototype;
    Object.setPrototypeOf(ObservedAudioContext, Orig);
    ObservedAudioContext.__qaWrapped = true;
    window[name] = ObservedAudioContext;
  }
  wrapCtor("AudioContext");
  wrapCtor("webkitAudioContext");

  window.__qaAudioCtxObserver = {
    latest() {
      const c = contexts.length ? contexts[contexts.length - 1] : null;
      return {
        count: contexts.length,
        state: c ? String(c.state || "unknown") : "none",
        sampleRate: c ? Number(c.sampleRate || 0) : 0,
        currentTime: c ? Number(c.currentTime || 0) : 0,
        baseLatency: c ? Number(c.baseLatency || 0) : 0,
      };
    },
  };
})();
"""

KEYBOARD_SHRINK_TARGETS: tuple[dict[str, Any], ...] = (
    {
        "name": "chat_input",
        "open_btn": None,
        "dialog_id": None,
        "input_sel": "#in",
        "submit_sels": ("#to .to.first", "#send"),
        "sample_text": "lower hats 2 dB",
    },
    {
        "name": "versions_name",
        "open_btn": "#shelf",
        "dialog_id": "versions",
        "input_sel": "#vname",
        "submit_sels": ("#vsave button[type=submit]",),
        "sample_text": "WebKit Check",
    },
    {
        "name": "newsong_name",
        "open_btn": "#new-btn",
        "dialog_id": "newsong",
        "input_sel": "#nname",
        "submit_sels": ("#nform button[type=submit]",),
        "sample_text": "WebKit Test Song",
    },
    {
        "name": "reference_path",
        "open_btn": "#ref-btn",
        "dialog_id": "reference",
        "input_sel": "#rpath",
        "submit_sels": ("#rform button[type=submit]",),
        "sample_text": "/tmp/ref.wav",
    },
    {
        "name": "options_alias",
        "open_btn": "#opts-btn",
        "dialog_id": "options",
        "input_sel": "#aalias",
        "submit_sels": ("#aform button[type=submit]",),
        "sample_text": "tsss",
    },
)


# ---- Data Models ---------------------------------------------------------------------------------


@dataclass
class HoundFinding:
    pack: str
    step: str
    category: str
    severity: str  # "critical" | "high" | "medium" | "low"
    selector: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class KeyboardShrinkResult:
    target: str
    passed: bool
    findings: list[HoundFinding] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass
class WebKitAudioResult:
    passed: bool
    findings: list[HoundFinding] = field(default_factory=list)
    unlock_metrics: dict[str, Any] = field(default_factory=dict)
    active_wav: str | None = None
    stop_wav: str | None = None
    active_dsp: dict[str, Any] = field(default_factory=dict)
    stop_dsp: dict[str, Any] = field(default_factory=dict)


@dataclass
class SafeAreaDialogResult:
    passed: bool
    findings: list[HoundFinding] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass
class WebKitStepRecord:
    pack: str
    step: str
    passed: bool
    screenshot: str | None = None
    finding_count: int = 0
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass
class WebKitReport:
    base_url: str
    browser: str
    viewport: dict[str, int]
    packs_run: list[str]
    started_at: str
    duration_s: float
    passed: bool
    total_steps: int
    total_findings: int
    counts_by_severity: dict[str, int]
    steps: list[WebKitStepRecord] = field(default_factory=list)
    findings: list[HoundFinding] = field(default_factory=list)
    audio: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---- Pure Deterministic Evaluators (unit-testable without Playwright) ----------------------------


def evaluate_keyboard_shrink(
    probe: dict[str, Any],
    *,
    viewport_w: int = 393,
    shrunk_h: int = IOS_KEYBOARD_SHRUNK_HEIGHT,
    restored_h: int = 852,
    tolerance_px: float = 2.0,
) -> KeyboardShrinkResult:
    """Evaluate iOS virtual-keyboard shrink (852 -> 490) and restore (490 -> 852) geometry."""
    target = str(probe.get("target") or "unknown")
    input_sel = str(probe.get("input_selector") or "input")
    submit_sel = str(probe.get("submit_selector") or "button[type=submit]")
    findings: list[HoundFinding] = []

    shrunk = probe.get("shrunk") or {}
    restored = probe.get("restored") or {}
    vw = float(shrunk.get("viewport_w") or viewport_w)
    sh = float(shrunk.get("viewport_h") or shrunk_h)
    rh = float(restored.get("viewport_h") or restored_h)

    inp = shrunk.get("input") or {}
    if not inp.get("found") or not inp.get("visible"):
        findings.append(
            HoundFinding(
                pack="ios_keyboard_shrink",
                step=target,
                category="ios_keyboard_input_missing",
                severity="critical",
                selector=input_sel,
                message=f"Focused input {input_sel} is not visible after shrinking viewport to {int(sh)}px.",
                details={"input": inp},
            )
        )
    else:
        top = float(inp.get("top", -1.0))
        bottom = float(inp.get("bottom", sh + 1.0))
        left = float(inp.get("left", -1.0))
        right = float(inp.get("right", vw + 1.0))
        if top < -tolerance_px or bottom > sh + tolerance_px or left < -tolerance_px or right > vw + tolerance_px:
            findings.append(
                HoundFinding(
                    pack="ios_keyboard_shrink",
                    step=target,
                    category="ios_keyboard_input_clipped",
                    severity="high",
                    selector=input_sel,
                    message=(
                        f"Focused input {input_sel} is clipped outside shrunk viewport "
                        f"[0..{int(vw)}, 0..{int(sh)}]: rect=({left:.1f}, {top:.1f}, {right:.1f}, {bottom:.1f})."
                    ),
                    details={"rect": inp, "shrunk_h": sh, "viewport_w": vw},
                )
            )
        if bool(inp.get("occluded")):
            findings.append(
                HoundFinding(
                    pack="ios_keyboard_shrink",
                    step=target,
                    category="ios_keyboard_input_occluded",
                    severity="critical",
                    selector=input_sel,
                    message=(
                        f"Focused input {input_sel} is occluded at its center by "
                        f"{inp.get('hit_selector', 'another element')} when keyboard is open."
                    ),
                    details={"input": inp},
                )
            )

    sub = shrunk.get("submit") or {}
    if not sub.get("found") or not sub.get("visible"):
        findings.append(
            HoundFinding(
                pack="ios_keyboard_shrink",
                step=target,
                category="ios_keyboard_submit_missing",
                severity="high",
                selector=submit_sel,
                message=f"Primary submit control {submit_sel} is not visible when viewport shrinks to {int(sh)}px.",
                details={"submit": sub},
            )
        )
    else:
        s_top = float(sub.get("top", -1.0))
        s_bottom = float(sub.get("bottom", sh + 1.0))
        s_left = float(sub.get("left", -1.0))
        s_right = float(sub.get("right", vw + 1.0))
        if (
            s_top < -tolerance_px
            or s_bottom > sh + tolerance_px
            or s_left < -tolerance_px
            or s_right > vw + tolerance_px
        ):
            findings.append(
                HoundFinding(
                    pack="ios_keyboard_shrink",
                    step=target,
                    category="ios_keyboard_submit_clipped",
                    severity="high",
                    selector=submit_sel,
                    message=(
                        f"Primary submit control {submit_sel} is clipped outside shrunk viewport "
                        f"[0..{int(vw)}, 0..{int(sh)}]: rect=({s_left:.1f}, {s_top:.1f}, {s_right:.1f}, {s_bottom:.1f})."
                    ),
                    details={"rect": sub, "shrunk_h": sh, "viewport_w": vw},
                )
            )
        if bool(sub.get("occluded")):
            findings.append(
                HoundFinding(
                    pack="ios_keyboard_shrink",
                    step=target,
                    category="ios_keyboard_submit_occluded",
                    severity="critical",
                    selector=submit_sel,
                    message=(
                        f"Primary submit control {submit_sel} is occluded by "
                        f"{sub.get('hit_selector', 'another element')} when keyboard is open."
                    ),
                    details={"submit": sub},
                )
            )

    overflow_shrunk = float(shrunk.get("horizontal_overflow_px", 0.0))
    if overflow_shrunk > tolerance_px:
        findings.append(
            HoundFinding(
                pack="ios_keyboard_shrink",
                step=target,
                category="ios_keyboard_horizontal_overflow",
                severity="high",
                selector="document",
                message=f"Horizontal overflow of {overflow_shrunk:.1f}px while virtual keyboard is open ({int(sh)}px).",
                details={"horizontal_overflow_px": overflow_shrunk, "shrunk_h": sh},
            )
        )

    # Restore checks (490 -> 852px)
    if restored:
        if not bool(restored.get("tabs_visible", True)):
            findings.append(
                HoundFinding(
                    pack="ios_keyboard_shrink",
                    step=target,
                    category="ios_keyboard_tabs_stuck_hidden",
                    severity="high",
                    selector="#tabs",
                    message=f"#tabs did not become visible again after restoring viewport to {int(rh)}px.",
                    details={"restored": restored},
                )
            )
        if bool(restored.get("short_class_stuck", False)):
            findings.append(
                HoundFinding(
                    pack="ios_keyboard_shrink",
                    step=target,
                    category="ios_keyboard_short_mode_stuck",
                    severity="high",
                    selector="html.short",
                    message="Document remained stuck in .short keyboard mode after restoring full viewport height.",
                    details={"restored": restored},
                )
            )
        stuck_scroll_y = abs(float(restored.get("window_scroll_y", 0.0)))
        if stuck_scroll_y > tolerance_px:
            findings.append(
                HoundFinding(
                    pack="ios_keyboard_shrink",
                    step=target,
                    category="ios_keyboard_stuck_scroll",
                    severity="medium",
                    selector="window",
                    message=f"Window scrollY remained stuck at {stuck_scroll_y:.1f}px after keyboard dismissed.",
                    details={"window_scroll_y": stuck_scroll_y},
                )
            )
        overflow_restored = float(restored.get("horizontal_overflow_px", 0.0))
        if overflow_restored > tolerance_px:
            findings.append(
                HoundFinding(
                    pack="ios_keyboard_shrink",
                    step=target,
                    category="ios_keyboard_restore_overflow",
                    severity="high",
                    selector="document",
                    message=f"Horizontal overflow of {overflow_restored:.1f}px persisted after restoring viewport.",
                    details={"horizontal_overflow_px": overflow_restored},
                )
            )

    return KeyboardShrinkResult(
        target=target,
        passed=len(findings) == 0,
        findings=findings,
        metrics={"shrunk": shrunk, "restored": restored},
    )


def evaluate_webkit_audio_unlock(
    unlock_probe: dict[str, Any],
    active_report: dict[str, Any] | None,
    stop_report: dict[str, Any] | None,
    *,
    active_wav: str | None = None,
    stop_wav: str | None = None,
) -> WebKitAudioResult:
    """Evaluate WebKit user-gesture AudioContext unlock and active/stopped WAV DSP reports."""
    findings: list[HoundFinding] = []
    ctx_state = str(unlock_probe.get("ctx_state") or "none")
    clock_delta_s = float(unlock_probe.get("clock_delta_s", 0.0))
    player_playing = bool(unlock_probe.get("player_playing", False))
    tap_installed = bool(unlock_probe.get("tap_installed", False))

    if not tap_installed:
        findings.append(
            HoundFinding(
                pack="webkit_audio_unlock_and_capture",
                step="unlock",
                category="webaudio_tap_missing",
                severity="critical",
                selector="window.__qaAudioTap",
                message="Read-only WebAudio tap was not installed before page load.",
                details=dict(unlock_probe),
            )
        )

    if ctx_state != "running":
        findings.append(
            HoundFinding(
                pack="webkit_audio_unlock_and_capture",
                step="unlock",
                category="audio_context_not_running",
                severity="critical",
                selector="AudioContext",
                message=(
                    f"WebKit AudioContext failed to unlock on user tap: state={ctx_state!r} "
                    f"(expected 'running', player_playing={player_playing})."
                ),
                details=dict(unlock_probe),
            )
        )
    elif clock_delta_s <= 0.01:
        findings.append(
            HoundFinding(
                pack="webkit_audio_unlock_and_capture",
                step="unlock",
                category="audio_clock_frozen",
                severity="critical",
                selector="AudioContext.currentTime",
                message=f"AudioContext reported 'running' but currentTime did not advance ({clock_delta_s:.4f}s).",
                details=dict(unlock_probe),
            )
        )

    active_dsp: dict[str, Any] = {}
    if active_report is None:
        findings.append(
            HoundFinding(
                pack="webkit_audio_unlock_and_capture",
                step="active_capture",
                category="webkit_audio_capture_missing",
                severity="critical",
                selector=".take .play",
                message="Failed to capture active playback WAV from WebAudio tap.",
                details=dict(unlock_probe),
            )
        )
    else:
        sil = active_report.get("silence") or {}
        clip = active_report.get("clipping") or {}
        clicks = active_report.get("clicks") or {}
        stereo = active_report.get("stereo") or {}
        active_dsp = {
            "duration_s": active_report.get("duration_s", 0.0),
            "sample_rate": active_report.get("sample_rate", 0),
            "rms_dbfs": sil.get("rms_dbfs", -120.0),
            "peak_dbfs": clip.get("peak_dbfs", -120.0),
            "is_silent": sil.get("is_silent", True),
            "is_clipped": clip.get("is_clipped", False),
            "click_count": clicks.get("click_count", 0),
            "one_channel_dead": stereo.get("one_channel_dead", False),
            "passed": active_report.get("passed", False),
        }
        if bool(sil.get("is_silent", True)):
            findings.append(
                HoundFinding(
                    pack="webkit_audio_unlock_and_capture",
                    step="active_capture",
                    category="webkit_silent_playback",
                    severity="critical",
                    selector=".take .play",
                    message=(
                        f"Active playback WAV captured via WebAudio tap is silent "
                        f"({sil.get('rms_dbfs', -120.0):.1f} dBFS)."
                    ),
                    details=active_dsp,
                )
            )
        if bool(clip.get("is_clipped", False)):
            findings.append(
                HoundFinding(
                    pack="webkit_audio_unlock_and_capture",
                    step="active_capture",
                    category="webkit_audio_distortion",
                    severity="high",
                    selector=".take .play",
                    message=(
                        f"Hard clipping detected in WebKit playback WAV: peak {clip.get('peak_dbfs', 0.0):.2f} dBFS "
                        f"({clip.get('full_scale_samples', 0)} full-scale samples)."
                    ),
                    details=active_dsp,
                )
            )
        if bool(clicks.get("has_clicks", False)):
            findings.append(
                HoundFinding(
                    pack="webkit_audio_unlock_and_capture",
                    step="active_capture",
                    category="webkit_audio_clicks",
                    severity="high",
                    selector=".take .play",
                    message=f"Detected {clicks.get('click_count', 0)} click/pop glitch(es) during WebKit playback.",
                    details=active_dsp,
                )
            )
        if bool(stereo.get("one_channel_dead", False)):
            findings.append(
                HoundFinding(
                    pack="webkit_audio_unlock_and_capture",
                    step="active_capture",
                    category="webkit_dead_stereo_channel",
                    severity="high",
                    selector=".take .play",
                    message="One stereo channel is silent during WebKit playback.",
                    details=active_dsp,
                )
            )

    stop_dsp: dict[str, Any] = {}
    if stop_report is None:
        findings.append(
            HoundFinding(
                pack="webkit_audio_unlock_and_capture",
                step="stop_capture",
                category="webkit_stop_capture_missing",
                severity="high",
                selector=".take .play",
                message="Failed to capture post-Stop silence verification WAV.",
            )
        )
    else:
        stop_sil = stop_report.get("silence") or {}
        stop_dsp = {
            "duration_s": stop_report.get("duration_s", 0.0),
            "rms_dbfs": stop_sil.get("rms_dbfs", -120.0),
            "active_fraction": stop_sil.get("active_fraction", 0.0),
            "is_silent": stop_sil.get("is_silent", False),
        }
        if not bool(stop_sil.get("is_silent", False)):
            findings.append(
                HoundFinding(
                    pack="webkit_audio_unlock_and_capture",
                    step="stop_capture",
                    category="webkit_stop_not_silent",
                    severity="high",
                    selector=".take .play",
                    message=(
                        f"Audio continued playing after tapping Stop "
                        f"({stop_sil.get('rms_dbfs', -120.0):.1f} dBFS, "
                        f"{float(stop_sil.get('active_fraction', 0.0)) * 100:.0f}% active)."
                    ),
                    details=stop_dsp,
                )
            )

    return WebKitAudioResult(
        passed=len(findings) == 0,
        findings=findings,
        unlock_metrics=dict(unlock_probe),
        active_wav=active_wav,
        stop_wav=stop_wav,
        active_dsp=active_dsp,
        stop_dsp=stop_dsp,
    )


def evaluate_safe_area_and_dialog(
    probe: dict[str, Any],
    *,
    tolerance_px: float = 4.0,
) -> SafeAreaDialogResult:
    """Evaluate 100dvh height integrity and <dialog> top-layer positioning/Escape/backdrop close."""
    findings: list[HoundFinding] = []
    vw = float(probe.get("viewport_w") or 393)
    vh = float(probe.get("viewport_h") or 852)
    app_h = float(probe.get("app_height") or 0.0)
    doc_overflow_y = float(probe.get("doc_overflow_y", 0.0))

    if abs(app_h - vh) > tolerance_px:
        findings.append(
            HoundFinding(
                pack="webkit_safe_area_and_dialog",
                step="dvh_integrity",
                category="webkit_dvh_mismatch",
                severity="high",
                selector="#app",
                message=f"#app height ({app_h:.1f}px) diverges from 100dvh viewport height ({vh:.1f}px).",
                details={"app_height": app_h, "viewport_h": vh},
            )
        )
    if doc_overflow_y > tolerance_px:
        findings.append(
            HoundFinding(
                pack="webkit_safe_area_and_dialog",
                step="dvh_integrity",
                category="webkit_body_vertical_overflow",
                severity="medium",
                selector="body",
                message=f"Document has {doc_overflow_y:.1f}px unintended vertical overflow outside 100dvh shell.",
                details={"doc_overflow_y": doc_overflow_y},
            )
        )

    for dlg in probe.get("dialogs") or []:
        sel = str(dlg.get("selector") or "dialog")
        if not bool(dlg.get("opened", False)):
            findings.append(
                HoundFinding(
                    pack="webkit_safe_area_and_dialog",
                    step=sel,
                    category="webkit_dialog_failed_open",
                    severity="critical",
                    selector=sel,
                    message=f"Dialog {sel} did not enter open state after tapping trigger.",
                    details=dict(dlg),
                )
            )
            continue

        rect = dlg.get("rect") or {}
        d_left = float(rect.get("left", -1.0))
        d_right = float(rect.get("right", vw + 1.0))
        d_top = float(rect.get("top", -1.0))
        d_bottom = float(rect.get("bottom", vh + 1.0))
        d_height = float(rect.get("height", 0.0))

        if d_height <= 10.0:
            findings.append(
                HoundFinding(
                    pack="webkit_safe_area_and_dialog",
                    step=sel,
                    category="webkit_dialog_collapsed",
                    severity="critical",
                    selector=sel,
                    message=f"Open dialog {sel} rendered collapsed (height={d_height:.1f}px).",
                    details=dict(dlg),
                )
            )
        if (
            d_left < -tolerance_px
            or d_right > vw + tolerance_px
            or d_top < -tolerance_px
            or d_bottom > vh + tolerance_px
        ):
            findings.append(
                HoundFinding(
                    pack="webkit_safe_area_and_dialog",
                    step=sel,
                    category="webkit_dialog_clipped",
                    severity="high",
                    selector=sel,
                    message=(
                        f"Dialog {sel} overflows mobile viewport [0..{int(vw)}, 0..{int(vh)}]: "
                        f"rect=({d_left:.1f}, {d_top:.1f}, {d_right:.1f}, {d_bottom:.1f})."
                    ),
                    details=dict(dlg),
                )
            )
        if vw < 700 and abs(d_bottom - vh) > 24.0:
            findings.append(
                HoundFinding(
                    pack="webkit_safe_area_and_dialog",
                    step=sel,
                    category="webkit_dialog_not_bottom_sheet",
                    severity="medium",
                    selector=sel,
                    message=(
                        f"Mobile dialog {sel} is not anchored as a bottom sheet "
                        f"(bottom={d_bottom:.1f}px vs viewport={vh:.1f}px)."
                    ),
                    details=dict(dlg),
                )
            )
        if not bool(dlg.get("escape_closed", False)):
            findings.append(
                HoundFinding(
                    pack="webkit_safe_area_and_dialog",
                    step=sel,
                    category="webkit_dialog_escape_failed",
                    severity="high",
                    selector=sel,
                    message=f"Dialog {sel} did not close on Escape key in WebKit.",
                    details=dict(dlg),
                )
            )
        if not bool(dlg.get("backdrop_closed", False)):
            findings.append(
                HoundFinding(
                    pack="webkit_safe_area_and_dialog",
                    step=sel,
                    category="webkit_dialog_backdrop_failed",
                    severity="high",
                    selector=sel,
                    message=f"Dialog {sel} did not close when tapping backdrop outside the sheet.",
                    details=dict(dlg),
                )
            )

    return SafeAreaDialogResult(
        passed=len(findings) == 0,
        findings=findings,
        metrics=dict(probe),
    )


# ---- Browser Probes (JS) -------------------------------------------------------------------------

_KEYBOARD_STATE_JS = r"""(args) => {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  function describeHit(el) {
    if (!el || el.nodeType !== 1) return "none";
    const tag = el.tagName.toLowerCase();
    if (el.id) return `${tag}#${el.id}`;
    const cls = typeof el.className === "string"
      ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).join(".")
      : "";
    return cls ? `${tag}.${cls}` : tag;
  }
  function isVisible(el) {
    if (!el || el.hidden) return false;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.hidden || cur.hasAttribute("inert")) return false;
      if (cur.tagName === "DIALOG" && !cur.open) return false;
      const cs = getComputedStyle(cur);
      if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) < 0.05) return false;
      cur = cur.parentElement;
    }
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  }
  function measure(el) {
    if (!el) return { found: false, visible: false };
    const vis = isVisible(el);
    const r = el.getBoundingClientRect();
    let occluded = false;
    let hitSel = "";
    if (vis) {
      const cx = Math.max(0, Math.min(vw - 1, r.left + r.width / 2));
      const cy = Math.max(0, Math.min(vh - 1, r.top + r.height / 2));
      const hit = document.elementFromPoint(cx, cy);
      hitSel = describeHit(hit);
      if (hit && hit !== el && !el.contains(hit) && !hit.contains(el)) {
        occluded = true;
      }
    }
    return {
      found: true,
      visible: vis,
      left: Math.round(r.left * 10) / 10,
      top: Math.round(r.top * 10) / 10,
      right: Math.round(r.right * 10) / 10,
      bottom: Math.round(r.bottom * 10) / 10,
      width: Math.round(r.width * 10) / 10,
      height: Math.round(r.height * 10) / 10,
      occluded,
      hit_selector: hitSel,
    };
  }

  const inputEl = document.querySelector(args.input_sel);
  let submitEl = null;
  let chosenSubmitSel = args.submit_sels[0] || "";
  for (const s of args.submit_sels) {
    const cand = document.querySelector(s);
    if (cand && isVisible(cand)) {
      submitEl = cand;
      chosenSubmitSel = s;
      break;
    }
    if (!submitEl && cand) {
      submitEl = cand;
      chosenSubmitSel = s;
    }
  }
  const tabs = document.getElementById("tabs");
  const tabsVis = isVisible(tabs);
  return {
    viewport_w: vw,
    viewport_h: vh,
    horizontal_overflow_px: Math.max(0, Math.round((document.documentElement.scrollWidth - vw) * 10) / 10),
    window_scroll_y: Math.round(window.scrollY * 10) / 10,
    short_class_stuck: document.documentElement.classList.contains("short"),
    tabs_visible: tabsVis,
    chosen_submit_sel: chosenSubmitSel,
    input: measure(inputEl),
    submit: measure(submitEl),
  };
}"""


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


def _launch_mobile_context(pw: Any, browser_name: str, *, headed: bool = False) -> tuple[Any, Any, Any]:
    """Launch Playwright WebKit or Chromium with iPhone 15 Pro emulation and passive init scripts."""
    launcher = pw.webkit if browser_name == "webkit" else pw.chromium
    browser = launcher.launch(headless=not headed)
    context = browser.new_context(
        viewport=dict(IPHONE_15_PRO_VIEWPORT),
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
        user_agent=IPHONE_15_PRO_USER_AGENT,
    )
    context.add_init_script(INSTALL_RUNTIME_HOOKS_JS)
    context.add_init_script(WEBAUDIO_TAP_JS)
    context.add_init_script(AUDIO_CONTEXT_OBSERVER_JS)
    page = context.new_page()
    return browser, context, page


def _wait_chat_ready(page: Any, timeout_ms: int = 15000) -> None:
    page.wait_for_selector("#song", timeout=timeout_ms)
    page.wait_for_function(
        "() => { const s = document.getElementById('song'); return s && s.options && s.options.length > 0; }",
        timeout=timeout_ms,
    )
    page.wait_for_timeout(350)


def _close_all_dialogs(page: Any) -> None:
    page.evaluate(
        """() => {
          for (const id of ['versions', 'newsong', 'reference', 'options']) {
            const d = document.getElementById(id);
            if (d && d.open) d.close();
          }
          const clip = document.getElementById('tlclip');
          if (clip && !clip.hidden) {
            const back = clip.querySelector('[data-c="back"]');
            if (back) back.click();
          }
        }"""
    )


def _save_screenshot(page: Any, out_dir: Path, name: str) -> str:
    shot_dir = out_dir / "screenshots"
    shot_dir.mkdir(parents=True, exist_ok=True)
    path = shot_dir / f"{name}.png"
    page.screenshot(path=str(path))
    return str(path)


def _run_taxonomy_step(
    page: Any,
    pack: str,
    step: str,
    out_dir: Path,
    *,
    state: str = "idle",
) -> tuple[WebKitStepRecord, list[HoundFinding]]:
    shot = _save_screenshot(page, out_dir, f"{pack}_{step}")
    snapshot = page.evaluate(TAXONOMY_PROBE_JS)
    runtime_data = page.evaluate("() => (window.__zpktTaxRuntime ? window.__zpktTaxRuntime.snapshot() : {})")
    audit = evaluate_taxonomy(snapshot, runtime_data=runtime_data, state=state)
    findings = [
        HoundFinding(
            pack=pack,
            step=step,
            category=f.category,
            severity=f.severity,
            selector=f.selector,
            message=f.message,
            details=dict(f.details),
        )
        for f in audit.findings
    ]
    rec = WebKitStepRecord(
        pack=pack,
        step=step,
        passed=audit.passed,
        screenshot=shot,
        finding_count=len(findings),
        metrics={"score": audit.score, "counts_by_severity": audit.counts_by_severity},
    )
    return rec, findings


# ---- Pack 1: webkit_core_walk --------------------------------------------------------------------


def run_webkit_core_walk(
    page: Any,
    base_url: str,
    out_dir: Path,
    *,
    timeout_ms: int = 15000,
) -> tuple[list[WebKitStepRecord], list[HoundFinding]]:
    steps: list[WebKitStepRecord] = []
    findings: list[HoundFinding] = []
    page.goto(base_url, wait_until="domcontentloaded", timeout=timeout_ms)
    _wait_chat_ready(page, timeout_ms=timeout_ms)

    for theme in ("light", "dark"):
        page.evaluate(
            "(t) => { document.documentElement.setAttribute('data-theme', t); window.dispatchEvent(new Event('resize')); }",
            theme,
        )
        page.evaluate("() => window.__zpktTaxRuntime && window.__zpktTaxRuntime.reset()")
        _close_all_dialogs(page)
        page.click("#tab-chat")
        page.wait_for_timeout(200)

        rec, fnds = _run_taxonomy_step(page, "webkit_core_walk", f"{theme}_idle", out_dir)
        steps.append(rec)
        findings.extend(fnds)

        for label, trigger_sel, dialog_id in (
            ("options", "#opts-btn", "options"),
            ("versions", "#shelf", "versions"),
            ("newsong", "#new-btn", "newsong"),
            ("reference", "#ref-btn", "reference"),
        ):
            page.click(trigger_sel)
            page.wait_for_function(f"() => document.getElementById('{dialog_id}')?.open === true", timeout=5000)
            page.wait_for_timeout(250)
            rec, fnds = _run_taxonomy_step(page, "webkit_core_walk", f"{theme}_{label}", out_dir)
            steps.append(rec)
            findings.extend(fnds)
            _close_all_dialogs(page)
            page.wait_for_timeout(120)

        # Song tab
        page.click("#tab-whole")
        page.wait_for_timeout(600)
        rec, fnds = _run_taxonomy_step(page, "webkit_core_walk", f"{theme}_song_tab", out_dir)
        steps.append(rec)
        findings.extend(fnds)

        # Clip dialog if any clip exists
        clip_loc = page.locator("#tlrows .trk .rg[data-r]").first
        if clip_loc.count() > 0:
            with contextlib.suppress(Exception):
                clip_loc.click(timeout=3000)
                page.wait_for_function("() => !document.getElementById('tlclip')?.hidden", timeout=4000)
                page.wait_for_timeout(200)
                rec, fnds = _run_taxonomy_step(page, "webkit_core_walk", f"{theme}_clip_dialog", out_dir)
                steps.append(rec)
                findings.extend(fnds)
                _close_all_dialogs(page)
        page.click("#tab-chat")
        page.wait_for_timeout(150)

    return steps, findings


# ---- Pack 2: ios_keyboard_shrink -----------------------------------------------------------------


def run_ios_keyboard_shrink(
    page: Any,
    base_url: str,
    out_dir: Path,
    *,
    timeout_ms: int = 15000,
) -> tuple[list[WebKitStepRecord], list[HoundFinding]]:
    steps: list[WebKitStepRecord] = []
    findings: list[HoundFinding] = []
    page.goto(base_url, wait_until="domcontentloaded", timeout=timeout_ms)
    _wait_chat_ready(page, timeout_ms=timeout_ms)
    page.set_viewport_size(dict(IPHONE_15_PRO_VIEWPORT))

    for spec in KEYBOARD_SHRINK_TARGETS:
        name = spec["name"]
        _close_all_dialogs(page)
        page.click("#tab-chat")
        page.wait_for_timeout(150)

        if spec["open_btn"]:
            page.click(spec["open_btn"])
            page.wait_for_function(
                f"() => document.getElementById('{spec['dialog_id']}')?.open === true",
                timeout=5000,
            )
            page.wait_for_timeout(200)

        # Focus input & type sample text so submit controls become active
        inp_sel = spec["input_sel"]
        page.locator(inp_sel).focus()
        page.fill(inp_sel, spec["sample_text"])
        page.wait_for_timeout(120)

        # Simulate iOS virtual keyboard shrinking viewport: 852 -> 490px
        page.set_viewport_size({"width": IPHONE_15_PRO_VIEWPORT["width"], "height": IOS_KEYBOARD_SHRUNK_HEIGHT})
        page.evaluate(
            "(sel) => { const el = document.querySelector(sel); if (el) { el.focus(); el.scrollIntoView({block: 'nearest'}); } }",
            inp_sel,
        )
        page.wait_for_timeout(250)

        shot = _save_screenshot(page, out_dir, f"ios_keyboard_shrink_{name}")
        shrunk_data = page.evaluate(
            _KEYBOARD_STATE_JS,
            {"input_sel": inp_sel, "submit_sels": list(spec["submit_sels"])},
        )

        # Clear input & restore viewport: 490 -> 852px
        page.fill(inp_sel, "")
        page.evaluate("() => { if (document.activeElement) document.activeElement.blur(); }")
        if spec["dialog_id"]:
            _close_all_dialogs(page)
        page.set_viewport_size(dict(IPHONE_15_PRO_VIEWPORT))
        page.wait_for_timeout(250)

        restored_data = page.evaluate(
            _KEYBOARD_STATE_JS,
            {"input_sel": inp_sel, "submit_sels": list(spec["submit_sels"])},
        )

        probe = {
            "target": name,
            "input_selector": inp_sel,
            "submit_selector": shrunk_data.get("chosen_submit_sel") or spec["submit_sels"][0],
            "shrunk": shrunk_data,
            "restored": restored_data,
        }
        res = evaluate_keyboard_shrink(
            probe,
            viewport_w=IPHONE_15_PRO_VIEWPORT["width"],
            shrunk_h=IOS_KEYBOARD_SHRUNK_HEIGHT,
            restored_h=IPHONE_15_PRO_VIEWPORT["height"],
        )
        findings.extend(res.findings)
        steps.append(
            WebKitStepRecord(
                pack="ios_keyboard_shrink",
                step=name,
                passed=res.passed,
                screenshot=shot,
                finding_count=len(res.findings),
                metrics=res.metrics,
            )
        )

    return steps, findings


# ---- Pack 3: webkit_audio_unlock_and_capture -----------------------------------------------------


def _write_b64_wav(b64_payload: str, out_wav: Path) -> tuple[int, int, float]:
    raw = base64.b64decode(b64_payload)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    out_wav.write_bytes(raw)
    with wave.open(str(out_wav), "rb") as w:
        rate = w.getframerate()
        channels = w.getnchannels()
        frames = w.getnframes()
    dur = (frames / rate) if rate > 0 else 0.0
    return rate, channels, dur


def run_webkit_audio_unlock_and_capture(
    page: Any,
    base_url: str,
    out_dir: Path,
    *,
    timeout_ms: int = 25000,
) -> tuple[list[WebKitStepRecord], list[HoundFinding], WebKitAudioResult]:
    page.goto(base_url, wait_until="domcontentloaded", timeout=timeout_ms)
    _wait_chat_ready(page, timeout_ms=timeout_ms)

    # Wait briefly for an existing active card's play button to become ready;
    # if none is enabled, trigger a deterministic turn ("cut bars 5 to 8").
    play_ready = False
    try:
        page.wait_for_selector(".take .play:not(:disabled)", timeout=5000)
        play_ready = True
    except Exception:
        play_ready = False

    if not play_ready:
        page.fill("#in", "cut bars 5 to 8")
        first_to = page.locator("#to .to.first")
        if first_to.count() > 0 and first_to.first.is_visible():
            first_to.first.tap()
        else:
            page.locator("#send").tap()
        with contextlib.suppress(Exception):
            page.wait_for_selector(".take .play:not(:disabled)", timeout=timeout_ms)

    tap_status_before = page.evaluate("() => (window.__qaAudioTap ? window.__qaAudioTap.status() : {installed: false})")
    page.evaluate("() => { if (window.__qaAudioTap) { window.__qaAudioTap.clear(); window.__qaAudioTap.start(); } }")

    play_btn = page.locator(".take .play").last
    if play_btn.count() > 0:
        play_btn.tap()
    page.wait_for_timeout(300)

    t_obs_0 = page.evaluate(
        "() => (window.__qaAudioCtxObserver ? window.__qaAudioCtxObserver.latest() : {state: 'none', currentTime: 0})"
    )
    page.wait_for_timeout(1200)
    t_obs_1 = page.evaluate(
        "() => (window.__qaAudioCtxObserver ? window.__qaAudioCtxObserver.latest() : {state: 'none', currentTime: 0})"
    )
    player_playing = bool(page.evaluate("() => (typeof Player !== 'undefined' ? Boolean(Player.playing) : false)"))
    shot_play = _save_screenshot(page, out_dir, "webkit_audio_playing")

    audio_dir = out_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    active_wav_path = audio_dir / "webkit_active_play.wav"
    active_report_dict: dict[str, Any] | None = None

    b64_active = page.evaluate("() => (window.__qaAudioTap ? window.__qaAudioTap.drainWavBase64(2.0) : null)")
    if isinstance(b64_active, str) and b64_active:
        _write_b64_wav(b64_active, active_wav_path)
        active_report_dict = analyze_wav(active_wav_path, expect_playing=True).to_dict()

    # Tap Stop and capture 0.5s silence check
    if play_btn.count() > 0:
        play_btn.tap()
    page.wait_for_timeout(180)
    page.evaluate("() => { if (window.__qaAudioTap) { window.__qaAudioTap.clear(); window.__qaAudioTap.start(); } }")
    page.wait_for_timeout(550)
    page.evaluate("() => { if (window.__qaAudioTap) window.__qaAudioTap.stop(); }")

    stop_wav_path = audio_dir / "webkit_after_stop.wav"
    stop_report_dict: dict[str, Any] | None = None
    b64_stop = page.evaluate("() => (window.__qaAudioTap ? window.__qaAudioTap.drainWavBase64(1.0) : null)")
    if isinstance(b64_stop, str) and b64_stop:
        _write_b64_wav(b64_stop, stop_wav_path)
        stop_report_dict = analyze_wav(stop_wav_path, expect_playing=False).to_dict()

    unlock_probe = {
        "tap_installed": bool(tap_status_before.get("installed", False)),
        "ctx_state": str(t_obs_1.get("state") or t_obs_0.get("state") or "none"),
        "sample_rate": int(t_obs_1.get("sampleRate") or 0),
        "clock_t0": float(t_obs_0.get("currentTime") or 0.0),
        "clock_t1": float(t_obs_1.get("currentTime") or 0.0),
        "clock_delta_s": round(float(t_obs_1.get("currentTime") or 0.0) - float(t_obs_0.get("currentTime") or 0.0), 4),
        "player_playing": player_playing,
    }
    audio_res = evaluate_webkit_audio_unlock(
        unlock_probe,
        active_report_dict,
        stop_report_dict,
        active_wav=str(active_wav_path) if active_report_dict else None,
        stop_wav=str(stop_wav_path) if stop_report_dict else None,
    )
    step_rec = WebKitStepRecord(
        pack="webkit_audio_unlock_and_capture",
        step="unlock_play_stop",
        passed=audio_res.passed,
        screenshot=shot_play,
        finding_count=len(audio_res.findings),
        metrics={
            "unlock": unlock_probe,
            "active_dsp": audio_res.active_dsp,
            "stop_dsp": audio_res.stop_dsp,
        },
    )
    return [step_rec], audio_res.findings, audio_res


# ---- Pack 4: webkit_safe_area_and_dialog ---------------------------------------------------------


def run_webkit_safe_area_and_dialog(
    page: Any,
    base_url: str,
    out_dir: Path,
    *,
    timeout_ms: int = 15000,
) -> tuple[list[WebKitStepRecord], list[HoundFinding]]:
    page.goto(base_url, wait_until="domcontentloaded", timeout=timeout_ms)
    _wait_chat_ready(page, timeout_ms=timeout_ms)
    page.set_viewport_size(dict(IPHONE_15_PRO_VIEWPORT))
    page.wait_for_timeout(150)

    shell_metrics = page.evaluate(
        """() => {
          const app = document.getElementById('app');
          const r = app ? app.getBoundingClientRect() : { height: 0 };
          return {
            viewport_w: window.innerWidth,
            viewport_h: window.innerHeight,
            app_height: Math.round(r.height * 10) / 10,
            doc_overflow_y: Math.max(0, Math.round((document.documentElement.scrollHeight - window.innerHeight) * 10) / 10),
          };
        }"""
    )

    dialog_checks: list[dict[str, Any]] = []
    for trigger_sel, dialog_id in (
        ("#shelf", "versions"),
        ("#new-btn", "newsong"),
        ("#ref-btn", "reference"),
        ("#opts-btn", "options"),
    ):
        _close_all_dialogs(page)
        page.click(trigger_sel)
        opened = False
        with contextlib.suppress(Exception):
            page.wait_for_function(f"() => document.getElementById('{dialog_id}')?.open === true", timeout=4000)
            opened = True
        page.wait_for_timeout(180)
        rect = page.evaluate(
            """(id) => {
              const d = document.getElementById(id);
              if (!d) return {};
              const r = d.getBoundingClientRect();
              return {
                left: Math.round(r.left * 10) / 10,
                top: Math.round(r.top * 10) / 10,
                right: Math.round(r.right * 10) / 10,
                bottom: Math.round(r.bottom * 10) / 10,
                width: Math.round(r.width * 10) / 10,
                height: Math.round(r.height * 10) / 10,
              };
            }""",
            dialog_id,
        )

        # Escape close test
        page.keyboard.press("Escape")
        page.wait_for_timeout(150)
        escape_closed = bool(page.evaluate(f"() => !document.getElementById('{dialog_id}')?.open"))

        # Re-open and test backdrop tap close (top-left corner above bottom sheet)
        if escape_closed:
            page.click(trigger_sel)
            with contextlib.suppress(Exception):
                page.wait_for_function(f"() => document.getElementById('{dialog_id}')?.open === true", timeout=4000)
            page.wait_for_timeout(150)
        page.mouse.click(12, 12)
        page.wait_for_timeout(150)
        backdrop_closed = bool(page.evaluate(f"() => !document.getElementById('{dialog_id}')?.open"))
        _close_all_dialogs(page)

        dialog_checks.append(
            {
                "selector": f"dialog#{dialog_id}",
                "opened": opened,
                "rect": rect,
                "escape_closed": escape_closed,
                "backdrop_closed": backdrop_closed,
            }
        )

    shot = _save_screenshot(page, out_dir, "webkit_safe_area_and_dialog")
    probe = {**shell_metrics, "dialogs": dialog_checks}
    res = evaluate_safe_area_and_dialog(probe)
    step_rec = WebKitStepRecord(
        pack="webkit_safe_area_and_dialog",
        step="dvh_and_dialogs",
        passed=res.passed,
        screenshot=shot,
        finding_count=len(res.findings),
        metrics=res.metrics,
    )
    return [step_rec], res.findings


# ---- Deduplication, Orchestration & Report Writers -----------------------------------------------


def deduplicate_findings(findings: list[HoundFinding]) -> list[HoundFinding]:
    seen: set[tuple[str, str, str]] = set()
    out: list[HoundFinding] = []
    for f in findings:
        key = (f.pack, f.category, f.selector)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def build_webkit_report(
    *,
    base_url: str,
    browser: str,
    packs_run: list[str],
    steps: list[WebKitStepRecord],
    findings: list[HoundFinding],
    duration_s: float,
    audio: dict[str, Any] | None = None,
    started_at: str | None = None,
) -> WebKitReport:
    deduped = deduplicate_findings(findings)
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for f in deduped:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    return WebKitReport(
        base_url=base_url,
        browser=browser,
        viewport=dict(IPHONE_15_PRO_VIEWPORT),
        packs_run=list(packs_run),
        started_at=started_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        duration_s=round(duration_s, 3),
        passed=len(deduped) == 0,
        total_steps=len(steps),
        total_findings=len(deduped),
        counts_by_severity=counts,
        steps=steps,
        findings=deduped,
        audio=audio or {},
    )


def render_webkit_markdown(report: WebKitReport) -> str:
    status = "PASS" if report.passed else "FAIL"
    lines = [
        f"# WebKit & iOS Mobile Hound Report ({status})",
        "",
        f"- **Target**: `{report.base_url}`",
        f"- **Engine**: `{report.browser}` ({report.viewport['width']}x{report.viewport['height']} @ 2x, mobile touch)",
        f"- **Packs**: {', '.join(report.packs_run)}",
        f"- **Duration**: {report.duration_s:.2f}s | **Steps**: {report.total_steps} | **Findings**: {report.total_findings}",
        f"- **Severity**: critical={report.counts_by_severity.get('critical', 0)}, "
        f"high={report.counts_by_severity.get('high', 0)}, "
        f"medium={report.counts_by_severity.get('medium', 0)}, "
        f"low={report.counts_by_severity.get('low', 0)}",
        "",
        "## Steps",
        "",
        "| Pack | Step | Status | Findings | Screenshot |",
        "| --- | --- | --- | ---: | --- |",
    ]
    for s in report.steps:
        shot = f"`{s.screenshot}`" if s.screenshot else "—"
        lines.append(f"| `{s.pack}` | `{s.step}` | {'PASS' if s.passed else 'FAIL'} | {s.finding_count} | {shot} |")

    if report.audio:
        lines.extend(["", "## WebKit WebAudio Unlock & Capture", ""])
        if report.audio.get("active_wav"):
            lines.append(f"- **Active WAV**: `{report.audio['active_wav']}`")
        if report.audio.get("stop_wav"):
            lines.append(f"- **Post-Stop WAV**: `{report.audio['stop_wav']}`")
        unlock = report.audio.get("unlock_metrics") or {}
        if unlock:
            lines.append(
                f"- **AudioContext**: state=`{unlock.get('ctx_state')}`, "
                f"clock_delta=`{unlock.get('clock_delta_s')}s`, "
                f"sample_rate=`{unlock.get('sample_rate')} Hz`"
            )
        adsp = report.audio.get("active_dsp") or {}
        if adsp:
            lines.append(
                f"- **Active DSP**: RMS=`{adsp.get('rms_dbfs')} dBFS`, peak=`{adsp.get('peak_dbfs')} dBFS`, "
                f"clipped=`{adsp.get('is_clipped')}`, clicks=`{adsp.get('click_count')}`"
            )
        sdsp = report.audio.get("stop_dsp") or {}
        if sdsp:
            lines.append(f"- **Post-Stop DSP**: RMS=`{sdsp.get('rms_dbfs')} dBFS`, is_silent=`{sdsp.get('is_silent')}`")

    lines.extend(["", "## Deduplicated Findings", ""])
    if not report.findings:
        lines.append("No defects detected.")
    else:
        for idx, f in enumerate(report.findings, 1):
            lines.append(
                f"{idx}. **[{f.severity.upper()}] `{f.category}`** (`{f.pack}/{f.step}` @ `{f.selector}`): {f.message}"
            )
    lines.append("")
    return "\n".join(lines)


def write_webkit_report(report: WebKitReport, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "webkit_report.json"
    md_path = out_dir / "webkit_report.md"
    json_path.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_webkit_markdown(report), encoding="utf-8")
    return json_path, md_path


def run_webkit_hounds(
    *,
    base_url: str,
    browser: str = "webkit",
    packs: list[str] | None = None,
    out_dir: Path = Path("artifacts/webkit_hounds"),
    headed: bool = False,
    timeout_ms: int = 15000,
) -> WebKitReport:
    selected = [p for p in (packs or list(WEBKIT_PACK_NAMES)) if p in WEBKIT_PACK_NAMES]
    if not selected:
        raise ValueError(f"No valid packs selected. Choose from: {', '.join(WEBKIT_PACK_NAMES)}")

    sync_playwright = _import_playwright()
    t0 = time.monotonic()
    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    all_steps: list[WebKitStepRecord] = []
    all_findings: list[HoundFinding] = []
    audio_summary: dict[str, Any] = {}

    with sync_playwright() as pw:
        br, ctx, page = _launch_mobile_context(pw, browser, headed=headed)
        try:
            if "webkit_core_walk" in selected:
                s, f = run_webkit_core_walk(page, base_url, out_dir, timeout_ms=timeout_ms)
                all_steps.extend(s)
                all_findings.extend(f)
            if "ios_keyboard_shrink" in selected:
                s, f = run_ios_keyboard_shrink(page, base_url, out_dir, timeout_ms=timeout_ms)
                all_steps.extend(s)
                all_findings.extend(f)
            if "webkit_audio_unlock_and_capture" in selected:
                # Fresh page for cold-load AudioContext unlock verification
                audio_page = ctx.new_page()
                try:
                    s, f, a_res = run_webkit_audio_unlock_and_capture(
                        audio_page, base_url, out_dir, timeout_ms=max(timeout_ms, 25000)
                    )
                    all_steps.extend(s)
                    all_findings.extend(f)
                    audio_summary = asdict(a_res)
                finally:
                    audio_page.close()
            if "webkit_safe_area_and_dialog" in selected:
                s, f = run_webkit_safe_area_and_dialog(page, base_url, out_dir, timeout_ms=timeout_ms)
                all_steps.extend(s)
                all_findings.extend(f)
        finally:
            ctx.close()
            br.close()

    report = build_webkit_report(
        base_url=base_url,
        browser=browser,
        packs_run=selected,
        steps=all_steps,
        findings=all_findings,
        duration_s=time.monotonic() - t0,
        audio=audio_summary,
        started_at=started_at,
    )
    write_webkit_report(report, out_dir)
    return report


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Playwright WebKit + iOS Keyboard Shrink + WebAudio Capture Hounds for /daw/chat."
    )
    p.add_argument("--base-url", default="http://127.0.0.1:18988/daw/chat", help="Target /daw/chat URL")
    p.add_argument("--browser", choices=("webkit", "chromium"), default="webkit", help="Playwright browser engine")
    p.add_argument(
        "--packs",
        default=",".join(WEBKIT_PACK_NAMES),
        help=f"Comma-separated packs to run (available: {', '.join(WEBKIT_PACK_NAMES)})",
    )
    p.add_argument("--out-dir", type=Path, default=Path("artifacts/webkit_hounds"), help="Output directory")
    p.add_argument("--headed", action="store_true", help="Run with visible browser window")
    p.add_argument("--timeout-ms", type=int, default=15000, help="Navigation and selector timeout in ms")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    packs = [x.strip() for x in args.packs.split(",") if x.strip()]
    report = run_webkit_hounds(
        base_url=args.base_url,
        browser=args.browser,
        packs=packs,
        out_dir=args.out_dir,
        headed=args.headed,
        timeout_ms=args.timeout_ms,
    )
    print(
        f"[webkit_hounds] browser={report.browser} passed={report.passed} "
        f"steps={report.total_steps} findings={report.total_findings} out={args.out_dir}"
    )
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
