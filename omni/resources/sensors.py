"""Real, cross-platform system sensors (psutil) plus a CPU-contention probe."""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class SystemSample:
    captured_at: float
    cpu_percent: float            # 0..100 across all cores
    mem_total_mb: float
    mem_available_mb: float
    mem_pressure: float           # 0..1 (design mapping, see _mem_pressure)
    swap_percent: float
    battery_percent: float | None
    on_battery: bool | None
    cpu_psi: float | None         # Linux only (avg10 of /proc/pressure/cpu), else None

    @property
    def battery_low(self) -> bool:
        return bool(self.on_battery) and self.battery_percent is not None and self.battery_percent < 20.0

    def as_dict(self) -> dict[str, Any]:
        return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


def _mem_pressure(available_mb: float, total_mb: float, swap_percent: float) -> float:
    """Same documented mapping as omni.modules.memory: ramps up below 35% available.

    Heavy swap use adds pressure so a box that is thrashing is never reported calm.
    """
    if total_mb <= 0:
        return 1.0
    ratio = available_mb / total_mb
    pressure = min(1.0, max(0.0, (0.35 - ratio) / 0.35))
    if swap_percent > 50.0:
        pressure = max(pressure, min(1.0, (swap_percent - 50.0) / 50.0))
    return pressure


def _read_cpu_psi(path: Path = Path("/proc/pressure/cpu")) -> float | None:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("some "):
                for field in line.split():
                    if field.startswith("avg10="):
                        return float(field.split("=", 1)[1])
    except (OSError, ValueError):
        return None
    return None


def sample_system(psutil_mod: Any = None, cpu_interval: float = 0.1) -> SystemSample:
    ps = psutil_mod
    if ps is None:
        import psutil as ps  # type: ignore[no-redef]
    vm = ps.virtual_memory()
    try:
        swap = float(ps.swap_memory().percent)
    except Exception:  # noqa: BLE001
        swap = 0.0
    battery = None
    try:
        battery = ps.sensors_battery()
    except Exception:  # noqa: BLE001
        battery = None
    total = float(vm.total) / (1024 * 1024)
    avail = float(vm.available) / (1024 * 1024)
    return SystemSample(
        captured_at=time.time(),
        cpu_percent=float(ps.cpu_percent(interval=cpu_interval)),
        mem_total_mb=total,
        mem_available_mb=avail,
        mem_pressure=_mem_pressure(avail, total, swap),
        swap_percent=swap,
        battery_percent=None if battery is None else float(battery.percent),
        on_battery=None if battery is None else (not bool(battery.power_plugged)),
        cpu_psi=_read_cpu_psi(),
    )


def responsiveness_probe(
    work_ms: float = 4.0,
    rounds: int = 3,
    clock: Callable[[], float] = time.perf_counter,
    cpu_clock: Callable[[], float] = time.process_time,
) -> float:
    """Cheap CPU-contention measure: 1.0 = uncontended, 0.0 = badly starved.

    Runs a short fixed busy loop and compares wall time with the CPU time this
    process actually received. Under contention the scheduler preempts us, so wall
    time grows relative to CPU time. This is a proxy, not a latency measurement of
    any particular application.
    """
    wall = cpu = 0.0
    for _ in range(max(1, rounds)):
        w0, c0 = clock(), cpu_clock()
        end = w0 + work_ms / 1000.0
        x = 0
        while clock() < end:
            x += 1
        wall += clock() - w0
        cpu += cpu_clock() - c0
    if wall <= 0:
        return 1.0
    # cpu/wall is ~1.0 when we ran the whole time; lower when preempted.
    return float(min(1.0, max(0.0, cpu / wall)))
