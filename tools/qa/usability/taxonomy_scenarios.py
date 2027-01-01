#!/usr/bin/env python3
"""150-Scenario 10x UI Bug Variety Benchmark Suite & CDP Capture Runner for /daw/chat.

Composition:
  - 120 diverse injected UI bugs: EXACTLY 12 distinct bugs in each of the 10 taxonomy domains
    (covering 45+ unique defect categories, all active and observable on /daw/chat).
  - 30 clean negative controls across 12 UI states:
      idle, multi_take, playing, song_tab, clip_dialog, versions_modal,
      new_song_modal, reference_modal, options_modal, dark_mode,
      desktop_wide, keyboard_focus.

Hygiene guarantees:
  - Zero ground-truth leak words ("jank", "defect", "injected", "benchmark", "oracle", "taxonomy")
    in any injected DOM text, attributes, or JS snippets.
  - Multi-model safe (never relies on hidden #send; multi-take setup checks
    `!document.querySelector("#list .take .keys .key")`).
  - Pure Python 3.9+ stdlib only (zero pytest, zero third-party deps).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
CONTAINER_DIR = USABILITY_DIR.parent / "container"
for _p in (str(USABILITY_DIR), str(CONTAINER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from filmstrip import DEFAULT_OFFSETS_MS, capture_filmstrip  # noqa: E402
from hf_telemetry import (  # noqa: E402
    mark_hf_post_inject,
    mark_hf_probe_start,
    start_hf_recorder,
    stop_hf_recorder,
)
from taxonomy_oracles import (  # noqa: E402
    CATEGORY_TO_DOMAIN,
    DOMAIN_ORDER,
    TAXONOMY_CATEGORIES,
    collect_runtime_data,
    evaluate_taxonomy,
    install_runtime_hooks,
    reset_runtime_hooks,
    run_taxonomy_probe,
)
from ux_oracles import (  # noqa: E402
    collect_perf_metrics,
    install_perf_observers,
    measure_click_to_paint,
    reset_perf_observers,
)

TAXONOMY_STATES: tuple[str, ...] = (
    "idle",
    "multi_take",
    "playing",
    "song_tab",
    "clip_dialog",
    "versions_modal",
    "new_song_modal",
    "reference_modal",
    "options_modal",
    "dark_mode",
    "desktop_wide",
    "keyboard_focus",
)

VALID_SEVERITIES: tuple[str, ...] = ("critical", "high", "medium", "low", "none")


@dataclass(frozen=True)
class TaxonomyScenario:
    """One deterministic benchmark scenario tagged with 10-domain taxonomy ground truth."""

    id: str
    label: str  # "bug" | "clean"
    domain: str  # one of DOMAIN_ORDER or "clean"
    category: str  # one of TAXONOMY_CATEGORIES or "clean"
    state: str  # one of TAXONOMY_STATES
    expected_description: str
    severity: str  # one of VALID_SEVERITIES
    inject_js: str | None = None
    probe_action: str | None = None
    viewport: tuple[int, int] = (430, 932)

    def ground_truth(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "domain": self.domain,
            "category": self.category,
            "state": self.state,
            "expected_description": self.expected_description,
            "severity": self.severity,
            "viewport": {"width": self.viewport[0], "height": self.viewport[1]},
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---- Clean UI State Setup JS (all 12 states, zero false positives) -------------------------------

_SYNTH_TAKE_CARD_JS = r"""
if (!document.querySelector("#list .take .keys:not([hidden]) .key")) {
  const list = document.getElementById("list");
  if (list) {
    const card = document.createElement("article");
    card.className = "take qa-synth";
    card.innerHTML = `
      <div class="what"><div>Tighter kick transient on bars 1-4</div><small>1.2s</small></div>
      <div class="place">
        <button type="button" class="play" aria-label="Play" aria-pressed="false">▶</button>
        <div class="wave"><canvas width="320" height="68"></canvas><div class="head"></div></div>
        <div class="far"><button type="button" class="step" aria-label="Earlier">‹</button><button type="button" aria-pressed="true">Bars 1-4</button><button type="button">Bars 5-8</button><button type="button" class="step" aria-label="Later">›</button></div>
      </div>
      <div class="keys" role="group" aria-label="Versions">
        <button type="button" class="key" data-key="now" aria-pressed="false"><span>Before</span></button>
        <button type="button" class="key" data-key="after" aria-pressed="true"><span>After</span><i></i></button>
      </div>
      <div class="keep"><p class="in">After is in the song</p><button type="button" class="use">Keep</button></div>
      <div class="why"><input type="text" placeholder="Why this one?" aria-label="Why this one?"><button type="button">Note</button></div>
    `;
    list.appendChild(card);
    card.scrollIntoView({ block: "end" });
    const c = card.querySelector(".wave canvas");
    if (c) {
      const ctx = c.getContext("2d");
      ctx.fillStyle = "#333333";
      for (let x = 2; x < 318; x += 4) {
        const h = 10 + ((x * 17) % 44);
        ctx.fillRect(x, (68 - h) / 2, 2, h);
      }
      ctx.fillStyle = "#65645e";
      ctx.fillRect(0, 33, 320, 1);
    }
  }
}
"""

_CLOSE_ALL_DIALOGS_JS = r"""
for (const id of ["versions", "newsong", "reference", "options"]) {
  const d = document.getElementById(id);
  if (d && d.open) d.close();
}
"""

TAXONOMY_STATE_SETUP_JS: dict[str, str] = {
    "idle": (
        '(() => { document.documentElement.setAttribute("data-theme", "light");'
        ' const tabChat = document.getElementById("tab-chat");'
        ' if (tabChat && tabChat.getAttribute("aria-selected") !== "true") tabChat.click();'
        + _CLOSE_ALL_DIALOGS_JS
        + " return true; })()"
    ),
    "multi_take": (
        '(async () => { document.documentElement.setAttribute("data-theme", "light");'
        ' const tabChat = document.getElementById("tab-chat");'
        ' if (tabChat && tabChat.getAttribute("aria-selected") !== "true") tabChat.click();'
        + _CLOSE_ALL_DIALOGS_JS
        + ' for (let i = 0; i < 20 && !document.querySelector("#list .take"); i++) { await new Promise((r) => setTimeout(r, 50)); }'
        + _SYNTH_TAKE_CARD_JS
        + " return true; })()"
    ),
    "playing": (
        '(async () => { document.documentElement.setAttribute("data-theme", "light");'
        ' const tabChat = document.getElementById("tab-chat");'
        ' if (tabChat && tabChat.getAttribute("aria-selected") !== "true") tabChat.click();'
        + _CLOSE_ALL_DIALOGS_JS
        + ' for (let i = 0; i < 20 && !document.querySelector("#list .take"); i++) { await new Promise((r) => setTimeout(r, 50)); }'
        + _SYNTH_TAKE_CARD_JS
        + r"""
        const card = document.querySelector("#list .take.qa-synth") || document.querySelector("#list .take");
        const playBtn = card ? card.querySelector(".play") : null;
        const head = card ? card.querySelector(".head") : null;
        const wave = card ? card.querySelector(".wave") : null;
        if (playBtn) {
          playBtn.disabled = false;
          playBtn.setAttribute("aria-pressed", "true");
          playBtn.setAttribute("aria-label", "Stop");
          playBtn.textContent = "■";
        }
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
        return true; })()"""
    ),
    "song_tab": (
        '(() => { document.documentElement.setAttribute("data-theme", "light");'
        + _CLOSE_ALL_DIALOGS_JS
        + ' const tabWhole = document.getElementById("tab-whole");'
        " if (tabWhole) tabWhole.click();"
        " return true; })()"
    ),
    "clip_dialog": (
        '(async () => { document.documentElement.setAttribute("data-theme", "light");'
        + _CLOSE_ALL_DIALOGS_JS
        + r"""
        const tabWhole = document.getElementById("tab-whole");
        if (tabWhole) tabWhole.click();
        for (let i = 0; i < 12; i++) {
          const firstClip = document.querySelector("#tlrows .rg, #tlrows .clip");
          if (firstClip) {
            firstClip.click();
            await new Promise((r) => setTimeout(r, 120));
            break;
          }
          await new Promise((r) => setTimeout(r, 50));
        }
        const tlclip = document.getElementById("tlclip");
        if (tlclip && tlclip.hidden) {
          tlclip.hidden = false;
          tlclip.innerHTML = '<div class="top"><h2>Kick Loop</h2><button type="button" class="hk" aria-label="Close">✕</button></div><p class="facts">Bars 1 to 4</p>';
        }
        return true; })()"""
    ),
    "versions_modal": (
        '(() => { document.documentElement.setAttribute("data-theme", "light");'
        + _CLOSE_ALL_DIALOGS_JS
        + ' const btn = document.getElementById("shelf");'
        ' const dlg = document.getElementById("versions");'
        " if (btn && dlg && !dlg.open) btn.click();"
        " if (dlg && !dlg.open) dlg.showModal();"
        " return true; })()"
    ),
    "new_song_modal": (
        '(() => { document.documentElement.setAttribute("data-theme", "light");'
        + _CLOSE_ALL_DIALOGS_JS
        + ' const btn = document.getElementById("new-btn");'
        ' const dlg = document.getElementById("newsong");'
        " if (btn && dlg && !dlg.open) btn.click();"
        " if (dlg && !dlg.open) dlg.showModal();"
        " return true; })()"
    ),
    "reference_modal": (
        '(() => { document.documentElement.setAttribute("data-theme", "light");'
        + _CLOSE_ALL_DIALOGS_JS
        + ' const btn = document.getElementById("ref-btn");'
        ' const dlg = document.getElementById("reference");'
        " if (btn && dlg && !dlg.open) btn.click();"
        " if (dlg && !dlg.open) dlg.showModal();"
        " return true; })()"
    ),
    "options_modal": (
        '(() => { document.documentElement.setAttribute("data-theme", "light");'
        + _CLOSE_ALL_DIALOGS_JS
        + ' const btn = document.getElementById("opts-btn");'
        ' const dlg = document.getElementById("options");'
        " if (btn && dlg && !dlg.open) btn.click();"
        " if (dlg && !dlg.open) dlg.showModal();"
        " return true; })()"
    ),
    "dark_mode": (
        '(() => { document.documentElement.setAttribute("data-theme", "dark");'
        + _CLOSE_ALL_DIALOGS_JS
        + ' const tabChat = document.getElementById("tab-chat");'
        ' if (tabChat && tabChat.getAttribute("aria-selected") !== "true") tabChat.click();'
        " return true; })()"
    ),
    "desktop_wide": (
        '(() => { document.documentElement.setAttribute("data-theme", "light");'
        + _CLOSE_ALL_DIALOGS_JS
        + ' const tabChat = document.getElementById("tab-chat");'
        ' if (tabChat && tabChat.getAttribute("aria-selected") !== "true") tabChat.click();'
        " return true; })()"
    ),
    "keyboard_focus": (
        '(() => { document.documentElement.setAttribute("data-theme", "light");'
        + _CLOSE_ALL_DIALOGS_JS
        + ' const tabChat = document.getElementById("tab-chat");'
        ' if (tabChat && tabChat.getAttribute("aria-selected") !== "true") tabChat.click();'
        ' const inp = document.getElementById("in");'
        " if (inp) inp.focus({ preventScroll: true });"
        " return true; })()"
    ),
}


# ---- Injection Recipe Builders (zero leak words!) ------------------------------------------------


def _css(css_text: str) -> str:
    escaped = css_text.replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")
    return (
        "(() => {"
        'const st = document.createElement("style");'
        'st.dataset.uiRule = "1";'
        f"st.textContent = `{escaped}`;"
        "document.head.appendChild(st);"
        "return true;"
        "})()"
    )


def _dead_click(selector: str) -> str:
    return (
        "(() => {"
        f'const el = document.querySelector("{selector}");'
        "if (el) {"
        'el.addEventListener("click", (e) => { e.preventDefault(); e.stopImmediatePropagation(); }, { capture: true });'
        "}"
        "return !!el;"
        "})()"
    )


def _stall(ms: int, trigger: str | None = None) -> str:
    if trigger:
        return (
            "(() => {"
            f'const el = document.querySelector("{trigger}");'
            "if (el) {"
            'el.addEventListener("click", () => {'
            f"const end = performance.now() + {ms};"
            "while (performance.now() < end) { Math.sqrt(end); }"
            "}, { capture: true, once: true });"
            "}"
            "return true;"
            "})()"
        )
    return (
        "(() => {"
        f"const end = performance.now() + {ms};"
        "while (performance.now() < end) { Math.sqrt(end); }"
        "return true;"
        "})()"
    )


def _bug(
    sid: str,
    category: str,
    state: str,
    desc: str,
    inject_js: str,
    *,
    severity: str | None = None,
    probe_action: str | None = None,
    viewport: tuple[int, int] | None = None,
) -> TaxonomyScenario:
    meta = TAXONOMY_CATEGORIES[category]
    vp = viewport or ((1280, 800) if state == "desktop_wide" else (430, 932))
    return TaxonomyScenario(
        id=sid,
        label="bug",
        domain=CATEGORY_TO_DOMAIN[category],
        category=category,
        state=state,
        expected_description=desc,
        severity=severity or meta["default_severity"],
        inject_js=inject_js,
        probe_action=probe_action,
        viewport=vp,
    )


def _clean(
    sid: str,
    state: str,
    desc: str,
    *,
    inject_js: str | None = None,
    probe_action: str | None = None,
    viewport: tuple[int, int] | None = None,
) -> TaxonomyScenario:
    vp = viewport or ((1280, 800) if state == "desktop_wide" else (430, 932))
    return TaxonomyScenario(
        id=sid,
        label="clean",
        domain="clean",
        category="clean",
        state=state,
        expected_description=desc,
        severity="none",
        inject_js=inject_js,
        probe_action=probe_action,
        viewport=vp,
    )


# ---- Build All 150 Scenarios (12 per domain x 10 domains + 30 clean) -----------------------------


def _build_domain_1_layout_geometry() -> list[TaxonomyScenario]:
    return [
        _bug(
            "d01_layout_overflow_header",
            "horizontal_overflow",
            "idle",
            "Header toolbar overflows 430px viewport horizontally by forcing 560px min-width.",
            _css("header .mid { min-width: 560px !important; } html, body { overflow-x: visible !important; }"),
        ),
        _bug(
            "d01_layout_overflow_take",
            "horizontal_overflow",
            "multi_take",
            "Active take card overflows the right edge of the mobile viewport.",
            _css("#list .take { width: 520px !important; max-width: none !important; }"),
        ),
        _bug(
            "d01_layout_sibling_overlap_header",
            "sibling_overlap",
            "idle",
            "Header buttons + New and Ref collide horizontally with negative margins.",
            _css("#ref-btn { margin-left: -34px !important; }"),
        ),
        _bug(
            "d01_layout_sibling_overlap_keys",
            "sibling_overlap",
            "multi_take",
            "A/B version buttons Before and After overlap each other inside .keys.",
            _css(".keys .key + .key { margin-top: -40px !important; }"),
        ),
        _bug(
            "d01_layout_clip_versions_dlg",
            "viewport_clipping",
            "versions_modal",
            "Versions dialog is shifted off the right side of the viewport.",
            _css("#versions { transform: translateX(140px) !important; }"),
        ),
        _bug(
            "d01_layout_clip_composer_btn",
            "viewport_clipping",
            "idle",
            "Options gear button is pushed outside the right edge of the header viewport.",
            _css("#opts-btn { position: relative !important; left: 90px !important; }"),
        ),
        _bug(
            "d01_layout_zindex_occlude_tabs",
            "zindex_occlusion",
            "idle",
            "Opaque floating banner occludes the Chat/Song tab bar controls.",
            r"""(() => {
              const ov = document.createElement("div");
              ov.className = "promo-ribbon";
              ov.textContent = "Session notice";
              ov.style.cssText = "position:fixed;top:48px;left:0;right:0;height:62px;background:#ffffff;color:#111111;z-index:9999;display:grid;place-items:center;border-bottom:1px solid #111;";
              document.body.appendChild(ov);
              return true;
            })()""",
        ),
        _bug(
            "d01_layout_zindex_occlude_dialog_close",
            "zindex_occlusion",
            "new_song_modal",
            "Floating badge inside New Song dialog covers its close button.",
            r"""(() => {
              const dlg = document.getElementById("newsong");
              if (dlg) {
                const cap = document.createElement("div");
                cap.className = "corner-badge";
                cap.textContent = "PRO";
                cap.style.cssText = "position:absolute;top:8px;right:8px;width:54px;height:54px;background:#111;color:#fff;z-index:50;display:grid;place-items:center;";
                dlg.style.position = "relative";
                dlg.appendChild(cap);
              }
              return true;
            })()""",
        ),
        _bug(
            "d01_layout_sticky_header_overlap_tabs",
            "sticky_header_overlap",
            "idle",
            "Fixed header overlaps the tab bar directly beneath it.",
            _css(
                "header { position: fixed !important; top: 0; left: 0; right: 0; z-index: 200; } #tabs { margin-top: 0 !important; }"
            ),
        ),
        _bug(
            "d01_layout_sticky_header_overlap_song",
            "sticky_header_overlap",
            "song_tab",
            "Fixed header covers the Song tab playback toolbar (#tltop).",
            _css(
                "header { position: fixed !important; top: 0; left: 0; right: 0; height: 96px !important; z-index: 200; }"
            ),
        ),
        _bug(
            "d01_layout_collapsed_take_wave",
            "collapsed_container",
            "multi_take",
            "Waveform container .wave collapses to 0px height despite containing canvas and playhead.",
            _css("#list .take .wave { height: 0px !important; min-height: 0 !important; }"),
        ),
        _bug(
            "d01_layout_collapsed_panes",
            "collapsed_container",
            "idle",
            "Main content container #panes collapses to 0px height hiding the thread.",
            _css("#panes { flex: 0 0 0px !important; height: 0px !important; overflow: hidden !important; }"),
        ),
    ]


def _build_domain_2_typography_content() -> list[TaxonomyScenario]:
    return [
        _bug(
            "d02_typo_truncate_header_versions",
            "text_truncation",
            "idle",
            "Versions header button truncates its label due to narrow max-width and overflow:hidden.",
            _css("#shelf { max-width: 46px !important; overflow: hidden !important; white-space: nowrap !important; }"),
        ),
        _bug(
            "d02_typo_truncate_take_summary",
            "text_truncation",
            "multi_take",
            "Take summary headline is horizontally clipped with overflow:hidden.",
            _css(
                "#list .take .what > div { max-width: 90px !important; overflow: hidden !important; white-space: nowrap !important; }"
            ),
        ),
        _bug(
            "d02_typo_select_truncate_song",
            "select_label_truncation",
            "idle",
            "Song selector <select id='song'> truncates a long selected song title.",
            r"""(() => {
              const s = document.getElementById("song");
              if (s) {
                s.style.maxWidth = "84px";
                s.style.flex = "0 0 84px";
                if (s.options.length) s.options[s.selectedIndex].textContent = "Midnight Warehouse Acid Mix Final v12";
              }
              return true;
            })()""",
        ),
        _bug(
            "d02_typo_select_truncate_starter",
            "select_label_truncation",
            "new_song_modal",
            "Starter template <select id='nstarter'> is too narrow for its selected option label.",
            _css("#nstarter { width: 110px !important; }"),
        ),
        _bug(
            "d02_typo_leak_undefined_take",
            "raw_template_leak",
            "multi_take",
            "Raw JS 'undefined' leaked into take card status text.",
            r"""(() => {
              const p = document.querySelector("#list .take .keep p");
              if (p) p.textContent = "undefined is in the song";
              return true;
            })()""",
        ),
        _bug(
            "d02_typo_leak_object_object_versions",
            "raw_template_leak",
            "versions_modal",
            "Raw '[object Object]' leaked into versions status line.",
            r"""(() => {
              const el = document.getElementById("vsays");
              if (el) el.textContent = "Saved version: [object Object]";
              return true;
            })()""",
        ),
        _bug(
            "d02_typo_micro_font_tabs",
            "micro_font",
            "idle",
            "Tab labels rendered at unreadable 7px font size.",
            _css("#tabs button { font-size: 7px !important; }"),
        ),
        _bug(
            "d02_typo_micro_font_options",
            "micro_font",
            "options_modal",
            "Options toggle text rendered at unreadable 8px font size.",
            _css("#options .otog b, #options .otog small { font-size: 8px !important; }"),
        ),
        _bug(
            "d02_typo_collapsed_line_height_take",
            "collapsed_line_height",
            "multi_take",
            "Take summary line-height collapsed to 0.65 causing overlapping lines.",
            _css("#list .take .what > div { line-height: 0.65 !important; }"),
        ),
        _bug(
            "d02_typo_collapsed_line_height_ref",
            "collapsed_line_height",
            "reference_modal",
            "Reference status copy line-height collapsed to 0.6.",
            _css("#rsays { line-height: 0.6 !important; }"),
        ),
        _bug(
            "d02_typo_empty_button_keep",
            "empty_visible_control",
            "multi_take",
            "Keep action button renders completely blank with no text or aria-label.",
            r"""(() => {
              const b = document.querySelector("#list .take .use");
              if (b) { b.textContent = ""; b.removeAttribute("aria-label"); }
              return true;
            })()""",
        ),
        _bug(
            "d02_typo_empty_heading_versions",
            "empty_visible_control",
            "versions_modal",
            "Versions dialog heading <h2> renders empty.",
            r"""(() => {
              const h = document.getElementById("vtitle");
              if (h) { h.textContent = ""; h.style.minWidth = "40px"; h.style.minHeight = "20px"; }
              return true;
            })()""",
        ),
    ]


def _build_domain_3_visual_media() -> list[TaxonomyScenario]:
    return [
        _bug(
            "d03_visual_blank_canvas_cleared",
            "blank_canvas",
            "multi_take",
            "Active take waveform canvas is cleared to empty transparent pixels.",
            r"""(() => {
              const c = document.querySelector("#list .take .wave canvas");
              if (c) { const ctx = c.getContext("2d"); ctx.clearRect(0, 0, c.width, c.height); }
              return true;
            })()""",
        ),
        _bug(
            "d03_visual_blank_canvas_solid",
            "blank_canvas",
            "playing",
            "Playing waveform canvas is painted with a single solid flat color.",
            r"""(() => {
              const c = document.querySelector("#list .take .wave canvas");
              if (c) { const ctx = c.getContext("2d"); ctx.fillStyle = "#444444"; ctx.fillRect(0, 0, c.width, c.height); }
              return true;
            })()""",
        ),
        _bug(
            "d03_visual_zero_dim_canvas",
            "zero_dim_canvas",
            "multi_take",
            "Waveform canvas inside visible .wave has display:none.",
            _css("#list .take .wave canvas { display: none !important; }"),
        ),
        _bug(
            "d03_visual_broken_img",
            "broken_image",
            "multi_take",
            "Visible album cover <img> inside take card fails to load (naturalWidth=0).",
            r"""(() => {
              const what = document.querySelector("#list .take .what");
              if (what) {
                const img = document.createElement("img");
                img.src = "data:image/png;base64,invalid";
                img.alt = "Track cover";
                img.style.cssText = "width:32px;height:32px;display:block;";
                what.prepend(img);
              }
              return true;
            })()""",
        ),
        _bug(
            "d03_visual_broken_svg",
            "broken_svg",
            "idle",
            "Home icon <svg> has all paths stripped leaving an empty broken SVG.",
            r"""(() => {
              const svg = document.querySelector("#home svg");
              if (svg) svg.replaceChildren();
              return true;
            })()""",
        ),
        _bug(
            "d03_visual_low_contrast_tabs",
            "low_text_contrast",
            "idle",
            "Tab bar labels use pale grey text on white failing WCAG AA 4.5:1.",
            _css("#tabs button { color: #b9b9b4 !important; }"),
        ),
        _bug(
            "d03_visual_low_contrast_dark_text",
            "low_text_contrast",
            "dark_mode",
            "Dark mode button text uses dark grey on dark surface failing WCAG AA.",
            _css("header .hbtn { color: #464648 !important; }"),
        ),
        _bug(
            "d03_visual_near_zero_contrast_light",
            "near_zero_contrast",
            "multi_take",
            "Take card headline matches panel white background (near-zero contrast).",
            _css("#list .take .what > div { color: #f6f6f6 !important; }"),
        ),
        _bug(
            "d03_visual_near_zero_contrast_dark",
            "near_zero_contrast",
            "dark_mode",
            "Dark mode tab text matches dark panel background.",
            _css("#tabs button { color: #202022 !important; }"),
        ),
        _bug(
            "d03_visual_low_nontext_border",
            "low_nontext_contrast",
            "idle",
            "Primary header buttons have washed-out borders indistinguishable from panel background.",
            _css(".hbtn { border-color: #f3f3f0 !important; background: #ffffff !important; }"),
        ),
        _bug(
            "d03_visual_theme_leak_dark",
            "theme_leak",
            "dark_mode",
            "Header stays bright white inside dark mode.",
            _css("header { background: #ffffff !important; }"),
        ),
        _bug(
            "d03_visual_invisible_content",
            "invisible_content",
            "versions_modal",
            "Versions dialog heading and status rendered at opacity 0.01.",
            _css("#vtitle, #vsays { opacity: 0.01 !important; }"),
        ),
    ]


def _build_domain_4_accessibility_wcag() -> list[TaxonomyScenario]:
    return [
        _bug(
            "d04_a11y_missing_name_opts",
            "missing_accessible_name",
            "idle",
            "Home icon link loses its aria-label leaving an unlabeled interactive link.",
            r"""(() => {
              const a = document.getElementById("home");
              if (a) a.removeAttribute("aria-label");
              return true;
            })()""",
        ),
        _bug(
            "d04_a11y_missing_name_play",
            "missing_accessible_name",
            "multi_take",
            "Play icon button rendered with SVG only and missing aria-label.",
            r"""(() => {
              const b = document.querySelector("#list .take .play");
              if (b) {
                b.textContent = "";
                b.innerHTML = '<svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z" fill="currentColor"/></svg>';
                b.removeAttribute("aria-label");
              }
              return true;
            })()""",
        ),
        _bug(
            "d04_a11y_duplicate_id",
            "duplicate_dom_id",
            "idle",
            "Duplicate id='shelf' appears on two elements in the DOM.",
            r"""(() => {
              const dup = document.createElement("span");
              dup.id = "shelf";
              dup.hidden = true;
              document.body.appendChild(dup);
              return true;
            })()""",
        ),
        _bug(
            "d04_a11y_skipped_heading",
            "skipped_heading_level",
            "options_modal",
            "Options dialog jumps from h2 directly to h5.",
            r"""(() => {
              const dlg = document.getElementById("options");
              if (dlg) {
                const h5 = document.createElement("h5");
                h5.textContent = "Advanced audio routing";
                dlg.appendChild(h5);
              }
              return true;
            })()""",
        ),
        _bug(
            "d04_a11y_dangling_aria_controls",
            "dangling_aria_ref",
            "idle",
            "Chat tab aria-controls points to a non-existent panel id.",
            r"""(() => {
              const t = document.getElementById("tab-chat");
              if (t) t.setAttribute("aria-controls", "missing-pane-id");
              return true;
            })()""",
        ),
        _bug(
            "d04_a11y_dangling_labelledby",
            "dangling_aria_ref",
            "versions_modal",
            "Versions dialog aria-labelledby references a non-existent heading id.",
            r"""(() => {
              const d = document.getElementById("versions");
              if (d) d.setAttribute("aria-labelledby", "ghost-heading-id");
              return true;
            })()""",
        ),
        _bug(
            "d04_a11y_missing_html_lang",
            "missing_html_lang",
            "idle",
            "Root <html> element has its lang attribute removed.",
            r"""(() => { document.documentElement.removeAttribute("lang"); return true; })()""",
        ),
        _bug(
            "d04_a11y_invisible_focus_ring",
            "invisible_focus_indicator",
            "keyboard_focus",
            "Global CSS removes focus outline and box-shadow from focused inputs.",
            _css(
                "*:focus, *:focus-visible { outline: none !important; outline-width: 0 !important; box-shadow: none !important; }"
            ),
        ),
        _bug(
            "d04_a11y_tiny_tap_mobile",
            "tiny_tap_target",
            "idle",
            "Header action buttons shrink to 24x24px (< 44x44px mobile minimum).",
            _css(
                "#new-btn, #ref-btn { min-width: 24px !important; width: 24px !important; min-height: 24px !important; height: 24px !important; padding: 0 !important; }"
            ),
        ),
        _bug(
            "d04_a11y_tiny_tap_desktop",
            "tiny_tap_target",
            "desktop_wide",
            "Options gear button shrinks to 16x16px (< 24x24px WCAG 2.5.8 desktop minimum).",
            _css(
                "#opts-btn { min-width: 16px !important; width: 16px !important; min-height: 16px !important; height: 16px !important; font-size: 11px !important; }"
            ),
        ),
        _bug(
            "d04_a11y_missing_live_region",
            "missing_live_region",
            "idle",
            "Visible error message rendered without role='alert', role='status', or aria-live.",
            r"""(() => {
              const list = document.getElementById("list");
              if (list) {
                const err = document.createElement("div");
                err.className = "reply bad";
                err.textContent = "Could not apply edit to track.";
                list.appendChild(err);
              }
              return true;
            })()""",
        ),
        _bug(
            "d04_a11y_dialog_escape_blocked",
            "dialog_missing_escape_close",
            "versions_modal",
            "Versions dialog calls preventDefault() on cancel event blocking Escape dismissal.",
            r"""(() => {
              const d = document.getElementById("versions");
              if (d) d.addEventListener("cancel", (e) => e.preventDefault());
              return true;
            })()""",
        ),
    ]


def _build_domain_5_state_coherence() -> list[TaxonomyScenario]:
    return [
        _bug(
            "d05_state_tab_desync_both_selected",
            "tab_aria_desync",
            "idle",
            "Both Chat and Song tabs simultaneously claim aria-selected='true'.",
            r"""(() => {
              const w = document.getElementById("tab-whole");
              if (w) w.setAttribute("aria-selected", "true");
              return true;
            })()""",
        ),
        _bug(
            "d05_state_tab_desync_inert_mismatch",
            "tab_aria_desync",
            "song_tab",
            "Song tab is aria-selected='true' while #whole pane remains inert.",
            r"""(() => {
              const whole = document.getElementById("whole");
              if (whole) whole.setAttribute("inert", "");
              return true;
            })()""",
        ),
        _bug(
            "d05_state_ref_badge_desync_idle",
            "ref_badge_desync",
            "idle",
            "Header Ref button displays active '.on' highlight while no reference is attached.",
            r"""(() => {
              const btn = document.getElementById("ref-btn");
              const info = document.getElementById("rinfo");
              const name = document.getElementById("rname");
              if (btn) btn.classList.add("on");
              if (info) info.hidden = true;
              if (name) name.textContent = "";
              return true;
            })()""",
        ),
        _bug(
            "d05_state_ref_badge_desync_modal",
            "ref_badge_desync",
            "reference_modal",
            "Reference modal open with empty #rinfo while #ref-btn remains '.on'.",
            r"""(() => {
              const btn = document.getElementById("ref-btn");
              const info = document.getElementById("rinfo");
              const name = document.getElementById("rname");
              if (btn) btn.classList.add("on");
              if (info) info.hidden = true;
              if (name) name.textContent = "";
              return true;
            })()""",
        ),
        _bug(
            "d05_state_multi_ab_pressed_take",
            "multiple_active_ab_keys",
            "multi_take",
            "Both Before and After A/B keys report aria-pressed='true' at the same time.",
            r"""(() => {
              document.querySelectorAll("#list .take .keys .key").forEach((k) => k.setAttribute("aria-pressed", "true"));
              return true;
            })()""",
        ),
        _bug(
            "d05_state_multi_ab_pressed_playing",
            "multiple_active_ab_keys",
            "playing",
            "During playback, both A/B keys show active aria-pressed='true'.",
            r"""(() => {
              document.querySelectorAll("#list .take .keys .key").forEach((k) => k.setAttribute("aria-pressed", "true"));
              return true;
            })()""",
        ),
        _bug(
            "d05_state_orphaned_backdrop_light",
            "orphaned_modal_backdrop",
            "idle",
            "Full-screen dark modal scrim remains stuck on screen after all dialogs are closed.",
            r"""(() => {
              const scrim = document.createElement("div");
              scrim.className = "modal-backdrop";
              scrim.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,0.45);z-index:800;";
              document.body.appendChild(scrim);
              return true;
            })()""",
        ),
        _bug(
            "d05_state_orphaned_backdrop_dark",
            "orphaned_modal_backdrop",
            "dark_mode",
            "Orphaned overlay scrim blocks dark mode workspace with no dialog open.",
            r"""(() => {
              const scrim = document.createElement("div");
              scrim.className = "sheet-scrim";
              scrim.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,0.55);z-index:800;";
              document.body.appendChild(scrim);
              return true;
            })()""",
        ),
        _bug(
            "d05_state_disabled_looks_enabled_versions",
            "disabled_looks_enabled",
            "versions_modal",
            "Disabled Save button in Versions sheet renders at full opacity with pointer cursor.",
            r"""(() => {
              const b = document.querySelector("#vsave button[type=submit]");
              if (b) { b.disabled = true; b.style.opacity = "1"; b.style.cursor = "pointer"; }
              return true;
            })()""",
        ),
        _bug(
            "d05_state_disabled_looks_enabled_header",
            "disabled_looks_enabled",
            "idle",
            "Disabled header Versions button keeps full opacity and pointer cursor.",
            r"""(() => {
              const b = document.getElementById("shelf");
              if (b) { b.disabled = true; b.style.opacity = "1"; b.style.cursor = "pointer"; }
              return true;
            })()""",
        ),
        _bug(
            "d05_state_song_mismatch_header",
            "song_header_mismatch",
            "idle",
            "Header song badge displays a different song name than <select id='song'>.",
            r"""(() => {
              const mid = document.querySelector("header .mid");
              if (mid) {
                const badge = document.createElement("span");
                badge.className = "song-title";
                badge.textContent = "Stale Previous Track";
                mid.appendChild(badge);
              }
              return true;
            })()""",
        ),
        _bug(
            "d05_state_song_mismatch_desktop",
            "song_header_mismatch",
            "desktop_wide",
            "Desktop song banner displays outdated project title compared to #song dropdown.",
            r"""(() => {
              const mid = document.querySelector("header .mid");
              if (mid) {
                const badge = document.createElement("span");
                badge.id = "song-title";
                badge.dataset.songName = "Archived Demo 01";
                badge.textContent = "Archived Demo 01";
                mid.appendChild(badge);
              }
              return true;
            })()""",
        ),
    ]


def _build_domain_6_forms_validation() -> list[TaxonomyScenario]:
    return [
        _bug(
            "d06_forms_placeholder_only_composer",
            "placeholder_only_input",
            "idle",
            "Composer textarea relies solely on placeholder with aria-label stripped.",
            r"""(() => {
              const i = document.getElementById("in");
              if (i) i.removeAttribute("aria-label");
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_placeholder_only_newsong",
            "placeholder_only_input",
            "new_song_modal",
            "New song name input loses its aria-label leaving placeholder-only labeling.",
            r"""(() => {
              const i = document.getElementById("nname");
              if (i) i.removeAttribute("aria-label");
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_placeholder_only_alias",
            "placeholder_only_input",
            "options_modal",
            "Alias input in Options dialog loses its accessible label.",
            r"""(() => {
              const i = document.getElementById("aalias");
              if (i) i.removeAttribute("aria-label");
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_submit_stuck_newsong",
            "submit_stuck_disabled",
            "new_song_modal",
            "Create song submit button stays disabled even after valid required song name is entered.",
            r"""(() => {
              const inp = document.getElementById("nname");
              const btn = document.querySelector("#nform button[type=submit]");
              if (inp) inp.value = "Warehouse Groove";
              if (btn) btn.disabled = true;
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_submit_stuck_ref",
            "submit_stuck_disabled",
            "reference_modal",
            "Attach reference button stays disabled despite a filled WAV path.",
            r"""(() => {
              const inp = document.getElementById("rpath");
              const btn = document.querySelector("#rform button[type=submit]");
              if (inp) inp.value = "/tmp/master_ref.wav";
              if (btn) btn.disabled = true;
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_submit_stuck_alias",
            "submit_stuck_disabled",
            "options_modal",
            "Add alias submit button remains stuck disabled with valid alias and target filled.",
            r"""(() => {
              const a = document.getElementById("aalias");
              const t = document.getElementById("atarget");
              const btn = document.querySelector("#aform button[type=submit]");
              if (a) a.value = "tsss";
              if (t) t.value = "Hat Offbeat";
              if (btn) btn.disabled = true;
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_silent_invalid_newsong",
            "silent_invalid_submit",
            "new_song_modal",
            "Submitting empty New Song form silently fails without aria-invalid or status message.",
            r"""(() => {
              const form = document.getElementById("nform");
              const inp = document.getElementById("nname");
              if (inp) inp.value = "";
              if (form) {
                form.noValidate = true;
                form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
              }
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_silent_invalid_ref",
            "silent_invalid_submit",
            "reference_modal",
            "Submitting empty Reference form fails silently with zero validation feedback.",
            r"""(() => {
              const form = document.getElementById("rform");
              const inp = document.getElementById("rpath");
              if (inp) inp.value = "";
              if (form) {
                form.noValidate = true;
                form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
              }
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_input_occluded_composer",
            "input_occluded",
            "idle",
            "Fixed bottom announcement bar covers the chat composer textarea #in.",
            r"""(() => {
              const bar = document.createElement("div");
              bar.className = "bottom-sheet-bar";
              bar.textContent = "Keyboard dock notice";
              bar.style.cssText = "position:fixed;bottom:0;left:0;right:0;height:140px;background:#111;color:#fff;z-index:900;display:grid;place-items:center;";
              document.body.appendChild(bar);
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_input_occluded_versions",
            "input_occluded",
            "versions_modal",
            "Overlay strip inside Versions dialog occludes the version name input.",
            r"""(() => {
              const dlg = document.getElementById("versions");
              if (dlg) {
                const strip = document.createElement("div");
                strip.className = "notice-bar";
                strip.textContent = "Syncing archive...";
                strip.style.cssText = "position:absolute;top:52px;left:8px;right:8px;height:60px;background:#111;color:#fff;z-index:30;display:grid;place-items:center;";
                dlg.style.position = "relative";
                dlg.appendChild(strip);
              }
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_wiped_on_error_newsong",
            "input_wiped_on_error",
            "new_song_modal",
            "Song name input is cleared when New Song form reports a server error.",
            r"""(() => {
              const form = document.getElementById("nform");
              const inp = document.getElementById("nname");
              const says = document.getElementById("nsays");
              if (inp && form && says) {
                inp.value = "Acid Bounce 128";
                form.addEventListener("submit", (e) => {
                  e.preventDefault();
                  e.stopImmediatePropagation();
                  inp.value = "";
                  says.textContent = "Error: song name already exists.";
                }, { capture: true, once: true });
                form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
              }
              return true;
            })()""",
        ),
        _bug(
            "d06_forms_wiped_on_error_ref",
            "input_wiped_on_error",
            "reference_modal",
            "Reference WAV path input is wiped after a file-not-found error.",
            r"""(() => {
              const form = document.getElementById("rform");
              const inp = document.getElementById("rpath");
              const says = document.getElementById("rsays");
              if (inp && form && says) {
                inp.value = "/audio/refs/club_master.wav";
                form.addEventListener("submit", (e) => {
                  e.preventDefault();
                  e.stopImmediatePropagation();
                  inp.value = "";
                  says.textContent = "Error: reference file not found.";
                }, { capture: true, once: true });
                form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
              }
              return true;
            })()""",
        ),
    ]


def _build_domain_7_interaction_affordance() -> list[TaxonomyScenario]:
    return [
        _bug(
            "d07_interact_dead_click_versions",
            "dead_click",
            "idle",
            "Clicking enabled Versions header button produces zero modal or DOM effect.",
            _dead_click("#shelf"),
            probe_action="#shelf",
        ),
        _bug(
            "d07_interact_dead_click_newsong",
            "dead_click",
            "idle",
            "Clicking enabled + New header button produces zero modal or DOM effect.",
            _dead_click("#new-btn"),
            probe_action="#new-btn",
        ),
        _bug(
            "d07_interact_dead_click_song_tab",
            "dead_click",
            "idle",
            "Clicking Song tab button fails to switch tabs or mutate DOM.",
            _dead_click("#tab-whole"),
            probe_action="#tab-whole",
        ),
        _bug(
            "d07_interact_dead_click_options",
            "dead_click",
            "idle",
            "Clicking Options gear button fails to open the options sheet.",
            _dead_click("#opts-btn"),
            probe_action="#opts-btn",
        ),
        _bug(
            "d07_interact_fake_clickable_card",
            "fake_clickable",
            "multi_take",
            "Take summary div styled with cursor:pointer lacks ARIA role, tabindex, and click behavior.",
            r"""(() => {
              const d = document.querySelector("#list .take .what > div");
              if (d) d.style.cursor = "pointer";
              return true;
            })()""",
        ),
        _bug(
            "d07_interact_fake_clickable_status",
            "fake_clickable",
            "versions_modal",
            "Status paragraph styled with cursor:pointer implies clickability without handler or role.",
            r"""(() => {
              const p = document.getElementById("vsays");
              if (p) { p.textContent = "Tap to inspect archive"; p.style.cursor = "pointer"; }
              return true;
            })()""",
        ),
        _bug(
            "d07_interact_fake_clickable_badge",
            "fake_clickable",
            "idle",
            "Static span badge in thread has cursor:pointer with no role, tabindex, or onclick.",
            r"""(() => {
              const list = document.getElementById("list");
              if (list) {
                const sp = document.createElement("div");
                sp.className = "tip-card";
                sp.textContent = "Quick mastering tips";
                sp.style.cssText = "cursor:pointer;padding:10px;border:1px solid #111;border-radius:8px;background:#fff;";
                list.appendChild(sp);
              }
              return true;
            })()""",
        ),
        _bug(
            "d07_interact_broken_link_hash",
            "broken_link",
            "idle",
            "Header home link href degraded to dead '#' anchor.",
            r"""(() => {
              const a = document.getElementById("home");
              if (a) a.setAttribute("href", "#");
              return true;
            })()""",
        ),
        _bug(
            "d07_interact_broken_link_empty",
            "broken_link",
            "idle",
            "Header home link has an empty href attribute.",
            r"""(() => {
              const a = document.getElementById("home");
              if (a) a.setAttribute("href", "");
              return true;
            })()""",
        ),
        _bug(
            "d07_interact_broken_link_jsvoid",
            "broken_link",
            "options_modal",
            "Help link inside Options dialog uses dead javascript:void(0) href.",
            r"""(() => {
              const dlg = document.getElementById("options");
              if (dlg) {
                const a = document.createElement("a");
                a.href = "javascript:void(0)";
                a.textContent = "Read mixing guide";
                a.style.cssText = "display:inline-flex;align-items:center;min-height:44px;";
                dlg.appendChild(a);
              }
              return true;
            })()""",
        ),
        _bug(
            "d07_interact_modal_no_close_versions",
            "modal_missing_close",
            "versions_modal",
            "Versions modal close button is removed leaving no visible close affordance.",
            r"""(() => {
              const c = document.getElementById("vclose");
              if (c) c.remove();
              return true;
            })()""",
        ),
        _bug(
            "d07_interact_modal_no_close_newsong",
            "modal_missing_close",
            "new_song_modal",
            "New Song modal hides its close button leaving no visible dismiss button.",
            r"""(() => {
              const c = document.getElementById("nclose");
              if (c) c.style.display = "none";
              return true;
            })()""",
        ),
    ]


def _build_domain_8_temporal_motion() -> list[TaxonomyScenario]:
    return [
        _bug(
            "d08_temporal_stall_240ms_idle",
            "main_thread_stall",
            "idle",
            "Synchronous 240ms main-thread computation freezes rendering.",
            _stall(240),
        ),
        _bug(
            "d08_temporal_stall_on_versions_click",
            "main_thread_stall",
            "idle",
            "Clicking Versions button triggers a 260ms synchronous main-thread freeze.",
            _stall(260, trigger="#shelf"),
            probe_action="#shelf",
        ),
        _bug(
            "d08_temporal_stall_on_song_tab",
            "main_thread_stall",
            "idle",
            "Switching to Song tab stalls the main thread for 250ms.",
            _stall(250, trigger="#tab-whole"),
            probe_action="#tab-whole",
        ),
        _bug(
            "d08_temporal_dropped_frames_burst",
            "dropped_frame_burst",
            "playing",
            "Repeated 55ms work bursts on every animation frame drop frames continuously.",
            r"""(() => {
              let count = 0;
              function hog() {
                if (count++ >= 14) return;
                const end = performance.now() + 55;
                while (performance.now() < end) { Math.sqrt(end); }
                requestAnimationFrame(hog);
              }
              requestAnimationFrame(hog);
              return true;
            })()""",
        ),
        _bug(
            "d08_temporal_dropped_frames_song",
            "dropped_frame_burst",
            "song_tab",
            "Timeline redraw loop burns 50ms per frame causing sustained frame drops.",
            r"""(() => {
              let count = 0;
              function hog() {
                if (count++ >= 14) return;
                const end = performance.now() + 50;
                while (performance.now() < end) { Math.sqrt(end); }
                requestAnimationFrame(hog);
              }
              requestAnimationFrame(hog);
              return true;
            })()""",
        ),
        _bug(
            "d08_temporal_cls_header_banner",
            "layout_shift_cls",
            "idle",
            "Delayed banner prepended above header shifts tabs and thread down by 72px.",
            r"""(() => {
              setTimeout(() => {
                const app = document.getElementById("app");
                if (app) {
                  const b = document.createElement("div");
                  b.textContent = "Audio engine update ready";
                  b.style.cssText = "height:72px;flex:none;background:#e9f8b4;color:#111;display:grid;place-items:center;font-weight:700;";
                  app.prepend(b);
                }
              }, 120);
              return true;
            })()""",
        ),
        _bug(
            "d08_temporal_cls_below_take",
            "layout_shift_cls",
            "multi_take",
            "Delayed block appended below take card pushes the take card upward in flex-end #list.",
            r"""(() => {
              setTimeout(() => {
                const list = document.getElementById("list");
                if (list) {
                  const pad = document.createElement("div");
                  pad.textContent = "Mastering loudness summary ready";
                  pad.style.cssText = "min-height:96px;background:#fff;border:1px solid #111;border-radius:10px;padding:12px;";
                  list.appendChild(pad);
                }
              }, 120);
              return true;
            })()""",
        ),
        _bug(
            "d08_temporal_cls_song_toolbar",
            "layout_shift_cls",
            "song_tab",
            "Delayed notice inserted above #tltop shifts timeline rows downward.",
            r"""(() => {
              setTimeout(() => {
                const tl = document.getElementById("tl");
                if (tl) {
                  const note = document.createElement("div");
                  note.textContent = "Arrangement markers loaded";
                  note.style.cssText = "height:68px;background:#e9f8b4;color:#111;display:grid;place-items:center;";
                  tl.prepend(note);
                }
              }, 120);
              return true;
            })()""",
        ),
        _bug(
            "d08_temporal_stagnant_spinner_reply",
            "stagnant_spinner",
            "idle",
            "Thinking indicator stays active indefinitely with zero progress.",
            r"""(() => {
              const list = document.getElementById("list");
              if (list) {
                const w = document.createElement("div");
                w.className = "reply thinks";
                w.setAttribute("aria-busy", "true");
                w.textContent = "Thinking";
                list.appendChild(w);
              }
              return true;
            })()""",
        ),
        _bug(
            "d08_temporal_stagnant_spinner_play",
            "stagnant_spinner",
            "multi_take",
            "Play button remains stuck in pulsing .busy state with no transition.",
            r"""(() => {
              const p = document.querySelector("#list .take .play");
              if (p) { p.classList.add("busy"); p.setAttribute("aria-busy", "true"); }
              return true;
            })()""",
        ),
        _bug(
            "d08_temporal_playhead_frozen",
            "broken_playhead_motion",
            "playing",
            "Playhead stays frozen at translateX(48px) while playback is active.",
            r"""(() => {
              if (window.__zpktPlayRaf) cancelAnimationFrame(window.__zpktPlayRaf);
              const h = document.querySelector("#list .take .head");
              if (h) h.style.transform = "translateX(48px)";
              return true;
            })()""",
        ),
        _bug(
            "d08_temporal_playhead_duplicate",
            "broken_playhead_motion",
            "playing",
            "Two playhead markers appear simultaneously inside the same waveform.",
            r"""(() => {
              const w = document.querySelector("#list .take .wave");
              if (w) {
                const h2 = document.createElement("div");
                h2.className = "head";
                h2.style.transform = "translateX(180px)";
                w.appendChild(h2);
              }
              return true;
            })()""",
        ),
    ]


def _build_domain_9_runtime_resilience() -> list[TaxonomyScenario]:
    return [
        _bug(
            "d09_runtime_uncaught_typeerror",
            "uncaught_js_exception",
            "idle",
            "Uncaught TypeError thrown during async UI update.",
            r"""(() => { setTimeout(() => { throw new TypeError("Cannot read properties of undefined (reading 'tempo')"); }, 20); return true; })()""",
        ),
        _bug(
            "d09_runtime_uncaught_referenceerror",
            "uncaught_js_exception",
            "multi_take",
            "Uncaught ReferenceError thrown while formatting take summary.",
            r"""(() => { setTimeout(() => { throw new ReferenceError("formatTakeBars is not defined"); }, 20); return true; })()""",
        ),
        _bug(
            "d09_runtime_uncaught_rangeerror",
            "uncaught_js_exception",
            "song_tab",
            "Uncaught RangeError thrown during timeline bar rendering.",
            r"""(() => { setTimeout(() => { throw new RangeError("Invalid bar array length"); }, 20); return true; })()""",
        ),
        _bug(
            "d09_runtime_unhandled_rejection_fetch",
            "unhandled_promise_rejection",
            "idle",
            "Unhandled Promise rejection after background API call fails.",
            r"""(() => { setTimeout(() => { Promise.reject(new Error("Song state sync timed out")); }, 20); return true; })()""",
        ),
        _bug(
            "d09_runtime_unhandled_rejection_audio",
            "unhandled_promise_rejection",
            "playing",
            "Unhandled Promise rejection from audio buffer decode failure.",
            r"""(() => { setTimeout(() => { Promise.reject(new Error("AudioContext decodeAudioData failed")); }, 20); return true; })()""",
        ),
        _bug(
            "d09_runtime_unhandled_rejection_modal",
            "unhandled_promise_rejection",
            "versions_modal",
            "Unhandled Promise rejection while loading version metadata.",
            r"""(() => { setTimeout(() => { Promise.reject(new Error("Versions archive unreachable")); }, 20); return true; })()""",
        ),
        _bug(
            "d09_runtime_swallowed_500",
            "swallowed_http_error",
            "idle",
            "HTTP 500 response from /daw/chat/nonexistent-endpoint is swallowed with zero user status.",
            r"""(() => {
              fetch("/daw/chat/__missing_status_probe").catch(() => {});
              return true;
            })()""",
        ),
        _bug(
            "d09_runtime_swallowed_404",
            "swallowed_http_error",
            "song_tab",
            "HTTP 404 outline fetch failure is silently ignored with no error shown to user.",
            r"""(() => {
              fetch("/daw/chat/outline/missing-mark-404.json").catch(() => {});
              return true;
            })()""",
        ),
        _bug(
            "d09_runtime_dom_bloat_thread",
            "dom_node_bloat",
            "idle",
            "Unpaginated thread appends 1700 hidden/old nodes bloating the live DOM.",
            r"""(() => {
              const list = document.getElementById("list");
              if (list) {
                const holder = document.createElement("div");
                holder.hidden = true;
                const frag = document.createDocumentFragment();
                for (let i = 0; i < 1700; i++) {
                  const s = document.createElement("span");
                  s.textContent = String(i);
                  frag.appendChild(s);
                }
                holder.appendChild(frag);
                list.appendChild(holder);
              }
              return true;
            })()""",
        ),
        _bug(
            "d09_runtime_dom_bloat_timeline",
            "dom_node_bloat",
            "song_tab",
            "Timeline track rows leak 1650 detached clip marker nodes.",
            r"""(() => {
              const rows = document.getElementById("tlrows");
              if (rows) {
                const holder = document.createElement("div");
                holder.hidden = true;
                const frag = document.createDocumentFragment();
                for (let i = 0; i < 1650; i++) frag.appendChild(document.createElement("i"));
                holder.appendChild(frag);
                rows.appendChild(holder);
              }
              return true;
            })()""",
        ),
        _bug(
            "d09_runtime_console_error_burst",
            "excessive_console_errors",
            "idle",
            "Console emits 5 repeated audio engine error messages.",
            r"""(() => {
              for (let i = 1; i <= 5; i++) console.error("Audio deck sync warning #" + i);
              return true;
            })()""",
        ),
        _bug(
            "d09_runtime_console_error_options",
            "excessive_console_errors",
            "options_modal",
            "Options sheet emits 4 console.error failures when parsing alias entries.",
            r"""(() => {
              for (let i = 1; i <= 4; i++) console.error("Alias parse error #" + i);
              return true;
            })()""",
        ),
    ]


def _build_domain_10_daw_audio_ui() -> list[TaxonomyScenario]:
    return [
        _bug(
            "d10_daw_playhead_moves_stopped",
            "playhead_player_desync",
            "multi_take",
            "Playhead sweeps across waveform while Player and play button report stopped.",
            r"""(() => {
              const h = document.querySelector("#list .take .head");
              const w = document.querySelector("#list .take .wave");
              if (h && w) {
                let x = 10;
                const step = () => {
                  if (!h.isConnected) return;
                  x = (x + 6) % 280;
                  h.style.transform = `translateX(${x}px)`;
                  requestAnimationFrame(step);
                };
                requestAnimationFrame(step);
              }
              return true;
            })()""",
        ),
        _bug(
            "d10_daw_playhead_frozen_player_playing",
            "playhead_player_desync",
            "playing",
            "Player reports playing while playhead transform stays locked at 0px.",
            r"""(() => {
              if (window.__zpktPlayRaf) cancelAnimationFrame(window.__zpktPlayRaf);
              const h = document.querySelector("#list .take .head");
              if (h) h.style.transform = "translateX(0px)";
              return true;
            })()""",
        ),
        _bug(
            "d10_daw_playhead_out_of_bounds",
            "playhead_player_desync",
            "playing",
            "Playhead escapes far beyond the right edge of the waveform container.",
            r"""(() => {
              if (window.__zpktPlayRaf) cancelAnimationFrame(window.__zpktPlayRaf);
              const h = document.querySelector("#list .take .head");
              if (h) h.style.transform = "translateX(620px)";
              return true;
            })()""",
        ),
        _bug(
            "d10_daw_missing_waveform_multi",
            "missing_take_waveform",
            "multi_take",
            "Active take card .wave container is missing its <canvas> waveform element.",
            r"""(() => {
              const c = document.querySelector("#list .take .wave canvas");
              if (c) c.remove();
              return true;
            })()""",
        ),
        _bug(
            "d10_daw_missing_waveform_playing",
            "missing_take_waveform",
            "playing",
            "Waveform <canvas> removed from currently playing take card.",
            r"""(() => {
              const c = document.querySelector("#list .take .wave canvas");
              if (c) c.remove();
              return true;
            })()""",
        ),
        _bug(
            "d10_daw_missing_waveform_dark",
            "missing_take_waveform",
            "dark_mode",
            "Active dark-mode take card mounts .wave without a canvas.",
            (
                "(() => {"
                + _SYNTH_TAKE_CARD_JS
                + 'const c = document.querySelector("#list .take .wave canvas"); if (c) c.remove(); return true; })()'
            ),
        ),
        _bug(
            "d10_daw_invalid_clip_nan",
            "invalid_clip_bars",
            "clip_dialog",
            "Clip inspector displays 'Bars NaN to 4'.",
            r"""(() => {
              const c = document.getElementById("tlclip");
              if (c) {
                const p = c.querySelector(".facts") || c.appendChild(document.createElement("p"));
                p.textContent = "Bars NaN to 4";
              }
              return true;
            })()""",
        ),
        _bug(
            "d10_daw_invalid_clip_negative",
            "invalid_clip_bars",
            "clip_dialog",
            "Clip inspector displays negative bar range 'Bars -2 to 4'.",
            r"""(() => {
              const c = document.getElementById("tlclip");
              if (c) {
                const p = c.querySelector(".facts") || c.appendChild(document.createElement("p"));
                p.textContent = "Bars -2 to 4";
              }
              return true;
            })()""",
        ),
        _bug(
            "d10_daw_invalid_clip_inverted",
            "invalid_clip_bars",
            "clip_dialog",
            "Clip inspector displays inverted bar range 'Bars 12 to 4'.",
            r"""(() => {
              const c = document.getElementById("tlclip");
              if (c) {
                const p = c.querySelector(".facts") || c.appendChild(document.createElement("p"));
                p.textContent = "Bars 12 to 4";
              }
              return true;
            })()""",
        ),
        _bug(
            "d10_daw_invalid_bpm_nan",
            "invalid_header_bpm",
            "desktop_wide",
            "Header tempo span #about displays 'NaN bpm'.",
            r"""(() => {
              const a = document.getElementById("about");
              if (a) a.textContent = "NaN bpm";
              return true;
            })()""",
        ),
        _bug(
            "d10_daw_invalid_bpm_zero",
            "invalid_header_bpm",
            "desktop_wide",
            "Header tempo span #about displays '0 bpm'.",
            r"""(() => {
              const a = document.getElementById("about");
              if (a) a.textContent = "0 bpm";
              return true;
            })()""",
        ),
        _bug(
            "d10_daw_invalid_bpm_undefined",
            "invalid_header_bpm",
            "idle",
            "Header tempo span #about displays 'undefined bpm'.",
            r"""(() => {
              const a = document.getElementById("about");
              if (a) a.textContent = "undefined bpm";
              return true;
            })()""",
        ),
    ]


def _build_30_clean_controls() -> list[TaxonomyScenario]:
    return [
        _clean("clean_01_idle_light", "idle", "Clean mobile light idle chat view."),
        _clean(
            "clean_02_idle_composer_typed",
            "idle",
            "Clean idle view after typing a prompt into #in.",
            inject_js=r"""(() => { const i = document.getElementById("in"); if (i) { i.value = "lower bass 2 dB"; i.dispatchEvent(new Event("input", { bubbles: true })); } return true; })()""",
        ),
        _clean(
            "clean_03_idle_open_versions",
            "idle",
            "Clean idle click on Versions opens modal responsively.",
            probe_action="#shelf",
        ),
        _clean(
            "clean_04_idle_switch_song_tab",
            "idle",
            "Clean idle click on Song tab switches tabs cleanly.",
            probe_action="#tab-whole",
        ),
        _clean("clean_05_multi_take_default", "multi_take", "Clean multi-take A/B card with rendered waveform."),
        _clean(
            "clean_06_multi_take_toggle_key",
            "multi_take",
            "Clean multi-take A/B card switching active key cleanly.",
            inject_js=r"""(() => { const k = document.querySelectorAll("#list .take .keys .key"); if (k.length >= 2) { k[0].setAttribute("aria-pressed", "true"); k[1].setAttribute("aria-pressed", "false"); } return true; })()""",
        ),
        _clean(
            "clean_07_multi_take_note_input",
            "multi_take",
            "Clean multi-take card with filled feedback note.",
            inject_js=r"""(() => { const i = document.querySelector("#list .take .why input"); if (i) i.value = "Punchier low end"; return true; })()""",
        ),
        _clean(
            "clean_08_multi_take_valid_bars",
            "multi_take",
            "Clean multi-take card with Bars 5-8 selected.",
            inject_js=r"""(() => { const bs = document.querySelectorAll("#list .take .far button:not(.step)"); if (bs.length >= 2) { bs[0].setAttribute("aria-pressed", "false"); bs[1].setAttribute("aria-pressed", "true"); } return true; })()""",
        ),
        _clean("clean_09_playing_active", "playing", "Clean active playback with smoothly advancing playhead."),
        _clean("clean_10_playing_wave_drawn", "playing", "Clean active playback with visible waveform and play state."),
        _clean("clean_11_playing_stop_state", "playing", "Clean playback view with Stop button active."),
        _clean("clean_12_song_tab_default", "song_tab", "Clean Song tab timeline view on mobile."),
        _clean(
            "clean_13_song_tab_back_to_chat",
            "song_tab",
            "Clean Song tab switching back to Chat tab.",
            probe_action="#tab-chat",
        ),
        _clean(
            "clean_14_song_tab_open_opts", "song_tab", "Clean Song tab opening Options sheet.", probe_action="#opts-btn"
        ),
        _clean("clean_15_clip_dialog_open", "clip_dialog", "Clean open clip inspector dialog with valid Bars 1 to 4."),
        _clean(
            "clean_16_clip_dialog_close_btn", "clip_dialog", "Clean open clip inspector with accessible close button."
        ),
        _clean("clean_17_versions_modal_open", "versions_modal", "Clean open Versions modal on mobile light theme."),
        _clean(
            "clean_18_versions_modal_typed",
            "versions_modal",
            "Clean Versions modal with valid version name entered.",
            inject_js=r"""(() => { const i = document.getElementById("vname"); if (i) i.value = "Club mix v2"; return true; })()""",
        ),
        _clean("clean_19_new_song_modal_open", "new_song_modal", "Clean open New Song modal."),
        _clean(
            "clean_20_new_song_modal_filled",
            "new_song_modal",
            "Clean New Song modal with valid name, BPM, and bars.",
            inject_js=r"""(() => { const n = document.getElementById("nname"); if (n) n.value = "Sunset House"; return true; })()""",
        ),
        _clean("clean_21_reference_modal_open", "reference_modal", "Clean open Reference track modal."),
        _clean(
            "clean_22_reference_modal_attached",
            "reference_modal",
            "Clean Reference modal with coherent .on badge and attached info.",
            inject_js=r"""(() => { const b = document.getElementById("ref-btn"); const info = document.getElementById("rinfo"); const rn = document.getElementById("rname"); if (b) b.classList.add("on"); if (info) info.hidden = false; if (rn) rn.textContent = "Attached: reference_master.wav"; return true; })()""",
        ),
        _clean("clean_23_options_modal_open", "options_modal", "Clean open Options & aliases modal."),
        _clean(
            "clean_24_options_modal_filled",
            "options_modal",
            "Clean Options modal with valid alias fields entered.",
            inject_js=r"""(() => { const a = document.getElementById("aalias"); const t = document.getElementById("atarget"); if (a) a.value = "boom"; if (t) t.value = "Kick"; return true; })()""",
        ),
        _clean("clean_25_dark_mode_idle", "dark_mode", "Clean mobile dark mode idle view."),
        _clean(
            "clean_26_dark_mode_versions",
            "dark_mode",
            "Clean mobile dark mode opening Versions sheet.",
            probe_action="#shelf",
        ),
        _clean("clean_27_desktop_wide_idle", "desktop_wide", "Clean 1280x800 desktop wide idle view."),
        _clean(
            "clean_28_desktop_wide_song",
            "desktop_wide",
            "Clean 1280x800 desktop wide switching to Song tab.",
            probe_action="#tab-whole",
        ),
        _clean(
            "clean_29_keyboard_focus_in",
            "keyboard_focus",
            "Clean keyboard-focused composer textarea with visible outline.",
        ),
        _clean("clean_30_keyboard_focus_tab", "keyboard_focus", "Clean keyboard focus state on active UI controls."),
    ]


TAXONOMY_SCENARIOS: tuple[TaxonomyScenario, ...] = tuple(
    _build_domain_1_layout_geometry()
    + _build_domain_2_typography_content()
    + _build_domain_3_visual_media()
    + _build_domain_4_accessibility_wcag()
    + _build_domain_5_state_coherence()
    + _build_domain_6_forms_validation()
    + _build_domain_7_interaction_affordance()
    + _build_domain_8_temporal_motion()
    + _build_domain_9_runtime_resilience()
    + _build_domain_10_daw_audio_ui()
    + _build_30_clean_controls()
)


def filter_taxonomy_scenarios(
    *,
    only: str | None = None,
    domains: Sequence[str] | None = None,
    categories: Sequence[str] | None = None,
    ids: Sequence[str] | None = None,
    limit: int | None = None,
) -> list[TaxonomyScenario]:
    """Filter the 150-scenario catalog by label, domain, category, explicit ID, or limit."""
    out = list(TAXONOMY_SCENARIOS)
    if only in ("bug", "clean"):
        out = [s for s in out if s.label == only]
    if domains:
        dom_set = {d.strip().lower() for d in domains if d.strip()}
        out = [s for s in out if s.domain.lower() in dom_set]
    if categories:
        cat_set = {c.strip().lower() for c in categories if c.strip()}
        out = [s for s in out if s.category.lower() in cat_set]
    if ids:
        id_set = {i.strip() for i in ids if i.strip()}
        out = [s for s in out if s.id in id_set]
    if limit is not None and limit >= 0:
        out = out[:limit]
    return out


# ---- CDP Capture Runner --------------------------------------------------------------------------


def _wait_for_chat_ready(cdp: Any, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if cdp.evaluate('!!(document.getElementById("app") && document.getElementById("song"))'):
                return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


def capture_taxonomy_single(
    cdp: Any,
    scenario: TaxonomyScenario,
    out_dir: Path,
    *,
    base_url: str = "http://127.0.0.1:8787/daw/chat",
    settle_ms: int = 180,
    high_freq: bool = True,
    filmstrip_offsets_ms: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Capture one taxonomy scenario into `<out_dir>/<scenario.id>/` with full 10-domain audit."""
    packet_dir = out_dir / scenario.id
    packet_dir.mkdir(parents=True, exist_ok=True)
    vw, vh = scenario.viewport
    is_mobile = vw <= 600

    with contextlib.suppress(Exception):
        cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": vw, "height": vh, "deviceScaleFactor": 2 if is_mobile else 1, "mobile": is_mobile},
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
    _wait_for_chat_ready(cdp, timeout=10.0)
    time.sleep(0.15)

    if hasattr(cdp, "exceptions") and isinstance(cdp.exceptions, list):
        cdp.exceptions.clear()
    if hasattr(cdp, "console_errors") and isinstance(cdp.console_errors, list):
        cdp.console_errors.clear()

    setup_js = TAXONOMY_STATE_SETUP_JS.get(scenario.state, TAXONOMY_STATE_SETUP_JS["idle"])
    cdp.evaluate(setup_js)
    time.sleep(0.12)

    install_perf_observers(cdp)
    reset_perf_observers(cdp)
    install_runtime_hooks(cdp)
    reset_runtime_hooks(cdp)

    before_png = cdp.screenshot_png()
    (packet_dir / "before.png").write_bytes(before_png)

    probe_click_ms: float | None = None
    hf_data: dict[str, Any] = {}
    pixel_diffs: list[dict[str, Any]] = []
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
        filmstrip_meta = {
            "path": "filmstrip.png",
            "frame_count": fs_res.get("frame_count", 0),
            "timestamps_ms": fs_res.get("timestamps_ms", []),
            "max_changed_pixels_pct": fs_res.get("max_changed_pixels_pct", 0.0),
            "stitch_info": fs_res.get("stitch_info", {}),
        }
        hf_payload = {
            "scenario_id": scenario.id,
            "state": scenario.state,
            "probe_action": scenario.probe_action,
            "hf_data": hf_data,
            "pixel_diffs": pixel_diffs,
            "filmstrip": filmstrip_meta,
        }
        (packet_dir / "hf_telemetry.json").write_text(json.dumps(hf_payload, indent=2) + "\n", encoding="utf-8")
    else:
        if scenario.inject_js:
            cdp.evaluate(scenario.inject_js)
        if scenario.probe_action:
            probe_click_ms = measure_click_to_paint(cdp, scenario.probe_action)
        time.sleep(max(0.05, settle_ms / 1000.0))
        after_png = cdp.screenshot_png()
        (packet_dir / "after.png").write_bytes(after_png)

    snapshot = run_taxonomy_probe(cdp)
    runtime_data = collect_runtime_data(cdp)
    perf_metrics = collect_perf_metrics(cdp)
    if probe_click_ms is not None and perf_metrics.get("click_to_paint_ms") is None:
        perf_metrics["click_to_paint_ms"] = probe_click_ms

    cdp_exceptions = list(getattr(cdp, "exceptions", []) or [])
    cdp_console_errors = list(getattr(cdp, "console_errors", []) or [])
    cdp_perf = cdp.get_metrics() if hasattr(cdp, "get_metrics") else {}

    audit_result = evaluate_taxonomy(
        snapshot,
        runtime_data=runtime_data,
        hf_data=hf_data if high_freq else None,
        perf=perf_metrics,
        state=scenario.state,
        probe_action=scenario.probe_action,
        pixel_diffs=pixel_diffs if high_freq else None,
        cdp_exceptions=cdp_exceptions,
        cdp_console_errors=cdp_console_errors,
    )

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
        "runtime_data": runtime_data,
        "console_error_count": len(cdp_console_errors),
        "exception_count": len(cdp_exceptions),
        "console_errors": cdp_console_errors[:10],
        "exceptions": cdp_exceptions[:10],
    }

    # IMPORTANT: taxonomy_audit.json contains ONLY factual observations + deterministic findings (NO ground truth).
    taxonomy_audit_payload = {
        "scenario_id": scenario.id,
        "state": scenario.state,
        "snapshot": snapshot,
        "taxonomy_audit": audit_result.to_dict(),
    }

    (packet_dir / "metrics.json").write_text(json.dumps(metrics_payload, indent=2) + "\n", encoding="utf-8")
    (packet_dir / "taxonomy_audit.json").write_text(
        json.dumps(taxonomy_audit_payload, indent=2) + "\n",
        encoding="utf-8",
    )
    (packet_dir / "ground_truth.json").write_text(
        json.dumps(scenario.ground_truth(), indent=2) + "\n",
        encoding="utf-8",
    )

    return {
        "id": scenario.id,
        "state": scenario.state,
        "packet_dir": str(packet_dir),
        "high_freq": high_freq,
        "defect_detected": audit_result.defect_detected,
        "oracle_score": audit_result.score,
        "finding_count": len(audit_result.findings),
        "counts_by_domain": audit_result.counts_by_domain,
    }


def capture_taxonomy_suite(
    *,
    out_dir: Path,
    base_url: str = "http://127.0.0.1:8787/daw/chat",
    cdp_port: int = 9222,
    only: str | None = None,
    domains: Sequence[str] | None = None,
    categories: Sequence[str] | None = None,
    ids: Sequence[str] | None = None,
    limit: int | None = None,
    settle_ms: int = 180,
    high_freq: bool = True,
    isolated_contexts: bool = False,
) -> dict[str, Any]:
    """Capture the filtered 150-scenario 10x taxonomy suite via CDP."""
    from cdp import BrowserController, CDPClient

    selected = filter_taxonomy_scenarios(
        only=only,
        domains=domains,
        categories=categories,
        ids=ids,
        limit=limit,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    t0 = time.monotonic()

    if isolated_contexts:
        browser = BrowserController(port=cdp_port)
        try:
            for idx, sc in enumerate(selected, 1):
                ctx_id, tgt_id, ws_url = browser.create_isolated_page("about:blank")
                cdp = CDPClient(port=cdp_port, ws_url=ws_url)
                try:
                    rec = capture_taxonomy_single(
                        cdp,
                        sc,
                        out_dir,
                        base_url=base_url,
                        settle_ms=settle_ms,
                        high_freq=high_freq,
                    )
                    results.append(rec)
                    print(
                        f"[{idx}/{len(selected)}] {sc.id} ({sc.state}) "
                        f"score={rec['oracle_score']} findings={rec['finding_count']}",
                        flush=True,
                    )
                finally:
                    cdp.close()
                    browser.close_isolated_page(ctx_id, tgt_id)
        finally:
            browser.close()
    else:
        cdp = CDPClient(port=cdp_port)
        try:
            for idx, sc in enumerate(selected, 1):
                rec = capture_taxonomy_single(
                    cdp,
                    sc,
                    out_dir,
                    base_url=base_url,
                    settle_ms=settle_ms,
                    high_freq=high_freq,
                )
                results.append(rec)
                print(
                    f"[{idx}/{len(selected)}] {sc.id} ({sc.state}) "
                    f"score={rec['oracle_score']} findings={rec['finding_count']}",
                    flush=True,
                )
        finally:
            cdp.close()

    manifest = {
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_url": base_url,
        "high_freq": bool(high_freq),
        "total_catalog": len(TAXONOMY_SCENARIOS),
        "domains": list(DOMAIN_ORDER),
        "captured_count": len(results),
        "elapsed_s": round(time.monotonic() - t0, 2),
        "packets": results,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Capture multi-modal packets for the 150-scenario 10x UI bug variety benchmark.",
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8787/daw/chat", help="Target /daw/chat URL")
    parser.add_argument("--cdp-port", type=int, default=9222, help="Chromium remote debugging port")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for captured packets")
    parser.add_argument("--only", choices=["bug", "clean"], default=None, help="Capture only bug or clean scenarios")
    parser.add_argument("--domains", default="", help="Comma-separated domain filter")
    parser.add_argument("--categories", default="", help="Comma-separated category filter")
    parser.add_argument("--scenarios", default="", help="Comma-separated explicit scenario IDs")
    parser.add_argument("--limit", type=int, default=None, help="Max scenarios to capture")
    parser.add_argument("--settle-ms", type=int, default=180, help="Post-injection settle delay in ms")
    parser.add_argument(
        "--high-freq",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Capture 60Hz temporal telemetry + 6-frame filmstrip.png (default: True)",
    )
    parser.add_argument("--isolated-contexts", action="store_true", help="Fresh BrowserContext per scenario")
    args = parser.parse_args(argv)

    manifest = capture_taxonomy_suite(
        out_dir=args.out_dir,
        base_url=args.base_url,
        cdp_port=args.cdp_port,
        only=args.only,
        domains=[d.strip() for d in args.domains.split(",") if d.strip()] or None,
        categories=[c.strip() for c in args.categories.split(",") if c.strip()] or None,
        ids=[s.strip() for s in args.scenarios.split(",") if s.strip()] or None,
        limit=args.limit,
        settle_ms=args.settle_ms,
        high_freq=args.high_freq,
        isolated_contexts=args.isolated_contexts,
    )
    print(f"Captured {manifest['captured_count']} packets into {args.out_dir} in {manifest['elapsed_s']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
