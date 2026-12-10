from __future__ import annotations

import os
import subprocess
import sys
import time
from types import SimpleNamespace

import psutil
import pytest

from omni.resources import (
    PROFILES, HardMemoryBudget, ProcessActuator, ResourceController, RuleController, SafeSelector,
    SystemSample, TargetRegistry, responsiveness_probe, scheduler_reward,
)
from omni.resources.controller import shield, to_features


def sample(cpu=10.0, pressure=0.0, battery=None, plugged=True, avail=4000.0, total=8000.0):
    return SystemSample(time.time(), cpu, total, avail, pressure, 0.0, battery,
                        None if battery is None else (not plugged), None)


# ------------------------------------------------------------------ fake psutil (Windows-like)
class AccessDenied(Exception):
    pass


class FakeProc:
    table: dict = {}
    deny = False

    def __init__(self, pid):
        if pid not in self.table:
            raise ProcessLookupError(pid)
        self.pid, self.state = pid, self.table[pid]

    def nice(self, value=None):
        if value is None:
            return self.state["nice"]
        if self.deny:
            raise AccessDenied()
        self.state["nice"] = value

    def ionice(self, ioclass=None, value=None):
        if ioclass is None:
            return self.state["io"]
        self.state["io"] = ioclass

    def cpu_affinity(self, cpus=None):
        if cpus is None:
            return list(self.state["cpus"])
        self.state["cpus"] = list(cpus)


def fake_ps():
    FakeProc.table = {7: {"nice": 0x20, "io": 2, "cpus": [0, 1, 2, 3]}}
    FakeProc.deny = False
    return SimpleNamespace(Process=FakeProc, NORMAL_PRIORITY_CLASS=0x20, BELOW_NORMAL_PRIORITY_CLASS=0x4000,
                           ABOVE_NORMAL_PRIORITY_CLASS=0x8000, IDLE_PRIORITY_CLASS=0x40,
                           IOPRIO_NORMAL=2, IOPRIO_LOW=1, IOPRIO_VERYLOW=0)


def test_windows_style_priority_class_applied_verified_and_restored():
    act = ProcessActuator(fake_ps(), platform="win32")
    report = act.apply([7], "throttle")
    assert report.applied and report.results[0].verified
    assert FakeProc.table[7]["nice"] == 0x4000 and FakeProc.table[7]["io"] == 1
    assert FakeProc.table[7]["cpus"] == [0, 1]                       # cpu_fraction 0.5 of 4 CPUs
    assert act.restore()[0]["restored"] is True
    assert FakeProc.table[7] == {"nice": 0x20, "io": 2, "cpus": [0, 1, 2, 3]}


def test_denied_change_is_reported_not_claimed():
    ps = fake_ps()
    FakeProc.deny = True
    report = ProcessActuator(ps, platform="win32").apply([7], "throttle")
    assert not report.applied and report.results[0].errors["nice"] == "AccessDenied"


def test_dry_run_changes_nothing_and_never_counts_as_applied():
    ps = fake_ps()
    report = ProcessActuator(ps, platform="win32").apply([7], "eco", dry_run=True)
    assert not report.applied and FakeProc.table[7]["nice"] == 0x20


def test_missing_process_is_an_error_entry_not_an_exception():
    report = ProcessActuator(fake_ps(), platform="win32").apply([999], "throttle")
    assert not report.applied and "process" in report.results[0].errors


def test_real_process_priority_is_changed_and_read_back():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        act = ProcessActuator()
        report = act.apply([child.pid], "throttle")
        assert report.applied
        assert psutil.Process(child.pid).nice() == act._desired_nice(PROFILES["throttle"])
        restored = act.restore()
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            assert restored                                              # may legitimately fail to lower nice
        else:
            assert restored[0]["restored"] is True
    finally:
        child.kill()
        child.wait()


# ------------------------------------------------------------------------------- targets
def test_target_registry_only_touches_own_user_ollama_and_registered_pids():
    procs = [
        SimpleNamespace(info={"pid": 1, "name": "ollama", "username": "me"}),
        SimpleNamespace(info={"pid": 2, "name": "ollama_llama_server", "username": "me"}),
        SimpleNamespace(info={"pid": 3, "name": "chrome", "username": "me"}),
        SimpleNamespace(info={"pid": 4, "name": "ollama", "username": "someone_else"}),
        SimpleNamespace(info={"pid": 5, "name": "python", "username": "me"}),
    ]

    class P:
        def __init__(self, pid=None): self.pid = pid
        def username(self): return "me"
        def children(self, recursive=True): return [SimpleNamespace(pid=42)]

    ps = SimpleNamespace(Process=P, process_iter=lambda attrs: procs)
    reg = TargetRegistry(ps, extra_pids=[77])
    groups = reg.groups()
    assert groups["inference"] == [1, 2] and groups["children"] == [42] and groups["registered"] == [77]
    assert sorted(reg.pids()) == [1, 2, 42, 77]
    assert "self" not in groups


# -------------------------------------------------------------------------------- budget
def fake_mem(total_mb, avail_mb, swap=0.0):
    vm = SimpleNamespace(total=int(total_mb * 1024 * 1024), available=int(avail_mb * 1024 * 1024))
    return SimpleNamespace(virtual_memory=lambda: vm, swap_memory=lambda: SimpleNamespace(percent=swap))


def test_budget_never_exceeds_what_the_machine_can_spare():
    b = HardMemoryBudget(fake_mem(8192, 3072))                    # reserve 1024 -> 2048 spare
    assert b.budget_mb() == pytest.approx(2048.0)
    ok = b.admit(1500, {}, evict=lambda k: True)
    refused = b.admit(3000, {}, evict=lambda k: True)
    assert ok.ok and not refused.ok and "refused" in refused.reason


def test_admit_evicts_in_order_and_stays_within_budget():
    b = HardMemoryBudget(fake_mem(8192, 3072))
    evicted = []
    d = b.admit(3000, {"a": 1500.0, "b": 800.0}, evict=lambda k: evicted.append(k) or True, evict_order=["a", "b"])
    assert d.ok and d.evicted == ["a"] and d.resident_mb + d.size_mb <= d.budget_mb


def test_admit_respects_keep_and_failed_evictions():
    b = HardMemoryBudget(fake_mem(8192, 3072))
    d = b.admit(3000, {"a": 1500.0, "b": 800.0}, evict=lambda k: False, keep=["b"])
    assert not d.ok and d.evicted == []


def test_budget_shrinks_with_pressure():
    calm = HardMemoryBudget(fake_mem(16000, 12000)).budget_mb()
    tight = HardMemoryBudget(fake_mem(16000, 1800, swap=80.0)).budget_mb()
    assert tight < calm


# ------------------------------------------------------------------ controller decisions
def test_rule_controller_table():
    r = RuleController()
    assert r.decide(sample(), False, False)[0] == "balanced"
    assert r.decide(sample(), False, True)[0] == "boost"
    assert r.decide(sample(pressure=0.9), False, False)[0] == "throttle"
    assert r.decide(sample(pressure=0.9), False, True)[0] == "balanced"
    assert r.decide(sample(cpu=75), True, False)[0] == "throttle"
    assert r.decide(sample(battery=10, plugged=False), False, False)[0] == "eco"


def test_shield_overrides_unsafe_proposals():
    assert shield("throttle", sample(), user_waiting=True)[0] == "balanced"
    assert shield("boost", sample(pressure=0.9), user_waiting=False)[0] == "balanced"
    assert shield("eco", sample(), user_waiting=False)[0] == "throttle"
    assert shield("balanced", sample(), user_waiting=False) == ("balanced", None)


def _feed(sel, source, reward, n):
    s = sample()
    f = to_features(s)
    choice = sel.choose(s, f, False, False)
    choice.source = source
    for _ in range(n):
        sel.record(choice, f, reward)


def test_selector_uses_rules_until_trained_then_falls_back_if_learned_is_worse():
    sel = SafeSelector(min_updates=5, epsilon=0.0, seed=1, min_compare=8)
    s, f = sample(), to_features(sample())
    assert all(sel.choose(s, f, False, False).source == "rule" for _ in range(20))     # untrained
    _feed(sel, "rule", 0.8, 12)
    _feed(sel, "learned", 0.2, 12)
    assert sel.trained() and sel.fallback is True
    assert all(sel.choose(s, f, False, False).source == "rule" for _ in range(30))     # epsilon=0 -> rules only


def test_selector_keeps_learned_policy_when_it_is_at_least_as_good():
    sel = SafeSelector(min_updates=5, epsilon=0.0, seed=1, min_compare=8)
    _feed(sel, "rule", 0.5, 12)
    _feed(sel, "learned", 0.7, 12)
    assert sel.fallback is False
    s, f = sample(), to_features(sample())
    assert any(sel.choose(s, f, False, False).source == "learned" for _ in range(10))


class RecordingActuator:
    def __init__(self, applied):
        self.applied, self.calls = applied, []
    def apply(self, pids, profile, dry_run=False):
        from omni.resources.actuator import ActuationReport, PidResult
        self.calls.append((list(pids), profile, dry_run))
        return ActuationReport(profile if isinstance(profile, str) else profile.name, dry_run,
                               [PidResult(1, ok=self.applied, verified=self.applied)])
    def restore(self): return []


def _controller(applied, dry_run=False):
    targets = SimpleNamespace(pids=lambda: [1], groups=lambda: {})
    sel = SafeSelector(min_updates=0, epsilon=0.0, seed=0)
    return ResourceController(RecordingActuator(applied), targets, sel, sensor=sample, probe=lambda: 0.9, dry_run=dry_run)


def test_controller_learns_only_from_applied_decisions():
    applied = _controller(True)
    applied.tick(user_waiting=True)
    assert applied.observe() is not None and applied.selector.updates == 1
    unapplied = _controller(False)
    unapplied.tick(user_waiting=True)
    assert unapplied.observe() is None and unapplied.selector.updates == 0


def test_controller_tick_passes_real_targets_and_profile():
    c = _controller(True)
    result = c.tick(user_waiting=True)
    assert c.actuator.calls == [([1], "boost", False)] and result.applied


# ---------------------------------------------------------------------------- reward + probe
def test_scheduler_reward_is_bounded_and_monotonic():
    assert 0.0 <= scheduler_reward(0.0, 1.0) <= scheduler_reward(1.0, 0.0) <= 1.0
    assert scheduler_reward(0.9, 0.1) > scheduler_reward(0.3, 0.1)
    assert scheduler_reward(0.5, 0.2, task_reward=1.0) > scheduler_reward(0.5, 0.2, task_reward=0.0)


def test_responsiveness_probe_reflects_preemption():
    ticks = iter(range(10_000))
    wall = lambda: next(ticks) * 0.001                  # advances 1 ms per call
    assert responsiveness_probe(clock=wall, cpu_clock=lambda: 0.0) == 0.0          # never got CPU
    cpu_ticks = iter(range(10_000))
    fast_cpu = lambda: next(cpu_ticks) * 1.0               # CPU time advances far faster than wall time
    assert responsiveness_probe(clock=wall, cpu_clock=fast_cpu) == 1.0             # clamps to 1.0
    live = responsiveness_probe()
    assert 0.0 <= live <= 1.0
