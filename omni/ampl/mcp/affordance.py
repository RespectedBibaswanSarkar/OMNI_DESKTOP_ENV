from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from omni.ampl.mcp.risk import classify_risk
from omni.ampl.mcp.state import UINode, UIState
from omni.desktop.tracker import EDIT_ROLES

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SELECT_ROLES = {"combo box", "list item", "page tab", "radio button", "check box"}


def _slug(text: str) -> str:
    s = _SLUG_RE.sub("_", (text or "").lower()).strip("_")
    return s[:36] or "control"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    role: str
    locator: dict[str, Any]
    kind: str  # click | type | select | key
    risk: str  # read-only | reversible | consequential | credential
    label: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "role": self.role,
            "locator": dict(self.locator),
            "kind": self.kind,
            "risk": self.risk,
            "label": self.label,
        }


def _infer_kind(node: UINode) -> str:
    role_low = node.role.lower()
    if role_low in EDIT_ROLES:
        return "type"
    if role_low in _SELECT_ROLES:
        return "select"
    if "key" in (node.actions or ()):
        return "key"
    return "click"


def generate_tools(state: UIState) -> list[ToolSpec]:
    """Generate dynamic MCP ToolSpecs from a live UIState accessibility tree."""
    app_slug = _slug(state.app or "app")
    tools: list[ToolSpec] = []
    seen_names: set[str] = set()

    for node in state.nodes:
        if not node.is_interactive:
            continue
        if not node.name and node.role.lower() != "password text":
            continue
        kind = _infer_kind(node)
        verb = kind
        base = f"{app_slug}.{verb}_{_slug(node.name or node.role)}"
        name = base
        idx = 2
        while name in seen_names:
            name = f"{base}_{idx}"
            idx += 1
        seen_names.add(name)

        risk = classify_risk(node.name, role=node.role, kind=kind)
        locator = {
            "name": node.name,
            "role": node.role,
            "parent_name": node.parent_name,
            "sibling_names": list(node.sibling_names),
            "path": node.path,
        }
        tools.append(
            ToolSpec(
                name=name,
                role=node.role,
                locator=locator,
                kind=kind,
                risk=risk,
                label=node.name,
            )
        )
    return tools
