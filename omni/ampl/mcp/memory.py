from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omni.ampl.mcp.risk import is_financial_or_destructive


def default_appmodels_db() -> Path:
    return Path.home() / ".local" / "share" / "omni" / "appmodels.db"


@dataclass(frozen=True)
class SkillRecord:
    app: str
    goal_key: str
    steps: list[dict[str, Any]]
    preconds: str
    postconds: str
    n: int
    ok: int
    consecutive_failures: int
    promoted: bool


class AppModelMemory:
    """SQLite persistence for learned UI states, transitions, action posteriors, skills, and standing approvals."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else default_appmodels_db()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS states (
                    app TEXT NOT NULL,
                    sig TEXT NOT NULL,
                    window TEXT NOT NULL,
                    node_count INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (app, sig)
                );
                CREATE TABLE IF NOT EXISTS transitions (
                    app TEXT NOT NULL,
                    s_from TEXT NOT NULL,
                    action TEXT NOT NULL,
                    s_to TEXT NOT NULL,
                    n INTEGER NOT NULL DEFAULT 0,
                    ok INTEGER NOT NULL DEFAULT 0,
                    latency_ema REAL NOT NULL DEFAULT 0.0,
                    PRIMARY KEY (app, s_from, action, s_to)
                );
                CREATE TABLE IF NOT EXISTS action_stats (
                    app TEXT NOT NULL,
                    state_sig TEXT NOT NULL,
                    action TEXT NOT NULL,
                    alpha REAL NOT NULL DEFAULT 1.0,
                    beta REAL NOT NULL DEFAULT 1.0,
                    n INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (app, state_sig, action)
                );
                CREATE TABLE IF NOT EXISTS skills (
                    app TEXT NOT NULL,
                    goal_key TEXT NOT NULL,
                    steps_json TEXT NOT NULL,
                    preconds TEXT NOT NULL DEFAULT '',
                    postconds TEXT NOT NULL DEFAULT '',
                    n INTEGER NOT NULL DEFAULT 0,
                    ok INTEGER NOT NULL DEFAULT 0,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    promoted INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (app, goal_key)
                );
                CREATE TABLE IF NOT EXISTS standing_approvals (
                    app TEXT NOT NULL,
                    action_pattern TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (app, action_pattern)
                );
                """
            )

    def record_state(self, app: str, sig: str, window: str, node_count: int) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO states (app, sig, window, node_count, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(app, sig)
                DO UPDATE SET window = excluded.window, node_count = excluded.node_count, updated_at = excluded.updated_at
                """,
                (app, sig, window, int(node_count), time.time()),
            )

    def record_transition(
        self,
        app: str,
        s_from: str,
        action: str,
        s_to: str,
        success: bool,
        latency_s: float = 0.0,
    ) -> None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT n, ok, latency_ema FROM transitions WHERE app = ? AND s_from = ? AND action = ? AND s_to = ?",
                (app, s_from, action, s_to),
            ).fetchone()
            if row is None:
                n, ok, lat_ema = 1, (1 if success else 0), float(latency_s)
            else:
                n = int(row[0]) + 1
                ok = int(row[1]) + (1 if success else 0)
                lat_ema = 0.7 * float(row[2]) + 0.3 * float(latency_s)
            conn.execute(
                """
                INSERT INTO transitions (app, s_from, action, s_to, n, ok, latency_ema)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(app, s_from, action, s_to)
                DO UPDATE SET n = excluded.n, ok = excluded.ok, latency_ema = excluded.latency_ema
                """,
                (app, s_from, action, s_to, n, ok, lat_ema),
            )

            astat = conn.execute(
                "SELECT alpha, beta, n FROM action_stats WHERE app = ? AND state_sig = ? AND action = ?",
                (app, s_from, action),
            ).fetchone()
            if astat is None:
                alpha, beta, an = 1.0, 1.0, 0
            else:
                alpha, beta, an = float(astat[0]), float(astat[1]), int(astat[2])
            if success:
                alpha += 1.0
            else:
                beta += 1.0
            an += 1
            conn.execute(
                """
                INSERT INTO action_stats (app, state_sig, action, alpha, beta, n)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(app, state_sig, action)
                DO UPDATE SET alpha = excluded.alpha, beta = excluded.beta, n = excluded.n
                """,
                (app, s_from, action, alpha, beta, an),
            )

    def action_posterior(self, app: str, state_sig: str, action: str) -> tuple[float, float, int]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT alpha, beta, n FROM action_stats WHERE app = ? AND state_sig = ? AND action = ?",
                (app, state_sig, action),
            ).fetchone()
        if row is None:
            return (1.0, 1.0, 0)
        return (float(row[0]), float(row[1]), int(row[2]))

    def induce_skill(
        self,
        app: str,
        goal_key: str,
        trace: list[dict[str, Any]],
        preconds: str = "",
        postconds: str = "",
        verified: bool = False,
    ) -> SkillRecord | None:
        """Induce or reinforce a skill ONLY on verified success; replace typed literals with {slot}."""
        if not verified or not trace:
            return None

        templated: list[dict[str, Any]] = []
        slot_idx = 0
        for step in trace:
            copy_step = dict(step)
            if copy_step.get("kind") == "type" and "text" in copy_step:
                copy_step["text"] = f"{{slot_{slot_idx}}}" if slot_idx > 0 else "{slot}"
                slot_idx += 1
            templated.append(copy_step)

        with self._conn() as conn:
            row = conn.execute(
                "SELECT n, ok FROM skills WHERE app = ? AND goal_key = ?",
                (app, goal_key),
            ).fetchone()
            n = (int(row[0]) + 1) if row else 1
            ok = (int(row[1]) + 1) if row else 1
            promoted = 1 if ok >= 2 else 0
            conn.execute(
                """
                INSERT INTO skills (app, goal_key, steps_json, preconds, postconds, n, ok, consecutive_failures, promoted)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(app, goal_key)
                DO UPDATE SET steps_json = excluded.steps_json,
                              preconds = excluded.preconds,
                              postconds = excluded.postconds,
                              n = excluded.n,
                              ok = excluded.ok,
                              consecutive_failures = 0,
                              promoted = excluded.promoted
                """,
                (app, goal_key, json.dumps(templated), preconds, postconds, n, ok, promoted),
            )
        return SkillRecord(
            app=app,
            goal_key=goal_key,
            steps=templated,
            preconds=preconds,
            postconds=postconds,
            n=n,
            ok=ok,
            consecutive_failures=0,
            promoted=bool(promoted),
        )

    def record_skill_outcome(self, app: str, goal_key: str, success: bool) -> bool:
        """Update skill outcome; delete skill after 2 consecutive failures. Returns False if deleted."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT n, ok, consecutive_failures FROM skills WHERE app = ? AND goal_key = ?",
                (app, goal_key),
            ).fetchone()
            if row is None:
                return False
            n = int(row[0]) + 1
            ok = int(row[1]) + (1 if success else 0)
            cf = 0 if success else (int(row[2]) + 1)
            if cf >= 2:
                conn.execute("DELETE FROM skills WHERE app = ? AND goal_key = ?", (app, goal_key))
                return False
            promoted = 1 if ok >= 2 else 0
            conn.execute(
                "UPDATE skills SET n = ?, ok = ?, consecutive_failures = ?, promoted = ? WHERE app = ? AND goal_key = ?",
                (n, ok, cf, promoted, app, goal_key),
            )
            return True

    def get_skill(self, app: str, goal_key: str, promoted_only: bool = True) -> SkillRecord | None:
        with self._conn() as conn:
            sql = "SELECT steps_json, preconds, postconds, n, ok, consecutive_failures, promoted FROM skills WHERE app = ? AND goal_key = ?"
            if promoted_only:
                sql += " AND promoted = 1"
            row = conn.execute(sql, (app, goal_key)).fetchone()
        if row is None:
            return None
        return SkillRecord(
            app=app,
            goal_key=goal_key,
            steps=json.loads(row[0]),
            preconds=row[1],
            postconds=row[2],
            n=int(row[3]),
            ok=int(row[4]),
            consecutive_failures=int(row[5]),
            promoted=bool(row[6]),
        )

    def add_standing_approval(self, app: str, action_pattern: str, days: int = 30) -> bool:
        """Create a 30-day standing approval; never allowed for financial/destructive actions."""
        if is_financial_or_destructive(action_pattern):
            return False
        expires_at = time.time() + max(1, int(days)) * 86400.0
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO standing_approvals (app, action_pattern, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(app, action_pattern)
                DO UPDATE SET expires_at = excluded.expires_at
                """,
                (app, action_pattern, expires_at),
            )
        return True

    def has_standing_approval(self, app: str, action_name: str, now: float | None = None) -> bool:
        ts = time.time() if now is None else float(now)
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT action_pattern, expires_at FROM standing_approvals WHERE app = ?",
                (app,),
            ).fetchall()
        for pattern, exp in rows:
            if float(exp) > ts and (pattern == action_name or pattern.lower() in action_name.lower()):
                return True
        return False

    def list_apps(self) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT app FROM states
                UNION
                SELECT DISTINCT app FROM transitions
                UNION
                SELECT DISTINCT app FROM skills
                """
            ).fetchall()
        return sorted(r[0] for r in rows if r[0])

    def row_count(self, app: str) -> int:
        with self._conn() as conn:
            total = 0
            for tbl in ("states", "transitions", "skills"):
                c = conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE app = ?", (app,)).fetchone()
                total += int(c[0]) if c else 0
        return total

    def summary(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        with self._conn() as conn:
            for app in self.list_apps():
                st = conn.execute("SELECT COUNT(*) FROM states WHERE app = ?", (app,)).fetchone()[0]
                tr = conn.execute("SELECT COUNT(*) FROM transitions WHERE app = ?", (app,)).fetchone()[0]
                sk = conn.execute("SELECT COUNT(*) FROM skills WHERE app = ?", (app,)).fetchone()[0]
                pr = conn.execute("SELECT COUNT(*) FROM skills WHERE app = ? AND promoted = 1", (app,)).fetchone()[0]
                out.append(
                    {
                        "app": app,
                        "states": int(st),
                        "transitions": int(tr),
                        "skills": int(sk),
                        "promoted_skills": int(pr),
                        "rows": int(st + tr + sk),
                    }
                )
        return out
