#!/usr/bin/env python3
"""Weaker-model real-use intuitiveness harness for /daw/chat (zero-pytest, pure stdlib).

Drives smaller/cheaper OpenRouter models against a live /daw/chat tab over CDP using ONLY
what a real human sees (phone screenshot + numbered visible interactive element list).
Tracks misclicks, no-ops, backtracks, hesitations, parse errors, step efficiency, and
objective task verification, then emits an Intuitiveness Friction Report
(`friction_report.json` + `friction_report.md`).
"""

from __future__ import annotations

import argparse
import contextlib
import http.cookiejar
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from a11y_driver import (  # noqa: E402
    A11yDriver,
    Action,
    BrowserController,
    CDPClient,
    Observation,
    parse_agent_action,
)
from tasks import (  # noqa: E402
    TASK_SUITE,
    UsabilityTask,
    VerificationResult,
    VerifyContext,
    capture_baseline,
    probe_live_dom,
    select_tasks,
)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_KEY_FILE = Path("~/openrouter.txt")
DEFAULT_MAX_DOLLARS = 2.50
DEFAULT_MAX_STEPS = 15
DEFAULT_MODELS: tuple[str, ...] = (
    "google/gemini-2.5-flash-lite",
    "openai/gpt-4o-mini",
    "deepseek/deepseek-chat-v3-0324",
    "qwen/qwen-2.5-7b-instruct",
)

# Conservative fallback USD rates per 1M tokens (input, output) when OpenRouter omits usage.cost
MODEL_FALLBACK_RATES: dict[str, tuple[float, float]] = {
    "google/gemini-2.5-flash-lite": (0.15, 0.60),
    "openai/gpt-4o-mini": (0.20, 0.80),
    "deepseek/deepseek-chat-v3-0324": (0.35, 1.10),
    "qwen/qwen-2.5-7b-instruct": (0.15, 0.30),
}
DEFAULT_FALLBACK_RATE = (0.50, 1.50)
FALLBACK_UNKNOWN_CALL_USD = 0.005
MIN_CALL_HEADROOM_USD = 0.0005

# Plain-English uncertainty/confusion phrases indicating model hesitation
HESITATION_PHRASES: tuple[str, ...] = (
    "not sure",
    "unsure",
    "don't see",
    "do not see",
    "can't find",
    "cannot find",
    "couldn't find",
    "could not find",
    "confused",
    "where is",
    "unclear",
    "doesn't seem",
    "does not seem",
    "didn't work",
    "did not work",
    "nothing happened",
    "no idea",
    "stuck",
    "try again",
    "maybe ",
)

AGENT_SYSTEM_PROMPT = """You are a real musician using a phone music-making app for the first time.
You only see what is currently on the phone screen: the visible text, a numbered list of interactive
elements [1], [2], ..., and optionally a screenshot.

Your job is to accomplish the user's musical goal using ONLY these actions:
  - {"thought": "...", "action": "click", "index": 3}
  - {"thought": "...", "action": "type", "index": 5, "text": "Midnight"}
  - {"thought": "...", "action": "select", "index": 2, "value": "Electronic"}
  - {"thought": "...", "action": "press_key", "key": "Enter"}
  - {"thought": "...", "action": "scroll", "dy": 300}
  - {"thought": "...", "action": "wait", "ms": 2000}
  - {"thought": "...", "action": "done", "summary": "What you accomplished"}
  - {"thought": "...", "action": "give_up", "reason": "Why you got stuck or confused"}

Rules:
1. Reply with ONE JSON object per turn. No extra text outside the JSON.
2. Put your honest, brief thought in "thought" — especially if a label is confusing or unclear.
3. Only act on visible element [index] numbers from the current screen.
4. When the app says it is Thinking / Creating / Measuring / Making the sound, use "wait".
5. Call "done" only when you can see the goal is actually finished. Call "give_up" if you cannot figure it out.
"""


# ---- Secret-safe key loading & redaction ---------------------------------------------------------


def load_api_key(key_file: Path) -> str:
    """Read OpenRouter API key from disk. Never returns or logs raw file contents in errors."""
    path = Path(key_file).expanduser()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"Could not read OpenRouter key file at {path}: {exc.__class__.__name__}") from None
    match = re.search(r"sk-or-[A-Za-z0-9_-]+", raw)
    if match:
        return match.group(0)
    stripped = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    if stripped and len(stripped) >= 12 and " " not in stripped:
        return stripped
    raise RuntimeError(f"No valid OpenRouter API key found in {path}")


def redact_secret(text: str, secret: str) -> str:
    """Ensure API key never appears in logs, exceptions, or reports."""
    if not text:
        return text
    cleaned = text
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = re.sub(r"sk-or-[A-Za-z0-9_-]+", "[REDACTED]", cleaned)
    return cleaned


# ---- Strict USD budget enforcement ---------------------------------------------------------------


@dataclass
class BudgetTracker:
    """Enforces a hard --max-dollars cap across all OpenRouter calls."""

    max_dollars: float
    spent_dollars: float = 0.0
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    by_model: dict[str, float] = field(default_factory=dict)

    @property
    def remaining(self) -> float:
        return max(0.0, self.max_dollars - self.spent_dollars)

    @property
    def exceeded(self) -> bool:
        return self.spent_dollars >= self.max_dollars or self.remaining < MIN_CALL_HEADROOM_USD

    def can_spend(self, estimated_next_usd: float = MIN_CALL_HEADROOM_USD) -> bool:
        return (self.spent_dollars + max(0.0, estimated_next_usd)) <= self.max_dollars

    def estimate_cost(self, model: str, usage: dict[str, Any] | None) -> float:
        if not isinstance(usage, dict):
            return FALLBACK_UNKNOWN_CALL_USD
        for cost_key in ("cost", "total_cost"):
            val = usage.get(cost_key)
            if isinstance(val, (int, float)) and val >= 0:
                return float(val)
        p_tok = int(usage.get("prompt_tokens") or 0)
        c_tok = int(usage.get("completion_tokens") or 0)
        if p_tok > 0 or c_tok > 0:
            in_rate, out_rate = MODEL_FALLBACK_RATES.get(model, DEFAULT_FALLBACK_RATE)
            return (p_tok * in_rate + c_tok * out_rate) / 1_000_000.0
        return FALLBACK_UNKNOWN_CALL_USD

    def record(self, model: str, usage: dict[str, Any] | None = None, explicit_cost: float | None = None) -> float:
        cost = float(explicit_cost) if explicit_cost is not None else self.estimate_cost(model, usage)
        cost = max(0.0, cost)
        self.spent_dollars += cost
        self.calls += 1
        if isinstance(usage, dict):
            self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
            self.completion_tokens += int(usage.get("completion_tokens") or 0)
        self.by_model[model] = self.by_model.get(model, 0.0) + cost
        return cost

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_dollars": round(self.max_dollars, 4),
            "spent_dollars": round(self.spent_dollars, 6),
            "remaining_dollars": round(self.remaining, 6),
            "exceeded": self.exceeded,
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "by_model_dollars": {m: round(v, 6) for m, v in sorted(self.by_model.items())},
        }


# ---- OpenRouter client (pure stdlib urllib) ------------------------------------------------------


@dataclass
class ModelReply:
    content: str
    usage: dict[str, Any] = field(default_factory=dict)
    latency_s: float = 0.0
    cost_dollars: float = 0.0
    used_vision: bool = False
    error: str = ""


class ModelClient(Protocol):
    def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        allow_vision: bool = True,
    ) -> ModelReply: ...


class OpenRouterClient:
    """Minimal pure-stdlib OpenRouter Chat Completions client with secret redaction."""

    def __init__(
        self,
        api_key: str,
        budget: BudgetTracker,
        *,
        endpoint: str = OPENROUTER_URL,
        timeout_s: float = 45.0,
    ) -> None:
        self._api_key = api_key
        self.budget = budget
        self.endpoint = endpoint
        self.timeout_s = timeout_s
        self._text_only_models: set[str] = set()

    @staticmethod
    def _strip_images(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, list):
                text_parts = [
                    str(part.get("text") or "")
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                ]
                cleaned.append({"role": msg["role"], "content": "\n".join(p for p in text_parts if p)})
            else:
                cleaned.append(dict(msg))
        return cleaned

    def _post_once(self, model: str, messages: list[dict[str, Any]]) -> tuple[int, dict[str, Any], str]:
        body = json.dumps(
            {
                "model": model,
                "messages": messages,
                "temperature": 0.2,
                "max_tokens": 350,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://zpkt.local/usability-harness",
                "X-Title": "zpkt-usability-real-use",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, json.loads(raw), ""
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            safe_err = redact_secret(raw[:300], self._api_key)
            return exc.code, {}, f"HTTP {exc.code}: {safe_err}"
        except Exception as exc:
            safe_err = redact_secret(str(exc), self._api_key)
            return 0, {}, f"Network error: {safe_err}"

    def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        allow_vision: bool = True,
    ) -> ModelReply:
        if not self.budget.can_spend():
            return ModelReply(content="", error="budget_exceeded")

        use_vision = allow_vision and model not in self._text_only_models
        payload_msgs = messages if use_vision else self._strip_images(messages)
        t0 = time.monotonic()
        status, data, err = self._post_once(model, payload_msgs)

        # Auto-fallback to text-only if a smaller model rejects image_url parts with 400/422
        if status in (400, 404, 422) and use_vision:
            self._text_only_models.add(model)
            use_vision = False
            if not self.budget.can_spend():
                return ModelReply(content="", error="budget_exceeded")
            status, data, err = self._post_once(model, self._strip_images(messages))

        latency = round(time.monotonic() - t0, 3)
        if status != 200 or not data:
            return ModelReply(content="", latency_s=latency, used_vision=use_vision, error=err or f"HTTP {status}")

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        cost = self.budget.record(model, usage)
        choices = data.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            raw_content = msg.get("content")
            if isinstance(raw_content, str):
                content = raw_content
            elif isinstance(raw_content, list):
                content = "\n".join(
                    str(p.get("text") or "") for p in raw_content if isinstance(p, dict) and p.get("type") == "text"
                )
        return ModelReply(
            content=content,
            usage=usage,
            latency_s=latency,
            cost_dollars=cost,
            used_vision=use_vision,
        )


# ---- Friction / Hesitation / Backtrack Classification --------------------------------------------


@dataclass
class StepRecord:
    step: int
    thought: str
    action: dict[str, Any]
    action_signature: str
    ok: bool
    outcome: str
    target_label: str
    target_role: str
    screen_context: str
    flags: list[str]
    before_fp: str
    after_fp: str
    active_song_after: str = ""
    active_tab_after: str = ""
    latency_s: float = 0.0
    cost_dollars: float = 0.0
    screenshot_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "thought": self.thought,
            "action": self.action,
            "action_signature": self.action_signature,
            "ok": self.ok,
            "outcome": self.outcome,
            "target_label": self.target_label,
            "target_role": self.target_role,
            "screen_context": self.screen_context,
            "flags": list(self.flags),
            "before_fp": self.before_fp,
            "after_fp": self.after_fp,
            "active_song_after": self.active_song_after,
            "active_tab_after": self.active_tab_after,
            "latency_s": self.latency_s,
            "cost_dollars": round(self.cost_dollars, 6),
            "screenshot_path": self.screenshot_path,
        }


def has_hesitation_language(thought: str) -> bool:
    lo = (thought or "").lower()
    return any(phrase in lo for phrase in HESITATION_PHRASES)


def classify_step_friction(
    *,
    action: Action,
    ok: bool,
    is_misclick: bool,
    is_no_op: bool,
    before_fp: str,
    after_fp: str,
    before_busy: bool,
    seen_fingerprints: set[str],
    prev_step: StepRecord | None,
) -> list[str]:
    """Classify usability friction signals for a single step."""
    flags: list[str] = []

    if action.kind == "invalid":
        flags.append("parse_error")
    if is_misclick:
        flags.append("misclick")
    if action.kind == "give_up":
        flags.append("gave_up")

    # No-op: non-terminal, non-wait action left the visible UI unchanged
    if action.kind in ("click", "type", "select", "press_key", "scroll") and (
        is_no_op or (ok and before_fp and after_fp and before_fp == after_fp)
    ):
        flags.append("no_op")

    # Backtrack: returned to a previously visited UI state, or repeated the exact same ineffective action
    if action.kind in ("click", "type", "select", "press_key", "scroll") and (
        (after_fp and after_fp != before_fp and after_fp in seen_fingerprints)
        or (
            prev_step is not None
            and prev_step.action_signature == action.signature()
            and (not prev_step.ok or "no_op" in prev_step.flags or "misclick" in prev_step.flags)
        )
    ):
        flags.append("backtrack")

    # Hesitation: waiting when idle, consecutive waits, or explicit confusion in reasoning
    if action.kind == "wait":
        if not before_busy or (prev_step is not None and prev_step.action.get("kind") == "wait"):
            flags.append("hesitation")
    elif has_hesitation_language(action.thought):
        flags.append("hesitation")

    return flags


def compute_friction_score(
    *,
    passed: bool,
    steps_taken: int,
    optimal_steps: int,
    misclicks: int,
    no_ops: int,
    backtracks: int,
    hesitations: int,
    parse_errors: int,
    gave_up: bool,
    false_confidence: bool,
) -> float:
    """Compute a 0..100 Intuitiveness Friction Score (0 = effortless, 100 = severe friction)."""
    excess_steps = max(0, steps_taken - max(1, optimal_steps))
    score = (
        misclicks * 12.0
        + no_ops * 10.0
        + backtracks * 12.0
        + hesitations * 6.0
        + parse_errors * 10.0
        + excess_steps * 3.0
        + (0.0 if passed else 25.0)
        + (15.0 if gave_up else 0.0)
        + (10.0 if false_confidence else 0.0)
    )
    return round(min(100.0, max(0.0, score)), 1)


@dataclass
class EpisodeResult:
    model: str
    task_id: str
    task_title: str
    category: str
    goal: str
    optimal_steps: int
    steps_taken: int
    passed: bool
    verifier_reason: str
    verifier_checks: dict[str, bool]
    agent_claimed_done: bool
    gave_up: bool
    give_up_reason: str
    budget_stopped: bool
    misclicks: int
    no_ops: int
    backtracks: int
    hesitations: int
    parse_errors: int
    false_confidence: bool
    step_efficiency: float
    friction_score: float
    cost_dollars: float
    duration_s: float
    steps: list[StepRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "task_id": self.task_id,
            "task_title": self.task_title,
            "category": self.category,
            "goal": self.goal,
            "optimal_steps": self.optimal_steps,
            "steps_taken": self.steps_taken,
            "passed": self.passed,
            "verifier_reason": self.verifier_reason,
            "verifier_checks": dict(self.verifier_checks),
            "agent_claimed_done": self.agent_claimed_done,
            "gave_up": self.gave_up,
            "give_up_reason": self.give_up_reason,
            "budget_stopped": self.budget_stopped,
            "misclicks": self.misclicks,
            "no_ops": self.no_ops,
            "backtracks": self.backtracks,
            "hesitations": self.hesitations,
            "parse_errors": self.parse_errors,
            "false_confidence": self.false_confidence,
            "step_efficiency": self.step_efficiency,
            "friction_score": self.friction_score,
            "cost_dollars": round(self.cost_dollars, 6),
            "duration_s": round(self.duration_s, 3),
            "steps": [s.to_dict() for s in self.steps],
        }


# ---- Live /daw/chat HTTP helper for objective verifiers ------------------------------------------


class DawChatAPI:
    """Cookie-aware loopback HTTP client for objective /daw/chat/* verification."""

    def __init__(self, page_url: str, timeout_s: float = 15.0) -> None:
        parsed = urllib.parse.urlparse(page_url)
        self.base_url = f"{parsed.scheme}://{parsed.netloc}"
        self.page_url = page_url
        self.timeout_s = timeout_s
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self._ensure_cookie()

    def _ensure_cookie(self) -> None:
        with contextlib.suppress(Exception), self._opener.open(self.page_url, timeout=5) as resp:
            resp.read()

    def get(self, path: str) -> tuple[int, dict[str, Any]]:
        try:
            with self._opener.open(f"{self.base_url}{path}", timeout=self.timeout_s) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, {"error": raw}
        except Exception as exc:
            return 0, {"error": str(exc)}

    def post(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            method="POST",
            headers={"Content-Type": "application/json", "Origin": self.base_url},
        )
        try:
            with self._opener.open(req, timeout=self.timeout_s) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, {"error": raw}
        except Exception as exc:
            return 0, {"error": str(exc)}


# ---- Episode runner ------------------------------------------------------------------------------


def _build_turn_messages(
    goal: str,
    step_num: int,
    max_steps: int,
    obs: Observation,
    recent_steps: list[StepRecord],
    *,
    include_image: bool,
) -> list[dict[str, Any]]:
    history_lines: list[str] = []
    for st in recent_steps[-6:]:
        flag_note = f" [flags: {', '.join(st.flags)}]" if st.flags else ""
        history_lines.append(f"  Step {st.step}: {st.action_signature} -> {st.outcome}{flag_note}")
    history_block = "\n".join(history_lines) if history_lines else "  (none yet)"

    user_text = (
        f"Goal: {goal}\n"
        f"Step {step_num} of {max_steps}.\n\n"
        f"Recent actions:\n{history_block}\n\n"
        f"Current screen:\n{obs.to_prompt_text()}\n\n"
        "Respond with ONE JSON object for your next action."
    )

    data_url = obs.screenshot_data_url() if include_image else ""
    if data_url:
        user_content: Any = [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]
    else:
        user_content = user_text

    return [
        {"role": "system", "content": AGENT_SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


def _screen_context_label(obs: Observation) -> str:
    if obs.active_dialog:
        return f"Dialog: {obs.active_dialog}"
    if obs.active_tab:
        return f"Tab: {obs.active_tab}"
    return "Main screen"


def run_task_episode(
    *,
    model: str,
    task: UsabilityTask,
    driver: A11yDriver,
    client: ModelClient,
    api_get: Any,
    api_post: Any,
    dom_probe: Any,
    task_params: dict[str, str] | None = None,
    max_steps: int = DEFAULT_MAX_STEPS,
    use_vision: bool = True,
    screenshots_dir: Path | None = None,
) -> EpisodeResult:
    """Run one weaker model on one musical task from start to verification."""
    t0 = time.monotonic()
    params = dict(task_params or {})
    goal = task.render_goal(params)
    baseline = capture_baseline(api_get, api_post, dom_probe)

    obs = driver.observe(capture_screenshot=use_vision)
    seen_fps: set[str] = {obs.fingerprint()}
    steps: list[StepRecord] = []

    agent_claimed_done = False
    gave_up = False
    give_up_reason = ""
    budget_stopped = False
    episode_cost = 0.0

    for step_num in range(1, max_steps + 1):
        before_fp = obs.fingerprint()
        before_busy = obs.busy
        screen_ctx = _screen_context_label(obs)

        shot_path = ""
        if screenshots_dir is not None and obs.screenshot_png:
            screenshots_dir.mkdir(parents=True, exist_ok=True)
            safe_model = re.sub(r"[^A-Za-z0-9._-]+", "_", model)
            p = screenshots_dir / f"{safe_model}__{task.id}__step{step_num:02d}.png"
            p.write_bytes(obs.screenshot_png)
            shot_path = str(p)

        msgs = _build_turn_messages(goal, step_num, max_steps, obs, steps, include_image=use_vision)
        reply = client.complete(model, msgs, allow_vision=use_vision)
        episode_cost += reply.cost_dollars

        if reply.error == "budget_exceeded":
            budget_stopped = True
            break

        if reply.error:
            action = Action(kind="invalid", raw="", parse_error=reply.error)
        else:
            action = parse_agent_action(reply.content)

        result = driver.execute(action)
        after_obs = driver.observe(capture_screenshot=use_vision)
        after_fp = after_obs.fingerprint()

        prev_step = steps[-1] if steps else None
        flags = classify_step_friction(
            action=action,
            ok=result.ok,
            is_misclick=result.is_misclick,
            is_no_op=result.is_no_op,
            before_fp=before_fp,
            after_fp=after_fp,
            before_busy=before_busy,
            seen_fingerprints=seen_fps,
            prev_step=prev_step,
        )

        dom_after = dom_probe()
        rec = StepRecord(
            step=step_num,
            thought=action.thought,
            action=action.to_dict(),
            action_signature=action.signature(),
            ok=result.ok,
            outcome=result.outcome,
            target_label=result.target_label,
            target_role=result.target_role,
            screen_context=screen_ctx,
            flags=flags,
            before_fp=before_fp,
            after_fp=after_fp,
            active_song_after=str(dom_after.get("active_song") or ""),
            active_tab_after=str(dom_after.get("active_tab") or ""),
            latency_s=reply.latency_s,
            cost_dollars=reply.cost_dollars,
            screenshot_path=shot_path,
        )
        steps.append(rec)
        seen_fps.add(after_fp)
        obs = after_obs

        if action.kind == "done":
            agent_claimed_done = True
            break
        if action.kind == "give_up":
            gave_up = True
            give_up_reason = action.text or action.thought
            break

    # Objective server/DOM verification (independent of model claims)
    verify_ctx = VerifyContext(
        api_get=api_get,
        api_post=api_post,
        dom_probe=dom_probe,
        baseline=baseline,
        history=[s.to_dict() for s in steps],
        params=params,
    )
    try:
        ver: VerificationResult = task.verifier(verify_ctx)
    except Exception as exc:
        ver = VerificationResult(passed=False, reason=f"Verifier error: {exc}")

    misclicks = sum(1 for s in steps if "misclick" in s.flags)
    no_ops = sum(1 for s in steps if "no_op" in s.flags)
    backtracks = sum(1 for s in steps if "backtrack" in s.flags)
    hesitations = sum(1 for s in steps if "hesitation" in s.flags)
    parse_errors = sum(1 for s in steps if "parse_error" in s.flags)
    false_confidence = agent_claimed_done and not ver.passed
    steps_taken = len(steps)
    efficiency = round(min(1.0, task.optimal_steps / steps_taken), 3) if (ver.passed and steps_taken > 0) else 0.0
    friction = compute_friction_score(
        passed=ver.passed,
        steps_taken=steps_taken,
        optimal_steps=task.optimal_steps,
        misclicks=misclicks,
        no_ops=no_ops,
        backtracks=backtracks,
        hesitations=hesitations,
        parse_errors=parse_errors,
        gave_up=gave_up,
        false_confidence=false_confidence,
    )

    return EpisodeResult(
        model=model,
        task_id=task.id,
        task_title=task.title,
        category=task.category,
        goal=goal,
        optimal_steps=task.optimal_steps,
        steps_taken=steps_taken,
        passed=ver.passed,
        verifier_reason=ver.reason,
        verifier_checks=ver.checks,
        agent_claimed_done=agent_claimed_done,
        gave_up=gave_up,
        give_up_reason=give_up_reason,
        budget_stopped=budget_stopped,
        misclicks=misclicks,
        no_ops=no_ops,
        backtracks=backtracks,
        hesitations=hesitations,
        parse_errors=parse_errors,
        false_confidence=false_confidence,
        step_efficiency=efficiency,
        friction_score=friction,
        cost_dollars=episode_cost,
        duration_s=time.monotonic() - t0,
        steps=steps,
    )


# ---- Intuitiveness Friction Report builder -------------------------------------------------------


def _suggest_fix(screen_context: str, target: str, flag_counts: dict[str, int]) -> str:
    lo_target = target.lower()
    if flag_counts.get("misclick", 0) > 0:
        if "send" in lo_target or "disabled" in lo_target:
            return f"Clarify why {target!r} is disabled or provide clearer inline affordance in {screen_context}."
        return f"Make {target!r} in {screen_context} more discoverable with clearer role/label and hit target."
    if flag_counts.get("no_op", 0) > 0:
        return f"Add immediate visual feedback when interacting with {target!r} in {screen_context} so weaker models see state changed."
    if flag_counts.get("backtrack", 0) > 0:
        return (
            f"Reduce navigation ambiguity around {target!r} in {screen_context} so users don't bounce back and forth."
        )
    if flag_counts.get("gave_up", 0) > 0:
        return f"Surface clearer next-step cues or plain-English copy in {screen_context} (models gave up here)."
    return f"Simplify label/copy around {target!r} in {screen_context} to eliminate hesitation."


def build_friction_report(
    episodes: list[EpisodeResult],
    budget: BudgetTracker,
    *,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate episodes into a structured Intuitiveness Friction Report."""
    total = len(episodes)
    passed = sum(1 for e in episodes if e.passed)
    avg_friction = round(sum(e.friction_score for e in episodes) / total, 1) if total else 0.0
    avg_eff = round(sum(e.step_efficiency for e in episodes) / total, 3) if total else 0.0

    # Group by model
    by_model_map: dict[str, list[EpisodeResult]] = defaultdict(list)
    by_task_map: dict[str, list[EpisodeResult]] = defaultdict(list)
    for ep in episodes:
        by_model_map[ep.model].append(ep)
        by_task_map[ep.task_id].append(ep)

    by_model: list[dict[str, Any]] = []
    for model_name, eps in by_model_map.items():
        n = len(eps)
        n_pass = sum(1 for e in eps if e.passed)
        by_model.append(
            {
                "model": model_name,
                "episodes": n,
                "passed": n_pass,
                "pass_rate": round(n_pass / n, 3) if n else 0.0,
                "avg_steps": round(sum(e.steps_taken for e in eps) / n, 2) if n else 0.0,
                "avg_optimal_steps": round(sum(e.optimal_steps for e in eps) / n, 2) if n else 0.0,
                "avg_step_efficiency": round(sum(e.step_efficiency for e in eps) / n, 3) if n else 0.0,
                "avg_friction_score": round(sum(e.friction_score for e in eps) / n, 1) if n else 0.0,
                "misclicks": sum(e.misclicks for e in eps),
                "no_ops": sum(e.no_ops for e in eps),
                "backtracks": sum(e.backtracks for e in eps),
                "hesitations": sum(e.hesitations for e in eps),
                "parse_errors": sum(e.parse_errors for e in eps),
                "false_confidences": sum(1 for e in eps if e.false_confidence),
                "give_ups": sum(1 for e in eps if e.gave_up),
                "cost_dollars": round(sum(e.cost_dollars for e in eps), 6),
            }
        )
    by_model.sort(key=lambda r: (-r["pass_rate"], r["avg_friction_score"]))

    by_task: list[dict[str, Any]] = []
    for task_id, eps in by_task_map.items():
        n = len(eps)
        n_pass = sum(1 for e in eps if e.passed)
        fail_reasons = [e.verifier_reason for e in eps if not e.passed]
        by_task.append(
            {
                "task_id": task_id,
                "task_title": eps[0].task_title,
                "category": eps[0].category,
                "optimal_steps": eps[0].optimal_steps,
                "episodes": n,
                "passed": n_pass,
                "pass_rate": round(n_pass / n, 3) if n else 0.0,
                "avg_steps": round(sum(e.steps_taken for e in eps) / n, 2) if n else 0.0,
                "avg_friction_score": round(sum(e.friction_score for e in eps) / n, 1) if n else 0.0,
                "failure_reasons": fail_reasons[:5],
            }
        )
    by_task.sort(key=lambda r: (r["pass_rate"], -r["avg_friction_score"]))

    # Aggregate UI/UX friction hotspots
    hotspot_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for ep in episodes:
        for st in ep.steps:
            if not st.flags:
                continue
            target = st.target_label or f"({st.action.get('kind', 'unknown')})"
            key = (st.screen_context, target)
            bucket = hotspot_buckets.get(key)
            if bucket is None:
                bucket = {
                    "screen_context": st.screen_context,
                    "target": target,
                    "target_role": st.target_role,
                    "hits": 0,
                    "flag_counts": Counter(),
                    "models": set(),
                    "tasks": set(),
                    "sample_quotes": [],
                }
                hotspot_buckets[key] = bucket
            bucket["hits"] += len(st.flags)
            for fl in st.flags:
                bucket["flag_counts"][fl] += 1
            bucket["models"].add(ep.model)
            bucket["tasks"].add(ep.task_id)
            quote = st.thought or st.outcome
            if quote and len(bucket["sample_quotes"]) < 3 and quote not in bucket["sample_quotes"]:
                bucket["sample_quotes"].append(quote[:200])

    hotspots: list[dict[str, Any]] = []
    for bucket in hotspot_buckets.values():
        fc = dict(bucket["flag_counts"])
        hotspots.append(
            {
                "screen_context": bucket["screen_context"],
                "target": bucket["target"],
                "target_role": bucket["target_role"],
                "hits": bucket["hits"],
                "flag_counts": fc,
                "affected_models": sorted(bucket["models"]),
                "affected_tasks": sorted(bucket["tasks"]),
                "sample_quotes": bucket["sample_quotes"],
                "suggested_fix": _suggest_fix(bucket["screen_context"], bucket["target"], fc),
            }
        )
    # Prefer concrete UI element targets over synthetic "(action)" targets on hit ties
    hotspots.sort(key=lambda h: (-h["hits"], 1 if h["target"].startswith("(") else 0, h["screen_context"], h["target"]))

    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "metadata": dict(metadata or {}),
        "summary": {
            "total_episodes": total,
            "passed_episodes": passed,
            "pass_rate": round(passed / total, 3) if total else 0.0,
            "avg_friction_score": avg_friction,
            "avg_step_efficiency": avg_eff,
            "total_misclicks": sum(e.misclicks for e in episodes),
            "total_no_ops": sum(e.no_ops for e in episodes),
            "total_backtracks": sum(e.backtracks for e in episodes),
            "total_hesitations": sum(e.hesitations for e in episodes),
            "total_parse_errors": sum(e.parse_errors for e in episodes),
            "total_false_confidences": sum(1 for e in episodes if e.false_confidence),
            "total_give_ups": sum(1 for e in episodes if e.gave_up),
        },
        "budget": budget.to_dict(),
        "by_model": by_model,
        "by_task": by_task,
        "hotspots": hotspots[:25],
        "episodes": [e.to_dict() for e in episodes],
    }


def render_friction_markdown(report: dict[str, Any]) -> str:
    """Render a human-readable Intuitiveness Friction Report in GitHub-flavored Markdown."""
    s = report["summary"]
    b = report["budget"]
    lines: list[str] = [
        "# Weaker-Model Real-Use Intuitiveness Friction Report",
        "",
        f"- **Generated:** {report['generated_at']}",
        f"- **Episodes passed:** {s['passed_episodes']} / {s['total_episodes']} ({s['pass_rate'] * 100:.1f}%)",
        f"- **Avg friction score:** {s['avg_friction_score']} / 100 (lower is more intuitive)",
        f"- **Avg step efficiency:** {s['avg_step_efficiency'] * 100:.1f}%",
        f"- **Budget used:** ${b['spent_dollars']:.4f} / ${b['max_dollars']:.2f}"
        + (" (**CAP REACHED**)" if b["exceeded"] else ""),
        f"- **Friction totals:** {s['total_misclicks']} misclicks, {s['total_no_ops']} no-ops, "
        f"{s['total_backtracks']} backtracks, {s['total_hesitations']} hesitations, "
        f"{s['total_parse_errors']} parse errors, {s['total_false_confidences']} false-confidences, "
        f"{s['total_give_ups']} give-ups",
        "",
        "## Results by Model",
        "",
        "| Model | Pass Rate | Avg Steps (Opt) | Friction | Misclicks | No-ops | Backtracks | Hesitations | Cost |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report["by_model"]:
        lines.append(
            f"| `{row['model']}` | {row['passed']}/{row['episodes']} ({row['pass_rate'] * 100:.0f}%) "
            f"| {row['avg_steps']:.1f} ({row['avg_optimal_steps']:.1f}) | {row['avg_friction_score']:.1f} "
            f"| {row['misclicks']} | {row['no_ops']} | {row['backtracks']} | {row['hesitations']} "
            f"| ${row['cost_dollars']:.4f} |"
        )

    lines.extend(
        [
            "",
            "## Results by Task (Hardest First)",
            "",
            "| Task | Category | Pass Rate | Avg Steps (Opt) | Friction | Common Failure |",
            "|---|---|---:|---:|---:|---|",
        ]
    )
    for row in report["by_task"]:
        fail_note = row["failure_reasons"][0] if row["failure_reasons"] else "—"
        fail_note = fail_note.replace("|", "\\|")[:100]
        lines.append(
            f"| `{row['task_id']}` ({row['task_title']}) | {row['category']} "
            f"| {row['passed']}/{row['episodes']} ({row['pass_rate'] * 100:.0f}%) "
            f"| {row['avg_steps']:.1f} ({row['optimal_steps']}) | {row['avg_friction_score']:.1f} | {fail_note} |"
        )

    lines.extend(["", "## Top UI & Chat Phrasing Friction Hotspots", ""])
    hotspots = report.get("hotspots") or []
    if not hotspots:
        lines.append("_No friction hotspots detected._")
    else:
        for idx, h in enumerate(hotspots[:12], 1):
            flags_str = ", ".join(f"{k}={v}" for k, v in sorted(h["flag_counts"].items()))
            lines.append(f"### {idx}. {h['screen_context']} → `{h['target']}` ({h['hits']} hits)")
            lines.append(f"- **Signals:** {flags_str}")
            lines.append(f"- **Affected models:** {', '.join(f'`{m}`' for m in h['affected_models'])}")
            lines.append(f"- **Affected tasks:** {', '.join(f'`{t}`' for t in h['affected_tasks'])}")
            if h["sample_quotes"]:
                lines.append(f"- **Model confusion quotes:** {' | '.join(json.dumps(q) for q in h['sample_quotes'])}")
            lines.append(f"- **Suggested fix (for LFM3/UI):** {h['suggested_fix']}")
            lines.append("")

    return "\n".join(lines) + "\n"


def write_friction_report(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "friction_report.json"
    md_path = out_dir / "friction_report.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_friction_markdown(report), encoding="utf-8")
    return json_path, md_path


# ---- CLI entrypoint ------------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Run weaker OpenRouter models on real musical goals against a live /daw/chat tab over CDP."
    )
    p.add_argument("--url", default="http://127.0.0.1:8080/daw/chat", help="Live /daw/chat URL")
    p.add_argument("--cdp-port", type=int, default=9222, help="Chromium CDP remote debugging port")
    p.add_argument(
        "--models",
        default=",".join(DEFAULT_MODELS),
        help="Comma-separated OpenRouter model IDs to evaluate",
    )
    p.add_argument(
        "--tasks",
        default="all",
        help=f"Comma-separated task IDs or 'all' (available: {', '.join(t.id for t in TASK_SUITE)})",
    )
    p.add_argument("--key-file", type=Path, default=DEFAULT_KEY_FILE, help="Path to OpenRouter API key file")
    p.add_argument("--max-dollars", type=float, default=DEFAULT_MAX_DOLLARS, help="Hard USD budget cap")
    p.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS, help="Maximum steps per task")
    p.add_argument("--ref-path", default="/tmp/reference.wav", help="Local WAV path for the reference task")
    p.add_argument("--song-a", default="", help="Primary song name for switching task (auto-detected if empty)")
    p.add_argument("--song-b", default="", help="Secondary song name for switching task (auto-detected if empty)")
    p.add_argument("--no-vision", action="store_true", help="Disable screenshot images (send text/a11y only)")
    p.add_argument(
        "--out-dir",
        type=Path,
        default=Path("usability-real-use-out"),
        help="Directory for friction_report.json, friction_report.md, and step screenshots",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    task_names = [t.strip() for t in args.tasks.split(",") if t.strip()]
    tasks = select_tasks(task_names)

    api_key = load_api_key(args.key_file)
    budget = BudgetTracker(max_dollars=max(0.01, float(args.max_dollars)))
    client = OpenRouterClient(api_key, budget)
    api = DawChatAPI(args.url)

    _, songs_res = api.get("/daw/chat/songs.json")
    songs = [str(s) for s in (songs_res.get("songs") or [])]
    song_a = args.song_a or (songs[0] if len(songs) >= 1 else "qa_song")
    song_b = args.song_b or (songs[1] if len(songs) >= 2 else "qa_song_b")
    task_params = {
        "ref_path": str(args.ref_path),
        "song_a": song_a,
        "song_b": song_b,
    }

    episodes: list[EpisodeResult] = []
    screenshots_dir = args.out_dir / "screenshots"

    for model in models:
        if budget.exceeded:
            print(f"[budget] Stopping before model {model}: ${budget.spent_dollars:.4f} / ${budget.max_dollars:.2f}")
            break
        for task in tasks:
            if budget.exceeded:
                print(
                    f"[budget] Stopping before task {task.id}: ${budget.spent_dollars:.4f} / ${budget.max_dollars:.2f}"
                )
                break
            browser: BrowserController | None = None
            ctx_id = target_id = ""
            cdp: CDPClient | None = None
            try:
                browser = BrowserController(port=args.cdp_port)
                ctx_id, target_id, ws_url = browser.create_isolated_page(args.url)
                cdp = CDPClient(ws_url=ws_url)
                driver = A11yDriver(cdp)
                driver.navigate(args.url, settle_s=1.2)
                ep = run_task_episode(
                    model=model,
                    task=task,
                    driver=driver,
                    client=client,
                    api_get=api.get,
                    api_post=api.post,
                    dom_probe=lambda _c=cdp: probe_live_dom(_c),
                    task_params=task_params,
                    max_steps=args.max_steps,
                    use_vision=not args.no_vision,
                    screenshots_dir=screenshots_dir,
                )
                episodes.append(ep)
                status_str = "PASS" if ep.passed else "FAIL"
                print(
                    f"[{status_str}] model={model} task={task.id} "
                    f"steps={ep.steps_taken}/{ep.optimal_steps} "
                    f"friction={ep.friction_score:.1f} cost=${ep.cost_dollars:.4f} "
                    f"({ep.verifier_reason})",
                    flush=True,
                )
            except Exception as exc:
                print(f"[ERR] model={model} task={task.id}: {exc.__class__.__name__}: {exc}", flush=True)
            finally:
                if cdp is not None:
                    with contextlib.suppress(Exception):
                        cdp.close()
                if browser is not None and ctx_id and target_id:
                    with contextlib.suppress(Exception):
                        browser.close_isolated_page(ctx_id, target_id)
                if browser is not None:
                    with contextlib.suppress(Exception):
                        browser.close()
        if episodes:
            partial = build_friction_report(
                episodes,
                budget,
                metadata={
                    "url": args.url,
                    "models": models,
                    "tasks": [t.id for t in tasks],
                    "max_steps": args.max_steps,
                    "vision": not args.no_vision,
                },
            )
            write_friction_report(partial, args.out_dir)

    report = build_friction_report(
        episodes,
        budget,
        metadata={
            "url": args.url,
            "models": models,
            "tasks": [t.id for t in tasks],
            "max_steps": args.max_steps,
            "vision": not args.no_vision,
        },
    )
    json_path, md_path = write_friction_report(report, args.out_dir)
    print(f"Wrote friction report: {json_path} and {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
