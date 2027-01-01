#!/usr/bin/env python3
"""Autonomous Multi-Modal UI Bug Hound & 10-Domain Benchmark Runner for /daw/chat and /daw/.

Pure Python 3.9+ stdlib (zero pytest, zero third-party deps).

Two CLI modes:
  1. `--mode benchmark`:
     Evaluates captured 150-scenario 10x taxonomy packets with BOTH:
       - Deterministic 10-domain `taxonomy_oracles` ($0, instant, reproducible)
       - OpenRouter multi-modal vision/reasoning judges (`google/gemini-3-flash-preview`,
         `anthropic/claude-haiku-4.5`, etc.) + `--ensemble` consensus voting
     Outputs precision, recall, F1, FPR, per-domain recall across all 10 domains, and USD cost.

  2. `--mode hunt`:
     Sets 7 autonomous hunting packs loose on the REAL live app (`/daw/chat` and `/daw/`):
       1. mobile_light_walk
       2. mobile_dark_walk
       3. desktop_wide_walk
       4. keyboard_a11y_hound
       5. form_edge_hound
       6. fault_resilience_hound
       7. daw_page_hound
     Captures screenshots, filmstrips, 10-domain `taxonomy_oracles`, and HF telemetry, optionally
     runs OpenRouter vision/reasoning triage, deduplicates findings, and writes
     `hound_report.json` + `hound_report.md`.

Security & hygiene guarantees:
  - Reads OpenRouter API key from `--key-file` (default: ~/openrouter.txt); NEVER prints, logs,
    or embeds key material in stdout, stderr, exceptions, or reports.
  - Enforces a strict `--max-dollars` budget cap before every OpenRouter API call.
  - Benchmark prompt builders NEVER read `ground_truth.json`.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import contextlib
import json
import math
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
CONTAINER_DIR = USABILITY_DIR.parent / "container"
for _p in (str(USABILITY_DIR), str(CONTAINER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from filmstrip import capture_filmstrip  # noqa: E402
from hf_telemetry import (  # noqa: E402
    format_hf_summary,
    mark_hf_post_inject,
    mark_hf_probe_start,
    start_hf_recorder,
    stop_hf_recorder,
)
from taxonomy_oracles import (  # noqa: E402
    CATEGORY_TO_DOMAIN,
    DOMAIN_ORDER,
    TAXONOMY_CATEGORIES,
    TAXONOMY_DOMAINS,
    collect_runtime_data,
    evaluate_taxonomy,
    install_runtime_hooks,
    reset_runtime_hooks,
    run_taxonomy_probe,
)
from ux_oracles import (  # noqa: E402
    collect_perf_metrics,
    install_perf_observers,
    reset_perf_observers,
)

OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

DEFAULT_HOUND_MODELS: tuple[str, ...] = (
    "google/gemini-3-flash-preview",
    "anthropic/claude-haiku-4.5",
)

HUNT_PACK_NAMES: tuple[str, ...] = (
    "mobile_light_walk",
    "mobile_dark_walk",
    "desktop_wide_walk",
    "keyboard_a11y_hound",
    "form_edge_hound",
    "fault_resilience_hound",
    "daw_page_hound",
)

# Conservative fallback USD pricing per 1M tokens (input, output) when OpenRouter omits usage.cost
MODEL_PRICING_PER_M: dict[str, tuple[float, float]] = {
    "google/gemini-3-flash-preview": (0.15, 0.60),
    "google/gemini-2.5-flash": (0.15, 0.60),
    "anthropic/claude-haiku-4.5": (0.80, 4.00),
    "anthropic/claude-sonnet-4": (3.00, 15.00),
    "openai/gpt-4o-mini": (0.15, 0.60),
    "qwen/qwen2.5-vl-72b-instruct": (0.40, 0.40),
}
DEFAULT_FALLBACK_PRICING: tuple[float, float] = (1.00, 3.00)

ALLOWED_DOMAINS: tuple[str, ...] = (*DOMAIN_ORDER, "clean")
ALLOWED_CATEGORIES: tuple[str, ...] = (*TAXONOMY_CATEGORIES.keys(), "clean")

BENCHMARK_SYSTEM_PROMPT = (
    "You are an expert UI/UX, accessibility (WCAG 2.2), and web-audio QA auditor inspecting a DAW web app (/daw/chat). "
    "You receive visual screenshots (or a 6-frame 3x2 action contact sheet from t=0ms to ~880ms) plus factual 10-domain "
    "DOM, accessibility, form, runtime, and high-frequency temporal telemetry.\n\n"
    "Determine whether the inspected state exhibits a genuine UI/UX/runtime/audio-UI bug ('bug') or is clean ('clean'). "
    "Do NOT flag clean, stable, accessible states.\n\n"
    "Allowed domain values:\n"
    + ", ".join(ALLOWED_DOMAINS)
    + "\n\nAllowed category values:\n"
    + ", ".join(ALLOWED_CATEGORIES)
    + "\n\nRespond ONLY with a single strict JSON object:\n"
    '{"verdict": "bug" | "clean", "domain": "<one allowed domain>", "category": "<one allowed category>", '
    '"severity": "critical" | "high" | "medium" | "low" | "none", '
    '"description": "<one concise sentence explaining the bug or confirming clean UI>"}'
)

HUNT_TRIAGE_SYSTEM_PROMPT = (
    "You are a senior frontend & accessibility QA triage engineer reviewing live exploratory test captures of a real "
    "DAW web application (/daw/chat and /daw/). You receive a screenshot plus factual 10-domain DOM/accessibility/runtime "
    "telemetry and any deterministic oracle findings.\n\n"
    "Confirm whether there is a GENUINE user-facing bug ('confirmed_bug') or whether the screen is clean / benign "
    "('benign'). Be strict against false positives: only confirm genuine layout, readability, contrast, accessibility, "
    "state-sync, form, interaction, temporal, runtime, or DAW audio-UI defects.\n\n"
    "Allowed domain values:\n" + ", ".join(ALLOWED_DOMAINS) + "\n\nRespond ONLY with a single strict JSON object:\n"
    '{"verdict": "confirmed_bug" | "benign", "domain": "<one allowed domain>", "category": "<category or clean>", '
    '"severity": "critical" | "high" | "medium" | "low" | "none", '
    '"confidence": 0.0-1.0, "rationale": "<concise explanation of genuine defect or why state is benign>"}'
)


# ---- Key Handling, Secret Redaction & Budget Tracking --------------------------------------------


def read_api_key(key_file: Path) -> str:
    """Load OpenRouter API key from disk without ever logging or exposing its content."""
    path = key_file.expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"OpenRouter key file not found: {path}")
    lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        raise ValueError(f"OpenRouter key file is empty: {path}")
    return lines[0]


def sanitize_secret(text: str, secret: str) -> str:
    """Redact API keys from any error messages or report payloads."""
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


def estimate_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    reported_cost: float | None = None,
) -> float:
    """Return USD cost using OpenRouter reported usage.cost if present, else fallback rates."""
    if reported_cost is not None and not math.isnan(reported_cost) and reported_cost >= 0.0:
        return float(reported_cost)
    in_rate, out_rate = MODEL_PRICING_PER_M.get(model, DEFAULT_FALLBACK_PRICING)
    return (prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000.0


class BudgetGuard:
    """Thread-safe USD spend tracker enforcing a hard `--max-dollars` ceiling."""

    def __init__(self, max_dollars: float, dry_run: bool = False) -> None:
        self.max_dollars = max(0.0, float(max_dollars))
        self.dry_run = dry_run
        self._spend = 0.0
        self._exhausted = False
        self._lock = threading.Lock()

    def can_spend(self) -> bool:
        if self.dry_run:
            return True
        with self._lock:
            if self._spend >= self.max_dollars:
                self._exhausted = True
                return False
            return True

    def record(self, cost_usd: float) -> float:
        with self._lock:
            self._spend += max(0.0, float(cost_usd))
            if not self.dry_run and self._spend >= self.max_dollars:
                self._exhausted = True
            return self._spend

    @property
    def total_spend(self) -> float:
        with self._lock:
            return round(self._spend, 6)

    @property
    def exhausted(self) -> bool:
        with self._lock:
            return self._exhausted


def call_openrouter(
    *,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    timeout: float = 60.0,
    max_tokens: int = 350,
) -> dict[str, Any]:
    """Send a chat/completions request to OpenRouter using pure stdlib urllib."""
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": max_tokens,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        OPENROUTER_API_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/becker929/zpkt",
            "X-Title": "zpkt-bug-hounds-10x",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(sanitize_secret(f"OpenRouter HTTP {exc.code}: {err_body}", api_key)) from None
    except Exception as exc:
        raise RuntimeError(sanitize_secret(f"OpenRouter request error: {exc}", api_key)) from None


def _encode_png_data_url(path: Path) -> str:
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{b64}"


_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    text = (raw_text or "").strip()
    candidates: list[str] = []
    m = _FENCED_JSON_RE.search(text)
    if m:
        candidates.append(m.group(1))
    candidates.append(text)
    i0 = text.find("{")
    i1 = text.rfind("}")
    if i0 != -1 and i1 > i0:
        candidates.append(text[i0 : i1 + 1])
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    return None


# ---- Benchmark Mode Dataclasses & Metrics --------------------------------------------------------


@dataclass
class HoundPrediction:
    """Single evaluator prediction on one benchmark scenario."""

    scenario_id: str
    evaluator: str  # "taxonomy_oracles" | model name | "ensemble"
    verdict: str  # "bug" | "clean" | "error"
    domain: str
    category: str
    severity: str
    description: str
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    parse_error: bool = False
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_benchmark_response(raw_text: str) -> tuple[dict[str, str], bool]:
    """Parse strict JSON verdict from an OpenRouter benchmark judge."""
    parsed = _extract_json_object(raw_text)
    if parsed is None:
        return (
            {
                "verdict": "error",
                "domain": "clean",
                "category": "parse_error",
                "severity": "none",
                "description": (raw_text or "")[:200],
            },
            True,
        )

    verdict = str(parsed.get("verdict", "")).strip().lower()
    if verdict in ("bug", "jank", "defect", "bad", "fail", "broken"):
        verdict = "bug"
    elif verdict in ("clean", "good", "ok", "pass", "normal"):
        verdict = "clean"
    else:
        return (
            {
                "verdict": "error",
                "domain": "clean",
                "category": "parse_error",
                "severity": "none",
                "description": str(parsed.get("description", ""))[:200],
            },
            True,
        )

    category = str(parsed.get("category", "clean" if verdict == "clean" else "unknown")).strip().lower()
    domain = str(parsed.get("domain", "")).strip().lower()
    if not domain or domain not in ALLOWED_DOMAINS:
        domain = CATEGORY_TO_DOMAIN.get(category, "clean" if verdict == "clean" else "layout_geometry")
    severity = str(parsed.get("severity", "none" if verdict == "clean" else "medium")).strip().lower()
    description = str(parsed.get("description", "")).strip()
    return (
        {
            "verdict": verdict,
            "domain": domain,
            "category": category,
            "severity": severity,
            "description": description,
        },
        False,
    )


def parse_triage_response(raw_text: str) -> dict[str, Any]:
    """Parse strict JSON triage decision from an OpenRouter hunt judge."""
    parsed = _extract_json_object(raw_text)
    if parsed is None:
        return {
            "verdict": "parse_error",
            "domain": "clean",
            "category": "parse_error",
            "severity": "none",
            "confidence": 0.0,
            "rationale": (raw_text or "")[:200],
        }
    verdict = str(parsed.get("verdict", "")).strip().lower()
    verdict = "confirmed_bug" if verdict in ("confirmed_bug", "bug", "defect", "jank") else "benign"
    category = str(parsed.get("category", "clean" if verdict == "benign" else "unknown")).strip().lower()
    domain = str(parsed.get("domain", "")).strip().lower()
    if not domain or domain not in ALLOWED_DOMAINS:
        domain = CATEGORY_TO_DOMAIN.get(category, "clean" if verdict == "benign" else "layout_geometry")
    severity = str(parsed.get("severity", "none" if verdict == "benign" else "medium")).strip().lower()
    try:
        conf = max(0.0, min(1.0, float(parsed.get("confidence", 0.5))))
    except (TypeError, ValueError):
        conf = 0.5
    return {
        "verdict": verdict,
        "domain": domain,
        "category": category,
        "severity": severity,
        "confidence": round(conf, 3),
        "rationale": str(parsed.get("rationale", "")).strip()[:300],
    }


def summarize_taxonomy_packet(
    taxonomy_audit: dict[str, Any],
    metrics: dict[str, Any],
    hf_raw: dict[str, Any] | None = None,
    *,
    include_oracle_findings: bool = False,
) -> dict[str, Any]:
    """Extract compact factual telemetry across all 10 domains WITHOUT reading ground_truth.json."""
    snap = taxonomy_audit.get("snapshot") or {}
    a11y = snap.get("accessibility") or {}
    sc = snap.get("state_coherence") or {}
    forms = snap.get("forms") or {}
    aff = snap.get("affordance") or {}
    daw = snap.get("daw_audio") or {}
    perf = metrics.get("perf") or {}
    rt = metrics.get("runtime_data") or snap.get("runtime") or {}

    summary: dict[str, Any] = {
        "ui_state": metrics.get("state") or taxonomy_audit.get("state") or "unknown",
        "viewport": snap.get("viewport") or metrics.get("viewport") or {},
        "theme": snap.get("theme"),
        "html_lang": snap.get("html_lang"),
        "dom_node_count": snap.get("dom_node_count"),
        "overflow_elements": (snap.get("overflow_elements") or [])[:8],
        "sticky_header_overlaps": (snap.get("sticky_header_overlaps") or [])[:6],
        "collapsed_containers": (snap.get("collapsed_containers") or [])[:6],
        "occluded_controls": [
            {"selector": i.get("selector"), "occluded_by": i.get("occluded_by")}
            for i in (snap.get("interactive") or [])
            if i.get("occluded_by")
        ][:8],
        "clipped_controls": [
            {"selector": i.get("selector"), "rect": i.get("rect")}
            for i in (snap.get("interactive") or [])
            if i.get("clipped_x") or i.get("clipped_y")
        ][:8],
        "unlabeled_controls": [
            {"selector": i.get("selector"), "tag": i.get("tag")}
            for i in (snap.get("interactive") or [])
            if i.get("has_accessible_name") is False
        ][:8],
        "small_tap_targets": [
            {"selector": i.get("selector"), "rect": i.get("label_rect") or i.get("rect")}
            for i in (snap.get("interactive") or [])
            if float((i.get("label_rect") or i.get("rect") or {}).get("width", 999)) < 44.0
            or float((i.get("label_rect") or i.get("rect") or {}).get("height", 999)) < 44.0
        ][:10],
        "disabled_pointer_controls": [
            {"selector": i.get("selector"), "opacity": i.get("opacity"), "cursor": i.get("cursor")}
            for i in (snap.get("interactive") or [])
            if i.get("disabled") and float(i.get("opacity", 1.0)) >= 0.95 and i.get("cursor") == "pointer"
        ][:6],
        "truncated_texts": [
            {
                "selector": t.get("selector"),
                "text": t.get("text", "")[:40],
                "sw": t.get("scroll_width"),
                "cw": t.get("client_width"),
            }
            for t in (snap.get("text_elements") or [])
            if t.get("truncated")
        ][:8],
        "selects": (snap.get("selects") or [])[:6],
        "empty_controls": (snap.get("empty_controls") or [])[:6],
        "canvases": (snap.get("canvases") or [])[:6],
        "broken_images": [
            img for img in (snap.get("images") or []) if img.get("complete") and img.get("natural_width") == 0
        ][:6],
        "broken_svgs": [s for s in (snap.get("svgs") or []) if not s.get("has_drawable")][:6],
        "theme_surfaces": (snap.get("theme_surfaces") or [])[:8],
        "accessibility": {
            "duplicate_ids": (a11y.get("duplicate_ids") or [])[:6],
            "headings": (a11y.get("headings") or [])[:10],
            "dangling_refs": (a11y.get("dangling_refs") or [])[:8],
            "focus_probe": a11y.get("focus_probe"),
            "error_regions_missing_live": (a11y.get("error_regions_missing_live") or [])[:6],
            "open_dialogs": (a11y.get("open_dialogs") or [])[:4],
        },
        "state_coherence": sc,
        "forms": {
            "placeholder_only": [
                i for i in (forms.get("inputs") or []) if i.get("placeholder") and not i.get("has_label")
            ][:6],
            "occluded_inputs": [i for i in (forms.get("inputs") or []) if i.get("occluded_by")][:6],
            "forms": (forms.get("forms") or [])[:4],
        },
        "affordance": {
            "fake_clickables": (aff.get("fake_clickables") or [])[:6],
            "links": (aff.get("links") or [])[:6],
        },
        "daw_audio": daw,
        "performance": {
            "longtasks": (perf.get("longtasks") or [])[:6],
            "cls": perf.get("cls", 0.0),
            "click_to_paint_ms": perf.get("click_to_paint_ms"),
        },
        "runtime": {
            "js_errors": (rt.get("js_errors") or [])[:5],
            "promise_rejections": (rt.get("promise_rejections") or [])[:5],
            "failed_fetches": (rt.get("failed_fetches") or [])[:5],
            "console_error_count": len(rt.get("console_errors") or []) + int(metrics.get("console_error_count", 0)),
            "silent_invalid_submits": (rt.get("silent_invalid_submits") or [])[:4],
            "wiped_inputs_on_error": (rt.get("wiped_inputs_on_error") or [])[:4],
        },
    }

    if hf_raw:
        hf_summary = format_hf_summary(hf_raw.get("hf_data"), pixel_diffs=hf_raw.get("pixel_diffs"))
        if hf_summary:
            summary["high_frequency_temporal"] = hf_summary

    if include_oracle_findings:
        audit = taxonomy_audit.get("taxonomy_audit") or {}
        summary["deterministic_taxonomy_findings"] = [
            {
                "domain": f.get("domain"),
                "category": f.get("category"),
                "severity": f.get("severity"),
                "selector": f.get("selector"),
                "message": f.get("message"),
            }
            for f in (audit.get("findings") or [])[:15]
        ]

    return summary


def build_benchmark_messages(
    packet_dir: Path,
    *,
    include_oracle_findings: bool = False,
) -> list[dict[str, Any]]:
    """Build OpenRouter multi-modal messages from a packet WITHOUT reading ground_truth.json."""
    audit_path = packet_dir / "taxonomy_audit.json"
    metrics_path = packet_dir / "metrics.json"
    hf_path = packet_dir / "hf_telemetry.json"
    filmstrip_path = packet_dir / "filmstrip.png"
    before_path = packet_dir / "before.png"
    after_path = packet_dir / "after.png"

    tax_audit = json.loads(audit_path.read_text(encoding="utf-8")) if audit_path.is_file() else {}
    metrics = json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.is_file() else {}
    hf_raw = json.loads(hf_path.read_text(encoding="utf-8")) if hf_path.is_file() else None
    summary = summarize_taxonomy_packet(
        tax_audit,
        metrics,
        hf_raw,
        include_oracle_findings=include_oracle_findings,
    )

    user_parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                "Audit the captured /daw/chat UI state using the image(s) and 10-domain factual telemetry below. "
                "Return ONLY valid JSON.\n\nTelemetry:\n```json\n" + json.dumps(summary, indent=2) + "\n```"
            ),
        }
    ]
    if filmstrip_path.is_file():
        user_parts.append({"type": "text", "text": "Image 1: 6-frame 3x2 action contact sheet (t=0ms to ~880ms)"})
        user_parts.append({"type": "image_url", "image_url": {"url": _encode_png_data_url(filmstrip_path)}})
    else:
        if before_path.is_file():
            user_parts.append({"type": "text", "text": "Image 1: BEFORE screenshot"})
            user_parts.append({"type": "image_url", "image_url": {"url": _encode_png_data_url(before_path)}})
        if after_path.is_file():
            user_parts.append({"type": "text", "text": "Image 2: AFTER screenshot"})
            user_parts.append({"type": "image_url", "image_url": {"url": _encode_png_data_url(after_path)}})

    return [
        {"role": "system", "content": BENCHMARK_SYSTEM_PROMPT},
        {"role": "user", "content": user_parts},
    ]


def compute_taxonomy_metrics(
    predictions: Sequence[HoundPrediction],
    ground_truths: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Compute confusion matrix, P/R/F1/FPR, per-domain recall across all 10 domains, and cost."""
    tp = fp = tn = fn = parse_errors = 0
    domain_matches_tp = 0
    cat_matches_tp = 0
    latencies: list[float] = []
    total_cost = 0.0
    per_domain: dict[str, dict[str, int]] = {
        d: {"total": 0, "detected": 0, "domain_exact": 0, "category_exact": 0} for d in DOMAIN_ORDER
    }
    per_category: dict[str, dict[str, int]] = {}
    false_positives: list[dict[str, Any]] = []
    false_negatives: list[dict[str, Any]] = []

    evaluated = 0
    for pred in predictions:
        gt = ground_truths.get(pred.scenario_id)
        if not gt:
            continue
        evaluated += 1
        latencies.append(pred.latency_ms)
        total_cost += pred.cost_usd

        gt_label = str(gt.get("label", "clean")).lower()
        if gt_label == "jank":
            gt_label = "bug"
        elif gt_label == "good":
            gt_label = "clean"
        gt_dom = str(gt.get("domain", "clean")).lower()
        gt_cat = str(gt.get("category", "clean")).lower()

        pred_label = pred.verdict.lower()
        pred_dom = pred.domain.lower()
        pred_cat = pred.category.lower()

        if pred.parse_error or pred_label not in ("bug", "clean"):
            parse_errors += 1
            if gt_label == "bug":
                fn += 1
                if gt_dom in per_domain:
                    per_domain[gt_dom]["total"] += 1
                per_category.setdefault(gt_cat, {"total": 0, "detected": 0})["total"] += 1
                false_negatives.append(
                    {
                        "id": pred.scenario_id,
                        "domain": gt_dom,
                        "category": gt_cat,
                        "reason": pred.error_message or "parse_error",
                    }
                )
            else:
                fp += 1
                false_positives.append(
                    {
                        "id": pred.scenario_id,
                        "predicted_domain": pred_dom,
                        "reason": pred.error_message or "parse_error",
                    }
                )
            continue

        if gt_label == "bug":
            if gt_dom in per_domain:
                per_domain[gt_dom]["total"] += 1
            cat_rec = per_category.setdefault(gt_cat, {"total": 0, "detected": 0})
            cat_rec["total"] += 1
            if pred_label == "bug":
                tp += 1
                cat_rec["detected"] += 1
                if gt_dom in per_domain:
                    per_domain[gt_dom]["detected"] += 1
                if pred_dom == gt_dom:
                    domain_matches_tp += 1
                    if gt_dom in per_domain:
                        per_domain[gt_dom]["domain_exact"] += 1
                if pred_cat == gt_cat:
                    cat_matches_tp += 1
                    if gt_dom in per_domain:
                        per_domain[gt_dom]["category_exact"] += 1
            else:
                fn += 1
                false_negatives.append(
                    {"id": pred.scenario_id, "domain": gt_dom, "category": gt_cat, "description": pred.description}
                )
        else:
            if pred_label == "bug":
                fp += 1
                false_positives.append(
                    {
                        "id": pred.scenario_id,
                        "predicted_domain": pred_dom,
                        "predicted_category": pred_cat,
                        "description": pred.description,
                    }
                )
            else:
                tn += 1

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    accuracy = (tp + tn) / evaluated if evaluated > 0 else 0.0
    dom_acc_tp = domain_matches_tp / tp if tp > 0 else 0.0
    cat_acc_tp = cat_matches_tp / tp if tp > 0 else 0.0

    lat_sorted = sorted(latencies)
    avg_lat = sum(lat_sorted) / len(lat_sorted) if lat_sorted else 0.0
    p95_idx = min(len(lat_sorted) - 1, math.ceil(0.95 * len(lat_sorted)) - 1) if lat_sorted else 0
    p95_lat = lat_sorted[p95_idx] if lat_sorted else 0.0

    per_domain_out: dict[str, dict[str, Any]] = {}
    for dom in DOMAIN_ORDER:
        st = per_domain[dom]
        tot = st["total"]
        per_domain_out[dom] = {
            "total": tot,
            "detected": st["detected"],
            "recall": round(st["detected"] / tot, 4) if tot else 0.0,
            "domain_exact": st["domain_exact"],
            "domain_exact_rate": round(st["domain_exact"] / tot, 4) if tot else 0.0,
            "category_exact": st["category_exact"],
            "category_exact_rate": round(st["category_exact"] / tot, 4) if tot else 0.0,
        }

    per_category_out: dict[str, dict[str, Any]] = {}
    for cat, st in sorted(per_category.items()):
        tot = st["total"]
        per_category_out[cat] = {
            "total": tot,
            "detected": st["detected"],
            "recall": round(st["detected"] / tot, 4) if tot else 0.0,
        }

    return {
        "evaluated": evaluated,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "parse_errors": parse_errors,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "false_positive_rate": round(fpr, 4),
        "accuracy": round(accuracy, 4),
        "tp_domain_accuracy": round(dom_acc_tp, 4),
        "tp_category_accuracy": round(cat_acc_tp, 4),
        "avg_latency_ms": round(avg_lat, 1),
        "p95_latency_ms": round(p95_lat, 1),
        "total_cost_usd": round(total_cost, 6),
        "cost_per_scenario_usd": round(total_cost / evaluated, 6) if evaluated else 0.0,
        "per_domain": per_domain_out,
        "per_category": per_category_out,
        "false_positives": false_positives,
        "false_negatives": false_negatives,
    }


def ensemble_vote_predictions(
    predictions_by_evaluator: dict[str, list[HoundPrediction]],
    *,
    name: str = "ensemble",
    tie_break_bug: bool = False,
) -> list[HoundPrediction]:
    """Combine multiple evaluator predictions via majority voting per scenario_id."""
    by_sid: dict[str, list[HoundPrediction]] = {}
    for preds in predictions_by_evaluator.values():
        for p in preds:
            by_sid.setdefault(p.scenario_id, []).append(p)

    out: list[HoundPrediction] = []
    for sid in sorted(by_sid.keys()):
        votes = [v for v in by_sid[sid] if not v.parse_error and v.verdict in ("bug", "clean")]
        if not votes:
            out.append(
                HoundPrediction(
                    scenario_id=sid,
                    evaluator=name,
                    verdict="error",
                    domain="clean",
                    category="parse_error",
                    severity="none",
                    description="No valid votes in ensemble",
                    parse_error=True,
                )
            )
            continue
        bug_votes = [v for v in votes if v.verdict == "bug"]
        clean_votes = [v for v in votes if v.verdict == "clean"]
        is_bug = len(bug_votes) > len(clean_votes) or (tie_break_bug and len(bug_votes) == len(clean_votes))
        chosen = bug_votes if is_bug else clean_votes
        dom_counts = Counter(v.domain for v in chosen)
        cat_counts = Counter(v.category for v in chosen)
        sev_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1, "none": 0}
        top_sev = max((v.severity for v in chosen), key=lambda s: sev_rank.get(s, 0))
        out.append(
            HoundPrediction(
                scenario_id=sid,
                evaluator=name,
                verdict="bug" if is_bug else "clean",
                domain=dom_counts.most_common(1)[0][0] if is_bug else "clean",
                category=cat_counts.most_common(1)[0][0] if is_bug else "clean",
                severity=top_sev if is_bug else "none",
                description=chosen[0].description,
                latency_ms=round(sum(v.latency_ms for v in votes) / len(votes), 1),
                cost_usd=round(sum(v.cost_usd for v in votes), 6),
            )
        )
    return out


def discover_packets(packets_dir: Path) -> list[tuple[str, Path, dict[str, Any]]]:
    """Discover scenario packet folders containing ground_truth.json."""
    found: list[tuple[str, Path, dict[str, Any]]] = []
    if not packets_dir.is_dir():
        return found
    for child in sorted(packets_dir.iterdir()):
        gt_path = child / "ground_truth.json"
        if child.is_dir() and gt_path.is_file():
            gt = json.loads(gt_path.read_text(encoding="utf-8"))
            found.append((str(gt["id"]), child, gt))
    return found


def evaluate_packet_deterministic(sid: str, pdir: Path) -> HoundPrediction:
    """Evaluate a captured packet purely with deterministic 10-domain taxonomy_oracles ($0)."""
    t0 = time.monotonic()
    audit_path = pdir / "taxonomy_audit.json"
    metrics_path = pdir / "metrics.json"
    hf_path = pdir / "hf_telemetry.json"

    tax_raw = json.loads(audit_path.read_text(encoding="utf-8")) if audit_path.is_file() else {}
    metrics = json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.is_file() else {}
    hf_raw = json.loads(hf_path.read_text(encoding="utf-8")) if hf_path.is_file() else {}

    snap = tax_raw.get("snapshot") or {}
    state = str(metrics.get("state") or tax_raw.get("state") or "idle")
    audit = evaluate_taxonomy(
        snap,
        runtime_data=metrics.get("runtime_data"),
        hf_data=hf_raw.get("hf_data") if hf_raw else None,
        perf=metrics.get("perf"),
        state=state,
        probe_action=metrics.get("probe_action"),
        pixel_diffs=hf_raw.get("pixel_diffs") if hf_raw else None,
        cdp_exceptions=metrics.get("exceptions"),
        cdp_console_errors=metrics.get("console_errors"),
    )
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    if not audit.defect_detected:
        return HoundPrediction(
            scenario_id=sid,
            evaluator="taxonomy_oracles",
            verdict="clean",
            domain="clean",
            category="clean",
            severity="none",
            description="Clean across all 10 deterministic domains",
            latency_ms=round(elapsed_ms, 2),
            cost_usd=0.0,
        )
    sev_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    top = max(audit.findings, key=lambda f: sev_rank.get(f.severity, 0))
    return HoundPrediction(
        scenario_id=sid,
        evaluator="taxonomy_oracles",
        verdict="bug",
        domain=top.domain,
        category=top.category,
        severity=top.severity,
        description=top.message,
        latency_ms=round(elapsed_ms, 2),
        cost_usd=0.0,
    )


def run_benchmark_mode(
    *,
    packets_dir: Path,
    out_dir: Path,
    models: Sequence[str] = DEFAULT_HOUND_MODELS,
    api_key: str = "",
    max_dollars: float = 3.0,
    limit: int | None = None,
    dry_run: bool = False,
    concurrency: int = 2,
    include_oracle_findings: bool = False,
    use_ensemble: bool = True,
    deterministic_only: bool = False,
    caller: Callable[..., dict[str, Any]] = call_openrouter,
) -> dict[str, Any]:
    """Run deterministic 10-domain oracles + OpenRouter judges + ensemble voting over packets."""
    packets = discover_packets(packets_dir)
    if limit is not None and limit >= 0:
        packets = packets[:limit]

    ground_truths = {sid: gt for sid, _, gt in packets}
    budget = BudgetGuard(max_dollars=max_dollars, dry_run=dry_run)

    evaluators_metrics: dict[str, dict[str, Any]] = {}
    predictions_map: dict[str, list[HoundPrediction]] = {}

    # 1. Deterministic 10-domain oracle baseline
    det_preds = [evaluate_packet_deterministic(sid, pdir) for sid, pdir, _gt in packets]
    predictions_map["taxonomy_oracles"] = det_preds
    evaluators_metrics["taxonomy_oracles"] = compute_taxonomy_metrics(det_preds, ground_truths)

    # 2. OpenRouter multi-modal models
    llm_preds_map: dict[str, list[HoundPrediction]] = {}
    if not deterministic_only and models:
        workers = max(1, int(concurrency))

        def _eval_one(model: str, sid: str, pdir: Path) -> HoundPrediction | None:
            if not budget.can_spend():
                return None
            messages = build_benchmark_messages(pdir, include_oracle_findings=include_oracle_findings)
            if dry_run:
                return HoundPrediction(
                    scenario_id=sid,
                    evaluator=model,
                    verdict="clean",
                    domain="clean",
                    category="clean",
                    severity="none",
                    description="dry-run placeholder",
                )
            t0 = time.monotonic()
            try:
                resp = caller(api_key=api_key, model=model, messages=messages)
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                usage = resp.get("usage") or {}
                ptok = int(usage.get("prompt_tokens") or 0)
                ctok = int(usage.get("completion_tokens") or 0)
                rcost = usage.get("cost")
                cost = estimate_cost_usd(
                    model,
                    ptok,
                    ctok,
                    float(rcost) if isinstance(rcost, (int, float)) else None,
                )
                budget.record(cost)
                choices = resp.get("choices") or []
                content = ""
                if choices and isinstance(choices[0], dict):
                    content = str((choices[0].get("message") or {}).get("content") or "")
                parsed, had_err = parse_benchmark_response(content)
                return HoundPrediction(
                    scenario_id=sid,
                    evaluator=model,
                    verdict=parsed["verdict"],
                    domain=parsed["domain"],
                    category=parsed["category"],
                    severity=parsed["severity"],
                    description=parsed["description"],
                    latency_ms=round(elapsed_ms, 1),
                    cost_usd=round(cost, 6),
                    prompt_tokens=ptok,
                    completion_tokens=ctok,
                    parse_error=had_err,
                )
            except Exception as exc:
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                return HoundPrediction(
                    scenario_id=sid,
                    evaluator=model,
                    verdict="error",
                    domain="clean",
                    category="request_error",
                    severity="none",
                    description="",
                    latency_ms=round(elapsed_ms, 1),
                    parse_error=True,
                    error_message=sanitize_secret(str(exc), api_key)[:300],
                )

        for model in models:
            preds: list[HoundPrediction] = []
            if workers == 1:
                for sid, pdir, _gt in packets:
                    p = _eval_one(model, sid, pdir)
                    if p is None:
                        break
                    preds.append(p)
            else:
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                    futs = [ex.submit(_eval_one, model, sid, pdir) for sid, pdir, _gt in packets]
                    for fut in futs:
                        p = fut.result()
                        if p is not None:
                            preds.append(p)
            llm_preds_map[model] = preds
            predictions_map[model] = preds
            evaluators_metrics[model] = compute_taxonomy_metrics(preds, ground_truths)

        # 3. Ensemble voting (LLM ensemble + Oracle+LLM hybrid ensemble)
        if use_ensemble and len(llm_preds_map) >= 2:
            ens_llm = ensemble_vote_predictions(llm_preds_map, name="ensemble_llm")
            predictions_map["ensemble_llm"] = ens_llm
            evaluators_metrics["ensemble_llm"] = compute_taxonomy_metrics(ens_llm, ground_truths)
        if use_ensemble and llm_preds_map:
            hybrid_inputs = {"taxonomy_oracles": det_preds, **llm_preds_map}
            ens_hybrid = ensemble_vote_predictions(hybrid_inputs, name="ensemble_hybrid")
            predictions_map["ensemble_hybrid"] = ens_hybrid
            evaluators_metrics["ensemble_hybrid"] = compute_taxonomy_metrics(ens_hybrid, ground_truths)

    report = {
        "mode": "benchmark",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "packets_dir": str(packets_dir),
        "scenario_count": len(packets),
        "domains": list(DOMAIN_ORDER),
        "max_dollars": max_dollars,
        "total_spend_usd": budget.total_spend,
        "budget_exhausted": budget.exhausted,
        "dry_run": dry_run,
        "hybrid": include_oracle_findings,
        "evaluators": evaluators_metrics,
        "predictions": {k: [p.to_dict() for p in v] for k, v in predictions_map.items()},
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "benchmark_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out_dir / "benchmark_report.md").write_text(format_benchmark_markdown(report), encoding="utf-8")
    return report


def format_benchmark_markdown(report: dict[str, Any]) -> str:
    """Render Markdown summary table with per-domain recall across all 10 domains."""
    lines: list[str] = [
        "# 10-Domain UI Bug Variety Benchmark Report",
        "",
        f"- **Generated:** {report.get('generated_at', '')}",
        f"- **Scenarios Evaluated:** {report.get('scenario_count', 0)}",
        f"- **Total Spend:** ${report.get('total_spend_usd', 0.0):.4f} / ${report.get('max_dollars', 3.0):.2f} cap",
        f"- **Budget Exhausted:** {report.get('budget_exhausted', False)}",
        "",
        "## Evaluator Comparison",
        "",
        "| Evaluator | Eval | Precision | Recall | F1 | FPR (Clean) | Dom Acc | Avg Lat (ms) | Cost ($) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    evals = report.get("evaluators") or {}
    ranked = sorted(evals.items(), key=lambda kv: float(kv[1].get("f1", 0.0)), reverse=True)
    for name, m in ranked:
        lines.append(
            f"| `{name}` | {m['evaluated']} | {m['precision']:.3f} | {m['recall']:.3f} | "
            f"**{m['f1']:.3f}** | {m['false_positive_rate']:.3f} | {m['tp_domain_accuracy']:.3f} | "
            f"{m['avg_latency_ms']:.1f} | ${m['total_cost_usd']:.4f} |"
        )

    lines.extend(["", "## Per-Domain Recall Across All 10 Domains", ""])
    header_cols = ["Domain"] + [f"`{name}`" for name, _ in ranked]
    lines.append("| " + " | ".join(header_cols) + " |")
    lines.append("|" + "|".join(["---"] + ["---:" for _ in ranked]) + "|")
    for dom in DOMAIN_ORDER:
        row = [f"`{dom}`"]
        for _name, m in ranked:
            st = (m.get("per_domain") or {}).get(dom) or {}
            row.append(f"{st.get('detected', 0)}/{st.get('total', 0)} ({st.get('recall', 0.0):.0%})")
        lines.append("| " + " | ".join(row) + " |")

    return "\n".join(lines) + "\n"


# ---- Autonomous Hunt Mode (7 Hunting Packs on Live /daw/chat and /daw/) --------------------------


@dataclass
class HuntStepResult:
    """Captured live app observation for one hunting step."""

    pack: str
    step: str
    url: str
    viewport: tuple[int, int]
    theme: str
    screenshot_path: str
    filmstrip_path: str | None
    oracle_score: float
    findings: list[dict[str, Any]] = field(default_factory=list)
    triage: dict[str, Any] | None = None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _derive_daw_root_url(chat_url: str) -> str:
    parsed = urllib.parse.urlparse(chat_url)
    return f"{parsed.scheme}://{parsed.netloc}/daw/"


def _set_viewport_and_theme(cdp: Any, width: int, height: int, theme: str = "light") -> None:
    is_mobile = width <= 600
    with contextlib.suppress(Exception):
        cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 2 if is_mobile else 1, "mobile": is_mobile},
        )
    with contextlib.suppress(Exception):
        cdp.send(
            "Emulation.setEmulatedMedia",
            {"features": [{"name": "prefers-color-scheme", "value": "dark" if theme == "dark" else "light"}]},
        )


def _wait_ready(cdp: Any, selector: str = "#app", timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if cdp.evaluate(f"!!document.querySelector({json.dumps(selector)})"):
                return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


def _audit_live_step(
    cdp: Any,
    *,
    pack: str,
    step: str,
    url: str,
    viewport: tuple[int, int],
    theme: str,
    out_dir: Path,
    action_js: str | None = None,
    probe_action: str | None = None,
    capture_hf: bool = False,
    settle_s: float = 0.12,
    notes: str = "",
) -> HuntStepResult:
    """Execute an optional action, capture screenshot/filmstrip, and run full 10-domain audit."""
    step_dir = out_dir / "hunt" / pack / step
    step_dir.mkdir(parents=True, exist_ok=True)

    install_perf_observers(cdp)
    reset_perf_observers(cdp)
    install_runtime_hooks(cdp)
    reset_runtime_hooks(cdp)
    if hasattr(cdp, "exceptions") and isinstance(cdp.exceptions, list):
        cdp.exceptions.clear()
    if hasattr(cdp, "console_errors") and isinstance(cdp.console_errors, list):
        cdp.console_errors.clear()

    hf_data: dict[str, Any] = {}
    pixel_diffs: list[dict[str, Any]] = []
    filmstrip_rel: str | None = None

    if capture_hf:
        before_png = cdp.screenshot_png()
        start_hf_recorder(cdp)

        def _do() -> None:
            if action_js:
                cdp.evaluate(action_js)
            mark_hf_post_inject(cdp)
            if probe_action:
                mark_hf_probe_start(cdp, probe_action)
                cdp.evaluate(f"document.querySelector({json.dumps(probe_action)})?.click()")

        fs = capture_filmstrip(
            cdp,
            step_dir,
            frame0_png=before_png,
            offsets_ms=(0, 60, 180, 320, 480, 640) if settle_s > 0.02 else (0, 1, 2, 3, 4, 5),
            action_fn=_do,
        )
        shot_png = fs["last_frame_png"]
        hf_data = stop_hf_recorder(cdp)
        pixel_diffs = list(fs.get("pixel_diffs") or [])
        filmstrip_rel = str(step_dir / "filmstrip.png")
        (step_dir / "hf_telemetry.json").write_text(
            json.dumps({"hf_data": hf_data, "pixel_diffs": pixel_diffs}, indent=2) + "\n",
            encoding="utf-8",
        )
    else:
        if action_js:
            cdp.evaluate(action_js)
        if probe_action:
            cdp.evaluate(f"document.querySelector({json.dumps(probe_action)})?.click()")
        if settle_s > 0:
            time.sleep(settle_s)
        shot_png = cdp.screenshot_png()

    shot_path = step_dir / "screenshot.png"
    shot_path.write_bytes(shot_png)

    snapshot = run_taxonomy_probe(cdp)
    runtime_data = collect_runtime_data(cdp)
    perf_metrics = collect_perf_metrics(cdp)
    cdp_exc = list(getattr(cdp, "exceptions", []) or [])
    cdp_cerr = list(getattr(cdp, "console_errors", []) or [])

    audit = evaluate_taxonomy(
        snapshot,
        runtime_data=runtime_data,
        hf_data=hf_data if capture_hf else None,
        perf=perf_metrics,
        state=step,
        probe_action=probe_action,
        pixel_diffs=pixel_diffs if capture_hf else None,
        cdp_exceptions=cdp_exc,
        cdp_console_errors=cdp_cerr,
    )

    (step_dir / "taxonomy_audit.json").write_text(
        json.dumps({"pack": pack, "step": step, "snapshot": snapshot, "taxonomy_audit": audit.to_dict()}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    (step_dir / "metrics.json").write_text(
        json.dumps(
            {
                "pack": pack,
                "step": step,
                "viewport": {"width": viewport[0], "height": viewport[1]},
                "perf": perf_metrics,
                "runtime_data": runtime_data,
                "exceptions": cdp_exc[:10],
                "console_errors": cdp_cerr[:10],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    return HuntStepResult(
        pack=pack,
        step=step,
        url=url,
        viewport=viewport,
        theme=theme,
        screenshot_path=str(shot_path),
        filmstrip_path=filmstrip_rel,
        oracle_score=audit.score,
        findings=[f.to_dict() for f in audit.findings],
        notes=notes,
    )


def _run_pack_mobile_light(cdp: Any, base_url: str, out_dir: Path, settle_s: float) -> list[HuntStepResult]:
    vp = (430, 932)
    _set_viewport_and_theme(cdp, *vp, theme="light")
    cdp.navigate(base_url)
    _wait_ready(cdp, "#app")
    if settle_s > 0:
        time.sleep(settle_s)
    cdp.evaluate('document.documentElement.setAttribute("data-theme", "light")')

    steps: list[tuple[str, str | None, str | None, bool, str]] = [
        ("01_idle", None, None, False, "Initial mobile light chat view"),
        (
            "02_composer_typed",
            '(() => { const i = document.getElementById("in"); if (i) { i.value = "lower hats 2 dB"; i.dispatchEvent(new Event("input", {bubbles:true})); } return true; })()',
            None,
            False,
            "Composer filled with prompt",
        ),
        ("03_versions_modal", None, "#shelf", True, "Open Versions sheet via #shelf"),
        ("04_close_versions", 'document.getElementById("vclose")?.click()', None, False, "Close Versions sheet"),
        ("05_new_song_modal", None, "#new-btn", True, "Open New Song sheet via #new-btn"),
        ("06_close_new_song", 'document.getElementById("nclose")?.click()', None, False, "Close New Song sheet"),
        ("07_reference_modal", None, "#ref-btn", True, "Open Reference sheet via #ref-btn"),
        ("08_close_reference", 'document.getElementById("rclose")?.click()', None, False, "Close Reference sheet"),
        ("09_options_modal", None, "#opts-btn", True, "Open Options & aliases sheet via #opts-btn"),
        ("10_close_options", 'document.getElementById("oclose")?.click()', None, False, "Close Options sheet"),
        ("11_song_tab", None, "#tab-whole", True, "Switch to Song timeline tab"),
        (
            "12_clip_dialog",
            '(() => { const c = document.querySelector("#tlrows .rg, #tlrows .clip"); if (c) c.click(); return !!c; })()',
            None,
            False,
            "Open first clip inspector if present",
        ),
    ]
    results: list[HuntStepResult] = []
    for name, act, probe, hf, note in steps:
        results.append(
            _audit_live_step(
                cdp,
                pack="mobile_light_walk",
                step=name,
                url=base_url,
                viewport=vp,
                theme="light",
                out_dir=out_dir,
                action_js=act,
                probe_action=probe,
                capture_hf=hf,
                settle_s=settle_s,
                notes=note,
            )
        )
    return results


def _run_pack_mobile_dark(cdp: Any, base_url: str, out_dir: Path, settle_s: float) -> list[HuntStepResult]:
    vp = (430, 932)
    _set_viewport_and_theme(cdp, *vp, theme="dark")
    cdp.navigate(base_url)
    _wait_ready(cdp, "#app")
    if settle_s > 0:
        time.sleep(settle_s)
    cdp.evaluate('document.documentElement.setAttribute("data-theme", "dark")')

    steps = [
        ("01_dark_idle", None, None, "Dark mode mobile idle"),
        ("02_dark_versions", 'document.getElementById("shelf")?.click()', None, "Dark mode Versions modal"),
        (
            "03_dark_options",
            'document.getElementById("vclose")?.click(); document.getElementById("opts-btn")?.click()',
            None,
            "Dark mode Options modal",
        ),
        (
            "04_dark_reference",
            'document.getElementById("oclose")?.click(); document.getElementById("ref-btn")?.click()',
            None,
            "Dark mode Reference modal",
        ),
        (
            "05_dark_song_tab",
            'document.getElementById("rclose")?.click(); document.getElementById("tab-whole")?.click()',
            None,
            "Dark mode Song tab",
        ),
    ]
    return [
        _audit_live_step(
            cdp,
            pack="mobile_dark_walk",
            step=name,
            url=base_url,
            viewport=vp,
            theme="dark",
            out_dir=out_dir,
            action_js=act,
            probe_action=probe,
            settle_s=settle_s,
            notes=note,
        )
        for name, act, probe, note in steps
    ]


def _run_pack_desktop_wide(cdp: Any, base_url: str, out_dir: Path, settle_s: float) -> list[HuntStepResult]:
    vp = (1280, 800)
    _set_viewport_and_theme(cdp, *vp, theme="light")
    cdp.navigate(base_url)
    _wait_ready(cdp, "#app")
    if settle_s > 0:
        time.sleep(settle_s)
    cdp.evaluate('document.documentElement.setAttribute("data-theme", "light")')

    steps = [
        ("01_desktop_idle", None, "Desktop 1280x800 idle chat"),
        ("02_desktop_options", 'document.getElementById("opts-btn")?.click()', "Desktop Options & ontology modal"),
        (
            "03_desktop_versions",
            'document.getElementById("oclose")?.click(); document.getElementById("shelf")?.click()',
            "Desktop Versions modal",
        ),
        (
            "04_desktop_song_tab",
            'document.getElementById("vclose")?.click(); document.getElementById("tab-whole")?.click()',
            "Desktop Song tab",
        ),
    ]
    return [
        _audit_live_step(
            cdp,
            pack="desktop_wide_walk",
            step=name,
            url=base_url,
            viewport=vp,
            theme="light",
            out_dir=out_dir,
            action_js=act,
            settle_s=settle_s,
            notes=note,
        )
        for name, act, note in steps
    ]


def _run_pack_keyboard_a11y(cdp: Any, base_url: str, out_dir: Path, settle_s: float) -> list[HuntStepResult]:
    vp = (430, 932)
    _set_viewport_and_theme(cdp, *vp, theme="light")
    cdp.navigate(base_url)
    _wait_ready(cdp, "#app")
    if settle_s > 0:
        time.sleep(settle_s)

    results: list[HuntStepResult] = []
    # Step 1: Focus composer & inspect focus ring + ARIA
    results.append(
        _audit_live_step(
            cdp,
            pack="keyboard_a11y_hound",
            step="01_focus_composer",
            url=base_url,
            viewport=vp,
            theme="light",
            out_dir=out_dir,
            action_js='document.getElementById("in")?.focus({preventScroll:true})',
            settle_s=settle_s,
            notes="Keyboard focus ring & ARIA audit on composer",
        )
    )
    # Step 2: ArrowRight on tabs switches to Song tab
    results.append(
        _audit_live_step(
            cdp,
            pack="keyboard_a11y_hound",
            step="02_tab_arrow_switch",
            url=base_url,
            viewport=vp,
            theme="light",
            out_dir=out_dir,
            action_js='(() => { const t = document.getElementById("tab-chat"); if (t) { t.focus(); t.dispatchEvent(new KeyboardEvent("keydown", {key:"ArrowRight", bubbles:true})); } return true; })()',
            settle_s=settle_s,
            notes="Keyboard ArrowRight tab navigation",
        )
    )
    # Step 3..6: Open each modal and test real Escape dismissal
    for idx, (btn_id, dlg_id) in enumerate(
        [("shelf", "versions"), ("new-btn", "newsong"), ("ref-btn", "reference"), ("opts-btn", "options")],
        start=3,
    ):
        cdp.evaluate(f"document.getElementById({json.dumps(btn_id)})?.click()")
        if settle_s > 0:
            time.sleep(settle_s)
        step_res = _audit_live_step(
            cdp,
            pack="keyboard_a11y_hound",
            step=f"{idx:02d}_modal_{dlg_id}_a11y",
            url=base_url,
            viewport=vp,
            theme="light",
            out_dir=out_dir,
            settle_s=settle_s,
            notes=f"Modal ARIA & Escape check for #{dlg_id}",
        )
        # Dispatch real Escape key and check dialog closes
        if hasattr(cdp, "dispatch_key"):
            with contextlib.suppress(Exception):
                cdp.dispatch_key("Escape")
        if settle_s > 0:
            time.sleep(min(0.1, settle_s))
        still_open = bool(cdp.evaluate(f"!!document.getElementById({json.dumps(dlg_id)})?.open"))
        if still_open:
            step_res.findings.append(
                {
                    "domain": "accessibility_wcag",
                    "category": "dialog_missing_escape_close",
                    "severity": "high",
                    "standard_ref": "WCAG 2.2 SC 2.1.2 / Nielsen H3",
                    "selector": f"dialog#{dlg_id}",
                    "message": f"Dialog #{dlg_id} remained open after real Escape key dispatch",
                    "details": {"dialog_id": dlg_id},
                }
            )
            cdp.evaluate(f"document.getElementById({json.dumps(dlg_id)})?.close()")
        results.append(step_res)

    return results


def _run_pack_form_edge(cdp: Any, base_url: str, out_dir: Path, settle_s: float) -> list[HuntStepResult]:
    vp = (430, 932)
    _set_viewport_and_theme(cdp, *vp, theme="light")
    cdp.navigate(base_url)
    _wait_ready(cdp, "#app")
    if settle_s > 0:
        time.sleep(settle_s)

    long_name = "A" * 80
    steps = [
        (
            "01_newsong_extreme_80char",
            f'(() => {{ document.getElementById("new-btn")?.click(); const n = document.getElementById("nname"); if (n) n.value = {json.dumps(long_name)}; return true; }})()',
            "New song modal with 80-char name",
        ),
        (
            "02_newsong_out_of_range_bpm",
            '(() => { const t = document.getElementById("ntempo"); const b = document.getElementById("nbars"); if (t) t.value = "999"; if (b) b.value = "0"; return true; })()',
            "New song modal with out-of-range BPM=999 and Bars=0",
        ),
        (
            "03_reference_invalid_path_recovery",
            '(() => { document.getElementById("nclose")?.click(); document.getElementById("ref-btn")?.click(); const r = document.getElementById("rpath"); if (r) r.value = "/nonexistent/qa_probe_ref_file.wav"; return true; })()',
            "Reference modal with non-existent path entered",
        ),
        (
            "04_options_special_char_alias",
            '(() => { document.getElementById("rclose")?.click(); document.getElementById("opts-btn")?.click(); const a = document.getElementById("aalias"); const t = document.getElementById("atarget"); if (a) a.value = "hi-hat <1> & \\"tsss\\""; if (t) t.value = "Hat Offbeat"; return true; })()',
            "Options modal with special characters in alias input",
        ),
    ]
    return [
        _audit_live_step(
            cdp,
            pack="form_edge_hound",
            step=name,
            url=base_url,
            viewport=vp,
            theme="light",
            out_dir=out_dir,
            action_js=act,
            settle_s=settle_s,
            notes=note,
        )
        for name, act, note in steps
    ]


def _run_pack_fault_resilience(cdp: Any, base_url: str, out_dir: Path, settle_s: float) -> list[HuntStepResult]:
    vp = (430, 932)
    _set_viewport_and_theme(cdp, *vp, theme="light")
    cdp.navigate(base_url)
    _wait_ready(cdp, "#app")
    if settle_s > 0:
        time.sleep(settle_s)

    def _wrap_fetch_fault(substr: str, mode: str) -> str:
        return (
            "(() => {"
            "const prev = window.fetch.bind(window);"
            "window.__zpktFaultRestore = () => { window.fetch = prev; };"
            "window.fetch = function(input, init) {"
            '  const url = typeof input === "string" ? input : (input && input.url ? String(input.url) : "");'
            f"  if (url.includes({json.dumps(substr)})) {{"
            + (
                '    return Promise.resolve(new Response(JSON.stringify({error: "Internal server error (simulated 500)"}), {status: 500, headers: {"Content-Type": "application/json"}}));'
                if mode == "500"
                else '    return Promise.resolve(new Response("Service Unavailable", {status: 503, headers: {"Content-Type": "text/plain"}}));'
                if mode == "503"
                else '    return Promise.resolve(new Response("{not-valid-json", {status: 200, headers: {"Content-Type": "application/json"}}));'
                if mode == "bad_json"
                else '    return Promise.reject(new TypeError("Failed to fetch"));'
            )
            + "  }"
            "  return prev(input, init);"
            "};"
            "return true;"
            "})()"
        )

    scenarios = [
        (
            "01_versions_http_500",
            "/versions",
            "500",
            'document.getElementById("shelf")?.click()',
            "HTTP 500 on /daw/chat/versions",
        ),
        (
            "02_options_http_503",
            "/options",
            "503",
            'document.getElementById("vclose")?.click(); document.getElementById("opts-btn")?.click()',
            "HTTP 503 on /daw/chat/options",
        ),
        (
            "03_reference_malformed_json",
            "/reference",
            "bad_json",
            'document.getElementById("oclose")?.click(); document.getElementById("ref-btn")?.click()',
            "Malformed JSON on /daw/chat/reference",
        ),
        (
            "04_newsong_network_drop",
            "/new",
            "net_drop",
            'document.getElementById("rclose")?.click(); document.getElementById("new-btn")?.click(); document.getElementById("nname").value = "Probe Fault Song"; document.getElementById("nform").requestSubmit()',
            "Network drop on /daw/chat/new",
        ),
    ]
    results: list[HuntStepResult] = []
    for step_name, url_sub, mode, trigger_js, note in scenarios:
        res = _audit_live_step(
            cdp,
            pack="fault_resilience_hound",
            step=step_name,
            url=base_url,
            viewport=vp,
            theme="light",
            out_dir=out_dir,
            action_js=_wrap_fetch_fault(url_sub, mode) + ";" + trigger_js,
            settle_s=max(0.15, settle_s),
            notes=note,
        )
        cdp.evaluate(
            "if (window.__zpktFaultRestore) { window.__zpktFaultRestore(); delete window.__zpktFaultRestore; }"
        )
        results.append(res)
    return results


def _run_pack_daw_page(cdp: Any, base_url: str, out_dir: Path, settle_s: float) -> list[HuntStepResult]:
    daw_url = _derive_daw_root_url(base_url)
    results: list[HuntStepResult] = []
    for step_name, vp, note in [
        ("01_daw_mobile_430", (430, 932), "/daw/ status page on mobile 430x932"),
        ("02_daw_desktop_1280", (1280, 800), "/daw/ status page on desktop 1280x800"),
    ]:
        _set_viewport_and_theme(cdp, *vp, theme="light")
        cdp.navigate(daw_url)
        _wait_ready(cdp, "body", timeout=6.0)
        if settle_s > 0:
            time.sleep(settle_s)
        results.append(
            _audit_live_step(
                cdp,
                pack="daw_page_hound",
                step=step_name,
                url=daw_url,
                viewport=vp,
                theme="light",
                out_dir=out_dir,
                settle_s=settle_s,
                notes=note,
            )
        )
    return results


_PACK_RUNNERS: dict[str, Callable[[Any, str, Path, float], list[HuntStepResult]]] = {
    "mobile_light_walk": _run_pack_mobile_light,
    "mobile_dark_walk": _run_pack_mobile_dark,
    "desktop_wide_walk": _run_pack_desktop_wide,
    "keyboard_a11y_hound": _run_pack_keyboard_a11y,
    "form_edge_hound": _run_pack_form_edge,
    "fault_resilience_hound": _run_pack_fault_resilience,
    "daw_page_hound": _run_pack_daw_page,
}


def triage_hunt_step(
    step: HuntStepResult,
    *,
    models: Sequence[str],
    api_key: str,
    budget: BudgetGuard,
    dry_run: bool = False,
    caller: Callable[..., dict[str, Any]] = call_openrouter,
) -> dict[str, Any]:
    """Run OpenRouter vision/reasoning triage on a hunt step to confirm genuine bugs vs benign UI."""
    if not models or not budget.can_spend():
        return {"verdict": "deterministic_only", "models": {}}

    shot_path = Path(step.screenshot_path)
    step_dir = shot_path.parent
    audit_path = step_dir / "taxonomy_audit.json"
    metrics_path = step_dir / "metrics.json"
    hf_path = step_dir / "hf_telemetry.json"
    tax_audit = json.loads(audit_path.read_text(encoding="utf-8")) if audit_path.is_file() else {}
    metrics = json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.is_file() else {}
    hf_raw = json.loads(hf_path.read_text(encoding="utf-8")) if hf_path.is_file() else None
    summary = summarize_taxonomy_packet(tax_audit, metrics, hf_raw, include_oracle_findings=True)

    user_parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"Live Hunt Step: pack={step.pack}, step={step.step}, url={step.url}, "
                f"viewport={step.viewport[0]}x{step.viewport[1]}, theme={step.theme}, notes={step.notes}\n\n"
                "Telemetry & Deterministic Findings:\n```json\n" + json.dumps(summary, indent=2) + "\n```"
            ),
        }
    ]
    if shot_path.is_file():
        user_parts.append({"type": "image_url", "image_url": {"url": _encode_png_data_url(shot_path)}})
    messages = [
        {"role": "system", "content": HUNT_TRIAGE_SYSTEM_PROMPT},
        {"role": "user", "content": user_parts},
    ]

    model_votes: dict[str, dict[str, Any]] = {}
    for model in models:
        if not budget.can_spend():
            break
        if dry_run:
            model_votes[model] = {
                "verdict": "confirmed_bug" if step.findings else "benign",
                "domain": step.findings[0]["domain"] if step.findings else "clean",
                "category": step.findings[0]["category"] if step.findings else "clean",
                "severity": step.findings[0]["severity"] if step.findings else "none",
                "confidence": 1.0,
                "rationale": "dry-run triage",
            }
            continue
        try:
            resp = caller(api_key=api_key, model=model, messages=messages)
            usage = resp.get("usage") or {}
            cost = estimate_cost_usd(
                model,
                int(usage.get("prompt_tokens") or 0),
                int(usage.get("completion_tokens") or 0),
                float(usage["cost"]) if isinstance(usage.get("cost"), (int, float)) else None,
            )
            budget.record(cost)
            choices = resp.get("choices") or []
            content = str((choices[0].get("message") or {}).get("content") or "") if choices else ""
            model_votes[model] = parse_triage_response(content)
        except Exception as exc:
            model_votes[model] = {
                "verdict": "error",
                "domain": "clean",
                "category": "request_error",
                "severity": "none",
                "confidence": 0.0,
                "rationale": sanitize_secret(str(exc), api_key)[:200],
            }

    confirmed = sum(1 for v in model_votes.values() if v.get("verdict") == "confirmed_bug")
    benign = sum(1 for v in model_votes.values() if v.get("verdict") == "benign")
    final_verdict = (
        "confirmed_bug" if confirmed > 0 and confirmed >= benign else ("benign" if benign > 0 else "deterministic_only")
    )
    return {"verdict": final_verdict, "models": model_votes}


def deduplicate_hunt_findings(steps: Sequence[HuntStepResult]) -> list[dict[str, Any]]:
    """Deduplicate findings across hunting packs by (domain, category, selector)."""
    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    sev_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1, "none": 0}
    for st in steps:
        triage_verdict = (st.triage or {}).get("verdict", "deterministic_only")
        for f in st.findings:
            key = (str(f.get("domain", "")), str(f.get("category", "")), str(f.get("selector", "")))
            loc = f"{st.pack}/{st.step}"
            if key not in grouped:
                grouped[key] = {
                    "domain": key[0],
                    "category": key[1],
                    "selector": key[2],
                    "severity": str(f.get("severity", "medium")),
                    "standard_ref": str(f.get("standard_ref", "")),
                    "message": str(f.get("message", "")),
                    "occurrences": [loc],
                    "triage_verdict": triage_verdict,
                    "screenshot_path": st.screenshot_path,
                }
            else:
                rec = grouped[key]
                if loc not in rec["occurrences"]:
                    rec["occurrences"].append(loc)
                if sev_rank.get(str(f.get("severity", "low")), 0) > sev_rank.get(rec["severity"], 0):
                    rec["severity"] = str(f.get("severity"))
                if triage_verdict == "confirmed_bug":
                    rec["triage_verdict"] = "confirmed_bug"

    return sorted(
        grouped.values(),
        key=lambda r: (-sev_rank.get(r["severity"], 0), r["domain"], r["category"], r["selector"]),
    )


def format_hunt_markdown(report: dict[str, Any]) -> str:
    """Render a clean Markdown report of autonomous live bug hunting results."""
    lines: list[str] = [
        "# Autonomous Multi-Modal Bug Hound Report",
        "",
        f"- **Generated:** {report.get('generated_at', '')}",
        f"- **Target URL:** `{report.get('base_url', '')}`",
        f"- **Packs Run:** {', '.join(f'`{p}`' for p in report.get('packs', []))}",
        f"- **Total Steps Audited:** {report.get('step_count', 0)}",
        f"- **Unique Findings:** {len(report.get('deduplicated_findings', []))}",
        f"- **Vision Triage Spend:** ${report.get('total_spend_usd', 0.0):.4f} / ${report.get('max_dollars', 3.0):.2f} cap",
        "",
        "## Findings by Domain",
        "",
        "| Domain | Title | Unique Findings |",
        "|---|---|---:|",
    ]
    by_dom = report.get("counts_by_domain") or {}
    for dom in DOMAIN_ORDER:
        lines.append(f"| `{dom}` | {TAXONOMY_DOMAINS[dom]['title']} | {by_dom.get(dom, 0)} |")

    dedup = report.get("deduplicated_findings") or []
    lines.extend(["", "## Deduplicated Findings", ""])
    if not dedup:
        lines.append("_Zero defects detected across all hunting packs._")
    else:
        lines.append("| Severity | Domain | Category | Selector | Triage | Message | Seen In |")
        lines.append("|---|---|---|---|---|---|---|")
        for f in dedup:
            seen = ", ".join(f["occurrences"][:3])
            if len(f["occurrences"]) > 3:
                seen += f" (+{len(f['occurrences']) - 3})"
            lines.append(
                f"| **{f['severity']}** | `{f['domain']}` | `{f['category']}` | `{f['selector']}` | "
                f"`{f['triage_verdict']}` | {f['message']} | {seen} |"
            )

    return "\n".join(lines) + "\n"


def run_hunt_mode(
    *,
    base_url: str,
    out_dir: Path,
    cdp: Any | None = None,
    cdp_port: int = 9222,
    packs: Sequence[str] = HUNT_PACK_NAMES,
    models: Sequence[str] = DEFAULT_HOUND_MODELS,
    api_key: str = "",
    max_dollars: float = 3.0,
    no_vision: bool = False,
    dry_run: bool = False,
    settle_s: float = 0.12,
    caller: Callable[..., dict[str, Any]] = call_openrouter,
) -> dict[str, Any]:
    """Run autonomous hunting packs on the live app and write hound_report.json + hound_report.md."""
    own_cdp = False
    if cdp is None:
        from cdp import CDPClient

        cdp = CDPClient(port=cdp_port)
        own_cdp = True

    selected_packs = [p for p in packs if p in _PACK_RUNNERS]
    budget = BudgetGuard(max_dollars=max_dollars, dry_run=dry_run)
    all_steps: list[HuntStepResult] = []
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        for pack in selected_packs:
            runner = _PACK_RUNNERS[pack]
            pack_steps = runner(cdp, base_url, out_dir, settle_s)
            for st in pack_steps:
                if not no_vision and models and (st.findings or st.step.startswith("01_")):
                    st.triage = triage_hunt_step(
                        st,
                        models=models,
                        api_key=api_key,
                        budget=budget,
                        dry_run=dry_run,
                        caller=caller,
                    )
                all_steps.append(st)
    finally:
        if own_cdp:
            cdp.close()

    dedup = deduplicate_hunt_findings(all_steps)
    counts_by_domain: dict[str, int] = {d: 0 for d in DOMAIN_ORDER}
    for f in dedup:
        dom = f["domain"]
        if dom in counts_by_domain:
            counts_by_domain[dom] += 1

    report = {
        "mode": "hunt",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_url": base_url,
        "packs": selected_packs,
        "step_count": len(all_steps),
        "unique_finding_count": len(dedup),
        "counts_by_domain": counts_by_domain,
        "max_dollars": max_dollars,
        "total_spend_usd": budget.total_spend,
        "budget_exhausted": budget.exhausted,
        "dry_run": dry_run,
        "deduplicated_findings": dedup,
        "steps": [s.to_dict() for s in all_steps],
    }
    (out_dir / "hound_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out_dir / "hound_report.md").write_text(format_hunt_markdown(report), encoding="utf-8")
    return report


# ---- CLI Entry Point -----------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Autonomous Multi-Modal Bug Hound & 10-Domain Benchmark Runner.",
    )
    parser.add_argument("--mode", choices=["benchmark", "hunt"], required=True, help="Run benchmark or live hunt")
    parser.add_argument("--out-dir", type=Path, required=True, help="Directory for output reports")
    parser.add_argument("--packets-dir", type=Path, default=None, help="Captured packets directory (benchmark mode)")
    parser.add_argument(
        "--base-url", default="http://127.0.0.1:8787/daw/chat", help="Target live /daw/chat URL (hunt mode)"
    )
    parser.add_argument("--cdp-port", type=int, default=9222, help="Chromium remote debugging port (hunt mode)")
    parser.add_argument("--packs", default=",".join(HUNT_PACK_NAMES), help="Comma-separated hunt packs")
    parser.add_argument("--models", default=",".join(DEFAULT_HOUND_MODELS), help="Comma-separated OpenRouter model IDs")
    parser.add_argument("--key-file", type=Path, default=Path("~/openrouter.txt"), help="OpenRouter API key path")
    parser.add_argument("--max-dollars", type=float, default=3.0, help="Hard USD budget ceiling")
    parser.add_argument("--limit", type=int, default=None, help="Max packets to evaluate (benchmark mode)")
    parser.add_argument("--concurrency", type=int, default=2, help="Parallel OpenRouter requests")
    parser.add_argument("--hybrid", action="store_true", help="Include deterministic findings in judge prompt")
    parser.add_argument(
        "--ensemble",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Compute ensemble majority votes across evaluators (default: True)",
    )
    parser.add_argument("--deterministic-only", action="store_true", help="Skip OpenRouter API calls in benchmark mode")
    parser.add_argument("--no-vision", action="store_true", help="Skip OpenRouter vision triage in hunt mode")
    parser.add_argument("--dry-run", action="store_true", help="Dry-run without live OpenRouter API calls")
    args = parser.parse_args(argv)

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    needs_key = (
        not args.dry_run
        and bool(models)
        and ((args.mode == "benchmark" and not args.deterministic_only) or (args.mode == "hunt" and not args.no_vision))
    )
    api_key = read_api_key(args.key_file) if needs_key else ""

    if args.mode == "benchmark":
        if args.packets_dir is None:
            print("--packets-dir is required in --mode benchmark", file=sys.stderr)
            return 2
        report = run_benchmark_mode(
            packets_dir=args.packets_dir,
            out_dir=args.out_dir,
            models=models,
            api_key=api_key,
            max_dollars=args.max_dollars,
            limit=args.limit,
            dry_run=args.dry_run,
            concurrency=args.concurrency,
            include_oracle_findings=args.hybrid,
            use_ensemble=args.ensemble,
            deterministic_only=args.deterministic_only,
        )
        det = report["evaluators"].get("taxonomy_oracles") or {}
        print(
            f"[benchmark] packets={report['scenario_count']} "
            f"oracles_F1={det.get('f1', 0.0):.3f} FPR={det.get('false_positive_rate', 0.0):.3f} "
            f"spend=${report['total_spend_usd']:.4f}"
        )
        return 0

    packs = [p.strip() for p in args.packs.split(",") if p.strip()]
    report = run_hunt_mode(
        base_url=args.base_url,
        out_dir=args.out_dir,
        cdp_port=args.cdp_port,
        packs=packs,
        models=models,
        api_key=api_key,
        max_dollars=args.max_dollars,
        no_vision=args.no_vision,
        dry_run=args.dry_run,
    )
    print(
        f"[hunt] packs={len(report['packs'])} steps={report['step_count']} "
        f"unique_findings={report['unique_finding_count']} spend=${report['total_spend_usd']:.4f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
