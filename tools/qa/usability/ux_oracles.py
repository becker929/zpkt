"""Pure-stdlib + pure-JS CDP usability & jank detection oracles for /daw/chat.

Checks:
  1. Tap target sizes: visible interactive elements smaller than 44x44 px on mobile (430x932).
  2. Horizontal overflow: documentElement.scrollWidth > innerWidth or elements overflowing viewport edges.
  3. Element collisions/overlap: bounding-box overlap between sibling interactive controls.
  4. Text truncation, zero/low contrast (WCAG 2.1), and invisible text.
  5. Main-thread jank: PerformanceObserver longtask (>100ms), CLS (>0.1), click-to-paint latency (>100ms).
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

INTERACTIVE_SELECTOR = 'button, a, select, input, textarea, [role="tab"], [role="button"]'

INSTALL_PERF_OBSERVERS_JS = r"""(() => {
  if (window.__zpktUxPerf && typeof window.__zpktUxPerf.snapshot === "function") {
    return { installed: true, already: true };
  }
  const state = {
    longtasks: [],
    layout_shifts: [],
    cls: 0,
    click_to_paint_ms: null,
    raf_jank_frames: 0,
  };
  let lastFrame = performance.now();
  let rafActive = true;
  function trackFrame(now) {
    if (!rafActive) return;
    if (now - lastFrame > 50) {
      state.raf_jank_frames += 1;
    }
    lastFrame = now;
    requestAnimationFrame(trackFrame);
  }
  requestAnimationFrame(trackFrame);

  if (typeof PerformanceObserver !== "undefined") {
    try {
      const ltObs = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          state.longtasks.push({
            name: entry.name || "self",
            startTime: Math.round(entry.startTime * 100) / 100,
            duration: Math.round(entry.duration * 100) / 100,
          });
        }
      });
      ltObs.observe({ type: "longtask", buffered: true });
    } catch (_) {}

    try {
      const clsObs = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          if (!entry.hadRecentInput) {
            const val = Number(entry.value || 0);
            state.cls = Math.round((state.cls + val) * 10000) / 10000;
            state.layout_shifts.push({
              startTime: Math.round(entry.startTime * 100) / 100,
              value: Math.round(val * 10000) / 10000,
            });
          }
        }
      });
      clsObs.observe({ type: "layout-shift", buffered: true });
    } catch (_) {}
  }

  window.__zpktUxPerf = {
    reset() {
      state.longtasks = [];
      state.layout_shifts = [];
      state.cls = 0;
      state.click_to_paint_ms = null;
      state.raf_jank_frames = 0;
      lastFrame = performance.now();
      return true;
    },
    async measureClickToPaint(selector) {
      const el = document.querySelector(selector);
      if (!el) return null;
      const t0 = performance.now();
      el.click();
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const elapsed = Math.round((performance.now() - t0) * 100) / 100;
      state.click_to_paint_ms = elapsed;
      return elapsed;
    },
    snapshot() {
      return {
        longtasks: state.longtasks.slice(-100),
        layout_shifts: state.layout_shifts.slice(-100),
        cls: state.cls,
        click_to_paint_ms: state.click_to_paint_ms,
        raf_jank_frames: state.raf_jank_frames,
      };
    },
    stop() {
      rafActive = false;
    },
  };
  return { installed: true, already: false };
})()"""

DOM_AUDIT_PROBE_JS = r"""(() => {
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

  function resolveBackground(el) {
    const layers = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const bg = parseRgbaStr(getComputedStyle(cur).backgroundColor);
      if (bg[3] > 0) layers.push(bg);
      if (bg[3] >= 0.999) break;
      cur = cur.parentElement;
    }
    const dark = docEl.getAttribute("data-theme") === "dark"
      || (!docEl.getAttribute("data-theme") && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    let acc = dark ? [18, 18, 18, 1] : [241, 238, 230, 1];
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

  const interactive = [];
  const interactiveSel = 'button, a, select, input, textarea, [role="tab"], [role="button"]';
  for (const el of document.querySelectorAll(interactiveSel)) {
    if (isHiddenOrInert(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const cs = getComputedStyle(el);
    interactive.push({
      selector: describeEl(el),
      tag: el.tagName.toLowerCase(),
      id: el.id || "",
      role: el.getAttribute("role") || "",
      text: (el.innerText || el.value || el.getAttribute("aria-label") || "").trim().slice(0, 80),
      disabled: !!el.disabled || el.getAttribute("aria-disabled") === "true",
      rect: roundRect(r),
      parent_key: getParentKey(el),
      z_index: cs.zIndex,
      position: cs.position,
      clipped_x: r.right > vw + 1 || r.x < -1,
    });
  }

  const overflow_elements = [];
  const layoutSel = "header, header .mid, #tabs, #list, .take, .keys, .keep, footer, #box, #to, dialog[open], #tltop, #tlbar, #tlclip, .hbtn, .key, .to";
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

  const text_elements = [];
  const textSel = "button, a, h1, h2, h3, p, span, small, label, li, .what > div, .said, .reply, .key, .past, #about, #ask, #vsays, #nsays, #rsays, #wsays";
  for (const el of document.querySelectorAll(textSel)) {
    if (isHiddenOrInert(el)) continue;
    const rawText = (el.innerText || el.textContent || "").trim();
    if (!rawText) continue;
    // Skip container elements whose text is purely from child blocks we already inspect
    if (el.children.length > 0 && el.tagName === "LI") continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const cs = getComputedStyle(el);
    const op = effectiveOpacity(el);
    const overflowHidden = cs.overflowX === "hidden" || cs.overflowX === "clip" || cs.overflow === "hidden";
    const intentionalClip = el.classList.contains("clip") || el.classList.contains("past");
    const truncatedX = overflowHidden && !intentionalClip && (el.scrollWidth > el.clientWidth + 3);
    const truncatedY = (cs.overflowY === "hidden" || cs.overflowY === "clip") && !intentionalClip && (el.scrollHeight > el.clientHeight + 3);
    text_elements.push({
      selector: describeEl(el),
      text: rawText.slice(0, 80),
      rect: roundRect(r),
      color: cs.color,
      background_color: resolveBackground(el),
      font_size_px: Math.round(parseFloat(cs.fontSize || "14") * 100) / 100,
      font_weight: parseInt(cs.fontWeight || "400", 10) || 400,
      opacity: op,
      disabled: Boolean(el.disabled || el.closest('[disabled],[aria-disabled="true"]')),
      truncated: truncatedX || truncatedY,
      scroll_width: Math.round(el.scrollWidth * 100) / 100,
      client_width: Math.round(el.clientWidth * 100) / 100,
    });
  }

  const canvases = [];
  for (const c of document.querySelectorAll("canvas")) {
    if (isHiddenOrInert(c)) continue;
    const r = c.getBoundingClientRect();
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
          let sampled = 0;
          const seen = new Set();
          for (let i = 0; i < data.length; i += 12) {
            sampled += 1;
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
          c.__zpktSampled = sampled;
        }
      } else {
        nonEmpty = 0;
      }
    } catch (_) {}
    canvases.push({
      selector: describeEl(c),
      rect: roundRect(r),
      pixel_width: c.width || 0,
      pixel_height: c.height || 0,
      non_empty_samples: nonEmpty,
      total_samples: c.__zpktSampled || 0,
      unique_colors: uniqueColors,
    });
  }

  const hidden_canvases = [];
  for (const c of document.querySelectorAll(".wave canvas, #tlrows canvas, #tlclip canvas")) {
    const parentBox = c.closest(".wave, #tlrows, #tlclip");
    if (!parentBox || isHiddenOrInert(parentBox)) continue;
    const pr = parentBox.getBoundingClientRect();
    if (pr.width < 20 || pr.height < 12) continue;
    const cs = getComputedStyle(c);
    const r = c.getBoundingClientRect();
    const invisible = cs.display === "none" || cs.visibility === "hidden" || effectiveOpacity(c) < 0.05;
    const zeroSize = r.width < 2 || r.height < 2 || (c.width || 0) === 0 || (c.height || 0) === 0;
    if (invisible || zeroSize) {
      hidden_canvases.push({
        selector: describeEl(c),
        container: describeEl(parentBox),
        invisible,
        zero_size: zeroSize,
        rect: roundRect(r),
        pixel_width: c.width || 0,
        pixel_height: c.height || 0,
      });
    }
  }

  const select_truncations = [];
  try {
    const measureCanvas = document.createElement("canvas");
    const mctx = measureCanvas.getContext("2d");
    if (mctx) {
      for (const sel of document.querySelectorAll("select")) {
        if (isHiddenOrInert(sel)) continue;
        const r = sel.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        const opt = sel.options && sel.selectedIndex >= 0 ? sel.options[sel.selectedIndex] : null;
        const label = (opt ? opt.textContent : sel.value || "").trim();
        if (!label) continue;
        const cs = getComputedStyle(sel);
        mctx.font = `${cs.fontWeight || "400"} ${cs.fontSize || "14px"} ${cs.fontFamily || "sans-serif"}`;
        const textW = Math.round(mctx.measureText(label).width * 100) / 100;
        const availW = Math.round(Math.max(0, sel.clientWidth - 18) * 100) / 100;
        if (textW > availW + 4) {
          select_truncations.push({
            selector: describeEl(sel),
            text: label.slice(0, 80),
            text_width: textW,
            available_width: availW,
            client_width: Math.round(sel.clientWidth * 100) / 100,
          });
        }
      }
    }
  } catch (_) {}

  const occlusions = [];
  for (const modal of document.querySelectorAll("dialog[open], #tlclip:not([hidden])")) {
    if (isHiddenOrInert(modal)) continue;
    const mr = modal.getBoundingClientRect();
    if (mr.width < 20 || mr.height < 20) continue;
    const pts = [];
    // Sample modal center and interactive controls inside the modal
    pts.push({ x: mr.left + mr.width * 0.5, y: mr.top + mr.height * 0.5, label: describeEl(modal) });
    pts.push({ x: mr.left + mr.width * 0.5, y: Math.min(vh - 4, mr.bottom - 16), label: describeEl(modal) + " (bottom)" });
    for (const ctrl of modal.querySelectorAll("button, input, select, h2, h3, p")) {
      if (isHiddenOrInert(ctrl)) continue;
      const cr = ctrl.getBoundingClientRect();
      if (cr.width < 4 || cr.height < 4) continue;
      pts.push({ x: cr.left + cr.width * 0.5, y: cr.top + cr.height * 0.5, label: describeEl(ctrl) });
    }
    const seenOcc = new Set();
    for (const pt of pts.slice(0, 12)) {
      if (pt.x < 1 || pt.x >= vw - 1 || pt.y < 1 || pt.y >= vh - 1) continue;
      const stack = document.elementsFromPoint ? document.elementsFromPoint(pt.x, pt.y) : [document.elementFromPoint(pt.x, pt.y)];
      const top = stack && stack[0];
      if (!top || top === modal || modal.contains(top) || top === document.documentElement || top === document.body) continue;
      const tcs = getComputedStyle(top);
      const occSel = describeEl(top);
      if (seenOcc.has(occSel)) continue;
      seenOcc.add(occSel);
      occlusions.push({
        target: pt.label,
        modal: describeEl(modal),
        occluder: occSel,
        occluder_position: tcs.position,
        occluder_z: tcs.zIndex,
        point: { x: Math.round(pt.x), y: Math.round(pt.y) },
      });
    }
    // Also detect high-z-index fixed overlays (e.g. virtual keyboard / runaway playhead) colliding with open modals
    for (const fixedEl of document.querySelectorAll("body *")) {
      if (fixedEl === modal || modal.contains(fixedEl) || fixedEl.contains(modal) || isHiddenOrInert(fixedEl)) continue;
      const fcs = getComputedStyle(fixedEl);
      if (fcs.position !== "fixed") continue;
      const fz = parseInt(fcs.zIndex || "0", 10) || 0;
      if (fz < 1000) continue;
      const fr = fixedEl.getBoundingClientRect();
      const ow = Math.min(mr.right, fr.right) - Math.max(mr.left, fr.left);
      const oh = Math.min(mr.bottom, fr.bottom) - Math.max(mr.top, fr.top);
      if (ow >= 4 && oh >= 4) {
        const occSel = describeEl(fixedEl);
        if (!seenOcc.has(occSel)) {
          seenOcc.add(occSel);
          occlusions.push({
            target: describeEl(modal),
            modal: describeEl(modal),
            occluder: occSel,
            occluder_position: fcs.position,
            occluder_z: fcs.zIndex,
            overlap_px: [Math.round(ow), Math.round(oh)],
          });
        }
      }
    }
  }

  // State coherence & ARIA sync probes
  const bodyEl = document.body;
  const hdrEl = document.querySelector("header");
  const ftrEl = document.querySelector("footer");
  const tabWhole = document.getElementById("tab-whole");
  const tabChat = document.getElementById("tab-chat");
  const paneWhole = document.getElementById("whole");
  const paneChat = document.getElementById("chat");
  const selectedWhole = tabWhole?.getAttribute("aria-selected") === "true";
  const selectedChat = tabChat?.getAttribute("aria-selected") === "true";
  const paneWholeVisible = !!(paneWhole && !isHiddenOrInert(paneWhole));
  const paneChatVisible = !!(paneChat && !isHiddenOrInert(paneChat));
  const tabPaneMismatch = (selectedWhole && (!paneWholeVisible || paneChatVisible))
    || (selectedChat && (!paneChatVisible || paneWholeVisible));

  const refBtn = document.getElementById("ref-btn");
  const refDlg = document.getElementById("reference");
  const refInfo = document.getElementById("rinfo");
  const refSays = (document.getElementById("rsays")?.textContent || "").toLowerCase();
  const refBadgeMismatch = !!(
    refBtn && refBtn.classList.contains("on")
    && refDlg && refDlg.open
    && refInfo && refInfo.hidden
    && refSays.includes("no reference")
  );

  const doubleActiveKeys = [];
  for (const keysBox of document.querySelectorAll(".take .keys")) {
    if (isHiddenOrInert(keysBox)) continue;
    const pressed = [...keysBox.querySelectorAll('.key[aria-pressed="true"]')].filter((k) => !isHiddenOrInert(k));
    if (pressed.length > 1) {
      doubleActiveKeys.push({
        selector: describeEl(keysBox),
        pressed_count: pressed.length,
        labels: pressed.map((k) => (k.textContent || "").trim().slice(0, 30)),
      });
    }
  }

  const coherence = {
    body_bg: bodyEl ? resolveBackground(bodyEl) : "",
    header_bg: hdrEl && !isHiddenOrInert(hdrEl) ? resolveBackground(hdrEl) : "",
    footer_bg: ftrEl && !isHiddenOrInert(ftrEl) ? resolveBackground(ftrEl) : "",
    dark_theme: docEl.getAttribute("data-theme") === "dark"
      || (!docEl.getAttribute("data-theme") && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches),
    tab_pane_mismatch: tabPaneMismatch,
    active_tab: selectedWhole ? "song" : "chat",
    pane_whole_visible: paneWholeVisible,
    pane_chat_visible: paneChatVisible,
    ref_badge_mismatch: refBadgeMismatch,
    double_active_keys: doubleActiveKeys,
  };

  const spinners = [...document.querySelectorAll('.thinks, .busy, .waits, [aria-busy="true"]')]
    .filter((el) => !isHiddenOrInert(el))
    .map((el) => describeEl(el));

  const openModals = [...document.querySelectorAll("dialog[open], #tlclip:not([hidden])")].map((el) => ({
    selector: describeEl(el),
    rect: roundRect(el.getBoundingClientRect()),
  }));

  const songSel = document.getElementById("song");
  const aboutEl = document.getElementById("about");
  const headEl = document.querySelector(".take .head") || document.getElementById("tlhead");
  const player = typeof Player !== "undefined" ? {
    playing: !!Player.playing,
    wanted: !!Player.wanted,
    pos: Number(Player.position ? Player.position() : 0),
  } : null;

  return {
    viewport: {
      width: vw,
      height: vh,
      scrollWidth: docEl.scrollWidth,
      scrollHeight: docEl.scrollHeight,
      devicePixelRatio: window.devicePixelRatio || 1,
    },
    theme: docEl.getAttribute("data-theme") || "system",
    interactive,
    overflow_elements,
    text_elements: text_elements.slice(0, 120),
    select_truncations,
    canvases,
    hidden_canvases,
    occlusions,
    coherence,
    spinners,
    body_works: document.body ? document.body.classList.contains("works") : false,
    open_modals: openModals,
    header: {
      song: songSel ? songSel.value : "",
      about: aboutEl ? aboutEl.textContent.trim() : "",
      active_tab: document.getElementById("tab-whole")?.getAttribute("aria-selected") === "true" ? "song" : "chat",
    },
    playhead: headEl ? {
      selector: describeEl(headEl),
      rect: roundRect(headEl.getBoundingClientRect()),
      transform: getComputedStyle(headEl).transform,
    } : null,
    player,
  };
})()"""


@dataclass
class OracleThresholds:
    """Configurable thresholds for deterministic usability & jank checks."""

    min_tap_target_px: float = 44.0
    mobile_max_viewport_width: float = 600.0
    overflow_tolerance_px: float = 1.0
    min_overlap_px: float = 2.0
    min_overlap_area_px2: float = 4.0
    min_contrast_normal: float = 4.5
    min_contrast_large: float = 3.0
    zero_contrast_ratio: float = 1.25
    min_visible_opacity: float = 0.05
    max_longtask_ms: float = 100.0
    critical_longtask_ms: float = 200.0
    max_cls: float = 0.1
    critical_cls: float = 0.25
    max_click_to_paint_ms: float = 100.0
    critical_click_to_paint_ms: float = 250.0


@dataclass
class OracleFinding:
    """Single usability defect detected by an oracle."""

    oracle: str
    severity: str
    selector: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AuditResult:
    """Aggregated result of running all usability oracles on a DOM + perf snapshot."""

    passed: bool
    jank_detected: bool
    score: float
    counts_by_oracle: dict[str, int]
    counts_by_severity: dict[str, int]
    findings: list[OracleFinding]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "jank_detected": self.jank_detected,
            "score": self.score,
            "counts_by_oracle": dict(self.counts_by_oracle),
            "counts_by_severity": dict(self.counts_by_severity),
            "findings": [f.to_dict() for f in self.findings],
        }


_RGBA_RE = re.compile(
    r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)",
    re.IGNORECASE,
)


def parse_rgba(color_str: str) -> tuple[float, float, float, float] | None:
    """Parse CSS rgb()/rgba() or #hex color strings into (r, g, b, a) with RGB in [0, 255] and a in [0, 1]."""
    s = (color_str or "").strip()
    m = _RGBA_RE.match(s)
    if m:
        r, g, b = float(m.group(1)), float(m.group(2)), float(m.group(3))
        a = float(m.group(4)) if m.group(4) is not None else 1.0
        return (
            max(0.0, min(255.0, r)),
            max(0.0, min(255.0, g)),
            max(0.0, min(255.0, b)),
            max(0.0, min(1.0, a)),
        )
    if s.startswith("#"):
        hx = s[1:]
        if len(hx) == 3:
            return (int(hx[0] * 2, 16), int(hx[1] * 2, 16), int(hx[2] * 2, 16), 1.0)
        if len(hx) == 4:
            return (
                int(hx[0] * 2, 16),
                int(hx[1] * 2, 16),
                int(hx[2] * 2, 16),
                int(hx[3] * 2, 16) / 255.0,
            )
        if len(hx) == 6:
            return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), 1.0)
        if len(hx) == 8:
            return (
                int(hx[0:2], 16),
                int(hx[2:4], 16),
                int(hx[4:6], 16),
                int(hx[6:8], 16) / 255.0,
            )
    return None


def composite_rgba(
    fg: tuple[float, float, float, float],
    bg: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """Alpha-composite foreground RGBA over background RGBA."""
    fa = fg[3]
    ba = bg[3]
    out_a = fa + ba * (1.0 - fa)
    if out_a <= 0.0:
        return (0.0, 0.0, 0.0, 0.0)
    r = (fg[0] * fa + bg[0] * ba * (1.0 - fa)) / out_a
    g = (fg[1] * fa + bg[1] * ba * (1.0 - fa)) / out_a
    b = (fg[2] * fa + bg[2] * ba * (1.0 - fa)) / out_a
    return (r, g, b, out_a)


def relative_luminance(rgb: tuple[float, float, float]) -> float:
    """Compute WCAG 2.1 relative luminance for 8-bit sRGB channels."""

    def linearize(channel: float) -> float:
        c = max(0.0, min(255.0, channel)) / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = linearize(rgb[0]), linearize(rgb[1]), linearize(rgb[2])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(
    fg: tuple[float, float, float, float],
    bg: tuple[float, float, float, float],
) -> float:
    """Compute WCAG 2.1 contrast ratio between foreground and background RGBA colors."""
    effective_fg = composite_rgba(fg, bg) if fg[3] < 1.0 else fg
    l1 = relative_luminance((effective_fg[0], effective_fg[1], effective_fg[2]))
    l2 = relative_luminance((bg[0], bg[1], bg[2]))
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _rect_intersection(a: dict[str, Any], b: dict[str, Any]) -> tuple[float, float, float]:
    """Return (overlap_width, overlap_height, overlap_area) for two {x, y, width, height} rects."""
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


def evaluate_tap_targets(
    snapshot: dict[str, Any],
    thresholds: OracleThresholds | None = None,
) -> list[OracleFinding]:
    """Flag visible interactive elements smaller than 44x44 px on mobile viewports."""
    cfg = thresholds or OracleThresholds()
    viewport = snapshot.get("viewport") or {}
    vw = float(viewport.get("width", 430.0))
    if vw > cfg.mobile_max_viewport_width:
        return []

    findings: list[OracleFinding] = []
    for item in snapshot.get("interactive") or []:
        rect = item.get("rect") or {}
        w = float(rect.get("width", 0.0))
        h = float(rect.get("height", 0.0))
        if w <= 0.0 and h <= 0.0:
            continue
        if w + 0.5 < cfg.min_tap_target_px or h + 0.5 < cfg.min_tap_target_px:
            min_dim = min(w, h)
            if min_dim < 28.0:
                severity = "critical"
            elif min_dim < 36.0:
                severity = "high"
            else:
                severity = "medium"
            selector = str(item.get("selector") or item.get("tag") or "unknown")
            findings.append(
                OracleFinding(
                    oracle="tap_target_size",
                    severity=severity,
                    selector=selector,
                    message=(
                        f"Interactive target {selector} is {w:.1f}x{h:.1f}px "
                        f"(< {cfg.min_tap_target_px:.0f}x{cfg.min_tap_target_px:.0f}px minimum on {vw:.0f}px mobile)"
                    ),
                    details={
                        "width": w,
                        "height": h,
                        "min_required": cfg.min_tap_target_px,
                        "text": item.get("text", ""),
                    },
                )
            )
    return findings


def evaluate_horizontal_overflow(
    snapshot: dict[str, Any],
    thresholds: OracleThresholds | None = None,
) -> list[OracleFinding]:
    """Flag document horizontal overflow or elements overflowing the viewport edges."""
    cfg = thresholds or OracleThresholds()
    viewport = snapshot.get("viewport") or {}
    vw = float(viewport.get("width", 430.0))
    scroll_w = float(viewport.get("scrollWidth", vw))
    findings: list[OracleFinding] = []

    if scroll_w > vw + cfg.overflow_tolerance_px:
        excess = round(scroll_w - vw, 2)
        findings.append(
            OracleFinding(
                oracle="horizontal_overflow",
                severity="critical" if excess >= 16.0 else "high",
                selector="document.documentElement",
                message=f"Document scrollWidth ({scroll_w:.1f}px) exceeds viewport innerWidth ({vw:.1f}px) by {excess:.1f}px",
                details={"scrollWidth": scroll_w, "innerWidth": vw, "excess_px": excess},
            )
        )

    seen_selectors: set[str] = set()
    for el in snapshot.get("overflow_elements") or []:
        selector = str(el.get("selector") or "element")
        rect = el.get("rect") or {}
        right = float(rect.get("right", float(rect.get("x", 0.0)) + float(rect.get("width", 0.0))))
        left = float(rect.get("x", 0.0))
        overflows_right = bool(el.get("overflows_right")) or right > vw + cfg.overflow_tolerance_px
        overflows_left = bool(el.get("overflows_left")) or left < -cfg.overflow_tolerance_px
        clips_child_x = bool(el.get("clips_child_x"))
        if not (overflows_right or overflows_left or clips_child_x):
            continue
        seen_selectors.add(selector)
        excess = max(right - vw, -left, float(el.get("scroll_width", 0.0)) - float(el.get("client_width", 0.0)), 0.0)
        findings.append(
            OracleFinding(
                oracle="horizontal_overflow",
                severity="high" if excess >= 10.0 else "medium",
                selector=selector,
                message=f"Element {selector} overflows/clips horizontally by {excess:.1f}px (viewport {vw:.0f}px)",
                details={
                    "rect": rect,
                    "overflows_right": overflows_right,
                    "overflows_left": overflows_left,
                    "clips_child_x": clips_child_x,
                    "excess_px": round(excess, 2),
                },
            )
        )

    for item in snapshot.get("interactive") or []:
        selector = str(item.get("selector") or "control")
        if selector in seen_selectors:
            continue
        rect = item.get("rect") or {}
        right = float(rect.get("right", float(rect.get("x", 0.0)) + float(rect.get("width", 0.0))))
        left = float(rect.get("x", 0.0))
        if right > vw + cfg.overflow_tolerance_px or left < -cfg.overflow_tolerance_px:
            excess = round(max(right - vw, -left), 2)
            findings.append(
                OracleFinding(
                    oracle="horizontal_overflow",
                    severity="high",
                    selector=selector,
                    message=f"Interactive control {selector} overflows viewport edge by {excess:.1f}px",
                    details={"rect": rect, "viewport_width": vw, "excess_px": excess},
                )
            )
    return findings


def evaluate_element_overlaps(
    snapshot: dict[str, Any],
    thresholds: OracleThresholds | None = None,
) -> list[OracleFinding]:
    """Detect bounding-box collisions between sibling interactive controls."""
    cfg = thresholds or OracleThresholds()
    items = list(snapshot.get("interactive") or [])
    findings: list[OracleFinding] = []

    by_parent: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        pkey = str(item.get("parent_key") or "")
        if pkey:
            by_parent.setdefault(pkey, []).append(item)

    for pkey, siblings in by_parent.items():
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
                    severity = "critical" if ratio >= 0.35 else ("high" if ratio >= 0.12 else "medium")
                    findings.append(
                        OracleFinding(
                            oracle="element_overlap",
                            severity=severity,
                            selector=f"{sel_a} <> {sel_b}",
                            message=(
                                f"Sibling interactive controls {sel_a} and {sel_b} overlap by "
                                f"{ow:.1f}x{oh:.1f}px ({ratio * 100:.1f}% of smaller control)"
                            ),
                            details={
                                "parent_key": pkey,
                                "overlap_width": round(ow, 2),
                                "overlap_height": round(oh, 2),
                                "overlap_area": round(area, 2),
                                "overlap_ratio": round(ratio, 4),
                            },
                        )
                    )
    return findings


def evaluate_text_readability(
    snapshot: dict[str, Any],
    thresholds: OracleThresholds | None = None,
) -> list[OracleFinding]:
    """Check text truncation, invisible text, and WCAG 2.1 color contrast."""
    cfg = thresholds or OracleThresholds()
    findings: list[OracleFinding] = []

    for item in snapshot.get("text_elements") or []:
        selector = str(item.get("selector") or "text")
        text = str(item.get("text") or "")
        if not text.strip():
            continue
        opacity = float(item.get("opacity", 1.0))
        font_size = float(item.get("font_size_px", 14.0))
        font_weight = int(item.get("font_weight", 400))
        fg = parse_rgba(str(item.get("color") or ""))
        bg = parse_rgba(str(item.get("background_color") or ""))

        if opacity < cfg.min_visible_opacity or font_size < 1.0 or (fg is not None and fg[3] < cfg.min_visible_opacity):
            findings.append(
                OracleFinding(
                    oracle="invisible_text",
                    severity="critical",
                    selector=selector,
                    message=f"Text in {selector} ({text[:32]!r}) is invisible (opacity={opacity:.2f}, size={font_size:.1f}px)",
                    details={"opacity": opacity, "font_size_px": font_size, "text": text[:60]},
                )
            )
            continue

        if fg is not None and bg is not None and not bool(item.get("disabled")):
            effective_fg = (fg[0], fg[1], fg[2], fg[3] * opacity)
            ratio = contrast_ratio(effective_fg, bg)
            is_large = font_size >= 24.0 or (font_size >= 18.66 and font_weight >= 700)
            min_req = cfg.min_contrast_large if is_large else cfg.min_contrast_normal
            if ratio < cfg.zero_contrast_ratio:
                findings.append(
                    OracleFinding(
                        oracle="broken_contrast",
                        severity="critical",
                        selector=selector,
                        message=(
                            f"Near-zero contrast ({ratio:.2f}:1) on {selector} "
                            f"(fg={item.get('color')}, bg={item.get('background_color')})"
                        ),
                        details={"contrast_ratio": round(ratio, 2), "min_required": min_req, "text": text[:60]},
                    )
                )
            elif ratio < min_req:
                findings.append(
                    OracleFinding(
                        oracle="broken_contrast",
                        severity="high" if ratio < 2.5 else "medium",
                        selector=selector,
                        message=f"Low text contrast ({ratio:.2f}:1 < {min_req:.1f}:1) on {selector}",
                        details={"contrast_ratio": round(ratio, 2), "min_required": min_req, "text": text[:60]},
                    )
                )

        if bool(item.get("truncated")):
            sw = float(item.get("scroll_width", 0.0))
            cw = float(item.get("client_width", 0.0))
            findings.append(
                OracleFinding(
                    oracle="text_truncation",
                    severity="medium" if sw - cw < 40.0 else "high",
                    selector=selector,
                    message=f"Text in {selector} ({text[:32]!r}) is truncated/clipped ({sw:.0f}px > {cw:.0f}px)",
                    details={"scroll_width": sw, "client_width": cw, "text": text[:60]},
                )
            )

    for sel in snapshot.get("select_truncations") or []:
        selector = str(sel.get("selector") or "select")
        text = str(sel.get("text") or "")
        tw = float(sel.get("text_width", 0.0))
        aw = float(sel.get("available_width", 0.0))
        if tw > aw + 4.0:
            findings.append(
                OracleFinding(
                    oracle="text_truncation",
                    severity="high" if tw - aw >= 30.0 else "medium",
                    selector=selector,
                    message=f"Select label in {selector} ({text[:32]!r}) is truncated ({tw:.0f}px > {aw:.0f}px available)",
                    details={"text_width": tw, "available_width": aw, "text": text[:60]},
                )
            )

    return findings


def evaluate_canvases(snapshot: dict[str, Any]) -> list[OracleFinding]:
    """Flag visible blank canvases and hidden/zero-dimension canvases inside active waveform/timeline slots."""
    findings: list[OracleFinding] = []
    for c in snapshot.get("canvases") or []:
        rect = c.get("rect") or {}
        w = float(rect.get("width", 0.0))
        h = float(rect.get("height", 0.0))
        non_empty = int(c.get("non_empty_samples", -1))
        total_samples = int(c.get("total_samples", 0))
        unique_colors = int(c.get("unique_colors", 0))
        selector = str(c.get("selector") or "canvas")
        is_solid_flat = total_samples > 0 and non_empty >= int(total_samples * 0.98) and unique_colors <= 1
        if w >= 40.0 and h >= 20.0 and (non_empty == 0 or is_solid_flat):
            findings.append(
                OracleFinding(
                    oracle="blank_canvas",
                    severity="high",
                    selector=selector,
                    message=f"Canvas {selector} ({w:.0f}x{h:.0f}px) rendered blank ({non_empty} non-empty samples, {unique_colors} colors)",
                    details={"rect": rect, "non_empty_samples": non_empty, "unique_colors": unique_colors},
                )
            )
    for hc in snapshot.get("hidden_canvases") or []:
        selector = str(hc.get("selector") or "canvas")
        container = str(hc.get("container") or "")
        reason = "invisible" if hc.get("invisible") else "zero-dimension"
        findings.append(
            OracleFinding(
                oracle="blank_canvas",
                severity="high",
                selector=selector,
                message=f"Canvas {selector} inside visible {container} is {reason}",
                details=dict(hc),
            )
        )
    return findings


def evaluate_state_coherence(snapshot: dict[str, Any]) -> list[OracleFinding]:
    """Detect theme leaks, tab/pane ARIA desync, reference badge contradictions, and double-active A/B keys."""
    coh = snapshot.get("coherence") or {}
    if not coh:
        return []
    findings: list[OracleFinding] = []

    if coh.get("tab_pane_mismatch"):
        findings.append(
            OracleFinding(
                oracle="stale_state",
                severity="critical",
                selector="#tabs",
                message=(
                    f"Active tab ({coh.get('active_tab')}) contradicts visible pane "
                    f"(chat_visible={coh.get('pane_chat_visible')}, song_visible={coh.get('pane_whole_visible')})"
                ),
                details={
                    "active_tab": coh.get("active_tab"),
                    "pane_chat_visible": coh.get("pane_chat_visible"),
                    "pane_whole_visible": coh.get("pane_whole_visible"),
                },
            )
        )

    if coh.get("ref_badge_mismatch"):
        findings.append(
            OracleFinding(
                oracle="stale_state",
                severity="high",
                selector="#ref-btn",
                message="Reference header badge is marked active (.on) while the open Reference dialog reports no reference attached",
                details={"ref_badge_mismatch": True},
            )
        )

    for dup in coh.get("double_active_keys") or []:
        findings.append(
            OracleFinding(
                oracle="stale_state",
                severity="high",
                selector=str(dup.get("selector") or ".keys"),
                message=f"Multiple A/B keys ({dup.get('pressed_count')}) are simultaneously marked active (aria-pressed=true)",
                details=dict(dup),
            )
        )

    body_bg = parse_rgba(str(coh.get("body_bg") or ""))
    if body_bg is not None:
        body_lum = relative_luminance((body_bg[0], body_bg[1], body_bg[2]))
        if body_lum < 0.15:
            for chrome_name, key in (("header", "header_bg"), ("footer", "footer_bg")):
                c_bg = parse_rgba(str(coh.get(key) or ""))
                if c_bg is not None:
                    c_lum = relative_luminance((c_bg[0], c_bg[1], c_bg[2]))
                    if c_lum > 0.70:
                        findings.append(
                            OracleFinding(
                                oracle="stale_state",
                                severity="high",
                                selector=chrome_name,
                                message=(
                                    f"Partial dark-mode leak: {chrome_name} has bright background "
                                    f"(luminance={c_lum:.2f}) while page body is dark (luminance={body_lum:.2f})"
                                ),
                                details={
                                    "chrome": chrome_name,
                                    "chrome_luminance": round(c_lum, 3),
                                    "body_luminance": round(body_lum, 3),
                                },
                            )
                        )
    return findings


def evaluate_stacking_occlusion(snapshot: dict[str, Any]) -> list[OracleFinding]:
    """Flag open dialogs/popovers occluded by foreign fixed overlays or z-index collisions."""
    findings: list[OracleFinding] = []
    seen: set[tuple[str, str]] = set()
    for occ in snapshot.get("occlusions") or []:
        modal = str(occ.get("modal") or "dialog")
        occluder = str(occ.get("occluder") or "overlay")
        key = (modal, occluder)
        if key in seen:
            continue
        seen.add(key)
        is_dialog = modal.startswith("dialog")
        oracle = "modal_collision" if is_dialog else "broken_zindex_or_clip"
        findings.append(
            OracleFinding(
                oracle=oracle,
                severity="critical",
                selector=f"{occluder} -> {modal}",
                message=f"Open surface {modal} is occluded at {occ.get('target')} by {occluder} (pos={occ.get('occluder_position')}, z={occ.get('occluder_z')})",
                details=dict(occ),
            )
        )
    return findings


def evaluate_performance_jank(
    metrics: dict[str, Any] | None,
    thresholds: OracleThresholds | None = None,
) -> list[OracleFinding]:
    """Evaluate main-thread longtasks (>100ms), CLS score (>0.1), and click-to-paint latency (>100ms)."""
    if not metrics:
        return []
    cfg = thresholds or OracleThresholds()
    findings: list[OracleFinding] = []

    for task in metrics.get("longtasks") or []:
        dur = float(task.get("duration", 0.0))
        if dur > cfg.max_longtask_ms:
            findings.append(
                OracleFinding(
                    oracle="main_thread_jank",
                    severity="critical" if dur >= cfg.critical_longtask_ms else "high",
                    selector="main-thread",
                    message=f"Long task blocked main thread for {dur:.1f}ms (> {cfg.max_longtask_ms:.0f}ms)",
                    details={"duration_ms": dur, "start_time": task.get("startTime", 0.0)},
                )
            )

    cls_score = float(metrics.get("cls", 0.0))
    if cls_score > cfg.max_cls:
        findings.append(
            OracleFinding(
                oracle="layout_shift_cls",
                severity="critical" if cls_score >= cfg.critical_cls else "high",
                selector="document",
                message=f"Cumulative Layout Shift (CLS) is {cls_score:.3f} (> {cfg.max_cls:.2f})",
                details={"cls": cls_score, "shifts": len(metrics.get("layout_shifts") or [])},
            )
        )

    ctp = metrics.get("click_to_paint_ms")
    if ctp is not None and float(ctp) > cfg.max_click_to_paint_ms:
        ctp_val = float(ctp)
        findings.append(
            OracleFinding(
                oracle="click_to_paint_latency",
                severity="critical" if ctp_val >= cfg.critical_click_to_paint_ms else "high",
                selector="interaction",
                message=f"Click-to-paint latency was {ctp_val:.1f}ms (> {cfg.max_click_to_paint_ms:.0f}ms)",
                details={"click_to_paint_ms": ctp_val},
            )
        )

    return findings


def evaluate_dom_audit(
    snapshot: dict[str, Any],
    metrics: dict[str, Any] | None = None,
    thresholds: OracleThresholds | None = None,
    extra_findings: list[OracleFinding] | None = None,
) -> AuditResult:
    """Run all deterministic usability & jank oracles and return a scored AuditResult."""
    cfg = thresholds or OracleThresholds()
    findings: list[OracleFinding] = []
    findings.extend(evaluate_tap_targets(snapshot, cfg))
    findings.extend(evaluate_horizontal_overflow(snapshot, cfg))
    findings.extend(evaluate_element_overlaps(snapshot, cfg))
    findings.extend(evaluate_text_readability(snapshot, cfg))
    findings.extend(evaluate_canvases(snapshot))
    findings.extend(evaluate_state_coherence(snapshot))
    findings.extend(evaluate_stacking_occlusion(snapshot))
    findings.extend(evaluate_performance_jank(metrics, cfg))
    if extra_findings:
        seen = {(f.oracle, f.selector) for f in findings}
        for ef in extra_findings:
            key = (ef.oracle, ef.selector)
            if key not in seen:
                findings.append(ef)
                seen.add(key)

    counts_by_oracle: dict[str, int] = {}
    counts_by_severity: dict[str, int] = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    penalties = {"critical": 25.0, "high": 12.0, "medium": 5.0, "low": 2.0}
    deduction = 0.0
    for f in findings:
        counts_by_oracle[f.oracle] = counts_by_oracle.get(f.oracle, 0) + 1
        counts_by_severity[f.severity] = counts_by_severity.get(f.severity, 0) + 1
        deduction += penalties.get(f.severity, 5.0)

    score = round(max(0.0, 100.0 - deduction), 1)
    if math.isnan(score):
        score = 0.0
    jank_detected = len(findings) > 0
    return AuditResult(
        passed=not jank_detected,
        jank_detected=jank_detected,
        score=score,
        counts_by_oracle=counts_by_oracle,
        counts_by_severity=counts_by_severity,
        findings=findings,
    )


# ---- CDP helper wrappers -------------------------------------------------------------------------


def install_perf_observers(cdp: Any) -> dict[str, Any]:
    """Install PerformanceObserver hooks (longtask, layout-shift, click-to-paint) in the active tab."""
    res = cdp.evaluate(INSTALL_PERF_OBSERVERS_JS, await_promise=False)
    return dict(res) if isinstance(res, dict) else {"installed": False}


def reset_perf_observers(cdp: Any) -> None:
    """Reset accumulated performance entries before measuring a scenario."""
    cdp.evaluate("window.__zpktUxPerf ? window.__zpktUxPerf.reset() : false", await_promise=False)


def run_dom_audit(cdp: Any) -> dict[str, Any]:
    """Collect a full DOM layout, tap-target, contrast, canvas, and modal snapshot via CDP."""
    res = cdp.evaluate(DOM_AUDIT_PROBE_JS, await_promise=False)
    return dict(res) if isinstance(res, dict) else {}


def collect_perf_metrics(cdp: Any) -> dict[str, Any]:
    """Read accumulated longtask, CLS, click-to-paint, and rAF jank metrics via CDP."""
    res = cdp.evaluate(
        "window.__zpktUxPerf ? window.__zpktUxPerf.snapshot() : {longtasks: [], layout_shifts: [], cls: 0, click_to_paint_ms: null, raf_jank_frames: 0}",
        await_promise=False,
    )
    return dict(res) if isinstance(res, dict) else {}


def measure_click_to_paint(cdp: Any, selector: str) -> float | None:
    """Measure click-to-next-paint latency in milliseconds for a selector."""
    import json

    expr = f"window.__zpktUxPerf ? window.__zpktUxPerf.measureClickToPaint({json.dumps(selector)}) : null"
    val = cdp.evaluate(expr, await_promise=True)
    return float(val) if isinstance(val, (int, float)) else None
