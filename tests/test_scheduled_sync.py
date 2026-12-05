"""Scheduled Google Health sync: schedule, registration, locking and auth errors (offline)."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import time as time_module
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from test_google_health_sync import _build_fixture_transport, _write_valid_tokens

from fitbit_air import api, config, db, jobs, server
from fitbit_air import google_health_sync as ghsync
from fitbit_air.backup import SQLITE_BACKUP_JOB
from fitbit_air.jobs import JobRegistry, JobRunner, SchedulerThread
from fitbit_air.timeutil import APP_TZ, format_utc_iso

FORBIDDEN = httpx.Response(403, json={"error": {"code": 403, "status": "PERMISSION_DENIED"}})
SECRET_STRINGS = ("ya29.", "1//test-refresh", "test-client-secret")
DEFAULT_SLOTS = tuple(time(h, 0) for h in (7, 9, 11, 13, 15, 17, 19, 21))
API_TOKEN = "test-token-scheduled-sync"
CHILD_LOCK_SCRIPT = """
import sys
from fitbit_air.google_health_sync import acquire_sync_lock

with acquire_sync_lock(sys.argv[1]) as path:
    print(f"locked {path}", flush=True)
    sys.stdin.read()
"""


def chi(*args: int) -> datetime:
    return datetime(*args, tzinfo=APP_TZ).astimezone(UTC)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def set(self, value: datetime) -> None:
        self.now = value


class SwitchTransport(httpx.BaseTransport):
    """Delegates to a swappable inner transport (lets one job definition change behavior)."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self.inner.handle_request(request)


class FailTransport(httpx.BaseTransport):
    """Fails the test if any HTTP request is attempted."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        raise AssertionError(f"unexpected HTTP request: {request.method} {request.url}")


T0 = chi(2026, 3, 8, 7, 0)  # 07:00 CDT on DST-start day == 12:00Z
assert T0 == utc(2026, 3, 8, 12, 0)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in (
        "FITBIT_AIR_SYNC_INTERVAL_HOURS",
        "FITBIT_AIR_GOOGLE_TOKEN_PATH",
        "FITBIT_AIR_COACH_CLIENT",
        "FITBIT_AIR_ENV_FILE",
        "FITBIT_AIR_STALE_HOURS",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("FITBIT_AIR_BACKUP_DIR", str(tmp_path / "backups"))


@pytest.fixture
def token_path(tmp_path: Path) -> Path:
    return _write_valid_tokens(tmp_path / "tokens" / "google_tokens.json")


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "data" / "fitbit_air.db"
    db.get_connection(path).close()
    return path


def _api(path: Path, monkeypatch: pytest.MonkeyPatch, now: datetime) -> TestClient:
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", API_TOKEN)
    monkeypatch.setattr(api, "_now_utc", lambda: now)
    return TestClient(api.app, headers={"Authorization": f"Bearer {API_TOKEN}"})


def _runner(path: Path, clock: FakeClock, *job_defs: jobs.JobDefinition) -> JobRunner:
    registry = JobRegistry()
    for job in job_defs:
        registry.register(job)
    return JobRunner(path, registry, clock=clock)


def _sync_job(token_path: Path, transport: httpx.BaseTransport, **kwargs: Any) -> jobs.JobDefinition:
    return ghsync.build_google_health_sync_job(
        token_path=token_path,
        http_client=httpx.Client(transport=transport),
        sleep_fn=lambda _: None,
        **kwargs,
    )


def _runs(path: Path, name: str = ghsync.SYNC_JOB_NAME) -> list[sqlite3.Row]:
    with closing(db.get_connection(path)) as conn:
        return conn.execute(
            "SELECT trigger, status, started_at, finished_at, detail, error FROM job_runs "
            "WHERE job_name = ? ORDER BY id",
            (name,),
        ).fetchall()


def _state(path: Path, name: str = ghsync.SYNC_JOB_NAME) -> jobs.JobState | None:
    with closing(db.get_connection(path)) as conn:
        return jobs.get_job_state(conn, name)


def _seed_sync_state(path: Path, success_at: datetime, next_at: datetime) -> None:
    with closing(db.get_connection(path)) as conn:
        jobs.record_job_run(
            conn, job_name=ghsync.SYNC_JOB_NAME, category="sync", trigger="scheduled",
            started_at=success_at, finished_at=success_at, status="ok", detail="seed", next_scheduled_at=next_at,
        )


def _sleep_filter_lower_bounds(captured: list[httpx.Request]) -> list[str]:
    out = []
    for req in captured:
        if "/dataTypes/sleep/" in str(req.url):
            filt = parse_qs(urlparse(str(req.url)).query)["filter"][0]
            out.append(filt.split('"')[1])
    return out


# --- 1. Config & schedule math -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 2), ("", 2), ("0", 0), ("1", 1), ("4", 4), ("24", 24), ("-1", 2), ("bogus", 2), ("2.5", 2)],
)
def test_sync_interval_hours_parsing(monkeypatch: pytest.MonkeyPatch, raw: str | None, expected: int) -> None:
    if raw is not None:
        monkeypatch.setenv("FITBIT_AIR_SYNC_INTERVAL_HOURS", raw)
    assert config.DEFAULT_SYNC_INTERVAL_HOURS == 2
    assert config.sync_interval_hours() == expected


def test_build_sync_schedule_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ghsync.SYNC_SCHEDULE_START == time(7, 0) and ghsync.SYNC_SCHEDULE_END == time(21, 0)
    default = ghsync.build_sync_schedule()
    assert default is not None and default.times == DEFAULT_SLOTS
    assert default == jobs.ChicagoSchedule.every_n_hours(start=time(7, 0), end=time(21, 0), step_hours=2)
    assert ghsync.build_sync_schedule(1).times == tuple(time(h, 0) for h in range(7, 22))
    assert ghsync.build_sync_schedule(3).times == tuple(time(h, 0) for h in (7, 10, 13, 16, 19))
    assert ghsync.build_sync_schedule(4).times == tuple(time(h, 0) for h in (7, 11, 15, 19))
    assert ghsync.build_sync_schedule(15).times == (time(7, 0),)
    assert ghsync.build_sync_schedule(24).times == (time(7, 0),)
    assert ghsync.build_sync_schedule(0) is None
    assert ghsync.build_sync_schedule(-2) is None

    monkeypatch.setenv("FITBIT_AIR_SYNC_INTERVAL_HOURS", "4")
    assert ghsync.build_sync_schedule().times == tuple(time(h, 0) for h in (7, 11, 15, 19))
    monkeypatch.setenv("FITBIT_AIR_SYNC_INTERVAL_HOURS", "0")
    assert ghsync.build_sync_schedule() is None
    with pytest.raises(ValueError):
        ghsync.build_google_health_sync_job()


def test_sync_schedule_next_slot_across_dst_and_overnight_wrap() -> None:
    s = ghsync.build_sync_schedule(2)
    # DST starts 2026-03-08 (CST -> CDT): 07:00 is 13:00Z the day before, 12:00Z on the day.
    assert s.next_slot_after(chi(2026, 3, 7, 6, 0)) == utc(2026, 3, 7, 13, 0)
    assert s.next_slot_after(chi(2026, 3, 7, 21, 0)) == utc(2026, 3, 8, 12, 0)  # 21:00 CST -> 07:00 CDT
    assert s.next_slot_after(chi(2026, 3, 8, 7, 0)) == utc(2026, 3, 8, 14, 0)
    # DST ends 2026-11-01 (CDT -> CST): 21:00 CDT Oct 31 wraps to 07:00 CST (13:00Z).
    assert s.next_slot_after(chi(2026, 10, 31, 21, 0)) == utc(2026, 11, 1, 13, 0)
    assert s.next_slot_after(chi(2026, 11, 1, 2, 30)) == utc(2026, 11, 1, 13, 0)
    # Plain overnight wrap and every slot stays on the local wall clock.
    assert s.next_slot_after(chi(2026, 6, 1, 21, 30)) == chi(2026, 6, 2, 7, 0)
    for start in (chi(2026, 3, 8, 0, 0), chi(2026, 11, 1, 0, 0)):
        t, seen = start, []
        for _ in range(9):
            t = s.next_slot_after(t)
            seen.append(t.astimezone(APP_TZ).time())
        assert seen == [*DEFAULT_SLOTS, time(7, 0)]
    once = ghsync.build_sync_schedule(24)
    assert once.next_slot_after(chi(2026, 3, 8, 7, 0)) == chi(2026, 3, 9, 7, 0)


# --- 2. Registration -----------------------------------------------------------------------------


def test_default_registry_has_no_import_time_sync_job() -> None:
    assert [j.name for j in jobs.build_default_registry().list_jobs()] == ["sqlite_backup"]


def test_build_server_registry_conditional(monkeypatch: pytest.MonkeyPatch) -> None:
    reg = server.build_server_registry()
    names = [j.name for j in reg.list_jobs()]
    assert names == ["sqlite_backup", "google_health_sync"]
    job = reg.get(ghsync.SYNC_JOB_NAME)
    assert job.category == "sync" and job.schedule.times == DEFAULT_SLOTS

    assert server.build_server_registry(sync_interval_hours=3).get("google_health_sync").schedule.times == (
        tuple(time(h, 0) for h in (7, 10, 13, 16, 19))
    )
    assert [j.name for j in server.build_server_registry(include_google_sync=False).list_jobs()] == ["sqlite_backup"]
    assert [j.name for j in server.build_server_registry(sync_interval_hours=0).list_jobs()] == ["sqlite_backup"]

    monkeypatch.setenv("FITBIT_AIR_SYNC_INTERVAL_HOURS", "0")
    assert [j.name for j in server.build_server_registry().list_jobs()] == ["sqlite_backup"]
    assert [j.name for j in server.build_server_registry(include_google_sync=True).list_jobs()] == ["sqlite_backup"]
    monkeypatch.delenv("FITBIT_AIR_SYNC_INTERVAL_HOURS")

    for missing in ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET"):
        with monkeypatch.context() as m:
            m.delenv(missing)
            assert [j.name for j in server.build_server_registry().list_jobs()] == ["sqlite_backup"]
            assert "google_health_sync" in [
                j.name for j in server.build_server_registry(include_google_sync=True).list_jobs()
            ]
    assert jobs.build_default_registry().list_jobs() == [SQLITE_BACKUP_JOB]


# --- 3. Scheduled execution end to end -----------------------------------------------------------


def test_catch_up_then_scheduled_incremental_runs_update_status_and_today(
    db_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, captured = _build_fixture_transport()
    clock = FakeClock(T0)
    scheduler = SchedulerThread(_runner(db_path, clock, _sync_job(token_path, transport)))

    (first,) = scheduler.tick("catch_up")
    assert (first.job_name, first.trigger, first.status) == ("google_health_sync", "catch_up", "ok")
    assert first.detail == "2026-02-23..2026-03-08: status=ok, workouts=3"  # 14-day initial lookback
    assert _sleep_filter_lower_bounds(captured) == ["2026-02-23T06:00:00Z"]
    runs = _runs(db_path)
    assert [(r["trigger"], r["status"]) for r in runs] == [("catch_up", "ok")]
    state = _state(db_path)
    assert (state.category, state.last_status, state.last_success_at, state.next_scheduled_at) == (
        "sync", "ok", "2026-03-08T12:00:00Z", "2026-03-08T14:00:00Z"
    )

    client = _api(db_path, monkeypatch, clock.now)
    status = client.get("/status").json()
    assert status["freshness"]["last_synced_at"] == "2026-03-08T12:00:00Z"
    assert status["freshness"]["is_stale"] is False
    (job_entry,) = [j for j in status["jobs"] if j["job_name"] == "google_health_sync"]
    assert job_entry["next_scheduled_at"] == "2026-03-08T14:00:00Z"
    today = client.get("/today", params={"date": "2026-03-08"}).json()["freshness"]
    assert today["last_synced_at"] == "2026-03-08T12:00:00Z" and today["is_stale"] is False

    clock.set(chi(2026, 3, 8, 8, 59))
    before = len(captured)
    assert scheduler.tick("scheduled") == []
    assert len(captured) == before and len(_runs(db_path)) == 1

    clock.set(chi(2026, 3, 8, 9, 0))
    (second,) = scheduler.tick("scheduled")
    assert (second.trigger, second.status) == ("scheduled", "ok")
    assert second.detail.startswith("2026-03-07..2026-03-08: status=ok")  # 1-day overlap cursor
    assert _sleep_filter_lower_bounds(captured[before:]) == ["2026-03-07T06:00:00Z"]
    runs = _runs(db_path)
    assert [(r["trigger"], r["status"]) for r in runs] == [("catch_up", "ok"), ("scheduled", "ok")]
    assert runs[1]["detail"] == second.detail
    state = _state(db_path)
    assert (state.last_success_at, state.next_scheduled_at) == ("2026-03-08T14:00:00Z", "2026-03-08T16:00:00Z")

    client = _api(db_path, monkeypatch, clock.now)
    status = client.get("/status").json()
    assert status["freshness"]["last_synced_at"] == "2026-03-08T14:00:00Z"
    assert status["freshness"]["is_stale"] is False
    (job_entry,) = [j for j in status["jobs"] if j["job_name"] == "google_health_sync"]
    assert job_entry["next_scheduled_at"] == "2026-03-08T16:00:00Z"
    assert client.get("/today", params={"date": "2026-03-08"}).json()["freshness"]["is_stale"] is False


def test_partial_403_scheduled_run_is_ok_and_updates_last_synced(
    db_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, _ = _build_fixture_transport(overrides={"daily-oxygen-saturation": FORBIDDEN})
    clock = FakeClock(chi(2026, 3, 8, 11, 0))
    _seed_sync_state(db_path, T0, chi(2026, 3, 8, 9, 0))
    (res,) = SchedulerThread(_runner(db_path, clock, _sync_job(token_path, transport))).tick("scheduled")
    assert (res.trigger, res.status) == ("scheduled", "ok")
    (_seed, run) = _runs(db_path)
    assert run["status"] == "ok" and "partial (1 forbidden)" in run["detail"]
    state = _state(db_path)
    assert (state.last_status, state.last_success_at) == ("ok", format_utc_iso(clock.now))
    fresh = _api(db_path, monkeypatch, clock.now).get("/status").json()["freshness"]
    assert fresh["last_synced_at"] == format_utc_iso(clock.now) and fresh["is_stale"] is False


# --- 4. In-process lock --------------------------------------------------------------------------


class BlockingCounter:
    """Wraps a transport: tracks peak in-flight requests and can park the first request."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner
        self.active = 0
        self.peak = 0
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.block_first = True
        self._mu = threading.Lock()

    def make(self) -> httpx.BaseTransport:
        outer = self

        class _T(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                with outer._mu:
                    outer.active += 1
                    outer.calls += 1
                    outer.peak = max(outer.peak, outer.active)
                    block = outer.block_first
                    outer.block_first = False
                try:
                    if block:
                        outer.entered.set()
                        assert outer.release.wait(10), "test never released the blocked sync"
                    else:
                        time_module.sleep(0.001)  # widen any overlap window
                    return outer.inner.handle_request(request)
                finally:
                    with outer._mu:
                        outer.active -= 1

        return _T()


def _bg(fn: Callable[[], Any]) -> tuple[threading.Thread, dict[str, Any]]:
    out: dict[str, Any] = {}

    def run() -> None:
        try:
            out["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test
            out["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, out


def test_thread_lock_prevents_overlap_and_skips_scheduled_run(db_path: Path, token_path: Path) -> None:
    inner, _ = _build_fixture_transport()
    counter = BlockingCounter(inner)
    seeded_success, due_at = chi(2026, 3, 8, 7, 0), chi(2026, 3, 8, 9, 0)
    _seed_sync_state(db_path, seeded_success, due_at)
    runs_before = len(_runs(db_path))

    def sync(**kw: Any) -> ghsync.GoogleHealthSyncResult:
        with httpx.Client(transport=counter.make()) as http:
            return ghsync.run_google_health_sync(
                db_path, token_path=token_path, http_client=http, sleep_fn=lambda _: None,
                clock=lambda: chi(2026, 3, 8, 9, 5), **kw,
            )

    t1, out1 = _bg(sync)
    assert counter.entered.wait(10)
    try:
        # Scheduled tick while thread 1 holds the lock: clean skip, zero HTTP, no rows.
        fail = FailTransport()
        clock = FakeClock(chi(2026, 3, 8, 9, 1))
        runner = _runner(db_path, clock, _sync_job(token_path, fail))
        (skipped,) = runner.run_due_jobs("scheduled")
        assert (skipped.job_name, skipped.trigger, skipped.status, skipped.error) == (
            "google_health_sync", "scheduled", "skipped", None
        )
        assert "already in progress" in skipped.detail
        assert fail.requests == []
        assert len(_runs(db_path)) == runs_before
        state = _state(db_path)
        assert (state.last_status, state.last_success_at, state.last_error, state.last_error_at) == (
            "ok", format_utc_iso(seeded_success), None, None
        )
        assert state.next_scheduled_at == "2026-03-08T16:00:00Z"  # advanced to 11:00 CDT
        assert runner.run_due_jobs("scheduled") == []  # no immediate re-run on the next tick

        # Fail-fast caller.
        calls = counter.calls
        with pytest.raises(ghsync.SyncInProgressError):
            sync(lock_wait_seconds=0.0)
        assert counter.calls == calls
        assert len(_runs(db_path)) == runs_before

        # Waiting caller: blocks until thread 1 releases, then runs sequentially.
        t3, out3 = _bg(lambda: sync(lock_wait_seconds=5.0))
        time_module.sleep(0.2)
        assert t3.is_alive() and counter.calls == calls
    finally:
        counter.release.set()
    t1.join(10)
    t3.join(10)
    assert "error" not in out1 and out1["result"].status == "ok"
    assert "error" not in out3 and out3["result"].status == "ok"
    assert counter.peak == 1
    assert [(r["trigger"], r["status"]) for r in _runs(db_path)][runs_before:] == [("manual", "ok"), ("manual", "ok")]


def test_skip_without_existing_state_inserts_nothing(db_path: Path, token_path: Path) -> None:
    fail = FailTransport()
    runner = _runner(db_path, FakeClock(T0), _sync_job(token_path, fail))
    with ghsync.acquire_sync_lock(db_path):
        (res,) = runner.run_due_jobs("catch_up")
    assert res.status == "skipped" and fail.requests == []
    assert _state(db_path) is None and _runs(db_path) == []


def test_manual_trigger_skip_does_not_move_next_slot(db_path: Path, token_path: Path) -> None:
    _seed_sync_state(db_path, T0, chi(2026, 3, 8, 9, 0))
    runner = _runner(db_path, FakeClock(chi(2026, 3, 8, 8, 0)), _sync_job(token_path, FailTransport()))
    with ghsync.acquire_sync_lock(db_path):
        assert runner.run_job(ghsync.SYNC_JOB_NAME).status == "skipped"
    assert _state(db_path).next_scheduled_at == format_utc_iso(chi(2026, 3, 8, 9, 0))


def test_jobrunner_caps_error_at_500_chars(db_path: Path) -> None:
    def boom(_ctx: jobs.JobContext) -> str:
        raise RuntimeError("x" * 2000)

    job = jobs.JobDefinition("boom", jobs.ChicagoSchedule.daily_at(time(7)), boom, category="sync")
    (res,) = _runner(db_path, FakeClock(T0), job).run_due_jobs("catch_up")
    assert res.status == "error" and len(res.error) == 500
    assert len(_state(db_path, "boom").last_error) == 500


def test_clear_next_scheduled_at_keeps_last_success(db_path: Path) -> None:
    _seed_sync_state(db_path, T0, chi(2026, 3, 8, 9, 0))
    with closing(db.get_connection(db_path)) as conn:
        jobs.clear_next_scheduled_at(conn, ghsync.SYNC_JOB_NAME)
        jobs.clear_next_scheduled_at(conn, "does-not-exist")
    state = _state(db_path)
    assert state.next_scheduled_at is None and state.last_success_at == format_utc_iso(T0)


def test_sync_lock_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert ghsync.sync_lock_path(":memory:") is None
    monkeypatch.chdir(tmp_path)
    expected = tmp_path.resolve() / "a" / "x.db.sync.lock"
    assert ghsync.sync_lock_path("a/../a/x.db") == expected
    assert ghsync.sync_lock_path(tmp_path / "a" / "x.db") == expected
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "a", target_is_directory=True)
    (tmp_path / "a").mkdir()
    assert ghsync.sync_lock_path(link / "x.db") == expected
    with ghsync.acquire_sync_lock(":memory:") as held:
        assert held is None


# --- 5. Cross-process lock -----------------------------------------------------------------------


def _spawn_lock_holder(path: Path) -> subprocess.Popen[str]:
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD_LOCK_SCRIPT, str(path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    line = child.stdout.readline()
    assert line.startswith("locked "), line
    assert Path(line.split(" ", 1)[1].strip()) == ghsync.sync_lock_path(path)
    return child


def _release(child: subprocess.Popen[str]) -> None:
    if child.stdin and not child.stdin.closed:
        child.stdin.close()
    child.wait(10)


def test_cross_process_flock_blocks_scheduler_and_cli(
    db_path: Path, token_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seeded_success = chi(2026, 3, 8, 7, 0)
    _seed_sync_state(db_path, seeded_success, chi(2026, 3, 8, 9, 0))
    runs_before = len(_runs(db_path))
    cli = [
        "--db", str(db_path), "--from", "2026-03-08", "--to", "2026-03-08",
        "--token-path", str(token_path), "--env-file", str(tmp_path / "no-env"),
    ]
    child = _spawn_lock_holder(db_path)
    try:
        fail = FailTransport()
        runner = _runner(db_path, FakeClock(chi(2026, 3, 8, 9, 0)), _sync_job(token_path, fail))
        (res,) = runner.run_due_jobs("scheduled")
        assert res.status == "skipped" and "lock:" in res.detail
        assert fail.requests == []

        fail_cli = FailTransport()
        with httpx.Client(transport=fail_cli) as http:
            started = time_module.monotonic()
            rc = ghsync.main(cli, http_client=http, sleep_fn=lambda _: None, lock_wait_seconds=0.1)
            assert time_module.monotonic() - started >= 0.09
        assert rc == 4
        assert "already in progress" in capsys.readouterr().err
        assert fail_cli.requests == []
        assert len(_runs(db_path)) == runs_before
        state = _state(db_path)
        assert (state.last_status, state.last_success_at, state.last_error) == (
            "ok", format_utc_iso(seeded_success), None
        )

        # Release mid-wait: the CLI waits, takes the lock, and succeeds.
        transport, captured = _build_fixture_transport()
        timer = threading.Timer(0.3, _release, args=(child,))
        timer.start()
        with httpx.Client(transport=transport) as http:
            started = time_module.monotonic()
            rc = ghsync.main(cli, http_client=http, sleep_fn=lambda _: None, lock_wait_seconds=5.0)
            waited = time_module.monotonic() - started
        timer.join()
        assert rc == 0, capsys.readouterr().err
        assert waited >= 0.25 and captured
    finally:
        _release(child)
    runs = _runs(db_path)
    assert [(r["trigger"], r["status"]) for r in runs][runs_before:] == [("manual", "ok")]
    assert ghsync.sync_lock_path(db_path).exists()  # never unlinked


def test_default_cli_lock_wait_is_ten_seconds() -> None:
    import inspect

    assert ghsync.DEFAULT_CLI_LOCK_WAIT_SECONDS == 10.0
    assert inspect.signature(ghsync.main).parameters["lock_wait_seconds"].default == 10.0
    assert inspect.signature(ghsync.run_google_health_sync).parameters["lock_wait_seconds"].default == 0.0


def test_dry_run_never_creates_db_or_lock_file(tmp_path: Path, token_path: Path) -> None:
    missing = tmp_path / "missing" / "new.db"
    transport, _ = _build_fixture_transport()
    with httpx.Client(transport=transport) as http:
        result = ghsync.run_google_health_sync(
            missing, dry_run=True, token_path=token_path, http_client=http, sleep_fn=lambda _: None,
            clock=lambda: T0,
        )
    assert result.dry_run and result.end_date.isoformat() == "2026-03-08"
    assert not (tmp_path / "missing").exists()
    assert not ghsync.sync_lock_path(missing).exists()


# --- 6. Auth errors ------------------------------------------------------------------------------


@pytest.mark.parametrize("failure", ["missing_token", "expired_refresh_token", "all_403"])
def test_auth_errors_record_error_keep_last_synced_and_recover(
    db_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    good, _ = _build_fixture_transport()
    switch = SwitchTransport(good)
    clock = FakeClock(T0)
    scheduler = SchedulerThread(_runner(db_path, clock, SQLITE_BACKUP_JOB, _sync_job(token_path, switch)))
    first = {r.job_name: r.status for r in scheduler.tick("catch_up")}
    assert first == {"sqlite_backup": "ok", "google_health_sync": "ok"}
    t1 = format_utc_iso(T0)
    assert _state(db_path).last_success_at == t1

    valid_tokens = token_path.read_bytes()
    if failure == "missing_token":
        token_path.unlink()
        expected = "GoogleAuthRequiredError"
    elif failure == "expired_refresh_token":
        _write_valid_tokens(token_path, expires_delta=timedelta(days=-8))
        switch.inner, _ = _build_fixture_transport(
            token_handler=lambda _r: httpx.Response(
                400, json={"error": "invalid_grant", "error_description": "Token has been expired or revoked."}
            )
        )
        expected = "GoogleTokenExpiredError"
    else:
        switch.inner, _ = _build_fixture_transport(overrides=dict.fromkeys(ghsync.ALL_DATA_TYPES, FORBIDDEN))
        expected = "GoogleAuthError"

    # Next morning: both the 03:30 backup and the sync are due on the same tick.
    clock.set(chi(2026, 3, 9, 7, 0))
    results = {r.job_name: r for r in scheduler.tick("scheduled")}
    assert results["sqlite_backup"].status == "ok"
    err = results["google_health_sync"]
    assert err.status == "error" and err.error.startswith(f"{expected}: ")

    (_ok, bad) = _runs(db_path)
    assert (bad["trigger"], bad["status"]) == ("scheduled", "error")
    assert "/auth/google/start" in bad["error"]
    assert not any(s in bad["error"] for s in SECRET_STRINGS)
    state = _state(db_path)
    assert state.last_status == "error"
    assert state.last_error_at == format_utc_iso(clock.now)
    assert state.last_error == bad["error"]
    assert state.last_success_at == t1
    assert state.next_scheduled_at == format_utc_iso(chi(2026, 3, 9, 9, 0))
    assert [r["status"] for r in _runs(db_path, "sqlite_backup")] == ["ok", "ok"]

    client = _api(db_path, monkeypatch, clock.now)
    assert client.get("/status").json()["freshness"]["last_synced_at"] == t1
    assert client.get("/today", params={"date": "2026-03-09"}).json()["freshness"]["last_synced_at"] == t1

    # Restoring a valid token lets the next scheduled tick recover.
    token_path.write_bytes(valid_tokens)
    switch.inner = good
    clock.set(chi(2026, 3, 9, 9, 0))
    (recovered,) = scheduler.tick("scheduled")
    assert (recovered.job_name, recovered.status) == ("google_health_sync", "ok")
    state = _state(db_path)
    assert (state.last_status, state.last_success_at) == ("ok", format_utc_iso(clock.now))
    fresh = _api(db_path, monkeypatch, clock.now).get("/status").json()["freshness"]
    assert fresh["last_synced_at"] == format_utc_iso(clock.now)
