from types import SimpleNamespace as NS
from omni.control.backends import uia
from bench.typing_study import run_study, CELLS, TEXTS


class L:
    def __init__(self, garble=False):
        self.garble, self.text, self.intervals = garble, "", []

    def execute(self, action, app=None, check=None):
        if action.kind == "type":
            self.text = action.text[1:] if self.garble else action.text
            self.intervals.append(uia._TYPE_INTERVAL)
        return NS(ok=True, verified=True, uncertain=False)

    def observe(self, app=None):
        return NS(elements=[NS(role="document", value=self.text)])


def test_one_record_per_cell_text_and_rep():
    out = run_study(L(), reps=2, close=lambda: None, pause=0.0)
    assert len(out["records"]) == len(CELLS) * len(TEXTS) * 2


def test_exactness_is_judged_by_what_the_document_holds():
    out = run_study(L(garble=True), reps=1, close=lambda: None, pause=0.0)
    assert all(not r["exact"] for r in out["records"])
    out = run_study(L(), reps=1, close=lambda: None, pause=0.0)
    assert all(r["exact"] for r in out["records"])


def test_the_interval_is_applied_per_cell_and_restored():
    before = uia._TYPE_INTERVAL
    lad = L()
    run_study(lad, reps=1, close=lambda: None, pause=0.0)
    assert {0.01, 0.03, 0.05} <= set(lad.intervals)
    assert uia._TYPE_INTERVAL == before