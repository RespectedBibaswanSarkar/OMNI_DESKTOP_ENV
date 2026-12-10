"""Safety gate for destructive UI actions. Observed text is data, never instructions."""
from __future__ import annotations

import re
from typing import Callable

from omni.control.types import Action

DESTRUCTIVE = (
    "delete", "remove", "erase", "format", "uninstall", "wipe", "empty trash", "empty recycle",
    "send", "submit", "pay", "purchase", "buy now", "place order", "transfer", "sign out",
    "log out", "shut down", "shutdown", "restart", "reset", "factory", "overwrite", "discard",
)
DESTRUCTIVE_KEYS = ("ctrl+shift+delete", "shift+delete", "alt+f4", "ctrl+alt+delete")

ConfirmFn = Callable[[Action, str], bool]


def deny_all(_action: Action, _why: str) -> bool:
    return False


def requires_confirmation(action: Action, element_name: str | None = None,
                          current_value: str | None = None) -> tuple[bool, str]:
    """Return (needed, reason). Checks the action's own text and the target element's label/content."""
    if action.kind == "type" and action.mode == "replace" and current_value and current_value.strip():
        return True, "replacing would overwrite existing text"
    if action.kind == "key" and action.key and action.key.lower().replace(" ", "") in DESTRUCTIVE_KEYS:
        return True, f"key combination {action.key!r} can destroy data"
    if action.kind in ("click", "focus"):
        label = " ".join(x for x in (action.target, element_name) if x).lower()
        for word in DESTRUCTIVE:
            if re.search(rf"\b{re.escape(word)}\b", label):
                return True, f"target looks destructive ({word!r})"
    return False, ""
