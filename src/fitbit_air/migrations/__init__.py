"""Tiny idempotent SQL migration runner.

Each ``*.sql`` file in this package directory is applied once, in lexicographic
filename order, and recorded in ``schema_migrations``.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parent


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def apply_migrations(conn: sqlite3.Connection) -> list[str]:
    """Apply any not-yet-applied ``*.sql`` migrations; return the newly applied filenames."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(name TEXT PRIMARY KEY, applied_at TEXT NOT NULL);"
    )
    applied = {row[0] for row in conn.execute("SELECT name FROM schema_migrations")}
    newly_applied: list[str] = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql"), key=lambda p: p.name):
        if path.name in applied:
            continue
        conn.executescript(path.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name, applied_at) VALUES (?, ?)",
            (path.name, _utc_now_iso()),
        )
        newly_applied.append(path.name)
    return newly_applied
