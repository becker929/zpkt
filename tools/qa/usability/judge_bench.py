#!/usr/bin/env python3
"""Pure-stdlib OpenRouter multi-modal judge benchmark for the 120-scenario usability suite.

Security & hygiene guarantees:
  - Reads OpenRouter API key from `--key-file` (default: ~/openrouter.txt); NEVER prints,
    logs, or writes the key to stdout, stderr, exceptions, or report files.
  - Enforces a hard dollar budget cap (`--max-dollars`, default 3.0) checked before every request.
  - Zero ground-truth leakage: prompt construction strictly reads only `before.png`, `after.png`,
    `metrics.json`, and factual telemetry from `dom_audit.json` — never `ground_truth.json`.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import json
import math
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
if str(USABILITY_DIR) not in sys.path:
    sys.path.insert(0, str(USABILITY_DIR))

from hf_telemetry import format_hf_summary  # noqa: E402
from jank_scenarios import JANK_CATEGORIES  # noqa: E402

OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

DEFAULT_MODELS: tuple[str, ...] = (
    "google/gemini-2.5-flash",
    "anthropic/claude-sonnet-4",
    "qwen/qwen2.5-vl-72b-instruct",
    "openai/gpt-4o-mini",
)

# Conservative fallback USD pricing per 1M tokens (input, output) when OpenRouter omits usage.cost
MODEL_PRICING_PER_M: dict[str, tuple[float, float]] = {
    "google/gemini-2.5-flash": (0.15, 0.60),
    "google/gemini-2.0-flash-001": (0.10, 0.40),
    "anthropic/claude-sonnet-4": (3.00, 15.00),
    "anthropic/claude-3.5-sonnet": (3.00, 15.00),
    "qwen/qwen2.5-vl-72b-instruct": (0.40, 0.40),
    "openai/gpt-4o-mini": (0.15, 0.60),
    "openai/gpt-4o": (2.50, 10.00),
}
DEFAULT_FALLBACK_PRICING: tuple[float, float] = (1.00, 3.00)

ALLOWED_CATEGORIES: tuple[str, ...] = (*JANK_CATEGORIES, "clean")

SYSTEM_PROMPT = (
    "You are a mobile web usability & visual QA judge auditing a 430x932 mobile DAW chat interface (/daw/chat). "
    "You are given two screenshots (before and after an interaction or state render) plus factual DOM geometry "
    "and performance metrics. Decide whether the AFTER state exhibits a genuine usability defect ('jank') or "
    "is clean and usable ('good').\n\n"
    "Allowed category values:\n"
    + ", ".join(ALLOWED_CATEGORIES)
    + "\n\nRespond ONLY with a single JSON object with keys:\n"
    '{"verdict": "jank" | "good", "category": "<one allowed category>", '
    '"severity": "critical" | "high" | "medium" | "low" | "none", '
    '"description": "<one concise sentence describing the defect or confirming clean UI>"}'
)


SYSTEM_PROMPT_HF = (
    "You are a mobile web usability & visual QA judge auditing a 430x932 mobile DAW chat interface (/daw/chat). "
    "You are given a compact 6-frame action contact sheet (3x2 grid ordered left-to-right, top-to-bottom across "
    "time from t=0ms before action through ~880ms after action — or before/after screenshots if no filmstrip is "
    "present) PLUS factual DOM geometry, performance metrics, and high-frequency temporal telemetry "
    "(60Hz frame-pacing freezes, click-to-effect causality, playhead trajectory/velocity/bounds/duplicates, "
    "anchor Y-jumps/CLS, busy-spinner stagnation, and per-frame pixel diffs).\n\n"
    "Use BOTH the visual frames AND the high-frequency temporal telemetry to catch visual AND temporal bugs "
    "(such as unresponsive_control when a click causes 0 DOM/fetch/state/pixel change, main_thread_stall when "
    "max_freeze_ms>=150 or stall_bursts>=1, stuck_playhead when playing with <1px motion/hidden/out-of-bounds/"
    "duplicate playhead, layout_shift_cls when anchors jump >=8px or CLS>=0.1, stuck_loading when busy spinners "
    "stagnate >=400ms, and stale_state). Do NOT flag clean, stable, responsive states.\n\n"
    "Allowed category values:\n"
    + ", ".join(ALLOWED_CATEGORIES)
    + "\n\nRespond ONLY with a single JSON object with keys:\n"
    '{"verdict": "jank" | "good", "category": "<one allowed category>", '
    '"severity": "critical" | "high" | "medium" | "low" | "none", '
    '"description": "<one concise sentence describing the defect or confirming clean UI>"}'
)


@dataclass
class JudgePrediction:
    """Single model evaluation result for one scenario."""

    scenario_id: str
    model: str
    verdict: str  # "jank" | "good" | "error"
    category: str
    severity: str
    description: str
    latency_ms: float
    cost_usd: float
    prompt_tokens: int
    completion_tokens: int
    parse_error: bool = False
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def read_api_key(key_file: Path) -> str:
    """Load OpenRouter API key from disk without ever logging or exposing it."""
    path = key_file.expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"OpenRouter key file not found: {path}")
    key = path.read_text(encoding="utf-8").strip().splitlines()[0].strip()
    if not key:
        raise ValueError(f"OpenRouter key file is empty: {path}")
    return key


def sanitize_secret(text: str, secret: str) -> str:
    """Ensure API keys never appear in error strings or saved logs."""
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


def estimate_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    reported_cost: float | None = None,
) -> float:
    """Return USD cost using reported OpenRouter cost if present, else fallback token pricing."""
    if reported_cost is not None and not math.isnan(reported_cost) and reported_cost >= 0.0:
        return float(reported_cost)
    in_rate, out_rate = MODEL_PRICING_PER_M.get(model, DEFAULT_FALLBACK_PRICING)
    return (prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000.0


def _encode_png_data_url(path: Path) -> str:
    raw = path.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:image/png;base64,{b64}"


def summarize_packet_telemetry(dom_audit: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    """Extract compact, factual DOM & perf observations for the vision judge (NO ground truth)."""
    snap = dom_audit.get("snapshot") or {}
    viewport = snap.get("viewport") or {}
    interactive = snap.get("interactive") or []
    small_targets = [
        {
            "selector": el.get("selector"),
            "width": (el.get("rect") or {}).get("width"),
            "height": (el.get("rect") or {}).get("height"),
            "text": el.get("text", ""),
        }
        for el in interactive
        if float((el.get("rect") or {}).get("width", 999)) < 44.0
        or float((el.get("rect") or {}).get("height", 999)) < 44.0
    ][:15]
    truncated_texts = [
        {
            "selector": t.get("selector"),
            "text": t.get("text", "")[:40],
            "scroll_width": t.get("scroll_width"),
            "client_width": t.get("client_width"),
        }
        for t in (snap.get("text_elements") or [])
        if t.get("truncated")
    ][:10]
    low_opacity_texts = [
        {
            "selector": t.get("selector"),
            "text": t.get("text", "")[:40],
            "color": t.get("color"),
            "background_color": t.get("background_color"),
            "opacity": t.get("opacity"),
        }
        for t in (snap.get("text_elements") or [])
        if float(t.get("opacity", 1.0)) < 0.25 or t.get("color") == t.get("background_color")
    ][:10]

    perf = metrics.get("perf") or {}
    return {
        "ui_state": metrics.get("state") or dom_audit.get("state") or "unknown",
        "viewport": viewport,
        "theme": snap.get("theme"),
        "header": snap.get("header"),
        "interactive_count": len(interactive),
        "small_tap_targets_under_44px": small_targets,
        "overflow_elements": (snap.get("overflow_elements") or [])[:10],
        "truncated_texts": truncated_texts,
        "select_truncations": (snap.get("select_truncations") or [])[:6],
        "low_opacity_or_same_color_texts": low_opacity_texts,
        "canvases": (snap.get("canvases") or [])[:8],
        "hidden_canvases": (snap.get("hidden_canvases") or [])[:6],
        "occlusions": (snap.get("occlusions") or [])[:6],
        "coherence": snap.get("coherence") or {},
        "active_spinners": (snap.get("spinners") or [])[:8],
        "body_works": bool(snap.get("body_works")),
        "open_modals": snap.get("open_modals") or [],
        "playhead": snap.get("playhead"),
        "player": snap.get("player"),
        "oracle_findings": [
            {
                "oracle": f.get("oracle"),
                "severity": f.get("severity"),
                "selector": f.get("selector"),
                "message": f.get("message"),
            }
            for f in ((dom_audit.get("oracle_audit") or {}).get("findings") or [])
        ][:12],
        "performance": {
            "longtasks": (perf.get("longtasks") or [])[:10],
            "cls": perf.get("cls", 0.0),
            "click_to_paint_ms": perf.get("click_to_paint_ms"),
            "raf_jank_frames": perf.get("raf_jank_frames", 0),
        },
        "probe_action": metrics.get("probe_action"),
        "console_error_count": metrics.get("console_error_count", 0),
        "exception_count": metrics.get("exception_count", 0),
    }


def _format_hf_human_lines(hf_summary: dict[str, Any], timestamps_ms: list[int] | None = None) -> str:
    """Format a crisp human-readable temporal summary block for the vision judge."""
    fp = hf_summary.get("frame_pacing") or {}
    ph = hf_summary.get("playhead") or {}
    ls = hf_summary.get("layout_stability") or {}
    bl = hf_summary.get("busy_liveness") or {}
    cc = hf_summary.get("click_causality")

    lines = [
        "High-Frequency Temporal Telemetry:",
        (
            f"- Frame pacing (60Hz): frames={fp.get('frame_count', 0)}, "
            f"p95={fp.get('p95_frame_ms', 0)}ms, max_freeze={fp.get('max_freeze_ms', 0)}ms, "
            f"dropped(>25ms)={fp.get('dropped_frames_over_25ms', 0)}, "
            f"stall_bursts(>100ms)={fp.get('stall_bursts_over_100ms', 0)}"
        ),
        (
            f"- Playhead: visible={ph.get('visible')}, hidden={ph.get('hidden')}, "
            f"displacement={ph.get('displacement_px', 0)}px, velocity={ph.get('px_per_sec', 0)}px/s, "
            f"monotonic={ph.get('monotonic')}, out_of_bounds={ph.get('out_of_bounds')}, "
            f"duplicate_playheads={ph.get('duplicate_playheads')}, "
            f"ui_playing={ph.get('ui_playing')}, player_playing={ph.get('player_playing')}"
        ),
        (
            f"- Layout stability: max_anchor_jump={ls.get('max_anchor_jump_px', 0)}px "
            f"(worst={ls.get('worst_anchor')}), cls={ls.get('cls', 0)}, user_scrolled={ls.get('user_scrolled')}"
        ),
        (
            f"- Busy/spinner liveness: stagnant_busy={bl.get('stagnant_busy_ms', 0)}ms, "
            f"still_active={bl.get('busy_still_active')}, selectors={bl.get('busy_selectors', [])}, "
            f"progress_events={bl.get('busy_progress_events', 0)}"
        ),
    ]
    if isinstance(cc, dict):
        lines.append(
            f"- Click causality ({cc.get('probe_selector')}): enabled={cc.get('target_enabled')}, "
            f"dom_mutations={cc.get('dom_mutations', 0)}, fetch_count={cc.get('fetch_count', 0)}, "
            f"tab_changed={cc.get('active_tab_changed')}, modal_changed={cc.get('modal_changed')}, "
            f"player_changed={cc.get('player_changed')}, target_state_changed={cc.get('target_state_changed')}, "
            f"first_effect_ms={cc.get('first_effect_ms')}"
        )
    if "max_changed_pixels_pct" in hf_summary:
        diffs = hf_summary.get("filmstrip_pixel_diffs") or []
        diff_str = ", ".join(f"+{d.get('t_ms', 0)}ms:{d.get('changed_pixels_pct', 0)}%" for d in diffs)
        lines.append(
            f"- Filmstrip pixel diff vs frame 0: max={hf_summary.get('max_changed_pixels_pct', 0)}% ({diff_str})"
        )
    if timestamps_ms:
        lines.append(f"- Contact sheet frame timestamps (ms): {timestamps_ms}")
    return "\n".join(lines)


def build_judge_messages(
    packet_dir: Path,
    *,
    include_oracle_findings: bool = False,
    high_freq: bool = False,
) -> list[dict[str, Any]]:
    """Build OpenRouter multi-modal chat messages from a packet WITHOUT reading ground_truth.json."""
    before_path = packet_dir / "before.png"
    after_path = packet_dir / "after.png"
    filmstrip_path = packet_dir / "filmstrip.png"
    hf_telemetry_path = packet_dir / "hf_telemetry.json"
    metrics_path = packet_dir / "metrics.json"
    dom_audit_path = packet_dir / "dom_audit.json"

    metrics = json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.is_file() else {}
    dom_audit = json.loads(dom_audit_path.read_text(encoding="utf-8")) if dom_audit_path.is_file() else {}
    summary = summarize_packet_telemetry(dom_audit, metrics)
    if include_oracle_findings:
        oa = dom_audit.get("oracle_audit") or {}
        summary["deterministic_ux_oracle_findings"] = [
            {
                "oracle": f.get("oracle"),
                "severity": f.get("severity"),
                "selector": f.get("selector"),
                "message": f.get("message"),
            }
            for f in (oa.get("findings") or [])[:15]
        ]

    hf_text_block = ""
    filmstrip_timestamps: list[int] = []
    if high_freq and hf_telemetry_path.is_file():
        hf_raw = json.loads(hf_telemetry_path.read_text(encoding="utf-8"))
        hf_data = hf_raw.get("hf_data") or {}
        pixel_diffs = hf_raw.get("pixel_diffs") or []
        filmstrip_timestamps = list((hf_raw.get("filmstrip") or {}).get("timestamps_ms") or [])
        hf_findings = (hf_raw.get("hf_findings") or []) if include_oracle_findings else None
        hf_summary = format_hf_summary(hf_data, pixel_diffs=pixel_diffs, hf_findings=hf_findings)
        if hf_summary:
            summary["high_frequency_temporal_summary"] = hf_summary
            hf_text_block = "\n\n" + _format_hf_human_lines(hf_summary, timestamps_ms=filmstrip_timestamps)

    use_filmstrip = high_freq and filmstrip_path.is_file()
    intro = (
        "Inspect the 6-frame action contact sheet (3x2 grid) of /daw/chat (mobile 430x932 viewport) "
        "along with the factual DOM, performance, and high-frequency temporal summary below. Return ONLY valid JSON."
        if use_filmstrip
        else "Inspect the BEFORE and AFTER screenshots of /daw/chat (mobile 430x932 viewport) "
        "along with the factual DOM & performance summary below. Return ONLY valid JSON."
    )

    user_parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"{intro}{hf_text_block}\n\nDOM & Performance Summary:\n```json\n{json.dumps(summary, indent=2)}\n```"
            ),
        }
    ]
    if use_filmstrip:
        ts_note = f" at timestamps {filmstrip_timestamps} ms" if filmstrip_timestamps else ""
        user_parts.append(
            {
                "type": "text",
                "text": f"Image 1: 6-frame action contact sheet (3x2 grid, left-to-right top-to-bottom{ts_note})",
            }
        )
        user_parts.append({"type": "image_url", "image_url": {"url": _encode_png_data_url(filmstrip_path)}})
    else:
        if before_path.is_file():
            user_parts.append({"type": "text", "text": "Image 1: BEFORE screenshot"})
            user_parts.append({"type": "image_url", "image_url": {"url": _encode_png_data_url(before_path)}})
        if after_path.is_file():
            user_parts.append({"type": "text", "text": "Image 2: AFTER screenshot"})
            user_parts.append({"type": "image_url", "image_url": {"url": _encode_png_data_url(after_path)}})

    return [
        {"role": "system", "content": SYSTEM_PROMPT_HF if high_freq else SYSTEM_PROMPT},
        {"role": "user", "content": user_parts},
    ]


_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def parse_judge_response(raw_text: str) -> tuple[dict[str, str], bool]:
    """Parse strict JSON verdict from model text; returns (parsed_fields, had_parse_error)."""
    text = (raw_text or "").strip()
    candidates: list[str] = []
    m = _FENCED_JSON_RE.search(text)
    if m:
        candidates.append(m.group(1))
    candidates.append(text)
    brace_start = text.find("{")
    brace_end = text.rfind("}")
    if brace_start != -1 and brace_end > brace_start:
        candidates.append(text[brace_start : brace_end + 1])

    parsed: dict[str, Any] | None = None
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                parsed = obj
                break
        except ValueError:
            continue

    if parsed is None:
        return (
            {
                "verdict": "error",
                "category": "parse_error",
                "severity": "none",
                "description": text[:200],
            },
            True,
        )

    verdict = str(parsed.get("verdict", "")).strip().lower()
    if verdict not in ("jank", "good"):
        if verdict in ("bad", "bug", "defect", "fail", "broken"):
            verdict = "jank"
        elif verdict in ("clean", "ok", "pass", "normal"):
            verdict = "good"
        else:
            return (
                {
                    "verdict": "error",
                    "category": "parse_error",
                    "severity": "none",
                    "description": str(parsed.get("description", ""))[:200],
                },
                True,
            )

    category = str(parsed.get("category", "clean" if verdict == "good" else "unknown")).strip().lower()
    severity = str(parsed.get("severity", "none" if verdict == "good" else "medium")).strip().lower()
    description = str(parsed.get("description", "")).strip()
    return (
        {
            "verdict": verdict,
            "category": category,
            "severity": severity,
            "description": description,
        },
        False,
    )


def call_openrouter(
    *,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Send a single chat/completions request to OpenRouter using pure stdlib urllib."""
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": 300,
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
            "X-Title": "zpkt-usability-jank-bench",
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


def compute_model_metrics(
    predictions: list[JudgePrediction],
    ground_truths: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Compute precision, recall, F1, FPR on known-good states, category accuracy, latency, and cost."""
    tp = fp = tn = fn = parse_errors = 0
    cat_matches_all = 0
    cat_matches_tp = 0
    latencies: list[float] = []
    total_cost = 0.0
    per_category_stats: dict[str, dict[str, int]] = {}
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

        gt_label = str(gt["label"]).lower()
        gt_cat = str(gt["category"]).lower()
        pred_label = pred.verdict.lower()
        pred_cat = pred.category.lower()

        if pred.parse_error or pred_label not in ("jank", "good"):
            parse_errors += 1
            if gt_label == "jank":
                fn += 1
                cat_rec = per_category_stats.setdefault(gt_cat, {"total": 0, "detected": 0, "cat_exact": 0})
                cat_rec["total"] += 1
                false_negatives.append(
                    {"id": pred.scenario_id, "category": gt_cat, "reason": pred.error_message or "parse_error"}
                )
            else:
                fp += 1
                false_positives.append(
                    {
                        "id": pred.scenario_id,
                        "predicted_category": pred_cat,
                        "reason": pred.error_message or "parse_error",
                    }
                )
            continue

        if pred_cat == gt_cat:
            cat_matches_all += 1

        if gt_label == "jank":
            cat_rec = per_category_stats.setdefault(gt_cat, {"total": 0, "detected": 0, "cat_exact": 0})
            cat_rec["total"] += 1
            if pred_label == "jank":
                tp += 1
                cat_rec["detected"] += 1
                if pred_cat == gt_cat:
                    cat_matches_tp += 1
                    cat_rec["cat_exact"] += 1
            else:
                fn += 1
                false_negatives.append(
                    {"id": pred.scenario_id, "category": gt_cat, "model_description": pred.description}
                )
        else:
            if pred_label == "jank":
                fp += 1
                false_positives.append(
                    {"id": pred.scenario_id, "predicted_category": pred_cat, "model_description": pred.description}
                )
            else:
                tn += 1

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    accuracy = (tp + tn) / evaluated if evaluated > 0 else 0.0
    cat_acc = cat_matches_all / evaluated if evaluated > 0 else 0.0
    jank_cat_acc = cat_matches_tp / tp if tp > 0 else 0.0

    lat_sorted = sorted(latencies)
    avg_lat = sum(lat_sorted) / len(lat_sorted) if lat_sorted else 0.0
    p95_idx = min(len(lat_sorted) - 1, math.ceil(0.95 * len(lat_sorted)) - 1) if lat_sorted else 0
    p95_lat = lat_sorted[p95_idx] if lat_sorted else 0.0

    per_category_out: dict[str, dict[str, Any]] = {}
    for cat, st in sorted(per_category_stats.items()):
        tot = st["total"]
        per_category_out[cat] = {
            "total": tot,
            "detected": st["detected"],
            "recall": round(st["detected"] / tot, 4) if tot else 0.0,
            "category_exact": st["cat_exact"],
            "category_exact_rate": round(st["cat_exact"] / tot, 4) if tot else 0.0,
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
        "category_accuracy": round(cat_acc, 4),
        "jank_category_accuracy": round(jank_cat_acc, 4),
        "avg_latency_ms": round(avg_lat, 1),
        "p95_latency_ms": round(p95_lat, 1),
        "total_cost_usd": round(total_cost, 6),
        "cost_per_scenario_usd": round(total_cost / evaluated, 6) if evaluated else 0.0,
        "per_category": per_category_out,
        "false_positives": false_positives,
        "false_negatives": false_negatives,
    }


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


def run_benchmark(
    *,
    packets_dir: Path,
    models: list[str],
    api_key: str,
    max_dollars: float = 3.0,
    limit: int | None = None,
    dry_run: bool = False,
    concurrency: int = 1,
    include_oracle_findings: bool = False,
    high_freq: bool = False,
    out_dir: Path | None = None,
    caller: Callable[..., dict[str, Any]] = call_openrouter,
) -> dict[str, Any]:
    """Run multi-modal judge benchmark across models with strict dollar budget enforcement."""
    packets = discover_packets(packets_dir)
    if limit is not None and limit >= 0:
        packets = packets[:limit]

    ground_truths = {sid: gt for sid, _, gt in packets}
    total_spend = 0.0
    budget_exhausted = False
    spend_lock = threading.Lock()
    model_results: dict[str, dict[str, Any]] = {}
    all_predictions: dict[str, list[dict[str, Any]]] = {}

    def _build_report() -> dict[str, Any]:
        return {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "packets_dir": str(packets_dir),
            "scenario_count": len(packets),
            "max_dollars": max_dollars,
            "total_spend_usd": round(total_spend, 6),
            "budget_exhausted": budget_exhausted,
            "dry_run": dry_run,
            "high_freq": high_freq,
            "hybrid": include_oracle_findings,
            "models": model_results,
            "predictions": all_predictions,
        }

    def _eval_one(model: str, sid: str, pdir: Path) -> JudgePrediction | None:
        nonlocal total_spend, budget_exhausted
        with spend_lock:
            if not dry_run and total_spend >= max_dollars:
                budget_exhausted = True
                return None

        messages = build_judge_messages(
            pdir,
            include_oracle_findings=include_oracle_findings,
            high_freq=high_freq,
        )
        if dry_run:
            return JudgePrediction(
                scenario_id=sid,
                model=model,
                verdict="good",
                category="clean",
                severity="none",
                description="dry-run placeholder",
                latency_ms=0.0,
                cost_usd=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        t0 = time.monotonic()
        try:
            resp = caller(api_key=api_key, model=model, messages=messages)
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            usage = resp.get("usage") or {}
            prompt_tok = int(usage.get("prompt_tokens") or 0)
            comp_tok = int(usage.get("completion_tokens") or 0)
            rep_cost = usage.get("cost")
            cost = estimate_cost_usd(
                model,
                prompt_tok,
                comp_tok,
                float(rep_cost) if isinstance(rep_cost, (int, float)) else None,
            )
            with spend_lock:
                total_spend += cost
                if total_spend >= max_dollars:
                    budget_exhausted = True
            choices = resp.get("choices") or []
            content = ""
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                content = str(msg.get("content") or "")
            parsed, had_err = parse_judge_response(content)
            return JudgePrediction(
                scenario_id=sid,
                model=model,
                verdict=parsed["verdict"],
                category=parsed["category"],
                severity=parsed["severity"],
                description=parsed["description"],
                latency_ms=round(elapsed_ms, 1),
                cost_usd=round(cost, 6),
                prompt_tokens=prompt_tok,
                completion_tokens=comp_tok,
                parse_error=had_err,
            )
        except Exception as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            safe_err = sanitize_secret(str(exc), api_key)
            return JudgePrediction(
                scenario_id=sid,
                model=model,
                verdict="error",
                category="request_error",
                severity="none",
                description="",
                latency_ms=round(elapsed_ms, 1),
                cost_usd=0.0,
                prompt_tokens=0,
                completion_tokens=0,
                parse_error=True,
                error_message=safe_err[:300],
            )

    workers = max(1, int(concurrency))
    for model in models:
        preds: list[JudgePrediction] = []
        if workers == 1:
            for sid, pdir, _gt in packets:
                pred = _eval_one(model, sid, pdir)
                if pred is None:
                    break
                preds.append(pred)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(_eval_one, model, sid, pdir) for sid, pdir, _gt in packets]
                for fut in futs:
                    pred = fut.result()
                    if pred is not None:
                        preds.append(pred)

        m_metrics = compute_model_metrics(preds, ground_truths)
        model_results[model] = m_metrics
        all_predictions[model] = [p.to_dict() for p in preds]
        print(
            f"[judge] {model}: eval={m_metrics['evaluated']} P={m_metrics['precision']:.3f} "
            f"R={m_metrics['recall']:.3f} F1={m_metrics['f1']:.3f} "
            f"FPR={m_metrics['false_positive_rate']:.3f} cat={m_metrics['category_accuracy']:.3f} "
            f"cost=${m_metrics['total_cost_usd']:.4f} (total=${total_spend:.4f})",
            flush=True,
        )
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            partial = _build_report()
            (out_dir / "report.json").write_text(json.dumps(partial, indent=2) + "\n", encoding="utf-8")
            (out_dir / "report.md").write_text(format_markdown_report(partial), encoding="utf-8")

    return _build_report()


def format_markdown_report(report: dict[str, Any]) -> str:
    """Render a clean Markdown benchmark report comparing all evaluated judge models."""
    lines: list[str] = [
        "# Usability & Jank Multi-Modal Judge Benchmark",
        "",
        f"- **Generated:** {report.get('generated_at', '')}",
        f"- **Scenarios:** {report.get('scenario_count', 0)}",
        f"- **High-Freq Temporal Mode:** {report.get('high_freq', False)}",
        f"- **Hybrid Oracles:** {report.get('hybrid', False)}",
        f"- **Total Spend:** ${report.get('total_spend_usd', 0.0):.4f} / ${report.get('max_dollars', 3.0):.2f} cap",
        f"- **Budget Exhausted:** {report.get('budget_exhausted', False)}",
        "",
        "## Model Comparison",
        "",
        "| Model | Eval | Precision | Recall | F1 | FPR (Good) | Cat Acc | Avg Lat (ms) | Cost ($) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    models = report.get("models") or {}
    ranked = sorted(models.items(), key=lambda kv: float(kv[1].get("f1", 0.0)), reverse=True)
    for model_name, m in ranked:
        lines.append(
            f"| `{model_name}` | {m['evaluated']} | {m['precision']:.3f} | {m['recall']:.3f} | "
            f"**{m['f1']:.3f}** | {m['false_positive_rate']:.3f} | {m['category_accuracy']:.3f} | "
            f"{m['avg_latency_ms']:.0f} | ${m['total_cost_usd']:.4f} |"
        )

    for model_name, m in ranked:
        lines.extend(["", f"### Per-Category Breakdown: `{model_name}`", ""])
        per_cat = m.get("per_category") or {}
        if not per_cat:
            lines.append("_No jank categories evaluated._")
            continue
        lines.append("| Category | Total | Detected | Recall | Exact Cat |")
        lines.append("|---|---:|---:|---:|---:|")
        for cat, st in sorted(per_cat.items()):
            lines.append(
                f"| `{cat}` | {st['total']} | {st['detected']} | {st['recall']:.3f} | {st['category_exact_rate']:.3f} |"
            )

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run OpenRouter multi-modal vision judge benchmark over captured usability packets.",
    )
    parser.add_argument("--packets-dir", type=Path, required=True, help="Directory of captured scenario packets")
    parser.add_argument("--out-dir", type=Path, required=True, help="Directory to write report.json and report.md")
    parser.add_argument(
        "--key-file",
        type=Path,
        default=Path("~/openrouter.txt"),
        help="Path to OpenRouter API key file (default: ~/openrouter.txt; never printed/logged)",
    )
    parser.add_argument(
        "--models",
        default=",".join(DEFAULT_MODELS),
        help="Comma-separated OpenRouter model IDs to benchmark",
    )
    parser.add_argument(
        "--max-dollars",
        type=float,
        default=3.0,
        help="Hard USD budget cap across all models/requests (default: 3.0)",
    )
    parser.add_argument("--limit", type=int, default=None, help="Optional max scenarios to evaluate per model")
    parser.add_argument("--concurrency", type=int, default=1, help="Parallel OpenRouter requests per model")
    parser.add_argument(
        "--hybrid", action="store_true", help="Include deterministic ux_oracles and HF findings in judge prompt"
    )
    parser.add_argument(
        "--high-freq",
        action="store_true",
        help="Send filmstrip.png (if present) and high_frequency_temporal_summary to the vision judge",
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate packets & prompt assembly without API calls")
    args = parser.parse_args(argv)

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    if not models:
        print("At least one model must be specified.", file=sys.stderr)
        return 1

    api_key = "" if args.dry_run else read_api_key(args.key_file)
    report = run_benchmark(
        packets_dir=args.packets_dir,
        models=models,
        api_key=api_key,
        max_dollars=args.max_dollars,
        limit=args.limit,
        dry_run=args.dry_run,
        concurrency=args.concurrency,
        include_oracle_findings=args.hybrid,
        high_freq=args.high_freq,
        out_dir=args.out_dir,
    )

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.out_dir / "report.json"
    md_path = args.out_dir / "report.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(format_markdown_report(report), encoding="utf-8")
    print(f"Wrote benchmark report to {json_path} and {md_path} (spend=${report['total_spend_usd']:.4f})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
