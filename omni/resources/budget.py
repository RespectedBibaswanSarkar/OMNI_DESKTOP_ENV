"""A memory budget that is a hard constraint, computed from real free memory.

The paper's budget rule  B_t = max(floor, B0 * (1 - 0.55 * pressure))  is kept, but it is
additionally capped by what the machine can actually spare, and ``admit`` refuses a load
instead of exceeding the cap (the paper's AMPL violated its budget in 54% of steps).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

from omni.resources.sensors import _mem_pressure


@dataclass
class AdmitDecision:
    ok: bool
    size_mb: float
    budget_mb: float
    resident_mb: float
    evicted: list[str] = field(default_factory=list)
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "size_mb": round(self.size_mb, 1), "budget_mb": round(self.budget_mb, 1),
                "resident_mb": round(self.resident_mb, 1), "evicted": list(self.evicted), "reason": self.reason}


class HardMemoryBudget:
    def __init__(self, psutil_mod: Any = None, max_fraction: float = 0.60, reserve_mb: float = 1024.0,
                 floor_mb: float = 256.0, base_mb: float | None = None) -> None:
        if psutil_mod is None:
            import psutil as psutil_mod  # type: ignore[no-redef]
        self.ps = psutil_mod
        self.max_fraction = float(max_fraction)
        self.reserve_mb = float(reserve_mb)
        self.floor_mb = float(floor_mb)
        self.base_mb = base_mb

    def snapshot(self) -> dict[str, float]:
        vm = self.ps.virtual_memory()
        try:
            swap = float(self.ps.swap_memory().percent)
        except Exception:  # noqa: BLE001
            swap = 0.0
        total = float(vm.total) / (1024 * 1024)
        avail = float(vm.available) / (1024 * 1024)
        return {"total_mb": total, "available_mb": avail, "swap_percent": swap,
                "pressure": _mem_pressure(avail, total, swap)}

    def budget_mb(self, resident_mb: float = 0.0, snap: Mapping[str, float] | None = None) -> float:
        """Hard cap for resident modules/models, in MB.

        ``resident_mb`` is memory OMNI already holds: it is part of what we may keep, because
        it is already missing from "available".
        """
        snap = snap or self.snapshot()
        base = self.base_mb if self.base_mb is not None else self.max_fraction * snap["total_mb"]
        paper = max(self.floor_mb, base * (1.0 - 0.55 * snap["pressure"]))
        spare = resident_mb + max(0.0, snap["available_mb"] - self.reserve_mb)
        return float(min(paper, spare))

    def admit(self, size_mb: float, resident: Mapping[str, float], evict: Callable[[str], bool],
              evict_order: Iterable[str] = (), keep: Iterable[str] = ()) -> AdmitDecision:
        """Make room for ``size_mb`` by evicting, or refuse. Never exceeds the cap."""
        resident_mb = float(sum(resident.values()))
        budget = self.budget_mb(resident_mb)
        decision = AdmitDecision(ok=False, size_mb=float(size_mb), budget_mb=budget, resident_mb=resident_mb)
        protected = set(keep)
        current = dict(resident)
        order = [k for k in evict_order if k in current and k not in protected]
        order += [k for k in current if k not in order and k not in protected]
        total = resident_mb
        while total + size_mb > budget and order:
            victim = order.pop(0)
            if evict(victim):
                total -= current.pop(victim, 0.0)
                decision.evicted.append(victim)
        decision.resident_mb = total
        if total + size_mb <= budget:
            decision.ok = True
            decision.reason = "fits within hard budget"
        else:
            decision.reason = (f"refused: needs {size_mb:.0f} MB but only {max(budget - total, 0):.0f} MB "
                               f"available under the {budget:.0f} MB hard budget")
        return decision
