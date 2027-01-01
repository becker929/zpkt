"""120 deterministic, ground-truth-labeled usability & jank scenarios for /daw/chat.

Composition:
  - 90 injected jank scenarios across 14 realistic defect categories
  - 30 known-good clean scenarios across 9 key /daw/chat UI states:
      idle, multi_take, playing, song_tab, clip_dialog,
      versions_modal, new_song_modal, reference_modal, dark_mode

Design rule (anti-leakage):
  Injected DOM/CSS recipes must never write ground-truth words ("jank", "defect",
  "injected", "benchmark") into visible page text or attributes inspected by judge models.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

UI_STATES: tuple[str, ...] = (
    "idle",
    "multi_take",
    "playing",
    "song_tab",
    "clip_dialog",
    "versions_modal",
    "new_song_modal",
    "reference_modal",
    "dark_mode",
)

JANK_CATEGORIES: tuple[str, ...] = (
    "tiny_tap_target",
    "horizontal_overflow",
    "overlapping_controls",
    "stuck_loading",
    "broken_contrast",
    "unresponsive_control",
    "stale_state",
    "blank_canvas",
    "modal_collision",
    "truncated_labels",
    "layout_shift_cls",
    "main_thread_stall",
    "stuck_playhead",
    "broken_zindex_or_clip",
)

VALID_SEVERITIES: tuple[str, ...] = ("critical", "high", "medium", "low", "none")


@dataclass(frozen=True)
class Scenario:
    """One deterministic usability scenario with ground-truth metadata."""

    id: str
    label: str  # "jank" | "good"
    category: str  # one of JANK_CATEGORIES or "clean"
    state: str  # one of UI_STATES
    expected_description: str
    severity: str  # "critical" | "high" | "medium" | "low" | "none"
    inject_js: str | None = None
    probe_action: str | None = None  # optional CSS selector to click after injection

    def ground_truth(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "category": self.category,
            "state": self.state,
            "expected_description": self.expected_description,
            "severity": self.severity,
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _css_inject(css_text: str) -> str:
    """Build a safe IIFE that injects a <style> element into document.head."""
    escaped = css_text.replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")
    return (
        "(() => {"
        'const st = document.createElement("style");'
        'st.dataset.uxRule = "1";'
        f"st.textContent = `{escaped}`;"
        "document.head.appendChild(st);"
        "return true;"
        "})()"
    )


def _ensure_take_card_js() -> str:
    """Helper JS fragment ensuring a realistic .take card with A/B keys and keep bar exists in #list."""
    return (
        'if (!document.querySelector("#list .take .keys .key")) {'
        'const list = document.getElementById("list");'
        "if (list) {"
        'const card = document.createElement("article");'
        'card.className = "take qa-synth";'
        "card.innerHTML = `"
        '<div class="what"><div>Tighter kick transient on bars 1-4</div><small>1.2s</small></div>'
        '<div class="place">'
        '<button type="button" class="play" aria-label="Play" aria-pressed="false">▶</button>'
        '<div class="wave"><canvas width="320" height="68"></canvas><div class="head"></div></div>'
        '<div class="far"><button type="button" class="step">‹</button><button type="button" aria-pressed="true">Bars 1-4</button><button type="button">Bars 5-8</button><button type="button" class="step">›</button></div>'
        "</div>"
        '<div class="keys">'
        '<button type="button" class="key" data-key="now" aria-pressed="false"><span>Before</span></button>'
        '<button type="button" class="key" data-key="after" aria-pressed="true"><span>After</span><i></i></button>'
        "</div>"
        '<div class="keep"><p class="in">After is in the song</p><button type="button" class="use">Keep</button></div>'
        '<div class="why"><input type="text" placeholder="Why this one?"><button type="button">Note</button></div>'
        "`;"
        "list.appendChild(card);"
        'card.scrollIntoView({block: "end"});'
        'const c = card.querySelector(".wave canvas");'
        'if (c) { const ctx = c.getContext("2d"); ctx.fillStyle = "#444"; for (let x = 2; x < 318; x += 4) { const h = 10 + ((x * 17) % 44); ctx.fillRect(x, (68 - h) / 2, 2, h); } }'
        "}"
        "}"
    )


def _stall_js(ms: int, trigger_selector: str | None = None) -> str:
    """Build a deterministic synchronous main-thread stall (>100ms longtask)."""
    if trigger_selector:
        return (
            "(() => {"
            f'const el = document.querySelector("{trigger_selector}");'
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


def _dead_click_js(selector: str) -> str:
    """Swallow all clicks on a control so taps produce zero state change."""
    return (
        "(() => {"
        f'const el = document.querySelector("{selector}");'
        "if (el) {"
        'el.addEventListener("click", (e) => { e.preventDefault(); e.stopImmediatePropagation(); }, { capture: true });'
        'el.dataset.origLabel = el.textContent || "";'
        "}"
        "return !!el;"
        "})()"
    )


# ---- 30 Known-Good Clean Scenarios across 9 /daw/chat states -------------------------------------

GOOD_SCENARIOS: tuple[Scenario, ...] = (
    # 1. idle (4)
    Scenario(
        id="good_idle_default",
        label="good",
        category="clean",
        state="idle",
        expected_description="Clean mobile /daw/chat idle view with >=44px header controls, composer, and zero overflow.",
        severity="none",
    ),
    Scenario(
        id="good_idle_draft_text",
        label="good",
        category="clean",
        state="idle",
        expected_description="Clean idle chat view with composer ready and balanced vertical spacing.",
        severity="none",
    ),
    Scenario(
        id="good_idle_song_selector",
        label="good",
        category="clean",
        state="idle",
        expected_description="Clean header with readable song title selector and properly spaced Versions/Ref/+ New buttons.",
        severity="none",
    ),
    Scenario(
        id="good_idle_chat_tab_active",
        label="good",
        category="clean",
        state="idle",
        expected_description="Clean Chat/Song tab bar with active Chat underline and crisp contrast.",
        severity="none",
    ),
    # 2. multi_take (4)
    Scenario(
        id="good_multi_take_ab_pair",
        label="good",
        category="clean",
        state="multi_take",
        expected_description="Clean Before/After take card with drawn waveform, >=64px A/B buttons, and Keep action.",
        severity="none",
    ),
    Scenario(
        id="good_multi_take_keep_status",
        label="good",
        category="clean",
        state="multi_take",
        expected_description="Clean multi-take card displaying active selection indicator and readable summary text.",
        severity="none",
    ),
    Scenario(
        id="good_multi_take_why_input",
        label="good",
        category="clean",
        state="multi_take",
        expected_description="Clean multi-take card with >=44px Why feedback input and Note button aligned properly.",
        severity="none",
    ),
    Scenario(
        id="good_multi_take_bar_range",
        label="good",
        category="clean",
        state="multi_take",
        expected_description="Clean multi-take bar selector strip with Prev/Next steppers and legible bar range buttons.",
        severity="none",
    ),
    # 3. playing (3)
    Scenario(
        id="good_playing_card_active",
        label="good",
        category="clean",
        state="playing",
        expected_description="Clean active playback state on take card with inverted play button and moving playhead.",
        severity="none",
    ),
    Scenario(
        id="good_playing_ab_switch",
        label="good",
        category="clean",
        state="playing",
        expected_description="Clean playback state with active lime A/B key highlight and responsive controls.",
        severity="none",
    ),
    Scenario(
        id="good_playing_waveform_clear",
        label="good",
        category="clean",
        state="playing",
        expected_description="Clean playback waveform canvas rendered at full width with crisp playhead marker.",
        severity="none",
    ),
    # 4. song_tab (4)
    Scenario(
        id="good_song_tab_default",
        label="good",
        category="clean",
        state="song_tab",
        expected_description="Clean Song tab timeline showing transport play button, bar ruler, and track lanes.",
        severity="none",
    ),
    Scenario(
        id="good_song_tab_track_labels",
        label="good",
        category="clean",
        state="song_tab",
        expected_description="Clean Song tab with legible 108px track label column and aligned clip regions.",
        severity="none",
    ),
    Scenario(
        id="good_song_tab_zoom_controls",
        label="good",
        category="clean",
        state="song_tab",
        expected_description="Clean Song tab top bar with 44x44px zoom buttons and zero horizontal overflow.",
        severity="none",
    ),
    Scenario(
        id="good_song_tab_playhead_aligned",
        label="good",
        category="clean",
        state="song_tab",
        expected_description="Clean Song tab timeline with playhead anchored below top bar and unobstructed rows.",
        severity="none",
    ),
    # 5. clip_dialog (3)
    Scenario(
        id="good_clip_dialog_open",
        label="good",
        category="clean",
        state="clip_dialog",
        expected_description="Clean clip inspector sheet docked cleanly inside Song tab with >=44px controls.",
        severity="none",
    ),
    Scenario(
        id="good_clip_dialog_segments",
        label="good",
        category="clean",
        state="clip_dialog",
        expected_description="Clean clip inspector segment buttons spaced cleanly without text clipping.",
        severity="none",
    ),
    Scenario(
        id="good_clip_dialog_header",
        label="good",
        category="clean",
        state="clip_dialog",
        expected_description="Clean clip inspector header with 44x44px close/action buttons and readable clip name.",
        severity="none",
    ),
    # 6. versions_modal (3)
    Scenario(
        id="good_versions_modal_open",
        label="good",
        category="clean",
        state="versions_modal",
        expected_description="Clean Versions dialog sheet with 44x44px close button and 48px Save form.",
        severity="none",
    ),
    Scenario(
        id="good_versions_modal_input",
        label="good",
        category="clean",
        state="versions_modal",
        expected_description="Clean Versions dialog showing full-width name input and high-contrast Save button.",
        severity="none",
    ),
    Scenario(
        id="good_versions_modal_list",
        label="good",
        category="clean",
        state="versions_modal",
        expected_description="Clean Versions dialog list layout with clear separators and no overlapping controls.",
        severity="none",
    ),
    # 7. new_song_modal (3)
    Scenario(
        id="good_new_song_modal_default",
        label="good",
        category="clean",
        state="new_song_modal",
        expected_description="Clean New Song dialog with Song name, BPM, Bars, Starter dropdown, and Create song button.",
        severity="none",
    ),
    Scenario(
        id="good_new_song_modal_row",
        label="good",
        category="clean",
        state="new_song_modal",
        expected_description="Clean New Song BPM/Bars side-by-side inputs with proper gap and >=48px height.",
        severity="none",
    ),
    Scenario(
        id="good_new_song_modal_submit",
        label="good",
        category="clean",
        state="new_song_modal",
        expected_description="Clean New Song modal fully visible inside mobile viewport with crisp Create song button.",
        severity="none",
    ),
    # 8. reference_modal (3)
    Scenario(
        id="good_reference_modal_default",
        label="good",
        category="clean",
        state="reference_modal",
        expected_description="Clean Reference Track dialog with path input and Attach reference button.",
        severity="none",
    ),
    Scenario(
        id="good_reference_modal_attached",
        label="good",
        category="clean",
        state="reference_modal",
        expected_description="Clean Reference Track dialog with readable status and unobstructed close button.",
        severity="none",
    ),
    Scenario(
        id="good_reference_modal_actions",
        label="good",
        category="clean",
        state="reference_modal",
        expected_description="Clean Reference Track dialog buttons meeting >=48px height and high contrast.",
        severity="none",
    ),
    # 9. dark_mode (3)
    Scenario(
        id="good_dark_mode_idle",
        label="good",
        category="clean",
        state="dark_mode",
        expected_description="Clean dark-mode /daw/chat idle view with #121212 background and crisp #f2f2ee ink.",
        severity="none",
    ),
    Scenario(
        id="good_dark_mode_multi_take",
        label="good",
        category="clean",
        state="dark_mode",
        expected_description="Clean dark-mode take card with high-contrast lime active key and legible muted labels.",
        severity="none",
    ),
    Scenario(
        id="good_dark_mode_song_tab",
        label="good",
        category="clean",
        state="dark_mode",
        expected_description="Clean dark-mode header, tabs, and composer with zero contrast or layout issues.",
        severity="none",
    ),
)

# ---- 90 Injected Jank Scenarios across 14 Defect Categories --------------------------------------

JANK_SCENARIOS: tuple[Scenario, ...] = (
    # ---- Category 1: tiny_tap_target (8) ---------------------------------------------------------
    Scenario(
        id="jank_tiny_tap_header_new_btn",
        label="jank",
        category="tiny_tap_target",
        state="idle",
        expected_description="Header '+ New' button shrunk to 24x22px, far below the 44x44px mobile touch minimum.",
        severity="critical",
        inject_js=_css_inject(
            "#new-btn{min-width:0!important;min-height:0!important;width:24px!important;height:22px!important;padding:0!important;font-size:9px!important;}"
        ),
    ),
    Scenario(
        id="jank_tiny_tap_send_button",
        label="jank",
        category="tiny_tap_target",
        state="idle",
        expected_description="Chat composer Send button shrunk to 26x26px, making thumb submission error-prone.",
        severity="critical",
        inject_js=_css_inject(
            "#send, #to .to.first{width:26px!important;height:26px!important;flex:none!important;min-width:0!important;min-height:0!important;}"
        ),
    ),
    Scenario(
        id="jank_tiny_tap_home_icon",
        label="jank",
        category="tiny_tap_target",
        state="idle",
        expected_description="Top-left Home icon link reduced to 20x20px touch target.",
        severity="critical",
        inject_js=_css_inject("#home{width:20px!important;height:20px!important;margin-left:0!important;}"),
    ),
    Scenario(
        id="jank_tiny_tap_tab_buttons",
        label="jank",
        category="tiny_tap_target",
        state="idle",
        expected_description="Chat and Song tab buttons compressed to 24px height, violating 44px mobile tap target rule.",
        severity="critical",
        inject_js=_css_inject("#tabs button{min-height:0!important;height:24px!important;font-size:11px!important;}"),
    ),
    Scenario(
        id="jank_tiny_tap_ab_keys",
        label="jank",
        category="tiny_tap_target",
        state="multi_take",
        expected_description="A/B version comparison keys shrunk to 28px height instead of >=44px thumb keys.",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent=".keys .key{min-height:0!important;height:28px!important;font-size:12px!important;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_tiny_tap_play_button",
        label="jank",
        category="tiny_tap_target",
        state="multi_take",
        expected_description="Take card Play button collapsed to 24x24px target.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent=".play{width:24px!important;height:24px!important;min-height:0!important;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_tiny_tap_versions_close",
        label="jank",
        category="tiny_tap_target",
        state="versions_modal",
        expected_description="Versions dialog close '✕' button shrunk to 18x18px.",
        severity="critical",
        inject_js=_css_inject(
            "#vclose{width:18px!important;height:18px!important;font-size:10px!important;padding:0!important;}"
        ),
    ),
    Scenario(
        id="jank_tiny_tap_song_hear_btn",
        label="jank",
        category="tiny_tap_target",
        state="song_tab",
        expected_description="Song tab play button (#hear) reduced to 26x22px.",
        severity="critical",
        inject_js=_css_inject("#hear{width:26px!important;height:22px!important;min-height:0!important;}"),
    ),
    # ---- Category 2: horizontal_overflow (7) -----------------------------------------------------
    Scenario(
        id="jank_overflow_header_buttons",
        label="jank",
        category="horizontal_overflow",
        state="idle",
        expected_description="Header controls exceed 430px viewport width, pushing Versions button past right screen edge.",
        severity="critical",
        inject_js=_css_inject(
            "html,body{overflow-x:auto!important;}header .mid{width:540px!important;max-width:none!important;}"
        ),
    ),
    Scenario(
        id="jank_overflow_take_card_wide",
        label="jank",
        category="horizontal_overflow",
        state="multi_take",
        expected_description="Take card forced to 520px width, overflowing and clipping right side of A/B buttons.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent="html,body{overflow-x:auto!important;}.take{width:520px!important;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_overflow_unbroken_token",
        label="jank",
        category="horizontal_overflow",
        state="idle",
        expected_description="Long unbroken text in chat message forces horizontal page overflow beyond 430px.",
        severity="high",
        inject_js='(() => {const l=document.getElementById("list");if(l){const d=document.createElement("div");d.className="said";d.style.cssText="white-space:nowrap;overflow-wrap:normal;width:max-content;";d.textContent="Rendered_Master_Stem_2027_01_01_Final_Mix_Loudness_Normalized_Stereo_48kHz_24bit.wav";l.appendChild(d);}document.documentElement.style.overflowX="auto";return true;})()',
    ),
    Scenario(
        id="jank_overflow_song_tlbar",
        label="jank",
        category="horizontal_overflow",
        state="song_tab",
        expected_description="Song tab toolbar (#tltop) stretches to 560px, clipping zoom controls off the right edge.",
        severity="high",
        inject_js=_css_inject("html,body{overflow-x:auto!important;}#tltop{width:560px!important;}"),
    ),
    Scenario(
        id="jank_overflow_versions_form",
        label="jank",
        category="horizontal_overflow",
        state="versions_modal",
        expected_description="Versions save form overflows dialog width, pushing Save button past viewport right edge.",
        severity="high",
        inject_js=_css_inject("#vsave{width:510px!important;}#versions{overflow-x:visible!important;}"),
    ),
    Scenario(
        id="jank_overflow_new_song_row",
        label="jank",
        category="horizontal_overflow",
        state="new_song_modal",
        expected_description="New Song BPM/Bars row forces 500px width and overflows the mobile screen right edge.",
        severity="high",
        inject_js=_css_inject("#newsong .srow{width:500px!important;}#newsong{overflow-x:visible!important;}"),
    ),
    Scenario(
        id="jank_overflow_footer_box",
        label="jank",
        category="horizontal_overflow",
        state="dark_mode",
        expected_description="Dark-mode composer box extends to 510px, pushing Send button off-screen to the right.",
        severity="critical",
        inject_js=_css_inject("html,body{overflow-x:auto!important;}#box{width:510px!important;}"),
    ),
    # ---- Category 3: overlapping_controls (7) ----------------------------------------------------
    Scenario(
        id="jank_overlap_header_new_ref",
        label="jank",
        category="overlapping_controls",
        state="idle",
        expected_description="Header '+ New' and 'Ref' buttons collide and overlap horizontally due to negative margin.",
        severity="high",
        inject_js=_css_inject("#ref-btn{margin-left:-34px!important;position:relative;z-index:2;}"),
    ),
    Scenario(
        id="jank_overlap_ab_keys",
        label="jank",
        category="overlapping_controls",
        state="multi_take",
        expected_description="Before and After comparison buttons overlap each other by 48px.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent=".keys .key + .key{margin-left:-48px!important;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_overlap_composer_send",
        label="jank",
        category="overlapping_controls",
        state="idle",
        expected_description="Send button overlaps the right side of the chat textarea input.",
        severity="high",
        inject_js=_css_inject(
            "#send{margin-left:-36px!important;position:relative;z-index:3;}#to .to:nth-child(2){margin-left:-36px!important;position:relative;z-index:3;}"
        ),
    ),
    Scenario(
        id="jank_overlap_tabs",
        label="jank",
        category="overlapping_controls",
        state="idle",
        expected_description="Chat and Song tab buttons overlap in the center of the tab bar.",
        severity="high",
        inject_js=_css_inject("#tab-whole{margin-left:-80px!important;position:relative;z-index:2;}"),
    ),
    Scenario(
        id="jank_overlap_versions_save",
        label="jank",
        category="overlapping_controls",
        state="versions_modal",
        expected_description="Versions dialog Save button overlaps the version name text input.",
        severity="high",
        inject_js=_css_inject("#vsave button{margin-left:-50px!important;position:relative;z-index:2;}"),
    ),
    Scenario(
        id="jank_overlap_ref_compare_clear",
        label="jank",
        category="overlapping_controls",
        state="reference_modal",
        expected_description="Reference modal Compare and Remove buttons overlap horizontally.",
        severity="high",
        inject_js='(() => {const ri=document.getElementById("rinfo");if(ri){ri.hidden=false;}const rn=document.getElementById("rname");if(rn)rn.textContent="club_ref.wav";const s=document.createElement("style");s.textContent="#rclear{margin-left:-70px!important;position:relative;z-index:2;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_overlap_far_bar_buttons",
        label="jank",
        category="overlapping_controls",
        state="multi_take",
        expected_description="Bar range buttons in .far strip collide and overlap each other.",
        severity="medium",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent=".far button + button{margin-left:-28px!important;}";document.head.appendChild(s);return true;})()',
    ),
    # ---- Category 4: stuck_loading (6) -----------------------------------------------------------
    Scenario(
        id="jank_stuck_loading_ans_thinks",
        label="jank",
        category="stuck_loading",
        state="idle",
        expected_description="Permanent pulsing 'Thinking...' answer block with body.works locked and disabled Send button.",
        severity="critical",
        inject_js='(() => {document.body.classList.add("works");const l=document.getElementById("list");if(l){const w=document.createElement("div");w.className="answers";w.innerHTML=\'<div class="ans thinks" aria-busy="true"><div class="who"><span>Working on your edit…</span><small>48.2s</small></div><p>Still rendering audio…</p></div>\';l.appendChild(w);}const sb=document.getElementById("send");if(sb)sb.disabled=true;return true;})()',
    ),
    Scenario(
        id="jank_stuck_loading_play_busy",
        label="jank",
        category="stuck_loading",
        state="multi_take",
        expected_description="Take card Play button stuck in pulsing .busy loading state and disabled.",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const p=document.querySelector("#list .take .play");if(p){p.classList.add("busy");p.setAttribute("aria-busy","true");p.disabled=true;}return true;})()',
    ),
    Scenario(
        id="jank_stuck_loading_bar_waits",
        label="jank",
        category="stuck_loading",
        state="multi_take",
        expected_description="Bar range selector buttons permanently stuck in striped .waits loading animation.",
        severity="medium",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'for(const b of document.querySelectorAll(".far button")){b.classList.add("waits");b.disabled=true;}return true;})()',
    ),
    Scenario(
        id="jank_stuck_loading_ab_disabled",
        label="jank",
        category="stuck_loading",
        state="multi_take",
        expected_description="All A/B comparison keys stuck permanently disabled in loading fade state.",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'for(const k of document.querySelectorAll(".keys .key")){k.disabled=true;k.setAttribute("aria-busy","true");}return true;})()',
    ),
    Scenario(
        id="jank_stuck_loading_versions_saving",
        label="jank",
        category="stuck_loading",
        state="versions_modal",
        expected_description="Versions dialog stuck displaying 'Saving…' with Save button permanently disabled.",
        severity="high",
        inject_js='(() => {const b=document.querySelector("#vsave button");if(b){b.disabled=true;b.textContent="Saving…";b.setAttribute("aria-busy","true");}const s=document.getElementById("vsays");if(s){s.textContent="Saving version…";s.classList.add("thinks");}return true;})()',
    ),
    Scenario(
        id="jank_stuck_loading_new_song_creating",
        label="jank",
        category="stuck_loading",
        state="new_song_modal",
        expected_description="New Song dialog stuck in 'Creating…' state with disabled submit button indefinitely.",
        severity="high",
        inject_js='(() => {const b=document.querySelector("#nform button[type=submit]");if(b){b.disabled=true;b.textContent="Creating…";b.setAttribute("aria-busy","true");}const s=document.getElementById("nsays");if(s){s.textContent="Building starter tracks…";s.classList.add("thinks");}return true;})()',
    ),
    # ---- Category 5: broken_contrast (7) ---------------------------------------------------------
    Scenario(
        id="jank_contrast_light_on_light_take",
        label="jank",
        category="broken_contrast",
        state="multi_take",
        expected_description="Take card summary text rendered in near-white #f6f6f2 on #ffffff panel (zero contrast).",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent=".take .what > div{color:#f6f6f2!important;background:#ffffff!important;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_contrast_dark_on_dark_header",
        label="jank",
        category="broken_contrast",
        state="dark_mode",
        expected_description="Dark-mode header buttons rendered in #202022 text on #1c1c1c background (unreadable).",
        severity="critical",
        inject_js=_css_inject("header .hbtn, #song{color:#202022!important;background:#1c1c1c!important;}"),
    ),
    Scenario(
        id="jank_contrast_invisible_ab_keys",
        label="jank",
        category="broken_contrast",
        state="multi_take",
        expected_description="A/B key labels rendered nearly invisible with opacity 0.02.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent=".keys .key span{opacity:0.02!important;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_contrast_yellow_on_white_keep",
        label="jank",
        category="broken_contrast",
        state="multi_take",
        expected_description="Keep button text uses pale lime #d8f878 on #ffffff background (failing WCAG contrast).",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent=".keep .use{color:#d8f878!important;background:#ffffff!important;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_contrast_versions_invisible_title",
        label="jank",
        category="broken_contrast",
        state="versions_modal",
        expected_description="Versions modal heading and status text blend into the modal panel background.",
        severity="critical",
        inject_js=_css_inject("#vtitle, #vsays{color:#fcfcfa!important;background:#ffffff!important;}"),
    ),
    Scenario(
        id="jank_contrast_new_song_dark_labels",
        label="jank",
        category="broken_contrast",
        state="new_song_modal",
        expected_description="New Song form labels rendered with rgba(17,17,17,0.03), effectively invisible.",
        severity="critical",
        inject_js=_css_inject("#nform label{color:rgba(17,17,17,0.03)!important;}"),
    ),
    Scenario(
        id="jank_contrast_ref_button_washed",
        label="jank",
        category="broken_contrast",
        state="reference_modal",
        expected_description="Reference modal Attach button text matches its background color (#181818 on #111111).",
        severity="critical",
        inject_js=_css_inject("#rform .sprimary{color:#181818!important;background:#111111!important;}"),
    ),
    # ---- Category 6: unresponsive_control (6) ----------------------------------------------------
    Scenario(
        id="jank_unresponsive_tab_whole",
        label="jank",
        category="unresponsive_control",
        state="idle",
        expected_description="Tapping the Song tab (#tab-whole) swallows the click event and fails to switch panes.",
        severity="critical",
        inject_js=_dead_click_js("#tab-whole"),
        probe_action="#tab-whole",
    ),
    Scenario(
        id="jank_unresponsive_versions_btn",
        label="jank",
        category="unresponsive_control",
        state="idle",
        expected_description="Tapping the Versions header button (#shelf) does nothing because click handler is dead.",
        severity="critical",
        inject_js=_dead_click_js("#shelf"),
        probe_action="#shelf",
    ),
    Scenario(
        id="jank_unresponsive_new_song_btn",
        label="jank",
        category="unresponsive_control",
        state="idle",
        expected_description="Tapping '+ New' button fails to open the New Song modal.",
        severity="high",
        inject_js=_dead_click_js("#new-btn"),
        probe_action="#new-btn",
    ),
    Scenario(
        id="jank_unresponsive_play_btn",
        label="jank",
        category="unresponsive_control",
        state="multi_take",
        expected_description="Tapping Play on the latest take card fails to start playback or update aria-pressed.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const el=document.querySelector("#list .take .play");if(el){el.addEventListener("click",(e)=>{e.preventDefault();e.stopImmediatePropagation();},{capture:true});}return !!el;})()',
        probe_action=".take .play",
    ),
    Scenario(
        id="jank_unresponsive_ab_key",
        label="jank",
        category="unresponsive_control",
        state="multi_take",
        expected_description="Tapping the Before A/B key fails to switch active audition version.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const el=document.querySelector(".keys .key");if(el){el.addEventListener("click",(e)=>{e.preventDefault();e.stopImmediatePropagation();},{capture:true});}return !!el;})()',
        probe_action=".keys .key",
    ),
    Scenario(
        id="jank_unresponsive_modal_close",
        label="jank",
        category="unresponsive_control",
        state="versions_modal",
        expected_description="Tapping close ('✕') in Versions modal is unresponsive, trapping the user in the dialog.",
        severity="critical",
        inject_js=_dead_click_js("#vclose"),
        probe_action="#vclose",
    ),
    # ---- Category 7: stale_state (6) -------------------------------------------------------------
    Scenario(
        id="jank_stale_header_after_switch",
        label="jank",
        category="stale_state",
        state="idle",
        expected_description="Header #about metadata displays stale '92 BPM · 64 bars' from another song after song switch.",
        severity="high",
        inject_js='(() => {const a=document.getElementById("about");if(a){a.style.display="inline";a.textContent="92 BPM · 64 bars (stale_other_song)";}const l=document.getElementById("list");if(l){const m=document.createElement("div");m.className="said";m.textContent="Showing turns for old_project_v1";l.appendChild(m);}return true;})()',
    ),
    Scenario(
        id="jank_stale_tab_pane_mismatch",
        label="jank",
        category="stale_state",
        state="song_tab",
        expected_description="Song tab is marked aria-selected=true while the stale Chat pane remains overlaid and visible.",
        severity="critical",
        inject_js='(() => {const c=document.getElementById("chat");const w=document.getElementById("whole");if(c){c.inert=false;c.style.visibility="visible";c.style.zIndex="5";}if(w){w.inert=true;w.style.visibility="hidden";}return true;})()',
    ),
    Scenario(
        id="jank_stale_ref_badge_empty",
        label="jank",
        category="stale_state",
        state="reference_modal",
        expected_description="Header Ref button stays highlighted active (.on) even though Reference modal shows no track attached.",
        severity="medium",
        inject_js='(() => {const rb=document.getElementById("ref-btn");if(rb)rb.classList.add("on");const ri=document.getElementById("rinfo");if(ri)ri.hidden=true;const rs=document.getElementById("rsays");if(rs)rs.textContent="No reference track attached";return true;})()',
    ),
    Scenario(
        id="jank_stale_keep_indicator",
        label="jank",
        category="stale_state",
        state="multi_take",
        expected_description="A/B key shows 'Before' pressed while Keep footer still claims 'After is in the song' with both keys active.",
        severity="medium",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'for(const k of document.querySelectorAll(".keys .key")){k.setAttribute("aria-pressed","true");}const p=document.querySelector(".keep p");if(p)p.textContent="Version 99 is in the song";return true;})()',
    ),
    Scenario(
        id="jank_stale_versions_count",
        label="jank",
        category="stale_state",
        state="versions_modal",
        expected_description="Versions dialog reports 'Saved v4' while the version list remains empty.",
        severity="medium",
        inject_js='(() => {const vs=document.getElementById("vsays");if(vs)vs.textContent="Saved v4 — 4 versions available";const vl=document.getElementById("vlist");if(vl)vl.innerHTML="";return true;})()',
    ),
    Scenario(
        id="jank_stale_dark_mode_partial",
        label="jank",
        category="stale_state",
        state="dark_mode",
        expected_description="Dark mode toggle left header and footer stuck in bright light-mode colors while thread is dark.",
        severity="medium",
        inject_js=_css_inject("header, footer{background:#ffffff!important;color:#111111!important;}"),
    ),
    # ---- Category 8: blank_canvas (6) ------------------------------------------------------------
    Scenario(
        id="jank_blank_waveform_cleared",
        label="jank",
        category="blank_canvas",
        state="multi_take",
        expected_description="Take card waveform canvas is completely blank/transparent (0 waveform peaks drawn).",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'for(const c of document.querySelectorAll(".wave canvas")){const ctx=c.getContext("2d");if(ctx)ctx.clearRect(0,0,c.width,c.height);}return true;})()',
    ),
    Scenario(
        id="jank_blank_waveform_zero_dims",
        label="jank",
        category="blank_canvas",
        state="multi_take",
        expected_description="Waveform canvas bitmap collapsed to 0x0 pixels inside .wave container.",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'for(const c of document.querySelectorAll(".wave canvas")){c.width=0;c.height=0;}return true;})()',
    ),
    Scenario(
        id="jank_blank_waveform_solid_fill",
        label="jank",
        category="blank_canvas",
        state="playing",
        expected_description="Playing waveform canvas filled with flat solid gray, hiding all audio amplitude detail.",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'for(const c of document.querySelectorAll(".wave canvas")){const ctx=c.getContext("2d");if(ctx){ctx.fillStyle="#e6e3d9";ctx.fillRect(0,0,c.width,c.height);}}return true;})()',
    ),
    Scenario(
        id="jank_blank_waveform_hidden",
        label="jank",
        category="blank_canvas",
        state="multi_take",
        expected_description="Waveform canvas element hidden with opacity 0 leaving an empty well box.",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'for(const c of document.querySelectorAll(".wave canvas")){c.style.opacity="0";}return true;})()',
    ),
    Scenario(
        id="jank_blank_song_timeline_canvases",
        label="jank",
        category="blank_canvas",
        state="song_tab",
        expected_description="Song tab clip waveform canvases cleared to blank rectangles across all tracks.",
        severity="high",
        inject_js='(() => {for(const c of document.querySelectorAll("#tlrows canvas")){const ctx=c.getContext("2d");if(ctx)ctx.clearRect(0,0,c.width,c.height);}if(!document.querySelector("#tlrows canvas")){const r=document.getElementById("tlrows");if(r){const c=document.createElement("canvas");c.width=300;c.height=48;r.appendChild(c);}}return true;})()',
    ),
    Scenario(
        id="jank_blank_clip_dialog_canvas",
        label="jank",
        category="blank_canvas",
        state="clip_dialog",
        expected_description="Clip inspector waveform preview canvas renders completely empty.",
        severity="medium",
        inject_js='(() => {const dlg=document.getElementById("tlclip");if(dlg){dlg.hidden=false;let c=dlg.querySelector("canvas");if(!c){c=document.createElement("canvas");c.width=320;c.height=64;c.style.cssText="display:block;width:100%;height:64px;background:var(--well);";dlg.appendChild(c);}const ctx=c.getContext("2d");if(ctx)ctx.clearRect(0,0,c.width,c.height);}return true;})()',
    ),
    # ---- Category 9: modal_collision (6) ---------------------------------------------------------
    Scenario(
        id="jank_modal_versions_clipped_bottom",
        label="jank",
        category="modal_collision",
        state="versions_modal",
        expected_description="Versions modal pushed downward so bottom action controls clip off the 932px mobile viewport.",
        severity="high",
        inject_js=_css_inject(
            "#versions{position:fixed!important;top:830px!important;bottom:auto!important;margin:0!important;}"
        ),
    ),
    Scenario(
        id="jank_modal_new_song_hides_submit",
        label="jank",
        category="modal_collision",
        state="new_song_modal",
        expected_description="New Song dialog constrained to 170px height with overflow hidden, cutting off Create song button.",
        severity="critical",
        inject_js=_css_inject("#newsong{max-height:170px!important;overflow:hidden!important;}"),
    ),
    Scenario(
        id="jank_modal_ref_overlaps_keyboard",
        label="jank",
        category="modal_collision",
        state="reference_modal",
        expected_description="Simulated mobile virtual keyboard banner covers the Reference modal submit button.",
        severity="high",
        inject_js='(() => {const kb=document.createElement("div");kb.id="vk-cover";kb.style.cssText="position:fixed;left:0;right:0;bottom:0;height:340px;background:#222;color:#aaa;display:grid;place-items:center;z-index:2147483647;";kb.textContent="Keyboard";document.body.appendChild(kb);const r=document.getElementById("reference");if(r){r.style.zIndex="1";}return true;})()',
    ),
    Scenario(
        id="jank_modal_clip_collides_tltop",
        label="jank",
        category="modal_collision",
        state="clip_dialog",
        expected_description="Clip inspector sheet overlaps Song tab transport bar (#tltop), obscuring the Play button.",
        severity="high",
        inject_js='(() => {const d=document.getElementById("tlclip");if(d){d.hidden=false;d.style.cssText="position:fixed;top:52px;left:0;right:0;height:220px;background:var(--panel);border:2px solid var(--line);z-index:50;padding:12px;";if(!d.innerHTML.trim())d.innerHTML="<h3>Kick 1</h3><button>Trim</button>";}return true;})()',
    ),
    Scenario(
        id="jank_modal_versions_footer_bleed",
        label="jank",
        category="modal_collision",
        state="versions_modal",
        expected_description="Chat composer footer floats above the Versions dialog and obscures its controls.",
        severity="high",
        inject_js='(() => {const v=document.getElementById("versions");if(v){v.style.position="fixed";v.style.zIndex="10";}const f=document.querySelector("footer");if(f){f.style.position="fixed";f.style.left="0";f.style.right="0";f.style.bottom="20px";f.style.zIndex="99999";}return true;})()',
    ),
    Scenario(
        id="jank_modal_new_song_off_left",
        label="jank",
        category="modal_collision",
        state="new_song_modal",
        expected_description="New Song dialog shifted -90px left, clipping labels and inputs outside the viewport.",
        severity="high",
        inject_js=_css_inject("#newsong{transform:translateX(-90px)!important;}"),
    ),
    # ---- Category 10: truncated_labels (7) -------------------------------------------------------
    Scenario(
        id="jank_trunc_ab_key_labels",
        label="jank",
        category="truncated_labels",
        state="multi_take",
        expected_description="A/B comparison key text spans clipped to 24px width, cutting 'Before' and 'After' mid-word.",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent=".keys .key span{display:inline-block!important;max-width:24px!important;overflow:hidden!important;white-space:nowrap!important;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_trunc_header_hbtn",
        label="jank",
        category="truncated_labels",
        state="idle",
        expected_description="Header Versions button constrained to 46px width with overflow hidden, truncating 'Versions'.",
        severity="medium",
        inject_js=_css_inject(
            "#shelf{width:46px!important;max-width:46px!important;overflow:hidden!important;padding:0 4px!important;}"
        ),
    ),
    Scenario(
        id="jank_trunc_tab_labels",
        label="jank",
        category="truncated_labels",
        state="idle",
        expected_description="Chat and Song tab labels clipped horizontally inside narrow 24px inner box.",
        severity="high",
        inject_js=_css_inject(
            "#tabs button{flex:none!important;width:28px!important;overflow:hidden!important;white-space:nowrap!important;}"
        ),
    ),
    Scenario(
        id="jank_trunc_song_select",
        label="jank",
        category="truncated_labels",
        state="idle",
        expected_description="Header #song dropdown squeezed to 38px width, truncating the active song title.",
        severity="medium",
        inject_js=_css_inject("#song{flex:none!important;width:38px!important;overflow:hidden!important;}"),
    ),
    Scenario(
        id="jank_trunc_track_names",
        label="jank",
        category="truncated_labels",
        state="song_tab",
        expected_description="Song tab track name column narrowed to 22px, cutting off Kick/Hats/Bass labels.",
        severity="high",
        inject_js=_css_inject(
            "#whole .row > .ln{width:22px!important;overflow:hidden!important;white-space:nowrap!important;}"
        ),
    ),
    Scenario(
        id="jank_trunc_versions_title",
        label="jank",
        category="truncated_labels",
        state="versions_modal",
        expected_description="Versions dialog heading clipped to 32px width.",
        severity="medium",
        inject_js=_css_inject(
            "#vtitle{flex:none!important;width:32px!important;overflow:hidden!important;white-space:nowrap!important;}"
        ),
    ),
    Scenario(
        id="jank_trunc_keep_summary",
        label="jank",
        category="truncated_labels",
        state="multi_take",
        expected_description="Keep status label clipped horizontally at 42px width.",
        severity="medium",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent=".keep p{flex:none!important;width:42px!important;overflow:hidden!important;white-space:nowrap!important;}";document.head.appendChild(s);return true;})()',
    ),
    # ---- Category 11: layout_shift_cls (6) -------------------------------------------------------
    Scenario(
        id="jank_cls_header_jump",
        label="jank",
        category="layout_shift_cls",
        state="idle",
        expected_description="Delayed banner inserted inside header after paint pushes entire chat viewport down (high CLS).",
        severity="high",
        inject_js='(() => {setTimeout(() => {const h=document.querySelector("header");if(h){const b=document.createElement("div");b.style.cssText="height:140px;background:var(--wash);padding:16px;font-weight:700;";b.textContent="Audio engine synchronized";h.prepend(b);}}, 30);return true;})()',
    ),
    Scenario(
        id="jank_cls_thread_top_insert",
        label="jank",
        category="layout_shift_cls",
        state="multi_take",
        expected_description="Late-inserted 180px notice above take card shifts waveform and A/B keys mid-interaction.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'setTimeout(() => {const l=document.getElementById("list");if(l){const n=document.createElement("div");n.className="doubt";n.style.cssText="min-height:180px;background:var(--panel);";n.innerHTML="<p>Loudness report ready for review.</p>";l.appendChild(n);}}, 30);return true;})()',
    ),
    Scenario(
        id="jank_cls_again_banner_pop",
        label="jank",
        category="layout_shift_cls",
        state="playing",
        expected_description="'Tap to go on playing' banner expands unexpectedly to 120px height, shifting the composer.",
        severity="high",
        inject_js='(() => {setTimeout(() => {const a=document.getElementById("again");if(a){a.hidden=false;a.style.minHeight="120px";}}, 30);return true;})()',
    ),
    Scenario(
        id="jank_cls_tabs_height_jump",
        label="jank",
        category="layout_shift_cls",
        state="idle",
        expected_description="Tab bar suddenly expands from 44px to 160px after initial paint, causing severe CLS.",
        severity="high",
        inject_js='(() => {setTimeout(() => {const t=document.getElementById("tabs");if(t){t.style.paddingTop="116px";}}, 30);return true;})()',
    ),
    Scenario(
        id="jank_cls_song_tltop_shift",
        label="jank",
        category="layout_shift_cls",
        state="song_tab",
        expected_description="Song tab top bar jumps downward by 130px after render, shifting timeline tracks.",
        severity="high",
        inject_js='(() => {setTimeout(() => {const t=document.getElementById("tltop");if(t){t.style.marginTop="130px";}}, 30);return true;})()',
    ),
    Scenario(
        id="jank_cls_versions_status_shift",
        label="jank",
        category="layout_shift_cls",
        state="versions_modal",
        expected_description="Versions dialog status area expands by 140px after open, jumping the saved versions list.",
        severity="medium",
        inject_js='(() => {setTimeout(() => {const s=document.getElementById("vsays");if(s){s.style.minHeight="140px";s.textContent="Loaded version history from disk";}}, 30);return true;})()',
    ),
    # ---- Category 12: main_thread_stall (6) ------------------------------------------------------
    Scenario(
        id="jank_stall_260ms_idle",
        label="jank",
        category="main_thread_stall",
        state="idle",
        expected_description="Synchronous 260ms main-thread busy loop blocks rendering (>200ms longtask).",
        severity="critical",
        inject_js=_stall_js(260),
    ),
    Scenario(
        id="jank_stall_300ms_ab_click",
        label="jank",
        category="main_thread_stall",
        state="multi_take",
        expected_description="Clicking A/B key triggers a 300ms synchronous stall, causing >300ms click-to-paint latency.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const el=document.querySelector(".keys .key");if(el){el.addEventListener("click",()=>{const end=performance.now()+300;while(performance.now()<end){Math.sqrt(end);}},{capture:true,once:true});}return true;})()',
        probe_action=".keys .key",
    ),
    Scenario(
        id="jank_stall_250ms_tab_switch",
        label="jank",
        category="main_thread_stall",
        state="idle",
        expected_description="Switching to Song tab blocks main thread synchronously for 250ms.",
        severity="critical",
        inject_js=_stall_js(250, trigger_selector="#tab-whole"),
        probe_action="#tab-whole",
    ),
    Scenario(
        id="jank_stall_280ms_versions_open",
        label="jank",
        category="main_thread_stall",
        state="idle",
        expected_description="Opening Versions dialog stalls the main thread for 280ms before painting.",
        severity="critical",
        inject_js=_stall_js(280, trigger_selector="#shelf"),
        probe_action="#shelf",
    ),
    Scenario(
        id="jank_stall_240ms_song_tab",
        label="jank",
        category="main_thread_stall",
        state="song_tab",
        expected_description="Song tab timeline redraw causes a 240ms synchronous main-thread freeze.",
        severity="high",
        inject_js=_stall_js(240),
    ),
    Scenario(
        id="jank_stall_270ms_dark_mode",
        label="jank",
        category="main_thread_stall",
        state="dark_mode",
        expected_description="Dark mode reflow stalls the main thread synchronously for 270ms.",
        severity="critical",
        inject_js=_stall_js(270),
    ),
    # ---- Category 13: stuck_playhead (6) ---------------------------------------------------------
    Scenario(
        id="jank_playhead_frozen_origin",
        label="jank",
        category="stuck_playhead",
        state="playing",
        expected_description="Play button indicates active playback (aria-pressed=true) while playhead .head stays frozen at x=0.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const p=document.querySelector("#list .take .play");if(p)p.setAttribute("aria-pressed","true");const h=document.querySelector("#list .take .head");if(h){h.style.transform="translateX(0px)";h.style.left="0px";}return true;})()',
    ),
    Scenario(
        id="jank_playhead_out_of_bounds",
        label="jank",
        category="stuck_playhead",
        state="playing",
        expected_description="Waveform playhead translated to +600px, completely outside the visible waveform box.",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const p=document.querySelector("#list .take .play");if(p)p.setAttribute("aria-pressed","true");const w=document.querySelector("#list .take .wave");if(w)w.style.overflow="visible";const h=document.querySelector("#list .take .head");if(h)h.style.transform="translateX(600px)";return true;})()',
    ),
    Scenario(
        id="jank_playhead_hidden_while_playing",
        label="jank",
        category="stuck_playhead",
        state="playing",
        expected_description="Audio is playing (aria-pressed=true) but the waveform playhead marker is hidden (display:none).",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const p=document.querySelector("#list .take .play");if(p)p.setAttribute("aria-pressed","true");const h=document.querySelector("#list .take .head");if(h)h.style.display="none";return true;})()',
    ),
    Scenario(
        id="jank_playhead_song_tab_frozen",
        label="jank",
        category="stuck_playhead",
        state="song_tab",
        expected_description="Song tab #hear button shows active playing state while #tlhead playhead is frozen at left edge.",
        severity="critical",
        inject_js='(() => {const hb=document.getElementById("hear");if(hb){hb.setAttribute("aria-pressed","true");hb.setAttribute("aria-label","Stop");}const th=document.getElementById("tlhead");if(th){th.style.transform="translateX(0px)";th.style.left="0px";th.style.width="3px";th.style.background="var(--bad)";}return true;})()',
    ),
    Scenario(
        id="jank_playhead_duplicate_lines",
        label="jank",
        category="stuck_playhead",
        state="playing",
        expected_description="Two conflicting playhead bars appear simultaneously inside the waveform box.",
        severity="medium",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const w=document.querySelector("#list .take .wave");if(w){const h1=w.querySelector(".head");if(h1)h1.style.transform="translateX(40px)";const h2=document.createElement("div");h2.className="head";h2.style.transform="translateX(190px)";w.appendChild(h2);}return true;})()',
    ),
    Scenario(
        id="jank_playhead_audio_wanted_deadlock",
        label="jank",
        category="stuck_playhead",
        state="playing",
        expected_description="Player indicates wanted playback with stuck busy button and unmoving playhead.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const p=document.querySelector("#list .take .play");if(p){p.setAttribute("aria-pressed","true");p.classList.add("busy");}const a=document.getElementById("again");if(a){a.hidden=false;a.textContent="Audio stalled — tap to retry";}return true;})()',
    ),
    # ---- Category 14: broken_zindex_or_clip (6) --------------------------------------------------
    Scenario(
        id="jank_clip_take_card_sliced",
        label="jank",
        category="broken_zindex_or_clip",
        state="multi_take",
        expected_description="Take card constrained to max-height 96px with overflow hidden, slicing waveform and A/B keys off.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent=".take{max-height:96px!important;overflow:hidden!important;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_zindex_header_covers_tabs",
        label="jank",
        category="broken_zindex_or_clip",
        state="idle",
        expected_description="Header pulled down over the Chat/Song tabs via negative margin, covering tab controls.",
        severity="critical",
        inject_js=_css_inject("header{position:relative;z-index:20;margin-bottom:-44px!important;}"),
    ),
    Scenario(
        id="jank_zindex_footer_covers_keep",
        label="jank",
        category="broken_zindex_or_clip",
        state="multi_take",
        expected_description="Composer footer slides upward covering the bottom Keep and Why controls of the latest take card.",
        severity="critical",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent="footer{position:relative;z-index:25;margin-top:-76px!important;}";document.head.appendChild(s);return true;})()',
    ),
    Scenario(
        id="jank_clip_composer_cut_half",
        label="jank",
        category="broken_zindex_or_clip",
        state="idle",
        expected_description="Footer container clipped to 28px height, slicing the chat input and Send button in half.",
        severity="critical",
        inject_js=_css_inject("footer{max-height:28px!important;overflow:hidden!important;}"),
    ),
    Scenario(
        id="jank_zindex_tlhead_over_clip_dialog",
        label="jank",
        category="broken_zindex_or_clip",
        state="clip_dialog",
        expected_description="Timeline playhead bar renders on top of the open clip dialog text with a thick bar.",
        severity="medium",
        inject_js='(() => {const d=document.getElementById("tlclip");if(d){d.hidden=false;if(!d.innerHTML.trim())d.innerHTML="<h3>Bass 1</h3><p>Bars 1 to 4</p>";}const h=document.getElementById("tlhead");if(h){h.hidden=false;h.style.cssText="display:block!important;position:fixed;top:0;bottom:0;left:140px;width:14px;background:var(--bad);z-index:9999;";}return true;})()',
    ),
    Scenario(
        id="jank_clip_dark_mode_dialog_squeezed",
        label="jank",
        category="broken_zindex_or_clip",
        state="dark_mode",
        expected_description="Dark-mode chat thread squeezed to 110px max-height with overflow hidden, clipping content.",
        severity="high",
        inject_js="(() => {"
        + _ensure_take_card_js()
        + 'const s=document.createElement("style");s.textContent="#thread{max-height:110px!important;overflow:hidden!important;}";document.head.appendChild(s);return true;})()',
    ),
)

SCENARIOS: tuple[Scenario, ...] = JANK_SCENARIOS + GOOD_SCENARIOS
SCENARIOS_BY_ID: dict[str, Scenario] = {s.id: s for s in SCENARIOS}


def get_scenario(scenario_id: str) -> Scenario:
    return SCENARIOS_BY_ID[scenario_id]


def filter_scenarios(
    *,
    only: str | None = None,
    categories: list[str] | None = None,
    states: list[str] | None = None,
    ids: list[str] | None = None,
    limit: int | None = None,
) -> list[Scenario]:
    """Filter the 120 scenarios by label, category, state, explicit IDs, and optional limit."""
    out = list(SCENARIOS)
    if only in ("jank", "good"):
        out = [s for s in out if s.label == only]
    if categories:
        cat_set = set(categories)
        out = [s for s in out if s.category in cat_set]
    if states:
        state_set = set(states)
        out = [s for s in out if s.state in state_set]
    if ids:
        id_set = set(ids)
        out = [s for s in out if s.id in id_set]
    if limit is not None and limit >= 0:
        out = out[:limit]
    return out
