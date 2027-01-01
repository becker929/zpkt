#!/usr/bin/env python3
"""Host-side space-time container pool scheduler & coverage-guided wave engine for zpkt QA.

Bin-packs containerized Xvfb + multi-context Chromium + Rust `zpkt pages` instances
across a local Resource Pool (CPU/RAM budgets) and Time Profiles (`human`, `brisk`,
`turbo`, `overnight`). Supports multi-wave coverage-guided fuzzing: merges V8 JS
coverage, UI State x Action, and Endpoint x Chaos matrices across all workers after
each wave and biases the next wave toward uncovered cells.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import json
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Allow importing pure-stdlib coverage merger directly from container/
sys.path.insert(0, str(Path(__file__).resolve().parent / "container"))
from coverage import compute_next_wave_bias, merge_coverage


@dataclass(frozen=True)
class ResourceProfile:
    name: str
    cpus: float
    memory_mb: int
    shm_mb: int
    default_sessions: int = 1


@dataclass(frozen=True)
class TimeProfile:
    name: str
    speed: float
    default_duration_s: int


RESOURCE_PROFILES: dict[str, ResourceProfile] = {
    "tight": ResourceProfile("tight", cpus=0.5, memory_mb=896, shm_mb=192, default_sessions=1),
    "phone": ResourceProfile("phone", cpus=1.0, memory_mb=1024, shm_mb=256, default_sessions=1),
    "swarm": ResourceProfile("swarm", cpus=2.0, memory_mb=1792, shm_mb=320, default_sessions=3),
    "roomy": ResourceProfile("roomy", cpus=2.0, memory_mb=2048, shm_mb=384, default_sessions=3),
}

TIME_PROFILES: dict[str, TimeProfile] = {
    "human": TimeProfile("human", speed=1.0, default_duration_s=180),
    "brisk": TimeProfile("brisk", speed=3.0, default_duration_s=120),
    "turbo": TimeProfile("turbo", speed=8.0, default_duration_s=90),
    "overnight": TimeProfile("overnight", speed=1.0, default_duration_s=600),
}


@dataclass(frozen=True)
class JobSpec:
    instance_id: str
    workload: str
    resource: ResourceProfile
    time_profile: TimeProfile
    duration_s: int
    seed: int
    sessions: int
    no_video: bool
    always_save: bool
    bias_host_path: Path | None = None


class PoolBudget:
    """Thread-safe RAM and CPU bin-packer."""

    def __init__(self, max_ram_mb: int, max_cpus: float) -> None:
        self.max_ram_mb = max_ram_mb
        self.max_cpus = max_cpus
        self.used_ram_mb = 0
        self.used_cpus = 0.0
        self._cond = threading.Condition()

    def acquire(self, ram_mb: int, cpus: float) -> None:
        with self._cond:
            while self.used_ram_mb > 0 and (
                self.used_ram_mb + ram_mb > self.max_ram_mb or self.used_cpus + cpus > self.max_cpus + 1e-6
            ):
                self._cond.wait(timeout=1.0)
            self.used_ram_mb += ram_mb
            self.used_cpus += cpus

    def release(self, ram_mb: int, cpus: float) -> None:
        with self._cond:
            self.used_ram_mb = max(0, self.used_ram_mb - ram_mb)
            self.used_cpus = max(0.0, self.used_cpus - cpus)
            self._cond.notify_all()


def run_one(spec: JobSpec, image: str, out_root: Path, budget: PoolBudget) -> dict[str, Any]:
    budget.acquire(spec.resource.memory_mb, spec.resource.cpus)
    started = time.time()
    try:
        cmd = [
            "docker",
            "run",
            "--rm",
            "--network=none",
            f"--cpus={spec.resource.cpus}",
            f"--memory={spec.resource.memory_mb}m",
            f"--memory-swap={spec.resource.memory_mb}m",
            f"--shm-size={spec.resource.shm_mb}m",
            "--pids-limit=512",
            "--name",
            spec.instance_id,
            "-v",
            f"{out_root}:/out",
            image,
            "--instance-id",
            spec.instance_id,
            "--workload",
            spec.workload,
            "--speed",
            str(spec.time_profile.speed),
            "--duration",
            str(spec.duration_s),
            "--seed",
            str(spec.seed),
            "--sessions",
            str(spec.sessions),
            "--out-dir",
            "/out",
        ]
        if spec.no_video:
            cmd.append("--no-video")
        if spec.always_save:
            cmd.append("--always-save")
        if spec.bias_host_path is not None and spec.bias_host_path.is_file():
            cmd.extend(["--bias-file", f"/out/{spec.bias_host_path.name}"])

        timeout_s = spec.duration_s + 180
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
        res_file = out_root / spec.instance_id / "result.json"
        if res_file.is_file():
            data = json.loads(res_file.read_text(encoding="utf-8"))
        else:
            data = {
                "instance_id": spec.instance_id,
                "workload": spec.workload,
                "sessions": spec.sessions,
                "passed": False,
                "fatal_error": f"No result.json (rc={proc.returncode}): {proc.stderr[-500:]}",
                "actions": 0,
                "elapsed_s": round(time.time() - started, 2),
                "oracle_trips": [],
            }
        data["resource"] = spec.resource.name
        data["time_profile"] = spec.time_profile.name
        data["exit_code"] = proc.returncode
        return data
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", spec.instance_id], capture_output=True)
        return {
            "instance_id": spec.instance_id,
            "workload": spec.workload,
            "sessions": spec.sessions,
            "resource": spec.resource.name,
            "time_profile": spec.time_profile.name,
            "passed": False,
            "fatal_error": "Container wall-clock timeout exceeded",
            "actions": 0,
            "elapsed_s": round(time.time() - started, 2),
            "oracle_trips": [{"oracle": "liveness", "detail": "Container wall-clock timeout"}],
        }
    finally:
        budget.release(spec.resource.memory_mb, spec.resource.cpus)


def collect_merged_coverage(out_root: Path, results: list[dict[str, Any]], wall_s: float) -> dict[str, Any]:
    payloads: list[dict[str, Any]] = []
    for r in results:
        iid = str(r.get("instance_id") or "")
        cov_file = out_root / iid / "coverage_raw.json"
        if cov_file.is_file():
            with contextlib.suppress(Exception):
                payloads.append(json.loads(cov_file.read_text(encoding="utf-8")))
    total_actions = sum(int(r.get("actions", 0)) for r in results)
    return merge_coverage(payloads, total_actions=total_actions, wall_s=wall_s)


def write_summary(
    run_id: str,
    profile_label: str,
    total_instances: int,
    results: list[dict[str, Any]],
    out_root: Path,
    mirror_dir: Path | None,
    wall_s: float,
    done: bool,
) -> dict[str, Any]:
    passed = sum(1 for r in results if r.get("passed"))
    failed = sum(1 for r in results if not r.get("passed"))
    trips: list[dict[str, Any]] = []
    for r in results:
        for t in r.get("oracle_trips") or []:
            trips.append({"instance_id": r.get("instance_id"), **t})
        if not r.get("passed") and not r.get("oracle_trips") and r.get("fatal_error"):
            trips.append({"instance_id": r.get("instance_id"), "oracle": "fatal", "detail": r["fatal_error"]})

    merged = collect_merged_coverage(out_root, results, wall_s)
    cov_compact = {
        "score": merged["score"],
        "v8_js_pct": merged["v8_js_pct"],
        "v8_scripts": merged["v8_scripts"],
        "state_action_pct": merged["state_action_pct"],
        "state_action_hit": merged["state_action_hit"],
        "state_action_total": merged["state_action_total"],
        "endpoint_fault_pct": merged["endpoint_fault_pct"],
        "endpoint_fault_hit": merged["endpoint_fault_hit"],
        "endpoint_fault_total": merged["endpoint_fault_total"],
        "oracle_pct": merged["oracle_pct"],
        "oracles_hit": merged["oracles_hit"],
        "oracles_total": merged["oracles_total"],
        "total_actions": merged["total_actions"],
        "actions_per_hr": merged["actions_per_hr"],
        "missing_state_actions": merged["missing_state_actions"],
        "missing_route_outcomes": merged["missing_route_outcomes"],
        "missing_model_modes": merged["missing_model_modes"],
        "missing_process_faults": merged["missing_process_faults"],
    }

    summary = {
        "run_id": run_id,
        "profile": profile_label,
        "updated": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "state": ("failed" if failed else "passed") if done else "running",
        "instances": total_instances,
        "completed": len(results),
        "sessions_completed": sum(int(r.get("sessions", 1)) for r in results),
        "passed": passed,
        "failed": failed,
        "total_actions": merged["total_actions"],
        "actions_per_hr": merged["actions_per_hr"],
        "wall_s": round(wall_s, 1),
        "coverage": cov_compact,
        "oracle_trips": trips[:40],
        "results": [
            {
                "instance_id": r.get("instance_id"),
                "workload": r.get("workload"),
                "sessions": r.get("sessions", 1),
                "time_profile": r.get("time_profile"),
                "passed": r.get("passed"),
                "actions": r.get("actions", 0),
                "elapsed_s": r.get("elapsed_s"),
                "peak_heap_mb": r.get("peak_heap_mb", 0.0),
                "peak_nodes": r.get("peak_nodes", 0),
                "trips": len(r.get("oracle_trips") or []),
                "fatal_error": r.get("fatal_error", ""),
            }
            for r in results
        ],
    }
    (out_root / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (out_root / "coverage_report.json").write_text(json.dumps(cov_compact, indent=2), encoding="utf-8")
    if mirror_dir is not None:
        target = mirror_dir / run_id
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_root / "summary.json", target / "summary.json")
    return merged


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Space-time multi-context Xvfb chaos pool runner for zpkt.")
    p.add_argument("--image", default="zpkt-qa:latest")
    p.add_argument("--run-id", default=time.strftime("qa-%Y%m%d-%H%M%S"))
    p.add_argument("--out-dir", required=True, help="Directory for QA run summaries and failure flight dumps.")
    p.add_argument("--mirror-summary-dir", default="", help="Optional second dir to mirror summary.json.")
    p.add_argument(
        "--workloads",
        default="golden,perturbed,markov,sigkill",
        help="Comma-separated workloads (use '+' inside one slot to mix across multi-sessions, e.g. perturbed+markov+sigkill).",
    )
    p.add_argument("--resource", default="swarm", choices=sorted(RESOURCE_PROFILES))
    p.add_argument(
        "--time",
        dest="time_profile",
        default="turbo",
        help="Time profile or comma-separated mix across containers (e.g. human,brisk,turbo,turbo).",
    )
    p.add_argument("--duration", type=int, default=0, help="Seconds per container (0 = time profile default).")
    p.add_argument("--instances", type=int, default=6, help="Total containers per wave.")
    p.add_argument("--waves", type=int, default=1, help="Number of coverage-guided waves.")
    p.add_argument("--sessions", type=int, default=0, help="Sessions per container (0 = resource profile default).")
    p.add_argument("--no-video", action="store_true", help="Disable ffmpeg MP4 capture on non-human containers.")
    p.add_argument("--seed", type=int, default=100, help="Base random seed.")
    p.add_argument("--max-ram-mb", type=int, default=8192, help="Total RAM pool budget across concurrent containers.")
    p.add_argument("--max-cpus", type=float, default=10.0, help="Total CPU pool budget.")
    p.add_argument("--min-root-free-gib", type=float, default=10.0, help="Abort wave if host / drops below this GiB.")
    p.add_argument("--min-out-free-gib", type=float, default=20.0, help="Abort wave if --out-dir drops below this GiB.")
    p.add_argument("--max-failure-bundles", type=int, default=20, help="Cap kept failure bundles per run (deduped).")
    p.add_argument("--always-save", action="store_true", help="Keep flight-recorder bundles even on passing runs.")
    return p.parse_args(argv)


def check_disk_headroom(out_root: Path, min_root_gib: float, min_out_gib: float) -> None:
    gib = 1024**3
    root_free = shutil.disk_usage("/").free / gib
    out_free = shutil.disk_usage(out_root).free / gib
    if root_free < min_root_gib:
        raise RuntimeError(f"Disk guardrail tripped: host / has {root_free:.1f} GiB free (< {min_root_gib:.1f} GiB)")
    if out_free < min_out_gib:
        raise RuntimeError(
            f"Disk guardrail tripped: out-dir {out_root} has {out_free:.1f} GiB free (< {min_out_gib:.1f} GiB)"
        )


def enforce_bundle_cap(
    out_root: Path,
    res_dict: dict[str, Any],
    seen_sigs: set[str],
    kept_bundles: list[str],
    max_bundles: int,
) -> None:
    """Keep up to max_bundles unique-signature failure bundles; prune duplicate heavy artifacts."""
    if res_dict.get("passed"):
        return
    iid = str(res_dict.get("instance_id") or "")
    inst_dir = out_root / iid
    if not inst_dir.is_dir():
        return
    trips = res_dict.get("oracle_trips") or []
    sig = (
        f"{trips[0].get('oracle')}:{str(trips[0].get('detail', ''))[:80]}"
        if trips
        else f"fatal:{str(res_dict.get('fatal_error', ''))[:80]}"
    )
    if sig not in seen_sigs and len(kept_bundles) < max_bundles:
        seen_sigs.add(sig)
        kept_bundles.append(iid)
        return
    # Duplicate signature or cap reached: keep tiny result.json + coverage_raw.json, drop heavy logs/MP4s
    for child in inst_dir.iterdir():
        if child.name in ("result.json", "coverage_raw.json"):
            continue
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    res = RESOURCE_PROFILES[args.resource]
    sessions = args.sessions or res.default_sessions
    tp_names = [t.strip() for t in args.time_profile.split(",") if t.strip()]
    tps = [TIME_PROFILES[t] for t in tp_names]
    workloads = [w.strip().replace("+", ",") for w in args.workloads.split(",") if w.strip()]

    out_root = Path(args.out_dir).resolve() / args.run_id
    out_root.mkdir(parents=True, exist_ok=True)
    mirror_dir = Path(args.mirror_summary_dir).resolve() if args.mirror_summary_dir else None

    total_instances = args.instances * args.waves
    profile_label = (
        f"{res.name}({sessions}x) x {args.time_profile} ({args.duration or tps[0].default_duration_s}s x {args.waves}w)"
    )
    budget = PoolBudget(max_ram_mb=args.max_ram_mb, max_cpus=args.max_cpus)
    results: list[dict[str, Any]] = []
    lock = threading.Lock()
    t0 = time.monotonic()
    bias_file: Path | None = None
    seen_sigs: set[str] = set()
    kept_bundles: list[str] = []

    write_summary(args.run_id, profile_label, total_instances, results, out_root, mirror_dir, 0.0, done=False)
    print(
        f"[pool] run={args.run_id} waves={args.waves} instances/wave={args.instances} sessions/container={sessions} "
        f"profile={profile_label} ram_cap={args.max_ram_mb}MB cpu_cap={args.max_cpus}",
        flush=True,
    )

    max_workers = max(1, min(args.instances, args.max_ram_mb // res.memory_mb))
    for wave in range(1, args.waves + 1):
        check_disk_headroom(out_root, args.min_root_free_gib, args.min_out_free_gib)
        specs = []
        for i in range(args.instances):
            tp = tps[i % len(tps)]
            dur = args.duration or tp.default_duration_s
            wl = workloads[i % len(workloads)]
            # Keep video on human slots unless explicitly disabled everywhere
            no_vid = args.no_video and tp.name != "human"
            specs.append(
                JobSpec(
                    instance_id=f"{args.run_id}-w{wave}-{i + 1:02d}-{tp.name}",
                    workload=wl,
                    resource=res,
                    time_profile=tp,
                    duration_s=dur,
                    seed=args.seed + (wave - 1) * 1000 + i,
                    sessions=sessions,
                    no_video=no_vid,
                    always_save=args.always_save,
                    bias_host_path=bias_file,
                )
            )

        print(
            f"[pool] === Wave {wave}/{args.waves} ({len(specs)} containers, {len(specs) * sessions} GUI sessions) ===",
            flush=True,
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            futs = [ex.submit(run_one, spec, args.image, out_root, budget) for spec in specs]
            for fut in concurrent.futures.as_completed(futs):
                res_dict = fut.result()
                with lock:
                    enforce_bundle_cap(out_root, res_dict, seen_sigs, kept_bundles, args.max_failure_bundles)
                    results.append(res_dict)
                    results.sort(key=lambda r: str(r.get("instance_id")))
                    merged = write_summary(
                        args.run_id,
                        profile_label,
                        total_instances,
                        results,
                        out_root,
                        mirror_dir,
                        time.monotonic() - t0,
                        done=False,
                    )
                    status = "PASS" if res_dict.get("passed") else "FAIL"
                    print(
                        f"[pool] {status} {res_dict.get('instance_id')} actions={res_dict.get('actions', 0)} "
                        f"elapsed={res_dict.get('elapsed_s')}s trips={len(res_dict.get('oracle_trips') or [])} "
                        f"| cov={merged['score']}/100 (JS {merged['v8_js_pct']}% UI {merged['state_action_pct']}% HTTP {merged['endpoint_fault_pct']}%)",
                        flush=True,
                    )

        # Compute coverage-guided bias for the next wave
        merged = write_summary(
            args.run_id,
            profile_label,
            total_instances,
            results,
            out_root,
            mirror_dir,
            time.monotonic() - t0,
            done=(wave == args.waves),
        )
        if wave < args.waves:
            bias = compute_next_wave_bias(merged)
            bias_file = out_root / f"bias_w{wave + 1}.json"
            bias_file.write_text(json.dumps(bias, indent=2), encoding="utf-8")
            print(
                f"[pool] Wave {wave} merged coverage={merged['score']}/100 "
                f"(JS={merged['v8_js_pct']}%, UI={merged['state_action_pct']}%, HTTP={merged['endpoint_fault_pct']}%, "
                f"{merged['actions_per_hr']:,} act/hr). Wrote {bias_file.name}",
                flush=True,
            )

    failed = sum(1 for r in results if not r.get("passed"))
    print(
        f"[pool] finished run={args.run_id}: {len(results) - failed}/{len(results)} passed, {failed} failed, "
        f"score={merged['score']}/100, {merged['total_actions']:,} actions ({merged['actions_per_hr']:,}/hr)",
        flush=True,
    )
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
