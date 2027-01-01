"""10-Domain, 50+ Defect-Category Deterministic UI/UX Oracle Engine for /daw/chat and /daw/.

Pure Python 3.9+ stdlib + pure-JS CDP probes (zero third-party dependencies).

Grounded in:
  - WCAG 2.2 POUR (Perceivable, Operable, Understandable, Robust)
  - axe-core rule taxonomy (cat.color, cat.aria, cat.forms, cat.keyboard, cat.name-role-value, ...)
  - Nielsen's 10 Usability Heuristics (H1-H10)
  - Chrome Core Web Vitals (CLS, INP / Long Tasks)
  - DAW Audio-UI invariants (playhead/player coherence, waveform integrity, bar/BPM validity)

Exports:
  - TAXONOMY_DOMAINS (10 domains with external standard metadata)
  - TAXONOMY_CATEGORIES (50+ canonical defect categories mapped to domains)
  - INSTALL_RUNTIME_HOOKS_JS (JS runtime/network/form/dialog hooks)
  - TAXONOMY_PROBE_JS (single fast CDP JS probe collecting all 10 domains)
  - evaluate_taxonomy(snapshot, runtime_data=None, hf_data=None, perf=None, ...) -> TaxonomyAuditResult
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from ux_oracles import composite_rgba, contrast_ratio, parse_rgba

# ---- Canonical 10-Domain UI/UX Bug Taxonomy ------------------------------------------------------

TAXONOMY_DOMAINS: dict[str, dict[str, Any]] = {
    "layout_geometry": {
        "index": 1,
        "title": "Layout, Box Model & Stacking Geometry",
        "description": "Horizontal overflow, sibling collisions, viewport clipping, z-index occlusion, sticky overlaps, collapsed containers.",
        "standards": ["WCAG 2.2 SC 1.4.10 Reflow", "Nielsen H8 Aesthetic & Minimalist Design"],
    },
    "typography_content": {
        "index": 2,
        "title": "Typography, Readability & Content Integrity",
        "description": "Text & select label truncation, raw template/debug leaks, unreadable micro-fonts, collapsed line-height, empty visible controls.",
        "standards": ["WCAG 2.2 SC 1.4.4 / 1.4.12", "Nielsen H2 Match Between System & Real World"],
    },
    "visual_media": {
        "index": 3,
        "title": "Visual Rendering, Media, Contrast & Theme Integrity",
        "description": "Blank/zero-dim canvases, broken images/SVGs, WCAG AA text & non-text contrast, theme leaks, invisible content.",
        "standards": ["WCAG 2.2 SC 1.4.3 / 1.4.11", "axe-core cat.color / cat.text-alternatives"],
    },
    "accessibility_wcag": {
        "index": 4,
        "title": "Accessibility, Keyboard, Focus & ARIA Semantics",
        "description": "Accessible names, unique IDs, heading hierarchy, ARIA references, document lang, focus rings, tap targets, live regions, dialog Escape.",
        "standards": [
            "WCAG 2.2 SC 2.1.1 / 2.4.7 / 2.5.8 / 3.1.1 / 4.1.2 / 4.1.3",
            "axe-core cat.aria / cat.name-role-value / cat.semantics / cat.keyboard",
            "Nielsen H3 User Control & Freedom",
        ],
    },
    "state_coherence": {
        "index": 5,
        "title": "UI State Coherence & Synchronized Controls",
        "description": "Tab/pane ARIA sync, reference badge vs dialog, A/B exclusivity, orphaned modal scrims, disabled affordance, header song sync.",
        "standards": ["Nielsen H1 Visibility of System Status", "Nielsen H4 Consistency & Standards"],
    },
    "forms_validation": {
        "index": 6,
        "title": "Forms, Inputs, Validation & Error Recovery",
        "description": "Placeholder-only inputs, stuck disabled submit, silent invalid submit, occluded inputs, input wiped on error.",
        "standards": ["WCAG 2.2 SC 3.3.1 / 3.3.2", "axe-core cat.forms", "Nielsen H5 / H9"],
    },
    "interaction_affordance": {
        "index": 7,
        "title": "Interaction Causality, Affordance & Navigation Integrity",
        "description": "Dead/unresponsive clicks, fake pointer clickables, broken href links, modals lacking close controls.",
        "standards": ["Nielsen H1 / H3 / H4 / H7"],
    },
    "temporal_motion": {
        "index": 8,
        "title": "Temporal Smoothness, Frame Pacing, CLS & Liveness",
        "description": "Main-thread stalls, dropped frame bursts, layout shift / CLS, stagnant busy spinners, broken playhead motion.",
        "standards": ["Chrome Core Web Vitals (CLS, INP)", "W3C Long Tasks API"],
    },
    "runtime_resilience": {
        "index": 9,
        "title": "Runtime Errors, Network Fault Handling & DOM Health",
        "description": "Uncaught JS exceptions, unhandled rejections, swallowed HTTP errors, DOM node bloat, excessive console errors.",
        "standards": ["Nielsen H9 Help Users Recognize, Diagnose & Recover from Errors"],
    },
    "daw_audio_ui": {
        "index": 10,
        "title": "DAW Audio-UI Invariants",
        "description": "Playhead/player sync, active take waveform rendering, valid clip bar ranges, valid header BPM.",
        "standards": ["DAW Audio-UI Coherence Invariants", "Nielsen H1 Visibility of System Status"],
    },
}

DOMAIN_ORDER: tuple[str, ...] = tuple(TAXONOMY_DOMAINS.keys())

TAXONOMY_CATEGORIES: dict[str, dict[str, str]] = {
    # Domain 1: layout_geometry
    "horizontal_overflow": {
        "domain": "layout_geometry",
        "standard_ref": "WCAG 2.2 SC 1.4.10 Reflow",
        "default_severity": "high",
        "description": "Document or element overflows the horizontal viewport.",
    },
    "sibling_overlap": {
        "domain": "layout_geometry",
        "standard_ref": "WCAG 2.2 SC 1.4.10 / Nielsen H8",
        "default_severity": "high",
        "description": "Sibling interactive controls collide and overlap bounding boxes.",
    },
    "viewport_clipping": {
        "domain": "layout_geometry",
        "standard_ref": "WCAG 2.2 SC 1.4.10 Reflow",
        "default_severity": "high",
        "description": "Interactive control or dialog is clipped outside the visible viewport bounds.",
    },
    "zindex_occlusion": {
        "domain": "layout_geometry",
        "standard_ref": "WCAG 2.2 SC 2.4.11 / Nielsen H8",
        "default_severity": "critical",
        "description": "Visible control or open dialog is occluded by an unrelated stacking layer.",
    },
    "sticky_header_overlap": {
        "domain": "layout_geometry",
        "standard_ref": "WCAG 2.2 SC 2.4.11 Focus Not Obscured",
        "default_severity": "high",
        "description": "Sticky or fixed header covers interactive content below it.",
    },
    "collapsed_container": {
        "domain": "layout_geometry",
        "standard_ref": "Nielsen H1 / Layout Integrity",
        "default_severity": "critical",
        "description": "Visible non-empty layout container collapsed to zero height or width.",
    },
    # Domain 2: typography_content
    "text_truncation": {
        "domain": "typography_content",
        "standard_ref": "WCAG 2.2 SC 1.4.4 Resize Text",
        "default_severity": "medium",
        "description": "Visible text overflows and is clipped inside its container.",
    },
    "select_label_truncation": {
        "domain": "typography_content",
        "standard_ref": "WCAG 2.2 SC 1.4.4 / Nielsen H6",
        "default_severity": "medium",
        "description": "Selected <select> option label is wider than the available select box width.",
    },
    "raw_template_leak": {
        "domain": "typography_content",
        "standard_ref": "Nielsen H2 Match Between System & Real World",
        "default_severity": "high",
        "description": "Raw debug or template tokens (undefined, NaN, [object Object], {{...}}, ERR_) leaked into visible text.",
    },
    "micro_font": {
        "domain": "typography_content",
        "standard_ref": "WCAG 2.2 SC 1.4.4 / Mobile Legibility",
        "default_severity": "medium",
        "description": "Body or control text rendered below readable 10px minimum.",
    },
    "collapsed_line_height": {
        "domain": "typography_content",
        "standard_ref": "WCAG 2.2 SC 1.4.12 Text Spacing",
        "default_severity": "medium",
        "description": "Line-height ratio collapsed below 0.95 causing vertical text overlap.",
    },
    "empty_visible_control": {
        "domain": "typography_content",
        "standard_ref": "WCAG 2.2 SC 2.4.6 / axe cat.name-role-value",
        "default_severity": "high",
        "description": "Visible button, link, or heading renders with completely empty label and no icon/aria-label.",
    },
    # Domain 3: visual_media
    "blank_canvas": {
        "domain": "visual_media",
        "standard_ref": "Nielsen H1 / Visual Integrity",
        "default_severity": "high",
        "description": "Active canvas is blank/cleared or filled with a single flat color.",
    },
    "zero_dim_canvas": {
        "domain": "visual_media",
        "standard_ref": "Nielsen H1 / Visual Integrity",
        "default_severity": "high",
        "description": "Canvas inside visible waveform or timeline container is hidden or zero-dimension.",
    },
    "broken_image": {
        "domain": "visual_media",
        "standard_ref": "axe cat.text-alternatives / Media Integrity",
        "default_severity": "high",
        "description": "Visible <img> element failed to load (complete && naturalWidth === 0).",
    },
    "broken_svg": {
        "domain": "visual_media",
        "standard_ref": "Media Integrity",
        "default_severity": "medium",
        "description": "Visible <svg> icon has zero dimensions or contains no drawable primitives.",
    },
    "low_text_contrast": {
        "domain": "visual_media",
        "standard_ref": "WCAG 2.2 SC 1.4.3 Contrast (Minimum) / axe cat.color",
        "default_severity": "high",
        "description": "Visible text fails WCAG AA contrast (<4.5:1 normal or <3.0:1 large).",
    },
    "near_zero_contrast": {
        "domain": "visual_media",
        "standard_ref": "WCAG 2.2 SC 1.4.3 / axe cat.color",
        "default_severity": "critical",
        "description": "Visible text has near-zero contrast (<1.25:1) against its resolved background.",
    },
    "low_nontext_contrast": {
        "domain": "visual_media",
        "standard_ref": "WCAG 2.2 SC 1.4.11 Non-text Contrast",
        "default_severity": "medium",
        "description": "Active bordered UI control lacks sufficient boundary/fill contrast (<2.0:1).",
    },
    "theme_leak": {
        "domain": "visual_media",
        "standard_ref": "Nielsen H4 Consistency / Dark Mode Integrity",
        "default_severity": "high",
        "description": "Surface background luminance conflicts with active dark/light theme.",
    },
    "invisible_content": {
        "domain": "visual_media",
        "standard_ref": "WCAG 2.2 SC 1.4.3 / Perceivable",
        "default_severity": "critical",
        "description": "Visible text or active control rendered at near-zero opacity (<0.05) or zero font size.",
    },
    # Domain 4: accessibility_wcag
    "missing_accessible_name": {
        "domain": "accessibility_wcag",
        "standard_ref": "WCAG 2.2 SC 4.1.2 / axe cat.name-role-value",
        "default_severity": "high",
        "description": "Interactive control lacks an accessible name (text, aria-label, aria-labelledby, or <label>).",
    },
    "duplicate_dom_id": {
        "domain": "accessibility_wcag",
        "standard_ref": "WCAG 2.2 SC 4.1.1 / axe cat.parsing",
        "default_severity": "high",
        "description": "Multiple DOM elements share the same id attribute.",
    },
    "skipped_heading_level": {
        "domain": "accessibility_wcag",
        "standard_ref": "WCAG 2.2 SC 1.3.1 / axe cat.semantics",
        "default_severity": "medium",
        "description": "Visible heading hierarchy skips levels (e.g. h1 directly to h4).",
    },
    "dangling_aria_ref": {
        "domain": "accessibility_wcag",
        "standard_ref": "WCAG 2.2 SC 4.1.2 / axe cat.aria",
        "default_severity": "high",
        "description": "aria-controls, aria-labelledby, aria-describedby, or label[for] references a missing DOM id.",
    },
    "missing_html_lang": {
        "domain": "accessibility_wcag",
        "standard_ref": "WCAG 2.2 SC 3.1.1 Language of Page / axe cat.language",
        "default_severity": "medium",
        "description": "Root <html> element is missing a valid lang attribute.",
    },
    "invisible_focus_indicator": {
        "domain": "accessibility_wcag",
        "standard_ref": "WCAG 2.2 SC 2.4.7 Focus Visible / axe cat.keyboard",
        "default_severity": "high",
        "description": "Focused interactive element renders with no visible outline, box-shadow, or border highlight.",
    },
    "tiny_tap_target": {
        "domain": "accessibility_wcag",
        "standard_ref": "WCAG 2.2 SC 2.5.8 Target Size (Minimum)",
        "default_severity": "high",
        "description": "Interactive control is smaller than 44x44px (mobile) or 24x24px (desktop).",
    },
    "missing_live_region": {
        "domain": "accessibility_wcag",
        "standard_ref": "WCAG 2.2 SC 4.1.3 Status Messages",
        "default_severity": "medium",
        "description": "Visible error or status message lacks role='alert', role='status', or aria-live.",
    },
    "dialog_missing_escape_close": {
        "domain": "accessibility_wcag",
        "standard_ref": "WCAG 2.2 SC 2.1.2 / Nielsen H3 User Control & Freedom",
        "default_severity": "high",
        "description": "Open dialog blocks Escape dismissal or lacks accessible close affordance.",
    },
    # Domain 5: state_coherence
    "tab_aria_desync": {
        "domain": "state_coherence",
        "standard_ref": "WCAG 2.2 SC 4.1.2 / Nielsen H1",
        "default_severity": "critical",
        "description": "Tab aria-selected state disagrees with its controlled tabpanel inert/visibility state.",
    },
    "ref_badge_desync": {
        "domain": "state_coherence",
        "standard_ref": "Nielsen H1 Visibility of System Status",
        "default_severity": "high",
        "description": "Reference header button shows active '.on' badge while reference info is empty/hidden.",
    },
    "multiple_active_ab_keys": {
        "domain": "state_coherence",
        "standard_ref": "Nielsen H1 / Exclusive Radio State",
        "default_severity": "high",
        "description": "Multiple A/B version keys inside one take card simultaneously report aria-pressed='true'.",
    },
    "orphaned_modal_backdrop": {
        "domain": "state_coherence",
        "standard_ref": "Nielsen H1 / Modal State Hygiene",
        "default_severity": "critical",
        "description": "Full-screen modal backdrop/scrim remains visible after all dialogs are closed.",
    },
    "disabled_looks_enabled": {
        "domain": "state_coherence",
        "standard_ref": "Nielsen H1 / H4 Affordance Consistency",
        "default_severity": "medium",
        "description": "Disabled control has full opacity (>=0.95) and pointer cursor, indistinguishable from enabled.",
    },
    "song_header_mismatch": {
        "domain": "state_coherence",
        "standard_ref": "Nielsen H1 / H4 State Coherence",
        "default_severity": "high",
        "description": "Displayed song heading/title conflicts with the selected <select id='song'> value.",
    },
    # Domain 6: forms_validation
    "placeholder_only_input": {
        "domain": "forms_validation",
        "standard_ref": "WCAG 2.2 SC 3.3.2 Labels or Instructions / axe cat.forms",
        "default_severity": "medium",
        "description": "Visible input relies solely on placeholder text without <label> or aria-label.",
    },
    "submit_stuck_disabled": {
        "domain": "forms_validation",
        "standard_ref": "Nielsen H5 / Form Usability",
        "default_severity": "high",
        "description": "Form submit button remains disabled even though all required inputs are valid and filled.",
    },
    "silent_invalid_submit": {
        "domain": "forms_validation",
        "standard_ref": "WCAG 2.2 SC 3.3.1 Error Identification / Nielsen H9",
        "default_severity": "high",
        "description": "Invalid form submission produced no aria-invalid marker, validation hint, or visible error status.",
    },
    "input_occluded": {
        "domain": "forms_validation",
        "standard_ref": "WCAG 2.2 SC 2.4.11 Focus Not Obscured",
        "default_severity": "critical",
        "description": "Visible form input or textarea is covered by a fixed overlay or banner.",
    },
    "input_wiped_on_error": {
        "domain": "forms_validation",
        "standard_ref": "Nielsen H9 Error Recovery",
        "default_severity": "high",
        "description": "User's input value was unexpectedly cleared when form submission returned an error.",
    },
    # Domain 7: interaction_affordance
    "dead_click": {
        "domain": "interaction_affordance",
        "standard_ref": "Nielsen H1 / Interaction Causality",
        "default_severity": "critical",
        "description": "Clicking an enabled interactive control produced zero DOM, network, state, or pixel effect.",
    },
    "fake_clickable": {
        "domain": "interaction_affordance",
        "standard_ref": "WCAG 2.2 SC 4.1.2 / Nielsen H4",
        "default_severity": "medium",
        "description": "Non-interactive container styled with cursor:pointer lacks ARIA role, tabindex, and click behavior.",
    },
    "broken_link": {
        "domain": "interaction_affordance",
        "standard_ref": "WCAG 2.2 SC 2.4.4 / Navigation Integrity",
        "default_severity": "high",
        "description": "Visible <a> link has an empty, '#' dead anchor, or javascript:void href.",
    },
    "modal_missing_close": {
        "domain": "interaction_affordance",
        "standard_ref": "Nielsen H3 User Control & Freedom",
        "default_severity": "high",
        "description": "Open modal dialog lacks any visible close button.",
    },
    # Domain 8: temporal_motion
    "main_thread_stall": {
        "domain": "temporal_motion",
        "standard_ref": "Chrome Core Web Vitals INP / Long Tasks",
        "default_severity": "critical",
        "description": "Main thread stalled >100ms (longtask) or >150ms rAF freeze.",
    },
    "dropped_frame_burst": {
        "domain": "temporal_motion",
        "standard_ref": "Chrome Frame Pacing / 60Hz Smoothness",
        "default_severity": "high",
        "description": "Sustained dropped frame burst (>25ms frames / elevated p95 frame time).",
    },
    "layout_shift_cls": {
        "domain": "temporal_motion",
        "standard_ref": "Chrome Core Web Vitals CLS",
        "default_severity": "high",
        "description": "Unexpected layout shift (CLS > 0.1 or anchor vertical jump >= 8px).",
    },
    "stagnant_spinner": {
        "domain": "temporal_motion",
        "standard_ref": "Nielsen H1 / Liveness",
        "default_severity": "high",
        "description": "Busy/loading spinner remained stagnant >= 400ms with zero visible progress.",
    },
    "broken_playhead_motion": {
        "domain": "temporal_motion",
        "standard_ref": "DAW Temporal Motion",
        "default_severity": "critical",
        "description": "Playhead is frozen, hidden, out-of-bounds, duplicated, or moving backward during playback.",
    },
    # Domain 9: runtime_resilience
    "uncaught_js_exception": {
        "domain": "runtime_resilience",
        "standard_ref": "Runtime Stability",
        "default_severity": "critical",
        "description": "Uncaught JavaScript exception thrown on window.onerror / Runtime.exceptionThrown.",
    },
    "unhandled_promise_rejection": {
        "domain": "runtime_resilience",
        "standard_ref": "Runtime Stability",
        "default_severity": "critical",
        "description": "Unhandled Promise rejection captured via unhandledrejection.",
    },
    "swallowed_http_error": {
        "domain": "runtime_resilience",
        "standard_ref": "Nielsen H9 Error Visibility",
        "default_severity": "high",
        "description": "HTTP 4xx/5xx or network failure was swallowed with zero visible error status to the user.",
    },
    "dom_node_bloat": {
        "domain": "runtime_resilience",
        "standard_ref": "Browser Memory / DOM Performance",
        "default_severity": "medium",
        "description": "Live DOM exceeds 1500 nodes indicating runaway duplication or unpaginated bloat.",
    },
    "excessive_console_errors": {
        "domain": "runtime_resilience",
        "standard_ref": "Runtime Stability",
        "default_severity": "high",
        "description": "Console emitted repeated runtime errors (>= 3 console.error messages).",
    },
    # Domain 10: daw_audio_ui
    "playhead_player_desync": {
        "domain": "daw_audio_ui",
        "standard_ref": "DAW Transport-Playhead Coherence",
        "default_severity": "critical",
        "description": "Playhead moves while Player reports stopped, or Player reports playing while playhead is frozen.",
    },
    "missing_take_waveform": {
        "domain": "daw_audio_ui",
        "standard_ref": "DAW Waveform Visibility",
        "default_severity": "high",
        "description": "Active take card is missing a rendered waveform canvas inside .wave.",
    },
    "invalid_clip_bars": {
        "domain": "daw_audio_ui",
        "standard_ref": "DAW Bar Range Validity",
        "default_severity": "high",
        "description": "Clip inspector dialog displays NaN, undefined, negative, or inverted bar numbers.",
    },
    "invalid_header_bpm": {
        "domain": "daw_audio_ui",
        "standard_ref": "DAW Tempo Display Validity",
        "default_severity": "high",
        "description": "Header BPM display shows NaN, undefined, zero, or negative tempo.",
    },
}

CATEGORY_TO_DOMAIN: dict[str, str] = {cat: meta["domain"] for cat, meta in TAXONOMY_CATEGORIES.items()}

# ---- Runtime & Probe JS --------------------------------------------------------------------------

INSTALL_RUNTIME_HOOKS_JS = r"""(() => {
  if (window.__zpktTaxRuntime && typeof window.__zpktTaxRuntime.snapshot === "function") {
    return { installed: true, already: true };
  }

  function visibleStatusSignature() {
    const els = document.querySelectorAll('[role="alert"], [role="status"], .reply.bad, .ans.bad, .ssays, #vsays, #nsays, #rsays, #osays, #asays, #wsays');
    const parts = [];
    for (const el of els) {
      if (el.hidden) continue;
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden") continue;
      const txt = (el.textContent || "").trim();
      if (txt) parts.push((el.id || el.className || el.tagName) + ":" + txt.slice(0, 80));
    }
    return parts.join("|");
  }

  const state = {
    js_errors: [],
    promise_rejections: [],
    console_errors: [],
    failed_fetches: [],
    silent_invalid_submits: [],
    wiped_inputs_on_error: [],
    escape_blocked_dialogs: [],
  };

  window.addEventListener("error", (ev) => {
    state.js_errors.push({
      message: String(ev.message || (ev.error && ev.error.message) || "Script error").slice(0, 200),
      source: String(ev.filename || "").slice(0, 120),
      line: ev.lineno || 0,
      ts: Math.round(performance.now()),
    });
    if (state.js_errors.length > 50) state.js_errors.shift();
  });

  window.addEventListener("unhandledrejection", (ev) => {
    const reason = ev.reason;
    const msg = reason && typeof reason === "object" && "message" in reason
      ? String(reason.message)
      : String(reason || "Unhandled rejection");
    state.promise_rejections.push({
      message: msg.slice(0, 200),
      ts: Math.round(performance.now()),
    });
    if (state.promise_rejections.length > 50) state.promise_rejections.shift();
  });

  if (!window.__zpktTaxOrigConsoleError && typeof console !== "undefined" && typeof console.error === "function") {
    window.__zpktTaxOrigConsoleError = console.error.bind(console);
    console.error = function (...args) {
      try {
        const msg = args.map((a) => (typeof a === "string" ? a : String(a))).join(" ").slice(0, 200);
        state.console_errors.push({ message: msg, ts: Math.round(performance.now()) });
        if (state.console_errors.length > 50) state.console_errors.shift();
      } catch (_) {}
      return window.__zpktTaxOrigConsoleError(...args);
    };
  }

  if (!window.__zpktTaxFetchHooked && typeof window.fetch === "function") {
    window.__zpktTaxFetchHooked = true;
    const prevFetch = window.fetch.bind(window);
    window.__zpktTaxOrigFetch = prevFetch;
    window.fetch = function (input, init) {
      const url = typeof input === "string" ? input : (input && input.url ? String(input.url) : "");
      const sigBefore = visibleStatusSignature();
      const t0 = performance.now();
      return prevFetch(input, init).then(
        (resp) => {
          if (resp && resp.status >= 400) {
            state.failed_fetches.push({
              url: url.slice(0, 160),
              status: resp.status,
              sig_before: sigBefore,
              ts: Math.round(t0),
            });
            if (state.failed_fetches.length > 40) state.failed_fetches.shift();
          }
          return resp;
        },
        (err) => {
          state.failed_fetches.push({
            url: url.slice(0, 160),
            status: 0,
            error: String(err && err.message ? err.message : err).slice(0, 140),
            sig_before: sigBefore,
            ts: Math.round(t0),
          });
          if (state.failed_fetches.length > 40) state.failed_fetches.shift();
          throw err;
        }
      );
    };
  }

  if (!window.__zpktTaxXhrHooked && typeof XMLHttpRequest !== "undefined") {
    window.__zpktTaxXhrHooked = true;
    const origOpen = XMLHttpRequest.prototype.open;
    const origSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url, ...rest) {
      this.__zpktUrl = String(url || "");
      return origOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function (...args) {
      const sigBefore = visibleStatusSignature();
      this.addEventListener("loadend", () => {
        if (this.status >= 400 || this.status === 0) {
          state.failed_fetches.push({
            url: String(this.__zpktUrl || "").slice(0, 160),
            status: this.status,
            sig_before: sigBefore,
            ts: Math.round(performance.now()),
          });
        }
      });
      return origSend.apply(this, args);
    };
  }

  // Track form submissions for silent invalid submit & input-wiped-on-error
  document.addEventListener("submit", (ev) => {
    const form = ev.target;
    if (!form || form.tagName !== "FORM") return;
    const formSel = form.id ? `form#${form.id}` : "form";
    const inputs = [...form.querySelectorAll("input:not([type=hidden]):not([type=submit]):not([type=button]), textarea")];
    const beforeVals = inputs.map((el) => ({
      sel: el.id ? `${el.tagName.toLowerCase()}#${el.id}` : el.tagName.toLowerCase(),
      el,
      val: String(el.value || ""),
      invalid: !el.checkValidity(),
    }));
    const sigBefore = visibleStatusSignature();
    const hadInvalid = beforeVals.some((x) => x.invalid);
    setTimeout(() => {
      const sigAfter = visibleStatusSignature();
      const anyAriaInvalid = inputs.some((el) => el.getAttribute("aria-invalid") === "true");
      if (hadInvalid && !anyAriaInvalid && sigAfter === sigBefore) {
        state.silent_invalid_submits.push({
          selector: formSel,
          invalid_fields: beforeVals.filter((x) => x.invalid).map((x) => x.sel),
          ts: Math.round(performance.now()),
        });
      }
      // Check if an error message appeared AND a previously non-empty input was wiped
      const errVisible = sigAfter !== sigBefore && /(error|fail|invalid|bad|cannot|can't|not found|denied|required|rejected)/i.test(sigAfter);
      if (errVisible) {
        for (const item of beforeVals) {
          if (item.val.trim().length > 0 && String(item.el.value || "").trim().length === 0) {
            state.wiped_inputs_on_error.push({
              selector: item.sel,
              form: formSel,
              previous_len: item.val.length,
              status_after: sigAfter.slice(0, 120),
            });
          }
        }
      }
    }, 60);
  }, true);

  window.__zpktTaxRuntime = {
    reset() {
      state.js_errors = [];
      state.promise_rejections = [];
      state.console_errors = [];
      state.failed_fetches = [];
      state.silent_invalid_submits = [];
      state.wiped_inputs_on_error = [];
      state.escape_blocked_dialogs = [];
      return true;
    },
    probeEscape(dialogSelector) {
      const dlg = document.querySelector(dialogSelector || "dialog[open]");
      if (!dlg || !dlg.open) return { tested: false, closed: false };
      const cancelEv = new Event("cancel", { cancelable: true });
      const notCancelled = dlg.dispatchEvent(cancelEv);
      const kdEv = new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true, cancelable: true });
      dlg.dispatchEvent(kdEv);
      const blocked = !notCancelled || kdEv.defaultPrevented;
      if (blocked) {
        state.escape_blocked_dialogs.push({
          selector: dlg.id ? `dialog#${dlg.id}` : "dialog",
          cancel_prevented: !notCancelled,
          keydown_prevented: kdEv.defaultPrevented,
        });
      }
      return { tested: true, blocked, open_after: !!dlg.open };
    },
    snapshot() {
      const sigNow = visibleStatusSignature();
      const fetches = state.failed_fetches.map((f) => ({
        ...f,
        status_visible_now: sigNow.length > 0,
        status_changed: sigNow !== f.sig_before,
        status_sig_now: sigNow.slice(0, 120),
      }));
      return {
        js_errors: state.js_errors.slice(-30),
        promise_rejections: state.promise_rejections.slice(-30),
        console_errors: state.console_errors.slice(-30),
        failed_fetches: fetches.slice(-30),
        silent_invalid_submits: state.silent_invalid_submits.slice(-20),
        wiped_inputs_on_error: state.wiped_inputs_on_error.slice(-20),
        escape_blocked_dialogs: state.escape_blocked_dialogs.slice(-10),
      };
    },
  };

  return { installed: true, already: false };
})()"""


TAXONOMY_PROBE_JS = r"""(() => {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const docEl = document.documentElement;

  const parentIds = new WeakMap();
  let nextParentId = 1;
  function getParentKey(el) {
    const p = el.parentElement;
    if (!p) return "root";
    let key = parentIds.get(p);
    if (!key) {
      key = (p.tagName ? p.tagName.toLowerCase() : "el")
        + (p.id ? "#" + p.id : "")
        + ":" + (nextParentId++);
      parentIds.set(p, key);
    }
    return key;
  }

  function describeEl(el) {
    if (!el || el.nodeType !== 1) return "unknown";
    const tag = el.tagName ? el.tagName.toLowerCase() : "el";
    if (el.id) return tag + "#" + el.id;
    const cls = typeof el.className === "string"
      ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).join(".")
      : "";
    let idx = 0;
    if (el.parentElement) {
      const sibs = [...el.parentElement.children].filter((c) => c.tagName === el.tagName);
      if (sibs.length > 1) idx = sibs.indexOf(el);
    }
    return tag + (cls ? "." + cls : "") + (idx > 0 ? "[" + idx + "]" : "");
  }

  function isHiddenOrInert(el) {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.hidden || cur.hasAttribute("inert")) return true;
      if (cur.tagName === "DIALOG" && !cur.open) return true;
      const cs = getComputedStyle(cur);
      if (cs.display === "none" || cs.visibility === "hidden") return true;
      cur = cur.parentElement;
    }
    return false;
  }

  function effectiveOpacity(el) {
    let op = 1.0;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const v = parseFloat(getComputedStyle(cur).opacity);
      if (!Number.isNaN(v)) op *= v;
      cur = cur.parentElement;
    }
    return Math.round(op * 1000) / 1000;
  }

  function parseRgbaStr(s) {
    const m = String(s || "").match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)/i);
    if (!m) return [0, 0, 0, 0];
    return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
  }

  function composite(fg, bg) {
    const a = fg[3] + bg[3] * (1 - fg[3]);
    if (a <= 0) return [255, 255, 255, 1];
    return [
      (fg[0] * fg[3] + bg[0] * bg[3] * (1 - fg[3])) / a,
      (fg[1] * fg[3] + bg[1] * bg[3] * (1 - fg[3])) / a,
      (fg[2] * fg[3] + bg[2] * bg[3] * (1 - fg[3])) / a,
      a,
    ];
  }

  const themeAttr = docEl.getAttribute("data-theme") || "system";
  const effectiveDark = themeAttr === "dark"
    || (themeAttr !== "light" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);

  function resolveBackground(el, startAtParent = false) {
    const layers = [];
    let cur = startAtParent ? el.parentElement : el;
    while (cur && cur.nodeType === 1) {
      const bg = parseRgbaStr(getComputedStyle(cur).backgroundColor);
      if (bg[3] > 0) layers.push(bg);
      if (bg[3] >= 0.999) break;
      cur = cur.parentElement;
    }
    let acc = effectiveDark ? [18, 18, 18, 1] : [241, 238, 230, 1];
    for (let i = layers.length - 1; i >= 0; i--) {
      acc = composite(layers[i], acc);
    }
    return `rgba(${Math.round(acc[0])}, ${Math.round(acc[1])}, ${Math.round(acc[2])}, ${Math.round(acc[3] * 100) / 100})`;
  }

  function roundRect(r) {
    return {
      x: Math.round(r.x * 100) / 100,
      y: Math.round(r.y * 100) / 100,
      width: Math.round(r.width * 100) / 100,
      height: Math.round(r.height * 100) / 100,
      right: Math.round(r.right * 100) / 100,
      bottom: Math.round(r.bottom * 100) / 100,
    };
  }

  function getAccessibleName(el) {
    const ariaLabel = (el.getAttribute("aria-label") || "").trim();
    if (ariaLabel) return ariaLabel;
    const labelledBy = (el.getAttribute("aria-labelledby") || "").trim();
    if (labelledBy) {
      const parts = labelledBy.split(/\s+/).map((id) => {
        const ref = document.getElementById(id);
        return ref ? (ref.textContent || "").trim() : "";
      }).filter(Boolean);
      if (parts.length) return parts.join(" ");
    }
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl && (lbl.textContent || "").trim()) return (lbl.textContent || "").trim();
    }
    const wrapLabel = el.closest("label");
    if (wrapLabel && (wrapLabel.textContent || "").trim()) return (wrapLabel.textContent || "").trim();
    const title = (el.getAttribute("title") || "").trim();
    if (title) return title;
    if (el.tagName === "INPUT" && (el.type === "submit" || el.type === "button") && el.value) {
      return el.value.trim();
    }
    const txt = (el.innerText || el.textContent || "").trim();
    if (txt) return txt;
    const imgAlt = el.querySelector("img[alt]");
    if (imgAlt && (imgAlt.getAttribute("alt") || "").trim()) return imgAlt.getAttribute("alt").trim();
    return "";
  }

  function hasExplicitLabel(el) {
    if ((el.getAttribute("aria-label") || "").trim()) return true;
    const lb = (el.getAttribute("aria-labelledby") || "").trim();
    if (lb && lb.split(/\s+/).some((id) => !!document.getElementById(id))) return true;
    if (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) return true;
    if (el.closest("label")) return true;
    return false;
  }

  const openNativeDialogs = [...document.querySelectorAll("dialog[open], #tlclip:not([hidden])")].filter((d) => !isHiddenOrInert(d));
  const topOpenDialog = openNativeDialogs.length > 0 ? openNativeDialogs[openNativeDialogs.length - 1] : null;

  function checkOcclusion(el, r) {
    if (r.width <= 0 || r.height <= 0) return "";
    // If a native modal <dialog open> is up, background controls outside it are legitimately behind backdrop
    if (topOpenDialog && !topOpenDialog.contains(el) && el !== topOpenDialog) return "";
    const cx = Math.min(vw - 1, Math.max(1, r.x + r.width / 2));
    const cy = Math.min(vh - 1, Math.max(1, r.y + r.height / 2));
    if (cx < 0 || cy < 0 || cx >= vw || cy >= vh) return "";
    const stack = document.elementsFromPoint(cx, cy);
    if (!stack || !stack.length) return "";
    const top = stack[0];
    if (!top || top === el || el.contains(top) || top.contains(el)) return "";
    // Ignore pointer-events: none decorative overlays only if they don't visually cover with opaque background
    const tcs = getComputedStyle(top);
    if (tcs.pointerEvents === "none") {
      const bg = parseRgbaStr(tcs.backgroundColor);
      if (bg[3] < 0.25 && !(top.textContent || "").trim()) return "";
    }
    return describeEl(top);
  }

  // ---- Domain 1, 4, 5, 6, 7: Interactive Controls ------------------------------------------------
  const interactive = [];
  const interactiveSel = 'button, a, select, input, textarea, [role="tab"], [role="button"]';
  for (const el of document.querySelectorAll(interactiveSel)) {
    if (isHiddenOrInert(el)) continue;
    if (el.tagName === "INPUT" && (el.type || "").toLowerCase() === "hidden") continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const cs = getComputedStyle(el);
    const wrapLabel = (el.tagName === "INPUT" && (el.type === "checkbox" || el.type === "radio"))
      ? el.closest("label")
      : null;
    const labelRect = wrapLabel ? roundRect(wrapLabel.getBoundingClientRect()) : null;
    const disabled = !!el.disabled || el.getAttribute("aria-disabled") === "true";
    const accName = getAccessibleName(el);
    const bTopW = parseFloat(cs.borderTopWidth || "0") || 0;
    const bStyle = cs.borderTopStyle || "none";
    interactive.push({
      selector: describeEl(el),
      tag: el.tagName.toLowerCase(),
      id: el.id || "",
      input_type: el.tagName === "INPUT" ? (el.type || "text").toLowerCase() : "",
      role: el.getAttribute("role") || "",
      class_name: typeof el.className === "string" ? el.className : "",
      text: (el.innerText || el.value || el.getAttribute("aria-label") || "").trim().slice(0, 80),
      accessible_name: accName.slice(0, 80),
      has_accessible_name: accName.length > 0,
      disabled,
      rect: roundRect(r),
      label_rect: labelRect,
      parent_key: getParentKey(el),
      in_top_dialog: topOpenDialog ? topOpenDialog.contains(el) : false,
      z_index: cs.zIndex,
      position: cs.position,
      opacity: effectiveOpacity(el),
      cursor: cs.cursor,
      border_width_px: Math.round(bTopW * 100) / 100,
      border_style: bStyle,
      border_color: cs.borderTopColor,
      background_color: resolveBackground(el, false),
      parent_background_color: resolveBackground(el, true),
      clipped_x: r.right > vw + 1 || r.x < -1,
      clipped_y: r.bottom > vh + 1 || r.y < -1,
      occluded_by: checkOcclusion(el, r),
    });
  }

  // ---- Domain 1: Overflow, Sticky Overlap, Collapsed Containers ----------------------------------
  const overflow_elements = [];
  const layoutSel = "header, header .mid, #tabs, #list, .take, .keys, .keep, footer, #box, #to, dialog[open], #tltop, #tlbar, #tlclip, .hbtn, .key, .to, main, section";
  for (const el of document.querySelectorAll(layoutSel)) {
    if (isHiddenOrInert(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const overflowsRight = r.right > vw + 1;
    const overflowsLeft = r.x < -1;
    const cs = getComputedStyle(el);
    const clipsChildX = (cs.overflowX === "hidden" || cs.overflowX === "clip") && (el.scrollWidth > el.clientWidth + 2);
    if (overflowsRight || overflowsLeft || clipsChildX) {
      overflow_elements.push({
        selector: describeEl(el),
        rect: roundRect(r),
        scroll_width: Math.round(el.scrollWidth * 100) / 100,
        client_width: Math.round(el.clientWidth * 100) / 100,
        overflows_right: overflowsRight,
        overflows_left: overflowsLeft,
        clips_child_x: clipsChildX,
      });
    }
  }

  const sticky_header_overlaps = [];
  if (!topOpenDialog) {
    const fixedBars = [...document.querySelectorAll("header, nav, .sticky, [data-sticky]")]
      .filter((el) => {
        if (isHiddenOrInert(el)) return false;
        const pos = getComputedStyle(el).position;
        return pos === "fixed" || pos === "sticky";
      });
    for (const bar of fixedBars) {
      const br = bar.getBoundingClientRect();
      if (br.height < 8 || br.width < 40) continue;
      for (const item of interactive) {
        if (item.in_top_dialog) continue;
        const ir = item.rect;
        const elNode = item.id ? document.getElementById(item.id) : null;
        if (elNode && bar.contains(elNode)) continue;
        const ow = Math.min(br.right, ir.right) - Math.max(br.x, ir.x);
        const oh = Math.min(br.bottom, ir.bottom) - Math.max(br.y, ir.y);
        if (ow >= 6 && oh >= 6) {
          sticky_header_overlaps.push({
            bar: describeEl(bar),
            target: item.selector,
            overlap_w: Math.round(ow * 100) / 100,
            overlap_h: Math.round(oh * 100) / 100,
          });
        }
      }
    }
  }

  const collapsed_containers = [];
  const containerSel = "#app, header, #tabs, #panes, #list, footer, .take, .wave, #tlrows, dialog[open], #tlclip:not([hidden])";
  for (const el of document.querySelectorAll(containerSel)) {
    if (isHiddenOrInert(el)) continue;
    if (el.children.length === 0 && !(el.textContent || "").trim()) continue;
    const r = el.getBoundingClientRect();
    if (r.height <= 1 || r.width <= 1) {
      collapsed_containers.push({
        selector: describeEl(el),
        rect: roundRect(r),
        child_count: el.children.length,
      });
    }
  }

  // ---- Domain 2: Typography, Select Truncation, Empty Controls -----------------------------------
  const text_elements = [];
  const textSel = "button, a, h1, h2, h3, h4, h5, h6, p, span, small, label, li, dt, dd, .what > div, .said, .reply, .key, .past, #about, #ask, #vsays, #nsays, #rsays, #osays, #asays, #wsays";
  for (const el of document.querySelectorAll(textSel)) {
    if (isHiddenOrInert(el)) continue;
    const rawText = (el.innerText || el.textContent || "").trim();
    if (!rawText) continue;
    if (el.children.length > 0 && (el.tagName === "LI" || el.tagName === "LABEL")) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const cs = getComputedStyle(el);
    const op = effectiveOpacity(el);
    const fontSize = parseFloat(cs.fontSize || "14") || 14;
    const lhRaw = cs.lineHeight;
    const lineHeightPx = lhRaw && lhRaw !== "normal" ? parseFloat(lhRaw) : fontSize * 1.25;
    const overflowHidden = cs.overflowX === "hidden" || cs.overflowX === "clip" || cs.overflow === "hidden";
    const intentionalClip = el.classList.contains("clip") || el.classList.contains("past")
      || (el.tagName === "SPAN" && !!el.closest(".past, .list .key"))
      || (el.tagName === "SMALL" && !!el.closest(".to"));
    const truncatedX = overflowHidden && !intentionalClip && (el.scrollWidth > el.clientWidth + 3);
    const truncatedY = (cs.overflowY === "hidden" || cs.overflowY === "clip") && !intentionalClip && (el.scrollHeight > el.clientHeight + 3);
    text_elements.push({
      selector: describeEl(el),
      tag: el.tagName.toLowerCase(),
      text: rawText.slice(0, 120),
      rect: roundRect(r),
      color: cs.color,
      background_color: resolveBackground(el, false),
      font_size_px: Math.round(fontSize * 100) / 100,
      font_weight: parseInt(cs.fontWeight || "400", 10) || 400,
      line_height_px: Math.round((Number.isFinite(lineHeightPx) ? lineHeightPx : fontSize * 1.25) * 100) / 100,
      opacity: op,
      timeline_micro: Boolean(el.closest(".rg, .ruler")),
      disabled: Boolean(el.disabled || el.closest('[disabled],[aria-disabled="true"]')),
      truncated: truncatedX || truncatedY,
      scroll_width: Math.round(el.scrollWidth * 100) / 100,
      client_width: Math.round(el.clientWidth * 100) / 100,
      scroll_height: Math.round(el.scrollHeight * 100) / 100,
      client_height: Math.round(el.clientHeight * 100) / 100,
    });
  }

  const selects = [];
  const measureCanvas = document.createElement("canvas");
  const measureCtx = measureCanvas.getContext("2d");
  for (const sel of document.querySelectorAll("select")) {
    if (isHiddenOrInert(sel)) continue;
    const r = sel.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const cs = getComputedStyle(sel);
    const opt = sel.options && sel.selectedIndex >= 0 ? sel.options[sel.selectedIndex] : null;
    const selectedText = opt ? (opt.textContent || "").trim() : "";
    let measured = 0;
    if (measureCtx && selectedText) {
      measureCtx.font = `${cs.fontWeight || "400"} ${cs.fontSize || "14px"} ${cs.fontFamily || "sans-serif"}`;
      measured = measureCtx.measureText(selectedText).width;
    }
    const padL = parseFloat(cs.paddingLeft || "0") || 0;
    const padR = parseFloat(cs.paddingRight || "0") || 0;
    const avail = Math.max(0, sel.clientWidth - padL - padR - 14);
    selects.push({
      selector: describeEl(sel),
      id: sel.id || "",
      value: sel.value || "",
      selected_text: selectedText.slice(0, 100),
      measured_text_width: Math.round(measured * 100) / 100,
      available_width: Math.round(avail * 100) / 100,
      options_count: sel.options ? sel.options.length : 0,
    });
  }

  const empty_controls = [];
  for (const el of document.querySelectorAll("button, a, h1, h2, h3, h4, h5, h6")) {
    if (isHiddenOrInert(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const txt = (el.innerText || el.textContent || "").trim();
    const hasSvg = !!el.querySelector("svg");
    const hasImg = !!el.querySelector("img");
    const acc = getAccessibleName(el);
    if (!txt && !hasSvg && !hasImg && !acc) {
      empty_controls.push({
        selector: describeEl(el),
        tag: el.tagName.toLowerCase(),
        rect: roundRect(r),
      });
    }
  }

  // ---- Domain 3: Visual & Media (Canvases, Images, SVGs, Theme) ----------------------------------
  const canvases = [];
  for (const c of document.querySelectorAll("canvas")) {
    const parentWave = c.closest(".wave, #tlrows, #tlclip");
    const parentHidden = parentWave ? isHiddenOrInert(parentWave) : isHiddenOrInert(c);
    if (parentHidden) continue;
    const selfCs = getComputedStyle(c);
    const selfHidden = c.hidden || selfCs.display === "none" || selfCs.visibility === "hidden" || effectiveOpacity(c) < 0.05;
    const r = c.getBoundingClientRect();
    const takeCard = c.closest(".take");
    const playBtn = takeCard ? takeCard.querySelector(".play") : null;
    const takePlayEnabled = !!(playBtn && !playBtn.disabled);
    const takeHasKeys = !!(takeCard && takeCard.querySelector(".keys:not([hidden]) .key"));
    let nonEmpty = -1;
    let uniqueColors = 0;
    try {
      const w = Math.min(c.width || 0, 128);
      const h = Math.min(c.height || 0, 64);
      if (w > 0 && h > 0) {
        const ctx = c.getContext("2d");
        if (ctx) {
          const data = ctx.getImageData(0, 0, w, h).data;
          let count = 0;
          const seen = new Set();
          for (let i = 0; i < data.length; i += 16) {
            const a = data[i + 3];
            if (a > 0) {
              count += 1;
              if (seen.size < 8) {
                seen.add(`${data[i]},${data[i + 1]},${data[i + 2]},${a}`);
              }
            }
          }
          nonEmpty = count;
          uniqueColors = seen.size;
        }
      } else {
        nonEmpty = 0;
      }
    } catch (_) {}
    canvases.push({
      selector: describeEl(c),
      in_wave: !!c.closest(".wave"),
      in_timeline: !!c.closest("#tlrows, #tlclip"),
      in_active_take: !!(takeCard && (takePlayEnabled || takeHasKeys)),
      take_play_enabled: takePlayEnabled,
      take_has_keys: takeHasKeys,
      hidden_self: selfHidden,
      rect: roundRect(r),
      pixel_width: c.width || 0,
      pixel_height: c.height || 0,
      non_empty_samples: nonEmpty,
      unique_colors: uniqueColors,
    });
  }

  const images = [];
  for (const img of document.querySelectorAll("img")) {
    if (isHiddenOrInert(img)) continue;
    const r = img.getBoundingClientRect();
    images.push({
      selector: describeEl(img),
      src: (img.getAttribute("src") || "").slice(0, 120),
      alt: img.getAttribute("alt"),
      complete: !!img.complete,
      natural_width: img.naturalWidth || 0,
      natural_height: img.naturalHeight || 0,
      rect: roundRect(r),
    });
  }

  const svgs = [];
  for (const svg of document.querySelectorAll("svg")) {
    if (isHiddenOrInert(svg)) continue;
    const r = svg.getBoundingClientRect();
    const drawable = svg.querySelector("path, circle, rect, line, polyline, polygon, ellipse, text, use");
    svgs.push({
      selector: describeEl(svg),
      rect: roundRect(r),
      child_count: svg.children.length,
      has_drawable: !!drawable,
    });
  }

  const theme_surfaces = [];
  for (const sel of ["body", "header", "footer", ".take", "dialog[open]", "#in", "#tlclip:not([hidden])"]) {
    const el = document.querySelector(sel);
    if (!el || isHiddenOrInert(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const cs = getComputedStyle(el);
    theme_surfaces.push({
      selector: describeEl(el),
      background_color: resolveBackground(el, false),
      color: cs.color,
    });
  }

  // ---- Domain 4: Accessibility & WCAG ------------------------------------------------------------
  const idCounts = new Map();
  for (const el of document.querySelectorAll("[id]")) {
    if (!el.id) continue;
    idCounts.set(el.id, (idCounts.get(el.id) || 0) + 1);
  }
  const duplicate_ids = [];
  for (const [id, count] of idCounts.entries()) {
    if (count > 1) duplicate_ids.push({ id, count });
  }

  const headings = [];
  for (const h of document.querySelectorAll("h1, h2, h3, h4, h5, h6")) {
    if (isHiddenOrInert(h)) continue;
    const r = h.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    headings.push({
      selector: describeEl(h),
      level: parseInt(h.tagName.slice(1), 10) || 1,
      text: (h.textContent || "").trim().slice(0, 80),
    });
  }

  const dangling_refs = [];
  for (const el of document.querySelectorAll("[aria-controls], [aria-labelledby], [aria-describedby], label[for]")) {
    if (isHiddenOrInert(el)) continue;
    for (const attr of ["aria-controls", "aria-labelledby", "aria-describedby", "for"]) {
      const val = (el.getAttribute(attr) || "").trim();
      if (!val) continue;
      for (const refId of val.split(/\s+/)) {
        if (!document.getElementById(refId)) {
          dangling_refs.push({ selector: describeEl(el), attr, missing_id: refId });
        }
      }
    }
  }

  // Focus indicator probe: check real :focus-visible elements AND stylesheets suppressing focus outlines
  const focus_probe = { tested: false, selector: "", outline_style: "", outline_width_px: 0, visual_change: true };
  try {
    let suppressedByCss = false;
    for (const sheet of document.styleSheets) {
      let rules;
      try { rules = sheet.cssRules; } catch (_) { continue; }
      if (!rules) continue;
      for (const rule of rules) {
        const sel = String(rule.selectorText || "");
        if (/:focus(-visible)?\b/i.test(sel) && !/^\s*dialog\s*:focus/i.test(sel) && rule.style) {
          const os = (rule.style.outlineStyle || "").toLowerCase();
          const ow = (rule.style.outlineWidth || "").toLowerCase();
          const o = (rule.style.outline || "").toLowerCase();
          const bs = (rule.style.boxShadow || "").toLowerCase();
          if ((os === "none" || ow === "0px" || o === "none" || o === "0") && (!bs || bs === "none")) {
            suppressedByCss = true;
            break;
          }
        }
      }
      if (suppressedByCss) break;
    }
    const prevActive = document.activeElement;
    if (suppressedByCss) {
      const target = (prevActive && prevActive !== document.body && prevActive !== docEl && !isHiddenOrInert(prevActive))
        ? prevActive
        : document.querySelector('textarea, input, button');
      focus_probe.tested = true;
      focus_probe.selector = target ? describeEl(target) : ":focus-visible";
      focus_probe.outline_style = "none";
      focus_probe.outline_width_px = 0;
      focus_probe.visual_change = false;
    } else if (prevActive && prevActive !== document.body && prevActive !== docEl && prevActive.tagName !== "DIALOG" && !isHiddenOrInert(prevActive) && prevActive.matches(":focus-visible")) {
      const csAfter = getComputedStyle(prevActive);
      const outW = parseFloat(csAfter.outlineWidth || "0") || 0;
      const hasOutline = csAfter.outlineStyle !== "none" && outW > 0;
      const hasShadow = csAfter.boxShadow && csAfter.boxShadow !== "none";
      focus_probe.tested = true;
      focus_probe.selector = describeEl(prevActive);
      focus_probe.outline_style = csAfter.outlineStyle;
      focus_probe.outline_width_px = Math.round(outW * 100) / 100;
      focus_probe.visual_change = hasOutline || hasShadow;
    }
  } catch (_) {}

  const error_regions_missing_live = [];
  for (const el of document.querySelectorAll('.bad, .error, .err, [data-error="true"], .alert-msg')) {
    if (isHiddenOrInert(el)) continue;
    const txt = (el.textContent || "").trim();
    if (!txt) continue;
    const role = (el.getAttribute("role") || "").toLowerCase();
    const ariaLive = (el.getAttribute("aria-live") || "").toLowerCase();
    const hasAncestorLive = !!el.closest('[role="alert"], [role="status"], [aria-live="polite"], [aria-live="assertive"]');
    if (!hasAncestorLive && role !== "alert" && role !== "status" && ariaLive !== "polite" && ariaLive !== "assertive") {
      error_regions_missing_live.push({
        selector: describeEl(el),
        text: txt.slice(0, 80),
      });
    }
  }

  const open_dialogs = [];
  for (const dlg of document.querySelectorAll("dialog[open], #tlclip:not([hidden])")) {
    if (isHiddenOrInert(dlg)) continue;
    const r = dlg.getBoundingClientRect();
    const closeCandidates = [...dlg.querySelectorAll('button.xclose, button[aria-label*="Close" i], button[aria-label*="Dismiss" i], button.hk, button')]
      .filter((b) => {
        if (isHiddenOrInert(b)) return false;
        const br = b.getBoundingClientRect();
        if (br.width <= 0 || br.height <= 0) return false;
        const lbl = (b.getAttribute("aria-label") || b.textContent || "").trim();
        return b.classList.contains("xclose")
          || b.classList.contains("hk")
          || /^(✕|×|x|close|done|cancel)$/i.test(lbl)
          || /close/i.test(lbl);
      });
    let closeOccluded = "";
    if (closeCandidates.length > 0) {
      closeOccluded = checkOcclusion(closeCandidates[0], closeCandidates[0].getBoundingClientRect());
    }
    const dlgOccluded = checkOcclusion(dlg, r);
    // Test if Escape cancel event is prevented on native <dialog>
    let escapeBlocked = false;
    if (dlg.tagName === "DIALOG") {
      const cancelEv = new Event("cancel", { cancelable: true });
      const allowed = dlg.dispatchEvent(cancelEv);
      if (!allowed) escapeBlocked = true;
    }
    open_dialogs.push({
      selector: describeEl(dlg),
      tag: dlg.tagName.toLowerCase(),
      rect: roundRect(r),
      has_close_button: closeCandidates.length > 0,
      close_button_occluded: closeOccluded,
      occluded_by: dlgOccluded,
      clipped_x: r.right > vw + 1 || r.x < -1,
      clipped_y: r.bottom > vh + 1 || r.y < -1,
      escape_blocked: escapeBlocked,
    });
  }

  // ---- Domain 5: State Coherence -----------------------------------------------------------------
  const tabs = [];
  for (const tab of document.querySelectorAll('[role="tab"]')) {
    if (isHiddenOrInert(tab)) continue;
    const ctrlId = tab.getAttribute("aria-controls") || "";
    const pane = ctrlId ? document.getElementById(ctrlId) : null;
    tabs.push({
      selector: describeEl(tab),
      aria_selected: tab.getAttribute("aria-selected") === "true",
      aria_controls: ctrlId,
      pane_exists: !!pane,
      pane_inert: pane ? pane.hasAttribute("inert") : false,
      pane_visible: pane ? !isHiddenOrInert(pane) : false,
    });
  }

  const refBtn = document.getElementById("ref-btn");
  const refDlg = document.getElementById("reference");
  const rinfo = document.getElementById("rinfo");
  const rname = document.getElementById("rname");
  const ref_state = {
    btn_on: !!(refBtn && refBtn.classList.contains("on")),
    dialog_open: !!(refDlg && refDlg.open),
    rinfo_hidden: !!(rinfo && rinfo.hidden),
    rname_text: rname ? (rname.textContent || "").trim() : "",
  };

  const take_keys_state = [];
  for (const take of document.querySelectorAll("#list .take")) {
    if (isHiddenOrInert(take)) continue;
    const keysBox = take.querySelector(".keys");
    if (!keysBox || isHiddenOrInert(keysBox)) continue;
    const keys = [...keysBox.querySelectorAll(".key")].filter((k) => !isHiddenOrInert(k));
    const pressed = keys.filter((k) => k.getAttribute("aria-pressed") === "true");
    take_keys_state.push({
      selector: describeEl(take),
      key_count: keys.length,
      pressed_count: pressed.length,
      pressed_selectors: pressed.map((k) => describeEl(k)),
    });
  }

  const ghost_backdrops = [];
  if (open_dialogs.length === 0) {
    for (const el of document.querySelectorAll('div, section, aside')) {
      if (el.id === "app" || el.id === "panes" || el.id === "chat" || el.id === "whole") continue;
      if (isHiddenOrInert(el)) continue;
      const cs = getComputedStyle(el);
      if (cs.position !== "fixed" && cs.position !== "absolute") continue;
      const r = el.getBoundingClientRect();
      if (r.width >= vw * 0.8 && r.height >= vh * 0.8) {
        const bg = parseRgbaStr(cs.backgroundColor);
        const op = effectiveOpacity(el);
        if (bg[3] * op >= 0.15 && (el.children.length === 0 || /backdrop|scrim|overlay|modal-mask/i.test(el.className + " " + el.id))) {
          ghost_backdrops.push({
            selector: describeEl(el),
            rect: roundRect(r),
            background_color: cs.backgroundColor,
            z_index: cs.zIndex,
          });
        }
      }
    }
  }

  const songSel = document.getElementById("song");
  const songTitleBadge = document.querySelector("[data-song-name], .song-title, #song-title");
  const song_sync = {
    select_value: songSel ? songSel.value : "",
    select_text: songSel && songSel.selectedIndex >= 0 ? (songSel.options[songSel.selectedIndex]?.textContent || "").trim() : "",
    title_badge_text: songTitleBadge && !isHiddenOrInert(songTitleBadge)
      ? (songTitleBadge.getAttribute("data-song-name") || songTitleBadge.textContent || "").trim()
      : "",
    title_badge_selector: songTitleBadge ? describeEl(songTitleBadge) : "",
  };

  // ---- Domain 6: Forms & Validation --------------------------------------------------------------
  const form_inputs = [];
  for (const inp of document.querySelectorAll('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not([type="submit"]):not([type="button"]), textarea')) {
    if (isHiddenOrInert(inp)) continue;
    const r = inp.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    form_inputs.push({
      selector: describeEl(inp),
      tag: inp.tagName.toLowerCase(),
      placeholder: (inp.getAttribute("placeholder") || "").trim(),
      has_label: hasExplicitLabel(inp),
      value_len: String(inp.value || "").length,
      required: !!inp.required,
      valid: typeof inp.checkValidity === "function" ? inp.checkValidity() : true,
      aria_invalid: inp.getAttribute("aria-invalid") === "true",
      occluded_by: checkOcclusion(inp, r),
    });
  }

  const forms = [];
  for (const form of document.querySelectorAll("form")) {
    if (isHiddenOrInert(form)) continue;
    const r = form.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const fields = [...form.querySelectorAll("input:not([type=hidden]):not([type=submit]):not([type=button]), textarea, select")]
      .filter((f) => !isHiddenOrInert(f));
    const requiredFields = fields.filter((f) => f.required);
    const allReqFilled = requiredFields.length > 0 && requiredFields.every((f) => String(f.value || "").trim().length > 0);
    const allValid = typeof form.checkValidity === "function" ? form.checkValidity() : true;
    const submitBtn = form.querySelector('button[type="submit"], input[type="submit"]');
    const busyNearby = !!(form.parentElement && form.parentElement.querySelector(".busy, .thinks")
      || (form.parentElement && /(saving|creating|measuring|loading)/i.test(form.parentElement.textContent || "")));
    forms.push({
      selector: describeEl(form),
      all_required_filled: allReqFilled,
      all_valid: allValid,
      submit_selector: submitBtn ? describeEl(submitBtn) : "",
      submit_disabled: submitBtn ? !!submitBtn.disabled : false,
      busy_nearby: busyNearby,
    });
  }

  // ---- Domain 7: Affordance (Fake Clickables & Broken Links) -------------------------------------
  const INTERACTIVE_ROLES = new Set(["button", "link", "tab", "menuitem", "checkbox", "radio", "switch", "option", "slider", "textbox", "combobox"]);
  const fake_clickables = [];
  for (const el of document.querySelectorAll("div, span, p, li, section, article")) {
    if (isHiddenOrInert(el)) continue;
    if (el.closest("button, a, label, [role=button], [role=tab], [role=link]")) continue;
    if (el.classList.contains("wave") || el.classList.contains("asks") || el.classList.contains("rg") || el.classList.contains("clip") || el.classList.contains("tr") || el.classList.contains("tx")) continue;
    const cs = getComputedStyle(el);
    if (cs.cursor !== "pointer") continue;
    const role = (el.getAttribute("role") || "").trim().toLowerCase();
    const tabindex = el.getAttribute("tabindex");
    const hasHandler = typeof el.onclick === "function";
    if (!INTERACTIVE_ROLES.has(role) && tabindex === null && !hasHandler) {
      const r = el.getBoundingClientRect();
      if (r.width >= 16 && r.height >= 16) {
        fake_clickables.push({
          selector: describeEl(el),
          text: (el.textContent || "").trim().slice(0, 60),
          rect: roundRect(r),
        });
      }
    }
  }

  const links = [];
  for (const a of document.querySelectorAll("a")) {
    if (isHiddenOrInert(a)) continue;
    const r = a.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    links.push({
      selector: describeEl(a),
      raw_href: (a.getAttribute("href") ?? "").trim(),
      href: a.href || "",
      text: (a.textContent || "").trim().slice(0, 60),
    });
  }

  // ---- Domain 10: DAW Audio-UI Invariants --------------------------------------------------------
  const aboutEl = document.getElementById("about");
  const headerBpmText = aboutEl ? (aboutEl.textContent || "").trim() : "";
  const tlclipEl = document.getElementById("tlclip");
  const clipDialogText = (tlclipEl && !isHiddenOrInert(tlclipEl)) ? (tlclipEl.innerText || tlclipEl.textContent || "").trim().slice(0, 300) : "";

  const active_takes = [];
  for (const take of document.querySelectorAll("#list .take")) {
    if (isHiddenOrInert(take)) continue;
    const waveEl = take.querySelector(".wave");
    const waveVisible = !!(waveEl && !isHiddenOrInert(waveEl));
    const cv = waveEl ? waveEl.querySelector("canvas") : null;
    const playBtn = take.querySelector(".play");
    const hasKeys = !!take.querySelector(".keys:not([hidden]) .key");
    const playEnabled = !!(playBtn && !playBtn.disabled);
    active_takes.push({
      selector: describeEl(take),
      has_keys: hasKeys,
      play_enabled: playEnabled,
      wave_visible: waveVisible,
      has_canvas: !!cv,
    });
  }

  const headEl = document.querySelector("#list .take .head") || document.getElementById("tlhead");
  const player = typeof Player !== "undefined" ? {
    playing: !!Player.playing,
    wanted: !!Player.wanted,
    pos: Number(Player.position ? Player.position() : 0),
  } : null;

  const runtimeSnap = window.__zpktTaxRuntime && typeof window.__zpktTaxRuntime.snapshot === "function"
    ? window.__zpktTaxRuntime.snapshot()
    : null;

  return {
    viewport: {
      width: vw,
      height: vh,
      scrollWidth: docEl.scrollWidth,
      scrollHeight: docEl.scrollHeight,
      devicePixelRatio: window.devicePixelRatio || 1,
    },
    theme: {
      attr: themeAttr,
      effective_dark: effectiveDark,
    },
    html_lang: (docEl.getAttribute("lang") || "").trim(),
    dom_node_count: document.getElementsByTagName("*").length,
    interactive,
    overflow_elements,
    sticky_header_overlaps,
    collapsed_containers,
    text_elements: text_elements.slice(0, 160),
    selects,
    empty_controls,
    canvases,
    images,
    svgs,
    theme_surfaces,
    accessibility: {
      duplicate_ids,
      headings,
      dangling_refs,
      focus_probe,
      error_regions_missing_live,
      open_dialogs,
    },
    state_coherence: {
      tabs,
      ref_state,
      take_keys_state,
      ghost_backdrops,
      song_sync,
    },
    forms: {
      inputs: form_inputs,
      forms,
    },
    affordance: {
      fake_clickables: fake_clickables.slice(0, 20),
      links,
    },
    daw_audio: {
      header_bpm_text: headerBpmText,
      clip_dialog_text: clipDialogText,
      active_takes,
      player,
      playhead: headEl ? {
        selector: describeEl(headEl),
        visible: !isHiddenOrInert(headEl),
        rect: roundRect(headEl.getBoundingClientRect()),
        transform: getComputedStyle(headEl).transform,
      } : null,
    },
    runtime: runtimeSnap,
  };
})()"""


# ---- Dataclasses & Thresholds --------------------------------------------------------------------


@dataclass
class TaxonomyThresholds:
    """Configurable thresholds for the 10-domain taxonomy oracle engine."""

    mobile_max_viewport_width: float = 600.0
    mobile_min_tap_px: float = 44.0
    desktop_min_tap_px: float = 24.0
    overflow_tolerance_px: float = 1.0
    min_overlap_px: float = 2.0
    min_overlap_area_px2: float = 4.0
    min_font_size_px: float = 10.0
    min_line_height_ratio: float = 0.95
    min_contrast_normal: float = 4.5
    min_contrast_large: float = 3.0
    near_zero_contrast_ratio: float = 1.25
    min_nontext_contrast: float = 2.0
    min_visible_opacity: float = 0.05
    select_truncation_tolerance_px: float = 10.0
    max_longtask_ms: float = 100.0
    max_raf_freeze_ms: float = 150.0
    max_dropped_frames_burst: int = 8
    max_p95_frame_ms: float = 40.0
    max_cls: float = 0.1
    min_anchor_jump_px: float = 8.0
    stagnant_busy_min_ms: float = 400.0
    playhead_min_displacement_px: float = 1.0
    unresponsive_max_pixel_diff_pct: float = 0.05
    max_dom_nodes: int = 1500
    max_console_errors: int = 3


@dataclass
class TaxonomyFinding:
    """One deterministic finding mapped to the 10-domain taxonomy."""

    domain: str
    category: str
    severity: str
    standard_ref: str
    selector: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaxonomyAuditResult:
    """Aggregated 10-domain audit output."""

    passed: bool
    defect_detected: bool
    score: float
    counts_by_domain: dict[str, int]
    counts_by_category: dict[str, int]
    counts_by_severity: dict[str, int]
    findings: list[TaxonomyFinding]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "defect_detected": self.defect_detected,
            "score": self.score,
            "counts_by_domain": dict(self.counts_by_domain),
            "counts_by_category": dict(self.counts_by_category),
            "counts_by_severity": dict(self.counts_by_severity),
            "findings": [f.to_dict() for f in self.findings],
        }


def _finding(
    category: str,
    selector: str,
    message: str,
    *,
    severity: str | None = None,
    details: dict[str, Any] | None = None,
) -> TaxonomyFinding:
    meta = TAXONOMY_CATEGORIES[category]
    return TaxonomyFinding(
        domain=meta["domain"],
        category=category,
        severity=severity or meta["default_severity"],
        standard_ref=meta["standard_ref"],
        selector=selector,
        message=message,
        details=details or {},
    )


def _rect_intersection(a: dict[str, Any], b: dict[str, Any]) -> tuple[float, float, float]:
    ax1, ay1 = float(a.get("x", 0.0)), float(a.get("y", 0.0))
    ax2 = float(a.get("right", ax1 + float(a.get("width", 0.0))))
    ay2 = float(a.get("bottom", ay1 + float(a.get("height", 0.0))))
    bx1, by1 = float(b.get("x", 0.0)), float(b.get("y", 0.0))
    bx2 = float(b.get("right", bx1 + float(b.get("width", 0.0))))
    by2 = float(b.get("bottom", by1 + float(b.get("height", 0.0))))
    ow = min(ax2, bx2) - max(ax1, bx1)
    oh = min(ay2, by2) - max(ay1, by1)
    if ow <= 0.0 or oh <= 0.0:
        return (0.0, 0.0, 0.0)
    return (ow, oh, ow * oh)


# ---- Domain 1: layout_geometry -------------------------------------------------------------------


def evaluate_layout_geometry(
    snapshot: dict[str, Any],
    cfg: TaxonomyThresholds,
) -> list[TaxonomyFinding]:
    findings: list[TaxonomyFinding] = []
    viewport = snapshot.get("viewport") or {}
    vw = float(viewport.get("width", 430.0))
    vh = float(viewport.get("height", 932.0))
    scroll_w = float(viewport.get("scrollWidth", vw))

    # 1.1 Horizontal overflow
    if scroll_w > vw + cfg.overflow_tolerance_px:
        excess = round(scroll_w - vw, 2)
        findings.append(
            _finding(
                "horizontal_overflow",
                "document.documentElement",
                f"Document scrollWidth ({scroll_w:.1f}px) exceeds viewport ({vw:.1f}px) by {excess:.1f}px",
                severity="critical" if excess >= 16.0 else "high",
                details={"scrollWidth": scroll_w, "innerWidth": vw, "excess_px": excess},
            )
        )

    for el in snapshot.get("overflow_elements") or []:
        sel = str(el.get("selector") or "element")
        rect = el.get("rect") or {}
        right = float(rect.get("right", float(rect.get("x", 0.0)) + float(rect.get("width", 0.0))))
        left = float(rect.get("x", 0.0))
        excess = max(
            right - vw,
            -left,
            float(el.get("scroll_width", 0.0)) - float(el.get("client_width", 0.0)),
            0.0,
        )
        if excess > cfg.overflow_tolerance_px or el.get("clips_child_x"):
            findings.append(
                _finding(
                    "horizontal_overflow",
                    sel,
                    f"Element {sel} overflows/clips horizontally by {excess:.1f}px",
                    severity="high" if excess >= 10.0 else "medium",
                    details={"excess_px": round(excess, 2), "rect": rect},
                )
            )

    # 1.2 Sibling overlap
    interactive = list(snapshot.get("interactive") or [])
    by_parent: dict[str, list[dict[str, Any]]] = {}
    for item in interactive:
        pkey = str(item.get("parent_key") or "")
        if pkey:
            by_parent.setdefault(pkey, []).append(item)

    for _pkey, siblings in by_parent.items():
        for i in range(len(siblings)):
            a = siblings[i]
            ra = a.get("rect") or {}
            area_a = float(ra.get("width", 0.0)) * float(ra.get("height", 0.0))
            if area_a <= 0.0:
                continue
            for j in range(i + 1, len(siblings)):
                b = siblings[j]
                rb = b.get("rect") or {}
                area_b = float(rb.get("width", 0.0)) * float(rb.get("height", 0.0))
                if area_b <= 0.0:
                    continue
                ow, oh, area = _rect_intersection(ra, rb)
                if ow >= cfg.min_overlap_px and oh >= cfg.min_overlap_px and area >= cfg.min_overlap_area_px2:
                    ratio = area / min(area_a, area_b)
                    sel_a = str(a.get("selector") or "a")
                    sel_b = str(b.get("selector") or "b")
                    findings.append(
                        _finding(
                            "sibling_overlap",
                            f"{sel_a} <> {sel_b}",
                            f"Sibling controls {sel_a} and {sel_b} overlap by {ow:.1f}x{oh:.1f}px ({ratio * 100:.0f}%)",
                            severity="critical" if ratio >= 0.35 else "high",
                            details={"overlap_w": round(ow, 2), "overlap_h": round(oh, 2), "ratio": round(ratio, 3)},
                        )
                    )

    # 1.3 Viewport clipping & 1.4 Z-index occlusion on interactive controls and open dialogs
    for item in interactive:
        sel = str(item.get("selector") or "control")
        rect = item.get("rect") or {}
        if bool(item.get("clipped_x")) or bool(item.get("clipped_y")):
            findings.append(
                _finding(
                    "viewport_clipping",
                    sel,
                    f"Interactive control {sel} is clipped outside viewport ({vw:.0f}x{vh:.0f})",
                    details={"rect": rect, "clipped_x": item.get("clipped_x"), "clipped_y": item.get("clipped_y")},
                )
            )
        occ = str(item.get("occluded_by") or "").strip()
        if occ:
            findings.append(
                _finding(
                    "zindex_occlusion",
                    sel,
                    f"Interactive control {sel} is occluded at its center by {occ}",
                    details={"occluded_by": occ, "rect": rect},
                )
            )

    a11y = snapshot.get("accessibility") or {}
    for dlg in a11y.get("open_dialogs") or []:
        sel = str(dlg.get("selector") or "dialog")
        if bool(dlg.get("clipped_x")) or bool(dlg.get("clipped_y")):
            findings.append(
                _finding(
                    "viewport_clipping",
                    sel,
                    f"Open dialog {sel} extends outside viewport ({vw:.0f}x{vh:.0f})",
                    details={"rect": dlg.get("rect")},
                )
            )
        occ = str(dlg.get("occluded_by") or "").strip()
        if occ:
            findings.append(
                _finding(
                    "zindex_occlusion",
                    sel,
                    f"Open dialog {sel} is occluded by {occ}",
                    details={"occluded_by": occ},
                )
            )
        close_occ = str(dlg.get("close_button_occluded") or "").strip()
        if close_occ:
            findings.append(
                _finding(
                    "zindex_occlusion",
                    f"{sel} .xclose",
                    f"Close button in {sel} is occluded by {close_occ}",
                    details={"occluded_by": close_occ},
                )
            )

    # 1.5 Sticky / fixed header overlap
    for ov in snapshot.get("sticky_header_overlaps") or []:
        bar = str(ov.get("bar") or "header")
        target = str(ov.get("target") or "control")
        findings.append(
            _finding(
                "sticky_header_overlap",
                f"{bar} -> {target}",
                f"Sticky/fixed bar {bar} overlaps interactive control {target} by {ov.get('overlap_w', 0)}x{ov.get('overlap_h', 0)}px",
                details=dict(ov),
            )
        )

    # 1.6 Collapsed zero-height visible containers
    for col in snapshot.get("collapsed_containers") or []:
        sel = str(col.get("selector") or "container")
        rect = col.get("rect") or {}
        findings.append(
            _finding(
                "collapsed_container",
                sel,
                f"Visible container {sel} collapsed to {rect.get('width', 0)}x{rect.get('height', 0)}px",
                details=dict(col),
            )
        )

    return findings


# ---- Domain 2: typography_content ----------------------------------------------------------------

_TEMPLATE_LEAK_RE = re.compile(
    r"(?:\bundefined\b|\bNaN\b|\[object Object\]|\{\{[^}]*\}\}|\bERR_[A-Z0-9_]+\b|(?<!\w)null(?!\w))"
)


def evaluate_typography_content(
    snapshot: dict[str, Any],
    cfg: TaxonomyThresholds,
) -> list[TaxonomyFinding]:
    findings: list[TaxonomyFinding] = []

    for item in snapshot.get("text_elements") or []:
        sel = str(item.get("selector") or "text")
        text = str(item.get("text") or "").strip()
        if not text:
            continue

        # 2.1 Text truncation
        if bool(item.get("truncated")):
            sw = float(item.get("scroll_width", 0.0))
            cw = float(item.get("client_width", 0.0))
            findings.append(
                _finding(
                    "text_truncation",
                    sel,
                    f"Text in {sel} ({text[:32]!r}) is truncated/clipped ({sw:.0f}px > {cw:.0f}px)",
                    severity="high" if (sw - cw) >= 40.0 else "medium",
                    details={"scroll_width": sw, "client_width": cw, "text": text[:60]},
                )
            )

        # 2.3 Raw template / debug leak
        m = _TEMPLATE_LEAK_RE.search(text)
        if m:
            findings.append(
                _finding(
                    "raw_template_leak",
                    sel,
                    f"Raw template/debug token {m.group(0)!r} leaked in visible text of {sel}",
                    details={"token": m.group(0), "text": text[:80]},
                )
            )

        # 2.4 Micro-font (< 10px; 9px clip-block headers inside DAW timeline tracks are exempt)
        font_size = float(item.get("font_size_px", 14.0))
        min_font = 8.0 if item.get("timeline_micro") else cfg.min_font_size_px
        if 1.0 <= font_size < min_font:
            findings.append(
                _finding(
                    "micro_font",
                    sel,
                    f"Text in {sel} uses unreadable micro-font ({font_size:.1f}px < {cfg.min_font_size_px:.0f}px)",
                    severity="high" if font_size < 8.0 else "medium",
                    details={"font_size_px": font_size, "text": text[:60]},
                )
            )

        # 2.5 Collapsed line-height (< 0.95)
        lh = float(item.get("line_height_px", font_size * 1.25))
        if font_size >= 6.0 and lh > 0.0 and (lh / font_size) < cfg.min_line_height_ratio:
            ratio = round(lh / font_size, 3)
            findings.append(
                _finding(
                    "collapsed_line_height",
                    sel,
                    f"Line-height collapsed in {sel} ({lh:.1f}px / {font_size:.1f}px = {ratio:.2f} < {cfg.min_line_height_ratio})",
                    details={"line_height_px": lh, "font_size_px": font_size, "ratio": ratio},
                )
            )

    # 2.2 <select> label truncation
    for sel_el in snapshot.get("selects") or []:
        sel = str(sel_el.get("selector") or "select")
        measured = float(sel_el.get("measured_text_width", 0.0))
        avail = float(sel_el.get("available_width", 0.0))
        if avail > 0.0 and measured > avail + cfg.select_truncation_tolerance_px:
            findings.append(
                _finding(
                    "select_label_truncation",
                    sel,
                    f"Selected label {sel_el.get('selected_text', '')[:32]!r} in {sel} overflows ({measured:.0f}px > {avail:.0f}px)",
                    details={"measured_width": measured, "available_width": avail},
                )
            )

    # 2.6 Empty visible controls / headings
    for empty in snapshot.get("empty_controls") or []:
        sel = str(empty.get("selector") or "control")
        findings.append(
            _finding(
                "empty_visible_control",
                sel,
                f"Visible {empty.get('tag', 'control')} {sel} has empty label, no icon, and no accessible name",
                details=dict(empty),
            )
        )

    return findings


# ---- Domain 3: visual_media ----------------------------------------------------------------------


def _luminance_from_str(color_str: str) -> float | None:
    rgba = parse_rgba(color_str)
    if rgba is None:
        return None
    r, g, b, _ = rgba

    # Fast relative luminance
    def _lin(c: float) -> float:
        x = max(0.0, min(255.0, c)) / 255.0
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def evaluate_visual_media(
    snapshot: dict[str, Any],
    cfg: TaxonomyThresholds,
) -> list[TaxonomyFinding]:
    findings: list[TaxonomyFinding] = []

    # 3.1 Blank/single-color canvas & 3.2 Zero-dim/hidden canvas
    for cv in snapshot.get("canvases") or []:
        sel = str(cv.get("selector") or "canvas")
        rect = cv.get("rect") or {}
        pw = int(cv.get("pixel_width", 0))
        ph = int(cv.get("pixel_height", 0))
        rw = float(rect.get("width", 0.0))
        rh = float(rect.get("height", 0.0))
        in_wave_or_tl = bool(cv.get("in_wave") or cv.get("in_timeline"))
        if bool(cv.get("hidden_self")) or (in_wave_or_tl and (pw <= 0 or ph <= 0 or rw <= 1.0 or rh <= 1.0)):
            findings.append(
                _finding(
                    "zero_dim_canvas",
                    sel,
                    f"Canvas {sel} inside visible media container is hidden or zero-dimension ({rw:.0f}x{rh:.0f}px, buf={pw}x{ph})",
                    details=dict(cv),
                )
            )
            continue
        non_empty = int(cv.get("non_empty_samples", -1))
        unique_colors = int(cv.get("unique_colors", 0))
        active_take = bool(cv.get("in_active_take", False))
        # Flag blank canvas on active take cards or single-color flat canvas fills
        if non_empty == 0 and (active_take or bool(cv.get("expect_drawn"))):
            findings.append(
                _finding(
                    "blank_canvas",
                    sel,
                    f"Active canvas {sel} rendered completely blank (0 non-empty pixels)",
                    details=dict(cv),
                )
            )
        elif non_empty > 0 and unique_colors == 1 and (active_take or bool(cv.get("in_wave"))):
            sample_cap = max(1, (min(pw, 128) * min(ph, 64)) // 4)
            if non_empty >= int(sample_cap * 0.85):
                findings.append(
                    _finding(
                        "blank_canvas",
                        sel,
                        f"Canvas {sel} filled with a single flat color (no visible waveform detail)",
                        details=dict(cv),
                    )
                )

    # 3.3 Broken <img>
    for img in snapshot.get("images") or []:
        sel = str(img.get("selector") or "img")
        if bool(img.get("complete")) and int(img.get("natural_width", 0)) == 0:
            findings.append(
                _finding(
                    "broken_image",
                    sel,
                    f"Visible image {sel} failed to load (src={img.get('src', '')!r}, naturalWidth=0)",
                    details=dict(img),
                )
            )

    # 3.4 Broken/empty <svg>
    for svg in snapshot.get("svgs") or []:
        sel = str(svg.get("selector") or "svg")
        rect = svg.get("rect") or {}
        if (
            not bool(svg.get("has_drawable"))
            or float(rect.get("width", 0.0)) <= 0.0
            or float(rect.get("height", 0.0)) <= 0.0
        ):
            findings.append(
                _finding(
                    "broken_svg",
                    sel,
                    f"Visible <svg> {sel} is empty or zero-sized ({rect.get('width', 0)}x{rect.get('height', 0)}px)",
                    details=dict(svg),
                )
            )

    # 3.5 Text contrast, 3.6 Near-zero contrast, 3.9 Invisible content
    for item in snapshot.get("text_elements") or []:
        sel = str(item.get("selector") or "text")
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        opacity = float(item.get("opacity", 1.0))
        font_size = float(item.get("font_size_px", 14.0))
        font_weight = int(item.get("font_weight", 400))
        fg = parse_rgba(str(item.get("color") or ""))
        bg = parse_rgba(str(item.get("background_color") or ""))

        if opacity < cfg.min_visible_opacity or font_size < 1.0 or (fg is not None and fg[3] < cfg.min_visible_opacity):
            findings.append(
                _finding(
                    "invisible_content",
                    sel,
                    f"Text in {sel} ({text[:28]!r}) is invisible (opacity={opacity:.2f}, size={font_size:.1f}px)",
                    details={"opacity": opacity, "font_size_px": font_size},
                )
            )
            continue

        if fg is not None and bg is not None and not bool(item.get("disabled")):
            eff_fg = (fg[0], fg[1], fg[2], fg[3] * opacity)
            ratio = contrast_ratio(eff_fg, bg)
            is_large = font_size >= 24.0 or (font_size >= 18.66 and font_weight >= 700)
            min_req = cfg.min_contrast_large if is_large else cfg.min_contrast_normal
            if ratio < cfg.near_zero_contrast_ratio:
                findings.append(
                    _finding(
                        "near_zero_contrast",
                        sel,
                        f"Near-zero contrast ({ratio:.2f}:1) on {sel} (fg={item.get('color')}, bg={item.get('background_color')})",
                        details={"contrast_ratio": round(ratio, 2), "min_required": min_req},
                    )
                )
            elif ratio < min_req:
                findings.append(
                    _finding(
                        "low_text_contrast",
                        sel,
                        f"Low WCAG AA text contrast ({ratio:.2f}:1 < {min_req:.1f}:1) on {sel}",
                        severity="high" if ratio < 2.5 else "medium",
                        details={"contrast_ratio": round(ratio, 2), "min_required": min_req},
                    )
                )

    # 3.7 Low non-text UI border/control contrast (< 2.0:1 on active bordered controls)
    for ctrl in snapshot.get("interactive") or []:
        if bool(ctrl.get("disabled")):
            continue
        cls = str(ctrl.get("class_name") or "")
        if "past" in cls.split():
            continue
        bw = float(ctrl.get("border_width_px", 0.0))
        bstyle = str(ctrl.get("border_style") or "none")
        if bw < 1.0 or bstyle == "none":
            continue
        border_rgba = parse_rgba(str(ctrl.get("border_color") or ""))
        ctrl_bg = parse_rgba(str(ctrl.get("background_color") or ""))
        parent_bg = parse_rgba(str(ctrl.get("parent_background_color") or ""))
        if border_rgba is None or ctrl_bg is None or parent_bg is None:
            continue
        eff_border = composite_rgba(border_rgba, parent_bg) if border_rgba[3] < 1.0 else border_rgba
        border_ratio = contrast_ratio(eff_border, parent_bg)
        fill_ratio = contrast_ratio(ctrl_bg, parent_bg)
        ui_ratio = max(border_ratio, fill_ratio)
        if ui_ratio < cfg.min_nontext_contrast:
            sel = str(ctrl.get("selector") or "control")
            findings.append(
                _finding(
                    "low_nontext_contrast",
                    sel,
                    f"Low non-text UI contrast ({ui_ratio:.2f}:1 < {cfg.min_nontext_contrast:.1f}:1) on bordered control {sel}",
                    details={
                        "border_contrast": round(border_ratio, 2),
                        "fill_contrast": round(fill_ratio, 2),
                        "border_color": ctrl.get("border_color"),
                        "parent_bg": ctrl.get("parent_background_color"),
                    },
                )
            )

    # 3.8 Partial dark-mode / theme leak
    theme_info = snapshot.get("theme") or {}
    if isinstance(theme_info, dict) and "effective_dark" in theme_info:
        is_dark = bool(theme_info.get("effective_dark"))
        for surf in snapshot.get("theme_surfaces") or []:
            sel = str(surf.get("selector") or "surface")
            bg_lum = _luminance_from_str(str(surf.get("background_color") or ""))
            if bg_lum is None:
                continue
            if is_dark and bg_lum > 0.65:
                findings.append(
                    _finding(
                        "theme_leak",
                        sel,
                        f"Light surface leaked into dark mode on {sel} (bg={surf.get('background_color')}, lum={bg_lum:.2f})",
                        details={
                            "expected_dark": True,
                            "bg": surf.get("background_color"),
                            "luminance": round(bg_lum, 3),
                        },
                    )
                )
            elif (
                (not is_dark)
                and bg_lum < 0.06
                and sel.startswith(
                    ("body", "header", "footer", "dialog", "textarea#in", "article.take", "section.take")
                )
            ):
                findings.append(
                    _finding(
                        "theme_leak",
                        sel,
                        f"Dark surface leaked into light mode on {sel} (bg={surf.get('background_color')}, lum={bg_lum:.2f})",
                        details={
                            "expected_dark": False,
                            "bg": surf.get("background_color"),
                            "luminance": round(bg_lum, 3),
                        },
                    )
                )

    return findings


# ---- Domain 4: accessibility_wcag ----------------------------------------------------------------


def evaluate_accessibility_wcag(
    snapshot: dict[str, Any],
    runtime_data: dict[str, Any] | None,
    cfg: TaxonomyThresholds,
) -> list[TaxonomyFinding]:
    findings: list[TaxonomyFinding] = []
    viewport = snapshot.get("viewport") or {}
    vw = float(viewport.get("width", 430.0))
    is_mobile = vw <= cfg.mobile_max_viewport_width
    min_tap = cfg.mobile_min_tap_px if is_mobile else cfg.desktop_min_tap_px

    # 4.1 Missing accessible name & 4.7 Tiny tap targets
    for item in snapshot.get("interactive") or []:
        sel = str(item.get("selector") or "control")
        if item.get("has_accessible_name") is False:
            findings.append(
                _finding(
                    "missing_accessible_name",
                    sel,
                    f"Interactive {item.get('tag', 'control')} {sel} has no accessible name",
                    details={"tag": item.get("tag"), "role": item.get("role")},
                )
            )

        # Tap target size (use enclosing label_rect for checkboxes/radios wrapped in <label>)
        rect = item.get("label_rect") or item.get("rect") or {}
        w = float(rect.get("width", 0.0))
        h = float(rect.get("height", 0.0))
        if (w > 0.0 or h > 0.0) and (w + 0.5 < min_tap or h + 0.5 < min_tap):
            min_dim = min(w, h)
            severity = "critical" if min_dim < 20.0 else ("high" if min_dim < (min_tap - 8.0) else "medium")
            findings.append(
                _finding(
                    "tiny_tap_target",
                    sel,
                    f"Interactive target {sel} is {w:.1f}x{h:.1f}px (< {min_tap:.0f}x{min_tap:.0f}px on {vw:.0f}px viewport)",
                    severity=severity,
                    details={"width": w, "height": h, "min_required": min_tap, "mobile": is_mobile},
                )
            )

    a11y = snapshot.get("accessibility") or {}

    # 4.2 Duplicate DOM IDs
    for dup in a11y.get("duplicate_ids") or []:
        dup_id = str(dup.get("id") or "")
        cnt = int(dup.get("count", 0))
        if dup_id and cnt > 1:
            findings.append(
                _finding(
                    "duplicate_dom_id",
                    f"#{dup_id}",
                    f"Duplicate DOM id='#{dup_id}' appears {cnt} times",
                    details={"id": dup_id, "count": cnt},
                )
            )

    # 4.3 Skipped heading hierarchy
    headings = list(a11y.get("headings") or [])
    for i in range(1, len(headings)):
        prev_lvl = int(headings[i - 1].get("level", 1))
        cur_lvl = int(headings[i].get("level", 1))
        if cur_lvl - prev_lvl > 1:
            sel = str(headings[i].get("selector") or f"h{cur_lvl}")
            findings.append(
                _finding(
                    "skipped_heading_level",
                    sel,
                    f"Heading hierarchy skipped from h{prev_lvl} to h{cur_lvl} at {sel}",
                    details={"previous_level": prev_lvl, "current_level": cur_lvl},
                )
            )

    # 4.4 Dangling ARIA / label[for] ID references
    for ref in a11y.get("dangling_refs") or []:
        sel = str(ref.get("selector") or "element")
        attr = str(ref.get("attr") or "aria-controls")
        missing = str(ref.get("missing_id") or "")
        findings.append(
            _finding(
                "dangling_aria_ref",
                sel,
                f"Attribute {attr}='{missing}' on {sel} points to non-existent id",
                details=dict(ref),
            )
        )

    # 4.5 Missing <html lang>
    if "html_lang" in snapshot and not str(snapshot.get("html_lang") or "").strip():
        findings.append(
            _finding(
                "missing_html_lang",
                "html",
                "Root <html> element is missing a lang attribute",
            )
        )

    # 4.6 Invisible focus indicator
    fp = a11y.get("focus_probe") or {}
    if bool(fp.get("tested")) and fp.get("visual_change") is False:
        sel = str(fp.get("selector") or "focused-control")
        findings.append(
            _finding(
                "invisible_focus_indicator",
                sel,
                f"Focused control {sel} shows no visible focus ring (outline={fp.get('outline_style')} {fp.get('outline_width_px')}px)",
                details=dict(fp),
            )
        )

    # 4.8 Missing aria-live / role="status"|"alert" on error messages
    for reg in a11y.get("error_regions_missing_live") or []:
        sel = str(reg.get("selector") or "error-region")
        findings.append(
            _finding(
                "missing_live_region",
                sel,
                f"Visible error message in {sel} lacks role='alert', role='status', or aria-live",
                details=dict(reg),
            )
        )

    # 4.9 Dialog Escape / close affordance
    for dlg in a11y.get("open_dialogs") or []:
        sel = str(dlg.get("selector") or "dialog")
        if bool(dlg.get("escape_blocked")):
            findings.append(
                _finding(
                    "dialog_missing_escape_close",
                    sel,
                    f"Open dialog {sel} blocks Escape dismissal (cancel event prevented)",
                    details=dict(dlg),
                )
            )
    if runtime_data:
        for blk in runtime_data.get("escape_blocked_dialogs") or []:
            sel = str(blk.get("selector") or "dialog")
            findings.append(
                _finding(
                    "dialog_missing_escape_close",
                    sel,
                    f"Open dialog {sel} prevented Escape dismissal",
                    details=dict(blk),
                )
            )

    return findings


# ---- Domain 5: state_coherence -------------------------------------------------------------------


def evaluate_state_coherence(snapshot: dict[str, Any]) -> list[TaxonomyFinding]:
    findings: list[TaxonomyFinding] = []
    sc = snapshot.get("state_coherence") or {}

    # 5.1 Tab/pane ARIA desync
    tabs = list(sc.get("tabs") or [])
    if tabs:
        selected_tabs = [t for t in tabs if bool(t.get("aria_selected"))]
        if len(selected_tabs) != 1:
            findings.append(
                _finding(
                    "tab_aria_desync",
                    "#tabs",
                    f"Expected exactly 1 selected tab, found {len(selected_tabs)}",
                    details={"selected_count": len(selected_tabs)},
                )
            )
        for t in tabs:
            sel = str(t.get("selector") or "tab")
            is_sel = bool(t.get("aria_selected"))
            pane_inert = bool(t.get("pane_inert"))
            pane_vis = bool(t.get("pane_visible"))
            if bool(t.get("pane_exists")):
                if is_sel and (pane_inert or not pane_vis):
                    findings.append(
                        _finding(
                            "tab_aria_desync",
                            sel,
                            f"Selected tab {sel} controls pane #{t.get('aria_controls')} which is inert/hidden",
                            details=dict(t),
                        )
                    )
                elif (not is_sel) and pane_vis and not pane_inert:
                    findings.append(
                        _finding(
                            "tab_aria_desync",
                            sel,
                            f"Unselected tab {sel} controls pane #{t.get('aria_controls')} which is still visible/active",
                            details=dict(t),
                        )
                    )

    # 5.2 Reference header badge .on vs empty dialog
    ref = sc.get("ref_state") or {}
    if bool(ref.get("btn_on")) and bool(ref.get("rinfo_hidden")) and not str(ref.get("rname_text") or "").strip():
        findings.append(
            _finding(
                "ref_badge_desync",
                "button#ref-btn",
                "Reference button #ref-btn shows active '.on' badge while #rinfo is hidden and empty",
                details=dict(ref),
            )
        )

    # 5.3 Multiple simultaneously active A/B .key[aria-pressed="true"]
    for tk in sc.get("take_keys_state") or []:
        if int(tk.get("pressed_count", 0)) > 1:
            sel = str(tk.get("selector") or ".take")
            findings.append(
                _finding(
                    "multiple_active_ab_keys",
                    sel,
                    f"Take card {sel} has {tk['pressed_count']} A/B keys simultaneously aria-pressed='true'",
                    details=dict(tk),
                )
            )

    # 5.4 Orphaned/ghost modal backdrop after dialog closed
    for gb in sc.get("ghost_backdrops") or []:
        sel = str(gb.get("selector") or "overlay")
        findings.append(
            _finding(
                "orphaned_modal_backdrop",
                sel,
                f"Orphaned modal backdrop/scrim {sel} remains visible with no open dialog",
                details=dict(gb),
            )
        )

    # 5.5 Disabled control visually indistinguishable from enabled
    for ctrl in snapshot.get("interactive") or []:
        if not bool(ctrl.get("disabled")):
            continue
        op = float(ctrl.get("opacity", 1.0))
        cursor = str(ctrl.get("cursor") or "")
        if op >= 0.95 and cursor == "pointer":
            sel = str(ctrl.get("selector") or "control")
            findings.append(
                _finding(
                    "disabled_looks_enabled",
                    sel,
                    f"Disabled control {sel} renders with full opacity ({op:.2f}) and pointer cursor",
                    details={"opacity": op, "cursor": cursor},
                )
            )

    # 5.6 Header song name mismatch vs <select id="song">
    song_sync = sc.get("song_sync") or {}
    sel_val = str(song_sync.get("select_value") or "").strip()
    badge = str(song_sync.get("title_badge_text") or "").strip()
    if sel_val and badge and badge.lower() != sel_val.lower():
        findings.append(
            _finding(
                "song_header_mismatch",
                str(song_sync.get("title_badge_selector") or "header"),
                f"Displayed song label {badge!r} does not match selected #song value {sel_val!r}",
                details=dict(song_sync),
            )
        )

    return findings


# ---- Domain 6: forms_validation ------------------------------------------------------------------


def evaluate_forms_validation(
    snapshot: dict[str, Any],
    runtime_data: dict[str, Any] | None,
) -> list[TaxonomyFinding]:
    findings: list[TaxonomyFinding] = []
    forms_obj = snapshot.get("forms") or {}

    # 6.1 Placeholder-only input & 6.4 Occluded input
    for inp in forms_obj.get("inputs") or []:
        sel = str(inp.get("selector") or "input")
        if str(inp.get("placeholder") or "").strip() and not bool(inp.get("has_label")):
            findings.append(
                _finding(
                    "placeholder_only_input",
                    sel,
                    f"Input {sel} relies on placeholder {inp.get('placeholder')!r} with no <label> or aria-label",
                    details=dict(inp),
                )
            )
        occ = str(inp.get("occluded_by") or "").strip()
        if occ:
            findings.append(
                _finding(
                    "input_occluded",
                    sel,
                    f"Form input {sel} is occluded by overlay {occ}",
                    details={"occluded_by": occ},
                )
            )

    # 6.2 Submit button stuck disabled even with valid filled required inputs
    for form in forms_obj.get("forms") or []:
        if (
            bool(form.get("all_required_filled"))
            and bool(form.get("all_valid"))
            and bool(form.get("submit_disabled"))
            and not bool(form.get("busy_nearby"))
        ):
            sel = str(form.get("submit_selector") or form.get("selector") or "form")
            findings.append(
                _finding(
                    "submit_stuck_disabled",
                    sel,
                    f"Form submit button {sel} remains disabled despite valid filled required inputs",
                    details=dict(form),
                )
            )

    # 6.3 Silent invalid submit & 6.5 Input wiped on error (from runtime hooks)
    if runtime_data:
        for sis in runtime_data.get("silent_invalid_submits") or []:
            sel = str(sis.get("selector") or "form")
            findings.append(
                _finding(
                    "silent_invalid_submit",
                    sel,
                    f"Invalid submission of {sel} produced no aria-invalid or visible validation status",
                    details=dict(sis),
                )
            )
        for wip in runtime_data.get("wiped_inputs_on_error") or []:
            sel = str(wip.get("selector") or "input")
            findings.append(
                _finding(
                    "input_wiped_on_error",
                    sel,
                    f"Input {sel} was cleared from {wip.get('previous_len', 0)} chars to empty after submission error",
                    details=dict(wip),
                )
            )

    return findings


# ---- Domain 7: interaction_affordance ------------------------------------------------------------


def evaluate_interaction_affordance(
    snapshot: dict[str, Any],
    hf_data: dict[str, Any] | None,
    probe_action: str | None,
    pixel_diffs: list[dict[str, Any]] | None,
    cfg: TaxonomyThresholds,
) -> list[TaxonomyFinding]:
    findings: list[TaxonomyFinding] = []

    # 7.1 Dead / unresponsive click via HF causality
    if probe_action and isinstance(hf_data, dict):
        caus = hf_data.get("causality")
        if isinstance(caus, dict) and caus.get("target_exists", True) and caus.get("target_enabled", True):
            has_effect = (
                int(caus.get("dom_mutations", 0)) > 0
                or int(caus.get("fetch_count", 0)) > 0
                or bool(caus.get("active_tab_changed"))
                or bool(caus.get("modal_changed"))
                or bool(caus.get("player_changed"))
                or bool(caus.get("target_state_changed"))
            )
            if not has_effect:
                max_diff = 0.0
                if pixel_diffs:
                    post = [
                        float(d.get("changed_pixels_pct", 0.0)) for d in pixel_diffs if int(d.get("frame_index", 1)) > 0
                    ]
                    if post:
                        max_diff = max(post)
                if not pixel_diffs or max_diff < cfg.unresponsive_max_pixel_diff_pct:
                    findings.append(
                        _finding(
                            "dead_click",
                            probe_action,
                            f"Click on enabled control {probe_action} produced zero observable DOM, network, state, or pixel effect",
                            details={"probe_action": probe_action, "max_pixel_diff_pct": max_diff},
                        )
                    )

    aff = snapshot.get("affordance") or {}

    # 7.2 Fake clickable (cursor:pointer on non-interactive div/span lacking role/tabindex/handler)
    for fc in aff.get("fake_clickables") or []:
        sel = str(fc.get("selector") or "element")
        findings.append(
            _finding(
                "fake_clickable",
                sel,
                f"Non-interactive element {sel} has cursor:pointer without ARIA role, tabindex, or click handler",
                details=dict(fc),
            )
        )

    # 7.3 Broken <a href>
    for lnk in aff.get("links") or []:
        raw = str(lnk.get("raw_href") or "").strip().lower()
        sel = str(lnk.get("selector") or "a")
        if raw in ("", "#", "javascript:void(0)", "javascript:void(0);", "javascript:;"):
            findings.append(
                _finding(
                    "broken_link",
                    sel,
                    f"Visible link {sel} has dead/broken href={raw!r}",
                    details=dict(lnk),
                )
            )

    # 7.4 Modal lacking any visible close button
    a11y = snapshot.get("accessibility") or {}
    for dlg in a11y.get("open_dialogs") or []:
        if dlg.get("has_close_button") is False:
            sel = str(dlg.get("selector") or "dialog")
            findings.append(
                _finding(
                    "modal_missing_close",
                    sel,
                    f"Open modal {sel} lacks any visible close button",
                    details=dict(dlg),
                )
            )

    return findings


# ---- Domain 8: temporal_motion -------------------------------------------------------------------


def evaluate_temporal_motion(
    hf_data: dict[str, Any] | None,
    perf: dict[str, Any] | None,
    state: str,
    probe_action: str | None,
    cfg: TaxonomyThresholds,
) -> list[TaxonomyFinding]:
    findings: list[TaxonomyFinding] = []

    # 8.1 Main-thread stall (perf longtask OR HF rAF freeze)
    stall_reported = False
    if isinstance(perf, dict):
        for task in perf.get("longtasks") or []:
            dur = float(task.get("duration", 0.0))
            if dur > cfg.max_longtask_ms:
                stall_reported = True
                findings.append(
                    _finding(
                        "main_thread_stall",
                        "main-thread",
                        f"Long task blocked main thread for {dur:.1f}ms (> {cfg.max_longtask_ms:.0f}ms)",
                        severity="critical" if dur >= 200.0 else "high",
                        details={"duration_ms": dur},
                    )
                )
                break

    if isinstance(hf_data, dict):
        fp = hf_data.get("frame_pacing") or {}
        max_freeze = float(fp.get("max_freeze_ms", 0.0))
        bursts = int(fp.get("stall_bursts_over_100ms", 0))
        p95 = float(fp.get("p95_frame_ms", 0.0))
        dropped = int(fp.get("dropped_frames_over_25ms", 0))
        if not stall_reported and (max_freeze >= cfg.max_raf_freeze_ms or bursts >= 1):
            findings.append(
                _finding(
                    "main_thread_stall",
                    "main-thread",
                    f"Main-thread rAF freeze detected (max_freeze={max_freeze:.1f}ms, stalls={bursts})",
                    severity="critical" if max_freeze >= 220.0 else "high",
                    details={"max_freeze_ms": max_freeze, "stall_bursts": bursts, "p95_frame_ms": p95},
                )
            )
        # 8.2 Dropped frame burst
        if dropped >= cfg.max_dropped_frames_burst and p95 >= cfg.max_p95_frame_ms:
            findings.append(
                _finding(
                    "dropped_frame_burst",
                    "main-thread",
                    f"Dropped frame burst: {dropped} frames >25ms (p95={p95:.1f}ms)",
                    details={"dropped_frames_over_25ms": dropped, "p95_frame_ms": p95},
                )
            )

        # 8.3 Layout shift / CLS
        anc = hf_data.get("anchors") or {}
        caus = hf_data.get("causality") or {}
        expected_nav = bool(probe_action) and (bool(caus.get("active_tab_changed")) or bool(caus.get("modal_changed")))
        max_jump = float(anc.get("max_anchor_jump_px", 0.0))
        hf_cls = float(anc.get("cls", 0.0))
        perf_cls = float((perf or {}).get("cls", 0.0))
        cls_val = max(hf_cls, perf_cls)
        user_scrolled = bool(anc.get("user_scrolled", False))
        worst = str(anc.get("worst_anchor") or "document")
        user_driven_resize = cls_val == 0.0 and worst in ("footer", "open_modal") and bool(caus.get("dom_mutations", 0))
        if cls_val > cfg.max_cls or (
            not user_scrolled and not expected_nav and not user_driven_resize and max_jump >= cfg.min_anchor_jump_px
        ):
            findings.append(
                _finding(
                    "layout_shift_cls",
                    worst,
                    f"Unexpected layout shift (CLS={cls_val:.3f}, max_anchor_jump={max_jump:.1f}px on {worst})",
                    severity="critical" if cls_val >= 0.25 or max_jump >= 60.0 else "high",
                    details={"cls": cls_val, "max_anchor_jump_px": max_jump, "worst_anchor": worst},
                )
            )

        # 8.4 Stagnant busy spinner
        busy = hf_data.get("busy_liveness") or {}
        stagnant = float(busy.get("stagnant_busy_ms", 0.0))
        still_active = bool(busy.get("busy_still_active", False))
        sels = [str(s) for s in (busy.get("busy_selectors") or []) if s]
        if stagnant >= cfg.stagnant_busy_min_ms or (
            still_active and sels and int(busy.get("busy_progress_events", 0)) == 0 and stagnant >= 200.0
        ):
            findings.append(
                _finding(
                    "stagnant_spinner",
                    sels[0] if sels else "busy-indicator",
                    f"Busy indicator stagnant for {stagnant:.0f}ms with zero progress",
                    severity="critical" if stagnant >= 700.0 else "high",
                    details={"stagnant_busy_ms": stagnant, "selectors": sels[:5]},
                )
            )

        # 8.5 Broken playhead motion (stuck / hidden / out-of-bounds / duplicate / backward)
        ph = hf_data.get("playhead") or {}
        is_playing = (state == "playing") or bool(ph.get("player_playing")) or bool(ph.get("ui_playing"))
        dup = bool(ph.get("duplicate_playheads")) or int(ph.get("head_count", 0)) > 1
        if is_playing or dup:
            reasons: list[str] = []
            if dup:
                reasons.append(f"duplicate playheads ({ph.get('head_count')})")
            if is_playing and (bool(ph.get("hidden")) or ph.get("exists") is False):
                reasons.append("hidden during playback")
            if is_playing and bool(ph.get("out_of_bounds")):
                reasons.append("out of waveform bounds")
            if is_playing and ph.get("monotonic") is False:
                reasons.append("moving backward")
            disp = float(ph.get("displacement_px", 0.0))
            if (
                is_playing
                and not bool(ph.get("hidden"))
                and not bool(ph.get("out_of_bounds"))
                and disp < cfg.playhead_min_displacement_px
                and int(ph.get("sample_count", 0)) >= 2
            ):
                reasons.append(f"frozen ({disp:.2f}px motion)")
            if reasons:
                findings.append(
                    _finding(
                        "broken_playhead_motion",
                        str(ph.get("selector") or ".take .head"),
                        "Broken playhead motion: " + "; ".join(reasons),
                        details={"reasons": reasons, "displacement_px": disp, "monotonic": ph.get("monotonic")},
                    )
                )
    elif isinstance(perf, dict):
        cls_val = float(perf.get("cls", 0.0))
        if cls_val > cfg.max_cls:
            findings.append(
                _finding(
                    "layout_shift_cls",
                    "document",
                    f"Cumulative Layout Shift (CLS) is {cls_val:.3f} (> {cfg.max_cls:.2f})",
                    severity="critical" if cls_val >= 0.25 else "high",
                    details={"cls": cls_val},
                )
            )

    return findings


# ---- Domain 9: runtime_resilience ----------------------------------------------------------------


def evaluate_runtime_resilience(
    snapshot: dict[str, Any],
    runtime_data: dict[str, Any] | None,
    cdp_exceptions: list[dict[str, Any]] | None,
    cdp_console_errors: list[dict[str, Any]] | None,
    cfg: TaxonomyThresholds,
) -> list[TaxonomyFinding]:
    findings: list[TaxonomyFinding] = []
    rt = runtime_data or snapshot.get("runtime") or {}

    # 9.1 Uncaught JS exception
    js_errs = list(rt.get("js_errors") or [])
    if cdp_exceptions:
        js_errs.extend(cdp_exceptions)
    if js_errs:
        first = js_errs[0]
        msg = str(first.get("message") or first.get("description") or first.get("text") or "Uncaught JS error")
        findings.append(
            _finding(
                "uncaught_js_exception",
                "window",
                f"{len(js_errs)} uncaught JS exception(s): {msg[:120]}",
                details={"count": len(js_errs), "sample": js_errs[:5]},
            )
        )

    # 9.2 Unhandled Promise rejection
    rejs = list(rt.get("promise_rejections") or [])
    if rejs:
        msg = str(rejs[0].get("message") or "Unhandled rejection")
        findings.append(
            _finding(
                "unhandled_promise_rejection",
                "window",
                f"{len(rejs)} unhandled Promise rejection(s): {msg[:120]}",
                details={"count": len(rejs), "sample": rejs[:5]},
            )
        )

    # 9.3 Swallowed HTTP fetch/XHR error (4xx/5xx with zero visible error status)
    for ff in rt.get("failed_fetches") or []:
        if not bool(ff.get("status_changed")) and not bool(ff.get("status_visible_now")):
            url = str(ff.get("url") or "fetch")
            status = ff.get("status", 0)
            findings.append(
                _finding(
                    "swallowed_http_error",
                    url,
                    f"Failed request ({status}) to {url} was swallowed with zero visible user error status",
                    details=dict(ff),
                )
            )

    # 9.4 DOM node bloat (> 1500 live nodes)
    node_count = int(snapshot.get("dom_node_count", 0))
    if node_count > cfg.max_dom_nodes:
        findings.append(
            _finding(
                "dom_node_bloat",
                "document",
                f"Live DOM has {node_count} nodes (> {cfg.max_dom_nodes} threshold)",
                severity="high" if node_count > 3000 else "medium",
                details={"dom_node_count": node_count, "threshold": cfg.max_dom_nodes},
            )
        )

    # 9.5 Excessive console errors
    console_errs = list(rt.get("console_errors") or [])
    if cdp_console_errors:
        console_errs.extend(cdp_console_errors)
    if len(console_errs) >= cfg.max_console_errors:
        findings.append(
            _finding(
                "excessive_console_errors",
                "console",
                f"Excessive console errors ({len(console_errs)} >= {cfg.max_console_errors})",
                details={"count": len(console_errs), "sample": console_errs[:5]},
            )
        )

    return findings


# ---- Domain 10: daw_audio_ui ---------------------------------------------------------------------

_BAR_RANGE_RE = re.compile(r"\bBars?\s+(-?\d+)\s+(?:to|-)\s+(-?\d+)\b", re.IGNORECASE)
_SINGLE_NEG_BAR_RE = re.compile(r"\bBar\s+(-\d+)\b", re.IGNORECASE)
_BPM_VALUE_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*bpm", re.IGNORECASE)


def evaluate_daw_audio_ui(
    snapshot: dict[str, Any],
    hf_data: dict[str, Any] | None,
    cfg: TaxonomyThresholds,
) -> list[TaxonomyFinding]:
    findings: list[TaxonomyFinding] = []
    daw = snapshot.get("daw_audio") or {}

    # 10.1 Playhead/player desync
    if isinstance(hf_data, dict):
        ph = hf_data.get("playhead") or {}
        caus = hf_data.get("causality") or {}
        tab_changed = bool(caus.get("active_tab_changed", False))
        disp = float(ph.get("displacement_px", 0.0))
        positions = ph.get("positions_x") or []
        tail_disp = (max(positions[1:]) - min(positions[1:])) if len(positions) >= 6 else disp
        effective_disp = min(disp, float(tail_disp))
        player_playing = bool(ph.get("player_playing", False))
        ui_playing = bool(ph.get("ui_playing", False))
        out_of_bounds = bool(ph.get("out_of_bounds", False))
        sample_count = int(ph.get("sample_count", 0))
        if (not tab_changed) and (not player_playing) and (not ui_playing) and disp > 6.0 and sample_count >= 2:
            findings.append(
                _finding(
                    "playhead_player_desync",
                    str(ph.get("selector") or ".take .head"),
                    f"Playhead moved {disp:.1f}px while Player reports stopped",
                    details={"displacement_px": disp, "player_playing": False, "ui_playing": False},
                )
            )
        elif (player_playing or ui_playing) and out_of_bounds:
            findings.append(
                _finding(
                    "playhead_player_desync",
                    str(ph.get("selector") or ".take .head"),
                    "Playhead moved outside its waveform container bounds during playback",
                    details={"out_of_bounds": True, "player_playing": player_playing, "ui_playing": ui_playing},
                )
            )
        elif (
            (player_playing or ui_playing)
            and not bool(ph.get("hidden"))
            and effective_disp < cfg.playhead_min_displacement_px
            and sample_count >= 2
        ):
            findings.append(
                _finding(
                    "playhead_player_desync",
                    str(ph.get("selector") or ".take .head"),
                    f"Player/UI reports playing while playhead remained frozen ({effective_disp:.2f}px)",
                    details={
                        "displacement_px": effective_disp,
                        "player_playing": player_playing,
                        "ui_playing": ui_playing,
                    },
                )
            )

    # 10.2 Missing waveform canvas on active take card
    for tk in daw.get("active_takes") or []:
        if (
            (bool(tk.get("has_keys")) or bool(tk.get("play_enabled")))
            and bool(tk.get("wave_visible"))
            and not bool(tk.get("has_canvas"))
        ):
            sel = str(tk.get("selector") or ".take")
            findings.append(
                _finding(
                    "missing_take_waveform",
                    f"{sel} .wave",
                    f"Active take card {sel} is missing a <canvas> waveform inside .wave",
                    details=dict(tk),
                )
            )

    # 10.3 Clip dialog displaying invalid / NaN / negative / inverted bar numbers
    clip_text = str(daw.get("clip_dialog_text") or "").strip()
    if clip_text:
        bad_clip = False
        reason = ""
        if re.search(r"\b(NaN|undefined|null)\b", clip_text):
            bad_clip = True
            reason = "contains NaN/undefined/null"
        else:
            m_neg = _SINGLE_NEG_BAR_RE.search(clip_text)
            if m_neg:
                bad_clip = True
                reason = f"negative bar number ({m_neg.group(0)})"
            else:
                for m_rng in _BAR_RANGE_RE.finditer(clip_text):
                    b1, b2 = int(m_rng.group(1)), int(m_rng.group(2))
                    if b1 < 1 or b2 < 1 or b2 < b1:
                        bad_clip = True
                        reason = f"invalid bar range ({m_rng.group(0)})"
                        break
        if bad_clip:
            findings.append(
                _finding(
                    "invalid_clip_bars",
                    "section#tlclip",
                    f"Clip inspector displays invalid bar metadata: {reason}",
                    details={"clip_text": clip_text[:120], "reason": reason},
                )
            )

    # 10.4 Header BPM displaying NaN / 0 / negative / undefined
    bpm_text = str(daw.get("header_bpm_text") or "").strip()
    if bpm_text:
        bad_bpm = False
        reason = ""
        if re.search(r"\b(NaN|undefined|Infinity|null)\b", bpm_text, re.IGNORECASE):
            bad_bpm = True
            reason = f"non-numeric token in {bpm_text!r}"
        else:
            m_bpm = _BPM_VALUE_RE.search(bpm_text)
            if m_bpm:
                val = float(m_bpm.group(1))
                if val <= 0.0 or val > 999.0:
                    bad_bpm = True
                    reason = f"out-of-range tempo {val} bpm"
        if bad_bpm:
            findings.append(
                _finding(
                    "invalid_header_bpm",
                    "span#about",
                    f"Header BPM display is invalid: {reason}",
                    details={"header_bpm_text": bpm_text, "reason": reason},
                )
            )

    return findings


# ---- Unified 10-Domain Evaluator -----------------------------------------------------------------


def evaluate_taxonomy(
    snapshot: dict[str, Any],
    *,
    runtime_data: dict[str, Any] | None = None,
    hf_data: dict[str, Any] | None = None,
    perf: dict[str, Any] | None = None,
    state: str = "idle",
    probe_action: str | None = None,
    pixel_diffs: list[dict[str, Any]] | None = None,
    cdp_exceptions: list[dict[str, Any]] | None = None,
    cdp_console_errors: list[dict[str, Any]] | None = None,
    thresholds: TaxonomyThresholds | None = None,
) -> TaxonomyAuditResult:
    """Run all 10 deterministic domain evaluators and return a scored TaxonomyAuditResult."""
    cfg = thresholds or TaxonomyThresholds()
    raw_findings: list[TaxonomyFinding] = []
    raw_findings.extend(evaluate_layout_geometry(snapshot, cfg))
    raw_findings.extend(evaluate_typography_content(snapshot, cfg))
    raw_findings.extend(evaluate_visual_media(snapshot, cfg))
    raw_findings.extend(evaluate_accessibility_wcag(snapshot, runtime_data, cfg))
    raw_findings.extend(evaluate_state_coherence(snapshot))
    raw_findings.extend(evaluate_forms_validation(snapshot, runtime_data))
    raw_findings.extend(evaluate_interaction_affordance(snapshot, hf_data, probe_action, pixel_diffs, cfg))
    raw_findings.extend(evaluate_temporal_motion(hf_data, perf, state, probe_action, cfg))
    raw_findings.extend(evaluate_runtime_resilience(snapshot, runtime_data, cdp_exceptions, cdp_console_errors, cfg))
    raw_findings.extend(evaluate_daw_audio_ui(snapshot, hf_data, cfg))

    # Deduplicate identical (category, selector) findings
    seen: set[tuple[str, str]] = set()
    findings: list[TaxonomyFinding] = []
    for f in raw_findings:
        key = (f.category, f.selector)
        if key not in seen:
            seen.add(key)
            findings.append(f)

    counts_by_domain: dict[str, int] = {d: 0 for d in DOMAIN_ORDER}
    counts_by_category: dict[str, int] = {}
    counts_by_severity: dict[str, int] = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    penalties = {"critical": 25.0, "high": 12.0, "medium": 5.0, "low": 2.0}
    deduction = 0.0
    for f in findings:
        counts_by_domain[f.domain] = counts_by_domain.get(f.domain, 0) + 1
        counts_by_category[f.category] = counts_by_category.get(f.category, 0) + 1
        counts_by_severity[f.severity] = counts_by_severity.get(f.severity, 0) + 1
        deduction += penalties.get(f.severity, 5.0)

    score = round(max(0.0, 100.0 - deduction), 1)
    if math.isnan(score):
        score = 0.0
    defect_detected = len(findings) > 0
    return TaxonomyAuditResult(
        passed=not defect_detected,
        defect_detected=defect_detected,
        score=score,
        counts_by_domain=counts_by_domain,
        counts_by_category=counts_by_category,
        counts_by_severity=counts_by_severity,
        findings=findings,
    )


# ---- CDP Wrapper Helpers -------------------------------------------------------------------------


def install_runtime_hooks(cdp: Any) -> dict[str, Any]:
    """Install JS runtime error, unhandled rejection, fetch/XHR, and form hooks in the tab."""
    res = cdp.evaluate(INSTALL_RUNTIME_HOOKS_JS, await_promise=False)
    return dict(res) if isinstance(res, dict) else {"installed": False}


def reset_runtime_hooks(cdp: Any) -> bool:
    """Clear accumulated runtime hook buffers between scenarios or hound steps."""
    res = cdp.evaluate("window.__zpktTaxRuntime ? window.__zpktTaxRuntime.reset() : false", await_promise=False)
    return bool(res)


def run_taxonomy_probe(cdp: Any) -> dict[str, Any]:
    """Execute the single fast 10-domain taxonomy probe in the active tab."""
    res = cdp.evaluate(TAXONOMY_PROBE_JS, await_promise=False)
    return dict(res) if isinstance(res, dict) else {}


def collect_runtime_data(cdp: Any) -> dict[str, Any]:
    """Read current runtime hook snapshot from the active tab."""
    res = cdp.evaluate("window.__zpktTaxRuntime ? window.__zpktTaxRuntime.snapshot() : null", await_promise=False)
    return dict(res) if isinstance(res, dict) else {}


def probe_dialog_escape(cdp: Any, dialog_selector: str = "dialog[open]") -> dict[str, Any]:
    """Test whether Escape dismissal is blocked on an open dialog."""
    expr = f"window.__zpktTaxRuntime ? window.__zpktTaxRuntime.probeEscape({json.dumps(dialog_selector)}) : null"
    res = cdp.evaluate(expr, await_promise=False)
    return dict(res) if isinstance(res, dict) else {"tested": False, "blocked": False}
