"""SQLite online backup tests (Slice 3 AC-6). All files live under ``tmp_path``."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fitbit_air import api, backup, config, db
from fitbit_air.backup import backup_sqlite, prune_backups
from fitbit_air.jobs import JobRunner, build_default_registry

REPO_ROOT = Path(__file__).resolve().parents[1]
NAME_RE = re.compile(r"^fitbit_air-\d{8}-\d{6}(-\d+)?\.db$")


def _frozen(dt: datetime):
    return lambda: dt


@pytest.fixture
def source_db(tmp_path) -> Path:
    path = tmp_path / "src" / "fitbit_air.db"
    with closing(db.get_connection(path)) as conn:
        for day in range(1, 11):
            db.upsert_rhr(conn, f"2026-03-{day:02d}", 50.0 + day)
        db.upsert_user_profile(conn, max_hr_bpm=187)
    return path


def test_backup_copy_is_consistent(tmp_path, source_db) -> None:
    out_dir = tmp_path / "backups"
    # Keep a writer connection open with an uncommitted change during the online backup.
    with closing(sqlite3.connect(source_db)) as writer:
        writer.execute("INSERT INTO daily_rhr (date, rhr_bpm) VALUES ('2026-04-01', 99.0)")
        result = backup_sqlite(source_db, out_dir, clock=_frozen(datetime(2026, 3, 2, 5, 30, tzinfo=UTC)))
        writer.rollback()

    assert result.path.parent == out_dir
    assert REPO_ROOT not in result.path.parents
    with closing(sqlite3.connect(result.path)) as copy:
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert copy.execute("SELECT COUNT(*) FROM daily_rhr").fetchone()[0] == 10
        assert copy.execute("SELECT max_hr_bpm FROM user_profile").fetchone()[0] == 187
        assert copy.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] >= 1
    # No temp files left behind.
    assert [p.name for p in out_dir.iterdir()] == [result.path.name]


def test_backup_filename_uses_chicago_time(tmp_path, source_db) -> None:
    # 2026-03-02T05:30:00Z is 2026-03-01 23:30:00 CST.
    r = backup_sqlite(source_db, tmp_path / "b", clock=_frozen(datetime(2026, 3, 2, 5, 30, tzinfo=UTC)))
    assert r.path.name == "fitbit_air-20260301-233000.db"
    # Summer (CDT, UTC-5): 2026-07-02T04:30:15Z -> 2026-07-01 23:30:15.
    r = backup_sqlite(source_db, tmp_path / "b", clock=_frozen(datetime(2026, 7, 2, 4, 30, 15, tzinfo=UTC)))
    assert r.path.name == "fitbit_air-20260701-233015.db"
    assert NAME_RE.match(r.path.name)


def test_same_second_collision_appends_suffix(tmp_path, source_db) -> None:
    clock = _frozen(datetime(2026, 3, 2, 12, 0, tzinfo=UTC))
    names = [backup_sqlite(source_db, tmp_path / "b", clock=clock).path.name for _ in range(3)]
    assert names == [
        "fitbit_air-20260302-060000.db",
        "fitbit_air-20260302-060000-1.db",
        "fitbit_air-20260302-060000-2.db",
    ]


def test_retention_deletes_oldest(tmp_path, source_db) -> None:
    out = tmp_path / "b"
    created = []
    for day in range(1, 8):
        clock = _frozen(datetime(2026, 3, day, 12, 0, tzinfo=UTC))
        result = backup_sqlite(source_db, out, retention=3, clock=clock)
        created.append(result.path.name)
    remaining = sorted(p.name for p in out.glob("fitbit_air-*.db"))
    assert remaining == created[-3:]
    (out / "unrelated.txt").write_text("keep me")
    assert prune_backups(out, 1) == tuple(out / n for n in created[-3:-1])
    assert (out / "unrelated.txt").exists()


def test_invalid_inputs(tmp_path, source_db) -> None:
    with pytest.raises(ValueError):
        backup_sqlite(source_db, tmp_path / "b", retention=0)
    with pytest.raises(FileNotFoundError):
        backup_sqlite(tmp_path / "missing.db", tmp_path / "b")
    assert not (tmp_path / "missing.db").exists()


def test_default_backup_dir_is_outside_repo(monkeypatch) -> None:
    monkeypatch.delenv("FITBIT_AIR_BACKUP_DIR", raising=False)
    default = config.backup_dir()
    assert default == Path.home() / ".local/share/fitbit-air/backups"
    assert REPO_ROOT not in default.parents
    monkeypatch.delenv("FITBIT_AIR_BACKUP_RETENTION", raising=False)
    assert config.backup_retention() == 14


def test_sqlite_backup_job_end_to_end(tmp_path, source_db, monkeypatch) -> None:
    out = tmp_path / "job-backups"
    monkeypatch.setenv("FITBIT_AIR_BACKUP_DIR", str(out))
    monkeypatch.setenv("FITBIT_AIR_BACKUP_RETENTION", "2")
    monkeypatch.delenv("FITBIT_AIR_STALE_HOURS", raising=False)
    now = datetime(2026, 3, 1, 13, 0, tzinfo=UTC)  # 07:00 CST
    runner = JobRunner(source_db, build_default_registry(), clock=_frozen(now))

    [result] = runner.run_due_jobs("catch_up")
    assert (result.job_name, result.status) == ("sqlite_backup", "ok")
    assert result.detail == "fitbit_air-20260301-070000.db"
    assert (out / result.detail).is_file()
    with closing(db.get_connection(source_db)) as conn:
        row = conn.execute("SELECT detail, trigger FROM job_runs WHERE job_name = 'sqlite_backup'").fetchone()
    assert tuple(row) == (result.detail, "catch_up")

    # /status and /today freshness now reflect the successful job.
    monkeypatch.setenv("FITBIT_AIR_DB", str(source_db))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", "t")
    monkeypatch.setattr(api, "_now_utc", lambda: datetime(2026, 3, 1, 14, 0, tzinfo=UTC))
    client = TestClient(api.app, headers={"Authorization": "Bearer t"})
    status = client.get("/status").json()
    assert status["server_time"] == "2026-03-01T14:00:00Z"
    [job] = status["jobs"]
    assert job["job_name"] == "sqlite_backup"
    assert job["category"] == "maintenance"
    assert job["last_success_at"] == "2026-03-01T13:00:00Z"
    assert job["next_scheduled_at"] == "2026-03-02T09:30:00Z"  # 03:30 CST
    assert job["last_status"] == "ok"
    fresh = client.get("/today?date=2026-03-01").json()["freshness"]
    assert fresh == {
        "last_synced_at": "2026-03-01T13:00:00Z",
        "is_stale": False,
        "stale_reason": None,
        "stale_threshold_hours": 4,
    }


def test_backup_job_is_registered_at_0330() -> None:
    from datetime import time

    assert backup.SQLITE_BACKUP_JOB.schedule.times == (time(3, 30),)
