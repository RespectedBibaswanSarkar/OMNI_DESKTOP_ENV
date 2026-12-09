from __future__ import annotations

import time
from typing import Any, Callable

from omni.ampl.mcp.loop import OperateResult, operate
from omni.ampl.mcp.memory import AppModelMemory
from omni.desktop.tracker import AtspiTracker
from omni.modules.ampl import AMPL
from omni.modules.descriptor import AppDescriptor
from omni.modules.library import ModuleLibrary, ModuleSpec
from omni.orchestrator.appmap import AppMapper
from omni.orchestrator.taskgraph import KRLSSchedulerBridge, ScheduleResult, Task


def build_appmodel_library(memory: AppModelMemory) -> ModuleLibrary:
    """Build a dynamic ModuleLibrary with one appmodel:<desktop_id> module per learned app."""
    specs: list[ModuleSpec] = []
    for app in memory.list_apps():
        rows = memory.row_count(app)
        size_mb = 0.5 + rows * 0.002
        specs.append(
            ModuleSpec(
                id=f"appmodel:{app}",
                name=f"AppModel ({app})",
                kind="tool-schema",
                size_mb=size_mb,
                params_m=0.0,
                covers={"window-control": 0.85, "forms": 0.60},
                description=f"Learned MCP model for {app}",
                tags=(app,),
            )
        )
    if not specs:
        return ModuleLibrary(())
    return ModuleLibrary(tuple(specs))


class AppModelResidency:
    """AMPL-managed RAM cache of learned app models with lazy SQLite reload."""

    def __init__(self, memory: AppModelMemory, budget_mb: float = 4.0) -> None:
        self.memory = memory
        self.budget_mb = float(budget_mb)
        self.ram_cache: dict[str, dict[str, Any]] = {}

    def sync(self, demand_by_app: dict[str, float] | None = None) -> list[str]:
        lib = build_appmodel_library(self.memory)
        if not lib.modules:
            return []
        ampl = AMPL(lib)
        desc = AppDescriptor(app_class="desktop", atspi_roles={"push button": 2, "entry": 1})
        plan = ampl.select(desc, budget_mb=self.budget_mb, resident_ids=list(self.ram_cache.keys()))
        for mod_id in plan.evict:
            self.ram_cache.pop(mod_id, None)
        for mod_id in plan.resident:
            if mod_id not in self.ram_cache:
                self._load(mod_id)
        return list(plan.resident)

    def _load(self, mod_id: str) -> dict[str, Any]:
        app = mod_id.split(":", 1)[1] if ":" in mod_id else mod_id
        data = {
            "app": app,
            "rows": self.memory.row_count(app),
        }
        self.ram_cache[mod_id] = data
        return data

    def get_model(self, app: str) -> dict[str, Any]:
        mod_id = f"appmodel:{app}"
        if mod_id in self.ram_cache:
            return self.ram_cache[mod_id]
        # Evicted or not yet resident: reload lazily from SQLite
        return self._load(mod_id)


class AmplExecutor:
    """Executes a P2 ScheduleResult: ui tasks via MCP operate(), others via registry."""

    def __init__(
        self,
        memory: AppModelMemory | None = None,
        tracker: AtspiTracker | None = None,
        app_mapper: AppMapper | None = None,
        scheduler_bridge: KRLSSchedulerBridge | None = None,
        residency: AppModelResidency | None = None,
        registry_runner: Callable[[Task], tuple[bool, str]] | None = None,
        autonomy: str = "ask-risky",
        apply_scheduler: bool = False,
    ) -> None:
        self.memory = memory or AppModelMemory()
        self.tracker = tracker
        self.app_mapper = app_mapper
        self.scheduler_bridge = scheduler_bridge or KRLSSchedulerBridge()
        self.residency = residency or AppModelResidency(self.memory)
        self.registry_runner = registry_runner
        self.autonomy = autonomy
        self.apply_scheduler = apply_scheduler

    def execute_schedule(
        self,
        tasks: list[Task],
        schedule_res: ScheduleResult,
        running_apps: list[str] | None = None,
    ) -> dict[str, Any]:
        by_id = {t.id: t for t in tasks}
        ordered_slots = sorted(schedule_res.slots, key=lambda s: (s.start_s, s.lane))
        results: list[dict[str, Any]] = []
        needs_input: dict[str, Any] | None = None
        all_ok = True

        for slot in ordered_slots:
            task = by_id[slot.task_id]
            task.status = "running"

            if task.kind == "ui":
                target_app = task.app
                if not target_app and self.app_mapper is not None:
                    mapped = self.app_mapper.map_task(
                        task.text,
                        task_kind=task.kind,
                        running_apps=running_apps,
                        reversible=(task.risk != "consequential"),
                    )
                    target_app = mapped.desktop_id
                    if mapped.needs_user:
                        task.status = "needs_input"
                        needs_input = {
                            "task_id": task.id,
                            "reason": "ambiguous_app",
                            "prompt": f"Which app should handle '{task.text}'?",
                            "choices": [
                                {"label": c.name, "value": c.desktop_id}
                                for c in mapped.alternatives
                            ],
                        }
                        all_ok = False
                        results.append({"task_id": task.id, "kind": task.kind, "success": False, "needs_input": needs_input})
                        break

                self.residency.get_model(target_app or "desktop")
                self.residency.sync({target_app: 1.0} if target_app else None)

                decision, feats, _act = self.scheduler_bridge.before_ui_task(
                    apply_scheduler=self.apply_scheduler
                )
                t0 = time.monotonic()
                op_res: OperateResult = operate(
                    task.text,
                    target_app or "desktop",
                    tracker=self.tracker,
                    memory=self.memory,
                    autonomy=self.autonomy,
                )
                elapsed = time.monotonic() - t0
                self.scheduler_bridge.after_ui_task(task, feats, decision, op_res.verified, elapsed)
                if self.app_mapper is not None and target_app:
                    self.app_mapper.record_outcome(task.kind, target_app, op_res.success)

                if op_res.interrupted:
                    task.status = "needs_input"
                    needs_input = op_res.needs_input
                    all_ok = False
                    results.append({"task_id": task.id, "kind": task.kind, "success": False, "needs_input": needs_input})
                    break

                task.status = "completed" if op_res.success else "failed"
                if not op_res.success:
                    all_ok = False
                results.append({"task_id": task.id, "kind": task.kind, "success": op_res.success, "steps": op_res.steps})
            else:
                if self.registry_runner is not None:
                    ok, msg = self.registry_runner(task)
                else:
                    ok, msg = True, f"executed {task.kind}"
                task.status = "completed" if ok else "failed"
                if not ok:
                    all_ok = False
                results.append({"task_id": task.id, "kind": task.kind, "success": ok, "output": msg})

        return {
            "success": all_ok,
            "results": results,
            "needs_input": needs_input,
        }
