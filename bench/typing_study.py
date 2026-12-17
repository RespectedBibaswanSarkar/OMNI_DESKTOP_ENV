"""Typing reliability study on Windows Notepad: interval and paste, short and long text.

Judged only by what the document holds afterwards. Nothing is saved to disk.

    python -m bench.typing_study --reps 30
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from bench.control_bench import close_notepad, wilson
from omni.control import Action
from omni.control.backends import uia

CELLS = [("insert@0.01", "insert", 0.01), ("insert@0.03", "insert", 0.03),
         ("insert@0.05", "insert", 0.05), ("paste", "paste", 0.05)]
TEXTS = {"short": "hello from OMNI bench",
         "long": "The quick brown fox jumps over the lazy dog 0123456789, then writes a longer sentence to test typing."}


def _doc_value(ladder):
    obs = ladder.observe("notepad")
    if obs is None:
        return None
    for e in obs.elements:
        if e.role == "document":
            return e.value
    return None


def run_study(ladder, reps, close=close_notepad, pause=3.0, save_to=None):
    original = uia._TYPE_INTERVAL
    records = []
    try:
        for rep in range(reps):
            k = rep % len(CELLS)
            for name, mode, interval in CELLS[k:] + CELLS[:k]:
                for tname, text in TEXTS.items():
                    close()
                    uia._TYPE_INTERVAL = interval
                    ladder.execute(Action("open", target="notepad"))
                    time.sleep(pause)
                    res = ladder.execute(Action("type", target="Text editor", text=text, app="notepad", mode=mode),
                                         app="notepad")
                    time.sleep(pause / 6)
                    got = _doc_value(ladder)
                    rec = {"cell": name, "text": tname, "rep": rep, "exact": got == text,
                           "ladder_ok": bool(res.ok), "typed_chars": None if got is None else len(got), "got": got}
                    records.append(rec)
                    if save_to:
                        with open(save_to, "a", encoding="utf-8") as fh:
                            fh.write(json.dumps(rec) + "\n")
    finally:
        uia._TYPE_INTERVAL = original
    summary = {}
    for name, _m, _i in CELLS:
        for tname in TEXTS:
            rows = [r for r in records if r["cell"] == name and r["text"] == tname]
            k = sum(r["exact"] for r in rows)
            lo, hi = wilson(k, len(rows))
            summary[name + "/" + tname] = {"exact": k, "n": len(rows), "ci95": [round(lo, 3), round(hi, 3)],
                                          "ladder_ok_but_wrong": sum(1 for r in rows if r["ladder_ok"] and not r["exact"])}
    return {"records": records, "summary": summary}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=30)
    ap.add_argument("--out", default=str(Path.home() / "omni_evidence"))
    args = ap.parse_args(argv)
    from bench.control_bench import _make_ladder
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = str(int(time.time()))
    live = out_dir / ("typing_study_" + stamp + "_records.jsonl")
    print("records are saved as they finish in:", live)
    out = run_study(_make_ladder("default", out_dir), args.reps, save_to=live)
    close_notepad()
    (out_dir / ("typing_study_" + stamp + ".json")).write_text(json.dumps(out, indent=2), encoding="utf-8")
    for key, s in out["summary"].items():
        print(key, s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())