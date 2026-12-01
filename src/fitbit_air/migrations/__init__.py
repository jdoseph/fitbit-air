"""Additive migrator: applies ``NNN_*.sql`` and ``NNN_*.py`` files in this package once each."""

from __future__ import annotations

import importlib.util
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
    """Return numbered migration files in filename order (``003_*.sql``, ``004_*.py``, ...)."""
    files = [
        path
        for path in MIGRATIONS_DIR.iterdir()
        if path.suffix in {".sql", ".py"}
        and path.stem[:1].isdigit()
    ]
    return sorted(files, key=lambda path: path.name)


def _apply_file(conn: sqlite3.Connection, path: Path) -> None:
    if path.suffix == ".sql":
        conn.executescript(path.read_text(encoding="utf-8"))
        return
    # Numbered Python files may start with a digit (invalid identifiers), so load by path.
    spec = importlib.util.spec_from_file_location(
        f"fitbit_air_migrations_{path.stem}", path
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load migration {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.apply(conn)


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
        _apply_file(conn, path)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            (version, format_utc_iso(now_utc())),
        )
        conn.commit()
        newly.append(version)
    return newly
