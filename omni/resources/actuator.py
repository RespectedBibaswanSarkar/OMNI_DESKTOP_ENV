"""Apply CPU / IO priority to real processes, verify by reading back, and restore.

Works through psutil, so the same code covers Linux (nice, ionice, affinity) and
Windows (priority classes, IO priority, affinity). Every change is recorded so
``restore()`` can undo it; failures are reported per PID, never swallowed.

Honest limits:
* Unprivileged Linux can raise a nice value but not lower it again, so ``restore()``
  reports ``restored=False`` for those PIDs instead of pretending.
* macOS has no per-process IO priority or affinity API in psutil; those steps are skipped.
* This changes scheduling priority only. It does not cap memory (see HardMemoryBudget).
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any, Iterable


@dataclass(frozen=True)
class ProcSettings:
    name: str
    nice: int                 # POSIX nice value
    win_class: str            # psutil attribute name of the Windows priority class
    io: str                   # "normal" | "low" | "verylow"
    cpu_fraction: float       # share of logical CPUs the process may use (1.0 = all)
    description: str = ""


PROFILES: dict[str, ProcSettings] = {
    # boost: let OMNI's own work run at full speed (user is waiting on it).
    "boost": ProcSettings("boost", 0, "ABOVE_NORMAL_PRIORITY_CLASS", "normal", 1.0,
                          "Agent work at full priority (user is waiting)."),
    "balanced": ProcSettings("balanced", 0, "NORMAL_PRIORITY_CLASS", "normal", 1.0,
                             "Default priority."),
    # throttle: keep agent / inference work from starving the user's foreground apps.
    "throttle": ProcSettings("throttle", 10, "BELOW_NORMAL_PRIORITY_CLASS", "low", 0.5,
                             "Agent work yields to foreground apps."),
    # eco: low battery / thermal pressure.
    "eco": ProcSettings("eco", 15, "IDLE_PRIORITY_CLASS", "verylow", 0.25,
                        "Minimum footprint to save battery."),
}


@dataclass
class PidResult:
    pid: int
    ok: bool = False
    verified: bool = False
    changes: dict[str, Any] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"pid": self.pid, "ok": self.ok, "verified": self.verified,
                "changes": self.changes, "errors": self.errors}


@dataclass
class ActuationReport:
    profile: str
    dry_run: bool
    results: list[PidResult] = field(default_factory=list)

    @property
    def applied(self) -> bool:
        """True only if at least one process verifiably ended up in the requested state."""
        return (not self.dry_run) and any(r.verified for r in self.results)

    def as_dict(self) -> dict[str, Any]:
        return {"profile": self.profile, "dry_run": self.dry_run, "applied": self.applied,
                "targets": len(self.results), "verified": sum(1 for r in self.results if r.verified),
                "results": [r.as_dict() for r in self.results]}


class ProcessActuator:
    def __init__(self, psutil_mod: Any = None, platform: str | None = None) -> None:
        if psutil_mod is None:
            import psutil as psutil_mod  # type: ignore[no-redef]
        self.ps = psutil_mod
        self.platform = platform or sys.platform
        self.windows = self.platform.startswith("win")
        self._originals: dict[int, dict[str, Any]] = {}

    # ------------------------------------------------------------------ helpers
    def _desired_nice(self, settings: ProcSettings) -> Any:
        if self.windows:
            return getattr(self.ps, settings.win_class, None)
        return settings.nice

    def _io_value(self, settings: ProcSettings) -> tuple[Any, Any] | None:
        ps = self.ps
        if self.windows:
            attr = {"normal": "IOPRIO_NORMAL", "low": "IOPRIO_LOW", "verylow": "IOPRIO_VERYLOW"}[settings.io]
            value = getattr(ps, attr, None)
            return None if value is None else (value, None)
        if not hasattr(ps.Process, "ionice") or not hasattr(ps, "IOPRIO_CLASS_BE"):
            return None
        if settings.io == "normal":
            return ps.IOPRIO_CLASS_BE, 4
        if settings.io == "low":
            return ps.IOPRIO_CLASS_BE, 7
        return ps.IOPRIO_CLASS_IDLE, 0

    def _remember(self, proc: Any) -> None:
        pid = int(proc.pid)
        if pid in self._originals:
            return
        saved: dict[str, Any] = {}
        for key, getter in (("nice", "nice"), ("ionice", "ionice"), ("affinity", "cpu_affinity")):
            try:
                saved[key] = getattr(proc, getter)()
            except Exception:  # noqa: BLE001 - platform/permission dependent
                pass
        self._originals[pid] = saved

    # -------------------------------------------------------------------- apply
    def apply(self, pids: Iterable[int], profile: str | ProcSettings, dry_run: bool = False) -> ActuationReport:
        settings = profile if isinstance(profile, ProcSettings) else PROFILES[profile]
        report = ActuationReport(profile=settings.name, dry_run=dry_run)
        for pid in dict.fromkeys(int(p) for p in pids):
            result = PidResult(pid=pid)
            report.results.append(result)
            if dry_run:
                result.changes["planned"] = {"nice": self._desired_nice(settings), "io": settings.io,
                                             "cpu_fraction": settings.cpu_fraction}
                continue
            try:
                proc = self.ps.Process(pid)
                self._remember(proc)
            except Exception as exc:  # noqa: BLE001 - NoSuchProcess / AccessDenied
                result.errors["process"] = type(exc).__name__
                continue
            self._set_priority(proc, settings, result)
            self._set_io(proc, settings, result)
            self._set_affinity(proc, settings, result)
            result.ok = "nice" in result.changes or "ionice" in result.changes or "affinity" in result.changes
            result.verified = self._verify(proc, settings, result)
        return report

    def _set_priority(self, proc: Any, settings: ProcSettings, result: PidResult) -> None:
        desired = self._desired_nice(settings)
        if desired is None:
            result.errors["nice"] = "priority class unavailable on this platform"
            return
        try:
            proc.nice(desired)
            result.changes["nice"] = desired
        except Exception as exc:  # noqa: BLE001
            result.errors["nice"] = type(exc).__name__

    def _set_io(self, proc: Any, settings: ProcSettings, result: PidResult) -> None:
        value = self._io_value(settings)
        if value is None:
            return
        try:
            if value[1] is None:
                proc.ionice(value[0])
            else:
                proc.ionice(value[0], value=value[1])
            result.changes["ionice"] = settings.io
        except Exception as exc:  # noqa: BLE001
            result.errors["ionice"] = type(exc).__name__

    def _set_affinity(self, proc: Any, settings: ProcSettings, result: PidResult) -> None:
        if settings.cpu_fraction >= 1.0 or not hasattr(proc, "cpu_affinity"):
            return
        try:
            cpus = list(proc.cpu_affinity())
            keep = max(1, int(len(cpus) * settings.cpu_fraction))
            if keep < len(cpus):
                proc.cpu_affinity(cpus[:keep])
                result.changes["affinity"] = cpus[:keep]
        except Exception as exc:  # noqa: BLE001
            result.errors["affinity"] = type(exc).__name__

    def _verify(self, proc: Any, settings: ProcSettings, result: PidResult) -> bool:
        """Read the setting back from the OS; only a matching read-back counts as applied."""
        if "nice" not in result.changes:
            return False
        try:
            return proc.nice() == self._desired_nice(settings)
        except Exception as exc:  # noqa: BLE001
            result.errors["verify"] = type(exc).__name__
            return False

    # ------------------------------------------------------------------ restore
    def restore(self) -> list[dict[str, Any]]:
        """Undo every change made through this actuator (kill switch)."""
        out: list[dict[str, Any]] = []
        for pid, saved in list(self._originals.items()):
            entry: dict[str, Any] = {"pid": pid, "restored": True, "errors": {}}
            try:
                proc = self.ps.Process(pid)
            except Exception as exc:  # noqa: BLE001 - process already gone is fine
                entry["restored"] = True
                entry["note"] = type(exc).__name__
                out.append(entry)
                self._originals.pop(pid, None)
                continue
            for key, setter in (("nice", "nice"), ("affinity", "cpu_affinity")):
                if key in saved:
                    try:
                        getattr(proc, setter)(saved[key])
                    except Exception as exc:  # noqa: BLE001
                        entry["restored"] = False
                        entry["errors"][key] = type(exc).__name__
            if "ionice" in saved:
                try:
                    io = saved["ionice"]
                    if self.windows:
                        proc.ionice(io)
                    else:
                        proc.ionice(io.ioclass, value=io.value)
                except Exception as exc:  # noqa: BLE001
                    entry["restored"] = False
                    entry["errors"]["ionice"] = type(exc).__name__
            out.append(entry)
            if entry["restored"]:
                self._originals.pop(pid, None)
        return out
