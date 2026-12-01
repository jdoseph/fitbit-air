"""Additive SQL migrator: applies ``NNN_*.sql`` files in this package once each."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fitbit_air.timeutil import format_utc_iso, now_utc

MIGRATIONS_DIR = Path(__file__).parent

_SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
)
"""


def migration_files() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def apply_migrations(conn: sqlite3.Connection) -> list[str]:
    """Apply unapplied migrations in filename order; returns newly applied versions."""
    conn.execute(_SCHEMA_MIGRATIONS_DDL)
    conn.commit()
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    newly: list[str] = []
    for path in migration_files():
        version = path.stem
        if version in applied:
            continue
        conn.executescript(path.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            (version, format_utc_iso(now_utc())),
        )
        conn.commit()
        newly.append(version)
    return newly
