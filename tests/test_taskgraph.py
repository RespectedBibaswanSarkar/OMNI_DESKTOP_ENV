from __future__ import annotations

import json

from omni.context.features import ContextSnapshot
from omni.orchestrator.taskgraph import (
    KRLSSchedulerBridge,
    LatencyTable,
    Task,
    decompose,
    schedule,
)
from omni.scheduler.context import ScheduleFeatures


def test_required_critical_path_schedule():
    tasks = [
        Task(id="gen_tex", text="Generate LaTeX", kind="gen", est_s=60.0),
        Task(id="open_code", text="Open VS Code", kind="ui", est_s=3.0),
        Task(id="play_song", text="Play song", kind="web", est_s=5.0),
        Task(id="overleaf", text="Open Overleaf", kind="ui", est_s=4.0, deps=["gen_tex"]),
        Task(id="notify", text="Notify user", kind="sys", est_s=1.0, deps=["overleaf", "play_song"]),
    ]

    res = schedule(tasks, pressure=0.2)
    by_id = {s.task_id: s for s in res.slots}

    assert by_id["gen_tex"].start_s == 0.0
    assert by_id["gen_tex"].lane.startswith("bg-")
    assert by_id["play_song"].start_s < by_id["overleaf"].start_s
    assert by_id["open_code"].start_s < by_id["overleaf"].start_s
    assert res.makespan == 65.0
    assert res.makespan < 73.0
    assert res.bg_lanes == 2

    high_p = schedule(tasks, pressure=0.9)
    assert high_p.bg_lanes == 1
    assert high_p.makespan >= res.makespan


def test_decompose_deterministic_fallback_and_iars_agent():
    tasks = decompose("generate report and open vscode then notify me")
    assert len(tasks) == 3
    assert tasks[0].kind == "gen"
    assert tasks[1].kind == "ui"
    assert tasks[2].kind == "sys"
    assert tasks[2].deps == ["t2"]
    assert all(t.agent for t in tasks)


def test_decompose_with_fake_llm():
    class FakeResult:
        text = json.dumps({
            "tasks": [
                {"id": "a", "text": "Draft notes", "kind": "gen", "deps": []},
                {"id": "b", "text": "Open editor", "kind": "ui", "deps": ["a"]},
            ]
        })

    class FakeLLM:
        is_mock = False

        def complete(self, prompt, **kwargs):
            assert kwargs.get("think") is False
            assert kwargs.get("params", {}).get("temperature") == 0.1
            return FakeResult()

    tasks = decompose("draft notes and open editor", llm=FakeLLM())
    assert [t.id for t in tasks] == ["a", "b"]
    assert tasks[1].deps == ["a"]


def test_krls_bridge_and_latency_table(tmp_path):
    lat = LatencyTable(alpha=0.5, path=tmp_path / "lat.json")
    assert lat.get("ui", "code") == 3.0

    bridge = KRLSSchedulerBridge(latency_table=lat)
    feats = ScheduleFeatures(0.2, 0.1, 0.3, 0.2, 1.0, 0.1)
    pressure, _ = bridge.system_pressure(ContextSnapshot(timestamp=0.0), features=feats)
    assert pressure == 0.3

    decision, _, actuated = bridge.before_ui_task(features=feats, apply_scheduler=False)
    assert actuated is False
    task = Task(id="t1", text="Open code", kind="ui", est_s=3.0, app="code")
    reward = bridge.after_ui_task(task, feats, decision, verified=True, latency_s=1.0)
    assert reward > 0.0
    assert bridge.policy.updates == 1
    assert lat.get("ui", "code") == 2.0
