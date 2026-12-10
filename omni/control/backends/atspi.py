"""Rung 2 (Linux): AT-SPI accessibility tree via ``pyatspi``.

STATUS: written against the documented pyatspi API but NOT executed in the development
sandbox (no desktop session). Needs: python3-pyatspi, and accessibility enabled
(gsettings set org.gnome.desktop.interface toolkit-accessibility true). Smoke test:
    python -m omni.main control observe --app gedit
"""
from __future__ import annotations

import sys
from typing import Any

from omni.control.base import ControlBackend
from omni.control.types import Action, Element, Observation


class AtspiBackend(ControlBackend):
    name = "linux-atspi"
    rung = 2
    cost = 0.1
    needs_memory_mb = 50.0
    supported = frozenset({"focus", "click", "type"})
    MAX_ELEMENTS = 150
    MAX_DEPTH = 8

    def __init__(self) -> None:
        self._atspi: Any = None

    def available(self) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        try:
            import pyatspi  # type: ignore[import-not-found]
            pyatspi.Registry.getDesktop(0)
            self._atspi = pyatspi
            return True
        except Exception:  # noqa: BLE001
            return False

    def _app_node(self, app: str | None) -> Any:
        desktop = self._atspi.Registry.getDesktop(0)
        wanted = (app or "").lower()
        for i in range(desktop.childCount):
            node = desktop.getChildAtIndex(i)
            if node is not None and wanted and wanted in (node.name or "").lower():
                return node
        return None

    def _walk(self, node: Any, depth: int = 0):
        if node is None or depth > self.MAX_DEPTH:
            return
        for i in range(node.childCount):
            child = node.getChildAtIndex(i)
            if child is None:
                continue
            yield child
            yield from self._walk(child, depth + 1)

    def _element(self, node: Any) -> Element:
        pyatspi = self._atspi
        bbox = None
        try:
            ext = node.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
            bbox = (ext.x, ext.y, ext.x + ext.width, ext.y + ext.height)
        except Exception:  # noqa: BLE001
            pass
        value = None
        try:
            text = node.queryText()
            value = text.getText(0, min(text.characterCount, 500))
        except Exception:  # noqa: BLE001
            pass
        enabled = True
        try:
            enabled = node.getState().contains(pyatspi.STATE_ENABLED)
        except Exception:  # noqa: BLE001
            pass
        return Element(ref=str(id(node)), role=node.getRoleName(), name=(node.name or "").strip(),
                       value=value, bbox=bbox, enabled=enabled)

    def observe(self, app: str | None = None) -> Observation:
        root = self._app_node(app)
        elements: list[Element] = []
        if root is not None:
            for node in self._walk(root):
                el = self._element(node)
                if el.name or el.role in ("text", "entry", "terminal"):
                    elements.append(el)
                if len(elements) >= self.MAX_ELEMENTS:
                    break
        return Observation(source=self.name, app=app, window=getattr(root, "name", None), elements=elements)

    def _find(self, action: Action) -> Any:
        root = self._app_node(action.app)
        wanted = (action.target or "").lower()
        for node in self._walk(root):
            name = (node.name or "").lower()
            if name and (name == wanted or wanted in name):
                return node
        return None

    def act(self, action: Action) -> tuple[bool, str]:
        node = self._find(action)
        if node is None:
            return False, f"element {action.target!r} not found"
        try:
            if action.kind == "focus":
                return bool(node.queryComponent().grabFocus()), f"focused {action.target}"
            if action.kind == "click":
                return bool(node.queryAction().doAction(0)), f"activated {action.target}"
            if action.kind == "type" and action.text is not None:
                editable = node.queryEditableText()
                editable.setTextContents(action.text)
                return True, f"typed into {action.target}"
        except Exception as exc:  # noqa: BLE001
            return False, f"{type(exc).__name__}: {exc}"
        return False, f"unsupported action {action.kind}"
