from bench.resource_arms import ARMS, arm_order, main, summarize


def test_every_arm_goes_first_equally_often():
    firsts = [arm_order(r)[0] for r in range(len(ARMS) * 2)]
    assert all(firsts.count(a) == 2 for a in ARMS)


def test_each_rep_runs_every_arm_exactly_once():
    for rep in range(7):
        assert sorted(arm_order(rep)) == sorted(ARMS)


def test_summarize_counts_reps_better_than_baseline():
    rows = {
        "baseline": [{"n": 10, "p95_ms": 100.0}, {"n": 10, "p95_ms": 200.0}],
        "rules": [{"n": 50, "p95_ms": 20.0}, {"n": 50, "p95_ms": 250.0}],
    }
    out = summarize(rows)
    assert out["rules"]["reps_better_than_baseline"] == 1
    assert out["baseline"]["median_p95_ms"] == 150.0
    assert out["rules"]["mean_n"] == 50.0


def test_smoke_all_arms_run():
    assert main(["--loads", "2", "--seconds", "0.3", "--reps", "1", "--warmup-ticks", "3"]) == 0