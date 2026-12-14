from types import SimpleNamespace as NS
import pytest
from bench.verify_study import run_study, SENTENCE


class L:
    def __init__(self, v, seen):
        self.v, self.seen = v, seen

    def execute(self, action, app=None, check=None):
        self.seen.append((self.v, check is not None))
        return NS(ok=True, verified=True, uncertain=False)


def test_only_the_loose_verifier_gets_a_check_override(tmp_path):
    seen = []
    run_study(lambda v: L(v, seen), reps=1, docs=tmp_path, close=lambda: None)
    assert seen and all(flag == (v == "loose") for v, flag in seen)


def test_ladder_ok_but_file_wrong_counts_as_false_positive(tmp_path):
    out = run_study(lambda v: L(v, []), reps=2, docs=tmp_path, close=lambda: None)
    assert out["summary"]["loose"]["trap"]["false_positive"] == 2
    assert out["summary"]["strict"]["trap"]["n"] == 2


def test_trap_writes_a_stale_file_and_cleans_it_up(tmp_path):
    run_study(lambda v: L(v, []), reps=1, docs=tmp_path, close=lambda: None,
              conditions=("trap",), verifiers=("strict",))
    assert not (tmp_path / (SENTENCE + ".txt")).exists()


def test_refuses_to_touch_an_unexpected_file(tmp_path):
    (tmp_path / (SENTENCE + ".txt")).write_text("my real notes", encoding="utf-8")
    with pytest.raises(RuntimeError):
        run_study(lambda v: L(v, []), reps=1, docs=tmp_path, close=lambda: None)
    assert (tmp_path / (SENTENCE + ".txt")).read_text(encoding="utf-8") == "my real notes"