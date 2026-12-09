from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from omni.context.features import ContextSnapshot, prior_vector
from omni.llm.client import LLMClient
from omni.routing.iars import IARS
from omni.scheduler.context import ScheduleFeatures, collect_features
from omni.scheduler.policy import KRLSPolicy, SchedulerDecision

TASK_KINDS = ("ui", "gen", "web", "sys")

DEFAULT_PRIORS: dict[str, float] = {
    "ui": 3.0,
    "web": 5.0,
    "sys": 1.0,
    "gen": 40.0,
}

TASK_GRAPH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "tasks": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "text": {"type": "string"},
                    "kind": {"type": "string", "enum": ["ui", "gen", "web", "sys"]},
                    "deps": {"type": "array", "items": {"type": "string"}},
                    "weight": {"type": "number"},
                    "risk": {"type": "string"},
                    "app": {"type": "string"},
                },
                "required": ["id", "text", "kind"],
            },
        }
    },
    "required": ["tasks"],
}

_SPLIT_RE = re.compile(r"\s+\b(and then|then|and)\b\s+|\s*;\s*", re.IGNORECASE)
_GEN_RE = re.compile(r"\b(write|generate|draft|latex|tex|essay|summarize|report|article|poem|script|create|build|implement|project|module)\b", re.I)
_WEB_RE = re.compile(r"\b(search|play|youtube|spotify|browser|web|url|http|google|music|song|video)\b", re.I)
_SYS_RE = re.compile(r"\b(notify|notification|volume|brightness|workspace|kill|sleep|timer|remind|mute)\b", re.I)
_UI_RE = re.compile(r"\b(click|type|press|select|menu|button|window|dialog|overleaf|focus|scroll|vscode|editor|open)\b", re.I)


@dataclass
class Task:
    id: str
    text: str
    kind: str
    est_s: float = 3.0
    weight: float = 1.0
    deps: list[str] = field(default_factory=list)
    risk: str = "reversible"
    agent: str = ""
    app: str = ""
    status: str = "pending"

    def __post_init__(self) -> None:
        if self.kind not in TASK_KINDS:
            raise ValueError(f"Invalid task kind: {self.kind!r}")
        self.est_s = max(0.01, float(self.est_s))
        self.weight = float(self.weight)
        self.deps = list(self.deps)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "kind": self.kind,
            "est_s": round(self.est_s, 3),
            "weight": round(self.weight, 3),
            "deps": list(self.deps),
            "risk": self.risk,
            "agent": self.agent,
            "app": self.app,
            "status": self.status,
        }


class LatencyTable:
    """EMA latency tracker per (kind, app) with fixed priors."""

    def __init__(self, alpha: float = 0.3, path: Path | None = None) -> None:
        self.alpha = float(alpha)
        self.path = path
        self.values: dict[tuple[str, str], float] = {}
        if path is not None and path.exists():
            self._load()

    def get(self, kind: str, app: str = "") -> float:
        app_key = (app or "").strip().lower()
        if app_key and (kind, app_key) in self.values:
            return self.values[(kind, app_key)]
        if (kind, "") in self.values:
            return self.values[(kind, "")]
        return DEFAULT_PRIORS.get(kind, 3.0)

    def update(self, kind: str, app: str, observed_s: float) -> float:
        app_key = (app or "").strip().lower()
        obs = max(0.01, float(observed_s))
        prev = self.get(kind, app_key)
        ema = (1.0 - self.alpha) * prev + self.alpha * obs
        self.values[(kind, app_key)] = ema
        if app_key:
            kind_prev = self.get(kind, "")
            self.values[(kind, "")] = (1.0 - self.alpha) * kind_prev + self.alpha * obs
        if self.path is not None:
            self._save()
        return ema

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        serializable = {f"{k}::{a}": v for (k, a), v in self.values.items()}
        self.path.write_text(json.dumps(serializable, indent=2), encoding="utf-8")

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        for key, val in raw.items():
            if "::" in key:
                k, a = key.split("::", 1)
                self.values[(k, a)] = float(val)


def _classify_kind(text: str) -> str:
    if _SYS_RE.search(text):
        return "sys"
    if _WEB_RE.search(text):
        return "web"
    if _GEN_RE.search(text):
        return "gen"
    if _UI_RE.search(text):
        return "ui"
    return "gen"


def _deterministic_split(goal: str) -> list[tuple[str, list[str]]]:
    tokens = _SPLIT_RE.split(goal.strip())
    parts: list[tuple[str, str | None]] = []
    pending_sep: str | None = None
    for tok in tokens:
        if tok is None:
            continue
        low = tok.strip().lower()
        if low in {"and then", "then", "and"}:
            pending_sep = low
            continue
        cleaned = tok.strip(" \t\r\n,.;")
        if cleaned:
            parts.append((cleaned, pending_sep))
            pending_sep = None

    if not parts:
        parts = [(goal.strip(), None)]

    out: list[tuple[str, list[str]]] = []
    for idx, (text, sep) in enumerate(parts[:8]):
        deps = [f"t{idx}"] if sep in {"then", "and then"} and idx > 0 else []
        out.append((text, deps))
    return out


def decompose(
    goal: str,
    llm: LLMClient | None = None,
    iars: IARS | None = None,
    latency_table: LatencyTable | None = None,
    context_app: str = "",
) -> list[Task]:
    """Decompose a user goal into <=8 typed Tasks with IARS agents and latency priors."""
    router = iars or IARS()
    lat = latency_table or LatencyTable()
    raw_items: list[dict[str, Any]] | None = None

    if llm is not None and not llm.is_mock:
        prompt = (
            "Decompose the desktop user goal into at most 8 atomic tasks.\n"
            "Kinds: ui (GUI interaction/app open), gen (text/code generation), "
            "web (web search/media), sys (notifications/system settings).\n"
            f"Goal: {goal}"
        )
        try:
            res = llm.complete(
                prompt,
                params={"temperature": 0.1},
                fmt=TASK_GRAPH_SCHEMA,
                think=False,
                use_cache=False,
            )
            parsed = json.loads(res.text)
            candidate = parsed.get("tasks") if isinstance(parsed, dict) else None
            if isinstance(candidate, list) and candidate:
                raw_items = candidate[:8]
        except Exception:
            raw_items = None

    tasks: list[Task] = []
    seen_ids: set[str] = set()

    if raw_items is not None:
        for idx, item in enumerate(raw_items):
            tid = str(item.get("id") or f"t{idx + 1}")
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            kind = str(item.get("kind") or _classify_kind(text)).lower()
            if kind not in TASK_KINDS:
                kind = _classify_kind(text)
            deps = [str(d) for d in (item.get("deps") or []) if str(d) in seen_ids]
            app = str(item.get("app") or context_app)
            weight = float(item.get("weight", 1.0))
            risk = str(item.get("risk") or "reversible")
            phi = prior_vector(text, router.dim)
            agent = router.decide(phi, context_text=text).agent_id
            tasks.append(
                Task(
                    id=tid,
                    text=text,
                    kind=kind,
                    est_s=lat.get(kind, app),
                    weight=weight,
                    deps=deps,
                    risk=risk,
                    agent=agent,
                    app=app,
                )
            )
            seen_ids.add(tid)

    if not tasks:
        for idx, (text, deps) in enumerate(_deterministic_split(goal)):
            tid = f"t{idx + 1}"
            kind = _classify_kind(text)
            phi = prior_vector(text, router.dim)
            agent = router.decide(phi, context_text=text).agent_id
            tasks.append(
                Task(
                    id=tid,
                    text=text,
                    kind=kind,
                    est_s=lat.get(kind, context_app),
                    weight=1.0,
                    deps=deps,
                    risk="reversible",
                    agent=agent,
                    app=context_app,
                )
            )

    return tasks


@dataclass(frozen=True)
class ScheduledSlot:
    task_id: str
    lane: str
    start_s: float
    end_s: float
    priority: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "lane": self.lane,
            "start_s": round(self.start_s, 3),
            "end_s": round(self.end_s, 3),
            "priority": round(self.priority, 3),
        }


@dataclass(frozen=True)
class ScheduleResult:
    slots: list[ScheduledSlot]
    makespan: float
    bg_lanes: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "slots": [s.as_dict() for s in self.slots],
            "makespan": round(self.makespan, 3),
            "bg_lanes": self.bg_lanes,
        }


def schedule(tasks: list[Task], pressure: float = 0.0) -> ScheduleResult:
    """Critical-path list scheduling with event-driven lane assignment."""
    if not tasks:
        bg_count = 1 if pressure > 0.7 else 2
        return ScheduleResult(slots=[], makespan=0.0, bg_lanes=bg_count)

    by_id = {t.id: t for t in tasks}
    successors: dict[str, list[str]] = {t.id: [] for t in tasks}
    for t in tasks:
        for dep in t.deps:
            if dep in successors:
                successors[dep].append(t.id)

    cp_cache: dict[str, float] = {}

    def cp(tid: str) -> float:
        if tid in cp_cache:
            return cp_cache[tid]
        t = by_id[tid]
        succ_cp = max((cp(s) for s in successors[tid]), default=0.0)
        cp_cache[tid] = t.est_s + succ_cp
        return cp_cache[tid]

    priorities = {t.id: cp(t.id) * (1.0 + t.weight) for t in tasks}

    bg_count = 1 if float(pressure) > 0.7 else 2
    lanes: dict[str, float] = {"ui-0": 0.0}
    for idx in range(bg_count):
        lanes[f"bg-{idx}"] = 0.0

    finish_time: dict[str, float] = {}
    slots: list[ScheduledSlot] = []
    remaining = set(by_id.keys())

    while remaining:
        dep_ready = [
            by_id[tid]
            for tid in remaining
            if all(dep in finish_time for dep in by_id[tid].deps)
        ]
        if not dep_ready:
            raise ValueError("Cycle or missing dependency in task graph")

        def lanes_for(task: Task) -> list[str]:
            if task.kind == "ui":
                return ["ui-0"]
            return [f"bg-{i}" for i in range(bg_count)]

        def ready_at(task: Task) -> float:
            return max((finish_time[d] for d in task.deps), default=0.0)

        # Prefer any (lane, task) that can start immediately at lane's current free time.
        immediate: list[tuple[float, float, str, Task]] = []
        deferred: list[tuple[float, float, str, Task]] = []
        for task in dep_ready:
            r_time = ready_at(task)
            prio = priorities[task.id]
            for lane_name in lanes_for(task):
                free_at = lanes[lane_name]
                if r_time <= free_at:
                    immediate.append((free_at, -prio, lane_name, task))
                else:
                    deferred.append((r_time, -prio, lane_name, task))

        if immediate:
            immediate.sort(key=lambda item: (item[0], item[1], item[2], item[3].id))
            start_s, _neg_p, chosen_lane, chosen_task = immediate[0]
        else:
            deferred.sort(key=lambda item: (item[0], item[1], item[2], item[3].id))
            start_s, _neg_p, chosen_lane, chosen_task = deferred[0]

        end_s = start_s + chosen_task.est_s
        lanes[chosen_lane] = end_s
        finish_time[chosen_task.id] = end_s
        remaining.remove(chosen_task.id)
        slots.append(
            ScheduledSlot(
                task_id=chosen_task.id,
                lane=chosen_lane,
                start_s=start_s,
                end_s=end_s,
                priority=priorities[chosen_task.id],
            )
        )

    makespan = max((s.end_s for s in slots), default=0.0)
    return ScheduleResult(slots=slots, makespan=makespan, bg_lanes=bg_count)


class KRLSSchedulerBridge:
    """Connects task-graph execution to KRLSPolicy and LatencyTable."""

    def __init__(
        self,
        policy: KRLSPolicy | None = None,
        latency_table: LatencyTable | None = None,
    ) -> None:
        self.policy = policy or KRLSPolicy()
        self.latency_table = latency_table or LatencyTable()

    @staticmethod
    def system_pressure(
        snapshot: ContextSnapshot | None = None,
        features: ScheduleFeatures | None = None,
    ) -> tuple[float, ScheduleFeatures]:
        feats = features or collect_features(snapshot or ContextSnapshot(timestamp=0.0))
        pressure = max(feats.cpu_pressure, feats.mem_pressure)
        return pressure, feats

    def before_ui_task(
        self,
        snapshot: ContextSnapshot | None = None,
        features: ScheduleFeatures | None = None,
        apply_scheduler: bool = False,
    ) -> tuple[SchedulerDecision, ScheduleFeatures, bool]:
        feats = features or collect_features(snapshot or ContextSnapshot(timestamp=0.0))
        decision = self.policy.decide(feats)
        actuated = bool(apply_scheduler)
        return decision, feats, actuated

    def after_ui_task(
        self,
        task: Task,
        features: ScheduleFeatures,
        decision: SchedulerDecision,
        verified: bool,
        latency_s: float,
    ) -> float:
        ratio = min(max(latency_s, 0.0) / max(task.est_s, 1e-6), 2.0)
        reward = (1.0 if verified else -0.5) - 0.1 * ratio
        self.policy.update(features, decision.action, reward)
        self.latency_table.update(task.kind, task.app, latency_s)
        return reward
