"""High-frequency browser time-series collector and deterministic jank evaluators for /daw/chat.

Pure Python 3.9+ stdlib + pure-JS CDP probes (zero pip dependencies).

Collects over a ~1.0-1.5s capture window:
  1. 60 Hz frame-pacing via requestAnimationFrame (frame_count, p95_frame_ms, max_freeze_ms,
     dropped_frames_over_25ms, stall_bursts_over_100ms).
  2. Input-to-effect causality (MutationObserver, fetch hook, focus/tab/modal/Player deltas
     and target element state changes after probe_action).
  3. ~25 Hz element trajectories every ~40 ms for playhead (.take .head, #tlhead) and key
     layout anchors (header, #tabs, footer, #list, first .take, #tltop, #tlrows, #vlist,
     open modals) -> playhead velocity/bounds/duplicates + anchor Y-jump detection.
  4. Spinner / busy liveness timer tracking stagnant_busy_ms for .thinks, .busy, .waits,
     and [aria-busy="true"] with zero text/turn progress.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ux_oracles import OracleFinding

START_HF_RECORDER_JS = r"""(async () => {
  if (window.__zpktHfRecorder && typeof window.__zpktHfRecorder.abort === "function") {
    try { window.__zpktHfRecorder.abort(); } catch (_) {}
  }

  function describeEl(el) {
    if (!el || el.nodeType !== 1) return "";
    const tag = el.tagName ? el.tagName.toLowerCase() : "el";
    if (el.id) return tag + "#" + el.id;
    const cls = typeof el.className === "string"
      ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).join(".")
      : "";
    return tag + (cls ? "." + cls : "");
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

  function parseTransformTx(tf) {
    if (!tf || tf === "none") return 0;
    const m3 = tf.match(/matrix3d\(([^)]+)\)/);
    if (m3) {
      const p = m3[1].split(",").map((v) => parseFloat(v.trim()));
      return Number.isFinite(p[12]) ? p[12] : 0;
    }
    const m2 = tf.match(/matrix\(([^)]+)\)/);
    if (m2) {
      const p = m2[1].split(",").map((v) => parseFloat(v.trim()));
      return Number.isFinite(p[4]) ? p[4] : 0;
    }
    const mx = tf.match(/translateX\(\s*([-\d.]+)/i);
    if (mx) {
      const v = parseFloat(mx[1]);
      return Number.isFinite(v) ? v : 0;
    }
    return 0;
  }

  function activeTab() {
    const whole = document.getElementById("tab-whole");
    return whole && whole.getAttribute("aria-selected") === "true" ? "song" : "chat";
  }

  function openModalsList() {
    return [...document.querySelectorAll("dialog[open], #tlclip:not([hidden])")]
      .filter((el) => !isHiddenOrInert(el))
      .map((el) => describeEl(el))
      .sort();
  }

  function readPlayer() {
    if (typeof Player === "undefined") return null;
    try {
      return {
        playing: !!Player.playing,
        wanted: !!Player.wanted,
        pos: Math.round(Number(Player.position ? Player.position() : 0) * 1000) / 1000,
      };
    } catch (_) {
      return null;
    }
  }

  function snapshotTarget(selector) {
    if (!selector) return null;
    let el = null;
    try { el = document.querySelector(selector); } catch (_) {}
    if (!el) return { exists: false, enabled: false };
    const disabled = !!el.disabled || el.getAttribute("aria-disabled") === "true";
    return {
      exists: true,
      enabled: !disabled,
      aria_pressed: el.getAttribute("aria-pressed"),
      aria_selected: el.getAttribute("aria-selected"),
      class_name: typeof el.className === "string" ? el.className : "",
      text: (el.innerText || el.textContent || el.value || "").trim().slice(0, 80),
    };
  }

  const ANCHOR_SELECTORS = [
    ["header", "header"],
    ["tabs", "#tabs"],
    ["tabs_btn", "#tabs button"],
    ["footer", "footer"],
    ["list", "#list"],
    ["first_take", "#list .take"],
    ["tltop", "#tltop"],
    ["tlrows", "#tlrows"],
    ["vlist", "#vlist"],
    ["open_modal", "dialog[open], #tlclip:not([hidden])"],
  ];

  const state = {
    active: true,
    t0: performance.now(),
    postInjectTs: null,
    probeStartTs: null,
    probeSelector: null,
    frameDeltas: [],
    lastFrameTs: null,
    rafId: 0,
    intervalId: 0,
    mutationCount: 0,
    mutationTimestamps: [],
    fetchCount: 0,
    fetchTimestamps: [],
    baselineTab: activeTab(),
    baselineModals: openModalsList(),
    baselineFocus: describeEl(document.activeElement),
    baselinePlayer: readPlayer(),
    baselineTarget: null,
    userScrolled: false,
    cls: 0,
    anchorTrajectories: {},
    playheadSamples: [],
    busyStartTs: null,
    busyProgressSig: null,
    busyProgressEvents: 0,
    busySampleCount: 0,
    maxStagnantBusyMs: 0,
    lastBusySelectors: [],
    busyStillActive: false,
  };

  for (const [key] of ANCHOR_SELECTORS) {
    state.anchorTrajectories[key] = [];
  }

  function busyProgressSignature() {
    const list = document.getElementById("list");
    const takeCount = list ? list.querySelectorAll(".take").length : 0;
    const completedAns = list ? list.querySelectorAll(".ans:not(.thinks)").length : 0;
    let listNonBusyLen = 0;
    if (list) {
      for (const ch of list.children) {
        if (!ch.matches('.thinks, .busy, .waits, [aria-busy="true"]') && !ch.querySelector(".thinks")) {
          listNonBusyLen += (ch.textContent || "").trim().length;
        }
      }
    }
    const vsays = document.getElementById("vsays")?.textContent?.trim() || "";
    const nsays = document.getElementById("nsays")?.textContent?.trim() || "";
    return `${takeCount}|${completedAns}|${listNonBusyLen}|${vsays}|${nsays}`;
  }

  function samplePlayhead(now) {
    const tab = activeTab();
    const wave = document.querySelector("#list .take.qa-synth .wave") || document.querySelector("#list .take .wave");
    const takeHeads = wave ? [...wave.querySelectorAll(".head")] : [];
    const tlHead = document.getElementById("tlhead");
    const tlBar = document.getElementById("tlrows") || document.getElementById("whole");

    let headEl = null;
    let containerEl = null;
    let headCount = 0;
    if (tab === "song" && tlHead && !isHiddenOrInert(tlHead.parentElement)) {
      headEl = tlHead;
      containerEl = tlBar;
      headCount = document.querySelectorAll("#tlhead").length;
    } else if (takeHeads.length > 0) {
      headEl = takeHeads[0];
      containerEl = wave;
      headCount = takeHeads.length;
    } else if (tlHead) {
      headEl = tlHead;
      containerEl = tlBar;
      headCount = 1;
    }

    const uiPlayTake = [...document.querySelectorAll('#list .take .play[aria-pressed="true"]')]
      .some((el) => !isHiddenOrInert(el));
    const hearBtn = document.getElementById("hear");
    const uiPlaySong = !!(hearBtn && !isHiddenOrInert(hearBtn) && hearBtn.getAttribute("aria-pressed") === "true");
    const uiPlaying = uiPlayTake || uiPlaySong;
    const player = readPlayer();

    if (!headEl) {
      state.playheadSamples.push({
        t: Math.round((now - state.t0) * 100) / 100,
        post_inject: state.postInjectTs === null || now >= state.postInjectTs,
        selector: "",
        exists: false,
        visible: false,
        hidden: true,
        x: null,
        tx: 0,
        out_of_bounds: false,
        head_count: 0,
        ui_playing: uiPlaying,
        player_playing: !!(player && player.playing),
        player_pos: player ? player.pos : 0,
      });
      return;
    }

    const cs = getComputedStyle(headEl);
    const r = headEl.getBoundingClientRect();
    const hidden = isHiddenOrInert(headEl)
      || parseFloat(cs.opacity || "1") < 0.05
      || (r.width === 0 && r.height === 0);
    const tx = parseTransformTx(cs.transform);
    let outOfBounds = false;
    let relX = Math.round(r.x * 100) / 100;
    if (containerEl) {
      const cr = containerEl.getBoundingClientRect();
      if (cr.width > 0) {
        relX = Math.round((r.x - cr.x) * 100) / 100;
        if (!hidden && (r.right < cr.left - 2 || r.left > cr.right + 2)) {
          outOfBounds = true;
        }
      }
    }

    state.playheadSamples.push({
      t: Math.round((now - state.t0) * 100) / 100,
      post_inject: state.postInjectTs === null || now >= state.postInjectTs,
      selector: describeEl(headEl),
      exists: true,
      visible: !hidden,
      hidden,
      x: relX,
      tx: Math.round(tx * 100) / 100,
      out_of_bounds: outOfBounds,
      head_count: headCount,
      ui_playing: uiPlaying,
      player_playing: !!(player && player.playing),
      player_pos: player ? player.pos : 0,
    });
  }

  function sampleAnchors(now) {
    const tRel = Math.round((now - state.t0) * 100) / 100;
    for (const [key, sel] of ANCHOR_SELECTORS) {
      let el = null;
      try { el = document.querySelector(sel); } catch (_) {}
      if (!el || isHiddenOrInert(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.width === 0 && r.height === 0) continue;
      const cs = getComputedStyle(el);
      const arr = state.anchorTrajectories[key];
      if (arr.length < 120) {
        arr.push({
          t: tRel,
          x: Math.round(r.x * 100) / 100,
          y: Math.round(r.y * 100) / 100,
          w: Math.round(r.width * 100) / 100,
          h: Math.round(r.height * 100) / 100,
          tf: cs.transform === "none" ? "" : cs.transform,
        });
      }
    }
  }

  function sampleBusy(now) {
    const busyEls = [...document.querySelectorAll('.thinks, .busy, .waits, [aria-busy="true"]')]
      .filter((el) => !isHiddenOrInert(el));
    const sels = busyEls.map((el) => describeEl(el));
    state.lastBusySelectors = sels;
    state.busyStillActive = sels.length > 0;
    if (sels.length > 0) {
      state.busySampleCount += 1;
      const sig = busyProgressSignature();
      if (state.busyStartTs === null) {
        state.busyStartTs = now;
        state.busyProgressSig = sig;
      } else if (sig !== state.busyProgressSig) {
        state.busyProgressEvents += 1;
        state.busyStartTs = now;
        state.busyProgressSig = sig;
      } else {
        const elapsed = now - state.busyStartTs;
        if (elapsed > state.maxStagnantBusyMs) {
          state.maxStagnantBusyMs = elapsed;
        }
      }
    } else {
      state.busyStartTs = null;
      state.busyProgressSig = null;
    }
  }

  function takePeriodicSample() {
    if (!state.active) return;
    const now = performance.now();
    sampleAnchors(now);
    samplePlayhead(now);
    sampleBusy(now);
  }

  // MutationObserver for input-to-effect causality
  const mutObs = new MutationObserver(() => {
    if (!state.active) return;
    const now = performance.now();
    state.mutationCount += 1;
    const base = state.probeStartTs !== null ? state.probeStartTs : state.t0;
    if (state.mutationTimestamps.length < 200) {
      state.mutationTimestamps.push(Math.round((now - base) * 100) / 100);
    }
  });
  mutObs.observe(document.documentElement, {
    childList: true,
    subtree: true,
    attributes: true,
    characterData: true,
  });

  // Fetch hook for input-to-effect causality
  if (!window.__zpktOrigFetch && typeof window.fetch === "function") {
    window.__zpktOrigFetch = window.fetch.bind(window);
  }
  const origFetch = window.__zpktOrigFetch;
  if (origFetch) {
    window.fetch = function (...args) {
      if (state.active) {
        const now = performance.now();
        state.fetchCount += 1;
        const base = state.probeStartTs !== null ? state.probeStartTs : state.t0;
        if (state.fetchTimestamps.length < 50) {
          state.fetchTimestamps.push(Math.round((now - base) * 100) / 100);
        }
      }
      return origFetch(...args);
    };
  }

  // User scroll detector
  const onUserScroll = () => { state.userScrolled = true; };
  window.addEventListener("wheel", onUserScroll, { passive: true, capture: true });
  window.addEventListener("touchmove", onUserScroll, { passive: true, capture: true });

  // Local layout-shift observer for this HF window
  let clsObs = null;
  if (typeof PerformanceObserver !== "undefined") {
    try {
      clsObs = new PerformanceObserver((list) => {
        if (!state.active) return;
        for (const entry of list.getEntries()) {
          if (!entry.hadRecentInput) {
            state.cls = Math.round((state.cls + Number(entry.value || 0)) * 10000) / 10000;
          }
        }
      });
      clsObs.observe({ type: "layout-shift", buffered: false });
    } catch (_) {}
  }

  function rafTick(now) {
    if (!state.active) return;
    if (state.lastFrameTs !== null) {
      const dt = Math.round((now - state.lastFrameTs) * 100) / 100;
      if (state.frameDeltas.length < 300) {
        state.frameDeltas.push(dt);
      }
    }
    state.lastFrameTs = now;
    state.rafId = requestAnimationFrame(rafTick);
  }

  function cleanup() {
    state.active = false;
    if (state.rafId) cancelAnimationFrame(state.rafId);
    if (state.intervalId) clearInterval(state.intervalId);
    try { mutObs.disconnect(); } catch (_) {}
    try { if (clsObs) clsObs.disconnect(); } catch (_) {}
    if (origFetch && window.fetch !== origFetch) {
      window.fetch = origFetch;
    }
    window.removeEventListener("wheel", onUserScroll, { capture: true });
    window.removeEventListener("touchmove", onUserScroll, { capture: true });
  }

  function summarize() {
    const now = performance.now();
    sampleAnchors(now);
    samplePlayhead(now);
    sampleBusy(now);
    cleanup();

    // 1. Frame pacing stats
    const dts = state.frameDeltas.slice();
    const sortedDt = dts.slice().sort((a, b) => a - b);
    const p95Idx = sortedDt.length > 0 ? Math.min(sortedDt.length - 1, Math.ceil(0.95 * sortedDt.length) - 1) : 0;
    const p95FrameMs = sortedDt.length > 0 ? sortedDt[p95Idx] : 0;
    const maxFreezeMs = sortedDt.length > 0 ? sortedDt[sortedDt.length - 1] : 0;
    const droppedOver25 = dts.filter((d) => d > 25.0).length;
    const stallsOver100 = dts.filter((d) => d >= 100.0).length;

    // 2. Causality stats
    const afterTab = activeTab();
    const afterModals = openModalsList();
    const afterFocus = describeEl(document.activeElement);
    const afterPlayer = readPlayer();
    const afterTarget = snapshotTarget(state.probeSelector);
    const modalsBeforeKey = state.baselineModals.join(",");
    const modalsAfterKey = afterModals.join(",");
    const playerChanged = !!(
      state.baselinePlayer && afterPlayer && (
        state.baselinePlayer.playing !== afterPlayer.playing
        || state.baselinePlayer.wanted !== afterPlayer.wanted
        || Math.abs(state.baselinePlayer.pos - afterPlayer.pos) > 0.01
      )
    );
    const targetStateChanged = !!(
      state.baselineTarget && afterTarget && (
        state.baselineTarget.aria_pressed !== afterTarget.aria_pressed
        || state.baselineTarget.aria_selected !== afterTarget.aria_selected
        || state.baselineTarget.class_name !== afterTarget.class_name
        || state.baselineTarget.text !== afterTarget.text
      )
    );
    const effectTimes = [];
    if (state.mutationTimestamps.length > 0) effectTimes.push(state.mutationTimestamps[0]);
    if (state.fetchTimestamps.length > 0) effectTimes.push(state.fetchTimestamps[0]);
    const firstEffectMs = effectTimes.length > 0 ? Math.min(...effectTimes) : null;

    // 3. Playhead trajectory stats (use post-inject samples if available)
    const postPh = state.playheadSamples.filter((s) => s.post_inject);
    const phSamples = postPh.length >= 2 ? postPh : state.playheadSamples;
    const lastPh = phSamples.length > 0 ? phSamples[phSamples.length - 1] : null;
    const visiblePh = phSamples.filter((s) => s.visible && s.x !== null);
    let displacementPx = 0;
    let pxPerSec = 0;
    let monotonic = true;
    const positionsX = visiblePh.map((s) => s.x);
    if (visiblePh.length >= 2) {
      let totalPath = 0;
      let backwardSteps = 0;
      for (let i = 1; i < visiblePh.length; i++) {
        const dx = visiblePh[i].x - visiblePh[i - 1].x;
        totalPath += Math.abs(dx);
        if (dx < -1.0) backwardSteps += 1;
      }
      const netDx = Math.abs(visiblePh[visiblePh.length - 1].x - visiblePh[0].x);
      displacementPx = Math.round(Math.max(netDx, totalPath) * 100) / 100;
      const dtSec = Math.max(0.001, (visiblePh[visiblePh.length - 1].t - visiblePh[0].t) / 1000);
      pxPerSec = Math.round((displacementPx / dtSec) * 100) / 100;
      monotonic = backwardSteps === 0;
    }
    const anyOutOfBounds = phSamples.some((s) => s.out_of_bounds);
    const maxHeadCount = phSamples.reduce((m, s) => Math.max(m, s.head_count || 0), 0);
    const anyUiPlaying = phSamples.some((s) => s.ui_playing);
    const anyPlayerPlaying = phSamples.some((s) => s.player_playing);
    const playerPosDelta = phSamples.length >= 2
      ? Math.round(Math.abs((phSamples[phSamples.length - 1].player_pos || 0) - (phSamples[0].player_pos || 0)) * 1000) / 1000
      : 0;

    // 4. Anchor layout-jump stats
    const perAnchorJump = {};
    let maxAnchorJumpPx = 0;
    let worstAnchor = null;
    for (const [key, samples] of Object.entries(state.anchorTrajectories)) {
      if (samples.length < 2) continue;
      let anchorMax = 0;
      const y0 = samples[0].y;
      for (let i = 1; i < samples.length; i++) {
        const dyStep = Math.abs(samples[i].y - samples[i - 1].y);
        const dyFromStart = Math.abs(samples[i].y - y0);
        const jump = Math.max(dyStep, dyFromStart);
        if (jump > anchorMax) anchorMax = jump;
      }
      anchorMax = Math.round(anchorMax * 100) / 100;
      perAnchorJump[key] = anchorMax;
      if (anchorMax > maxAnchorJumpPx) {
        maxAnchorJumpPx = anchorMax;
        worstAnchor = key;
      }
    }

    return {
      elapsed_ms: Math.round((now - state.t0) * 100) / 100,
      frame_pacing: {
        frame_count: dts.length,
        dt_ms: dts.slice(0, 120),
        p95_frame_ms: Math.round(p95FrameMs * 100) / 100,
        max_freeze_ms: Math.round(maxFreezeMs * 100) / 100,
        dropped_frames_over_25ms: droppedOver25,
        stall_bursts_over_100ms: stallsOver100,
      },
      causality: {
        probe_selector: state.probeSelector,
        target_exists: state.baselineTarget ? !!state.baselineTarget.exists : true,
        target_enabled: state.baselineTarget ? !!state.baselineTarget.enabled : true,
        dom_mutations: state.mutationCount,
        mutation_timestamps_ms: state.mutationTimestamps.slice(0, 30),
        fetch_count: state.fetchCount,
        fetch_timestamps_ms: state.fetchTimestamps.slice(0, 20),
        focus_changed: afterFocus !== state.baselineFocus,
        active_tab_before: state.baselineTab,
        active_tab_after: afterTab,
        active_tab_changed: afterTab !== state.baselineTab,
        open_modals_before: state.baselineModals,
        open_modals_after: afterModals,
        modal_changed: modalsBeforeKey !== modalsAfterKey,
        target_state_changed: targetStateChanged,
        player_before: state.baselinePlayer,
        player_after: afterPlayer,
        player_changed: playerChanged,
        first_effect_ms: firstEffectMs,
      },
      playhead: {
        selector: lastPh ? lastPh.selector : "",
        exists: lastPh ? !!lastPh.exists : false,
        visible: lastPh ? !!lastPh.visible : false,
        hidden: lastPh ? !!lastPh.hidden : false,
        sample_count: phSamples.length,
        displacement_px: displacementPx,
        px_per_sec: pxPerSec,
        monotonic,
        out_of_bounds: anyOutOfBounds,
        head_count: maxHeadCount,
        duplicate_playheads: maxHeadCount > 1,
        ui_playing: anyUiPlaying,
        player_playing: anyPlayerPlaying,
        player_pos_delta: playerPosDelta,
        positions_x: positionsX.slice(0, 40),
      },
      anchors: {
        user_scrolled: state.userScrolled,
        cls: state.cls,
        max_anchor_jump_px: Math.round(maxAnchorJumpPx * 100) / 100,
        worst_anchor: worstAnchor,
        per_anchor_max_jump_px: perAnchorJump,
      },
      busy_liveness: {
        stagnant_busy_ms: Math.round(state.maxStagnantBusyMs * 100) / 100,
        busy_still_active: state.busyStillActive,
        busy_selectors: state.lastBusySelectors.slice(0, 10),
        busy_sample_count: state.busySampleCount,
        busy_progress_events: state.busyProgressEvents,
      },
    };
  }

  window.__zpktHfRecorder = {
    markPostInject() {
      state.postInjectTs = performance.now();
      samplePlayhead(state.postInjectTs);
      sampleBusy(state.postInjectTs);
      return true;
    },
    markProbeStart(selector) {
      state.probeSelector = selector || null;
      state.probeStartTs = performance.now();
      state.mutationCount = 0;
      state.mutationTimestamps = [];
      state.fetchCount = 0;
      state.fetchTimestamps = [];
      state.baselineTab = activeTab();
      state.baselineModals = openModalsList();
      state.baselineFocus = describeEl(document.activeElement);
      state.baselinePlayer = readPlayer();
      state.baselineTarget = snapshotTarget(state.probeSelector);
      return state.baselineTarget || { exists: false, enabled: false };
    },
    stop: summarize,
    abort: cleanup,
  };

  // Take baseline sample immediately, then anchor rAF to a live vsync frame
  takePeriodicSample();
  state.intervalId = setInterval(takePeriodicSample, 40);
  await new Promise((resolve) => {
    state.rafId = requestAnimationFrame((ts) => {
      state.lastFrameTs = ts;
      state.rafId = requestAnimationFrame(rafTick);
      resolve();
    });
  });

  return { started: true, t0: Math.round(state.t0 * 100) / 100 };
})()"""

STOP_HF_RECORDER_JS = r"""(() => {
  if (!window.__zpktHfRecorder || typeof window.__zpktHfRecorder.stop !== "function") {
    return null;
  }
  return window.__zpktHfRecorder.stop();
})()"""


@dataclass
class HFThresholds:
    """Configurable thresholds for high-frequency temporal usability evaluators."""

    unresponsive_max_pixel_diff_pct: float = 0.05
    stall_max_freeze_ms: float = 150.0
    stall_critical_freeze_ms: float = 220.0
    stall_min_bursts_over_100ms: int = 1
    playhead_min_displacement_px: float = 1.0
    anchor_jump_min_px: float = 8.0
    anchor_jump_critical_px: float = 60.0
    cls_min_score: float = 0.1
    cls_critical_score: float = 0.25
    stagnant_busy_min_ms: float = 400.0
    stagnant_busy_critical_ms: float = 700.0


def _evaluate_unresponsive_control(
    hf_data: dict[str, Any],
    probe_action: str | None,
    pixel_diffs: list[dict[str, Any]] | None,
    cfg: HFThresholds,
) -> list[OracleFinding]:
    if not probe_action:
        return []
    causality = hf_data.get("causality")
    if not isinstance(causality, dict):
        return []

    # Only flag when the clicked control existed and was enabled
    if not causality.get("target_exists", True) or not causality.get("target_enabled", True):
        return []

    dom_mutations = int(causality.get("dom_mutations", 0))
    fetch_count = int(causality.get("fetch_count", 0))
    active_tab_changed = bool(causality.get("active_tab_changed", False))
    modal_changed = bool(causality.get("modal_changed", False))
    player_changed = bool(causality.get("player_changed", False))
    target_state_changed = bool(causality.get("target_state_changed", False))

    if (
        dom_mutations > 0
        or fetch_count > 0
        or active_tab_changed
        or modal_changed
        or player_changed
        or target_state_changed
    ):
        return []

    max_diff_pct: float | None = None
    if pixel_diffs:
        post_diffs = [
            float(d.get("changed_pixels_pct", 0.0))
            for d in pixel_diffs
            if int(d.get("frame_index", 1)) > 0 or len(pixel_diffs) == 1
        ]
        if post_diffs:
            max_diff_pct = max(post_diffs)
            if max_diff_pct >= cfg.unresponsive_max_pixel_diff_pct:
                return []

    diff_note = f", max_pixel_diff={max_diff_pct:.3f}%" if max_diff_pct is not None else ""
    return [
        OracleFinding(
            oracle="unresponsive_control",
            severity="critical",
            selector=probe_action,
            message=(
                f"Clicked enabled control {probe_action} produced zero observable effect "
                f"(dom_mutations=0, fetch_count=0, tab/modal/player unchanged{diff_note})"
            ),
            details={
                "probe_action": probe_action,
                "dom_mutations": dom_mutations,
                "fetch_count": fetch_count,
                "active_tab_changed": active_tab_changed,
                "modal_changed": modal_changed,
                "player_changed": player_changed,
                "max_pixel_diff_pct": max_diff_pct,
            },
        )
    ]


def _evaluate_main_thread_stall(
    hf_data: dict[str, Any],
    cfg: HFThresholds,
) -> list[OracleFinding]:
    fp = hf_data.get("frame_pacing")
    if not isinstance(fp, dict):
        return []

    max_freeze = float(fp.get("max_freeze_ms", 0.0))
    bursts = int(fp.get("stall_bursts_over_100ms", 0))
    p95_frame = float(fp.get("p95_frame_ms", 0.0))
    dropped = int(fp.get("dropped_frames_over_25ms", 0))

    if max_freeze < cfg.stall_max_freeze_ms and bursts < cfg.stall_min_bursts_over_100ms:
        return []

    severity = "critical" if max_freeze >= cfg.stall_critical_freeze_ms else "high"
    return [
        OracleFinding(
            oracle="main_thread_stall",
            severity=severity,
            selector="main-thread",
            message=(
                f"Main-thread render stall detected: max_freeze={max_freeze:.1f}ms, "
                f"stall_bursts(>100ms)={bursts}, p95_frame={p95_frame:.1f}ms"
            ),
            details={
                "max_freeze_ms": round(max_freeze, 2),
                "stall_bursts_over_100ms": bursts,
                "p95_frame_ms": round(p95_frame, 2),
                "dropped_frames_over_25ms": dropped,
                "frame_count": int(fp.get("frame_count", 0)),
            },
        )
    ]


def _evaluate_stuck_playhead(
    hf_data: dict[str, Any],
    state: str,
    cfg: HFThresholds,
) -> list[OracleFinding]:
    ph = hf_data.get("playhead")
    if not isinstance(ph, dict):
        return []

    player_playing = bool(ph.get("player_playing", False))
    ui_playing = bool(ph.get("ui_playing", False))
    is_playing = (state == "playing") or player_playing or ui_playing
    head_count = int(ph.get("head_count", 1 if ph.get("exists") else 0))
    duplicate = bool(ph.get("duplicate_playheads", False)) or head_count > 1

    if not is_playing and not duplicate:
        return []

    hidden = bool(ph.get("hidden", False)) or (ph.get("exists") is False)
    out_of_bounds = bool(ph.get("out_of_bounds", False))
    displacement = float(ph.get("displacement_px", 0.0))
    positions = ph.get("positions_x") or []
    tail_disp = (max(positions[1:]) - min(positions[1:])) if len(positions) >= 6 else displacement
    effective_disp = min(displacement, float(tail_disp))
    sample_count = int(ph.get("sample_count", 0))
    frozen = (
        is_playing
        and not hidden
        and not out_of_bounds
        and (effective_disp < cfg.playhead_min_displacement_px)
        and (sample_count >= 2 or "displacement_px" in ph)
    )

    reasons: list[str] = []
    if duplicate:
        reasons.append(f"duplicate playhead markers ({head_count} .head elements)")
    if hidden and is_playing:
        reasons.append("playhead hidden/missing during active playback")
    if out_of_bounds and is_playing:
        reasons.append("playhead positioned outside waveform bounds")
    if frozen:
        reasons.append(
            f"playhead frozen during playback (moved {displacement:.2f}px < {cfg.playhead_min_displacement_px:.1f}px)"
        )

    if not reasons:
        return []

    if frozen or (hidden and is_playing):
        severity = "critical"
    elif out_of_bounds:
        severity = "high"
    else:
        severity = "medium"

    selector = str(ph.get("selector") or ".take .head")
    return [
        OracleFinding(
            oracle="stuck_playhead",
            severity=severity,
            selector=selector,
            message="Stuck/broken playhead: " + "; ".join(reasons),
            details={
                "state": state,
                "displacement_px": round(displacement, 2),
                "px_per_sec": round(float(ph.get("px_per_sec", 0.0)), 2),
                "monotonic": bool(ph.get("monotonic", True)),
                "hidden": hidden,
                "out_of_bounds": out_of_bounds,
                "head_count": head_count,
                "duplicate_playheads": duplicate,
                "ui_playing": ui_playing,
                "player_playing": player_playing,
            },
        )
    ]


def _evaluate_layout_shift(
    hf_data: dict[str, Any],
    probe_action: str | None,
    cfg: HFThresholds,
) -> list[OracleFinding]:
    anc = hf_data.get("anchors")
    if not isinstance(anc, dict):
        return []

    user_scrolled = bool(anc.get("user_scrolled", False))
    max_jump = float(anc.get("max_anchor_jump_px", 0.0))
    cls_val = float(anc.get("cls", 0.0))
    worst_anchor = str(anc.get("worst_anchor") or "document")

    causality = hf_data.get("causality") or {}
    expected_nav = bool(probe_action) and (
        bool(causality.get("active_tab_changed")) or bool(causality.get("modal_changed"))
    )

    jump_triggered = (not user_scrolled) and (not expected_nav) and (max_jump >= cfg.anchor_jump_min_px)
    cls_triggered = cls_val >= cfg.cls_min_score

    if not jump_triggered and not cls_triggered:
        return []

    severity = "critical" if (cls_val >= cfg.cls_critical_score or max_jump >= cfg.anchor_jump_critical_px) else "high"
    parts: list[str] = []
    if jump_triggered:
        parts.append(f"anchor '{worst_anchor}' jumped {max_jump:.1f}px vertically (>= {cfg.anchor_jump_min_px:.1f}px)")
    if cls_triggered:
        parts.append(f"CLS={cls_val:.3f} (>= {cfg.cls_min_score:.2f})")

    return [
        OracleFinding(
            oracle="layout_shift_cls",
            severity=severity,
            selector=worst_anchor if jump_triggered else "document",
            message="Unexpected layout shift detected: " + "; ".join(parts),
            details={
                "max_anchor_jump_px": round(max_jump, 2),
                "worst_anchor": worst_anchor,
                "cls": round(cls_val, 4),
                "user_scrolled": user_scrolled,
            },
        )
    ]


def _evaluate_stuck_loading(
    hf_data: dict[str, Any],
    cfg: HFThresholds,
) -> list[OracleFinding]:
    busy = hf_data.get("busy_liveness")
    if not isinstance(busy, dict):
        return []

    stagnant_ms = float(busy.get("stagnant_busy_ms", 0.0))
    still_active = bool(busy.get("busy_still_active", False))
    selectors = [str(s) for s in (busy.get("busy_selectors") or []) if s]
    progress_events = int(busy.get("busy_progress_events", 0))
    busy_samples = int(busy.get("busy_sample_count", 0))

    stuck_by_timer = stagnant_ms >= cfg.stagnant_busy_min_ms
    stuck_by_indicator = (
        still_active and len(selectors) > 0 and progress_events == 0 and busy_samples >= 2 and stagnant_ms >= 200.0
    )

    if not stuck_by_timer and not stuck_by_indicator:
        return []

    severity = "critical" if stagnant_ms >= cfg.stagnant_busy_critical_ms else "high"
    primary_sel = selectors[0] if selectors else "busy-indicator"
    return [
        OracleFinding(
            oracle="stuck_loading",
            severity=severity,
            selector=primary_sel,
            message=(
                f"Loading/busy state stagnant for {stagnant_ms:.0f}ms with zero progress "
                f"(active={still_active}, selectors={selectors[:4]})"
            ),
            details={
                "stagnant_busy_ms": round(stagnant_ms, 2),
                "busy_still_active": still_active,
                "busy_selectors": selectors[:8],
                "busy_progress_events": progress_events,
                "busy_sample_count": busy_samples,
            },
        )
    ]


def evaluate_hf_telemetry(
    hf_data: dict[str, Any] | None,
    state: str,
    probe_action: str | None = None,
    pixel_diffs: list[dict[str, Any]] | None = None,
    thresholds: HFThresholds | None = None,
) -> list[OracleFinding]:
    """Run all 5 deterministic high-frequency temporal jank evaluators."""
    if not hf_data or not isinstance(hf_data, dict):
        return []
    cfg = thresholds or HFThresholds()
    findings: list[OracleFinding] = []
    findings.extend(_evaluate_unresponsive_control(hf_data, probe_action, pixel_diffs, cfg))
    findings.extend(_evaluate_main_thread_stall(hf_data, cfg))
    findings.extend(_evaluate_stuck_playhead(hf_data, state, cfg))
    findings.extend(_evaluate_layout_shift(hf_data, probe_action, cfg))
    findings.extend(_evaluate_stuck_loading(hf_data, cfg))
    return findings


def format_hf_summary(
    hf_data: dict[str, Any] | None,
    pixel_diffs: list[dict[str, Any]] | None = None,
    hf_findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a compact, token-efficient factual summary of high-frequency telemetry (NO ground truth)."""
    if not hf_data or not isinstance(hf_data, dict):
        return {}

    fp = hf_data.get("frame_pacing") or {}
    caus = hf_data.get("causality") or {}
    ph = hf_data.get("playhead") or {}
    anc = hf_data.get("anchors") or {}
    busy = hf_data.get("busy_liveness") or {}

    summary: dict[str, Any] = {
        "capture_window_ms": hf_data.get("elapsed_ms", 0.0),
        "frame_pacing": {
            "frame_count": fp.get("frame_count", 0),
            "p95_frame_ms": fp.get("p95_frame_ms", 0.0),
            "max_freeze_ms": fp.get("max_freeze_ms", 0.0),
            "dropped_frames_over_25ms": fp.get("dropped_frames_over_25ms", 0),
            "stall_bursts_over_100ms": fp.get("stall_bursts_over_100ms", 0),
        },
        "playhead": {
            "exists": ph.get("exists", False),
            "visible": ph.get("visible", False),
            "hidden": ph.get("hidden", False),
            "displacement_px": ph.get("displacement_px", 0.0),
            "px_per_sec": ph.get("px_per_sec", 0.0),
            "monotonic": ph.get("monotonic", True),
            "out_of_bounds": ph.get("out_of_bounds", False),
            "duplicate_playheads": ph.get("duplicate_playheads", False),
            "head_count": ph.get("head_count", 0),
            "ui_playing": ph.get("ui_playing", False),
            "player_playing": ph.get("player_playing", False),
        },
        "layout_stability": {
            "max_anchor_jump_px": anc.get("max_anchor_jump_px", 0.0),
            "worst_anchor": anc.get("worst_anchor"),
            "cls": anc.get("cls", 0.0),
            "user_scrolled": anc.get("user_scrolled", False),
        },
        "busy_liveness": {
            "stagnant_busy_ms": busy.get("stagnant_busy_ms", 0.0),
            "busy_still_active": busy.get("busy_still_active", False),
            "busy_selectors": (busy.get("busy_selectors") or [])[:6],
            "busy_progress_events": busy.get("busy_progress_events", 0),
        },
    }

    if caus.get("probe_selector"):
        summary["click_causality"] = {
            "probe_selector": caus.get("probe_selector"),
            "target_exists": caus.get("target_exists", True),
            "target_enabled": caus.get("target_enabled", True),
            "dom_mutations": caus.get("dom_mutations", 0),
            "fetch_count": caus.get("fetch_count", 0),
            "focus_changed": caus.get("focus_changed", False),
            "active_tab_changed": caus.get("active_tab_changed", False),
            "modal_changed": caus.get("modal_changed", False),
            "player_changed": caus.get("player_changed", False),
            "target_state_changed": caus.get("target_state_changed", False),
            "first_effect_ms": caus.get("first_effect_ms"),
        }

    if pixel_diffs:
        compact_diffs = [
            {
                "t_ms": d.get("timestamp_ms", 0),
                "changed_pixels_pct": d.get("changed_pixels_pct", 0.0),
            }
            for d in pixel_diffs
        ]
        summary["filmstrip_pixel_diffs"] = compact_diffs
        summary["max_changed_pixels_pct"] = max(
            (float(d.get("changed_pixels_pct", 0.0)) for d in pixel_diffs),
            default=0.0,
        )

    if hf_findings is not None:
        summary["hf_findings"] = [
            {
                "oracle": f.get("oracle"),
                "severity": f.get("severity"),
                "selector": f.get("selector"),
                "message": f.get("message"),
            }
            for f in hf_findings[:10]
        ]

    return summary


# ---- CDP helper wrappers -------------------------------------------------------------------------


def start_hf_recorder(cdp: Any) -> dict[str, Any]:
    """Install and start the high-frequency telemetry recorder in the active CDP tab."""
    res = cdp.evaluate(START_HF_RECORDER_JS, await_promise=True)
    return dict(res) if isinstance(res, dict) else {"started": False}


def mark_hf_post_inject(cdp: Any) -> bool:
    """Mark the boundary right after fault injection so playhead velocity measures post-inject motion."""
    res = cdp.evaluate(
        "window.__zpktHfRecorder ? window.__zpktHfRecorder.markPostInject() : false",
        await_promise=False,
    )
    return bool(res)


def mark_hf_probe_start(cdp: Any, selector: str) -> dict[str, Any]:
    """Snapshot pre-click state and reset causality counters right before executing probe_action."""
    expr = f"window.__zpktHfRecorder ? window.__zpktHfRecorder.markProbeStart({json.dumps(selector)}) : null"
    res = cdp.evaluate(expr, await_promise=False)
    return dict(res) if isinstance(res, dict) else {}


def stop_hf_recorder(cdp: Any) -> dict[str, Any]:
    """Stop the high-frequency telemetry recorder and return the collected time-series summary."""
    res = cdp.evaluate(STOP_HF_RECORDER_JS, await_promise=False)
    return dict(res) if isinstance(res, dict) else {}
