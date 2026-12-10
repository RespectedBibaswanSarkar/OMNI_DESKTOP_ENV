import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_cli_import_does_not_load_orchestrator():
    code = "import sys, omni.main; print('omni.orchestrator.engine' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "False"


def test_uia_input_calls_use_short_wait():
    src = (ROOT / "omni" / "control" / "backends" / "uia.py").read_text(encoding="utf-8")
    calls = [l for l in src.splitlines() if re.search(r"\b(auto|control)\.(SendKeys|Click)\(", l)]
    assert len(calls) >= 4
    for line in calls:
        assert "waitTime=" in line, line
    m = re.search(r"^_INPUT_WAIT\s*=\s*([0-9.]+)", src, re.M)
    assert m and float(m.group(1)) < 0.5