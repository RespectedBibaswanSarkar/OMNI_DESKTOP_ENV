"""Automatic CPU / memory / priority control for OMNI's own work (cross-platform)."""
from omni.resources.actuator import PROFILES, ActuationReport, ProcessActuator, ProcSettings
from omni.resources.budget import AdmitDecision, HardMemoryBudget
from omni.resources.controller import (
    ResourceController,
    RuleController,
    SafeSelector,
    scheduler_reward,
)
from omni.resources.sensors import SystemSample, responsiveness_probe, sample_system
from omni.resources.targets import TargetRegistry

__all__ = [
    "PROFILES", "ActuationReport", "ProcessActuator", "ProcSettings",
    "AdmitDecision", "HardMemoryBudget",
    "ResourceController", "RuleController", "SafeSelector", "scheduler_reward",
    "SystemSample", "responsiveness_probe", "sample_system",
    "TargetRegistry",
]
