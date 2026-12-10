"""ControlLadder: operate ANY application by trying the most reliable method first.

For every action the ladder
  1. asks the safety gate whether a human must confirm (destructive actions),
  2. orders the available backends by learned success for this (app, action) pair,
     penalising expensive backends when memory or battery is tight,
  3. performs the action, observes again and VERIFIES a post-condition,
  4. retries, then escalates to the next backend if verification keeps failing,
  5. records the outcome so the next choice for this app is better informed.
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from omni.control.base import ControlBackend
from omni.control.safety import ConfirmFn, deny_all, requires_confirmation
from omni.control.types import Action, Attempt, Observation, StepResult
from omni.control.verify import Check, default_check

# A backend reports "precondition: ..." when the target app/window is simply not there. That is a
# problem with the situation, not with the method, so it is never counted against the backend.
PRECONDITION = "precondition:"

# (alpha, beta) priors per rung = how much we trust each method before seeing any data.
RUNG_PRIOR = {0: (8.0, 2.0), 1: (6.0, 2.0), 2: (5.0, 3.0), 3: (3.0, 4.0)}


@dataclass
class ResourceState:
    mem_pressure: float = 0.0
    battery_low: bool = False
    free_mb: float | None = None

    @property
    def stress(self) -> float:
        return max(min(1.0, max(0.0, self.mem_pressure)), 1.0 if self.battery_low else 0.0)


def system_resource_state() -> ResourceState:
    """Free-memory / battery snapshot using psutil only.

    Deliberately does NOT import omni.resources: that package pulls in numpy and the scheduler,
    which cost hundreds of milliseconds per process just to read two numbers.
    """
    try:
        import psutil

        vm = psutil.virtual_memory()
        total, avail = float(vm.total) / 2**20, float(vm.available) / 2**20
        pressure = 1.0 if total <= 0 else min(1.0, max(0.0, (0.35 - avail / total) / 0.35))
        battery = psutil.sensors_battery()
        low = bool(battery is not None and not battery.power_plugged and battery.percent < 20.0)
        return ResourceState(pressure, low, avail)
    except Exception:  # noqa: BLE001 - sensors must never block control
        return ResourceState()


class MethodStats:
    """Beta-Bernoulli success counts per (app, action kind, backend), persisted as JSON."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else None
        self.data: dict[str, dict[str, int]] = {}
        if self.path and self.path.exists():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.data = {}

    @staticmethod
    def key(app: str, kind: str, backend: str) -> str:
        return f"{app}|{kind}|{backend}"

    def counts(self, app: str, kind: str, backend: str) -> tuple[int, int]:
        d = self.data.get(self.key(app, kind, backend), {})
        return int(d.get("s", 0)), int(d.get("f", 0))

    def mean(self, app: str, kind: str, backend: str, rung: int) -> float:
        a0, b0 = RUNG_PRIOR.get(rung, (3.0, 4.0))
        s, f = self.counts(app, kind, backend)
        return (a0 + s) / (a0 + b0 + s + f)

    def trials(self, app: str, kind: str, backend: str) -> int:
        s, f = self.counts(app, kind, backend)
        return s + f

    def update(self, app: str, kind: str, backend: str, success: bool) -> None:
        d = self.data.setdefault(self.key(app, kind, backend), {"s": 0, "f": 0})
        d["s" if success else "f"] += 1
        self.save()

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def reset(self) -> None:
        """Forget everything learned (use before a clean evaluation run)."""
        self.data = {}
        if self.path and self.path.exists():
            self.path.unlink()

    def coverage(self, by_action: bool = False) -> dict[str, dict[str, dict[str, float]]]:
        """app -> backend -> {success_rate, trials}: the paper's 'coverage' metric.

        With ``by_action`` the backend key becomes "backend / action kind" so typing, clicking and
        key presses are reported separately instead of being averaged together.
        """
        out: dict[str, dict[str, dict[str, float]]] = {}
        for key, d in self.data.items():
            app, kind, backend = key.split("|", 2)
            slot = out.setdefault(app, {}).setdefault(f"{backend} / {kind}" if by_action else backend, {"s": 0, "f": 0})
            slot["s"] += d.get("s", 0)
            slot["f"] += d.get("f", 0)
        return {app: {b: {"success_rate": round(v["s"] / max(v["s"] + v["f"], 1), 3), "trials": v["s"] + v["f"]}
                      for b, v in backends.items()} for app, backends in out.items()}


class ControlLadder:
    def __init__(self, backends: Iterable[ControlBackend], stats: MethodStats | None = None,
                 confirm: ConfirmFn = deny_all, resource_state: Callable[[], ResourceState] = system_resource_state,
                 max_retries: int = 1, settle_s: float = 0.15, explore: float = 0.1, reserve_mb: float = 1024.0,
                 verify_timeout_s: float = 2.0, poll_s: float = 0.2, max_polls: int = 12,
                 sleep: Callable[[float], None] = time.sleep,
                 on_interruption: Callable[[Observation], Action | None] | None = None,
                 trial_log: str | Path | None = None, allow_unsafe_retry: bool = False) -> None:
        self.backends = list(backends)
        self.stats = stats or MethodStats()
        self.confirm = confirm
        self.resource_state = resource_state
        self.max_retries = int(max_retries)
        self.settle_s = float(settle_s)
        self.verify_timeout_s = float(verify_timeout_s)   # how long to wait for an effect to show up
        self.poll_s = float(poll_s)
        self.max_polls = int(max_polls)
        self.explore = float(explore)
        self.reserve_mb = float(reserve_mb)
        self.sleep = sleep
        self.on_interruption = on_interruption
        self.trial_log = Path(trial_log) if trial_log else None
        # Default False: an action whose effect could not be verified is NOT repeated or re-issued through
        # another method when repeating is unsafe (Escape, Delete, insert-typing, click, launch).
        self.allow_unsafe_retry = bool(allow_unsafe_retry)
        self._last_polls = 0

    # --------------------------------------------------------------- selection
    def candidates(self, action: Action) -> list[ControlBackend]:
        out = []
        for backend in self.backends:
            try:
                if backend.supports(action) and backend.available():
                    out.append(backend)
            except Exception:  # noqa: BLE001
                continue
        return out

    def order(self, action: Action, app_key: str, res: ResourceState | None = None) -> list[tuple[ControlBackend, str]]:
        """Backends best-first, each with a note. Expensive ones sink when resources are tight."""
        res = res or self.resource_state()
        cands = self.candidates(action)
        total = sum(self.stats.trials(app_key, action.kind, b.name) for b in cands)
        scored: list[tuple[float, bool, ControlBackend, str]] = []
        for b in cands:
            mean = self.stats.mean(app_key, action.kind, b.name, b.rung)
            n = self.stats.trials(app_key, action.kind, b.name)
            bonus = self.explore * math.sqrt(math.log(total + 2.0) / (n + 2.0))
            penalty = 0.5 * res.stress * b.cost
            blocked = res.free_mb is not None and b.needs_memory_mb > max(0.0, res.free_mb - self.reserve_mb)
            note = "resource-limited fallback" if blocked else ""
            scored.append((mean + bonus - penalty, blocked, b, note))
        scored.sort(key=lambda t: (t[1], -t[0]))   # blocked backends go last, then best score first
        return [(b, note) for _score, _blocked, b, note in scored]

    # ------------------------------------------------------------- observation
    def observe(self, app: str | None = None) -> Observation | None:
        """Richest cheap view of the app: accessibility first, then native, vision last."""
        res = self.resource_state()
        pref = {2: 0, 1: 1, 0: 2, 3: 3}
        pool = []
        for b in self.backends:
            try:
                if not b.available():
                    continue
            except Exception:  # noqa: BLE001
                continue
            pool.append(b)
        pool.sort(key=lambda b: (pref.get(b.rung, 9), b.cost))
        for b in pool:
            if b.rung == 3 and res.stress >= 0.8:
                continue
            try:
                obs = b.observe(app)
            except Exception:  # noqa: BLE001
                continue
            if obs.elements or obs.windows or obs.screen_hash:
                return obs
        return None

    # ----------------------------------------------------------------- execute
    def _await(self, backend: ControlBackend, app: str | None, before: Observation | None,
               checker: Check) -> tuple[bool, str, Observation | None]:
        """Poll until the post-condition holds or the timeout passes. Never re-sends the action."""
        deadline = time.monotonic() + self.verify_timeout_s
        after: Observation | None = None
        why = "could not observe the result"
        for i in range(max(1, self.max_polls)):
            self._last_polls = i + 1
            self.sleep(self.settle_s if i == 0 else self.poll_s)
            try:
                after = backend.observe(app)
            except Exception:  # noqa: BLE001
                after = None
            if after is not None:
                ok, why = checker(before, after)
                if ok:
                    return True, why, after
            if time.monotonic() >= deadline:
                break
        return False, why, after

    def _gate(self, action: Action, before: Observation | None, asked: dict[str, bool]) -> tuple[bool, str]:
        element_name = current_value = None
        if before is not None and action.target:
            found = before.find(action.target)
            element_name = found.name if found else None
            current_value = found.value if found else None
        needed, why = requires_confirmation(action, element_name, current_value)
        if not needed:
            return True, ""
        if "answer" not in asked:
            asked["answer"] = bool(self.confirm(action, why))
        return asked["answer"], why

    def execute(self, action: Action, app: str | None = None, check: Check | None = None) -> StepResult:
        started = time.perf_counter()
        result = self._execute(action, app, check)
        if action.kind != "wait":
            self._log_trial(action, app, result, time.perf_counter() - started)
        return result

    def _log_trial(self, action: Action, app: str | None, result: StepResult, seconds: float) -> None:
        """Append one JSON line per executed step: the raw evidence behind any reported number.

        Typed text is never written (only its length) and ``open`` targets are reduced to a kind.
        """
        if self.trial_log is None:
            return
        try:
            res = self.resource_state()
            target = action.target
            if action.kind == "open" and target:
                target = "url" if urllib.parse.urlparse(target).scheme in ("http", "https") else (
                    "path" if any(c in target for c in "/\\") else "app-name")
            record = {
                "ts": round(time.time(), 3), "app": (app or action.app or "*").lower(), "kind": action.kind,
                "target": target, "mode": action.mode if action.kind == "type" else None,
                "text_chars": len(action.text) if action.text else 0,
                "ok": result.ok, "verified": result.verified, "backend": result.backend, "rung": result.rung,
                "needs_confirmation": result.needs_confirmation, "uncertain": result.uncertain,
                "escalated": result.escalated,
                "attempts": [{"backend": a.backend, "performed": a.performed, "verified": a.verified}
                             for a in result.attempts],
                "seconds": round(seconds, 3), "timing": {k: round(v, 3) for k, v in result.timing.items()},
                "mem_pressure": round(res.mem_pressure, 3),
                "battery_low": res.battery_low,
            }
            self.trial_log.parent.mkdir(parents=True, exist_ok=True)
            with self.trial_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except Exception:  # noqa: BLE001 - logging must never break control
            pass

    def _execute(self, action: Action, app: str | None, check: Check | None) -> StepResult:
        result = StepResult(ok=False, action=action)
        timing = result.timing
        timing.update({"setup": 0.0, "observe_before": 0.0, "act": 0.0, "await": 0.0, "polls": 0})
        if action.kind == "wait":
            self.sleep(max(0.0, action.seconds))
            result.ok = result.verified = True
            result.detail = f"waited {action.seconds}s"
            return result
        app_key = (app or action.app or "*").lower()
        checker = check or default_check(action)
        asked: dict[str, bool] = {}
        t0 = time.perf_counter()
        ordered = self.order(action, app_key)            # includes backend availability checks and imports
        timing["setup"] = time.perf_counter() - t0
        if not ordered:
            result.detail = f"no available backend supports {action.kind!r}"
            return result
        for backend, note in ordered:
            blame = False          # only real method failures count against a backend
            for _try in range(1 + self.max_retries):
                t0 = time.perf_counter()
                try:
                    before: Observation | None = backend.observe(app)
                except Exception:  # noqa: BLE001
                    before = None
                timing["observe_before"] += time.perf_counter() - t0
                allowed, why = self._gate(action, before, asked)
                if not allowed:
                    result.needs_confirmation = True
                    result.detail = f"blocked: {why}; confirmation required"
                    return result
                t0 = time.perf_counter()
                try:
                    performed, detail = backend.act(action)
                except Exception as exc:  # noqa: BLE001
                    performed, detail = False, f"{type(exc).__name__}: {exc}"
                timing["act"] += time.perf_counter() - t0
                if not performed:
                    result.attempts.append(Attempt(backend.name, backend.rung, False, False, detail))
                    if not detail.startswith(PRECONDITION):
                        blame = True
                    continue
                t0 = time.perf_counter()
                verified, why, after = self._await(backend, app, before, checker)
                timing["await"] += time.perf_counter() - t0
                timing["polls"] += self._last_polls
                suffix = f" [{note}]" if note else ""
                result.attempts.append(Attempt(backend.name, backend.rung, True, verified, f"{detail}; {why}{suffix}"))
                if verified:
                    self.stats.update(app_key, action.kind, backend.name, True)
                    result.ok = result.verified = True
                    result.backend, result.rung = backend.name, backend.rung
                    result.detail = f"{backend.name}: {why}"
                    return result
                if action.repeat_unsafe and not self.allow_unsafe_retry:
                    # Performed but unverifiable: stop. Not a method failure, so no stats update.
                    result.uncertain = True
                    result.backend, result.rung = backend.name, backend.rung
                    result.detail = (f"{backend.name} performed the action but its effect could not be verified "
                                     f"({why}); not repeated because repeating {action.kind!r} is unsafe")
                    return result
                blame = True
                if after is not None and self.on_interruption:
                    fix = self.on_interruption(after)
                    if fix is not None and not requires_confirmation(fix)[0]:
                        try:
                            backend.act(fix)
                        except Exception:  # noqa: BLE001
                            pass
            if blame:
                self.stats.update(app_key, action.kind, backend.name, False)
        if result.attempts and all(a.detail.startswith(PRECONDITION) for a in result.attempts):
            result.detail = "precondition not met: " + result.attempts[0].detail[len(PRECONDITION):].strip()
        else:
            result.detail = "all methods failed verification"
        return result

    def run_plan(self, steps: Iterable[Action | tuple[Action, Check | None]], app: str | None = None) -> list[StepResult]:
        out: list[StepResult] = []
        for step in steps:
            action, check = step if isinstance(step, tuple) else (step, None)
            res = self.execute(action, app=app, check=check)
            out.append(res)
            if not res.ok:
                break
        return out
