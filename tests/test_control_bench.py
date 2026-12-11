from types import SimpleNamespace as NS

from bench.control_bench import Task, run_bench, wilson
from omni.control import Action


class FakeLadder:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    def execute(self, action, app=None, check=None):
        self.calls.append(action.kind)
        return NS(ok=self.ok, verified=self.ok, uncertain=False, detail="fake")


def test_wilson_interval_brackets_the_rate_and_handles_zero():
    lo, hi = wilson(8, 10)
    assert lo < 0.8 < hi
    assert wilson(0, 0) == (0.0, 1.0)
    assert wilson(10, 10)[1] == 1.0


def test_pass_comes_from_the_independent_checker_not_the_ladder():
    task = Task("t", [(Action("wait", seconds=0.0), None)], lambda lad: (False, "checker says no"))
    out = run_bench([task], lambda arm: FakeLadder(ok=True), ["default"], reps=2, setup=lambda: None)
    rec = out["records"][0]
    assert rec["ladder_ok"] is True and rec["passed"] is False
    assert out["summary"]["default"]["t"]["passed"] == 0


def test_every_arm_and_rep_is_recorded_and_arms_get_their_own_ladder():
    made = []
    def factory(arm):
        made.append(arm)
        return FakeLadder()
    task = Task("t", [(Action("wait", seconds=0.0), None)], lambda lad: (True, "ok"))
    out = run_bench([task], factory, ["default", "unsafe-retry"], reps=3, setup=lambda: None)
    assert made == ["default", "unsafe-retry"]
    assert len(out["records"]) == 6
    assert out["summary"]["unsafe-retry"]["t"]["passed"] == 3