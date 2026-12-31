#!/usr/bin/env python3
"""Space-time container QA pool scheduler for zpkt (/daw/chat + zpkt pages).

Zero pytest: pure Python stdlib orchestrator that bin-packs resource-capped
Xvfb + Chromium containers across a local Docker pool, tracks live progress in
`summary.json`, and keeps flight-recorder artifacts only when an oracle trips.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any


@dataclasses.dataclass(frozen=True)
class ResourceProfile:
    name: str
    cpus: float
    memory_mb: int
    shm_mb: int = 256


@dataclasses.dataclass(frozen=True)
class TimeProfile:
    name: str
    speed: float
    default_duration_s: int


RESOURCE_PROFILES: dict[str, ResourceProfile] = {
    "tight": ResourceProfile("tight", cpus=0.5, memory_mb=640, shm_mb=192),
    "phone": ResourceProfile("phone", cpus=1.0, memory_mb=1024, shm_mb=256),
    "roomy": ResourceProfile("roomy", cpus=2.0, memory_mb=2048, shm_mb=384),
}

TIME_PROFILES: dict[str, TimeProfile] = {
    "human": TimeProfile("human", speed=1.0, default_duration_s=180),
    "brisk": TimeProfile("brisk", speed=3.0, default_duration_s=90),
    "turbo": TimeProfile("turbo", speed=10.0, default_duration_s=45),
}


@dataclasses.dataclass
class JobSpec:
    instance_id: str
    workload: str
    resource: ResourceProfile
    time_profile: TimeProfile
    duration_s: int
    seed: int
    always_save: bool = False
    replay_file: str = ""


class PoolBudget:
    """RAM- and CPU-aware bin-packing semaphore for concurrent containers."""

    def __init__(self, max_ram_mb: int, max_cpus: float) -> None:
        self._cond = threading.Condition()
        self.max_ram_mb = max_ram_mb
        self.max_cpus = max_cpus
        self.used_ram_mb = 0
        self.used_cpus = 0.0

    def acquire(self, res: ResourceProfile) -> None:
        with self._cond:
            while (
                self.used_ram_mb + res.memory_mb > self.max_ram_mb or self.used_cpus + res.cpus > self.max_cpus + 1e-6
            ):
                self._cond.wait(timeout=1.0)
            self.used_ram_mb += res.memory_mb
            self.used_cpus += res.cpus

    def release(self, res: ResourceProfile) -> None:
        with self._cond:
            self.used_ram_mb -= res.memory_mb
            self.used_cpus -= res.cpus
            self._cond.notify_all()


def run_one(
    spec: JobSpec,
    image: str,
    out_root: Path,
    budget: PoolBudget,
) -> dict[str, Any]:
    budget.acquire(spec.resource)
    started = time.time()
    inst_dir = out_root / spec.instance_id
    inst_dir.mkdir(parents=True, exist_ok=True)
    try:
        cmd = [
            "docker",
            "run",
            "--rm",
            "--name",
            f"zpkt-qa-{spec.instance_id}",
            f"--cpus={spec.resource.cpus}",
            f"--memory={spec.resource.memory_mb}m",
            f"--shm-size={spec.resource.shm_mb}m",
            "--network=none",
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
            "--out-dir",
            "/out",
        ]
        if spec.always_save:
            cmd.append("--always-save")
        if spec.replay_file:
            cmd.extend(["--replay", spec.replay_file])

        timeout_s = max(90, spec.duration_s + 120)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
        elapsed = round(time.time() - started, 2)

        report_path = inst_dir / "report.json"
        if report_path.is_file():
            report = json.loads(report_path.read_text(encoding="utf-8"))
        else:
            report = {
                "instance_id": spec.instance_id,
                "workload": spec.workload,
                "seed": spec.seed,
                "passed": proc.returncode == 0,
                "oracle_trips": []
                if proc.returncode == 0
                else [{"oracle": "container_exit", "detail": proc.stderr[-800:]}],
            }
        report["exit_code"] = proc.returncode
        report["elapsed_s"] = elapsed
        report["resource"] = spec.resource.name
        report["time_profile"] = spec.time_profile.name

        if report.get("passed") and not spec.always_save:
            # Keep clean runs lightweight: remove empty/report-only dir if no flight dump needed
            for p in inst_dir.iterdir():
                if p.name != "report.json":
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        p.unlink(missing_ok=True)
        elif not report.get("passed"):
            (inst_dir / "docker_stdout.log").write_text(proc.stdout[-8000:], encoding="utf-8")
            (inst_dir / "docker_stderr.log").write_text(proc.stderr[-8000:], encoding="utf-8")

        return report
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", f"zpkt-qa-{spec.instance_id}"], capture_output=True)
        return {
            "instance_id": spec.instance_id,
            "workload": spec.workload,
            "seed": spec.seed,
            "passed": False,
            "elapsed_s": round(time.time() - started, 2),
            "resource": spec.resource.name,
            "time_profile": spec.time_profile.name,
            "oracle_trips": [{"oracle": "liveness", "detail": "container exceeded hard timeout"}],
        }
    finally:
        budget.release(spec.resource)


def write_summary(
    run_id: str,
    profile_label: str,
    total: int,
    results: list[dict[str, Any]],
    out_root: Path,
    mirror_dir: Path | None,
    done: bool,
) -> None:
    passed = sum(1 for r in results if r.get("passed"))
    failed = sum(1 for r in results if not r.get("passed"))
    trips: list[dict[str, Any]] = []
    for r in results:
        for t in r.get("oracle_trips") or []:
            trips.append({"instance": r.get("instance_id"), "workload": r.get("workload"), "seed": r.get("seed"), **t})
    state = "running" if not done else ("failed" if failed else "passed")
    summary = {
        "run_id": run_id,
        "profile": profile_label,
        "state": state,
        "updated": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "instances": total,
        "completed": len(results),
        "passed": passed,
        "failed": failed,
        "oracle_trips": trips[:50],
        "results": [
            {
                "instance_id": r.get("instance_id"),
                "workload": r.get("workload"),
                "resource": r.get("resource"),
                "time_profile": r.get("time_profile"),
                "seed": r.get("seed"),
                "passed": r.get("passed"),
                "elapsed_s": r.get("elapsed_s"),
                "actions": r.get("actions", 0),
                "trips": len(r.get("oracle_trips") or []),
            }
            for r in results
        ],
    }
    text = json.dumps(summary, indent=2)
    (out_root / "summary.json").write_text(text, encoding="utf-8")
    if mirror_dir is not None:
        target = mirror_dir / run_id
        target.mkdir(parents=True, exist_ok=True)
        (target / "summary.json").write_text(text, encoding="utf-8")


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Space-time Xvfb container QA pool runner for zpkt.")
    p.add_argument("--image", default="zpkt-qa:latest")
    p.add_argument("--run-id", default=time.strftime("qa-%Y%m%d-%H%M%S"))
    p.add_argument("--out-dir", required=True, help="Directory for QA run summaries and failure flight dumps.")
    p.add_argument(
        "--mirror-summary-dir", default="", help="Optional second dir to mirror summary.json (e.g. progress page)."
    )
    p.add_argument(
        "--workloads", default="golden,perturbed,markov", help="Comma-separated workloads to cycle across instances."
    )
    p.add_argument("--resource", default="phone", choices=sorted(RESOURCE_PROFILES))
    p.add_argument("--time", dest="time_profile", default="brisk", choices=sorted(TIME_PROFILES))
    p.add_argument("--duration", type=int, default=0, help="Seconds per instance (0 = time profile default).")
    p.add_argument("--instances", type=int, default=3, help="Total container instances to run.")
    p.add_argument("--seed", type=int, default=100, help="Base random seed.")
    p.add_argument("--max-ram-mb", type=int, default=4096, help="Total RAM pool budget across concurrent containers.")
    p.add_argument(
        "--max-cpus", type=float, default=6.0, help="Total CPU pool budget (can oversubscribe on human speed)."
    )
    p.add_argument("--always-save", action="store_true", help="Keep flight-recorder bundles even on passing runs.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    res = RESOURCE_PROFILES[args.resource]
    tp = TIME_PROFILES[args.time_profile]
    duration_s = args.duration or tp.default_duration_s
    workloads = [w.strip() for w in args.workloads.split(",") if w.strip()]

    out_root = Path(args.out_dir).resolve() / args.run_id
    out_root.mkdir(parents=True, exist_ok=True)
    mirror_dir = Path(args.mirror_summary_dir).resolve() if args.mirror_summary_dir else None

    specs = [
        JobSpec(
            instance_id=f"{args.run_id}-{i + 1:02d}-{workloads[i % len(workloads)]}",
            workload=workloads[i % len(workloads)],
            resource=res,
            time_profile=tp,
            duration_s=duration_s,
            seed=args.seed + i,
            always_save=args.always_save,
        )
        for i in range(args.instances)
    ]

    profile_label = f"{res.name} x {tp.name} ({duration_s}s)"
    budget = PoolBudget(max_ram_mb=args.max_ram_mb, max_cpus=args.max_cpus)
    results: list[dict[str, Any]] = []
    lock = threading.Lock()

    write_summary(args.run_id, profile_label, len(specs), results, out_root, mirror_dir, done=False)
    print(
        f"[pool] run={args.run_id} instances={len(specs)} profile={profile_label} ram_cap={args.max_ram_mb}MB cpu_cap={args.max_cpus}",
        flush=True,
    )

    max_workers = max(1, min(len(specs), args.max_ram_mb // res.memory_mb))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = [ex.submit(run_one, spec, args.image, out_root, budget) for spec in specs]
        for fut in concurrent.futures.as_completed(futs):
            res_dict = fut.result()
            with lock:
                results.append(res_dict)
                results.sort(key=lambda r: str(r.get("instance_id")))
                write_summary(args.run_id, profile_label, len(specs), results, out_root, mirror_dir, done=False)
                status = "PASS" if res_dict.get("passed") else "FAIL"
                print(
                    f"[pool] {status} {res_dict.get('instance_id')} actions={res_dict.get('actions', 0)} "
                    f"elapsed={res_dict.get('elapsed_s')}s trips={len(res_dict.get('oracle_trips') or [])}",
                    flush=True,
                )

    write_summary(args.run_id, profile_label, len(specs), results, out_root, mirror_dir, done=True)
    failed = sum(1 for r in results if not r.get("passed"))
    print(
        f"[pool] finished run={args.run_id}: {len(results) - failed}/{len(results)} passed, {failed} failed", flush=True
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
