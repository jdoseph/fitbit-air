"""Manual Google Health syncs update "Last synced" (job_state / job_runs, /today, /status)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from test_google_health_sync import END, START, _build_fixture_transport, _write_valid_tokens

from fitbit_air import api, db, jobs
from fitbit_air import google_health_sync as ghsync
from fitbit_air.google_auth import GoogleAuthError
from fitbit_air.google_health_client import GoogleHealthApiError
from fitbit_air.timeutil import format_utc_iso

T = datetime(2026, 3, 9, 15, 0, 0, tzinfo=UTC)  # pinned "now" of the manual sync
BACKUP_AT = T - timedelta(hours=6)
NEXT_BACKUP = T + timedelta(hours=14)  # sqlite_backup's next 03:30 slot, still in the future
FORBIDDEN = httpx.Response(403, json={"error": {"code": 403, "status": "PERMISSION_DENIED"}})


@pytest.fixture(autouse=True)
def _oauth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-client-secret")


@pytest.fixture
def token_path(tmp_path: Path) -> Path:
    return _write_valid_tokens(tmp_path / "tokens" / "google_tokens.json")


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "fitbit_air.db"
    db.get_connection(path).close()
    return path


def _api(path: Path, monkeypatch: pytest.MonkeyPatch, now: datetime) -> TestClient:
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", "test-token-freshness")
    monkeypatch.setattr(api, "_now_utc", lambda: now)
    return TestClient(api.app, headers={"Authorization": "Bearer test-token-freshness"})


def _sync(path: Path, token_path: Path, *, clock_at: datetime = T, overrides: dict[str, Any] | None = None,
          **kwargs: Any) -> ghsync.GoogleHealthSyncResult:
    transport, _ = _build_fixture_transport(overrides=overrides)
    kwargs.setdefault("start_date", START)
    kwargs.setdefault("end_date", END)
    with httpx.Client(transport=transport) as http:
        return ghsync.run_google_health_sync(
            path, token_path=token_path, http_client=http, sleep_fn=lambda _: None, clock=lambda: clock_at, **kwargs
        )


def _job_rows(path: Path) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    with closing(sqlite3.connect(path)) as conn:
        return (
            [tuple(r) for r in conn.execute("SELECT * FROM job_state ORDER BY job_name")],
            [tuple(r) for r in conn.execute("SELECT * FROM job_runs ORDER BY id")],
        )


def _sync_state(path: Path) -> jobs.JobState | None:
    with closing(db.get_connection(path)) as conn:
        return jobs.get_job_state(conn, ghsync.SYNC_JOB_NAME)


def _sync_runs(path: Path) -> list[sqlite3.Row]:
    with closing(db.get_connection(path)) as conn:
        return conn.execute(
            "SELECT trigger, status, detail, error FROM job_runs WHERE job_name = ? ORDER BY id",
            (ghsync.SYNC_JOB_NAME,),
        ).fetchall()


def _old_backup_row(path: Path) -> None:
    with closing(db.get_connection(path)) as conn:
        jobs.record_job_run(
            conn, job_name="sqlite_backup", category="maintenance", trigger="scheduled",
            started_at=BACKUP_AT, finished_at=BACKUP_AT, status="ok", next_scheduled_at=NEXT_BACKUP,
        )


# --- record_job_run ------------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["ok", "error"])
def test_record_job_run_keeps_next_scheduled_at_when_none(db_path: Path, status: str) -> None:
    with closing(db.get_connection(db_path)) as conn:
        kw = {"category": "sync", "trigger": "manual", "status": status, "error": None if status == "ok" else "boom"}
        jobs.record_job_run(conn, job_name="fresh", started_at=T, finished_at=T, **kw)
        assert jobs.get_job_state(conn, "fresh").next_scheduled_at is None

        jobs.record_job_run(conn, job_name="sched", started_at=T, finished_at=T, next_scheduled_at=NEXT_BACKUP, **kw)
        jobs.record_job_run(conn, job_name="sched", started_at=T, finished_at=T, **kw)
        state = jobs.get_job_state(conn, "sched")
        assert state.next_scheduled_at == format_utc_iso(NEXT_BACKUP)
        assert state.last_status == status


def test_record_job_run_error_keeps_last_success_and_ok_keeps_last_error(db_path: Path) -> None:
    later = T + timedelta(hours=1)
    with closing(db.get_connection(db_path)) as conn:
        base = {"job_name": "j", "category": "sync", "trigger": "manual"}
        jobs.record_job_run(conn, **base, started_at=T, finished_at=T, status="ok")
        jobs.record_job_run(conn, **base, started_at=later, finished_at=later, status="error", error="boom")
        s = jobs.get_job_state(conn, "j")
        assert (s.last_success_at, s.last_error_at, s.last_error, s.last_status) == (
            format_utc_iso(T), format_utc_iso(later), "boom", "error"
        )
        jobs.record_job_run(conn, **base, started_at=later, finished_at=later, status="ok")
        s = jobs.get_job_state(conn, "j")
        assert (s.last_success_at, s.last_error, s.last_status) == (format_utc_iso(later), "boom", "ok")


# --- Manual sync end to end ----------------------------------------------------------------------


def test_manual_sync_updates_last_synced_in_job_tables_today_and_status(
    db_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_backup_row(db_path)
    client = _api(db_path, monkeypatch, T)
    before = client.get("/today", params={"date": "2026-03-08"}).json()["freshness"]
    assert before["last_synced_at"] == format_utc_iso(BACKUP_AT) and before["is_stale"] is True

    assert _sync(db_path, token_path).status == "ok"

    state = _sync_state(db_path)
    assert state is not None
    assert (state.category, state.last_status, state.last_success_at, state.next_scheduled_at) == (
        "sync", "ok", format_utc_iso(T), None
    )
    (run,) = _sync_runs(db_path)
    assert (run["trigger"], run["status"]) == ("manual", "ok")
    assert run["detail"] == "2026-03-01..2026-03-08: status=ok, workouts=3"

    expected = {"last_synced_at": "2026-03-09T15:00:00Z", "is_stale": False, "stale_reason": None}
    today = client.get("/today", params={"date": "2026-03-08"}).json()["freshness"]
    assert {k: today[k] for k in expected} == expected
    status = client.get("/status").json()
    assert {k: status["freshness"][k] for k in expected} == expected
    assert {j["job_name"] for j in status["jobs"]} == {"google_health_sync", "sqlite_backup"}

    # >4h later with no new sync, it goes stale on the sync time, not a newer maintenance backup.
    _later = T + timedelta(hours=5)
    with closing(db.get_connection(db_path)) as conn:
        jobs.record_job_run(
            conn, job_name="sqlite_backup", category="maintenance", trigger="scheduled",
            started_at=_later, finished_at=_later, status="ok", next_scheduled_at=_later + timedelta(days=1),
        )
    stale = _api(db_path, monkeypatch, _later).get("/today", params={"date": "2026-03-08"}).json()["freshness"]
    assert stale["last_synced_at"] == "2026-03-09T15:00:00Z"
    assert stale["is_stale"] is True and stale["stale_reason"] == jobs.stale_too_old_reason(4)


def test_partial_403_sync_counts_as_ok(db_path: Path, token_path: Path) -> None:
    result = _sync(db_path, token_path, overrides={"daily-oxygen-saturation": FORBIDDEN})
    assert result.status == "partial"
    state = _sync_state(db_path)
    assert (state.last_status, state.last_success_at) == ("ok", format_utc_iso(T))
    (run,) = _sync_runs(db_path)
    assert run["status"] == "ok" and "partial (1 forbidden)" in run["detail"]


@pytest.mark.parametrize("failure", ["http_500", "all_403"])
def test_failed_sync_records_error_and_keeps_last_synced(
    db_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    _sync(db_path, token_path)
    with closing(db.get_connection(db_path)) as conn:  # pretend a scheduler already set a slot
        conn.execute("UPDATE job_state SET next_scheduled_at = ? WHERE job_name = ?",
                     (format_utc_iso(NEXT_BACKUP), ghsync.SYNC_JOB_NAME))
        conn.commit()

    later = T + timedelta(hours=1)
    if failure == "http_500":
        overrides = {"daily-resting-heart-rate": httpx.Response(500, json={"error": {"message": "boom"}})}
        expected_exc: type[Exception] = GoogleHealthApiError
    else:
        overrides = dict.fromkeys(ghsync.ALL_DATA_TYPES, FORBIDDEN)
        expected_exc = GoogleAuthError
    with pytest.raises(expected_exc):
        _sync(db_path, token_path, clock_at=later, overrides=overrides)

    state = _sync_state(db_path)
    assert state.last_status == "error"
    assert state.last_success_at == format_utc_iso(T)
    assert state.last_error_at == format_utc_iso(later)
    assert state.last_error.startswith(expected_exc.__name__)
    assert state.next_scheduled_at == format_utc_iso(NEXT_BACKUP)
    runs = _sync_runs(db_path)
    assert [(r["trigger"], r["status"]) for r in runs] == [("manual", "ok"), ("manual", "error")]
    fresh = _api(db_path, monkeypatch, later).get("/today", params={"date": "2026-03-08"}).json()["freshness"]
    assert fresh["last_synced_at"] == format_utc_iso(T)


def test_cli_exit_codes_unchanged_when_recording_failures(
    db_path: Path, token_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = ["--db", str(db_path), "--from", "2026-03-08", "--to", "2026-03-08"]
    transport, _ = _build_fixture_transport(
        overrides={"daily-resting-heart-rate": httpx.Response(500, json={"error": {"message": "boom"}})}
    )
    with httpx.Client(transport=transport) as http:
        assert ghsync.main([*base, "--token-path", str(token_path)], http_client=http, sleep_fn=lambda _: None) == 1
    assert ghsync.main([*base, "--token-path", str(tmp_path / "missing.json")]) == 3
    capsys.readouterr()
    assert [r["status"] for r in _sync_runs(db_path)] == ["error", "error"]


def test_dry_run_never_touches_job_tables_or_creates_db(
    db_path: Path, token_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_backup_row(db_path)
    before = _job_rows(db_path)
    _sync(db_path, token_path, dry_run=True)
    assert _job_rows(db_path) == before
    assert _api(db_path, monkeypatch, T).get("/today").json()["freshness"]["last_synced_at"] == format_utc_iso(BACKUP_AT)

    missing = tmp_path / "missing" / "new.db"
    _sync(missing, token_path, dry_run=True)
    assert not missing.exists()


def test_record_job_false_writes_data_but_not_job_tables(db_path: Path, token_path: Path) -> None:
    _sync(db_path, token_path, record_job=False)
    assert _job_rows(db_path) == ([], [])
    with closing(db.get_connection(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily_rhr").fetchone()[0] == 8
        assert conn.execute(
            "SELECT last_synced_date FROM google_health_sync_state WHERE data_type = 'all'"
        ).fetchone()[0] == "2026-03-08"


@pytest.mark.parametrize(
    "kwargs",
    [{"start_date": date(2026, 3, 9), "end_date": date(2026, 3, 8)}, {"data_types": ("bogus",)}],
)
def test_invalid_arguments_record_nothing(db_path: Path, token_path: Path, kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _sync(db_path, token_path, **kwargs)
    assert _job_rows(db_path) == ([], [])
