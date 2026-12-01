"""Slice 4 additive migration: Google Health import columns, tables and indexes.

Safe to run on a fresh DB, on an existing Slice 1 DB with rows, or repeatedly:
``ALTER TABLE`` statements only run when the column is absent and every other
object uses ``IF NOT EXISTS``. Never drops or rewrites existing data.
"""

from __future__ import annotations

import sqlite3

WORKOUT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("external_id", "TEXT NULL"),
    ("trimp", "REAL NULL CHECK (trimp IS NULL OR trimp >= 0)"),
    ("strain", "REAL NULL CHECK (strain IS NULL OR (strain >= 0 AND strain <= 21))"),
)

NEW_TABLES: tuple[str, ...] = (
    "daily_respiratory_rate",
    "daily_spo2",
    "daily_skin_temp",
    "daily_activity",
    "hr_samples",
    "sleep_stages",
    "google_health_sync_state",
)

SLICE_04_DDL = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_workouts_external_id ON workouts (external_id);

CREATE TABLE IF NOT EXISTS daily_respiratory_rate (
    date             TEXT PRIMARY KEY CHECK (length(date) = 10),
    breaths_per_min  REAL NOT NULL CHECK (breaths_per_min > 0)
);

CREATE TABLE IF NOT EXISTS daily_spo2 (
    date             TEXT PRIMARY KEY CHECK (length(date) = 10),
    avg_pct          REAL NOT NULL CHECK (avg_pct > 0 AND avg_pct <= 100),
    lower_bound_pct  REAL NULL     CHECK (lower_bound_pct IS NULL OR (lower_bound_pct > 0 AND lower_bound_pct <= 100)),
    upper_bound_pct  REAL NULL     CHECK (upper_bound_pct IS NULL OR (upper_bound_pct > 0 AND upper_bound_pct <= 100)),
    stddev_pct       REAL NULL     CHECK (stddev_pct IS NULL OR stddev_pct >= 0)
);

CREATE TABLE IF NOT EXISTS daily_skin_temp (
    date                 TEXT PRIMARY KEY CHECK (length(date) = 10),
    nightly_c            REAL NOT NULL,
    baseline_c           REAL NULL,
    delta_c              REAL NULL,
    relative_stddev_30d  REAL NULL CHECK (relative_stddev_30d IS NULL OR relative_stddev_30d >= 0)
);

CREATE TABLE IF NOT EXISTS daily_activity (
    date          TEXT    PRIMARY KEY CHECK (length(date) = 10),
    steps         INTEGER NULL CHECK (steps IS NULL OR steps >= 0),
    azm_total     INTEGER NULL CHECK (azm_total IS NULL OR azm_total >= 0),
    azm_fat_burn  INTEGER NULL CHECK (azm_fat_burn IS NULL OR azm_fat_burn >= 0),
    azm_cardio    INTEGER NULL CHECK (azm_cardio IS NULL OR azm_cardio >= 0),
    azm_peak      INTEGER NULL CHECK (azm_peak IS NULL OR azm_peak >= 0)
);

CREATE TABLE IF NOT EXISTS hr_samples (
    sample_time  TEXT    PRIMARY KEY,
    date         TEXT    NOT NULL CHECK (length(date) = 10),
    bpm          INTEGER NOT NULL CHECK (bpm > 0 AND bpm <= 300)
);

CREATE INDEX IF NOT EXISTS idx_hr_samples_date ON hr_samples (date);

CREATE TABLE IF NOT EXISTS sleep_stages (
    date                TEXT    PRIMARY KEY CHECK (length(date) = 10),
    external_id         TEXT    NULL,
    start_time          TEXT    NULL,
    end_time            TEXT    NULL,
    awake_min           INTEGER NOT NULL DEFAULT 0 CHECK (awake_min >= 0),
    light_min           INTEGER NOT NULL DEFAULT 0 CHECK (light_min >= 0),
    deep_min            INTEGER NOT NULL DEFAULT 0 CHECK (deep_min >= 0),
    rem_min             INTEGER NOT NULL DEFAULT 0 CHECK (rem_min >= 0),
    to_fall_asleep_min  INTEGER NULL CHECK (to_fall_asleep_min IS NULL OR to_fall_asleep_min >= 0),
    after_wake_up_min   INTEGER NULL CHECK (after_wake_up_min IS NULL OR after_wake_up_min >= 0)
);

CREATE TABLE IF NOT EXISTS google_health_sync_state (
    data_type         TEXT PRIMARY KEY,
    last_synced_date  TEXT NULL CHECK (last_synced_date IS NULL OR length(last_synced_date) = 10),
    last_synced_at    TEXT NULL,
    last_status       TEXT NOT NULL DEFAULT 'never',
    last_error        TEXT NULL
);
"""


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def apply_slice_04_migration(conn: sqlite3.Connection) -> None:
    """Idempotently add Slice 4 columns, indexes and tables (does not commit)."""
    existing = _column_names(conn, "workouts")
    for name, decl in WORKOUT_COLUMNS:
        if name not in existing:
            conn.execute(f"ALTER TABLE workouts ADD COLUMN {name} {decl}")
    conn.executescript(SLICE_04_DDL)


def apply(conn: sqlite3.Connection) -> None:
    """Migrator entry point (version ``004_google_health``)."""
    apply_slice_04_migration(conn)
