"""Generic job registry, ``America/Chicago`` schedules, catch-up runner and freshness."""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Literal

from fitbit_air import config, db
from fitbit_air.models import FreshnessOut, JobStatusOut
from fitbit_air.timeutil import APP_TZ, Clock, format_utc_iso, now_utc, parse_utc_iso

log = logging.getLogger(__name__)

Category = Literal["sync", "maintenance", "coach"]
Trigger = Literal["scheduled", "catch_up", "manual"]

STALE_NEVER_SYNCED = "No successful sync job recorded yet."
STALE_OVERDUE = "A scheduled job run is overdue (computer may have been asleep)."


def stale_too_old_reason(hours: int) -> str:
    return f"Last successful sync was more than {hours} hours ago."


# --- Schedules --------------------------------------------------------------------------


@dataclass(frozen=True)
class ChicagoSchedule:
    """Daily wall-clock slots evaluated in ``America/Chicago`` (DST-aware via ``zoneinfo``)."""

    times: tuple[time, ...]

    def __post_init__(self) -> None:
        if not self.times:
            raise ValueError("ChicagoSchedule needs at least one time")
        normalized = tuple(sorted({t.replace(tzinfo=None, fold=0) for t in self.times}))
        object.__setattr__(self, "times", normalized)

    @classmethod
    def daily_at(cls, *times: time) -> ChicagoSchedule:
        return cls(tuple(times))

    @classmethod
    def every_n_hours(
        cls, start: time = time(7, 0), end: time = time(21, 0), step_hours: int = 2
    ) -> ChicagoSchedule:
        """Slots from ``start`` to ``end`` (inclusive) every ``step_hours``, e.g. 07:00..21:00."""
        if step_hours < 1:
            raise ValueError("step_hours must be >= 1")
        if end < start:
            raise ValueError("end must not be before start")
        slots: list[time] = []
        minutes = start.hour * 60 + start.minute
        end_minutes = end.hour * 60 + end.minute
        while minutes <= end_minutes:
            slots.append(time(minutes // 60, minutes % 60))
            minutes += step_hours * 60
        return cls(tuple(slots))

    def _candidates(self, utc_dt: datetime) -> list[datetime]:
        local_day = utc_dt.astimezone(APP_TZ).date()
        out: list[datetime] = []
        for offset in (-1, 0, 1, 2):
            day = local_day + timedelta(days=offset)
            for t in self.times:
                out.append(datetime.combine(day, t, tzinfo=APP_TZ).astimezone(UTC))
        return sorted(out)

    def next_slot_after(self, utc_dt: datetime) -> datetime:
        """First slot strictly after ``utc_dt`` (returned in UTC)."""
        return next(c for c in self._candidates(utc_dt) if c > utc_dt)

    def latest_slot_at_or_before(self, utc_dt: datetime) -> datetime:
        """Most recent slot at or before ``utc_dt`` (returned in UTC)."""
        return [c for c in self._candidates(utc_dt) if c <= utc_dt][-1]


# --- Registry -------------------------------------------------------------------------


@dataclass(frozen=True)
class JobContext:
    job_name: str
    db_path: str
    now: datetime
    trigger: Trigger


@dataclass(frozen=True)
class JobDefinition:
    name: str
    schedule: ChicagoSchedule
    handler: Callable[[JobContext], str | None]
    category: Category = "maintenance"


class JobSkipped(Exception):
    """Raised by a job handler to skip a run without recording an error or moving Last synced."""


class JobRegistry:
    def __init__(self) -> None:
        self._jobs: dict[str, JobDefinition] = {}

    def register(self, job: JobDefinition) -> JobDefinition:
        if job.name in self._jobs:
            raise ValueError(f"job {job.name!r} is already registered")
        self._jobs[job.name] = job
        return job

    def get(self, name: str) -> JobDefinition:
        return self._jobs[name]

    def list_jobs(self) -> list[JobDefinition]:
        return list(self._jobs.values())


_DEFAULT_JOBS: list[JobDefinition] = []


def register_default_job(job: JobDefinition) -> JobDefinition:
    """Extension hook for later slices (e.g. a sync or coach job) to join the default registry."""
    if any(existing.name == job.name for existing in _DEFAULT_JOBS):
        raise ValueError(f"default job {job.name!r} is already registered")
    _DEFAULT_JOBS.append(job)
    return job


def build_default_registry() -> JobRegistry:
    """Registry with the built-in ``sqlite_backup`` job plus any ``register_default_job`` jobs."""
    from fitbit_air.backup import SQLITE_BACKUP_JOB  # local import avoids an import cycle

    registry = JobRegistry()
    registry.register(SQLITE_BACKUP_JOB)
    for job in _DEFAULT_JOBS:
        if job.name != SQLITE_BACKUP_JOB.name:
            registry.register(job)
    return registry


# --- Persistence ----------------------------------------------------------------------


@dataclass(frozen=True)
class JobState:
    job_name: str
    category: str
    last_attempt_at: str | None = None
    last_success_at: str | None = None
    last_error_at: str | None = None
    last_error: str | None = None
    last_status: str | None = None
    next_scheduled_at: str | None = None


_STATE_COLS = (
    "job_name, category, last_attempt_at, last_success_at, last_error_at, "
    "last_error, last_status, next_scheduled_at"
)


def _state(row: sqlite3.Row | tuple) -> JobState:
    return JobState(*tuple(row))


def get_job_state(conn: sqlite3.Connection, name: str) -> JobState | None:
    row = conn.execute(f"SELECT {_STATE_COLS} FROM job_state WHERE job_name = ?", (name,)).fetchone()
    return None if row is None else _state(row)


def list_job_states(conn: sqlite3.Connection) -> list[JobState]:
    rows = conn.execute(f"SELECT {_STATE_COLS} FROM job_state ORDER BY job_name").fetchall()
    return [_state(r) for r in rows]


def job_status_out(state: JobState) -> JobStatusOut:
    return JobStatusOut(**state.__dict__)


@dataclass(frozen=True)
class JobRunResult:
    job_name: str
    trigger: Trigger
    status: Literal["ok", "error", "skipped"]
    started_at: str
    finished_at: str
    detail: str | None = None
    error: str | None = None


def record_job_run(
    conn: sqlite3.Connection,
    *,
    job_name: str,
    category: Category,
    trigger: Trigger,
    started_at: datetime,
    finished_at: datetime,
    status: Literal["ok", "error"],
    error: str | None = None,
    detail: str | None = None,
    next_scheduled_at: datetime | None = None,
    commit: bool = True,
) -> JobRunResult:
    """Append a ``job_runs`` row and upsert ``job_state`` for one finished run.

    A success never clears the last error; an error never clears ``last_success_at`` (so a
    failed sync keeps "Last synced"); ``next_scheduled_at=None`` keeps any existing slot.
    """
    started_iso = format_utc_iso(started_at)
    finished_iso = format_utc_iso(finished_at)
    next_iso = None if next_scheduled_at is None else format_utc_iso(next_scheduled_at)
    ok = status == "ok"

    def write() -> None:
        conn.execute(
            "INSERT INTO job_runs (job_name, trigger, started_at, finished_at, status, error, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (job_name, trigger, started_iso, finished_iso, status, error, detail),
        )
        conn.execute(
            """
            INSERT INTO job_state (job_name, category, last_attempt_at, last_success_at,
                                   last_error_at, last_error, last_status, next_scheduled_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (job_name) DO UPDATE SET
                category = excluded.category,
                last_attempt_at = excluded.last_attempt_at,
                last_success_at = COALESCE(excluded.last_success_at, job_state.last_success_at),
                last_error_at = COALESCE(excluded.last_error_at, job_state.last_error_at),
                last_error = COALESCE(excluded.last_error, job_state.last_error),
                last_status = excluded.last_status,
                next_scheduled_at = COALESCE(excluded.next_scheduled_at, job_state.next_scheduled_at)
            """,
            (
                job_name,
                category,
                started_iso,
                finished_iso if ok else None,
                None if ok else finished_iso,
                None if ok else error,
                status,
                next_iso,
            ),
        )

    if commit:
        with conn:
            write()
    else:
        write()
    return JobRunResult(
        job_name=job_name,
        trigger=trigger,
        status=status,
        started_at=started_iso,
        finished_at=finished_iso,
        detail=detail,
        error=error,
    )


def clear_next_scheduled_at(conn: sqlite3.Connection, job_name: str, *, commit: bool = True) -> None:
    """Forget a job's stored slot (e.g. it is no longer scheduled) so it cannot look overdue."""

    def write() -> None:
        conn.execute("UPDATE job_state SET next_scheduled_at = NULL WHERE job_name = ?", (job_name,))

    if commit:
        with conn:
            write()
    else:
        write()


# --- Runner ---------------------------------------------------------------------------


@dataclass
class JobRunner:
    db_path: str | Path
    registry: JobRegistry
    clock: Clock = now_utc
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def _now(self) -> datetime:
        return now_utc(self.clock)

    def is_due(self, job: JobDefinition, state: JobState | None, now: datetime) -> bool:
        if state is None:
            return True  # never attempted: run once on first start
        if state.next_scheduled_at is not None:
            return now >= parse_utc_iso(state.next_scheduled_at)
        if state.last_attempt_at is None:
            return True
        return now >= job.schedule.next_slot_after(parse_utc_iso(state.last_attempt_at))

    def due_jobs(self, now: datetime | None = None) -> list[JobDefinition]:
        now = self._now() if now is None else now
        with closing(db.get_connection(self.db_path)) as conn:
            return [
                job
                for job in self.registry.list_jobs()
                if self.is_due(job, get_job_state(conn, job.name), now)
            ]

    def run_due_jobs(self, trigger: Trigger = "catch_up") -> list[JobRunResult]:
        """Run every due job at most once (no backlog replay after a long sleep)."""
        with self._lock:
            now = self._now()
            return [self._execute(job, trigger) for job in self.due_jobs(now)]

    def run_job(self, name: str, trigger: Trigger = "manual") -> JobRunResult:
        job = self.registry.get(name)
        with self._lock:
            return self._execute(job, trigger)

    def _execute(self, job: JobDefinition, trigger: Trigger) -> JobRunResult:
        started = self._now()
        detail: str | None = None
        error: str | None = None
        try:
            detail = job.handler(
                JobContext(job_name=job.name, db_path=str(self.db_path), now=started, trigger=trigger)
            )
        except JobSkipped as exc:
            return self._skip(job, trigger, started, exc)
        except Exception as exc:  # noqa: BLE001 - a failing job must never crash the server
            error = f"{type(exc).__name__}: {exc}"[:500]
            log.exception("job %s failed (%s)", job.name, trigger)
        status: Literal["ok", "error"] = "ok" if error is None else "error"

        with closing(db.get_connection(self.db_path)) as conn:
            result = record_job_run(
                conn,
                job_name=job.name,
                category=job.category,
                trigger=trigger,
                started_at=started,
                finished_at=self._now(),
                status=status,
                error=error,
                detail=detail,
                next_scheduled_at=job.schedule.next_slot_after(started),
            )
        log.info("job %s %s (%s)", job.name, status, trigger)
        return result

    def _skip(self, job: JobDefinition, trigger: Trigger, started: datetime, exc: JobSkipped) -> JobRunResult:
        """Record nothing in ``job_runs`` / status columns; only advance an existing slot."""
        reason = str(exc) or None
        if trigger != "manual":
            with closing(db.get_connection(self.db_path)) as conn, conn:
                conn.execute(
                    "UPDATE job_state SET next_scheduled_at = ? WHERE job_name = ?",
                    (format_utc_iso(job.schedule.next_slot_after(started)), job.name),
                )
        finished = self._now()
        log.info("job %s skipped (%s)%s", job.name, trigger, f": {reason}" if reason else "")
        return JobRunResult(
            job_name=job.name,
            trigger=trigger,
            status="skipped",
            started_at=format_utc_iso(started),
            finished_at=format_utc_iso(finished),
            detail=reason,
            error=None,
        )


class SchedulerThread(threading.Thread):
    """Daemon thread ticking every ``interval`` seconds, running due jobs.

    Due-ness is wall-clock based (``now >= next_scheduled_at``), so after the Mac wakes
    from sleep the next tick catches up missed slots without a process restart.
    """

    def __init__(self, runner: JobRunner, interval: float = 60.0) -> None:
        super().__init__(name="fitbit-air-scheduler", daemon=True)
        self.runner = runner
        self.interval = interval
        self._stop_event = threading.Event()

    def stop(self, timeout: float | None = 5.0) -> None:
        self._stop_event.set()
        if self.is_alive():
            self.join(timeout)

    def tick(self, trigger: Trigger = "scheduled") -> list[JobRunResult]:
        try:
            return self.runner.run_due_jobs(trigger=trigger)
        except Exception:  # noqa: BLE001 - keep ticking even if the DB is briefly unavailable
            log.exception("scheduler tick failed")
            return []

    def run(self) -> None:
        last = self.runner._now()
        while not self._stop_event.wait(self.interval):
            now = self.runner._now()
            # A large wall-clock gap between ticks means the machine slept: label it catch-up.
            slept = (now - last).total_seconds() > self.interval * 2
            last = now
            self.tick("catch_up" if slept else "scheduled")


# --- Freshness ------------------------------------------------------------------------


def compute_freshness(
    conn: sqlite3.Connection,
    now: datetime | None = None,
    stale_threshold_hours: int | None = None,
) -> FreshnessOut:
    now = now_utc() if now is None else now_utc(lambda: now)
    hours = config.stale_hours() if stale_threshold_hours is None else stale_threshold_hours
    states = list_job_states(conn)

    sync_states = [s for s in states if s.category == "sync"]
    pool = sync_states or states
    successes = [parse_utc_iso(s.last_success_at) for s in pool if s.last_success_at]
    last_synced = max(successes) if successes else None

    reason: str | None
    if last_synced is None:
        reason = STALE_NEVER_SYNCED
    elif any(s.next_scheduled_at and parse_utc_iso(s.next_scheduled_at) < now for s in states):
        reason = STALE_OVERDUE
    elif now - last_synced > timedelta(hours=hours):
        reason = stale_too_old_reason(hours)
    else:
        reason = None

    return FreshnessOut(
        last_synced_at=None if last_synced is None else format_utc_iso(last_synced),
        is_stale=reason is not None,
        stale_reason=reason,
        stale_threshold_hours=hours,
    )
