"""Five-arm stress experiment: does the resource controller help, and which part of it?

Arms (all run against the same CPU-hog worker processes):
    baseline        no control
    priority-only   psutil lowers the hogs' priority; no OMNI code, no affinity, no IO change
    fixed-throttle  the full "throttle" profile applied unconditionally (no decision logic)
    rules           ResourceController with learning disabled (rule policy + shield)
    learned         SafeSelector after a warm-up in which observe() feeds rewards back to KRLS

Arm order is rotated every repetition. Numbers are REAL measurements of THIS machine and only
support claims about workloads like this one.

    python -m bench.resource_arms --loads 12 16 24 --reps 6
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time

from bench.resource_stress import HOG, calibrate, foreground_latency_ms, pct

ARMS = ("baseline", "priority-only", "fixed-throttle", "rules", "learned")


def arm_order(rep: int, arms=ARMS) -> list[str]:
    k = rep % len(arms)
    return list(arms[k:]) + list(arms[:k])


def summarize(rows_by_arm: dict) -> dict:
    base = [r["p95_ms"] for r in rows_by_arm["baseline"]]
    out = {}
    for arm, rows in rows_by_arm.items():
        p95 = [r["p95_ms"] for r in rows]
        entry = {
            "p95_ms_per_rep": p95,
            "median_p95_ms": round(statistics.median(p95), 2),
            "mean_n": round(statistics.mean(r["n"] for r in rows), 1),
        }
        if arm != "baseline":
            entry["reps_better_than_baseline"] = sum(1 for a, b in zip(p95, base) if a < b)
        out[arm] = entry
    return out


def _priority_only(pids) -> None:
    import psutil
    for pid in pids:
        proc = psutil.Process(pid)
        if sys.platform == "win32":
            proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        else:
            proc.nice(10)


def run_arm(arm: str, workers: int, seconds: float, iterations: int, warmup_ticks: int = 30, seed: int = 0):
    procs = [subprocess.Popen([sys.executable, "-c", HOG]) for _ in range(workers)]
    controller = None
    info: dict = {}
    try:
        time.sleep(0.5)
        pids = [p.pid for p in procs]
        if arm == "priority-only":
            _priority_only(pids)
        elif arm == "fixed-throttle":
            from omni.resources.actuator import ProcessActuator
            report = ProcessActuator().apply(pids, "throttle")
            info = {"profile": "throttle", "applied": report.applied}
        elif arm in ("rules", "learned"):
            from omni.resources import ResourceController, SafeSelector
            if arm == "rules":
                selector = SafeSelector(min_updates=10 ** 9, seed=seed)     # never uses KRLS
            else:
                selector = SafeSelector(seed=seed)
            controller = ResourceController(selector=selector)
            for pid in pids:
                controller.targets.register(pid)
            controller.interactive_hint = lambda: True
            if arm == "learned":
                for _ in range(warmup_ticks):
                    controller.tick()
                    time.sleep(0.1)
                    controller.observe()
            tick = controller.tick()
            info = {"profile": tick.choice.profile, "source": tick.choice.source,
                    "applied": tick.applied, "selector": selector.status()}
        return foreground_latency_ms(iterations, seconds), info
    finally:
        if controller is not None:
            controller.restore()
        for p in procs:
            p.kill()
            p.wait()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--loads", type=int, nargs="+", default=[12, 16, 24])
    ap.add_argument("--seconds", type=float, default=4.0)
    ap.add_argument("--reps", type=int, default=6)
    ap.add_argument("--warmup-ticks", type=int, default=30)
    ap.add_argument("--arms", nargs="+", default=list(ARMS), choices=ARMS)
    args = ap.parse_args(argv)
    arms = ["baseline"] + [a for a in args.arms if a != "baseline"]
    iterations = calibrate()
    report = {"cpus": os.cpu_count(), "reps": args.reps, "seconds": args.seconds, "loads": {}}
    for load in args.loads:
        rows = {a: [] for a in arms}
        infos = {a: [] for a in arms}
        for rep in range(args.reps):
            for arm in arm_order(rep, tuple(arms)):
                lat, info = run_arm(arm, load, args.seconds, iterations, args.warmup_ticks, seed=rep)
                rows[arm].append({"n": len(lat), "p50_ms": round(pct(lat, .5), 2), "p95_ms": round(pct(lat, .95), 2)})
                infos[arm].append(info)
        summ = summarize(rows)
        report["loads"][str(load)] = {"summary": summ, "reps": rows, "decisions": infos}
        print(f"\nload = {load} hog workers on {os.cpu_count()} logical cores")
        for arm, e in summ.items():
            better = e.get("reps_better_than_baseline", "-")
            print(f"  {arm:15s} median p95 {e['median_p95_ms']:8.2f} ms   mean n {e['mean_n']:6.1f}   better than baseline: {better}/{args.reps}")
    print()
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())