from __future__ import annotations

import csv

from omni.ampl.mcp.eval import run_ampl_eval
from omni.main import main


def test_ampl_eval_writes_synthetic_csv(tmp_path):
    csv_path = tmp_path / "ampl_eval.csv"
    res = run_ampl_eval(out_csv=csv_path, sessions=2)
    assert res["synthetic"] is True
    assert res["heal_rate"] == 1.0
    assert csv_path.exists()
    with csv_path.open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) > 0
    assert all(r["synthetic"] == "true" for r in rows)


def test_ampl_eval_cli(tmp_path):
    csv_path = tmp_path / "cli_eval.csv"
    rc = main(["ampl-eval", "--out", str(csv_path), "--sessions", "2"])
    assert rc == 0
    assert csv_path.exists()
