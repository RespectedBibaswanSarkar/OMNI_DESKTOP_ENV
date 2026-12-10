"""Rung 0: native launch/open. Cheapest and most reliable; verified via window titles."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

from omni.control.backends.syswindows import list_windows
from omni.control.base import ControlBackend
from omni.control.types import Action, Element, Observation

EXECUTABLE_SUFFIXES = {".exe", ".bat", ".cmd", ".com", ".msi", ".scr", ".ps1", ".vbs", ".js", ".sh", ".jar", ".lnk"}


class NativeOpenBackend(ControlBackend):
    name = "native-open"
    rung = 0
    cost = 0.0
    supported = frozenset({"open"})

    def __init__(self, allowed_apps: set[str] | None = None) -> None:
        """``allowed_apps``: if given, only these application names may be launched by name."""
        self.allowed_apps = {a.lower() for a in allowed_apps} if allowed_apps else None

    def observe(self, app: str | None = None) -> Observation:
        titles, foreground = list_windows()
        return Observation(source=self.name, app=app, window=foreground, windows=titles,
                           elements=[Element(ref=t, role="window", name=t) for t in titles])

    def act(self, action: Action) -> tuple[bool, str]:
        target = (action.target or action.app or "").strip()
        if not target:
            return False, "nothing to open"
        if target.lower().startswith(("http://", "https://")):
            return (bool(webbrowser.open(target)), f"opened URL {target}")
        path = Path(target).expanduser()
        if path.exists():
            if path.suffix.lower() in EXECUTABLE_SUFFIXES:
                return False, f"refusing to run executable file {path.name}"
            return self._open_path(str(path))
        return self._launch_by_name(target)

    def _open_path(self, path: str) -> tuple[bool, str]:
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
            else:
                opener = "open" if sys.platform == "darwin" else "xdg-open"
                if not shutil.which(opener):
                    return False, f"{opener} not installed"
                subprocess.Popen([opener, path], start_new_session=True)  # noqa: S603
            return True, f"opened {path}"
        except OSError as exc:
            return False, f"{type(exc).__name__}: {exc}"

    def _launch_by_name(self, name: str) -> tuple[bool, str]:
        if self.allowed_apps is not None and name.lower() not in self.allowed_apps:
            return False, f"{name!r} is not in the allowed application list"
        if Path(name).suffix.lower() in EXECUTABLE_SUFFIXES:
            return False, "refusing to launch by file name with an executable extension"
        try:
            if sys.platform.startswith("win"):
                os.startfile(name)  # type: ignore[attr-defined]  # noqa: S606  (PATH / App Paths / Start menu)
                return True, f"launched {name}"
            exe = shutil.which(name)
            if exe:
                subprocess.Popen([exe], start_new_session=True)  # noqa: S603
                return True, f"launched {exe}"
            if shutil.which("gtk-launch"):
                done = subprocess.run(["gtk-launch", name], capture_output=True, timeout=5, check=False)  # noqa: S603
                return done.returncode == 0, f"gtk-launch {name} exit {done.returncode}"
            return False, f"cannot find an application called {name!r}"
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"{type(exc).__name__}: {exc}"
