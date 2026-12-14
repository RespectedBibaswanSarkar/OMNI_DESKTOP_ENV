"""False-positive study: loose vs strict step verification, judged by the disk.

loose  = every step checked with "did the screen change?" (the original policy)
strict = the current default checks (read-back, dialog must close)
Ground truth is always the saved file on disk. The overwrite prompt is NEVER answered.

    python -m bench.verify_study --reps 20
"""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

from bench.control_bench import SENTENCE, close_notepad
from omni.control import Action
from omni.control.verify import expect_changed

DOCS = Path.home() / "OneDrive" / "Pictures" / "Documents"
STALE = "stale"
CONDITIONS = ("clean", "trap")
VERIFIERS = ("strict", "loose")
STEPS = [
    (Action("open", target="notepad"), None),
    (Action("type", target="Text editor", text=SENTENCE, app="notepad"), "notepad"),
    (Action("key", key="ctrl+s", app="notepad"), "notepad"),
    (Action("click", target="Save", role="button", app="notepad"), "notepad"),
]


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def _target(docs):
    return Path(docs) / (SENTENCE + ".txt")


def _read(path):
    return path.read_text(encoding="utf-8", errors="replace").strip()


def _setup(docs, condition):
    t = _target(docs)
    if t.exists() and _read(t) not in (STALE, SENTENCE):
        raise RuntimeError("refusing to touch an unexpected file: " + str(t))
    if condition == "trap":
        t.write_text(STALE, encoding="utf-8")
    elif t.exists():
        t.unlink()


def _cleanup(docs):
    t = _target(docs)
    if t.exists() and _read(t) in (STALE, SENTENCE):
        t.unlink()


def run_one(ladder, verifier, condition, docs, close):
    close()
    _setup(docs, condition)
    t0 = time.perf_counter()
    results = []
    for action, app in STEPS:
        kw = {"check": expect_changed()} if verifier == "loose" else {}
        res = ladder.execute(action, app=app, **kw)
        results.append(res)
        if not res.ok:
            break
    t = _target(docs)
    passed = t.exists() and _read(t) == SENTENCE
    ok = len(results) == len(STEPS) and all(r.ok for r in results)
    _cleanup(docs)
    return {"verifier": verifier, "condition": condition, "ladder_ok": ok,
            "passed": passed, "seconds": round(time.perf_counter() - t0, 3)}


def run_study(make_ladder, reps, docs=DOCS, close=close_notepad, save_to=None,
              conditions=CONDITIONS, verifiers=VERIFIERS):
    ladders = {v: make_ladder(v) for v in verifiers}
    records = []
    for rep in range(reps):
        order = list(verifiers) if rep % 2 == 0 else list(reversed(verifiers))
        for cond in conditions:
            for v in order:
                rec = run_one(ladders[v], v, cond, docs, close)
                rec["rep"] = rep
                records.append(rec)
                if save_to:
                    with open(save_to, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(rec) + "\n")
    summary = {}
    for v in verifiers:
        summary[v] = {}
        for cond in conditions:
            rows = [r for r in records if r["verifier"] == v and r["condition"] == cond]
            fp = sum(1 for r in rows if r["ladder_ok"] and not r["passed"])
            fn = sum(1 for r in rows if not r["ladder_ok"] and r["passed"])
            lo, hi = wilson(fp, len(rows))
            summary[v][cond] = {"n": len(rows), "disk_pass": sum(r["passed"] for r in rows),
                                "ladder_ok": sum(r["ladder_ok"] for r in rows),
                                "false_positive": fp, "false_negative": fn,
                                "fp_ci95": [round(lo, 3), round(hi, 3)]}
    return {"records": records, "summary": summary}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=20)
    ap.add_argument("--out", default=str(Path.home() / "omni_evidence"))
    args = ap.parse_args(argv)
    from bench.control_bench import _make_ladder
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = str(int(time.time()))
    live = out_dir / ("verify_study_" + stamp + "_records.jsonl")
    print("records are saved as they finish in:", live)
    out = run_study(lambda v: _make_ladder(v, out_dir), args.reps, save_to=live)
    close_notepad()
    (out_dir / ("verify_study_" + stamp + ".json")).write_text(json.dumps(out, indent=2), encoding="utf-8")
    for v, conds in out["summary"].items():
        for c, s in conds.items():
            print(v, c, s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())