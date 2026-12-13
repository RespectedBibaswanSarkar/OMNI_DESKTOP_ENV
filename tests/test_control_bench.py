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

def test_type_and_save_checker_reads_the_file_from_disk(tmp_path):
    from bench.control_bench import make_type_and_save_task
    task = make_type_and_save_task(tmp_path, "run1")
    assert task.id == "type-and-save"
    ok, detail = task.check(None)
    assert ok is False and "missing" in detail
    (tmp_path / "omni_run1.txt").write_text("hello from OMNI bench", encoding="utf-8")
    ok, detail = task.check(None)
    assert ok is True
    (tmp_path / "omni_run1.txt").write_text("something else", encoding="utf-8")
    assert task.check(None)[0] is False


def test_type_and_save_steps_use_replace_for_the_file_name_box(tmp_path):
    from bench.control_bench import make_type_and_save_task
    task = make_type_and_save_task(tmp_path, "run2")
    kinds = [(a.kind, a.target, a.mode) for a, _app in task.steps]
    assert ("type", "File name:", "replace") in kinds
    assert any(a.kind == "click" and a.target == "Save" for a, _ in task.steps)

def test_save_click_asks_for_a_button(tmp_path):
    from bench.control_bench import make_type_and_save_task
    task = make_type_and_save_task(tmp_path, "run3")
    save = [a for a, _ in task.steps if a.kind == "click" and a.target == "Save"][0]
    assert save.role == "button"

def test_suggested_name_save_task_checks_the_exact_file(tmp_path):
    from bench.control_bench import make_suggested_name_save_task
    task = make_suggested_name_save_task(tmp_path)
    assert task.id == "type-and-save-suggested"
    assert not any(a.kind == "type" and a.target == "File name:" for a, _ in task.steps)
    ok, detail = task.check(None)
    assert ok is False and "missing" in detail
    (tmp_path / "hello from OMNI bench.txt").write_text("hello from OMNI bench", encoding="utf-8")
    assert task.check(None)[0] is True
    task.cleanup()
    assert not (tmp_path / "hello from OMNI bench.txt").exists()
    assert (tmp_path).exists()


def test_cleanup_removes_only_the_one_exact_file(tmp_path):
    from bench.control_bench import make_suggested_name_save_task
    other = tmp_path / "hello other.txt"
    other.write_text("keep me", encoding="utf-8")
    task = make_suggested_name_save_task(tmp_path)
    task.cleanup()
    assert other.exists()

def test_explorer_create_folder_checks_the_directory_on_disk(tmp_path):
    from bench.control_bench import make_explorer_create_task
    task = make_explorer_create_task(tmp_path, "r1")
    assert task.id == "explorer-create-folder"
    assert task.check(None)[0] is False
    (task.folder / "omni_dir_r1").mkdir()
    assert task.check(None)[0] is True


def test_explorer_rename_checks_content_and_that_the_old_name_is_gone(tmp_path):
    from bench.control_bench import make_explorer_rename_task
    task = make_explorer_rename_task(tmp_path, "r1")
    assert (task.folder / "a.txt").read_text(encoding="utf-8") == "probe"      # setup wrote it
    assert task.check(None)[0] is False
    (task.folder / "b.txt").write_text("probe", encoding="utf-8")
    assert task.check(None)[0] is False                                    # a.txt still exists
    (task.folder / "a.txt").unlink()
    assert task.check(None)[0] is True

def test_explorer_create_task_types_the_name_raw(tmp_path):
    from bench.control_bench import make_explorer_create_task
    task = make_explorer_create_task(tmp_path, "r9")
    assert any(a.kind == "type" and a.mode == "raw" and a.text == "omni_dir_r9" for a, _ in task.steps)

def test_factories_are_called_once_per_rep_and_arms_alternate():
    from bench.control_bench import run_bench_factories
    calls = []
    def factory(rep):
        calls.append(rep)
        return Task("t", [(Action("wait", seconds=0.0), None)], lambda lad: (True, "ok"))
    made = []
    def make(arm):
        made.append(arm)
        return FakeLadder()
    out = run_bench_factories([factory], make, ["default", "unsafe-retry"], reps=3, setup=lambda: None)
    assert calls == [0, 0, 1, 1, 2, 2]
    arms_per_rep = [sorted(r["arm"] for r in out["records"] if r["rep"] == k) for k in range(3)]
    assert arms_per_rep == [["default", "unsafe-retry"]] * 3
    assert made == ["default", "unsafe-retry"]

def test_arm_order_rotates_between_reps():
    from bench.control_bench import run_bench_factories
    f = lambda rep: Task("t", [(Action("wait", seconds=0.0), None)], lambda lad: (True, "ok"))
    out = run_bench_factories([f], lambda arm: FakeLadder(), ["default", "unsafe-retry"], reps=4, setup=lambda: None)
    assert [r["arm"] for r in out["records"]] == [
        "default", "unsafe-retry", "unsafe-retry", "default",
        "default", "unsafe-retry", "unsafe-retry", "default"]


def test_paired_counts_show_who_won_each_rep():
    from bench.control_bench import run_bench_factories
    state = {"n": 0}
    def check(lad):
        state["n"] += 1
        return (state["n"] % 2 == 0, "x")       # first arm in a rep fails, second passes
    f = lambda rep: Task("t", [(Action("wait", seconds=0.0), None)], check)
    out = run_bench_factories([f], lambda arm: FakeLadder(), ["default", "unsafe-retry"], reps=2, setup=lambda: None)
    p = out["paired"]["t"]
    assert p["both_pass"] + p["both_fail"] + p["only_default"] + p["only_unsafe-retry"] == 2


def test_explorer_cleanup_is_called_for_tasks_that_have_it():
    from bench.control_bench import run_bench_factories
    closed = []
    def factory(rep):
        t = Task("t", [(Action("wait", seconds=0.0), None)], lambda lad: (True, "ok"))
        t.after = lambda: closed.append(rep)
        return t
    run_bench_factories([factory], lambda arm: FakeLadder(), ["default", "unsafe-retry"], reps=2, setup=lambda: None)
    assert closed == [0, 0, 1, 1]

def test_each_record_is_saved_as_soon_as_it_finishes(tmp_path):
    import json
    from bench.control_bench import run_bench_factories
    f = lambda rep: Task("t", [(Action("wait", seconds=0.0), None)], lambda lad: (True, "ok"))
    log = tmp_path / "records.jsonl"
    run_bench_factories([f], lambda arm: FakeLadder(), ["default", "unsafe-retry"], reps=2,
                        setup=lambda: None, save_to=log)
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 4 and {r["arm"] for r in rows} == {"default", "unsafe-retry"}

def test_paint_task_clicks_pencil_then_a_colour():
    from bench.control_bench import make_paint_color_task
    task = make_paint_color_task()
    assert task.id == "paint-select-tool-and-color"
    targets = [a.target for a, _ in task.steps if a.kind == "click"]
    assert targets == ["Pencil", "Red"]