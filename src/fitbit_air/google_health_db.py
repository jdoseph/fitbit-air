"""Slice 4 SQLite repository: idempotent upserts and reads for Google Health data."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime
from typing import Any

DateLike = date | str


def _iso(d: DateLike) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


def _done(conn: sqlite3.Connection, commit: bool) -> None:
    if commit:
        conn.commit()


def upsert_workout(
    conn: sqlite3.Connection,
    *,
    external_id: str,
    day: DateLike,
    start_time: str,
    duration_min: float,
    avg_hr_bpm: float,
    max_hr_bpm: float,
    sport: str | None,
    trimp: float | None,
    strain: float | None,
    commit: bool = True,
) -> None:
    conn.execute(
        """
        INSERT INTO workouts
            (date, start_time, duration_min, avg_hr_bpm, max_hr_bpm, sport, external_id, trimp, strain)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (external_id) DO UPDATE SET
            date = excluded.date,
            start_time = excluded.start_time,
            duration_min = excluded.duration_min,
            avg_hr_bpm = excluded.avg_hr_bpm,
            max_hr_bpm = excluded.max_hr_bpm,
            sport = excluded.sport,
            trimp = excluded.trimp,
            strain = excluded.strain
        """,
        (_iso(day), start_time, duration_min, avg_hr_bpm, max_hr_bpm, sport, external_id, trimp, strain),
    )
    _done(conn, commit)


def upsert_respiratory_rate(
    conn: sqlite3.Connection, day: DateLike, breaths_per_min: float, *, commit: bool = True
) -> None:
    conn.execute(
        "INSERT INTO daily_respiratory_rate (date, breaths_per_min) VALUES (?, ?) "
        "ON CONFLICT (date) DO UPDATE SET breaths_per_min = excluded.breaths_per_min",
        (_iso(day), breaths_per_min),
    )
    _done(conn, commit)


def upsert_spo2(
    conn: sqlite3.Connection,
    day: DateLike,
    avg_pct: float,
    lower_bound_pct: float | None = None,
    upper_bound_pct: float | None = None,
    stddev_pct: float | None = None,
    *,
    commit: bool = True,
) -> None:
    conn.execute(
        """
        INSERT INTO daily_spo2 (date, avg_pct, lower_bound_pct, upper_bound_pct, stddev_pct)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (date) DO UPDATE SET
            avg_pct = excluded.avg_pct,
            lower_bound_pct = excluded.lower_bound_pct,
            upper_bound_pct = excluded.upper_bound_pct,
            stddev_pct = excluded.stddev_pct
        """,
        (_iso(day), avg_pct, lower_bound_pct, upper_bound_pct, stddev_pct),
    )
    _done(conn, commit)


def upsert_skin_temp(
    conn: sqlite3.Connection,
    day: DateLike,
    nightly_c: float,
    baseline_c: float | None = None,
    delta_c: float | None = None,
    relative_stddev_30d: float | None = None,
    *,
    commit: bool = True,
) -> None:
    conn.execute(
        """
        INSERT INTO daily_skin_temp (date, nightly_c, baseline_c, delta_c, relative_stddev_30d)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (date) DO UPDATE SET
            nightly_c = excluded.nightly_c,
            baseline_c = excluded.baseline_c,
            delta_c = excluded.delta_c,
            relative_stddev_30d = excluded.relative_stddev_30d
        """,
        (_iso(day), nightly_c, baseline_c, delta_c, relative_stddev_30d),
    )
    _done(conn, commit)


def upsert_daily_steps(
    conn: sqlite3.Connection, day: DateLike, steps: int, *, commit: bool = True
) -> None:
    """Write ``steps`` without touching ``azm_*`` columns."""
    conn.execute(
        "INSERT INTO daily_activity (date, steps) VALUES (?, ?) "
        "ON CONFLICT (date) DO UPDATE SET steps = COALESCE(excluded.steps, daily_activity.steps)",
        (_iso(day), steps),
    )
    _done(conn, commit)


def upsert_daily_azm(
    conn: sqlite3.Connection,
    day: DateLike,
    *,
    total: int,
    fat_burn: int,
    cardio: int,
    peak: int,
    commit: bool = True,
) -> None:
    """Write Active Zone Minutes without touching ``steps``."""
    conn.execute(
        """
        INSERT INTO daily_activity (date, azm_total, azm_fat_burn, azm_cardio, azm_peak)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (date) DO UPDATE SET
            azm_total = COALESCE(excluded.azm_total, daily_activity.azm_total),
            azm_fat_burn = COALESCE(excluded.azm_fat_burn, daily_activity.azm_fat_burn),
            azm_cardio = COALESCE(excluded.azm_cardio, daily_activity.azm_cardio),
            azm_peak = COALESCE(excluded.azm_peak, daily_activity.azm_peak)
        """,
        (_iso(day), total, fat_burn, cardio, peak),
    )
    _done(conn, commit)


def upsert_hr_samples(
    conn: sqlite3.Connection,
    samples: Iterable[tuple[str, str, int]],
    *,
    commit: bool = True,
) -> int:
    """Bulk upsert ``(sample_time_utc, local_date, bpm)`` rows via one ``executemany``."""
    rows = list(samples)
    if rows:
        conn.executemany(
            "INSERT INTO hr_samples (sample_time, date, bpm) VALUES (?, ?, ?) "
            "ON CONFLICT (sample_time) DO UPDATE SET date = excluded.date, bpm = excluded.bpm",
            rows,
        )
    _done(conn, commit)
    return len(rows)


def upsert_sleep_stages(
    conn: sqlite3.Connection,
    day: DateLike,
    *,
    external_id: str | None,
    start_time: str | None,
    end_time: str | None,
    awake_min: int,
    light_min: int,
    deep_min: int,
    rem_min: int,
    to_fall_asleep_min: int | None,
    after_wake_up_min: int | None,
    commit: bool = True,
) -> None:
    conn.execute(
        """
        INSERT INTO sleep_stages
            (date, external_id, start_time, end_time, awake_min, light_min, deep_min, rem_min,
             to_fall_asleep_min, after_wake_up_min)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (date) DO UPDATE SET
            external_id = excluded.external_id,
            start_time = excluded.start_time,
            end_time = excluded.end_time,
            awake_min = excluded.awake_min,
            light_min = excluded.light_min,
            deep_min = excluded.deep_min,
            rem_min = excluded.rem_min,
            to_fall_asleep_min = excluded.to_fall_asleep_min,
            after_wake_up_min = excluded.after_wake_up_min
        """,
        (
            _iso(day),
            external_id,
            start_time,
            end_time,
            awake_min,
            light_min,
            deep_min,
            rem_min,
            to_fall_asleep_min,
            after_wake_up_min,
        ),
    )
    _done(conn, commit)


def get_hr_samples_between(conn: sqlite3.Connection, start_utc: str, end_utc: str) -> list[int]:
    """BPM values with ``start_utc <= sample_time <= end_utc`` (normalized UTC ``...Z``)."""
    lo_dt = datetime.fromisoformat(start_utc).astimezone(UTC)
    hi_dt = datetime.fromisoformat(end_utc).astimezone(UTC)
    # Bound with bare second prefixes so fractional '.mmmZ' ('.' < 'Z') still uses the PK index.
    lo_sql = lo_dt.strftime("%Y-%m-%dT%H:%M:%S")
    hi_sql = hi_dt.strftime("%Y-%m-%dT%H:%M:%S") + "Z"
    rows = conn.execute(
        "SELECT sample_time, bpm FROM hr_samples "
        "WHERE sample_time >= ? AND sample_time <= ? ORDER BY sample_time",
        (lo_sql, hi_sql),
    ).fetchall()
    matched: list[tuple[datetime, int]] = []
    for ts_str, bpm in rows:
        ts = datetime.fromisoformat(ts_str).astimezone(UTC)
        if lo_dt <= ts <= hi_dt:
            matched.append((ts, int(bpm)))
    matched.sort(key=lambda item: item[0])
    return [bpm for _ts, bpm in matched]


def get_sync_state(conn: sqlite3.Connection, data_type: str) -> dict[str, Any] | None:
    try:
        row = conn.execute(
            "SELECT data_type, last_synced_date, last_synced_at, last_status, last_error "
            "FROM google_health_sync_state WHERE data_type = ?",
            (data_type,),
        ).fetchone()
    except sqlite3.OperationalError:  # e.g. read-only dry run against a pre-Slice-4 DB
        return None
    if row is None:
        return None
    keys = ("data_type", "last_synced_date", "last_synced_at", "last_status", "last_error")
    return dict(zip(keys, tuple(row), strict=True))


def update_sync_state(
    conn: sqlite3.Connection,
    data_type: str,
    *,
    last_status: str,
    last_synced_date: str | None = None,
    last_synced_at: str | None = None,
    last_error: str | None = None,
    commit: bool = True,
) -> None:
    """Upsert sync state; a ``None`` ``last_synced_date`` keeps the previous value."""
    conn.execute(
        """
        INSERT INTO google_health_sync_state
            (data_type, last_synced_date, last_synced_at, last_status, last_error)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (data_type) DO UPDATE SET
            last_synced_date = COALESCE(excluded.last_synced_date, google_health_sync_state.last_synced_date),
            last_synced_at = COALESCE(excluded.last_synced_at, google_health_sync_state.last_synced_at),
            last_status = excluded.last_status,
            last_error = excluded.last_error
        """,
        (data_type, last_synced_date, last_synced_at, last_status, last_error),
    )
    _done(conn, commit)


# --- Slice 9: daily VO2 max (``daily-vo2-max`` / ``DailyVO2Max``) ---------------------------

VALID_CARDIO_FITNESS_LEVELS = frozenset({"POOR", "FAIR", "AVERAGE", "GOOD", "VERY_GOOD", "EXCELLENT"})


def _finite_float(value: Any) -> float | None:
    """Finite non-bool number (or numeric string) as ``float``, else ``None``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _vo2_date(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    try:
        return date(int(value["year"]), int(value["month"]), int(value["day"])).isoformat()
    except (KeyError, TypeError, ValueError):
        return None


def parse_daily_vo2_max(
    points: Sequence[dict[str, Any]],
) -> dict[str, tuple[float, str | None, bool | None, float | None]]:
    """``date_iso -> (vo2_max, cardio_fitness_level, estimated, vo2_max_covariance)``.

    Skips points with a missing/invalid date or a ``vo2Max`` outside ``(0, 100]`` (proto3
    zero defaults are never stored as real readings).
    """
    out: dict[str, tuple[float, str | None, bool | None, float | None]] = {}
    for item in points:
        if not isinstance(item, dict):
            continue
        payload = item.get("dailyVo2Max")
        if not isinstance(payload, dict):
            payload = item.get("dailyVO2Max")
        if not isinstance(payload, dict):
            continue
        day = _vo2_date(payload.get("date"))
        if day is None:
            continue
        vo2 = _finite_float(payload.get("vo2Max"))
        if vo2 is None or not 0.0 < vo2 <= 100.0:
            continue
        raw_level = payload.get("cardioFitnessLevel")
        level = raw_level.strip().upper() if isinstance(raw_level, str) else None
        if level not in VALID_CARDIO_FITNESS_LEVELS:
            level = None
        raw_estimated = payload.get("estimated")
        estimated = raw_estimated if isinstance(raw_estimated, bool) else None
        covariance = _finite_float(payload.get("vo2MaxCovariance"))
        if covariance is not None and covariance < 0.0:
            covariance = None
        out[day] = (vo2, level, estimated, covariance)
    return out


def upsert_daily_vo2_max(
    conn: sqlite3.Connection,
    day: DateLike,
    vo2_max: float,
    cardio_fitness_level: str | None = None,
    estimated: bool | None = None,
    vo2_max_covariance: float | None = None,
    *,
    commit: bool = True,
) -> None:
    conn.execute(
        """
        INSERT INTO daily_vo2_max (date, vo2_max, cardio_fitness_level, estimated, vo2_max_covariance)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (date) DO UPDATE SET
            vo2_max = excluded.vo2_max,
            cardio_fitness_level = excluded.cardio_fitness_level,
            estimated = excluded.estimated,
            vo2_max_covariance = excluded.vo2_max_covariance
        """,
        (
            _iso(day),
            vo2_max,
            cardio_fitness_level,
            None if estimated is None else int(bool(estimated)),
            vo2_max_covariance,
        ),
    )
    _done(conn, commit)
