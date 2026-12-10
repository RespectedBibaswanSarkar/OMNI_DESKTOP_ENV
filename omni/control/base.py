from __future__ import annotations

from abc import ABC, abstractmethod

from omni.control.types import Action, Observation


class ControlBackend(ABC):
    """One way of seeing and operating applications (one rung of the ladder).

    rung: 0 native API/CLI, 1 app protocol, 2 accessibility tree, 3 pixels + vision.
    cost: relative resource cost 0..1 (vision needs a model in RAM/VRAM; an API call is free).
    """

    name: str = "backend"
    rung: int = 0
    cost: float = 0.0
    needs_memory_mb: float = 0.0
    supported: frozenset[str] = frozenset()

    def available(self) -> bool:
        return True

    def supports(self, action: Action) -> bool:
        return action.kind in self.supported

    @abstractmethod
    def observe(self, app: str | None = None) -> Observation: ...

    @abstractmethod
    def act(self, action: Action) -> tuple[bool, str]:
        """Perform the action. Returns (performed, detail). Does NOT claim it worked."""
