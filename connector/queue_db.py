"""Durable local SQLite sync queue for koss-connector.

Tables:
    changes  pending/dead change operations, with retry bookkeeping
    known    what the server has already accepted (sha256 per path)

The queue survives restarts and network outages. A successful batch removes
rows from ``changes`` and updates ``known``.
"""
from __future__ import annotations

import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS changes (
    path TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    action TEXT NOT NULL,
    sha256 TEXT,
    size INTEGER,
    mtime REAL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt REAL NOT NULL DEFAULT 0,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_changes_due ON changes(status, next_attempt);

CREATE TABLE IF NOT EXISTS known (
    path TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    sha256 TEXT
);
CREATE INDEX IF NOT EXISTS idx_known_root ON known(root);
"""


class ChangeQueue:
    def __init__(self, db_path: str):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = self._conn()
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    # -- known state -------------------------------------------------------
    def known_sha(self, abs_path: str) -> str | None:
        conn = self._conn()
        try:
            row = conn.execute("SELECT sha256 FROM known WHERE path=?", (abs_path,)).fetchone()
            return row["sha256"] if row else None
        finally:
            conn.close()

    def all_known(self) -> list[dict]:
        conn = self._conn()
        try:
            return [dict(r) for r in conn.execute("SELECT path, root, rel_path, sha256 FROM known")]
        finally:
            conn.close()

    # -- enqueue -----------------------------------------------------------
    def enqueue_upsert(self, root: str, rel_path: str, abs_path: str,
                       sha256: str, size: int, mtime: float) -> None:
        conn = self._conn()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO changes
                   (path, root, rel_path, action, sha256, size, mtime,
                    status, attempts, next_attempt, last_error)
                   VALUES (?,?,?,?,?,?,?,'pending',0,0,NULL)""",
                (abs_path, root, rel_path, "upsert", sha256, size, mtime),
            )
            conn.commit()
        finally:
            conn.close()

    def enqueue_delete(self, root: str, rel_path: str, abs_path: str) -> None:
        conn = self._conn()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO changes
                   (path, root, rel_path, action, sha256, size, mtime,
                    status, attempts, next_attempt, last_error)
                   VALUES (?,?,?,'delete',NULL,NULL,NULL,'pending',0,0,NULL)""",
                (abs_path, root, rel_path),
            )
            conn.commit()
        finally:
            conn.close()

    # -- dispatch ----------------------------------------------------------
    def due(self, now: float | None = None, limit: int = 50) -> list[dict]:
        now = time.time() if now is None else now
        conn = self._conn()
        try:
            rows = conn.execute(
                """SELECT * FROM changes
                   WHERE status='pending' AND next_attempt <= ?
                   ORDER BY next_attempt, path LIMIT ?""",
                (now, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def mark_done(self, row: dict) -> None:
        conn = self._conn()
        try:
            conn.execute("DELETE FROM changes WHERE path=?", (row["path"],))
            if row["action"] == "delete":
                conn.execute("DELETE FROM known WHERE path=?", (row["path"],))
            else:
                conn.execute(
                    """INSERT OR REPLACE INTO known(path, root, rel_path, sha256)
                       VALUES (?,?,?,?)""",
                    (row["path"], row["root"], row["rel_path"], row.get("sha256")),
                )
            conn.commit()
        finally:
            conn.close()

    def mark_failed(self, row: dict, error: str, max_attempts: int = 10) -> None:
        attempts = int(row.get("attempts") or 0) + 1
        status = "dead" if attempts >= max_attempts else "pending"
        delay = min(300.0, 5.0 * (2 ** min(attempts - 1, 6)))
        conn = self._conn()
        try:
            conn.execute(
                """UPDATE changes SET attempts=?, status=?, next_attempt=?, last_error=?
                   WHERE path=?""",
                (attempts, status, time.time() + delay, str(error)[:1000], row["path"]),
            )
            conn.commit()
        finally:
            conn.close()

    # -- reporting ---------------------------------------------------------
    def counts(self) -> dict:
        conn = self._conn()
        try:
            pending = conn.execute("SELECT COUNT(*) FROM changes WHERE status='pending'").fetchone()[0]
            dead = conn.execute("SELECT COUNT(*) FROM changes WHERE status='dead'").fetchone()[0]
            known = conn.execute("SELECT COUNT(*) FROM known").fetchone()[0]
        finally:
            conn.close()
        return {"pending": pending, "dead": dead, "known": known}

    def reset_dead(self) -> int:
        conn = self._conn()
        try:
            cur = conn.execute(
                "UPDATE changes SET status='pending', attempts=0, next_attempt=0 WHERE status='dead'"
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    def dead_rows(self, limit: int = 20) -> list[dict]:
        conn = self._conn()
        try:
            return [dict(r) for r in conn.execute(
                "SELECT path, action, attempts, last_error FROM changes WHERE status='dead' LIMIT ?",
                (limit,),
            )]
        finally:
            conn.close()
