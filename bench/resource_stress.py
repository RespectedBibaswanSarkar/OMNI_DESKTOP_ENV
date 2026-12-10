"""Paired stress experiment: does automatic priority control protect a foreground task?

Spawns CPU-hungry worker processes (stand-ins for agent / inference work), then times a fixed
foreground job under two conditions, interleaved to cancel drift:
    baseline  - no control (default OS scheduling)
    controlled - ResourceController applies the rule policy to the workers (foreground app active)

Output is JSON with per-condition latency percentiles and a paired comparison. The numbers are
REAL measurements of THIS machine; they only support claims about workloads like this one.

    python -m bench.resource_stress --workers 4 --seconds 4 --reps 5
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time

HOG = "while True:\n    pass\n"


def calibrate(target_ms: float = 10.0) -> int:
    n = 20_000
    while True:
        t0 = time.perf_counter()
        x = 0
        for i in range(n):
            x += i * i
        dt = (time.perf_counter() - t0) * 1000.0
        if dt >= target_ms or n > 50_000_000:
            return max(1000, int(n * target_ms / max(dt, 0.01)))
        n *= 2


def foreground_latency_ms(iterations: int, seconds: float) -> list[float]:
    out: list[float] = []
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        t0 = time.perf_counter()
        x = 0
        for i in range(iterations):
            x += i * i
        out.append((time.perf_counter() - t0) * 1000.0)
        time.sleep(0.005)
    return out


def pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def run_condition(controlled: bool, workers: int, seconds: float, iterations: int) -> list[float]:
    from omni.resources import ResourceController, SafeSelector

    procs = [subprocess.Popen([sys.executable, "-c", HOG]) for _ in range(workers)]
    controller = None
    try:
        time.sleep(0.5)
        if controlled:
            controller = ResourceController(selector=SafeSelector(seed=0))
            for p in procs:
                controller.targets.register(p.pid)
            controller.interactive_hint = lambda: True
            tick = controller.tick()
            if not tick.applied:
                print(f"warning: actuation not verified: {tick.report.as_dict()}", file=sys.stderr)
        return foreground_latency_ms(iterations, seconds)
    finally:
        if controller is not None:
            controller.restore()
        for p in procs:
            p.kill()
            p.wait()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--seconds", type=float, default=4.0)
    ap.add_argument("--reps", type=int, default=5)
    args = ap.parse_args()
    iterations = calibrate()
    rows = []
    for rep in range(args.reps):
        pair = {}
        order = [False, True] if rep % 2 == 0 else [True, False]      # interleave to cancel drift
        for controlled in order:
            lat = run_condition(controlled, args.workers, args.seconds, iterations)
            pair["controlled" if controlled else "baseline"] = lat
        rows.append({"rep": rep, **{k: {"n": len(v), "p50_ms": round(pct(v, .5), 2), "p95_ms": round(pct(v, .95), 2)}
                                   for k, v in pair.items()}})
    diffs = [r["baseline"]["p95_ms"] - r["controlled"]["p95_ms"] for r in rows]
    summary = {
        "workers": args.workers, "reps": args.reps, "cpus": __import__("os").cpu_count(),
        "mean_p95_ms": {c: round(statistics.mean(r[c]["p95_ms"] for r in rows), 2) for c in ("baseline", "controlled")},
        "paired_p95_improvement_ms": {"mean": round(statistics.mean(diffs), 2),
                                      "stdev": round(statistics.stdev(diffs), 2) if len(diffs) > 1 else None},
        "reps_where_control_helped": sum(1 for d in diffs if d > 0),
    }
    print(json.dumps({"summary": summary, "reps": rows}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
