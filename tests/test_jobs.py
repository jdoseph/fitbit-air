"""Job registry, Chicago schedules, fake-clock catch-up and freshness (Slice 3 AC-4, AC-8)."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, time, timedelta

import pytest

from fitbit_air import db, jobs
from fitbit_air.jobs import (
    ChicagoSchedule,
    JobDefinition,
    JobRegistry,
    JobRunner,
    SchedulerThread,
    build_default_registry,
    compute_freshness,
    get_job_state,
    register_default_job,
)
from fitbit_air.timeutil import APP_TZ, format_utc_iso


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw) -> None:
        self.now += timedelta(**kw)

    def set_chicago(self, *args: int) -> None:
        self.now = datetime(*args, tzinfo=APP_TZ).astimezone(UTC)


def chi(*args: int) -> datetime:
    return datetime(*args, tzinfo=APP_TZ).astimezone(UTC)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


class Counter:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[jobs.JobContext] = []
        self.fail = fail

    def __call__(self, ctx: jobs.JobContext) -> str:
        self.calls.append(ctx)
        if self.fail:
            raise RuntimeError("boom")
        return f"run {len(self.calls)}"


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "jobs.db"


def _runner(db_path, clock, *defs: JobDefinition) -> JobRunner:
    registry = JobRegistry()
    for d in defs:
        registry.register(d)
    return JobRunner(db_path, registry, clock=clock)


def _runs(db_path, name: str) -> list[tuple]:
    with closing(db.get_connection(db_path)) as conn:
        rows = conn.execute(
            "SELECT trigger, status, started_at, error, detail FROM job_runs WHERE job_name = ? ORDER BY id",
            (name,),
        ).fetchall()
    return [tuple(r) for r in rows]


def _state(db_path, name: str) -> jobs.JobState | None:
    with closing(db.get_connection(db_path)) as conn:
        return get_job_state(conn, name)


# --- Schedules ---------------------------------------------------------------------------


def test_every_n_hours_daytime_cadence() -> None:
    s = ChicagoSchedule.every_n_hours(start=time(7, 0), end=time(21, 0), step_hours=2)
    assert s.times == tuple(time(h, 0) for h in (7, 9, 11, 13, 15, 17, 19, 21))
    assert ChicagoSchedule.every_n_hours() == s


def test_schedule_slots_cst() -> None:
    s = ChicagoSchedule.every_n_hours()
    # 08:15 CST Mar 2 -> next 09:00 CST (15:00Z); latest 07:00 CST (13:00Z)
    now = chi(2026, 3, 2, 8, 15)
    assert s.next_slot_after(now) == utc(2026, 3, 2, 15, 0)
    assert s.latest_slot_at_or_before(now) == utc(2026, 3, 2, 13, 0)
    # Exactly on a slot: next is strictly after, latest is inclusive.
    assert s.next_slot_after(chi(2026, 3, 2, 9, 0)) == chi(2026, 3, 2, 11, 0)
    assert s.latest_slot_at_or_before(chi(2026, 3, 2, 9, 0)) == chi(2026, 3, 2, 9, 0)
    # After 21:00 rolls to 07:00 next day; before 07:00 latest is 21:00 yesterday.
    assert s.next_slot_after(chi(2026, 3, 2, 22, 0)) == utc(2026, 3, 3, 13, 0)
    assert s.latest_slot_at_or_before(chi(2026, 3, 3, 6, 59)) == chi(2026, 3, 2, 21, 0)


def test_schedule_slots_across_dst_start_and_end() -> None:
    s = ChicagoSchedule.every_n_hours()
    # DST starts 2026-03-08: 07:00 CST on Mar 7 is 13:00Z, 07:00 CDT on Mar 8 is 12:00Z.
    assert s.next_slot_after(utc(2026, 3, 7, 4, 0)) == utc(2026, 3, 7, 13, 0)
    assert s.next_slot_after(utc(2026, 3, 8, 4, 0)) == utc(2026, 3, 8, 12, 0)
    # DST ends 2026-11-01: 07:00 CDT Oct 31 = 12:00Z, 07:00 CST Nov 1 = 13:00Z.
    assert s.next_slot_after(utc(2026, 10, 31, 4, 0)) == utc(2026, 10, 31, 12, 0)
    assert s.next_slot_after(utc(2026, 11, 1, 4, 0)) == utc(2026, 11, 1, 13, 0)
    # Backup slot 03:30 stays at 03:30 local both sides of the change.
    backup = ChicagoSchedule.daily_at(time(3, 30))
    assert backup.next_slot_after(utc(2026, 3, 8, 0, 0)).astimezone(APP_TZ).time() == time(3, 30)
    assert backup.next_slot_after(utc(2026, 11, 1, 0, 0)).astimezone(APP_TZ).time() == time(3, 30)


def test_schedule_validation() -> None:
    with pytest.raises(ValueError):
        ChicagoSchedule(())
    with pytest.raises(ValueError):
        ChicagoSchedule.every_n_hours(step_hours=0)
    assert ChicagoSchedule((time(9), time(7), time(9))).times == (time(7), time(9))


# --- Registry ----------------------------------------------------------------------------


def test_registry_rejects_duplicates() -> None:
    r = JobRegistry()
    job = JobDefinition("a", ChicagoSchedule.daily_at(time(1)), Counter())
    r.register(job)
    with pytest.raises(ValueError):
        r.register(JobDefinition("a", ChicagoSchedule.daily_at(time(2)), Counter()))
    assert r.list_jobs() == [job]


def test_default_registry_only_has_sqlite_backup() -> None:
    jobs_ = build_default_registry().list_jobs()
    assert [j.name for j in jobs_] == ["sqlite_backup"]
    backup = jobs_[0]
    assert backup.category == "maintenance"
    assert backup.schedule.times == (time(3, 30),)


def test_register_default_job_hook(monkeypatch) -> None:
    monkeypatch.setattr(jobs, "_DEFAULT_JOBS", [])
    sync = JobDefinition("example_sync", ChicagoSchedule.every_n_hours(), Counter(), category="sync")
    register_default_job(sync)
    with pytest.raises(ValueError):
        register_default_job(sync)
    assert [j.name for j in build_default_registry().list_jobs()] == ["sqlite_backup", "example_sync"]


# --- Runner / catch-up -------------------------------------------------------------------


def test_first_start_runs_once_then_waits_for_next_slot(db_path) -> None:
    clock = FakeClock(chi(2026, 3, 2, 10, 0))
    handler = Counter()
    job = JobDefinition("nightly", ChicagoSchedule.daily_at(time(3, 30)), handler)
    runner = _runner(db_path, clock, job)

    results = runner.run_due_jobs(trigger="catch_up")
    assert [(r.job_name, r.status, r.trigger) for r in results] == [("nightly", "ok", "catch_up")]
    state = _state(db_path, "nightly")
    assert state.last_status == "ok"
    assert state.last_attempt_at == state.last_success_at == "2026-03-02T16:00:00Z"
    assert state.next_scheduled_at == format_utc_iso(chi(2026, 3, 3, 3, 30))

    # Immediate restart (new runner, same DB) does not re-run before next_scheduled_at.
    clock.advance(minutes=5)
    assert _runner(db_path, clock, job).run_due_jobs() == []
    assert len(handler.calls) == 1
    assert _runs(db_path, "nightly")[0][4] == "run 1"


def test_missed_slot_triggers_single_catch_up(db_path) -> None:
    clock = FakeClock(chi(2026, 3, 2, 10, 0))
    handler = Counter()
    job = JobDefinition("nightly", ChicagoSchedule.daily_at(time(3, 30)), handler)
    _runner(db_path, clock, job).run_due_jobs()

    # Mac was off through the 03:30 slot; it starts at 09:00 next day.
    clock.set_chicago(2026, 3, 3, 9, 0)
    runner = _runner(db_path, clock, job)
    assert [r.trigger for r in runner.run_due_jobs("catch_up")] == ["catch_up"]
    assert runner.run_due_jobs("catch_up") == []
    assert len(handler.calls) == 2
    assert _state(db_path, "nightly").next_scheduled_at == format_utc_iso(chi(2026, 3, 4, 3, 30))


def test_multi_day_sleep_catches_up_once(db_path) -> None:
    clock = FakeClock(chi(2026, 3, 2, 10, 0))
    handler = Counter()
    job = JobDefinition("sync2h", ChicagoSchedule.every_n_hours(), handler, category="sync")
    runner = _runner(db_path, clock, job)
    runner.run_due_jobs()

    clock.advance(days=4, hours=3)  # ~32 missed slots
    assert len(runner.run_due_jobs("catch_up")) == 1
    assert len(runner.run_due_jobs("catch_up")) == 0
    assert len(handler.calls) == 2
    assert [r[0] for r in _runs(db_path, "sync2h")] == ["catch_up", "catch_up"]


def test_wake_tick_runs_when_next_slot_passes(db_path) -> None:
    clock = FakeClock(chi(2026, 3, 2, 8, 0))
    handler = Counter()
    job = JobDefinition("sync2h", ChicagoSchedule.every_n_hours(), handler, category="sync")
    runner = _runner(db_path, clock, job)
    scheduler = SchedulerThread(runner, interval=60)
    scheduler.tick("catch_up")
    assert len(handler.calls) == 1

    clock.set_chicago(2026, 3, 2, 8, 59)
    assert scheduler.tick() == []
    clock.set_chicago(2026, 3, 2, 9, 0)
    assert [r.trigger for r in scheduler.tick()] == ["scheduled"]
    assert len(handler.calls) == 2


def test_error_preserves_last_success_and_does_not_block_other_jobs(db_path) -> None:
    clock = FakeClock(chi(2026, 3, 2, 10, 0))
    flaky = Counter()
    other = Counter()
    flaky_job = JobDefinition("flaky", ChicagoSchedule.daily_at(time(3, 30)), flaky)
    other_job = JobDefinition("other", ChicagoSchedule.daily_at(time(3, 30)), other)
    _runner(db_path, clock, flaky_job, other_job).run_due_jobs()
    first_success = _state(db_path, "flaky").last_success_at

    flaky.fail = True
    clock.set_chicago(2026, 3, 3, 4, 0)
    results = _runner(db_path, clock, flaky_job, other_job).run_due_jobs("scheduled")
    assert {r.job_name: r.status for r in results} == {"flaky": "error", "other": "ok"}

    state = _state(db_path, "flaky")
    assert state.last_status == "error"
    assert state.last_success_at == first_success
    assert state.last_error_at == "2026-03-03T10:00:00Z"
    assert state.last_error == "RuntimeError: boom"
    assert state.next_scheduled_at == format_utc_iso(chi(2026, 3, 4, 3, 30))
    assert _runs(db_path, "flaky")[-1][:2] == ("scheduled", "error")

    # Recovery keeps the historical last_error_at.
    flaky.fail = False
    clock.set_chicago(2026, 3, 4, 4, 0)
    _runner(db_path, clock, flaky_job, other_job).run_due_jobs()
    state = _state(db_path, "flaky")
    assert state.last_status == "ok"
    assert state.last_success_at == "2026-03-04T10:00:00Z"
    assert state.last_error_at == "2026-03-03T10:00:00Z"


def test_is_due_rules(db_path) -> None:
    job = JobDefinition("j", ChicagoSchedule.daily_at(time(3, 30)), Counter())
    runner = _runner(db_path, FakeClock(chi(2026, 3, 2, 10, 0)), job)
    now = chi(2026, 3, 2, 10, 0)
    assert runner.is_due(job, None, now)
    st = jobs.JobState("j", "maintenance", next_scheduled_at=format_utc_iso(now))
    assert runner.is_due(job, st, now)
    st = jobs.JobState("j", "maintenance", next_scheduled_at=format_utc_iso(now + timedelta(seconds=1)))
    assert not runner.is_due(job, st, now)
    st = jobs.JobState("j", "maintenance", last_attempt_at=format_utc_iso(chi(2026, 3, 2, 3, 0)))
    assert runner.is_due(job, st, now)  # 03:30 slot passed since last attempt
    st = jobs.JobState("j", "maintenance", last_attempt_at=format_utc_iso(chi(2026, 3, 2, 4, 0)))
    assert not runner.is_due(job, st, now)


def test_run_job_manual(db_path) -> None:
    handler = Counter()
    job = JobDefinition("j", ChicagoSchedule.daily_at(time(3, 30)), handler)
    runner = _runner(db_path, FakeClock(chi(2026, 3, 2, 10, 0)), job)
    assert runner.run_job("j").trigger == "manual"
    assert runner.run_job("j").trigger == "manual"  # manual ignores due-ness
    assert len(handler.calls) == 2
    with pytest.raises(KeyError):
        runner.run_job("missing")


# --- Freshness ---------------------------------------------------------------------------


def _set_state(conn, name, category="maintenance", success=None, next_at=None) -> None:
    conn.execute(
        "INSERT INTO job_state (job_name, category, last_success_at, next_scheduled_at) VALUES (?, ?, ?, ?)",
        (name, category, success, next_at),
    )
    conn.commit()


@pytest.fixture
def conn(db_path, monkeypatch):
    monkeypatch.delenv("FITBIT_AIR_STALE_HOURS", raising=False)
    with closing(db.get_connection(db_path)) as c:
        yield c


def test_freshness_never_synced(conn) -> None:
    f = compute_freshness(conn, now=utc(2026, 3, 1, 14))
    assert f.model_dump() == {
        "last_synced_at": None,
        "is_stale": True,
        "stale_reason": "No successful sync job recorded yet.",
        "stale_threshold_hours": 4,
    }


def test_freshness_fresh_then_stale_after_4h(conn) -> None:
    _set_state(conn, "sqlite_backup", success="2026-03-01T13:00:00Z", next_at="2026-03-02T09:30:00Z")
    f = compute_freshness(conn, now=utc(2026, 3, 1, 17))
    assert (f.last_synced_at, f.is_stale, f.stale_reason) == ("2026-03-01T13:00:00Z", False, None)
    f = compute_freshness(conn, now=utc(2026, 3, 1, 17, 0, 1))
    assert f.is_stale and f.stale_reason == "Last successful sync was more than 4 hours ago."


def test_freshness_overdue_schedule(conn) -> None:
    _set_state(conn, "sqlite_backup", success="2026-03-01T13:00:00Z", next_at="2026-03-01T14:00:00Z")
    f = compute_freshness(conn, now=utc(2026, 3, 1, 14, 30))
    assert f.is_stale
    assert f.stale_reason == "A scheduled job run is overdue (computer may have been asleep)."


def test_freshness_threshold_from_env_and_arg(conn, monkeypatch) -> None:
    _set_state(conn, "a", success="2026-03-01T10:00:00Z", next_at="2026-03-02T00:00:00Z")
    monkeypatch.setenv("FITBIT_AIR_STALE_HOURS", "8")
    f = compute_freshness(conn, now=utc(2026, 3, 1, 17))
    assert (f.is_stale, f.stale_threshold_hours) == (False, 8)
    f = compute_freshness(conn, now=utc(2026, 3, 1, 17), stale_threshold_hours=2)
    assert f.is_stale and "2 hours" in f.stale_reason
    monkeypatch.setenv("FITBIT_AIR_STALE_HOURS", "0")  # invalid -> default 4
    assert compute_freshness(conn, now=utc(2026, 3, 1, 12)).stale_threshold_hours == 4


def test_freshness_prefers_sync_category(conn) -> None:
    _set_state(conn, "sqlite_backup", success="2026-03-01T16:00:00Z", next_at="2026-03-02T09:30:00Z")
    _set_state(conn, "a_sync", category="sync", success="2026-03-01T12:00:00Z", next_at="2026-03-01T20:00:00Z")
    f = compute_freshness(conn, now=utc(2026, 3, 1, 17))
    assert f.last_synced_at == "2026-03-01T12:00:00Z"
    assert f.is_stale and "4 hours" in f.stale_reason


def test_freshness_sync_jobs_never_succeeded(conn) -> None:
    _set_state(conn, "sqlite_backup", success="2026-03-01T16:00:00Z", next_at="2026-03-02T09:30:00Z")
    _set_state(conn, "a_sync", category="sync", success=None, next_at="2026-03-01T20:00:00Z")
    f = compute_freshness(conn, now=utc(2026, 3, 1, 17))
    assert f.last_synced_at is None and f.stale_reason == "No successful sync job recorded yet."
