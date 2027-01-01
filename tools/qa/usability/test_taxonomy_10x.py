"""Pure-stdlib unittest suite for Stage C & D 10x UI Bug Variety Taxonomy,
10-Domain Oracle Engine, 150-Scenario Benchmark, and Autonomous Bug Hound Runner.

ZERO pytest! Run with:
    python3 -m unittest discover -s tools/qa/usability -p "test_*.py" -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
if str(USABILITY_DIR) not in sys.path:
    sys.path.insert(0, str(USABILITY_DIR))

import bug_hounds  # noqa: E402
import filmstrip  # noqa: E402
import taxonomy_oracles  # noqa: E402
import taxonomy_scenarios  # noqa: E402

LEAK_WORDS: tuple[str, ...] = ("jank", "defect", "injected", "benchmark", "oracle", "taxonomy")


def _make_clean_snapshot(
    *,
    width: int = 430,
    height: int = 932,
    dark: bool = False,
    with_modal: bool = False,
    with_take: bool = False,
    with_clip_dialog: bool = False,
) -> dict[str, Any]:
    """Build a realistic, clean /daw/chat 10-domain snapshot expected to yield 0 findings."""
    bg = "rgba(28, 28, 28, 1)" if dark else "rgba(255, 255, 255, 1)"
    page_bg = "rgba(18, 18, 18, 1)" if dark else "rgba(241, 238, 230, 1)"
    ink = "rgba(242, 242, 238, 1)" if dark else "rgba(17, 17, 17, 1)"
    border = "rgba(86, 86, 86, 1)" if dark else "rgba(17, 17, 17, 1)"

    interactive: list[dict[str, Any]] = [
        {
            "selector": "a#home",
            "tag": "a",
            "id": "home",
            "input_type": "",
            "role": "",
            "class_name": "",
            "text": "Homepage",
            "accessible_name": "Homepage",
            "has_accessible_name": True,
            "disabled": False,
            "rect": {"x": 0, "y": 4, "width": 44, "height": 44, "right": 44, "bottom": 48},
            "label_rect": None,
            "parent_key": "div.mid:1",
            "in_top_dialog": False,
            "z_index": "auto",
            "position": "static",
            "opacity": 1.0,
            "cursor": "pointer",
            "border_width_px": 0.0,
            "border_style": "none",
            "border_color": "rgba(0, 0, 0, 0)",
            "background_color": bg,
            "parent_background_color": bg,
            "clipped_x": False,
            "clipped_y": False,
            "occluded_by": "",
        },
        {
            "selector": "button#shelf",
            "tag": "button",
            "id": "shelf",
            "input_type": "",
            "role": "",
            "class_name": "hbtn",
            "text": "Versions",
            "accessible_name": "Versions",
            "has_accessible_name": True,
            "disabled": False,
            "rect": {"x": 280, "y": 4, "width": 78, "height": 44, "right": 358, "bottom": 48},
            "label_rect": None,
            "parent_key": "div.mid:1",
            "in_top_dialog": False,
            "z_index": "auto",
            "position": "static",
            "opacity": 1.0,
            "cursor": "pointer",
            "border_width_px": 1.0,
            "border_style": "solid",
            "border_color": border,
            "background_color": bg,
            "parent_background_color": bg,
            "clipped_x": False,
            "clipped_y": False,
            "occluded_by": "",
        },
        {
            "selector": "button#send",
            "tag": "button",
            "id": "send",
            "input_type": "",
            "role": "",
            "class_name": "",
            "text": "Send",
            "accessible_name": "Send",
            "has_accessible_name": True,
            "disabled": True,
            "rect": {
                "x": width - 64,
                "y": height - 68,
                "width": 52,
                "height": 52,
                "right": width - 12,
                "bottom": height - 16,
            },
            "label_rect": None,
            "parent_key": "div#box:2",
            "in_top_dialog": False,
            "z_index": "auto",
            "position": "static",
            "opacity": 0.45,
            "cursor": "default",
            "border_width_px": 1.5,
            "border_style": "solid",
            "border_color": border,
            "background_color": "rgba(198, 244, 50, 1)",
            "parent_background_color": page_bg,
            "clipped_x": False,
            "clipped_y": False,
            "occluded_by": "",
        },
        # Checkbox inside 48px label (like #opt-smart-slow in /daw/chat) -> MUST NOT trigger tiny_tap_target
        {
            "selector": "input#opt-smart-slow",
            "tag": "input",
            "id": "opt-smart-slow",
            "input_type": "checkbox",
            "role": "",
            "class_name": "",
            "text": "",
            "accessible_name": "Cascade all the way to Smart & Slow",
            "has_accessible_name": True,
            "disabled": False,
            "rect": {"x": 24, "y": 140, "width": 22, "height": 22, "right": 46, "bottom": 162},
            "label_rect": {"x": 16, "y": 128, "width": 360, "height": 48, "right": 376, "bottom": 176},
            "parent_key": "label.otog:3",
            "in_top_dialog": with_modal,
            "z_index": "auto",
            "position": "static",
            "opacity": 1.0,
            "cursor": "pointer",
            "border_width_px": 0.0,
            "border_style": "none",
            "border_color": "rgba(0, 0, 0, 0)",
            "background_color": page_bg,
            "parent_background_color": bg,
            "clipped_x": False,
            "clipped_y": False,
            "occluded_by": "",
        },
    ]

    canvases: list[dict[str, Any]] = []
    active_takes: list[dict[str, Any]] = []
    take_keys_state: list[dict[str, Any]] = []
    if with_take:
        canvases.append(
            {
                "selector": "canvas",
                "in_wave": True,
                "in_timeline": False,
                "in_active_take": True,
                "take_play_enabled": True,
                "take_has_keys": True,
                "hidden_self": False,
                "rect": {"x": 76, "y": 420, "width": 320, "height": 68, "right": 396, "bottom": 488},
                "pixel_width": 320,
                "pixel_height": 68,
                "non_empty_samples": 420,
                "unique_colors": 3,
            }
        )
        active_takes.append(
            {
                "selector": "article.take",
                "has_keys": True,
                "play_enabled": True,
                "wave_visible": True,
                "has_canvas": True,
            }
        )
        take_keys_state.append(
            {
                "selector": "article.take",
                "key_count": 2,
                "pressed_count": 1,
                "pressed_selectors": ["button.key[1]"],
            }
        )

    open_dialogs: list[dict[str, Any]] = []
    if with_modal:
        open_dialogs.append(
            {
                "selector": "dialog#versions",
                "tag": "dialog",
                "rect": {"x": 0, "y": 300, "width": width, "height": 420, "right": width, "bottom": 720},
                "has_close_button": True,
                "close_button_occluded": "",
                "occluded_by": "",
                "clipped_x": False,
                "clipped_y": False,
                "escape_blocked": False,
            }
        )

    return {
        "viewport": {
            "width": width,
            "height": height,
            "scrollWidth": width,
            "scrollHeight": height,
            "devicePixelRatio": 2 if width <= 600 else 1,
        },
        "theme": {"attr": "dark" if dark else "light", "effective_dark": dark},
        "html_lang": "en",
        "dom_node_count": 185,
        "interactive": interactive,
        "overflow_elements": [],
        "sticky_header_overlaps": [],
        "collapsed_containers": [],
        "text_elements": [
            {
                "selector": "button#shelf",
                "tag": "button",
                "text": "Versions",
                "rect": {"x": 280, "y": 4, "width": 78, "height": 44, "right": 358, "bottom": 48},
                "color": ink,
                "background_color": bg,
                "font_size_px": 13.0,
                "font_weight": 600,
                "line_height_px": 17.5,
                "opacity": 1.0,
                "disabled": False,
                "truncated": False,
                "scroll_width": 78.0,
                "client_width": 78.0,
                "scroll_height": 44.0,
                "client_height": 44.0,
            }
        ],
        "selects": [
            {
                "selector": "select#song",
                "id": "song",
                "value": "house_demo",
                "selected_text": "house_demo",
                "measured_text_width": 84.0,
                "available_width": 160.0,
                "options_count": 2,
            }
        ],
        "empty_controls": [],
        "canvases": canvases,
        "images": [],
        "svgs": [
            {
                "selector": "svg#down",
                "rect": {"x": 150, "y": 16, "width": 16, "height": 16, "right": 166, "bottom": 32},
                "child_count": 1,
                "has_drawable": True,
            }
        ],
        "theme_surfaces": [
            {"selector": "body", "background_color": page_bg, "color": ink},
            {"selector": "header", "background_color": bg, "color": ink},
        ],
        "accessibility": {
            "duplicate_ids": [],
            "headings": [{"selector": "h2#vtitle", "level": 2, "text": "Versions"}] if with_modal else [],
            "dangling_refs": [],
            "focus_probe": {
                "tested": True,
                "selector": "textarea#in",
                "outline_style": "solid",
                "outline_width_px": 2.0,
                "visual_change": True,
            },
            "error_regions_missing_live": [],
            "open_dialogs": open_dialogs,
        },
        "state_coherence": {
            "tabs": [
                {
                    "selector": "button#tab-chat",
                    "aria_selected": True,
                    "aria_controls": "chat",
                    "pane_exists": True,
                    "pane_inert": False,
                    "pane_visible": True,
                },
                {
                    "selector": "button#tab-whole",
                    "aria_selected": False,
                    "aria_controls": "whole",
                    "pane_exists": True,
                    "pane_inert": True,
                    "pane_visible": False,
                },
            ],
            "ref_state": {"btn_on": False, "dialog_open": False, "rinfo_hidden": True, "rname_text": ""},
            "take_keys_state": take_keys_state,
            "ghost_backdrops": [],
            "song_sync": {
                "select_value": "house_demo",
                "select_text": "house_demo",
                "title_badge_text": "",
                "title_badge_selector": "",
            },
        },
        "forms": {
            "inputs": [
                {
                    "selector": "textarea#in",
                    "tag": "textarea",
                    "placeholder": "What should change?",
                    "has_label": True,
                    "value_len": 0,
                    "required": False,
                    "valid": True,
                    "aria_invalid": False,
                    "occluded_by": "",
                }
            ],
            "forms": [],
        },
        "affordance": {
            "fake_clickables": [],
            "links": [{"selector": "a#home", "raw_href": "/", "href": "http://127.0.0.1:8787/", "text": ""}],
        },
        "daw_audio": {
            "header_bpm_text": "128 bpm",
            "clip_dialog_text": "Kick Loop Bars 1 to 4" if with_clip_dialog else "",
            "active_takes": active_takes,
            "player": {"playing": False, "wanted": False, "pos": 0.0},
            "playhead": None,
        },
        "runtime": {
            "js_errors": [],
            "promise_rejections": [],
            "console_errors": [],
            "failed_fetches": [],
            "silent_invalid_submits": [],
            "wiped_inputs_on_error": [],
            "escape_blocked_dialogs": [],
        },
    }


def _make_solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    return filmstrip.encode_png_rgb(width, height, bytes(rgb) * (width * height))


class TestTaxonomyCatalogAndMetadata(unittest.TestCase):
    """Verify the 10-domain taxonomy structure and 150-scenario catalog invariants."""

    def test_ten_domains_and_40_plus_categories(self) -> None:
        self.assertEqual(len(taxonomy_oracles.TAXONOMY_DOMAINS), 10)
        self.assertEqual(len(taxonomy_oracles.DOMAIN_ORDER), 10)
        self.assertGreaterEqual(len(taxonomy_oracles.TAXONOMY_CATEGORIES), 45)
        for dom, meta in taxonomy_oracles.TAXONOMY_DOMAINS.items():
            self.assertTrue(meta["title"])
            self.assertTrue(meta["standards"])
            cats = [c for c, cm in taxonomy_oracles.TAXONOMY_CATEGORIES.items() if cm["domain"] == dom]
            self.assertGreaterEqual(len(cats), 4, f"Domain {dom} should have at least 4 categories")
        for cat, meta in taxonomy_oracles.TAXONOMY_CATEGORIES.items():
            self.assertIn(meta["domain"], taxonomy_oracles.TAXONOMY_DOMAINS, f"Invalid domain for {cat}")
            self.assertIn(meta["default_severity"], ("critical", "high", "medium", "low"))

    def test_150_scenarios_exact_counts_and_balance(self) -> None:
        all_sc = taxonomy_scenarios.TAXONOMY_SCENARIOS
        self.assertEqual(len(all_sc), 150)

        ids = [s.id for s in all_sc]
        self.assertEqual(len(set(ids)), 150, "All 150 scenario IDs must be unique")

        bugs = [s for s in all_sc if s.label == "bug"]
        cleans = [s for s in all_sc if s.label == "clean"]
        self.assertEqual(len(bugs), 120)
        self.assertEqual(len(cleans), 30)

        # Exactly 12 bugs in EACH of the 10 domains
        by_domain = Counter(s.domain for s in bugs)
        self.assertEqual(set(by_domain.keys()), set(taxonomy_oracles.DOMAIN_ORDER))
        for dom in taxonomy_oracles.DOMAIN_ORDER:
            self.assertEqual(by_domain[dom], 12, f"Domain {dom} expected 12 bugs, got {by_domain[dom]}")

        # Broad category variety (>= 40 distinct categories exercised)
        bug_categories = {s.category for s in bugs}
        self.assertGreaterEqual(len(bug_categories), 40)

        # All 12 UI states covered in clean controls
        clean_states = {s.state for s in cleans}
        self.assertEqual(clean_states, set(taxonomy_scenarios.TAXONOMY_STATES))

        for s in all_sc:
            self.assertIn(s.state, taxonomy_scenarios.TAXONOMY_STATES)
            self.assertIn(s.severity, taxonomy_scenarios.VALID_SEVERITIES)
            if s.label == "bug":
                self.assertTrue(s.inject_js, f"Bug scenario {s.id} must have inject_js")
                self.assertEqual(s.domain, taxonomy_oracles.CATEGORY_TO_DOMAIN[s.category])
            else:
                self.assertEqual(s.domain, "clean")
                self.assertEqual(s.category, "clean")
                self.assertEqual(s.severity, "none")

    def test_zero_ground_truth_leak_words_in_injected_js(self) -> None:
        for s in taxonomy_scenarios.TAXONOMY_SCENARIOS:
            if not s.inject_js:
                continue
            low = s.inject_js.lower()
            for word in LEAK_WORDS:
                self.assertNotIn(
                    word,
                    low,
                    f"Scenario {s.id} inject_js contains forbidden leak word {word!r}",
                )

    def test_multi_model_and_take_setup_safety(self) -> None:
        self.assertIn(
            '!document.querySelector("#list .take .keys:not([hidden]) .key")', taxonomy_scenarios._SYNTH_TAKE_CARD_JS
        )
        for s in taxonomy_scenarios.TAXONOMY_SCENARIOS:
            self.assertNotEqual(s.probe_action, "#send", f"Scenario {s.id} must not probe hidden #send")


class TestAllTenOracleDomains(unittest.TestCase):
    """Test 0 false positives on clean states and positive detection across all 10 domains."""

    def test_clean_states_produce_zero_false_positives(self) -> None:
        cases = [
            _make_clean_snapshot(width=430, height=932, dark=False),
            _make_clean_snapshot(width=430, height=932, dark=True),
            _make_clean_snapshot(width=1280, height=800, dark=False),
            _make_clean_snapshot(width=430, height=932, with_modal=True),
            _make_clean_snapshot(width=430, height=932, with_take=True),
            _make_clean_snapshot(width=430, height=932, with_clip_dialog=True),
        ]
        for idx, snap in enumerate(cases):
            res = taxonomy_oracles.evaluate_taxonomy(snap)
            self.assertTrue(res.passed, f"Clean case #{idx} had false positives: {res.findings}")
            self.assertFalse(res.defect_detected)
            self.assertEqual(res.score, 100.0)
            self.assertEqual(len(res.findings), 0)

    def test_domain_01_layout_geometry(self) -> None:
        # Overflow
        s = _make_clean_snapshot()
        s["viewport"]["scrollWidth"] = 510
        r = taxonomy_oracles.evaluate_taxonomy(s)
        self.assertIn("horizontal_overflow", r.counts_by_category)
        self.assertGreater(r.counts_by_domain["layout_geometry"], 0)

        # Sibling overlap + occlusion + sticky + collapsed
        s2 = _make_clean_snapshot()
        s2["interactive"][1]["rect"] = {"x": 20, "y": 4, "width": 78, "height": 44, "right": 98, "bottom": 48}
        s2["interactive"][0]["occluded_by"] = "div.banner"
        s2["sticky_header_overlaps"] = [
            {"bar": "header", "target": "button#tab-chat", "overlap_w": 80, "overlap_h": 24}
        ]
        s2["collapsed_containers"] = [{"selector": "div.wave", "rect": {"width": 320, "height": 0}, "child_count": 2}]
        r2 = taxonomy_oracles.evaluate_taxonomy(s2)
        for cat in ("sibling_overlap", "zindex_occlusion", "sticky_header_overlap", "collapsed_container"):
            self.assertIn(cat, r2.counts_by_category)

    def test_domain_02_typography_content(self) -> None:
        s = _make_clean_snapshot()
        s["text_elements"][0]["truncated"] = True
        s["text_elements"][0]["scroll_width"] = 140.0
        s["text_elements"][0]["text"] = "Saved: [object Object]"
        s["text_elements"][0]["font_size_px"] = 7.5
        s["text_elements"][0]["line_height_px"] = 5.0
        s["selects"][0]["measured_text_width"] = 240.0
        s["empty_controls"] = [{"selector": "button.use", "tag": "button", "rect": {"width": 48, "height": 48}}]
        r = taxonomy_oracles.evaluate_taxonomy(s)
        for cat in (
            "text_truncation",
            "select_label_truncation",
            "raw_template_leak",
            "micro_font",
            "collapsed_line_height",
            "empty_visible_control",
        ):
            self.assertIn(cat, r.counts_by_category)

    def test_domain_03_visual_media(self) -> None:
        s = _make_clean_snapshot(dark=True, with_take=True)
        s["canvases"][0]["non_empty_samples"] = 0
        s["images"] = [
            {"selector": "img.cover", "src": "broken.png", "complete": True, "natural_width": 0, "natural_height": 0}
        ]
        s["svgs"] = [
            {"selector": "svg#home-ic", "rect": {"width": 22, "height": 22}, "child_count": 0, "has_drawable": False}
        ]
        s["text_elements"][0]["color"] = "rgba(35, 35, 35, 1)"
        s["theme_surfaces"][1]["background_color"] = "rgba(255, 255, 255, 1)"
        s["interactive"][1]["border_color"] = "rgba(30, 30, 30, 1)"
        r = taxonomy_oracles.evaluate_taxonomy(s)
        for cat in (
            "blank_canvas",
            "broken_image",
            "broken_svg",
            "near_zero_contrast",
            "theme_leak",
            "low_nontext_contrast",
        ):
            self.assertIn(cat, r.counts_by_category)

    def test_domain_04_accessibility_wcag(self) -> None:
        s = _make_clean_snapshot(with_modal=True)
        s["html_lang"] = ""
        s["interactive"][0]["has_accessible_name"] = False
        s["interactive"][1]["rect"] = {"x": 280, "y": 4, "width": 22, "height": 22, "right": 302, "bottom": 26}
        s["accessibility"]["duplicate_ids"] = [{"id": "shelf", "count": 2}]
        s["accessibility"]["headings"] = [
            {"selector": "h1", "level": 1, "text": "Title"},
            {"selector": "h4", "level": 4, "text": "Skipped"},
        ]
        s["accessibility"]["dangling_refs"] = [
            {"selector": "button#tab-chat", "attr": "aria-controls", "missing_id": "nope"}
        ]
        s["accessibility"]["focus_probe"]["visual_change"] = False
        s["accessibility"]["error_regions_missing_live"] = [{"selector": "div.reply.bad", "text": "Failed"}]
        s["accessibility"]["open_dialogs"][0]["escape_blocked"] = True
        r = taxonomy_oracles.evaluate_taxonomy(s)
        for cat in (
            "missing_html_lang",
            "missing_accessible_name",
            "tiny_tap_target",
            "duplicate_dom_id",
            "skipped_heading_level",
            "dangling_aria_ref",
            "invisible_focus_indicator",
            "missing_live_region",
            "dialog_missing_escape_close",
        ):
            self.assertIn(cat, r.counts_by_category)

    def test_domain_05_state_coherence(self) -> None:
        s = _make_clean_snapshot(with_take=True)
        s["state_coherence"]["tabs"][1]["aria_selected"] = True
        s["state_coherence"]["ref_state"]["btn_on"] = True
        s["state_coherence"]["take_keys_state"][0]["pressed_count"] = 2
        s["state_coherence"]["ghost_backdrops"] = [{"selector": "div.scrim", "background_color": "rgba(0,0,0,0.5)"}]
        s["interactive"][2]["opacity"] = 1.0
        s["interactive"][2]["cursor"] = "pointer"
        s["state_coherence"]["song_sync"]["title_badge_text"] = "Wrong Song"
        r = taxonomy_oracles.evaluate_taxonomy(s)
        for cat in (
            "tab_aria_desync",
            "ref_badge_desync",
            "multiple_active_ab_keys",
            "orphaned_modal_backdrop",
            "disabled_looks_enabled",
            "song_header_mismatch",
        ):
            self.assertIn(cat, r.counts_by_category)

    def test_domain_06_forms_validation(self) -> None:
        s = _make_clean_snapshot()
        s["forms"]["inputs"][0]["has_label"] = False
        s["forms"]["inputs"][0]["occluded_by"] = "div.dock"
        s["forms"]["forms"] = [
            {
                "selector": "form#nform",
                "all_required_filled": True,
                "all_valid": True,
                "submit_selector": "button.sprimary",
                "submit_disabled": True,
                "busy_nearby": False,
            }
        ]
        rt = {
            "silent_invalid_submits": [{"selector": "form#nform", "invalid_fields": ["input#nname"]}],
            "wiped_inputs_on_error": [{"selector": "input#nname", "previous_len": 12}],
        }
        r = taxonomy_oracles.evaluate_taxonomy(s, runtime_data=rt)
        for cat in (
            "placeholder_only_input",
            "input_occluded",
            "submit_stuck_disabled",
            "silent_invalid_submit",
            "input_wiped_on_error",
        ):
            self.assertIn(cat, r.counts_by_category)

    def test_domain_07_interaction_affordance(self) -> None:
        s = _make_clean_snapshot(with_modal=True)
        s["affordance"]["fake_clickables"] = [{"selector": "div.tip", "text": "Info"}]
        s["affordance"]["links"] = [{"selector": "a#home", "raw_href": "#"}]
        s["accessibility"]["open_dialogs"][0]["has_close_button"] = False
        hf = {
            "causality": {
                "probe_selector": "#shelf",
                "target_exists": True,
                "target_enabled": True,
                "dom_mutations": 0,
                "fetch_count": 0,
                "active_tab_changed": False,
                "modal_changed": False,
                "player_changed": False,
                "target_state_changed": False,
            }
        }
        r = taxonomy_oracles.evaluate_taxonomy(
            s,
            hf_data=hf,
            probe_action="#shelf",
            pixel_diffs=[{"frame_index": 0, "changed_pixels_pct": 0.0}, {"frame_index": 1, "changed_pixels_pct": 0.0}],
        )
        for cat in ("dead_click", "fake_clickable", "broken_link", "modal_missing_close"):
            self.assertIn(cat, r.counts_by_category)

    def test_domain_08_temporal_motion(self) -> None:
        s = _make_clean_snapshot()
        hf = {
            "frame_pacing": {
                "frame_count": 30,
                "p95_frame_ms": 58.0,
                "max_freeze_ms": 230.0,
                "dropped_frames_over_25ms": 12,
                "stall_bursts_over_100ms": 2,
            },
            "anchors": {"user_scrolled": False, "cls": 0.28, "max_anchor_jump_px": 72.0, "worst_anchor": "tabs"},
            "busy_liveness": {
                "stagnant_busy_ms": 620.0,
                "busy_still_active": True,
                "busy_selectors": ["div.thinks"],
                "busy_progress_events": 0,
            },
            "playhead": {
                "selector": "div.head",
                "exists": True,
                "visible": True,
                "hidden": False,
                "sample_count": 15,
                "displacement_px": 0.0,
                "monotonic": False,
                "out_of_bounds": False,
                "head_count": 2,
                "duplicate_playheads": True,
                "ui_playing": True,
                "player_playing": True,
            },
        }
        r = taxonomy_oracles.evaluate_taxonomy(s, hf_data=hf, state="playing")
        for cat in (
            "main_thread_stall",
            "dropped_frame_burst",
            "layout_shift_cls",
            "stagnant_spinner",
            "broken_playhead_motion",
        ):
            self.assertIn(cat, r.counts_by_category)

    def test_domain_09_runtime_resilience(self) -> None:
        s = _make_clean_snapshot()
        s["dom_node_count"] = 1850
        rt = {
            "js_errors": [{"message": "TypeError: boom"}],
            "promise_rejections": [{"message": "Unhandled sync error"}],
            "failed_fetches": [
                {"url": "/daw/chat/missing", "status": 500, "status_changed": False, "status_visible_now": False}
            ],
            "console_errors": [{"message": "e1"}, {"message": "e2"}, {"message": "e3"}],
        }
        r = taxonomy_oracles.evaluate_taxonomy(s, runtime_data=rt)
        for cat in (
            "uncaught_js_exception",
            "unhandled_promise_rejection",
            "swallowed_http_error",
            "dom_node_bloat",
            "excessive_console_errors",
        ):
            self.assertIn(cat, r.counts_by_category)

    def test_domain_10_daw_audio_ui(self) -> None:
        s = _make_clean_snapshot(with_take=True, with_clip_dialog=True)
        s["daw_audio"]["active_takes"][0]["has_canvas"] = False
        s["daw_audio"]["clip_dialog_text"] = "Kick Loop Bars -2 to 4"
        s["daw_audio"]["header_bpm_text"] = "NaN bpm"
        hf = {
            "playhead": {
                "selector": "div.head",
                "exists": True,
                "visible": True,
                "hidden": False,
                "sample_count": 12,
                "displacement_px": 45.0,
                "player_playing": False,
                "ui_playing": False,
            }
        }
        r = taxonomy_oracles.evaluate_taxonomy(s, hf_data=hf, state="multi_take")
        for cat in ("playhead_player_desync", "missing_take_waveform", "invalid_clip_bars", "invalid_header_bpm"):
            self.assertIn(cat, r.counts_by_category)


class TestBugHoundsBenchmarkAndHunt(unittest.TestCase):
    """Test bug_hounds.py metrics, ensemble voting, budget guard, redaction, and mock CDP hunt."""

    def test_confusion_matrix_per_domain_and_ensemble(self) -> None:
        gts = {
            "b1": {"id": "b1", "label": "bug", "domain": "layout_geometry", "category": "horizontal_overflow"},
            "b2": {"id": "b2", "label": "bug", "domain": "daw_audio_ui", "category": "invalid_header_bpm"},
            "c1": {"id": "c1", "label": "clean", "domain": "clean", "category": "clean"},
        }
        m1 = [
            bug_hounds.HoundPrediction(
                "b1", "m1", "bug", "layout_geometry", "horizontal_overflow", "high", "overflow", cost_usd=0.002
            ),
            bug_hounds.HoundPrediction("b2", "m1", "clean", "clean", "clean", "none", "missed", cost_usd=0.002),
            bug_hounds.HoundPrediction("c1", "m1", "clean", "clean", "clean", "none", "ok", cost_usd=0.002),
        ]
        m2 = [
            bug_hounds.HoundPrediction(
                "b1", "m2", "bug", "layout_geometry", "horizontal_overflow", "high", "overflow", cost_usd=0.003
            ),
            bug_hounds.HoundPrediction(
                "b2", "m2", "bug", "daw_audio_ui", "invalid_header_bpm", "high", "NaN bpm", cost_usd=0.003
            ),
            bug_hounds.HoundPrediction(
                "c1", "m2", "bug", "visual_media", "low_text_contrast", "medium", "fp", cost_usd=0.003
            ),
        ]
        m3 = [
            bug_hounds.HoundPrediction("b1", "m3", "bug", "layout_geometry", "horizontal_overflow", "high", "overflow"),
            bug_hounds.HoundPrediction("b2", "m3", "bug", "daw_audio_ui", "invalid_header_bpm", "high", "NaN bpm"),
            bug_hounds.HoundPrediction("c1", "m3", "clean", "clean", "clean", "none", "ok"),
        ]
        metrics_m1 = bug_hounds.compute_taxonomy_metrics(m1, gts)
        self.assertEqual(metrics_m1["tp"], 1)
        self.assertEqual(metrics_m1["fn"], 1)
        self.assertEqual(metrics_m1["tn"], 1)
        self.assertEqual(metrics_m1["fp"], 0)
        self.assertEqual(metrics_m1["per_domain"]["layout_geometry"]["recall"], 1.0)
        self.assertEqual(metrics_m1["per_domain"]["daw_audio_ui"]["recall"], 0.0)
        self.assertEqual(len(metrics_m1["per_domain"]), 10)

        ens = bug_hounds.ensemble_vote_predictions({"m1": m1, "m2": m2, "m3": m3})
        metrics_ens = bug_hounds.compute_taxonomy_metrics(ens, gts)
        self.assertEqual(metrics_ens["precision"], 1.0)
        self.assertEqual(metrics_ens["recall"], 1.0)
        self.assertEqual(metrics_ens["f1"], 1.0)
        self.assertEqual(metrics_ens["false_positive_rate"], 0.0)

    def test_secret_redaction_and_budget_guard_and_zero_leak_prompt(self) -> None:
        secret = "sk-or-v1-SUPER-SECRET-TEST-KEY-98765"
        sanitized = bug_hounds.sanitize_secret(f"Bearer {secret} failed", secret)
        self.assertNotIn(secret, sanitized)
        self.assertIn("[REDACTED]", sanitized)

        guard = bug_hounds.BudgetGuard(max_dollars=0.05)
        self.assertTrue(guard.can_spend())
        guard.record(0.03)
        self.assertTrue(guard.can_spend())
        guard.record(0.03)
        self.assertFalse(guard.can_spend())
        self.assertTrue(guard.exhausted)

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "sc_test"
            pdir.mkdir()
            (pdir / "before.png").write_bytes(_make_solid_png(8, 8, (240, 240, 240)))
            (pdir / "after.png").write_bytes(_make_solid_png(8, 8, (240, 240, 240)))
            (pdir / "taxonomy_audit.json").write_text(
                json.dumps({"state": "idle", "snapshot": _make_clean_snapshot(), "taxonomy_audit": {"findings": []}}),
                encoding="utf-8",
            )
            (pdir / "metrics.json").write_text(json.dumps({"state": "idle", "perf": {}}), encoding="utf-8")
            (pdir / "ground_truth.json").write_text(
                json.dumps({"id": "sc_test", "label": "bug", "expected_description": "CANARY_SECRET_GROUND_TRUTH_999"}),
                encoding="utf-8",
            )
            msgs = bug_hounds.build_benchmark_messages(pdir, include_oracle_findings=True)
            serialized = json.dumps(msgs)
            self.assertNotIn("CANARY_SECRET_GROUND_TRUTH_999", serialized)

            # Budget enforcement during run_benchmark_mode
            calls = {"count": 0}

            def fake_caller(**_kw: Any) -> dict[str, Any]:
                calls["count"] += 1
                return {
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.02},
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "verdict": "clean",
                                        "domain": "clean",
                                        "category": "clean",
                                        "severity": "none",
                                        "description": "Looks clean",
                                    }
                                )
                            }
                        }
                    ],
                }

            out_dir = Path(tmp) / "out"
            rep = bug_hounds.run_benchmark_mode(
                packets_dir=Path(tmp),
                out_dir=out_dir,
                models=["google/gemini-3-flash-preview", "anthropic/claude-haiku-4.5"],
                api_key=secret,
                max_dollars=0.015,
                concurrency=1,
                caller=fake_caller,
            )
            self.assertEqual(calls["count"], 1, "Budget guard must stop after first call crosses $0.015")
            self.assertTrue(rep["budget_exhausted"])
            self.assertTrue((out_dir / "benchmark_report.json").is_file())
            self.assertTrue((out_dir / "benchmark_report.md").is_file())
            self.assertNotIn(secret, (out_dir / "benchmark_report.json").read_text(encoding="utf-8"))

    def test_mock_cdp_hunt_all_7_packs_and_capture_single(self) -> None:
        png_bytes = _make_solid_png(16, 16, (241, 238, 230))
        buggy_snap = _make_clean_snapshot()
        buggy_snap["daw_audio"]["header_bpm_text"] = "NaN bpm"
        clean_snap = _make_clean_snapshot()

        class FakeCDP:
            def __init__(self) -> None:
                self.navigated: list[str] = []
                self.keys: list[str] = []
                self.exceptions: list[dict[str, Any]] = []
                self.console_errors: list[dict[str, Any]] = []
                self._probe_calls = 0

            def send(self, _method: str, _params: dict[str, Any] | None = None) -> dict[str, Any]:
                return {}

            def navigate(self, url: str) -> None:
                self.navigated.append(url)

            def dispatch_key(self, key: str) -> None:
                self.keys.append(key)

            def screenshot_png(self) -> bytes:
                return png_bytes

            def get_metrics(self) -> dict[str, float]:
                return {"Nodes": 180.0, "JSHeapUsedSize": 1024.0}

            def evaluate(self, expr: str, await_promise: bool = True) -> Any:
                if "TAXONOMY_PROBE" in expr or "theme_surfaces" in expr:
                    self._probe_calls += 1
                    return buggy_snap if self._probe_calls == 1 else clean_snap
                if "__zpktTaxRuntime" in expr and "snapshot" in expr:
                    return clean_snap["runtime"]
                if "__zpktUxPerf" in expr and "snapshot" in expr:
                    return {
                        "longtasks": [],
                        "layout_shifts": [],
                        "cls": 0.0,
                        "click_to_paint_ms": 12.0,
                        "raf_jank_frames": 0,
                    }
                if "__zpktHfRecorder" in expr and "stop" in expr:
                    return {
                        "elapsed_ms": 500.0,
                        "frame_pacing": {
                            "frame_count": 30,
                            "p95_frame_ms": 16.7,
                            "max_freeze_ms": 20.0,
                            "dropped_frames_over_25ms": 0,
                            "stall_bursts_over_100ms": 0,
                        },
                        "causality": {
                            "probe_selector": "#shelf",
                            "target_exists": True,
                            "target_enabled": True,
                            "dom_mutations": 2,
                            "fetch_count": 1,
                            "active_tab_changed": False,
                            "modal_changed": True,
                            "player_changed": False,
                            "target_state_changed": True,
                        },
                        "playhead": {
                            "exists": False,
                            "visible": False,
                            "hidden": True,
                            "sample_count": 5,
                            "displacement_px": 0.0,
                            "monotonic": True,
                            "out_of_bounds": False,
                            "head_count": 0,
                            "duplicate_playheads": False,
                            "ui_playing": False,
                            "player_playing": False,
                        },
                        "anchors": {
                            "user_scrolled": False,
                            "cls": 0.0,
                            "max_anchor_jump_px": 0.0,
                            "worst_anchor": None,
                        },
                        "busy_liveness": {
                            "stagnant_busy_ms": 0.0,
                            "busy_still_active": False,
                            "busy_selectors": [],
                            "busy_progress_events": 0,
                        },
                    }
                if "?.open" in expr:
                    return False
                if "measureClickToPaint" in expr:
                    return 12.5
                return True

        def fake_triage_caller(**_kw: Any) -> dict[str, Any]:
            return {
                "usage": {"prompt_tokens": 50, "completion_tokens": 20, "cost": 0.001},
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "confirmed_bug",
                                    "domain": "daw_audio_ui",
                                    "category": "invalid_header_bpm",
                                    "severity": "high",
                                    "confidence": 0.95,
                                    "rationale": "Header BPM displays NaN bpm",
                                }
                            )
                        }
                    }
                ],
            }

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cdp = FakeCDP()
            report = bug_hounds.run_hunt_mode(
                base_url="http://127.0.0.1:8787/daw/chat",
                out_dir=tmp_path / "hunt_out",
                cdp=cdp,
                packs=bug_hounds.HUNT_PACK_NAMES,
                models=["google/gemini-3-flash-preview"],
                api_key="test-key",
                max_dollars=1.0,
                settle_s=0.0,
                caller=fake_triage_caller,
            )
            self.assertEqual(len(report["packs"]), 7)
            self.assertGreaterEqual(report["step_count"], 25)
            self.assertIn("http://127.0.0.1:8787/daw/", cdp.navigated)
            self.assertIn("Escape", cdp.keys)
            self.assertEqual(report["unique_finding_count"], 1)
            self.assertEqual(report["deduplicated_findings"][0]["category"], "invalid_header_bpm")
            self.assertEqual(report["deduplicated_findings"][0]["triage_verdict"], "confirmed_bug")
            self.assertTrue((tmp_path / "hunt_out" / "hound_report.json").is_file())
            self.assertTrue((tmp_path / "hunt_out" / "hound_report.md").is_file())

            # Also test capture_taxonomy_single packet layout & zero GT leakage
            sc = taxonomy_scenarios.TAXONOMY_SCENARIOS[0]
            rec = taxonomy_scenarios.capture_taxonomy_single(
                cdp,
                sc,
                tmp_path / "packets",
                settle_ms=5,
                high_freq=True,
                filmstrip_offsets_ms=(0, 1, 2, 3, 4, 5),
            )
            pdir = Path(rec["packet_dir"])
            for fname in (
                "before.png",
                "after.png",
                "filmstrip.png",
                "hf_telemetry.json",
                "metrics.json",
                "taxonomy_audit.json",
                "ground_truth.json",
            ):
                self.assertTrue((pdir / fname).is_file(), f"Missing packet file {fname}")
            audit_json = json.loads((pdir / "taxonomy_audit.json").read_text(encoding="utf-8"))
            self.assertNotIn("expected_description", audit_json)
            self.assertNotIn("ground_truth", audit_json)


if __name__ == "__main__":
    unittest.main()
