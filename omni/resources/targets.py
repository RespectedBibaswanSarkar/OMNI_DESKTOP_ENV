"""Which processes OMNI is allowed to touch. Nothing else is ever modified."""
from __future__ import annotations

import os
from typing import Any, Iterable


class TargetRegistry:
    """Allow-list of controllable processes.

    * ``children``  - every descendant of the OMNI process (tool/worker subprocesses)
    * ``inference`` - local model servers (default: processes named ``ollama*``)
    * ``registered`` - PIDs explicitly added by the caller

    Processes owned by another user are skipped. The OMNI process itself is excluded
    unless ``include_self`` is set, so the API/UI stays responsive when work is throttled.
    """

    def __init__(self, psutil_mod: Any = None, inference_names: Iterable[str] = ("ollama",),
                 include_self: bool = False, extra_pids: Iterable[int] = ()) -> None:
        if psutil_mod is None:
            import psutil as psutil_mod  # type: ignore[no-redef]
        self.ps = psutil_mod
        self.inference_names = tuple(n.lower() for n in inference_names)
        self.include_self = include_self
        self.registered: set[int] = set(int(p) for p in extra_pids)

    def register(self, pid: int) -> None:
        self.registered.add(int(pid))

    def unregister(self, pid: int) -> None:
        self.registered.discard(int(pid))

    def _me(self) -> str | None:
        try:
            return self.ps.Process().username()
        except Exception:  # noqa: BLE001
            return None

    def groups(self) -> dict[str, list[int]]:
        me = self._me()
        own_pid = os.getpid()
        children: list[int] = []
        inference: list[int] = []
        try:
            for child in self.ps.Process(own_pid).children(recursive=True):
                children.append(int(child.pid))
        except Exception:  # noqa: BLE001
            pass
        try:
            for proc in self.ps.process_iter(["pid", "name", "username"]):
                name = (proc.info.get("name") or "").lower()
                if not any(name.startswith(n) for n in self.inference_names):
                    continue
                owner = proc.info.get("username")
                if me and owner and owner != me:
                    continue
                inference.append(int(proc.info["pid"]))
        except Exception:  # noqa: BLE001
            pass
        out = {"children": children, "inference": inference, "registered": sorted(self.registered)}
        if self.include_self:
            out["self"] = [own_pid]
        return out

    def pids(self) -> list[int]:
        seen: list[int] = []
        for group in self.groups().values():
            for pid in group:
                if pid not in seen:
                    seen.append(pid)
        return seen
