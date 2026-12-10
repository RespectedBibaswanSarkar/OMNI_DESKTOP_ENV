"""Sense -> decide -> actuate -> verify, with a learned residual that can never go rogue.

Design (see docs/CONTROL_AND_RESOURCES.md):
  1. ``RuleController`` is a plain threshold policy and is always the baseline.
  2. ``SafeSelector`` may choose a profile learned by KRLS models, but only after enough
     observations, only if it is not measurably worse than the rules, and always inside a
     hard shield (user waiting => never throttled; memory pressure => never boosted).
  3. Learning happens only from decisions that were verifiably applied.
"""
from __future__ import annotations

import random
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from omni.resources.actuator import PROFILES, ActuationReport, ProcessActuator
from omni.resources.sensors import SystemSample, responsiveness_probe, sample_system
from omni.resources.targets import TargetRegistry
from omni.scheduler.context import ScheduleFeatures
from omni.scheduler.krls import KRLS

PROFILE_IDS = tuple(PROFILES)  # boost, balanced, throttle, eco


def scheduler_reward(responsiveness: float, mem_pressure: float, task_reward: float | None = None) -> float:
    """Reward for a *scheduling* decision, in [0, 1].

    The old pipeline rewarded the scheduler with the task outcome alone, which a CPU priority
    cannot influence. This mixes the part a priority can influence (how starved the CPU is,
    how close memory is to the cliff) with a smaller share of the task outcome.
    Weights are design constants, not tuned values.
    """
    resp = min(1.0, max(0.0, float(responsiveness)))
    mem = 1.0 - min(1.0, max(0.0, float(mem_pressure)))
    if task_reward is None:
        return 0.7 * resp + 0.3 * mem
    task = min(1.0, max(0.0, float(task_reward)))
    return 0.5 * resp + 0.2 * mem + 0.3 * task


def to_features(sample: SystemSample, interactive: bool = False, user_waiting: bool = False) -> ScheduleFeatures:
    psi = (sample.cpu_psi or 0.0) / 50.0
    return ScheduleFeatures(
        load_norm=min(1.0, sample.cpu_percent / 100.0),
        cpu_pressure=min(1.0, max(psi, sample.cpu_percent / 100.0 * 0.5)),
        mem_pressure=sample.mem_pressure,
        client_norm=1.0 if user_waiting else 0.0,
        interactive=1.0 if interactive else 0.0,
        focus_age_norm=0.0,
    )


class RuleController:
    """Transparent threshold policy: the baseline every learned policy must beat."""

    def decide(self, sample: SystemSample, interactive: bool = False, user_waiting: bool = False) -> tuple[str, str]:
        if sample.battery_low and not user_waiting:
            return "eco", f"battery {sample.battery_percent:.0f}% and discharging"
        if user_waiting:
            if sample.mem_pressure >= 0.8:
                return "balanced", "user waiting but memory pressure is high"
            return "boost", "user is waiting on agent work"
        if sample.mem_pressure >= 0.8:
            return "throttle", f"memory pressure {sample.mem_pressure:.2f}"
        if interactive and sample.cpu_percent >= 60.0:
            return "throttle", f"foreground app active and CPU {sample.cpu_percent:.0f}%"
        if sample.cpu_percent >= 90.0:
            return "throttle", f"CPU saturated ({sample.cpu_percent:.0f}%)"
        return "balanced", "no contention"


def shield(profile: str, sample: SystemSample, user_waiting: bool) -> tuple[str, str | None]:
    """Hard safety rules applied to *any* proposal (rule or learned)."""
    if user_waiting and profile in ("throttle", "eco") and not sample.battery_low:
        return "balanced", "shield: never throttle work the user is waiting on"
    if profile == "boost" and sample.mem_pressure >= 0.8:
        return "balanced", "shield: never boost under memory pressure"
    if profile == "eco" and not sample.battery_low and sample.cpu_percent < 90.0:
        return "throttle", "shield: eco only on low battery"
    return profile, None


@dataclass
class Choice:
    profile: str
    source: str                    # "rule" | "learned"
    reason: str
    proposed: str
    shielded: str | None = None
    scores: dict[str, float] = field(default_factory=dict)


class SafeSelector:
    def __init__(self, rule: RuleController | None = None, min_updates: int = 25, epsilon: float = 0.1,
                 margin: float = 0.03, window: int = 30, seed: int | None = None, min_compare: int = 8) -> None:
        self.rule = rule or RuleController()
        self.models = {p: KRLS(dim=6, gamma=1.5, ridge=0.05, budget=48, ald_threshold=0.02) for p in PROFILE_IDS}
        self.min_updates = int(min_updates)
        self.epsilon = float(epsilon)
        self.margin = float(margin)
        self.min_compare = int(min_compare)
        self.rng = random.Random(seed)
        self.history = {"rule": deque(maxlen=window), "learned": deque(maxlen=window)}
        self.fallback = False

    @property
    def updates(self) -> int:
        return sum(m.n_updates for m in self.models.values())

    def trained(self) -> bool:
        return self.updates >= self.min_updates

    def _scores(self, feats: ScheduleFeatures) -> dict[str, float]:
        x = feats.as_array()
        return {p: float(m.predict(x)) for p, m in self.models.items()}

    def choose(self, sample: SystemSample, feats: ScheduleFeatures, interactive: bool, user_waiting: bool) -> Choice:
        rule_profile, rule_reason = self.rule.decide(sample, interactive, user_waiting)
        p_learned = 0.0
        if self.trained():
            p_learned = (1.0 - self.epsilon) if not self.fallback else self.epsilon
        use_learned = self.rng.random() < p_learned
        scores: dict[str, float] = {}
        if use_learned:
            scores = self._scores(feats)
            proposed = max(scores, key=scores.get)
            source, reason = "learned", f"KRLS predicted reward {scores[proposed]:.3f}"
        else:
            proposed, source, reason = rule_profile, "rule", rule_reason
        final, note = shield(proposed, sample, user_waiting)
        return Choice(profile=final, source=source, reason=reason, proposed=proposed, shielded=note, scores=scores)

    def record(self, choice: Choice, feats: ScheduleFeatures, reward: float) -> None:
        """Learn from an applied decision and update the learned-vs-rule comparison."""
        self.models[choice.profile].update(feats.as_array(), float(reward))
        self.history[choice.source].append(float(reward))
        rule_h, learned_h = self.history["rule"], self.history["learned"]
        if len(rule_h) >= self.min_compare and len(learned_h) >= self.min_compare:
            gap = float(np.mean(learned_h)) - float(np.mean(rule_h))
            self.fallback = gap < -self.margin

    def status(self) -> dict[str, Any]:
        return {"updates": self.updates, "trained": self.trained(), "fallback_to_rules": self.fallback,
                "mean_reward": {k: (round(float(np.mean(v)), 4) if v else None) for k, v in self.history.items()},
                "samples": {k: len(v) for k, v in self.history.items()}}


@dataclass
class TickResult:
    sample: SystemSample
    features: ScheduleFeatures
    choice: Choice
    report: ActuationReport

    @property
    def applied(self) -> bool:
        return self.report.applied

    def as_dict(self) -> dict[str, Any]:
        return {"sample": self.sample.as_dict(), "profile": self.choice.profile, "source": self.choice.source,
                "reason": self.choice.reason, "proposed": self.choice.proposed, "shield": self.choice.shielded,
                "applied": self.applied, "actuation": self.report.as_dict()}


class ResourceController:
    def __init__(self, actuator: ProcessActuator | None = None, targets: TargetRegistry | None = None,
                 selector: SafeSelector | None = None, sensor: Callable[[], SystemSample] = sample_system,
                 probe: Callable[[], float] = responsiveness_probe, dry_run: bool = False) -> None:
        self.actuator = actuator or ProcessActuator()
        self.targets = targets or TargetRegistry()
        self.selector = selector or SafeSelector()
        self.sensor = sensor
        self.probe = probe
        self.dry_run = bool(dry_run)
        self.last: TickResult | None = None
        self.log: deque[dict[str, Any]] = deque(maxlen=200)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.interactive_hint: Callable[[], bool] = lambda: False
        self.user_waiting_hint: Callable[[], bool] = lambda: False

    # ------------------------------------------------------------------- core
    def apply_profile(self, profile: str, pids: list[int] | None = None) -> ActuationReport:
        """Apply a named profile to the allow-listed targets (used by the pipeline)."""
        sample = self.sensor()
        final, _ = shield(profile, sample, user_waiting=False)
        return self.actuator.apply(pids if pids is not None else self.targets.pids(), final, dry_run=self.dry_run)

    def tick(self, interactive: bool | None = None, user_waiting: bool | None = None) -> TickResult:
        interactive = self.interactive_hint() if interactive is None else interactive
        user_waiting = self.user_waiting_hint() if user_waiting is None else user_waiting
        sample = self.sensor()
        feats = to_features(sample, interactive, user_waiting)
        choice = self.selector.choose(sample, feats, interactive, user_waiting)
        report = self.actuator.apply(self.targets.pids(), choice.profile, dry_run=self.dry_run)
        self.last = TickResult(sample, feats, choice, report)
        self.log.append(self.last.as_dict())
        return self.last

    def observe(self, tick: TickResult | None = None, task_reward: float | None = None) -> float | None:
        """Score the previous decision and learn from it - only if it was really applied."""
        tick = tick or self.last
        if tick is None or not tick.applied:
            return None
        after = self.sensor()
        reward = scheduler_reward(self.probe(), after.mem_pressure, task_reward)
        self.selector.record(tick.choice, tick.features, reward)
        return reward

    def restore(self) -> list[dict[str, Any]]:
        return self.actuator.restore()

    # ------------------------------------------------------------ autonomous loop
    def start(self, interval_s: float = 5.0) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    self.observe()
                    self.tick()
                except Exception as exc:  # noqa: BLE001 - never kill the daemon
                    self.log.append({"error": f"{type(exc).__name__}: {exc}"})
                self._stop.wait(interval_s)

        self._thread = threading.Thread(target=loop, name="omni-resource-controller", daemon=True)
        self._thread.start()

    def stop(self, restore: bool = True) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5.0)
        if restore:
            self.restore()

    def status(self) -> dict[str, Any]:
        return {"dry_run": self.dry_run, "selector": self.selector.status(),
                "targets": self.targets.groups(),
                "last": None if self.last is None else self.last.as_dict()}
