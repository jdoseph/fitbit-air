"""Additive migrator tests (Slice 3 AC-5)."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from fitbit_air import db
from fitbit_air.migrations import apply_migrations, migration_files


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}


def test_migration_file_present() -> None:
    stems = [p.stem for p in migration_files()]
    assert "003_local_server" in stems
    assert "004_google_health" in stems
    assert "005_sleep_vitals" in stems
    assert "006_coach_feed" in stems
    assert "007_journal" in stems
    assert "008_trends_reports" in stems
    assert (
        stems.index("004_google_health")
        < stems.index("005_sleep_vitals")
        < stems.index("006_coach_feed")
        < stems.index("007_journal")
        < stems.index("008_trends_reports")
    )


def test_init_db_creates_slice3_tables(tmp_path) -> None:
    with closing(db.get_connection(tmp_path / "m.db")) as conn:
        names = _tables(conn)
        for name in ("schema_migrations", "job_state", "job_runs", "idx_job_runs_name_started"):
            assert name in names
        # Slice 1 tables are untouched.
        for name in ("user_profile", "daily_sleep", "daily_rhr", "daily_hrv", "workouts"):
            assert name in names
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations")]
        for version in (
            "003_local_server",
            "004_google_health",
            "005_sleep_vitals",
            "006_coach_feed",
            "007_journal",
            "008_trends_reports",
        ):
            assert version in versions
        applied_at = conn.execute(
            "SELECT applied_at FROM schema_migrations WHERE version = '003_local_server'"
        ).fetchone()[0]
        assert applied_at.endswith("Z") and len(applied_at) == 20


COACH_TABLES = (
    "coach_goals",
    "coach_plans",
    "coach_constraints",
    "coach_notes",
    "coach_feed",
    "api_usage_ledger",
)


def test_init_db_creates_coach_tables(tmp_path) -> None:
    with closing(db.get_connection(tmp_path / "m.db")) as conn:
        names = _tables(conn)
        for name in COACH_TABLES:
            assert name in names


SLEEP_VITALS_TABLES = (
    "daily_respiratory_rate",
    "daily_spo2",
    "daily_skin_temp",
    "sleep_stages",
)


def test_init_db_creates_sleep_vitals_tables(tmp_path) -> None:
    with closing(db.get_connection(tmp_path / "m.db")) as conn:
        names = _tables(conn)
        for name in SLEEP_VITALS_TABLES:
            assert name in names


def test_apply_migrations_is_idempotent(tmp_path) -> None:
    path = tmp_path / "m.db"
    with closing(db.get_connection(path)) as conn:
        conn.execute("INSERT INTO job_state (job_name) VALUES ('x')")
        conn.commit()
        assert apply_migrations(conn) == []
        assert apply_migrations(conn) == []
        db.init_db(conn)
    with closing(db.get_connection(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version = '003_local_server'").fetchone()[0] == 1
        rows = conn.execute("SELECT job_name, category FROM job_state").fetchall()
        assert [tuple(r) for r in rows] == [("x", "maintenance")]


def test_migrates_pre_slice3_database(tmp_path) -> None:
    """A Slice 1/2 DB (no migration tables) is upgraded in place, keeping its data."""
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(db.DDL)
        raw.execute("INSERT INTO daily_rhr (date, rhr_bpm) VALUES ('2026-03-01', 52.0)")
        raw.commit()
        assert "job_state" not in _tables(raw)
    with closing(sqlite3.connect(path)) as raw:
        assert apply_migrations(raw) == [
            "003_local_server",
            "004_google_health",
            "005_sleep_vitals",
            "006_coach_feed",
            "007_journal",
            "008_trends_reports",
        ]
        assert {"job_state", "job_runs", "schema_migrations"} <= _tables(raw)
        assert raw.execute("SELECT rhr_bpm FROM daily_rhr").fetchone()[0] == 52.0


def test_job_tables_enforce_checks(tmp_path) -> None:
    import pytest

    with closing(db.get_connection(tmp_path / "m.db")) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO job_state (job_name, category) VALUES ('a', 'bogus')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO job_runs (job_name, trigger, started_at, status) VALUES ('a', 'cron', 'x', 'ok')"
            )
