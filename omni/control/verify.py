"""Post-conditions: an action only counts as done when the world says so."""
from __future__ import annotations

from typing import Callable

from omni.control.types import Action, Observation

Check = Callable[["Observation | None", Observation], tuple[bool, str]]


def expect_element(name: str, role: str | None = None) -> Check:
    def check(_before: Observation | None, after: Observation) -> tuple[bool, str]:
        found = after.find(name, role)
        return (found is not None, f"element {name!r} {'present' if found else 'missing'}")
    return check


def expect_window(substring: str) -> Check:
    needle = substring.lower()

    def check(_before: Observation | None, after: Observation) -> tuple[bool, str]:
        titles = [after.window or "", *after.windows]
        hit = any(needle in t.lower() for t in titles)
        return hit, f"window containing {substring!r} {'found' if hit else 'not found'}"
    return check


def expect_value(name: str, text: str) -> Check:
    def check(_before: Observation | None, after: Observation) -> tuple[bool, str]:
        element = after.find(name)
        ok = bool(element and element.value and text in element.value)
        return ok, f"{name!r} {'contains' if ok else 'does not contain'} the typed text"
    return check


def expect_typed(name: str, text: str, mode: str = "insert") -> Check:
    """Typing worked only if the text NEWLY appeared (or the field now equals it).

    "The field contains the text" is not enough: if the same text was already there, a no-op
    would pass. When the field's value is unreadable, fall back to "the UI changed".
    """
    changed = expect_changed()

    def check(before: Observation | None, after: Observation) -> tuple[bool, str]:
        element = after.find(name)
        if element is None or element.value is None:
            return changed(before, after)                       # unreadable control: weaker evidence
        previous = before.find(name) if before is not None else None
        earlier = previous.value if previous is not None and previous.value is not None else ""
        if mode == "replace":                                    # end state is what matters
            ok = element.value == text
            return ok, f"{name!r} {'now holds' if ok else 'does not hold'} exactly the requested text"
        if element.value == text and earlier != text:           # content was replaced by the text
            return True, f"{name!r} now holds exactly the typed text"
        if element.value.count(text) > earlier.count(text):
            return True, f"{name!r} gained the typed text"
        return False, f"{name!r} did not gain the typed text"
    return check


def expect_changed() -> Check:
    def check(before: Observation | None, after: Observation) -> tuple[bool, str]:
        if before is None:
            return True, "no earlier observation to compare"
        changed = before.fingerprint() != after.fingerprint()
        return changed, "screen/UI state changed" if changed else "UI state unchanged"
    return check


def default_check(action: Action) -> Check:
    """Strongest check we can derive from the action alone."""
    if action.kind == "open":
        needle = (action.app or action.target or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if needle:
            window_check, changed = expect_window(needle.split(".")[0]), expect_changed()

            def open_check(before: Observation | None, after: Observation) -> tuple[bool, str]:
                ok, why = window_check(before, after)
                return (ok, why) if ok else changed(before, after)
            return open_check
        return expect_changed()
    if action.kind == "type" and action.target and action.text:
        return expect_typed(action.target, action.text, action.mode)
    if action.kind == "wait":
        return lambda _b, _a: (True, "waited")
    return expect_changed()
