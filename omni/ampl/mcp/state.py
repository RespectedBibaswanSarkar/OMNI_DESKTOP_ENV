from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from omni.desktop.tracker import EDIT_ROLES, AtspiTracker

INTERACTIVE_ROLES = {
    "push button",
    "link",
    "menu item",
    "entry",
    "text",
    "password text",
    "page tab",
    "check box",
    "toggle button",
    "list item",
    "radio button",
    "combo box",
    "terminal",
    "paragraph",
    "document text",
    "document web",
}

_TS_DIGITS_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b|\d+")
_WS_RE = re.compile(r"\s+")


def normalize_name(name: str) -> str:
    """Lowercase, strip digits/timestamps, collapse whitespace, cap at 60 chars."""
    text = _TS_DIGITS_RE.sub("", (name or "").lower())
    text = _WS_RE.sub(" ", text).strip()
    return text[:60]


@dataclass(frozen=True)
class UINode:
    path: str
    role: str
    name: str
    actions: tuple[str, ...] = ()
    states: tuple[str, ...] = ()
    parent_name: str = ""
    sibling_names: tuple[str, ...] = ()

    @property
    def is_interactive(self) -> bool:
        return self.role.lower() in INTERACTIVE_ROLES or bool(self.actions)

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "role": self.role,
            "name": "" if self.role.lower() == "password text" else self.name,
            "actions": list(self.actions),
            "states": list(self.states),
        }


@dataclass(frozen=True)
class StateDiff:
    changed: bool
    signature_changed: bool
    window_changed: bool
    added: tuple[tuple[str, str], ...] = ()
    removed: tuple[tuple[str, str], ...] = ()


@dataclass
class UIState:
    app: str
    window: str
    nodes: list[UINode] = field(default_factory=list)
    focus: str = ""

    def signature(self) -> str:
        """SHA-1 of sorted (role, normalized_name) of interactive nodes."""
        items = sorted(
            (n.role.lower(), normalize_name(n.name))
            for n in self.nodes
            if n.is_interactive
        )
        payload = "\n".join(f"{r}|{nm}" for r, nm in items)
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()

    def diff(self, other: "UIState") -> StateDiff:
        old_set = {(n.role.lower(), normalize_name(n.name)) for n in self.nodes if n.is_interactive}
        new_set = {(n.role.lower(), normalize_name(n.name)) for n in other.nodes if n.is_interactive}
        sig_changed = self.signature() != other.signature()
        win_changed = (self.window or "").strip() != (other.window or "").strip()
        added = tuple(sorted(new_set - old_set))
        removed = tuple(sorted(old_set - new_set))
        return StateDiff(
            changed=sig_changed or win_changed or bool(added or removed),
            signature_changed=sig_changed,
            window_changed=win_changed,
            added=added,
            removed=removed,
        )

    def has_dialog_or_alert(self) -> bool:
        return any(
            n.role.lower() in {"dialog", "alert"}
            for n in self.nodes
        )


def capture_ui_state(tracker: AtspiTracker | None, window: str | None = None, limit: int = 300) -> UIState:
    """Build a UIState from an AtspiTracker without reading password field values."""
    if tracker is None or tracker.adapter is None:
        return UIState(app=window or "", window="", nodes=[], focus="")
    app_node, win_node = tracker._target_window(window)
    if win_node is None:
        return UIState(app=window or "", window="", nodes=[], focus="")

    a = tracker.adapter
    app_name = a.name(app_node) if app_node is not None else (window or "")
    win_name = a.name(win_node)
    nodes: list[UINode] = []
    focus = ""

    def walk(node: Any, path: str, parent_name: str, siblings: tuple[str, ...]) -> None:
        if len(nodes) >= limit:
            return
        role = a.role(node).strip()
        raw_name = a.name(node).strip()
        # Never read password field text/contents
        safe_name = "" if role.lower() == "password text" else raw_name
        actions = tuple(a.actions(node))
        states = ("active",) if a.active(node) else ()
        if "active" in states and safe_name and role.lower() in (INTERACTIVE_ROLES | set(EDIT_ROLES)):
            nonlocal focus
            focus = safe_name
        if node is not win_node:
            nodes.append(
                UINode(
                    path=path,
                    role=role,
                    name=safe_name,
                    actions=actions,
                    states=states,
                    parent_name=parent_name,
                    sibling_names=siblings,
                )
            )
        children = a.children(node)
        child_names = tuple(
            ("" if a.role(c).lower() == "password text" else a.name(c).strip())
            for c in children
        )
        for idx, child in enumerate(children):
            sibs = tuple(nm for j, nm in enumerate(child_names) if j != idx and nm)
            walk(child, f"{path}/{idx}", safe_name or role, sibs)

    walk(win_node, "0", win_name, ())
    return UIState(app=app_name, window=win_name, nodes=nodes, focus=focus)
