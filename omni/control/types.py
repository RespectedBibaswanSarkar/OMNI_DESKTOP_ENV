"""Backend-independent vocabulary for observing and acting on any application."""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Any

ACTION_KINDS = frozenset({"open", "focus", "click", "type", "key", "scroll", "wait"})


@dataclass(frozen=True)
class Element:
    ref: str                              # backend-specific stable-ish handle
    role: str                             # button, text, edit, window, dialog, ...
    name: str = ""
    value: str | None = None
    bbox: tuple[int, int, int, int] | None = None   # left, top, right, bottom (screen px)
    enabled: bool = True

    def centre(self) -> tuple[int, int] | None:
        if not self.bbox:
            return None
        left, top, right, bottom = self.bbox
        return (left + right) // 2, (top + bottom) // 2


@dataclass
class Observation:
    """What a backend can currently see. ``text`` and element names are UNTRUSTED data."""
    source: str
    app: str | None = None
    window: str | None = None
    elements: list[Element] = field(default_factory=list)
    windows: list[str] = field(default_factory=list)
    screen_hash: str | None = None        # perceptual-ish hash for pixel-only backends
    captured_at: float = field(default_factory=time.time)
    truncated: bool = False               # True if the element list was cut off by a budget
    role_counts: dict[str, int] = field(default_factory=dict)   # every visited node by role, even if not listed
    visited: int = 0                      # nodes inspected while reading (a cost measure)

    def find(self, name: str, role: str | None = None) -> Element | None:
        """Exact name match first, then case-insensitive substring. Skips disabled elements."""
        wanted = name.strip().lower()
        pool = [e for e in self.elements if e.enabled and (role is None or e.role.lower() == role.lower())]
        for element in pool:
            if element.name.strip().lower() == wanted:
                return element
        for element in pool:
            if wanted and wanted in element.name.lower():
                return element
        return None

    def fingerprint(self) -> str:
        h = hashlib.sha1()
        h.update((self.window or "").encode())
        for title in self.windows:
            h.update(title.encode())
        for e in self.elements:
            h.update(f"{e.role}|{e.name}|{e.value}|{e.enabled}".encode())
        if self.screen_hash:
            h.update(self.screen_hash.encode())
        for role, count in sorted(self.role_counts.items()):      # catches changes hidden by truncation
            h.update(f"#{role}={count}".encode())
        return h.hexdigest()

    def summary(self, limit: int = 40) -> str:
        lines = [f"window: {self.window or '?'}"]
        for e in self.elements[:limit]:
            suffix = f" = {e.value!r}" if e.value else ""
            lines.append(f"- [{e.role}] {e.name!r}{suffix}{'' if e.enabled else ' (disabled)'}")
        if len(self.elements) > limit:
            lines.append(f"... {len(self.elements) - limit} more")
        if self.truncated:
            lines.append(f"(truncated: inspected {self.visited} nodes, listed {len(self.elements)}; "
                         f"the app has more than were read)")
        return "\n".join(lines)


@dataclass(frozen=True)
class Action:
    kind: str
    target: str | None = None             # element name, app name, path or URL
    text: str | None = None
    key: str | None = None                # e.g. "enter", "ctrl+s"
    role: str | None = None
    app: str | None = None
    amount: int = 0                       # scroll clicks (+down / -up)
    seconds: float = 0.0                  # wait
    mode: str = "insert"                  # type: "insert" at the caret (default) or "replace" all content

    def __post_init__(self) -> None:
        if self.kind not in ACTION_KINDS:
            raise ValueError(f"unknown action kind {self.kind!r}")
        if self.mode not in ("insert", "replace", "paste", "raw"):
            raise ValueError(f"unknown type mode {self.mode!r}")

    @property
    def repeat_unsafe(self) -> bool:
        """True if doing it twice differs from doing it once (a second Escape/Delete/insert/click/launch)."""
        return self.kind in ("key", "click", "open") or (self.kind == "type" and self.mode in ("insert", "paste", "raw"))

    def label(self) -> str:
        return " ".join(str(x) for x in (self.kind, self.target or "", self.key or "", self.text or "") if x)


@dataclass
class Attempt:
    backend: str
    rung: int
    performed: bool
    verified: bool
    detail: str


@dataclass
class StepResult:
    ok: bool
    action: Action
    backend: str | None = None
    rung: int | None = None
    verified: bool = False
    detail: str = ""
    needs_confirmation: bool = False
    uncertain: bool = False               # performed, but the result could not be verified and was NOT repeated
    attempts: list[Attempt] = field(default_factory=list)
    timing: dict[str, float] = field(default_factory=dict)   # seconds spent per phase (see ControlLadder)

    @property
    def escalated(self) -> bool:
        return len({a.backend for a in self.attempts}) > 1

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "action": self.action.label(), "backend": self.backend, "rung": self.rung,
                "verified": self.verified, "detail": self.detail, "needs_confirmation": self.needs_confirmation,
                "uncertain": self.uncertain, "escalated": self.escalated, "timing": self.timing,
                "attempts": [a.__dict__ for a in self.attempts]}
