from __future__ import annotations

import csv
import tempfile
import time
from pathlib import Path
from typing import Any

from omni.ampl.mcp.locator import LocatorQuery, locate
from omni.ampl.mcp.loop import operate
from omni.ampl.mcp.memory import AppModelMemory
from omni.ampl.mcp.state import UINode, UIState


def _make_session_observer(app: str, win_before: str, win_after: str, btn_name: str):
    state_idx = {"n": 0}

    def observe() -> UIState:
        idx = state_idx["n"]
        state_idx["n"] += 1
        if idx == 0:
            return UIState(app, win_before, [UINode("0/0", "push button", btn_name, ("click",))])
        return UIState(app, win_after, [UINode("0/0", "push button", "Done", ("click",))])

    return observe


def run_ampl_eval(out_csv: Path | None = None, sessions: int = 3) -> dict[str, Any]:
    """Run synthetic AMPL-MCP evaluation on fake accessibility trees."""
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmpdir:
        mem = AppModelMemory(Path(tmpdir) / "eval.db")

        scenarios = [
            ("editor", "Save document", "Editor - unsaved", "Editor - Save document", "Save"),
            ("notes", "Export notes", "Notes - draft", "Notes - Export notes", "Export"),
            ("browser", "Search docs", "Browser - home", "Browser - Search docs", "Search"),
        ]

        total_interrupts = 0
        for s_idx in range(1, sessions + 1):
            for app, task, w_before, w_after, btn in scenarios:
                obs = _make_session_observer(app, w_before, w_after, btn)
                t0 = time.monotonic()
                res = operate(
                    task,
                    app,
                    memory=mem,
                    state_observer=obs,
                    key_sender=lambda _k: True,
                )
                elapsed = time.monotonic() - t0
                if res.interrupted:
                    total_interrupts += 1
                rows.append(
                    {
                        "session": s_idx,
                        "task": task,
                        "app": app,
                        "steps": res.steps,
                        "elapsed_s": round(elapsed, 6),
                        "interrupted": int(res.interrupted),
                        "healed": "",
                        "synthetic": "true",
                    }
                )

        # Perturbation heal-rate suite
        perturbations = [
            (
                LocatorQuery("Save", role="menu item", parent_name="File", sibling_names=("Open", "Close")),
                [
                    UINode("0/0", "menu item", "Share", ("click",), parent_name="File", sibling_names=("Open", "Close")),
                    UINode("0/1", "menu item", "Save As...", ("click",), parent_name="File", sibling_names=("Open", "Close")),
                ],
                "Save As...",
            ),
            (
                LocatorQuery("Open", role="menu item", parent_name="File", sibling_names=("Save", "Close")),
                [
                    UINode("0/0", "menu item", "Print", ("click",), parent_name="File", sibling_names=("Save", "Close")),
                    UINode("0/1", "menu item", "Open File...", ("click",), parent_name="File", sibling_names=("Save", "Close")),
                ],
                "Open File...",
            ),
            (
                LocatorQuery("Find", role="push button", parent_name="Toolbar", sibling_names=("Replace",)),
                [
                    UINode("0/0", "push button", "Find & Replace", ("click",), parent_name="Toolbar", sibling_names=("Replace",)),
                    UINode("0/1", "push button", "Undo", ("click",), parent_name="Toolbar", sibling_names=("Replace",)),
                ],
                "Find & Replace",
            ),
        ]
        healed = 0
        for q, nodes, expected in perturbations:
            res = locate(q, nodes)
            ok = (not res.ambiguous) and res.node is not None and res.node.name == expected
            if ok:
                healed += 1
            rows.append(
                {
                    "session": 0,
                    "task": f"heal:{q.name}->{expected}",
                    "app": "synthetic",
                    "steps": 1,
                    "elapsed_s": 0.0,
                    "interrupted": int(res.ambiguous),
                    "healed": int(ok),
                    "synthetic": "true",
                }
            )

    heal_rate = healed / max(len(perturbations), 1)
    interrupts_per_task = total_interrupts / max(len(rows) - len(perturbations), 1)

    if out_csv is not None:
        out_path = Path(out_csv)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(
                fh,
                fieldnames=["session", "task", "app", "steps", "elapsed_s", "interrupted", "healed", "synthetic"],
            )
            writer.writeheader()
            writer.writerows(rows)

    return {
        "synthetic": True,
        "sessions": sessions,
        "total_runs": len(rows) - len(perturbations),
        "heal_rate": round(heal_rate, 4),
        "interruptions_per_task": round(interrupts_per_task, 4),
        "csv": str(out_csv) if out_csv is not None else None,
        "rows": rows,
    }
