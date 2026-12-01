"""Schema & repository tests (AC-2)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pytest

from fitbit_air import db
from fitbit_air.models import UserProfile

D = date(2026, 3, 1)


@pytest.fixture
def conn(tmp_path):
    with closing(db.get_connection(tmp_path / "nested" / "dir" / "test.db")) as c:
        yield c


def _objects(c: sqlite3.Connection) -> set[tuple[str, str]]:
    rows = c.execute(
        "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {(r[0], r[1]) for r in rows}


def test_get_connection_creates_parent_dirs(tmp_path) -> None:
    path = tmp_path / "a" / "b" / "fitbit.db"
    with closing(db.get_connection(path)) as c:
        assert path.exists()
        assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_init_db_creates_schema(conn) -> None:
    objs = _objects(conn)
    for table in ("user_profile", "daily_sleep", "daily_rhr", "daily_hrv", "workouts"):
        assert ("table", table) in objs
    assert ("index", "idx_workouts_date") in objs


def test_default_user_profile(conn) -> None:
    assert db.get_user_profile(conn) == UserProfile(
        id=1, name="Joseph Do", max_hr_bpm=190, default_rhr_bpm=55.0, default_sleep_need_min=480
    )


def test_init_db_is_idempotent(conn) -> None:
    db.upsert_rhr(conn, D, 52.0)
    before = _objects(conn)
    db.init_db(conn)
    db.init_db(conn)
    assert _objects(conn) == before
    assert conn.execute("SELECT COUNT(*) FROM user_profile").fetchone()[0] == 1
    assert db.get_rhr(conn, D) == 52.0


def test_user_profile_single_row_and_upsert(conn) -> None:
    db.upsert_user_profile(conn, name="Joseph Do", max_hr_bpm=185, default_rhr_bpm=50.0, default_sleep_need_min=450)
    assert db.get_user_profile(conn) == UserProfile(1, "Joseph Do", 185, 50.0, 450)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO user_profile (id) VALUES (2)")
    with pytest.raises(sqlite3.IntegrityError):
        db.upsert_user_profile(conn, max_hr_bpm=50, default_rhr_bpm=60.0)


def test_check_constraints(conn) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        db.upsert_rhr(conn, D, 0.0)
    with pytest.raises(sqlite3.IntegrityError):
        db.upsert_hrv(conn, D, -1.0)
    with pytest.raises(sqlite3.IntegrityError):
        db.upsert_sleep(conn, D, 400, 300, 0)
    with pytest.raises(sqlite3.IntegrityError):
        db.upsert_rhr(conn, "2026-3-1", 50.0)
    with pytest.raises(sqlite3.IntegrityError):
        db.insert_workout(conn, D, "2026-03-01T07:00:00", -1.0, 140.0, 160.0)


def test_sleep_upsert_roundtrip(conn) -> None:
    assert db.get_sleep(conn, D) is None
    db.upsert_sleep(conn, D, 460, 420, 480)
    db.upsert_sleep(conn, D, 470, 430, None)
    rec = db.get_sleep(conn, D)
    assert rec is not None
    assert (rec.date, rec.time_in_bed_min, rec.time_asleep_min, rec.sleep_need_min) == (
        "2026-03-01", 470, 430, None,
    )
    assert conn.execute("SELECT COUNT(*) FROM daily_sleep").fetchone()[0] == 1


def test_rhr_hrv_upsert_roundtrip(conn) -> None:
    assert db.get_rhr(conn, D) is None and db.get_hrv(conn, D) is None
    db.upsert_rhr(conn, D, 52.0)
    db.upsert_rhr(conn, "2026-03-01", 53.5)
    db.upsert_hrv(conn, D, 69.0)
    assert db.get_rhr(conn, D) == 53.5
    assert db.get_hrv(conn, D) == 69.0


def test_workouts_insert_and_read(conn) -> None:
    second = db.insert_workout(conn, D, "2026-03-01T18:00:00", 30, 109, 130, "walking")
    first = db.insert_workout(conn, D, "2026-03-01T07:00:00", 45, 163, 180, "running")
    db.insert_workout(conn, D + timedelta(days=1), "2026-03-02T07:00:00", 20, 120, 140, None)
    ws = db.get_workouts(conn, D)
    assert [w.id for w in ws] == [first, second]
    assert (ws[0].duration_min, ws[0].avg_hr_bpm, ws[0].max_hr_bpm, ws[0].sport) == (45.0, 163.0, 180.0, "running")
    assert db.get_workouts(conn, date(2026, 2, 1)) == []


def test_recovery_baseline_window_excludes_target_and_bounds_30_days(conn) -> None:
    # Values encode the day offset relative to D so we can tell which rows came back.
    for offset in range(-35, 2):
        day = D + timedelta(days=offset)
        db.upsert_rhr(conn, day, 100.0 + offset)
        db.upsert_hrv(conn, day, 200.0 + offset)
    start, end = db.recovery_baseline_bounds(D)
    assert (start, end) == (D - timedelta(days=30), D - timedelta(days=1))
    rhr = db.get_rhr_window(conn, start, end)
    hrv = db.get_hrv_window(conn, start, end)
    assert rhr == [100.0 + o for o in range(-30, 0)]
    assert hrv == [200.0 + o for o in range(-30, 0)]
    assert 100.0 not in rhr and 200.0 not in hrv  # target date D excluded


def test_workouts_window_inclusive(conn) -> None:
    for offset in range(-3, 2):
        day = D + timedelta(days=offset)
        db.insert_workout(conn, day, f"{day.isoformat()}T07:00:00", 30, 140, 160, "running")
    ws = db.get_workouts_window(conn, D - timedelta(days=2), D)
    assert [w.date for w in ws] == ["2026-02-27", "2026-02-28", "2026-03-01"]


def test_earliest_data_date(conn) -> None:
    assert db.get_earliest_data_date(conn) is None
    db.upsert_rhr(conn, "2026-02-10", 55.0)
    assert db.get_earliest_data_date(conn) == date(2026, 2, 10)
    db.upsert_hrv(conn, "2026-02-12", 60.0)
    db.upsert_sleep(conn, "2026-02-08", 460, 420, None)
    assert db.get_earliest_data_date(conn) == date(2026, 2, 8)
    db.insert_workout(conn, "2026-01-30", "2026-01-30T07:00:00", 30, 140, 160)
    assert db.get_earliest_data_date(conn) == date(2026, 1, 30)
