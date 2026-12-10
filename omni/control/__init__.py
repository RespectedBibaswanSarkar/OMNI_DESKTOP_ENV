"""Universal application control: one observe/act interface, several methods, learned choice."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from omni.control.agent import AgentRun, ControlAgent, llm_decider, parse_action
from omni.control.base import ControlBackend
from omni.control.ladder import ControlLadder, MethodStats, ResourceState
from omni.control.safety import deny_all, requires_confirmation
from omni.control.types import Action, Element, Observation, StepResult
from omni.control.verify import expect_changed, expect_element, expect_value, expect_window

DEFAULT_STATS = Path.home() / ".cache" / "omni" / "control" / "method_stats.json"
DEFAULT_TRIALS = Path.home() / ".cache" / "omni" / "control" / "trials.jsonl"


def default_backends(llm: Any = None, allowed_apps: set[str] | None = None) -> list[ControlBackend]:
    from omni.control.backends.atspi import AtspiBackend
    from omni.control.backends.native import NativeOpenBackend
    from omni.control.backends.uia import UIABackend
    from omni.control.backends.vision import VisionBackend
    return [NativeOpenBackend(allowed_apps), UIABackend(), AtspiBackend(), VisionBackend(llm=llm)]


def build_default_ladder(llm: Any = None, stats_path: Path | str | None = DEFAULT_STATS,
                         confirm=deny_all, allowed_apps: set[str] | None = None,  # noqa: ANN001
                         trial_log: Path | str | None = DEFAULT_TRIALS) -> ControlLadder:
    return ControlLadder(default_backends(llm, allowed_apps), stats=MethodStats(stats_path), confirm=confirm,
                         trial_log=trial_log)


__all__ = [
    "Action", "AgentRun", "ControlAgent", "ControlBackend", "ControlLadder", "Element", "MethodStats",
    "Observation", "ResourceState", "StepResult", "build_default_ladder", "default_backends", "deny_all",
    "expect_changed", "expect_element", "expect_value", "expect_window", "llm_decider", "parse_action",
    "requires_confirmation",
]
