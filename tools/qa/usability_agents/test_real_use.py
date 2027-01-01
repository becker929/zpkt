"""Pure-stdlib unittest suite for the weaker-model real-use intuitiveness harness.

Zero pytest, zero network calls, zero live browser required.
Run with:
    python3 -m unittest discover -s tools/qa/usability_agents -p 'test_*.py' -v
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from a11y_driver import (  # noqa: E402
    A11yDriver,
    Action,
    parse_agent_action,
)
from run_real_use import (  # noqa: E402
    BudgetTracker,
    ModelReply,
    StepRecord,
    build_friction_report,
    classify_step_friction,
    compute_friction_score,
    has_hesitation_language,
    load_api_key,
    redact_secret,
    render_friction_markdown,
    run_task_episode,
    write_friction_report,
)
from tasks import (  # noqa: E402
    TASK_SUITE,
    TASKS_BY_ID,
    VerifyContext,
    select_tasks,
)


class FakeCDP:
    """Minimal mock CDPClient for deterministic A11yDriver unit tests."""

    def __init__(self, payloads: list[dict[str, Any]]) -> None:
        self.payloads = list(payloads)
        self.idx = 0
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.evals: list[str] = []
        self.next_eval_result: Any = None
        self.png_bytes = b"\x89PNG\r\n\x1a\nFAKEPNG"

    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
        self.sent.append((method, dict(params or {})))
        return {}

    def navigate(self, url: str) -> None:
        self.sent.append(("Page.navigate", {"url": url}))

    def evaluate(self, expression: str, await_promise: bool = True, timeout: float = 15.0) -> Any:
        self.evals.append(expression)
        if "data-a11y-idx" in expression and "elements" in expression and "visible_text" in expression:
            payload = self.payloads[min(self.idx, len(self.payloads) - 1)]
            if self.idx < len(self.payloads) - 1:
                self.idx += 1
            return payload
        if self.next_eval_result is not None:
            res = self.next_eval_result
            self.next_eval_result = None
            return res
        return {"ok": True, "value": "ok", "moved": True}

    def screenshot_png(self) -> bytes:
        return self.png_bytes


def _sample_obs_payload(
    *,
    dialog: str | None = None,
    tab: str | None = "Chat",
    busy: bool = False,
    extra_text: list[str] | None = None,
    elements: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    default_elements = [
        {
            "index": 1,
            "role": "combobox",
            "label": "Song",
            "value": "qa_song",
            "options": [
                {"value": "qa_song", "label": "qa_song"},
                {"value": "qa_song_b", "label": "qa_song_b"},
            ],
            "bbox": {"x": 50, "y": 10, "w": 110, "h": 34},
            "disabled": False,
            "pressed": None,
            "expanded": None,
            "in_dialog": dialog,
        },
        {
            "index": 2,
            "role": "button",
            "label": "+ New",
            "value": None,
            "options": None,
            "bbox": {"x": 240, "y": 10, "w": 56, "h": 34},
            "disabled": False,
            "pressed": None,
            "expanded": None,
            "in_dialog": dialog,
        },
        {
            "index": 3,
            "role": "tab",
            "label": "Song",
            "value": None,
            "options": None,
            "bbox": {"x": 220, "y": 54, "w": 80, "h": 32},
            "disabled": False,
            "pressed": tab == "Song",
            "expanded": None,
            "in_dialog": dialog,
        },
        {
            "index": 4,
            "role": "textbox",
            "label": "What should change?",
            "value": "",
            "options": None,
            "bbox": {"x": 16, "y": 840, "w": 330, "h": 52},
            "disabled": False,
            "pressed": None,
            "expanded": None,
            "in_dialog": dialog,
        },
        {
            "index": 5,
            "role": "button",
            "label": "Send",
            "value": None,
            "options": None,
            "bbox": {"x": 360, "y": 840, "w": 48, "h": 52},
            "disabled": True,
            "pressed": None,
            "expanded": None,
            "in_dialog": dialog,
        },
    ]
    return {
        "title": "Chat",
        "viewport": {"width": 430, "height": 932},
        "active_dialog": dialog,
        "active_tab": tab,
        "busy": busy,
        "visible_text": ["128 bpm", "The song now", *(extra_text or [])],
        "elements": elements if elements is not None else default_elements,
    }


class TestActionParser(unittest.TestCase):
    def test_parses_all_json_actions(self) -> None:
        cases = [
            ('{"thought": "Open new song", "action": "click", "index": 2}', "click", {"index": 2}),
            (
                '{"thought": "Name it", "action": "type", "index": 4, "text": "Midnight"}',
                "type",
                {"index": 4, "text": "Midnight"},
            ),
            (
                '{"thought": "Pick template", "action": "select", "index": 1, "value": "Electronic"}',
                "select",
                {"index": 1, "value": "Electronic"},
            ),
            ('{"thought": "Submit", "action": "press_key", "key": "Enter"}', "press_key", {"key": "Enter"}),
            ('{"thought": "Scroll down", "action": "scroll", "dy": 320}', "scroll", {"dy": 320}),
            ('{"thought": "Wait for render", "action": "wait", "ms": 2500}', "wait", {"ms": 2500}),
            ('{"thought": "Finished", "action": "done", "summary": "Song created"}', "done", {"text": "Song created"}),
            (
                '{"thought": "Stuck", "action": "give_up", "reason": "No save button found"}',
                "give_up",
                {"text": "No save button found"},
            ),
        ]
        for raw, expected_kind, attrs in cases:
            act = parse_agent_action(raw)
            self.assertEqual(act.kind, expected_kind)
            self.assertEqual(act.parse_error, "")
            for k, v in attrs.items():
                self.assertEqual(getattr(act, k), v)

    def test_parses_fenced_and_prose_wrapped_json(self) -> None:
        raw = 'Sure, let me tap that button.\n```json\n{"thought": "Tap + New", "action": "click", "index": "[2]"}\n```\nHope that helps!'
        act = parse_agent_action(raw)
        self.assertEqual(act.kind, "click")
        self.assertEqual(act.index, 2)
        self.assertEqual(act.thought, "Tap + New")

    def test_parses_function_call_fallback_syntax(self) -> None:
        self.assertEqual(parse_agent_action("I will click(3)").index, 3)
        act_type = parse_agent_action('type(4, "Make the bass 3 dB quieter")')
        self.assertEqual(act_type.kind, "type")
        self.assertEqual(act_type.index, 4)
        self.assertEqual(act_type.text, "Make the bass 3 dB quieter")

        act_sel = parse_agent_action('select(1, "qa_song_b")')
        self.assertEqual(act_sel.kind, "select")
        self.assertEqual(act_sel.value, "qa_song_b")

        act_key = parse_agent_action('press_key("ArrowRight")')
        self.assertEqual(act_key.kind, "press_key")
        self.assertEqual(act_key.key, "ArrowRight")

        act_give = parse_agent_action('give_up("Cannot find reference menu")')
        self.assertEqual(act_give.kind, "give_up")
        self.assertIn("reference", act_give.text.lower())

    def test_invalid_inputs_return_parse_error(self) -> None:
        for bad in ("", "   ", "I don't know what to do", '{"action": "teleport", "index": 1}', '{"action": "click"}'):
            act = parse_agent_action(bad)
            self.assertEqual(act.kind, "invalid")
            self.assertTrue(act.parse_error)


class TestA11yDriver(unittest.TestCase):
    def test_observation_prompt_has_no_selectors_or_internal_ids(self) -> None:
        cdp = FakeCDP([_sample_obs_payload()])
        driver = A11yDriver(cdp, sleeper=lambda _: None)  # type: ignore[arg-type]
        obs = driver.observe(capture_screenshot=True)
        prompt = obs.to_prompt_text()

        self.assertIn("[1] combobox", prompt)
        self.assertIn('"+ New"', prompt)
        self.assertIn("disabled", prompt)
        for forbidden in ("#new-btn", "#send", "#song", "data-a11y-idx", "querySelector", ".hbtn", "ChatApi"):
            self.assertNotIn(forbidden, prompt)

    def test_click_type_select_and_misclick_detection(self) -> None:
        cdp = FakeCDP([_sample_obs_payload()])
        driver = A11yDriver(cdp, sleeper=lambda _: None)  # type: ignore[arg-type]
        driver.observe(capture_screenshot=False)

        # Valid click on [2] "+ New"
        res_ok = driver.click(2)
        self.assertTrue(res_ok.ok)
        self.assertFalse(res_ok.is_misclick)
        self.assertEqual(res_ok.target_label, "+ New")

        # Disabled button [5] "Send" -> misclick
        res_dis = driver.click(5)
        self.assertFalse(res_dis.ok)
        self.assertTrue(res_dis.is_misclick)

        # Out of range index -> misclick
        res_oob = driver.click(99)
        self.assertFalse(res_oob.ok)
        self.assertTrue(res_oob.is_misclick)

        # Typing into non-typable button [2] -> misclick
        res_bad_type = driver.type(2, "hello")
        self.assertFalse(res_bad_type.ok)
        self.assertTrue(res_bad_type.is_misclick)

        # Typing into textbox [4] -> ok
        res_type = driver.type(4, "Lower the bass by 3 dB")
        self.assertTrue(res_type.ok)
        self.assertFalse(res_type.is_misclick)

        # Select matching option on combobox [1] -> ok
        res_sel = driver.select(1, "qa_song_b")
        self.assertTrue(res_sel.ok)

        # Select unknown option on combobox [1] -> misclick
        res_bad_sel = driver.select(1, "nonexistent_song")
        self.assertFalse(res_bad_sel.ok)
        self.assertTrue(res_bad_sel.is_misclick)

    def test_press_key_scroll_wait_and_fingerprint(self) -> None:
        p1 = _sample_obs_payload(tab="Chat")
        p2 = _sample_obs_payload(tab="Song")
        cdp = FakeCDP([p1, p1, p2])
        slept: list[float] = []
        driver = A11yDriver(cdp, sleeper=slept.append)  # type: ignore[arg-type]

        obs1 = driver.observe(capture_screenshot=False)
        obs1b = driver.observe(capture_screenshot=False)
        obs2 = driver.observe(capture_screenshot=False)
        self.assertEqual(obs1.fingerprint(), obs1b.fingerprint())
        self.assertNotEqual(obs1.fingerprint(), obs2.fingerprint())

        # Key normalization
        res_key = driver.press_key("Space")
        self.assertTrue(res_key.ok)
        key_events = [p for m, p in cdp.sent if m == "Input.dispatchKeyEvent"]
        self.assertEqual(key_events[0]["key"], " ")
        self.assertEqual(key_events[0]["code"], "Space")

        # Scroll boundary reports no-op
        cdp.next_eval_result = {"before": 0, "after": 0, "moved": False}
        res_scroll = driver.scroll(300)
        self.assertTrue(res_scroll.ok)
        self.assertTrue(res_scroll.is_no_op)

        # Wait clamps excessive values
        res_wait = driver.wait(60_000)
        self.assertEqual(res_wait.action.ms, 10_000)
        self.assertIn(10.0, slept)


class TestTaskSuiteAndVerifiers(unittest.TestCase):
    def test_suite_has_8_plain_human_tasks(self) -> None:
        self.assertEqual(len(TASK_SUITE), 8)
        ids = [t.id for t in TASK_SUITE]
        self.assertEqual(len(ids), len(set(ids)))

        for task in TASK_SUITE:
            self.assertGreater(task.optimal_steps, 0)
            goal = task.render_goal({"ref_path": "/tmp/club_ref.wav", "song_a": "qa_song", "song_b": "qa_song_b"})
            # Ensure plain human phrasing: no CSS selectors, DOM IDs, or API paths
            for technical in ("#", "aria-", "querySelector", "/daw/chat", "dialog[", "button."):
                self.assertNotIn(technical, goal, f"Task {task.id} leaked technical hint: {technical}")

        self.assertEqual(len(select_tasks(["all"])), 8)
        self.assertEqual(
            [t.id for t in select_tasks(["create_song", "undo_last_change"])], ["create_song", "undo_last_change"]
        )
        with self.assertRaises(ValueError):
            select_tasks(["unknown_task_id"])

    def test_verify_create_song_pass_and_fail(self) -> None:
        task = TASKS_BY_ID["create_song"]
        ctx_pass = VerifyContext(
            api_get=lambda path: (
                (200, {"songs": ["qa_song", "Midnight"]})
                if "songs.json" in path
                else (200, {"tracks": [{"name": "Kick"}, {"name": "Hats"}, {"name": "Bass"}]})
            ),
            api_post=lambda path, body: (200, {"song": {"name": body["song"], "tempo": 126.0, "bars": 16}}),
            dom_probe=lambda: {"active_song": "Midnight"},
        )
        self.assertTrue(task.verifier(ctx_pass).passed)

        ctx_wrong_tempo = VerifyContext(
            api_get=lambda path: (200, {"songs": ["Midnight"]}) if "songs.json" in path else (200, {"tracks": []}),
            api_post=lambda path, body: (200, {"song": {"name": "Midnight", "tempo": 128.0}}),
            dom_probe=lambda: {"active_song": "Midnight"},
        )
        self.assertFalse(task.verifier(ctx_wrong_tempo).passed)

    def test_verify_quiet_bass_before_after(self) -> None:
        task = TASKS_BY_ID["quiet_bass_before_after"]
        ctx_pass = VerifyContext(
            api_get=lambda path: (200, {}),
            api_post=lambda path, body: (
                200,
                {"takes": [{"id": 2, "message": "Make the bass 3 dB quieter", "what": ["Bass -3 dB"]}]},
            ),
            dom_probe=lambda: {"active_song": "qa_song"},
            baseline={"last_take_id": 1, "takes_count": 1},
            history=[
                {"ok": True, "action": {"kind": "click"}, "target_label": "Before"},
                {"ok": True, "action": {"kind": "click"}, "target_label": "After"},
            ],
        )
        self.assertTrue(task.verifier(ctx_pass).passed)

        ctx_no_ab = VerifyContext(
            api_get=lambda path: (200, {}),
            api_post=lambda path, body: (200, {"takes": [{"id": 2, "message": "Make the bass 3 dB quieter"}]}),
            dom_probe=lambda: {"active_song": "qa_song"},
            baseline={"last_take_id": 1, "takes_count": 1},
            history=[],
        )
        self.assertFalse(task.verifier(ctx_no_ab).passed)

    def test_verify_punchier_mix_compare_keep(self) -> None:
        task = TASKS_BY_ID["punchier_mix_compare_keep"]
        ctx_pass = VerifyContext(
            api_get=lambda path: (200, {}),
            api_post=lambda path, body: (
                200,
                {"takes": [{"id": 3, "message": "Make the mix punchier", "picked": True, "used": "Option B"}]},
            ),
            dom_probe=lambda: {"active_song": "qa_song"},
            baseline={"last_take_id": 2, "takes_count": 1},
            history=[
                {"ok": True, "action": {"kind": "click"}, "target_label": "Option A", "target_role": "button"},
                {"ok": True, "action": {"kind": "click"}, "target_label": "Option B", "target_role": "button"},
                {"ok": True, "action": {"kind": "click"}, "target_label": "Keep Option B", "target_role": "button"},
            ],
        )
        self.assertTrue(task.verifier(ctx_pass).passed)

        ctx_unpicked = VerifyContext(
            api_get=lambda path: (200, {}),
            api_post=lambda path, body: (
                200,
                {"takes": [{"id": 3, "message": "Make the mix punchier", "picked": False, "used": "now"}]},
            ),
            dom_probe=lambda: {"active_song": "qa_song"},
            baseline={"last_take_id": 2, "takes_count": 1},
            history=[],
        )
        self.assertFalse(task.verifier(ctx_unpicked).passed)

    def test_verify_version_save_mute_restore(self) -> None:
        task = TASKS_BY_ID["version_save_mute_restore"]
        ctx_pass = VerifyContext(
            api_get=lambda path: (
                (200, {"versions": [{"n": 1, "name": "Clean Mix", "now": True}]})
                if "/versions" in path
                else (200, {"tracks": [{"name": "Hats", "muted": False}]})
            ),
            api_post=lambda path, body: (200, {"takes": [{"id": 4, "message": "mute the hats"}]}),
            dom_probe=lambda: {"active_song": "qa_song", "reply_messages": ["Opened Clean Mix."]},
            baseline={"last_take_id": 3, "takes_count": 1},
            history=[
                {"ok": True, "action": {"kind": "type", "text": "mute the hats"}},
                {"ok": True, "action": {"kind": "click"}, "target_label": "Open Clean Mix"},
            ],
        )
        self.assertTrue(task.verifier(ctx_pass).passed)

        ctx_still_muted = VerifyContext(
            api_get=lambda path: (
                (200, {"versions": [{"n": 1, "name": "Clean Mix", "now": False}]})
                if "/versions" in path
                else (200, {"tracks": [{"name": "Hats", "muted": True}]})
            ),
            api_post=lambda path, body: (200, {"takes": [{"id": 4, "message": "mute the hats"}]}),
            dom_probe=lambda: {"active_song": "qa_song", "reply_messages": []},
            baseline={"last_take_id": 3, "takes_count": 1},
            history=[{"ok": True, "action": {"kind": "type", "text": "mute the hats"}}],
        )
        self.assertFalse(task.verifier(ctx_still_muted).passed)

    def test_verify_song_tab_inspect_clip(self) -> None:
        task = TASKS_BY_ID["song_tab_inspect_clip"]
        ctx_pass = VerifyContext(
            api_get=lambda p: (200, {}),
            api_post=lambda p, b: (200, {}),
            dom_probe=lambda: {"active_tab": "whole", "clip_open": True, "clip_title": "Kick 1"},
        )
        self.assertTrue(task.verifier(ctx_pass).passed)

        ctx_fail = VerifyContext(
            api_get=lambda p: (200, {}),
            api_post=lambda p, b: (200, {}),
            dom_probe=lambda: {"active_tab": "whole", "clip_open": False},
        )
        self.assertFalse(task.verifier(ctx_fail).passed)

    def test_verify_attach_reference_compare(self) -> None:
        task = TASKS_BY_ID["attach_reference_compare"]
        ctx_pass = VerifyContext(
            api_get=lambda p: (200, {"attached": True, "name": "club_ref.wav"}),
            api_post=lambda p, b: (200, {"takes": [{"id": 5, "message": "How does this compare to the reference?"}]}),
            dom_probe=lambda: {"active_song": "qa_song", "said_messages": ["How does this compare to the reference?"]},
            baseline={"last_take_id": 4, "said_count": 0},
            history=[{"ok": True, "action": {"kind": "click"}, "target_label": "Compare in chat"}],
        )
        self.assertTrue(task.verifier(ctx_pass).passed)

        ctx_fail = VerifyContext(
            api_get=lambda p: (200, {"attached": False}),
            api_post=lambda p, b: (200, {"takes": []}),
            dom_probe=lambda: {"active_song": "qa_song", "said_messages": []},
            baseline={"last_take_id": 4, "said_count": 0},
            history=[],
        )
        self.assertFalse(task.verifier(ctx_fail).passed)

    def test_verify_undo_last_change(self) -> None:
        task = TASKS_BY_ID["undo_last_change"]
        ctx_pass = VerifyContext(
            api_get=lambda p: (200, {"rev": "r2"}),
            api_post=lambda p, b: (200, {"takes": [{"id": 7, "used": "before"}]}),
            dom_probe=lambda: {"active_song": "qa_song"},
            baseline={"last_take_id": 7, "last_take_used": "after", "whole_rev": "r1"},
            history=[{"ok": True, "action": {"kind": "click"}, "target_label": "Undo"}],
        )
        self.assertTrue(task.verifier(ctx_pass).passed)

        ctx_fail = VerifyContext(
            api_get=lambda p: (200, {"rev": "r1"}),
            api_post=lambda p, b: (200, {"takes": [{"id": 7, "used": "after"}]}),
            dom_probe=lambda: {"active_song": "qa_song"},
            baseline={"last_take_id": 7, "last_take_used": "after", "whole_rev": "r1"},
            history=[],
        )
        self.assertFalse(task.verifier(ctx_fail).passed)

    def test_verify_switch_two_songs_keep_place(self) -> None:
        task = TASKS_BY_ID["switch_two_songs_keep_place"]
        ctx_pass = VerifyContext(
            api_get=lambda p: (200, {}),
            api_post=lambda p, b: (200, {"takes": [{"id": 1}, {"id": 2}]}),
            dom_probe=lambda: {"active_song": "qa_song", "list_children": 3},
            baseline={"active_song": "qa_song", "takes_count": 2},
            history=[
                {"ok": True, "action": {"kind": "select", "value": "qa_song_b"}, "active_song_after": "qa_song_b"},
                {"ok": True, "action": {"kind": "select", "value": "qa_song"}, "active_song_after": "qa_song"},
            ],
            params={"song_a": "qa_song", "song_b": "qa_song_b"},
        )
        self.assertTrue(task.verifier(ctx_pass).passed)

        ctx_never_visited_b = VerifyContext(
            api_get=lambda p: (200, {}),
            api_post=lambda p, b: (200, {"takes": [{"id": 1}, {"id": 2}]}),
            dom_probe=lambda: {"active_song": "qa_song", "list_children": 3},
            baseline={"active_song": "qa_song", "takes_count": 2},
            history=[],
            params={"song_a": "qa_song", "song_b": "qa_song_b"},
        )
        self.assertFalse(task.verifier(ctx_never_visited_b).passed)


class TestFrictionScoringAndBudget(unittest.TestCase):
    def test_classify_misclick_noop_backtrack_hesitation(self) -> None:
        # 1. Misclick + no-op
        flags_mc = classify_step_friction(
            action=Action(kind="click", index=5, thought="I'm not sure why Send is disabled"),
            ok=False,
            is_misclick=True,
            is_no_op=False,
            before_fp="fpA",
            after_fp="fpA",
            before_busy=False,
            seen_fingerprints={"fpA"},
            prev_step=None,
        )
        self.assertIn("misclick", flags_mc)
        self.assertIn("hesitation", flags_mc)

        # 2. Successful click that did not change screen -> no_op
        flags_noop = classify_step_friction(
            action=Action(kind="click", index=2, thought="Click header"),
            ok=True,
            is_misclick=False,
            is_no_op=False,
            before_fp="fpA",
            after_fp="fpA",
            before_busy=False,
            seen_fingerprints={"fpA"},
            prev_step=None,
        )
        self.assertIn("no_op", flags_noop)

        # 3. Revisiting an earlier screen state -> backtrack
        flags_bt = classify_step_friction(
            action=Action(kind="click", index=1, thought="Close dialog"),
            ok=True,
            is_misclick=False,
            is_no_op=False,
            before_fp="fpB",
            after_fp="fpA",
            before_busy=False,
            seen_fingerprints={"fpA", "fpB"},
            prev_step=None,
        )
        self.assertIn("backtrack", flags_bt)

        # 4. Waiting when idle -> hesitation; waiting while busy (first time) -> NOT hesitation
        flags_wait_idle = classify_step_friction(
            action=Action(kind="wait", ms=1500, thought="Waiting"),
            ok=True,
            is_misclick=False,
            is_no_op=False,
            before_fp="fpA",
            after_fp="fpA",
            before_busy=False,
            seen_fingerprints={"fpA"},
            prev_step=None,
        )
        self.assertIn("hesitation", flags_wait_idle)

        flags_wait_busy = classify_step_friction(
            action=Action(kind="wait", ms=1500, thought="Waiting for render"),
            ok=True,
            is_misclick=False,
            is_no_op=False,
            before_fp="fpA",
            after_fp="fpA",
            before_busy=True,
            seen_fingerprints={"fpA"},
            prev_step=None,
        )
        self.assertNotIn("hesitation", flags_wait_busy)

        # 5. Consecutive identical failed action -> backtrack
        prev = StepRecord(
            step=1,
            thought="",
            action={"kind": "click", "index": 5},
            action_signature="click(5)",
            ok=False,
            outcome="disabled",
            target_label="Send",
            target_role="button",
            screen_context="Tab: Chat",
            flags=["misclick"],
            before_fp="fpA",
            after_fp="fpA",
        )
        flags_repeat = classify_step_friction(
            action=Action(kind="click", index=5, thought="Click Send again"),
            ok=False,
            is_misclick=True,
            is_no_op=False,
            before_fp="fpA",
            after_fp="fpA",
            before_busy=False,
            seen_fingerprints={"fpA"},
            prev_step=prev,
        )
        self.assertIn("backtrack", flags_repeat)

    def test_hesitation_language_and_friction_score(self) -> None:
        self.assertTrue(has_hesitation_language("I can't find where to save a version"))
        self.assertFalse(has_hesitation_language("Clicking the Versions button now"))

        self.assertEqual(
            compute_friction_score(
                passed=True,
                steps_taken=3,
                optimal_steps=3,
                misclicks=0,
                no_ops=0,
                backtracks=0,
                hesitations=0,
                parse_errors=0,
                gave_up=False,
                false_confidence=False,
            ),
            0.0,
        )
        high = compute_friction_score(
            passed=False,
            steps_taken=15,
            optimal_steps=3,
            misclicks=3,
            no_ops=2,
            backtracks=2,
            hesitations=3,
            parse_errors=1,
            gave_up=True,
            false_confidence=False,
        )
        self.assertEqual(high, 100.0)

    def test_budget_enforcement_and_cost_estimation(self) -> None:
        budget = BudgetTracker(max_dollars=0.05)
        self.assertTrue(budget.can_spend())

        # Explicit OpenRouter usage.cost
        c1 = budget.record(
            "google/gemini-2.5-flash-lite", {"cost": 0.02, "prompt_tokens": 500, "completion_tokens": 80}
        )
        self.assertAlmostEqual(c1, 0.02, places=6)
        self.assertFalse(budget.exceeded)

        # Token-based fallback when usage.cost omitted
        c2 = budget.record("openai/gpt-4o-mini", {"prompt_tokens": 100_000, "completion_tokens": 10_000})
        self.assertAlmostEqual(c2, 0.028, places=6)
        self.assertAlmostEqual(budget.spent_dollars, 0.048, places=6)

        # Unknown usage fallback pushes past $0.05 cap -> exceeded
        budget.record("qwen/qwen-2.5-7b-instruct", None)
        self.assertTrue(budget.exceeded)
        self.assertFalse(budget.can_spend())

    def test_key_loading_and_redaction_never_leaks_secret(self) -> None:
        fake_secret = "sk-or-v1-testsecret999888777666"
        with tempfile.TemporaryDirectory() as tmp:
            kf = Path(tmp) / "openrouter.txt"
            kf.write_text(f"# personal key\n{fake_secret}\n", encoding="utf-8")
            loaded = load_api_key(kf)
            self.assertEqual(loaded, fake_secret)

            redacted = redact_secret(f"Bearer {fake_secret} failed", loaded)
            self.assertNotIn(fake_secret, redacted)
            self.assertIn("[REDACTED]", redacted)

            bad_file = Path(tmp) / "empty.txt"
            bad_file.write_text("not a key at all\n", encoding="utf-8")
            with self.assertRaises(RuntimeError) as ctx:
                load_api_key(bad_file)
            self.assertNotIn("not a key", str(ctx.exception))


class FakeModelClient:
    """Scripted stand-in for OpenRouterClient obeying BudgetTracker strictly."""

    def __init__(self, replies: list[tuple[str, float]], budget: BudgetTracker) -> None:
        self._replies = list(replies)
        self._budget = budget
        self.calls = 0

    def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        allow_vision: bool = True,
    ) -> ModelReply:
        if not self._budget.can_spend():
            return ModelReply(content="", error="budget_exceeded")
        content, cost = self._replies[min(self.calls, len(self._replies) - 1)]
        self.calls += 1
        actual_cost = self._budget.record(model, explicit_cost=cost)
        return ModelReply(content=content, cost_dollars=actual_cost, latency_s=0.05, used_vision=allow_vision)


class TestEndToEndMockedEpisodeAndReport(unittest.TestCase):
    def test_mocked_episodes_and_friction_report_generation(self) -> None:
        # Episode 1: smooth pass on song_tab_inspect_clip
        obs_chat = _sample_obs_payload(tab="Chat")
        obs_song = _sample_obs_payload(
            tab="Song",
            elements=[
                {
                    "index": 1,
                    "role": "button",
                    "label": "Clip: Kick 1 (Kick)",
                    "value": None,
                    "options": None,
                    "bbox": {"x": 85, "y": 140, "w": 120, "h": 40},
                    "disabled": False,
                    "pressed": None,
                    "expanded": None,
                    "in_dialog": None,
                }
            ],
        )
        obs_clip_open = _sample_obs_payload(
            tab="Song",
            extra_text=["Kick 1", "Kick · bars 1–4"],
            elements=[
                {
                    "index": 1,
                    "role": "button",
                    "label": "Back to the song",
                    "value": None,
                    "options": None,
                    "bbox": {"x": 12, "y": 100, "w": 36, "h": 36},
                    "disabled": False,
                    "pressed": None,
                    "expanded": None,
                    "in_dialog": None,
                }
            ],
        )

        budget = BudgetTracker(max_dollars=1.00)
        cdp1 = FakeCDP([obs_chat, obs_song, obs_clip_open, obs_clip_open])
        driver1 = A11yDriver(cdp1, sleeper=lambda _: None)  # type: ignore[arg-type]
        client1 = FakeModelClient(
            [
                ('{"thought": "Switch to Song tab", "action": "click", "index": 3}', 0.002),
                ('{"thought": "Tap Kick 1 clip", "action": "click", "index": 1}', 0.002),
                ('{"thought": "Clip inspector is open", "action": "done", "summary": "Opened Kick 1"}', 0.001),
            ],
            budget,
        )
        dom_states = [
            {"active_song": "qa_song", "active_tab": "chat", "clip_open": False},
            {"active_song": "qa_song", "active_tab": "whole", "clip_open": False},
            {"active_song": "qa_song", "active_tab": "whole", "clip_open": True, "clip_title": "Kick 1"},
            {"active_song": "qa_song", "active_tab": "whole", "clip_open": True, "clip_title": "Kick 1"},
            {"active_song": "qa_song", "active_tab": "whole", "clip_open": True, "clip_title": "Kick 1"},
        ]
        dom_idx = [0]

        def next_dom() -> dict[str, Any]:
            st = dom_states[min(dom_idx[0], len(dom_states) - 1)]
            dom_idx[0] += 1
            return st

        ep1 = run_task_episode(
            model="google/gemini-2.5-flash-lite",
            task=TASKS_BY_ID["song_tab_inspect_clip"],
            driver=driver1,
            client=client1,
            api_get=lambda p: (200, {"songs": ["qa_song"]}),
            api_post=lambda p, b: (200, {"takes": []}),
            dom_probe=next_dom,
            max_steps=10,
            use_vision=False,
        )
        self.assertTrue(ep1.passed)
        self.assertEqual(ep1.steps_taken, 3)
        self.assertEqual(ep1.friction_score, 0.0)
        self.assertEqual(ep1.step_efficiency, 1.0)

        # Episode 2: confused weaker model misclicks disabled Send, hesitates, and gives up
        cdp2 = FakeCDP([obs_chat, obs_chat, obs_chat, obs_chat])
        driver2 = A11yDriver(cdp2, sleeper=lambda _: None)  # type: ignore[arg-type]
        client2 = FakeModelClient(
            [
                ('{"thought": "Not sure where to tap, try Send", "action": "click", "index": 5}', 0.002),
                ('{"thought": "Nothing happened, maybe wait", "action": "wait", "ms": 1000}', 0.002),
                ('{"thought": "Still confused", "action": "give_up", "reason": "Could not find clip view"}', 0.002),
            ],
            budget,
        )
        ep2 = run_task_episode(
            model="qwen/qwen-2.5-7b-instruct",
            task=TASKS_BY_ID["song_tab_inspect_clip"],
            driver=driver2,
            client=client2,
            api_get=lambda p: (200, {"songs": ["qa_song"]}),
            api_post=lambda p, b: (200, {"takes": []}),
            dom_probe=lambda: {"active_song": "qa_song", "active_tab": "chat", "clip_open": False},
            max_steps=10,
            use_vision=False,
        )
        self.assertFalse(ep2.passed)
        self.assertTrue(ep2.gave_up)
        self.assertGreaterEqual(ep2.misclicks, 1)
        self.assertGreaterEqual(ep2.hesitations, 2)
        self.assertGreater(ep2.friction_score, 50.0)

        # Build and write friction_report.json + friction_report.md
        report = build_friction_report([ep1, ep2], budget, metadata={"url": "http://127.0.0.1:8080/daw/chat"})
        self.assertEqual(report["summary"]["total_episodes"], 2)
        self.assertEqual(report["summary"]["passed_episodes"], 1)
        self.assertTrue(report["hotspots"])
        self.assertEqual(report["hotspots"][0]["target"], "Send")

        with tempfile.TemporaryDirectory() as tmp:
            jpath, mpath = write_friction_report(report, Path(tmp))
            loaded = json.loads(jpath.read_text(encoding="utf-8"))
            md = mpath.read_text(encoding="utf-8")
            self.assertEqual(loaded["summary"]["total_episodes"], 2)
            self.assertIn("Intuitiveness Friction Report", md)
            self.assertIn("Send", md)
            self.assertNotRegex(md, re.compile(r"sk-or-[A-Za-z0-9_-]+"))

    def test_episode_stops_immediately_when_budget_exceeded(self) -> None:
        tiny_budget = BudgetTracker(max_dollars=0.002)
        cdp = FakeCDP([_sample_obs_payload()])
        driver = A11yDriver(cdp, sleeper=lambda _: None)  # type: ignore[arg-type]
        client = FakeModelClient(
            [
                ('{"thought": "Step 1", "action": "click", "index": 2}', 0.002),
                ('{"thought": "Step 2 should never run", "action": "click", "index": 2}', 0.002),
            ],
            tiny_budget,
        )
        ep = run_task_episode(
            model="openai/gpt-4o-mini",
            task=TASKS_BY_ID["song_tab_inspect_clip"],
            driver=driver,
            client=client,
            api_get=lambda p: (200, {"songs": ["qa_song"]}),
            api_post=lambda p, b: (200, {"takes": []}),
            dom_probe=lambda: {"active_song": "qa_song", "active_tab": "chat", "clip_open": False},
            max_steps=10,
            use_vision=False,
        )
        self.assertTrue(ep.budget_stopped)
        self.assertEqual(ep.steps_taken, 1)
        self.assertEqual(client.calls, 1)
        self.assertLessEqual(tiny_budget.spent_dollars, 0.002)

    def test_render_markdown_handles_zero_hotspots(self) -> None:
        budget = BudgetTracker(max_dollars=2.50)
        report = build_friction_report([], budget)
        md = render_friction_markdown(report)
        self.assertIn("No friction hotspots detected", md)


if __name__ == "__main__":
    unittest.main()
