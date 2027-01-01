"""4-axis Chaos Coverage telemetry, merger, and coverage-guided bias engine.

Pure stdlib. Computes exact measurable coverage across:
  1. V8 Precise JS Coverage (byte & function coverage across /daw/chat/*.js)
  2. UI State x Action Matrix
  3. Endpoint x Chaos-Mode Matrix (+ hostile AI modes + SIGKILL process faults)
  4. Oracle & Fault Depth + throughput (actions/hr)
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

JS_SCRIPTS = ("chat.js", "chat-api.js", "player.js", "whole.js", "timeline.js")

UI_STATES = (
    "idle",
    "thinking",
    "multi_take",
    "playing",
    "song_tab",
    "clip_dialog",
    "versions_modal",
    "error_shown",
    "multi_song",
)

UI_ACTIONS = (
    "send_simple",
    "send_multi_reading",
    "send_deterministic",
    "send_adversarial",
    "stop_midflight",
    "switch_key",
    "keep_pick",
    "submit_why",
    "play_toggle",
    "keyboard_nav",
    "tab_and_clip",
    "save_and_put_back",
    "switch_song",
    "reload_and_recover",
    "race_second_model",
)

# Reachable (state, action) pairs for honest denominator (48 core valid pairs).
VALID_STATE_ACTIONS: set[tuple[str, str]] = {
    # From idle / multi_song
    ("idle", "send_simple"),
    ("idle", "send_multi_reading"),
    ("idle", "send_deterministic"),
    ("idle", "send_adversarial"),
    ("idle", "play_toggle"),
    ("idle", "keyboard_nav"),
    ("idle", "tab_and_clip"),
    ("idle", "save_and_put_back"),
    ("idle", "switch_song"),
    ("idle", "reload_and_recover"),
    ("idle", "race_second_model"),
    ("multi_song", "send_simple"),
    ("multi_song", "send_multi_reading"),
    ("multi_song", "send_deterministic"),
    ("multi_song", "switch_song"),
    ("multi_song", "save_and_put_back"),
    ("multi_song", "tab_and_clip"),
    ("multi_song", "reload_and_recover"),
    # While thinking (in-flight races)
    ("thinking", "stop_midflight"),
    ("thinking", "tab_and_clip"),
    ("thinking", "play_toggle"),
    ("thinking", "switch_song"),
    ("thinking", "reload_and_recover"),
    ("thinking", "save_and_put_back"),
    # With multi-take A/B pending
    ("multi_take", "switch_key"),
    ("multi_take", "keep_pick"),
    ("multi_take", "submit_why"),
    ("multi_take", "play_toggle"),
    ("multi_take", "keyboard_nav"),
    ("multi_take", "send_simple"),
    ("multi_take", "reload_and_recover"),
    ("multi_take", "race_second_model"),
    # While playing
    ("playing", "play_toggle"),
    ("playing", "switch_key"),
    ("playing", "keyboard_nav"),
    ("playing", "tab_and_clip"),
    ("playing", "send_simple"),
    ("playing", "switch_song"),
    ("playing", "save_and_put_back"),
    ("playing", "reload_and_recover"),
    # On Song tab & Clip dialog
    ("song_tab", "tab_and_clip"),
    ("song_tab", "play_toggle"),
    ("song_tab", "keyboard_nav"),
    ("song_tab", "reload_and_recover"),
    ("clip_dialog", "keyboard_nav"),
    ("clip_dialog", "tab_and_clip"),
    # Versions modal & error recovery
    ("versions_modal", "save_and_put_back"),
    ("versions_modal", "keyboard_nav"),
    ("error_shown", "send_simple"),
    ("error_shown", "reload_and_recover"),
}

CANONICAL_ROUTES = (
    "songs",
    "open",
    "new",
    "reference",
    "send",
    "stop",
    "keep",
    "why",
    "news",
    "versions",
    "save",
    "put-back",
    "whole",
    "now",
    "outline",
    "sound.json",
    "sound.flac",
)

# Canonical (route, outcome) target cells (38 meaningful cells across routes & fault modes).
TARGET_ROUTE_OUTCOMES: set[tuple[str, str]] = {
    *((r, "ok_2xx") for r in CANONICAL_ROUTES),
    ("whole", "injected_503"),
    ("whole", "slow_delay"),
    ("news", "injected_drop"),
    ("news", "slow_delay"),
    ("news", "upstream_502"),
    ("send", "slow_delay"),
    ("send", "injected_503"),
    ("keep", "slow_delay"),
    ("keep", "injected_503"),
    ("versions", "injected_503"),
    ("put-back", "slow_delay"),
    ("sound.flac", "injected_503"),
    ("sound.flac", "slow_delay"),
    ("sound.json", "injected_503"),
    ("outline", "injected_503"),
    ("open", "slow_delay"),
    ("open", "upstream_502"),
    ("stop", "slow_delay"),
    ("new", "client_4xx"),
    ("reference", "client_4xx"),
    ("send", "client_4xx"),
}

MODEL_CHAOS_MODES = (
    "clean_single",
    "multi_reading",
    "slow_stream",
    "malformed_jsonl",
    "empty_reply",
    "http_429",
    "http_500",
    "midstream_drop",
    "unknown_track_edit",
)

PROCESS_CHAOS_MODES = (
    "sigkill_idle",
    "sigkill_mid_turn",
    "sigkill_mid_keep",
)

ORACLE_NAMES = (
    "hard_faults",
    "liveness",
    "divergence",
    "audio_player",
    "crash_durability",
    "memory_dom",
)


def normalize_route(path: str) -> str:
    clean = path.split("?", 1)[0]
    if not clean.startswith("/daw/chat"):
        return ""
    rest = clean[len("/daw/chat") :].lstrip("/")
    if not rest:
        return ""
    if rest == "songs.json":
        return "songs"
    if rest.startswith("sound/"):
        return "sound.flac" if rest.endswith(".flac") else "sound.json"
    if rest.startswith("outline/"):
        return "outline"
    first = rest.split("/", 1)[0]
    if first in CANONICAL_ROUTES:
        return first
    return ""


def merge_intervals(intervals: list[list[int]]) -> list[list[int]]:
    if not intervals:
        return []
    ordered = sorted((int(a), int(b)) for a, b in intervals if int(b) > int(a))
    if not ordered:
        return []
    merged: list[list[int]] = [[ordered[0][0], ordered[0][1]]]
    for a, b in ordered[1:]:
        if a <= merged[-1][1]:
            if b > merged[-1][1]:
                merged[-1][1] = b
        else:
            merged.append([a, b])
    return merged


def interval_len(intervals: list[list[int]]) -> int:
    return sum(b - a for a, b in intervals)


def subtract_intervals(base: list[list[int]], cuts: list[list[int]]) -> list[list[int]]:
    if not base or not cuts:
        return base
    res: list[list[int]] = []
    cut_m = merge_intervals(cuts)
    for a, b in merge_intervals(base):
        cur = a
        for ca, cb in cut_m:
            if cb <= cur:
                continue
            if ca >= b:
                break
            if ca > cur:
                res.append([cur, ca])
            cur = max(cur, cb)
        if cur < b:
            res.append([cur, b])
    return res


def extract_v8_script_coverage(raw_result: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Convert CDP Profiler.takePreciseCoverage result into compact per-script intervals."""
    out: dict[str, dict[str, Any]] = {}
    for entry in raw_result:
        url = str(entry.get("url") or "")
        m = re.search(r"/daw/chat/([A-Za-z0-9_.-]+\.js)(?:\?|$)", url)
        if not m:
            continue
        name = m.group(1)
        if name not in JS_SCRIPTS:
            continue

        all_ranges: list[list[int]] = []
        hit_ranges: list[list[int]] = []
        zero_ranges: list[list[int]] = []
        funcs_total = 0
        funcs_hit = 0
        for fn in entry.get("functions") or []:
            ranges = fn.get("ranges") or []
            if not ranges:
                continue
            funcs_total += 1
            fn_hit = False
            # Outer range first; nested ranges with count==0 carve out unexecuted branches
            for idx, r in enumerate(ranges):
                a, b, cnt = int(r.get("startOffset", 0)), int(r.get("endOffset", 0)), int(r.get("count", 0))
                if b <= a:
                    continue
                if idx == 0:
                    all_ranges.append([a, b])
                if cnt > 0:
                    hit_ranges.append([a, b])
                    fn_hit = True
                else:
                    zero_ranges.append([a, b])
            if fn_hit:
                funcs_hit += 1

        # A byte is executed if it is in a positive range and NOT inside a nested 0-count subrange.
        # In V8 block coverage, nested zero ranges override enclosing positive ranges.
        executed = subtract_intervals(merge_intervals(hit_ranges), zero_ranges)
        total_merged = merge_intervals(all_ranges)
        if name in out:
            out[name]["total"] = merge_intervals(out[name]["total"] + total_merged)
            out[name]["hit"] = merge_intervals(out[name]["hit"] + executed)
            out[name]["funcs_total"] = max(out[name]["funcs_total"], funcs_total)
            out[name]["funcs_hit"] = max(out[name]["funcs_hit"], funcs_hit)
        else:
            out[name] = {
                "total": total_merged,
                "hit": executed,
                "funcs_total": funcs_total,
                "funcs_hit": funcs_hit,
            }
    return out


class CoverageTracker:
    """In-session collector serialized to coverage.json."""

    def __init__(self) -> None:
        self.v8: dict[str, dict[str, Any]] = {}
        self.state_actions: dict[str, int] = defaultdict(int)
        self.route_outcomes: dict[str, int] = defaultdict(int)
        self.model_modes: dict[str, int] = defaultdict(int)
        self.process_faults: dict[str, int] = defaultdict(int)
        self.oracles_checked: dict[str, int] = defaultdict(int)

    def ingest_v8(self, raw_result: list[dict[str, Any]]) -> None:
        parsed = extract_v8_script_coverage(raw_result)
        for name, info in parsed.items():
            if name not in self.v8:
                self.v8[name] = {
                    "total": info["total"],
                    "hit": info["hit"],
                    "funcs_total": info["funcs_total"],
                    "funcs_hit": info["funcs_hit"],
                }
            else:
                self.v8[name]["total"] = merge_intervals(self.v8[name]["total"] + info["total"])
                self.v8[name]["hit"] = merge_intervals(self.v8[name]["hit"] + info["hit"])
                self.v8[name]["funcs_total"] = max(self.v8[name]["funcs_total"], info["funcs_total"])
                self.v8[name]["funcs_hit"] = max(self.v8[name]["funcs_hit"], info["funcs_hit"])

    def record_state_action(self, state: str, action: str) -> None:
        self.state_actions[f"{state}|{action}"] += 1

    def record_route_outcome(self, route: str, outcome: str, count: int = 1) -> None:
        if route:
            self.route_outcomes[f"{route}|{outcome}"] += count

    def record_model_mode(self, mode: str, count: int = 1) -> None:
        if mode:
            self.model_modes[mode] += count

    def record_process_fault(self, kind: str) -> None:
        if kind:
            self.process_faults[kind] += 1

    def record_oracle(self, name: str) -> None:
        self.oracles_checked[name] += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "v8": self.v8,
            "state_actions": dict(self.state_actions),
            "route_outcomes": dict(self.route_outcomes),
            "model_modes": dict(self.model_modes),
            "process_faults": dict(self.process_faults),
            "oracles_checked": dict(self.oracles_checked),
        }


def merge_coverage(payloads: list[dict[str, Any]], total_actions: int = 0, wall_s: float = 0.0) -> dict[str, Any]:
    """Merge multiple worker coverage dicts and compute the 4-axis Chaos Coverage Score."""
    v8_merged: dict[str, dict[str, Any]] = {}
    sa_counts: dict[str, int] = defaultdict(int)
    ro_counts: dict[str, int] = defaultdict(int)
    mm_counts: dict[str, int] = defaultdict(int)
    pf_counts: dict[str, int] = defaultdict(int)
    or_counts: dict[str, int] = defaultdict(int)

    for p in payloads:
        for name, info in (p.get("v8") or {}).items():
            if name not in v8_merged:
                v8_merged[name] = {
                    "total": list(info.get("total") or []),
                    "hit": list(info.get("hit") or []),
                    "funcs_total": int(info.get("funcs_total", 0)),
                    "funcs_hit": int(info.get("funcs_hit", 0)),
                }
            else:
                v8_merged[name]["total"] = merge_intervals(v8_merged[name]["total"] + list(info.get("total") or []))
                v8_merged[name]["hit"] = merge_intervals(v8_merged[name]["hit"] + list(info.get("hit") or []))
                v8_merged[name]["funcs_total"] = max(v8_merged[name]["funcs_total"], int(info.get("funcs_total", 0)))
                v8_merged[name]["funcs_hit"] = max(v8_merged[name]["funcs_hit"], int(info.get("funcs_hit", 0)))
        for k, v in (p.get("state_actions") or {}).items():
            sa_counts[k] += int(v)
        for k, v in (p.get("route_outcomes") or {}).items():
            ro_counts[k] += int(v)
        for k, v in (p.get("model_modes") or {}).items():
            mm_counts[k] += int(v)
        for k, v in (p.get("process_faults") or {}).items():
            pf_counts[k] += int(v)
        for k, v in (p.get("oracles_checked") or {}).items():
            or_counts[k] += int(v)

    # 1. V8 JS Coverage
    per_script: dict[str, dict[str, Any]] = {}
    tot_bytes = 0
    hit_bytes = 0
    for script in JS_SCRIPTS:
        info = v8_merged.get(script)
        if not info:
            per_script[script] = {"pct": 0.0, "hit_bytes": 0, "total_bytes": 0}
            continue
        t_len = interval_len(info["total"])
        h_len = min(t_len, interval_len(info["hit"]))
        tot_bytes += t_len
        hit_bytes += h_len
        per_script[script] = {
            "pct": round(100.0 * h_len / t_len, 1) if t_len else 0.0,
            "hit_bytes": h_len,
            "total_bytes": t_len,
        }
    v8_js_pct = round(100.0 * hit_bytes / tot_bytes, 1) if tot_bytes else 0.0

    # 2. UI State x Action Matrix
    valid_sa_keys = {f"{s}|{a}" for s, a in VALID_STATE_ACTIONS}
    sa_hit = sum(1 for k in valid_sa_keys if sa_counts.get(k, 0) > 0)
    sa_total = len(valid_sa_keys)
    state_action_pct = round(100.0 * sa_hit / sa_total, 1) if sa_total else 0.0
    missing_sa = sorted(k for k in valid_sa_keys if sa_counts.get(k, 0) == 0)

    # 3. Endpoint x Chaos-Mode Matrix (HTTP route outcomes + hostile model modes + process faults)
    target_ro_keys = {f"{r}|{o}" for r, o in TARGET_ROUTE_OUTCOMES}
    ro_hit = sum(1 for k in target_ro_keys if ro_counts.get(k, 0) > 0)
    mm_hit = sum(1 for m in MODEL_CHAOS_MODES if mm_counts.get(m, 0) > 0)
    pf_hit = sum(1 for f in PROCESS_CHAOS_MODES if pf_counts.get(f, 0) > 0)
    ef_hit = ro_hit + mm_hit + pf_hit
    ef_total = len(target_ro_keys) + len(MODEL_CHAOS_MODES) + len(PROCESS_CHAOS_MODES)
    endpoint_fault_pct = round(100.0 * ef_hit / ef_total, 1) if ef_total else 0.0
    missing_ro = sorted(k for k in target_ro_keys if ro_counts.get(k, 0) == 0)
    missing_mm = sorted(m for m in MODEL_CHAOS_MODES if mm_counts.get(m, 0) == 0)
    missing_pf = sorted(f for f in PROCESS_CHAOS_MODES if pf_counts.get(f, 0) == 0)

    # 4. Oracle depth
    oracles_hit = sum(1 for o in ORACLE_NAMES if or_counts.get(o, 0) > 0)
    oracle_pct = round(100.0 * oracles_hit / len(ORACLE_NAMES), 1)

    score = round(0.35 * v8_js_pct + 0.25 * state_action_pct + 0.25 * endpoint_fault_pct + 0.15 * oracle_pct, 1)
    actions_per_hr = round(total_actions * 3600.0 / wall_s) if wall_s > 0 else 0

    return {
        "score": score,
        "v8_js_pct": v8_js_pct,
        "v8_scripts": per_script,
        "state_action_pct": state_action_pct,
        "state_action_hit": sa_hit,
        "state_action_total": sa_total,
        "missing_state_actions": missing_sa[:20],
        "endpoint_fault_pct": endpoint_fault_pct,
        "endpoint_fault_hit": ef_hit,
        "endpoint_fault_total": ef_total,
        "missing_route_outcomes": missing_ro[:20],
        "missing_model_modes": missing_mm,
        "missing_process_faults": missing_pf,
        "oracle_pct": oracle_pct,
        "oracles_hit": oracles_hit,
        "oracles_total": len(ORACLE_NAMES),
        "total_actions": total_actions,
        "actions_per_hr": actions_per_hr,
        "raw_counts": {
            "state_actions": dict(sa_counts),
            "route_outcomes": dict(ro_counts),
            "model_modes": dict(mm_counts),
            "process_faults": dict(pf_counts),
            "oracles_checked": dict(or_counts),
        },
        "v8_merged": v8_merged,
    }


def compute_next_wave_bias(merged: dict[str, Any]) -> dict[str, Any]:
    """Compute boosted weights targeting the least-covered actions, routes, and chaos modes."""
    raw = merged.get("raw_counts") or {}
    sa_counts: dict[str, int] = raw.get("state_actions") or {}
    mm_counts: dict[str, int] = raw.get("model_modes") or {}
    pf_counts: dict[str, int] = raw.get("process_faults") or {}

    action_hits: dict[str, int] = {a: 0 for a in UI_ACTIONS}
    for k, v in sa_counts.items():
        if "|" in k:
            _, act = k.split("|", 1)
            if act in action_hits:
                action_hits[act] += int(v)

    # Boost actions with low hit counts (inverse weighting, bounded [1.0, 6.0])
    max_act = max(action_hits.values()) if action_hits else 1
    action_weights = {
        a: round(min(6.0, max(1.0, (max_act + 5.0) / (hits + 1.0))), 2) for a, hits in action_hits.items()
    }
    model_weights = {m: round(min(6.0, max(1.0, 8.0 / (int(mm_counts.get(m, 0)) + 1.0))), 2) for m in MODEL_CHAOS_MODES}
    process_weights = {
        f: round(min(6.0, max(1.0, 6.0 / (int(pf_counts.get(f, 0)) + 1.0))), 2) for f in PROCESS_CHAOS_MODES
    }

    return {
        "action_weights": action_weights,
        "model_weights": model_weights,
        "process_weights": process_weights,
        "missing_route_outcomes": merged.get("missing_route_outcomes") or [],
        "missing_state_actions": merged.get("missing_state_actions") or [],
    }
