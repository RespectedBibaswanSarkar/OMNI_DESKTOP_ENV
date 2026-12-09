from __future__ import annotations

import math
import random
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from omni.desktop.apps import KIND_TABLE, AppEntry, AppIndex, normalize_query
from omni.multimodel import MultiModelRuntime

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _default_db_path() -> Path:
    return Path.home() / ".local" / "share" / "omni" / "appmodels.db"


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall((text or "").lower()))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


@dataclass(frozen=True)
class AppCandidate:
    desktop_id: str
    name: str
    score: float
    semantic: float
    posterior: float
    running_bonus: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "desktop_id": self.desktop_id,
            "name": self.name,
            "score": round(self.score, 4),
            "semantic": round(self.semantic, 4),
            "posterior": round(self.posterior, 4),
            "running_bonus": round(self.running_bonus, 4),
        }


@dataclass(frozen=True)
class AppMapResult:
    desktop_id: str
    confidence: float
    alternatives: list[AppCandidate]
    needs_user: bool
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "desktop_id": self.desktop_id,
            "confidence": round(self.confidence, 4),
            "alternatives": [c.as_dict() for c in self.alternatives],
            "needs_user": self.needs_user,
            "reason": self.reason,
        }


class AppOutcomeStore:
    """SQLite-backed Beta(alpha, beta) success posterior per (task_kind, desktop_id)."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS app_outcomes (
                    task_kind TEXT NOT NULL,
                    desktop_id TEXT NOT NULL,
                    alpha REAL NOT NULL DEFAULT 1.0,
                    beta REAL NOT NULL DEFAULT 1.0,
                    PRIMARY KEY (task_kind, desktop_id)
                )
                """
            )

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def get_params(self, task_kind: str, desktop_id: str) -> tuple[float, float]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT alpha, beta FROM app_outcomes WHERE task_kind = ? AND desktop_id = ?",
                (task_kind, desktop_id),
            ).fetchone()
        if row is None:
            return (1.0, 1.0)
        return (float(row[0]), float(row[1]))

    def posterior_mean(self, task_kind: str, desktop_id: str) -> float:
        a, b = self.get_params(task_kind, desktop_id)
        return a / (a + b)

    def sample_beta(self, task_kind: str, desktop_id: str, rng: random.Random) -> float:
        a, b = self.get_params(task_kind, desktop_id)
        return rng.betavariate(a, b)

    def record_outcome(self, task_kind: str, desktop_id: str, success: bool) -> tuple[float, float]:
        a, b = self.get_params(task_kind, desktop_id)
        if success:
            a += 1.0
        else:
            b += 1.0
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO app_outcomes (task_kind, desktop_id, alpha, beta)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(task_kind, desktop_id)
                DO UPDATE SET alpha = excluded.alpha, beta = excluded.beta
                """,
                (task_kind, desktop_id, a, b),
            )
        return (a, b)


class AppMapper:
    """Maps a task description to an installed desktop application."""

    def __init__(
        self,
        app_index: AppIndex,
        multimodel: MultiModelRuntime | None = None,
        store: AppOutcomeStore | None = None,
        seed: int = 7,
    ) -> None:
        self.app_index = app_index
        self.multimodel = multimodel
        self.store = store or AppOutcomeStore()
        self.rng = random.Random(seed)

    def _has_explicit_kind(self, query: str) -> bool:
        qt = set(normalize_query(query).split())
        if not qt:
            return False
        for kind in KIND_TABLE:
            kt = set(kind.split())
            if kt <= qt or (qt & kt and kind in {"browser", "editor", "terminal", "files", "calculator", "calendar", "email", "mail", "ide", "settings", "notepad"}):
                return True
        return False

    def _is_running(self, entry: AppEntry, running_set: set[str]) -> bool:
        if not running_set:
            return False
        candidates = {
            entry.desktop_id.lower(),
            entry.stem.lower(),
            entry.name.lower(),
            entry.wm_class.lower(),
        } - {""}
        return bool(candidates & running_set)

    def _semantic_scores(self, task_text: str, entries: list[AppEntry]) -> list[float]:
        if self.multimodel is not None and entries:
            docs = [f"{e.name}. {e.generic}. {e.comment}. {' '.join(e.keywords)}" for e in entries]
            vecs = self.multimodel.embed([task_text] + docs)
            if vecs and len(vecs) == len(entries) + 1:
                q_vec = vecs[0]
                return [_cosine(q_vec, v) for v in vecs[1:]]

        q_tok = _tokens(task_text)
        return [_jaccard(q_tok, entry.tokens()) for entry in entries]

    def map_task(
        self,
        task_text: str,
        task_kind: str = "ui",
        running_apps: Iterable[str] | None = None,
        reversible: bool = True,
    ) -> AppMapResult:
        entries = self.app_index.entries()
        if not entries:
            return AppMapResult(desktop_id="", confidence=0.0, alternatives=[], needs_user=True, reason="no apps indexed")

        if self._has_explicit_kind(task_text):
            resolved = self.app_index.resolve(task_text)
            if resolved is not None:
                cand = AppCandidate(
                    desktop_id=resolved.desktop_id,
                    name=resolved.name,
                    score=0.95,
                    semantic=1.0,
                    posterior=self.store.posterior_mean(task_kind, resolved.desktop_id),
                    running_bonus=1.0 if self._is_running(resolved, {a.lower() for a in (running_apps or [])}) else 0.0,
                )
                return AppMapResult(
                    desktop_id=resolved.desktop_id,
                    confidence=0.95,
                    alternatives=[cand],
                    needs_user=False,
                    reason="explicit app-type resolved via AppIndex",
                )

        running_set = {str(a).strip().lower() for a in (running_apps or []) if str(a).strip()}
        sem_scores = self._semantic_scores(task_text, entries)

        candidates: list[AppCandidate] = []
        for entry, sem in zip(entries, sem_scores):
            post = self.store.posterior_mean(task_kind, entry.desktop_id)
            run_bonus = 1.0 if self._is_running(entry, running_set) else 0.0
            score = 0.5 * sem + 0.3 * post + 0.2 * run_bonus
            candidates.append(
                AppCandidate(
                    desktop_id=entry.desktop_id,
                    name=entry.name,
                    score=score,
                    semantic=sem,
                    posterior=post,
                    running_bonus=run_bonus,
                )
            )

        candidates.sort(key=lambda c: c.score, reverse=True)
        top = candidates[0]
        margin = (top.score - candidates[1].score) if len(candidates) >= 2 else 1.0
        needs_user = margin < 0.08

        chosen_id = top.desktop_id
        reason = "top score"
        if needs_user and len(candidates) >= 2:
            if reversible:
                sampled = [
                    (self.store.sample_beta(task_kind, c.desktop_id, self.rng), c.desktop_id)
                    for c in candidates[:2]
                ]
                chosen_id = max(sampled, key=lambda pair: pair[0])[1]
                reason = f"top-2 margin {margin:.3f} < 0.08; Thompson-sampled reversible choice"
            else:
                reason = f"top-2 margin {margin:.3f} < 0.08; needs user choice"

        return AppMapResult(
            desktop_id=chosen_id,
            confidence=top.score,
            alternatives=candidates[:3],
            needs_user=needs_user,
            reason=reason,
        )

    def record_outcome(self, task_kind: str, desktop_id: str, success: bool) -> None:
        self.store.record_outcome(task_kind, desktop_id, success)
