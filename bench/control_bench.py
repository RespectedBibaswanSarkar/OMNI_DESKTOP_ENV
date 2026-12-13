"""Control-ladder benchmark on Windows Notepad.

Pass/fail is decided by an INDEPENDENT checker, not by the ladder's own `verified` flag.
The ladder's flags are recorded beside it so disagreements are visible.

    python -m bench.control_bench --reps 10
"""
from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from omni.control import Action

ARMS = ("default", "unsafe-retry")


@dataclass
class Task:
    id: str
    steps: list            # [(Action, app_or_None)]
    check: Callable        # (ladder) -> (passed: bool, detail: str)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def close_notepad() -> None:
    import psutil
    for proc in psutil.process_iter(["name"]):
        if (proc.info["name"] or "").lower() == "notepad.exe":
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
    time.sleep(1.0)


def _notepad_running() -> bool:
    import psutil
    return any((p.info["name"] or "").lower() == "notepad.exe" for p in psutil.process_iter(["name"]))


def check_open(ladder):
    time.sleep(0.5)
    return (_notepad_running(), "notepad.exe process exists (checked with psutil, independent of OMNI)")


def check_menu_closed(ladder):
    # WEAKER checker: reads the screen through the ladder, so it shares its blind spots.
    obs = ladder.observe("notepad")
    if obs is None:
        return (False, "could not observe notepad")
    names = {e.name for e in obs.elements}
    return ("Save as" not in names, "menu items not visible after Escape (observed via the ladder)")


TASKS = [
    Task("open-notepad", [(Action("open", target="notepad"), None)], check_open),
    Task("menu-open-close", [(Action("open", target="notepad"), None),
                             (Action("click", target="File", app="notepad"), "notepad"),
                             (Action("key", key="Escape", app="notepad"), "notepad")], check_menu_closed),
]



SENTENCE = "hello from OMNI bench"


def make_type_and_save_task(folder, run_id: str) -> Task:
    """Type a sentence in Notepad and save it to a fresh temp file. Checked by reading the file."""
    folder = Path(folder)
    target = folder / f"omni_{run_id}.txt"

    def check(_ladder):
        if not target.exists():
            return (False, f"file missing: {target.name}")
        text = target.read_text(encoding="utf-8", errors="replace").strip()
        return (text == SENTENCE, f"file text {text!r} (read from disk)")

    steps = [
        (Action("open", target="notepad"), None),
        (Action("type", target="Text editor", text=SENTENCE, app="notepad"), "notepad"),
        (Action("key", key="ctrl+s", app="notepad"), "notepad"),
        (Action("type", target="File name:", role="edit", text=str(target), app="notepad", mode="replace"), "notepad"),
        (Action("click", target="Save", role="button", app="notepad"), "notepad"),
    ]
    return Task("type-and-save", steps, check)



class _Cleanup(Task):
    pass


def make_suggested_name_save_task(folder) -> Task:
    """Type a sentence, Ctrl+S, click Save (accept the suggested name). Checked by reading that exact file."""
    folder = Path(folder)
    target = folder / f"{SENTENCE}.txt"

    def check(_ladder):
        if not target.exists():
            return (False, f"file missing: {target.name}")
        text = target.read_text(encoding="utf-8", errors="replace").strip()
        return (text == SENTENCE, f"file text {text!r} (read from disk)")

    steps = [
        (Action("open", target="notepad"), None),
        (Action("type", target="Text editor", text=SENTENCE, app="notepad"), "notepad"),
        (Action("key", key="ctrl+s", app="notepad"), "notepad"),
        (Action("click", target="Save", role="button", app="notepad"), "notepad"),
    ]
    task = Task("type-and-save-suggested", steps, check)

    def cleanup():
        # exactly one file, by exact name; never a wildcard
        if target.exists() and target.is_file():
            target.unlink()

    task.cleanup = cleanup
    return task



def _explorer_steps(folder, extra):
    import subprocess
    subprocess.Popen(["explorer.exe", str(folder)])
    time.sleep(4)
    return extra


def make_explorer_create_task(parent, run_id: str) -> Task:
    """Create a folder with Ctrl+Shift+N and type its name. Checked on disk."""
    folder = Path(parent) / f"explorer_create_{run_id}"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"omni_dir_{run_id}"
    app = folder.name
    steps = [
        (Action("key", key="ctrl+shift+n", app=app), app),
        (Action("type", text=name, mode="raw", app=app), None),
        (Action("key", key="enter", app=app), app),
    ]

    def check(_ladder):
        d = folder / name
        return (d.is_dir(), f"directory {name} {'exists' if d.is_dir() else 'missing'} (checked on disk)")

    task = Task("explorer-create-folder", steps, check)
    task.folder, task.app = folder, app
    return task


def make_explorer_rename_task(parent, run_id: str) -> Task:
    """Select a.txt, F2, type the new base name, Enter. Checked on disk."""
    folder = Path(parent) / f"explorer_rename_{run_id}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.txt").write_text("probe", encoding="utf-8")
    app = folder.name
    steps = [
        (Action("click", target="a", role="listitem", app=app), app),
        (Action("key", key="f2", app=app), app),
        (Action("key", key="b", app=app), app),
        (Action("key", key="enter", app=app), app),
    ]

    def check(_ladder):
        b, a = folder / "b.txt", folder / "a.txt"
        if not b.exists():
            return (False, "b.txt missing (checked on disk)")
        if a.exists():
            return (False, "a.txt still exists (checked on disk)")
        return (b.read_text(encoding="utf-8") == "probe", "b.txt has the original content" )

    task = Task("explorer-rename", steps, check)
    task.folder, task.app = folder, app
    return task



def close_paint() -> None:
    import psutil
    for proc in psutil.process_iter(["name"]):
        if (proc.info["name"] or "").lower() in ("mspaint.exe", "paint.exe", "paintapp.exe"):
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
    time.sleep(1.0)


def make_paint_color_task() -> Task:
    """Pick the pencil and the red swatch. WEAKER checker: reads the screen through the ladder."""
    def check(ladder):
        obs = ladder.observe("paint")
        if obs is None:
            return (False, "could not observe paint")
        names = [e.name for e in obs.elements if e.role == "radiobutton"]
        ok = "Color 1: Red" in names
        return (ok, "radiobuttons: " + ", ".join(names[:6]))

    steps = [
        (Action("open", target="mspaint"), None),
        (Action("click", target="Pencil", role="button", app="paint"), "paint"),
        (Action("click", target="Red", role="listitem", app="paint"), "paint"),
    ]
    return Task("paint-select-tool-and-color", steps, check)


def run_task(task: Task, ladder) -> dict:
    getattr(task, 'cleanup', lambda: None)()
    t0 = time.perf_counter()
    results = []
    for action, app in task.steps:
        res = ladder.execute(action, app=app)
        results.append(res)
        if not res.ok:
            break
    passed, detail = task.check(ladder)
    return {"task": task.id, "passed": bool(passed), "check_detail": detail,
            "ladder_ok": all(r.ok for r in results) and len(results) == len(task.steps),
            "ladder_verified": all(getattr(r, "verified", False) for r in results),
            "uncertain_steps": sum(1 for r in results if getattr(r, "uncertain", False)),
            "seconds": round(time.perf_counter() - t0, 3)}


def run_bench(tasks, make_ladder, arms, reps, setup=close_notepad) -> dict:
    records = []
    for arm in arms:
        ladder = make_ladder(arm)                 # fresh learning state per arm
        for rep in range(reps):
            for task in tasks:
                setup()
                rec = run_task(task, ladder)
                rec.update(arm=arm, rep=rep)
                records.append(rec)
    summary: dict = {}
    for arm in arms:
        summary[arm] = {}
        for task in tasks:
            rows = [r for r in records if r["arm"] == arm and r["task"] == task.id]
            k = sum(r["passed"] for r in rows)
            lo, hi = wilson(k, len(rows))
            summary[arm][task.id] = {"passed": k, "n": len(rows), "rate": round(k / max(1, len(rows)), 3),
                                     "ci95": [round(lo, 3), round(hi, 3)],
                                     "ladder_said_ok_but_failed": sum(1 for r in rows if r["ladder_ok"] and not r["passed"])}
    return {"records": records, "summary": summary}



def run_bench_factories(factories, make_ladder, arms, reps, setup=close_notepad, save_to=None) -> dict:
    """Like run_bench, but each task is built fresh per (rep, arm) and arms alternate within a rep."""
    ladders = {arm: make_ladder(arm) for arm in arms}
    records, ids = [], []
    for rep in range(reps):
        order = list(arms) if rep % 2 == 0 else list(reversed(arms))
        for arm in order:
            for factory in factories:
                setup()
                task = factory(rep)
                if task.id not in ids:
                    ids.append(task.id)
                rec = run_task(task, ladders[arm])
                getattr(task, 'after', lambda: None)()
                rec.update(arm=arm, rep=rep)
                records.append(rec)
                if save_to:
                    with open(save_to, 'a', encoding='utf-8') as fh:
                        fh.write(json.dumps(rec) + '\n')
    summary: dict = {}
    for arm in arms:
        summary[arm] = {}
        for tid in ids:
            rows = [r for r in records if r["arm"] == arm and r["task"] == tid]
            k = sum(r["passed"] for r in rows)
            lo, hi = wilson(k, len(rows))
            bad = sum(1 for r in rows if r["ladder_ok"] and not r["passed"])
            summary[arm][tid] = {"passed": k, "n": len(rows), "rate": round(k / max(1, len(rows)), 3),
                                 "ci95": [round(lo, 3), round(hi, 3)], "ladder_said_ok_but_failed": bad}
    paired: dict = {}
    if len(arms) == 2:
        a, b = arms
        for tid in ids:
            pa = {r['rep']: r['passed'] for r in records if r['arm'] == a and r['task'] == tid}
            pb = {r['rep']: r['passed'] for r in records if r['arm'] == b and r['task'] == tid}
            reps_both = [x for x in pa if x in pb]
            paired[tid] = {'both_pass': sum(1 for x in reps_both if pa[x] and pb[x]),
                           'both_fail': sum(1 for x in reps_both if not pa[x] and not pb[x]),
                           'only_' + a: sum(1 for x in reps_both if pa[x] and not pb[x]),
                           'only_' + b: sum(1 for x in reps_both if pb[x] and not pa[x])}
    return {"records": records, "summary": summary, "paired": paired}


def close_explorer_windows(name):
    """Close only File Explorer windows whose title contains 
ame (a folder unique to one rep)."""
    try:
        import win32com.client  # noqa: F401
    except Exception:  # noqa: BLE001
        pass
    import subprocess
    ps = ('(New-Object -ComObject Shell.Application).Windows() | Where-Object { $_.LocationName -like ' + chr(39) + '*' + name + '*' + chr(39) + ' } | ForEach-Object { $_.Quit() }')
    subprocess.run(['powershell', '-NoProfile', '-Command', ps], capture_output=True, timeout=20)


def _explorer_factory(maker, root):
    def factory(rep):
        import subprocess
        task = maker(root, "r" + str(rep) + "_" + str(int(time.time()) % 100000))
        subprocess.Popen(["explorer.exe", str(task.folder)])
        time.sleep(4)
        task.after = lambda: close_explorer_windows(task.folder.name)
        return task
    return factory


def real_factories(root, docs):
    return [
        lambda rep: TASKS[0],
        lambda rep: TASKS[1],
        lambda rep: make_suggested_name_save_task(docs),
        _explorer_factory(make_explorer_create_task, root),
        _explorer_factory(make_explorer_rename_task, root),
    ]


def _make_ladder(arm: str, out_dir: Path):
    from omni.control import ControlLadder, MethodStats, default_backends, deny_all
    kwargs = {"stats": MethodStats(), "confirm": deny_all, "trial_log": out_dir / f"trials_{arm}.jsonl"}
    if arm == "unsafe-retry":
        kwargs["allow_unsafe_retry"] = True
    return ControlLadder(default_backends(), **kwargs)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=10)
    ap.add_argument("--arms", nargs="+", default=list(ARMS), choices=ARMS)
    ap.add_argument("--out", default=str(Path.home() / "omni_evidence"))
    args = ap.parse_args(argv)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    import uuid
    stamp = uuid.uuid4().hex[:6]
    root = Path.home() / 'omni_explorer_probe' / ('run_' + stamp)
    root.mkdir(parents=True)
    docs = Path.home() / 'OneDrive' / 'Pictures' / 'Documents'
    make = lambda arm: _make_ladder(arm, out_dir)
    facts = real_factories(root, docs)
    live = out_dir / ('control_bench_' + stamp + '_records.jsonl')
    print('records are saved as they finish in:', live)
    out = run_bench_factories(facts, make, args.arms, args.reps, save_to=live)
    res = out_dir / ('control_bench_' + stamp + '.json')
    res.write_text(json.dumps(out, indent=2), encoding='utf-8')
    print('results file:', res)
    print('paired (same rep, both arms):')
    for tid, c in out['paired'].items():
        print('  ' + tid + ': ' + str(c))
    for arm, tasks in out["summary"].items():
        print(f"\narm = {arm}")
        for tid, s in tasks.items():
            print(f"  {tid:18s} passed {s['passed']}/{s['n']}  95% CI {s['ci95']}  ladder-ok-but-failed: {s['ladder_said_ok_but_failed']}")
    print()
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())