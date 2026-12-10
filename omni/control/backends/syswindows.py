"""List top-level window titles on Windows (ctypes, no extra deps) and Linux (wmctrl/xdotool)."""
from __future__ import annotations

import shutil
import subprocess
import sys


def list_windows() -> tuple[list[str], str | None]:
    """Return (visible window titles, foreground title). Empty if nothing is available."""
    if sys.platform.startswith("win"):
        return _windows()
    if sys.platform.startswith("linux"):
        return _linux()
    return [], None


def _windows() -> tuple[list[str], str | None]:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    titles: list[str] = []

    def title_of(hwnd: int) -> str:
        n = user32.GetWindowTextLengthW(hwnd)
        if not n:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value

    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if user32.IsWindowVisible(hwnd):
            title = title_of(hwnd)
            if title:
                titles.append(title)
        return True

    user32.EnumWindows(proc_type(callback), 0)
    return titles, title_of(user32.GetForegroundWindow()) or None


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _linux() -> tuple[list[str], str | None]:
    titles: list[str] = []
    foreground: str | None = None
    if shutil.which("wmctrl"):
        for line in _run(["wmctrl", "-l"]).splitlines():
            parts = line.split(None, 3)
            if len(parts) == 4:
                titles.append(parts[3].strip())
    if shutil.which("xdotool"):
        foreground = _run(["xdotool", "getactivewindow", "getwindowname"]).strip() or None
    if not titles and shutil.which("hyprctl"):
        import json
        try:
            for client in json.loads(_run(["hyprctl", "clients", "-j"]) or "[]"):
                if client.get("title"):
                    titles.append(client["title"])
            active = json.loads(_run(["hyprctl", "activewindow", "-j"]) or "{}")
            foreground = active.get("title") or foreground
        except ValueError:
            pass
    return titles, foreground
