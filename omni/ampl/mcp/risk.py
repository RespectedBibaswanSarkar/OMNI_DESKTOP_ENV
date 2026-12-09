from __future__ import annotations

import re

_CONSEQUENTIAL_RE = re.compile(
    r"\b(delete|remove|erase|send|submit|pay|purchase|buy|install|uninstall|format|reset|sign out|log out|publish|share)\b",
    re.IGNORECASE,
)
_CREDENTIAL_RE = re.compile(
    r"\b(password|otp|captcha|2fa|verification|pin|cvv|passcode)\b",
    re.IGNORECASE,
)
_DESTRUCTIVE_OR_FINANCIAL_RE = re.compile(
    r"\b(delete|remove|erase|pay|purchase|buy|format|reset|uninstall)\b",
    re.IGNORECASE,
)


def classify_risk(name: str, role: str = "", kind: str = "") -> str:
    """Classify a UI control into credential | consequential | read-only | reversible."""
    role_low = (role or "").strip().lower()
    text = (name or "").replace("_", " ").replace(".", " ")
    if role_low == "password text" or _CREDENTIAL_RE.search(text):
        return "credential"
    if _CONSEQUENTIAL_RE.search(text):
        return "consequential"
    if kind == "read" or (role_low in {"label", "heading"} and kind not in {"click", "type", "select", "key"}):
        return "read-only"
    return "reversible"


def is_financial_or_destructive(name: str) -> bool:
    """Return True if action text belongs to financial or destructive classes."""
    text = (name or "").replace("_", " ").replace(".", " ")
    return bool(_DESTRUCTIVE_OR_FINANCIAL_RE.search(text))
