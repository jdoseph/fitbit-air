"""005_sleep_vitals migration + sleep_vitals_db repository (AC-1, AC-2)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest

from fitbit_air import db
from fitbit_air import sleep_vitals_db as svdb
from fitbit_air.migrations import MIGRATIONS_DIR, apply_migrations, migration_files
from fitbit_air.sleep_vitals_models import SkinTempRecord, SleepStagesRecord, Spo2Record

D = date(2026, 3, 1)
PR4_SQL = Path("/workspace/foreman/prompts/pr4-compatible-tables.sql")

EXPECTED_COLUMNS = {
    "daily_respiratory_rate": ["date", "breaths_per_min"],
    "daily_spo2": ["date", "avg_pct", "lower_bound_pct", "upper_bound_pct", "stddev_pct"],
    "daily_skin_temp": ["date", "nightly_c", "baseline_c", "delta_c", "relative_stddev_30d"],
    "sleep_stages": [
        "date",
        "external_id",
        "start_time",
        "end_time",
        "awake_min",
        "light_min",
        "deep_min",
        "rem_min",
        "to_fall_asleep_min",
        "after_wake_up_min",
    ],
}


@pytest.fixture
def conn(tmp_path):
    with closing(db.get_connection(tmp_path / "sv.db")) as c:
        yield c


def _create_statements(sql: str) -> list[str]:
    marker = "CREATE TABLE IF NOT EXISTS"
    sql = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    return [marker + chunk.split(";")[0] + ";" for chunk in sql.split(marker)[1:]]


def test_migration_file_present_and_matches_pr4_ddl() -> None:
    assert "005_sleep_vitals" in [p.stem for p in migration_files()]
    ours = (MIGRATIONS_DIR / "005_sleep_vitals.sql").read_text(encoding="utf-8")
    statements = _create_statements(ours)
    assert len(statements) == 4
    assert ours.count("CREATE ") == 4  # only the four CREATE TABLE IF NOT EXISTS statements
    lowered = ours.lower()
    for forbidden in ("daily_activity", "hr_samples", "google_health_sync_state", "alter table"):
        assert forbidden not in lowered
    if PR4_SQL.exists():  # reference file only exists on the foreman workstation
        assert statements == _create_statements(PR4_SQL.read_text(encoding="utf-8"))


def test_tables_and_columns(conn) -> None:
    for table, cols in EXPECTED_COLUMNS.items():
        info = conn.execute(f"PRAGMA table_info({table})").fetchall()
        assert [r[1] for r in info] == cols
    stage_types = {r[1]: (r[2], r[3], r[4]) for r in conn.execute("PRAGMA table_info(sleep_stages)")}
    assert stage_types["awake_min"] == ("INTEGER", 1, "0")
    assert stage_types["external_id"] == ("TEXT", 0, None)


def test_005_alone_adds_only_its_tables(tmp_path) -> None:
    """005 by itself creates only its four tables and leaves ``workouts`` untouched.

    (After the full migrator runs, 004_google_health legitimately adds PR #4's other tables.)
    """
    with closing(sqlite3.connect(tmp_path / "only005.db")) as raw:
        raw.executescript(db.DDL)
        tables_sql = "SELECT name FROM sqlite_master WHERE type = 'table'"
        before = {r[0] for r in raw.execute(tables_sql)}
        raw.executescript((MIGRATIONS_DIR / "005_sleep_vitals.sql").read_text(encoding="utf-8"))
        names = {r[0] for r in raw.execute(tables_sql)}
        assert names - before <= set(EXPECTED_COLUMNS)
        for table, cols in EXPECTED_COLUMNS.items():
            assert [r[1] for r in raw.execute(f"PRAGMA table_info({table})")] == cols
        for absent in ("daily_activity", "hr_samples", "google_health_sync_state"):
            assert absent not in names
        workout_cols = [r[1] for r in raw.execute("PRAGMA table_info(workouts)")]
        assert workout_cols == ["id", "date", "start_time", "duration_min", "avg_hr_bpm", "max_hr_bpm", "sport"]


def test_migration_idempotent(tmp_path) -> None:
    path = tmp_path / "idem.db"
    with closing(db.get_connection(path)) as c:
        svdb.upsert_respiratory_rate(c, D, 15.0)
        assert apply_migrations(c) == []
        db.init_db(c)
    with closing(db.get_connection(path)) as c:
        n = c.execute("SELECT COUNT(*) FROM schema_migrations WHERE version = '005_sleep_vitals'")
        assert n.fetchone()[0] == 1
        assert svdb.get_respiratory_rate(c, D).breaths_per_min == 15.0


def test_migration_applies_to_existing_tables(tmp_path) -> None:
    """``IF NOT EXISTS``: a DB where PR #4 already created the tables still migrates."""
    path = tmp_path / "pr4.db"
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(db.DDL)
        raw.executescript((MIGRATIONS_DIR / "005_sleep_vitals.sql").read_text(encoding="utf-8"))
        raw.execute("INSERT INTO daily_spo2 (date, avg_pct) VALUES ('2026-03-01', 97.0)")
        raw.commit()
        assert "005_sleep_vitals" in apply_migrations(raw)
        assert raw.execute("SELECT avg_pct FROM daily_spo2").fetchone()[0] == 97.0


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO daily_respiratory_rate (date, breaths_per_min) VALUES ('2026-03-01', 0)",
        "INSERT INTO daily_respiratory_rate (date, breaths_per_min) VALUES ('2026-03-01', -1)",
        "INSERT INTO daily_spo2 (date, avg_pct) VALUES ('2026-03-01', 100.5)",
        "INSERT INTO daily_spo2 (date, avg_pct, stddev_pct) VALUES ('2026-03-01', 97, -0.1)",
        "INSERT INTO sleep_stages (date, awake_min) VALUES ('2026-03-01', -1)",
        "INSERT INTO daily_skin_temp (date, nightly_c, relative_stddev_30d) VALUES ('2026-03-01', 33.8, -0.1)",
        "INSERT INTO daily_skin_temp (date, nightly_c) VALUES ('2026-3-1', 33.8)",
    ],
)
def test_check_constraints(conn, sql) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql)


def test_bounds() -> None:
    assert svdb.vitals_baseline_bounds(D) == (date(2026, 1, 30), date(2026, 2, 28))
    assert svdb.sleep_window_bounds(D) == (date(2026, 2, 23), D)
    assert svdb.SLEEP_VITALS_TABLES == (
        "sleep_stages",
        "daily_respiratory_rate",
        "daily_spo2",
        "daily_skin_temp",
    )


def test_upserts_and_point_reads(conn) -> None:
    assert svdb.get_sleep_stages(conn, D) is None
    assert svdb.get_respiratory_rate(conn, D) is None
    assert svdb.get_spo2(conn, D) is None
    assert svdb.get_skin_temp(conn, D) is None

    svdb.upsert_sleep_stages(conn, D, awake_min=1, light_min=2, deep_min=3, rem_min=4)
    svdb.upsert_sleep_stages(
        conn,
        D.isoformat(),
        awake_min=40,
        light_min=220,
        deep_min=90,
        rem_min=110,
        external_id="x",
        start_time="2026-03-01T05:00:00Z",
        end_time="2026-03-01T12:40:00Z",
        to_fall_asleep_min=12,
        after_wake_up_min=8,
    )
    assert svdb.get_sleep_stages(conn, D) == SleepStagesRecord(
        "2026-03-01", "x", "2026-03-01T05:00:00Z", "2026-03-01T12:40:00Z", 40, 220, 90, 110, 12, 8
    )
    svdb.upsert_respiratory_rate(conn, D, 14.0)
    svdb.upsert_respiratory_rate(conn, D, 15.2)
    assert svdb.get_respiratory_rate(conn, D).breaths_per_min == 15.2
    svdb.upsert_spo2(conn, D, 97.0, lower_bound_pct=95.5, upper_bound_pct=98.5, stddev_pct=0.6)
    assert svdb.get_spo2(conn, D) == Spo2Record("2026-03-01", 97.0, 95.5, 98.5, 0.6)
    svdb.upsert_skin_temp(conn, D, 34.0, baseline_c=33.8, delta_c=0.2, relative_stddev_30d=0.2)
    assert svdb.get_skin_temp(conn, D) == SkinTempRecord("2026-03-01", 34.0, 33.8, 0.2, 0.2)


def test_upserts_respect_commit_flag(tmp_path) -> None:
    path = tmp_path / "c.db"
    with closing(db.get_connection(path)) as c:
        svdb.upsert_respiratory_rate(c, D, 15.0, commit=False)
        svdb.upsert_spo2(c, D, 97.0, commit=False)
        svdb.upsert_skin_temp(c, D, 33.8, commit=False)
        svdb.upsert_sleep_stages(c, D, awake_min=1, light_min=1, deep_min=1, rem_min=1, commit=False)
        c.rollback()
        for table in svdb.SLEEP_VITALS_TABLES:
            assert c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_clear_tables(conn) -> None:
    svdb.upsert_respiratory_rate(conn, D, 15.0)
    svdb.upsert_spo2(conn, D, 97.0)
    svdb.upsert_skin_temp(conn, D, 33.8)
    svdb.upsert_sleep_stages(conn, D, awake_min=1, light_min=1, deep_min=1, rem_min=1)
    db.upsert_sleep(conn, D, 460, 420)
    svdb.clear_sleep_vitals_tables(conn)
    for table in svdb.SLEEP_VITALS_TABLES:
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert db.get_sleep(conn, D) is not None  # Slice 1 data untouched


def test_baseline_window_excludes_target(conn) -> None:
    for k in range(0, 32):  # D, D-1, ..., D-31
        day = D - timedelta(days=k)
        svdb.upsert_respiratory_rate(conn, day, 10.0 + k)
        svdb.upsert_spo2(conn, day, 60.0 + k)
        svdb.upsert_skin_temp(conn, day, 33.0, delta_c=k / 100.0)
    start, end = svdb.vitals_baseline_bounds(D)
    rr = svdb.get_respiratory_rate_window(conn, start, end)
    assert len(rr) == 30
    assert rr[0] == 40.0 and rr[-1] == 11.0  # oldest (D-30) -> newest (D-1); excludes D and D-31
    spo2 = svdb.get_spo2_window(conn, start, end)
    assert spo2 == [60.0 + k for k in range(30, 0, -1)]
    deltas = svdb.get_skin_temp_delta_window(conn, start, end)
    assert deltas == [k / 100.0 for k in range(30, 0, -1)]


def test_sleep_windows_include_target(conn) -> None:
    for k in range(0, 8):
        day = D - timedelta(days=k)
        db.upsert_sleep(conn, day, 460, 400 + k, None if k % 2 else 480)
        svdb.upsert_sleep_stages(conn, day, awake_min=k, light_min=1, deep_min=1, rem_min=1)
    start, end = svdb.sleep_window_bounds(D)
    sleep = svdb.get_sleep_window(conn, start, end)
    assert [r.date for r in sleep] == [(D - timedelta(days=k)).isoformat() for k in range(6, -1, -1)]
    assert sleep[-1].time_asleep_min == 400 and sleep[-1].sleep_need_min == 480
    assert sleep[0].sleep_need_min == 480 and sleep[1].sleep_need_min is None
    stages = svdb.get_sleep_stages_window(conn, start, end)
    assert [s.awake_min for s in stages] == [6, 5, 4, 3, 2, 1, 0]


def test_skin_temp_effective_delta(conn) -> None:
    days = [D - timedelta(days=k) for k in (3, 2, 1)]
    svdb.upsert_skin_temp(conn, days[0], 34.1, baseline_c=33.8)  # derived 0.3
    svdb.upsert_skin_temp(conn, days[1], 35.0)  # absolute only -> omitted
    svdb.upsert_skin_temp(conn, days[2], 33.5, baseline_c=33.8, delta_c=-0.25)  # explicit delta wins
    window = svdb.get_skin_temp_delta_window(conn, days[0], days[2])
    assert window == [pytest.approx(0.3), -0.25]

    assert svdb.effective_skin_temp_delta(None) is None
    assert svdb.effective_skin_temp_delta(SkinTempRecord("d", 35.0, None, None, None)) is None
    assert svdb.effective_skin_temp_delta(SkinTempRecord("d", 34.1, 33.8, None, None)) == pytest.approx(0.3)
    assert svdb.effective_skin_temp_delta(SkinTempRecord("d", 34.1, 33.8, 0.1, None)) == 0.1
    assert svdb.effective_skin_temp_delta(SkinTempRecord("d", 34.1, None, 0.0, None)) == 0.0
