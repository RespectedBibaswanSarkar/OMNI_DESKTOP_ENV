from __future__ import annotations

from fastapi.testclient import TestClient

from omni.ampl.mcp.memory import AppModelMemory
from omni.ampl.mcp.residency import AmplExecutor
from omni.api.app import app
from omni.llm.client import LLMClient
from omni.local_models import LocalModelCenter
from omni.pipeline import OmniPipeline, TaskRecord


def test_pipeline_uses_ampl_executor_for_multi_task_and_legacy_for_single(tmp_path):
    called = []

    class FakeExec(AmplExecutor):
        def execute_schedule(self, tasks, schedule_res, running_apps=None):
            called.append([t.id for t in tasks])
            return {"success": True, "results": [], "needs_input": None}

    mem = AppModelMemory(tmp_path / "appmodels.db")
    pipe = OmniPipeline(
        workspace_root=tmp_path / "ws",
        model_center=LocalModelCenter(url="http://127.0.0.1:1"),
        llm=LLMClient(mock=True, cache_dir=tmp_path / "cache"),
        offline=True,
        app_model_memory=mem,
        ampl_executor=FakeExec(memory=mem),
    )

    rec_multi = TaskRecord(task_id="m1", goal="draft notes and notify me", created=1.0)
    out_multi = pipe.run_task(rec_multi)
    assert len(called) == 1
    assert out_multi["graph"]["status"] == "completed"
    assert len(out_multi["graph"]["tasks"]) == 2
    assert "slots" in out_multi["graph"]["schedule"]

    rec_single = TaskRecord(task_id="s1", goal="Create a demo project.", created=1.0)
    out_single = pipe.run_task(rec_single)
    assert len(called) == 1  # untouched legacy path
    assert out_single["graph"]["tasks"][0]["kind"] == "gen"


def test_api_graph_appmodels_and_autonomy_settings(monkeypatch):
    monkeypatch.setenv("OMNI_LLM_MOCK", "1")
    with TestClient(app) as client:
        sub = client.post("/api/tasks", json={"goal": "Create a demo project."})
        assert sub.status_code == 200
        tid = sub.json()["task_id"]

        task_resp = client.get(f"/api/tasks/{tid}")
        assert task_resp.status_code == 200
        graph = task_resp.json()["graph"]
        assert set(graph.keys()) >= {"tasks", "schedule", "status", "needs_input"}

        models_resp = client.get("/api/appmodels")
        assert models_resp.status_code == 200
        assert "models" in models_resp.json()

        s_get = client.get("/api/settings")
        assert s_get.status_code == 200
        assert s_get.json()["settings"]["autonomy"] in {"ask-risky", "ask-always"}

        s_bad = client.post("/api/settings", json={"autonomy": "yolo"})
        assert s_bad.status_code == 400

        s_ok = client.post("/api/settings", json={"autonomy": "ask-always"})
        assert s_ok.status_code == 200
        assert app.state.pipeline.autonomy == "ask-always"
        # restore default
        client.post("/api/settings", json={"autonomy": "ask-risky"})
