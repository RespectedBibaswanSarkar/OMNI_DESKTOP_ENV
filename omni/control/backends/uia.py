"""Rung 2 (Windows): UI Automation accessibility tree via the ``uiautomation`` package.

STATUS: written against the documented ``uiautomation`` API but NOT executed in the
development sandbox (no Windows desktop). Smoke test on a Windows machine:
    pip install uiautomation
    python -m omni.main control observe --app notepad
"""
from __future__ import annotations

import re
import sys
import time
from collections import Counter
from typing import Any

from omni.control.base import ControlBackend
from omni.control.types import Action, Element, Observation


class UIABackend(ControlBackend):
    name = "windows-uia"
    rung = 2
    cost = 0.1
    needs_memory_mb = 50.0
    supported = frozenset({"focus", "click", "type", "key", "scroll"})
    MAX_DEPTH = 8
    MAX_VISIT = 500            # nodes inspected per observation (each costs cross-process calls)
    MAX_INTERACTIVE = 150      # buttons, menu items, edit fields, tabs ...: what actions need
    MAX_OTHER = 50             # static text, images, panes
    INTERACTIVE = frozenset({"button", "menuitem", "edit", "document", "tabitem", "checkbox", "radiobutton",
                             "combobox", "hyperlink", "listitem", "treeitem", "slider", "splitbutton", "menu",
                             "toolbar"})
    CACHE_TTL_S = 3.0          # elements found by the last observation may be reused by act() for this long
    NOISE_ROLES = frozenset({"scrollbar", "thumb"})
    NOISE_NAMES = re.compile(r"^(vertical|horizontal) (large |small )?(increase|decrease|thumb)$", re.I)

    def __init__(self) -> None:
        self._auto: Any = None
        self._cache: dict[str, Any] | None = None

    def available(self) -> bool:
        if not sys.platform.startswith("win"):
            return False
        try:
            import uiautomation as auto  # type: ignore[import-not-found]
            self._auto = auto
            return True
        except Exception:  # noqa: BLE001
            return False

    def _window(self, app: str | None) -> Any:
        """Top-level window for ``app`` (case-insensitive title match), or None if it is not open.

        With no ``app`` the foreground window is used. With an ``app`` we NEVER fall back to the
        foreground window: acting on a different window than the one asked for is unsafe.
        (``uiautomation``'s own SubName match is case-sensitive, so "notepad" would miss
        "Untitled - Notepad".)
        """
        auto = self._auto
        if not app:
            return auto.GetForegroundControl()
        wanted = app.strip().lower()
        matches = [w for w in auto.GetRootControl().GetChildren() if wanted in (w.Name or "").lower()]
        if not matches:
            return None
        foreground = auto.GetForegroundControl()
        for window in matches:                      # prefer the focused one when several match
            if foreground is not None and getattr(window, "NativeWindowHandle", None) == getattr(foreground, "NativeWindowHandle", object()):
                return window
        return matches[0]

    @staticmethod
    def _same_window(a: Any, b: Any) -> bool:
        """Same top-level window? uiautomation returns fresh objects on every call, so compare handles."""
        if a is b:
            return True
        ha, hb = getattr(a, "NativeWindowHandle", 0), getattr(b, "NativeWindowHandle", 0)
        return bool(ha) and ha == hb

    def _activate(self, window: Any) -> None:
        """Bring ``window`` forward, unless a window of the same app (e.g. an open dialog) already has focus."""
        try:
            fg = self._auto.GetForegroundControl()
            if fg is not None and getattr(fg, "ProcessId", None) == getattr(window, "ProcessId", object()):
                return
        except Exception:  # noqa: BLE001
            pass
        getattr(window, "SetActive", window.SetFocus)()

    def _app_windows(self, app: str | None) -> list[Any]:
        """The app's main window plus every other top-level window of the SAME process.

        Menus, flyouts and dialogs are separate top-level windows (not children of the main
        window), so looking only at the title-matched window cannot see an open menu.
        Windows of other processes are never included.
        """
        main = self._window(app)
        if main is None:
            return []
        try:
            pid = main.ProcessId
            extra = [w for w in self._auto.GetRootControl().GetChildren()
                     if not self._same_window(w, main) and getattr(w, "ProcessId", None) == pid]
        except Exception:  # noqa: BLE001
            extra = []
        return [main, *extra]

    @staticmethod
    def _read_text(control: Any) -> str | None:
        """Current text of an edit/document control: ValuePattern first, then TextPattern."""
        try:
            value = control.GetValuePattern().Value
            if value is not None:
                return str(value)
        except Exception:  # noqa: BLE001
            pass
        try:
            return control.GetTextPattern().DocumentRange.GetText(2000)
        except Exception:  # noqa: BLE001
            return None

    def observe(self, app: str | None = None) -> Observation:
        auto = self._auto
        windows = self._app_windows(app)
        if not windows:
            return Observation(source=self.name, app=app, window=None, elements=[])
        interactive: list[Element] = []
        other: list[Element] = []
        kept: list[tuple[int, str, Any]] = []             # (window index, lower-case name, control) for act()
        counts: Counter[str] = Counter()
        truncated, visited = False, 0
        for win_index, root in enumerate(windows):        # main window first, then its popups/dialogs
            previous_name = None
            for control, _depth in auto.WalkControl(root, includeTop=False, maxDepth=self.MAX_DEPTH):
                visited += 1
                if visited > self.MAX_VISIT:
                    truncated = True
                    break
                role = (control.ControlTypeName or "").replace("Control", "").lower()
                counts[role] += 1                         # counted even when not listed (change detection)
                name = (control.Name or "").strip()
                if role in self.NOISE_ROLES or self.NOISE_NAMES.match(name):
                    continue                              # scrollbar parts carry no information
                if not name and role not in ("edit", "document"):
                    continue
                if role == "text" and name == previous_name:
                    continue                              # a label that just repeats its parent's name
                previous_name = name
                value = self._read_text(control) if role in ("edit", "document") else None
                # Only the properties verification needs: every extra property is a slow cross-process call.
                element = Element(ref=name, role=role, name=name, value=value, bbox=None,
                                  enabled=bool(control.IsEnabled))
                bucket, limit = ((interactive, self.MAX_INTERACTIVE) if role in self.INTERACTIVE
                                 else (other, self.MAX_OTHER))
                if len(bucket) < limit:
                    bucket.append(element)
                    kept.append((win_index, name.lower(), control))
                else:
                    truncated = True
            if visited > self.MAX_VISIT:
                break
        self._cache = {"app": (app or "").lower(), "time": time.monotonic(), "items": kept, "windows": len(windows)}
        titles = [w.Name for w in windows if w.Name]
        return Observation(source=self.name, app=app, window=windows[0].Name, windows=titles,
                           elements=interactive + other, truncated=truncated, role_counts=dict(counts),
                           visited=min(visited, self.MAX_VISIT))

    @staticmethod
    def _role_ok(control: Any, action: Action) -> bool:
        """If the action names a role, the control must have it (a label is not an edit box)."""
        if not action.role:
            return True
        role = (getattr(control, "ControlTypeName", "") or "").replace("Control", "").lower()
        return role == action.role.strip().lower()

    @staticmethod
    def _typed_ok(control: Any, action: Action) -> bool:
        """Read the control back: did the typed text really land in THIS control?"""
        role = (getattr(control, "ControlTypeName", "") or "").replace("Control", "").lower()
        if role not in ("edit", "document"):
            return True                                   # cannot read other roles back reliably
        current = UIABackend._read_text(control)
        if current is None:
            return True
        return current == action.text if action.mode == "replace" else (action.text or "") in current

    def _cached_find(self, action: Action) -> Any:
        """Reuse the control the preceding observation already located (saves a second full tree walk).

        Only used within CACHE_TTL_S, for the same app, and only if the control still answers;
        otherwise returns None and the caller falls back to a fresh search.
        """
        cache = self._cache
        if not cache or cache["app"] != (action.app or "").lower() \
                or time.monotonic() - cache["time"] > self.CACHE_TTL_S:
            return None
        wanted = (action.target or "").lower()
        for win in range(cache["windows"] - 1, -1, -1):  # an open menu/dialog (popup) takes priority
            for index, name, control in cache["items"]:
                if index == win and name == wanted and self._role_ok(control, action):
                    try:
                        if control.IsEnabled:
                            return control
                    except Exception:  # noqa: BLE001 - stale handle: fall back to a fresh walk
                        return None
            for index, name, control in cache["items"]:
                if index == win and name and wanted in name and self._role_ok(control, action):
                    try:
                        if control.IsEnabled:
                            return control
                    except Exception:  # noqa: BLE001
                        return None
        return None

    def _find(self, action: Action) -> Any:
        cached = self._cached_find(action)
        if cached is not None:
            return cached
        auto = self._auto
        windows = self._app_windows(action.app)
        wanted = (action.target or "").lower()
        substring = None
        for root in reversed(windows):                   # an open menu/dialog (popup) takes priority
            for control, _depth in auto.WalkControl(root, includeTop=False, maxDepth=self.MAX_DEPTH):
                name = (control.Name or "").lower()
                if control.IsEnabled and name and self._role_ok(control, action):
                    if name == wanted:
                        return control
                    if substring is None and wanted in name:
                        substring = control
            if substring is not None:
                return substring
        return None

    def _paste(self, control: Any, action: Action) -> tuple[bool, str]:
        """Type by clipboard: set the clipboard text, press Ctrl+V, restore the old text clipboard."""
        auto = self._auto
        try:
            old = auto.GetClipboardText()
        except Exception:  # noqa: BLE001
            old = None
        if old is None:
            return False, "paste unavailable: could not read the current clipboard safely (use insert mode)"
        try:
            auto.SetClipboardText(action.text)
            control.SetFocus()
            control.SendKeys("{Ctrl}v", waitTime=_INPUT_WAIT)
            time.sleep(0.2)
        finally:
            try:
                auto.SetClipboardText(old)
            except Exception:  # noqa: BLE001
                pass
        if self._typed_ok(control, Action("type", target=action.target, text=action.text, mode="insert")):
            return True, f"pasted into {action.target}"
        return True, f"pasted, but text not found in {action.target!r} (read-back mismatch)"

    def act(self, action: Action) -> tuple[bool, str]:
        auto = self._auto
        if action.kind in ("key", "scroll") and action.app:
            window = self._window(action.app)
            if window is None:
                return False, f"precondition: no open window matches app {action.app!r}"
            self._activate(window)      # keys go to the focused window
        if action.kind == "key":
            if not action.key:
                return False, "no key given"
            auto.SendKeys(_to_uia_keys(action.key), waitTime=_INPUT_WAIT)
            return True, f"sent keys {action.key}"
        if action.kind == "scroll":
            auto.WheelDown(abs(action.amount) or 3) if action.amount >= 0 else auto.WheelUp(abs(action.amount))
            return True, "scrolled"
        if action.app and self._window(action.app) is None:
            return False, f"precondition: no open window matches app {action.app!r}"
        if action.kind == "type" and action.mode == "raw":
            if not action.app or not action.text:
                return False, "raw typing needs an app and text"
            window = self._window(action.app)
            self._activate(window)
            fg = auto.GetForegroundControl()
            if fg is None or getattr(fg, "ProcessId", None) != getattr(window, "ProcessId", object()):
                return False, "precondition: the app window is not in the foreground; raw text not sent"
            auto.SendKeys(_literal(action.text), interval=_TYPE_INTERVAL, waitTime=_INPUT_WAIT)
            return True, "sent raw text to the focused window"
        control = self._find(action)
        if control is None:
            return False, f"element {action.target!r} not found"
        if action.kind == "focus":
            control.SetFocus()
            return True, f"focused {action.target}"
        if action.kind == "click":
            try:
                control.GetInvokePattern().Invoke()
            except Exception:  # noqa: BLE001 - fall back to a physical click
                control.Click(waitTime=_INPUT_WAIT)
            return True, f"clicked {action.target}"
        if action.kind == "type":
            if action.text is None:
                return False, "no text given"
            if action.mode == "paste":
                return self._paste(control, action)
            if action.mode == "replace":
                try:
                    done = bool(control.GetValuePattern().SetValue(action.text))
                except Exception:  # noqa: BLE001 - no ValuePattern, or read-only
                    done = False
                if not done:                          # select all, then type over the selection
                    control.SetFocus()
                    control.SendKeys("{Ctrl}a" + _literal(action.text), interval=_TYPE_INTERVAL, waitTime=_INPUT_WAIT)
                return (True, f"replaced content of {action.target}") if self._typed_ok(control, action) else (True, f"typed, but text not found in {action.target!r} after replace (read-back mismatch)")
            control.SetFocus()                        # insert: type at the caret, keep existing text
            control.SendKeys(_literal(action.text), interval=_TYPE_INTERVAL, waitTime=_INPUT_WAIT)
            return (True, f"typed into {action.target}") if self._typed_ok(control, action) else (True, f"typed, but text not found in {action.target!r} after insert (read-back mismatch)")
        return False, f"unsupported action {action.kind}"


# uiautomation sleeps 0.5 s after every input by default; the ladder already polls for the result.
_INPUT_WAIT = 0.05
# 0.01 s between keystrokes garbled text in 5 of 6 trials on Windows 11 Notepad; 0.05 s gave 5 of 6 exact.
_TYPE_INTERVAL = 0.05


def _literal(text: str) -> str:
    """Escape text so uiautomation types it literally instead of interpreting {Win}, {Ctrl}, ...

    Without this, model-supplied text such as ``{Win}r`` would press keys instead of typing
    characters. Braces are escaped; newlines and tabs become real key presses.
    """
    out: list[str] = []
    for ch in text:
        if ch == "{":
            out.append("{{}")
        elif ch == "}":
            out.append("{}}")
        elif ch == "\r":
            continue
        elif ch == "\n":
            out.append("{Enter}")
        elif ch == "\t":
            out.append("{Tab}")
        else:
            out.append(ch)
    return "".join(out)


def _to_uia_keys(combo: str) -> str:
    """'ctrl+s' -> '{Ctrl}s', 'enter' -> '{Enter}' for uiautomation.SendKeys."""
    parts = [p.strip() for p in combo.lower().split("+") if p.strip()]
    mods = {"ctrl": "{Ctrl}", "alt": "{Alt}", "shift": "{Shift}", "win": "{Win}"}
    out = "".join(mods[p] for p in parts[:-1] if p in mods)
    last = parts[-1] if parts else ""
    return out + (f"{{{last.capitalize()}}}" if len(last) > 1 else last)
