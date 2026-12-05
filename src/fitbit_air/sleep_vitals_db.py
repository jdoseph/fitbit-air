"""SQLite repository for Slice 5 sleep stages & nightly vitals (``db.py`` stays untouched)."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from fitbit_air.models import SleepRecord
from fitbit_air.sleep_vitals_models import (
    RespiratoryRateRecord,
    SkinTempRecord,
    SleepStagesRecord,
    Spo2Record,
)
from fitbit_air.timeutil import APP_TZ, format_utc_iso

DateLike = date | str

SLEEP_VITALS_TABLES = ("sleep_stages", "daily_respiratory_rate", "daily_spo2", "daily_skin_temp")
VITALS_BASELINE_DAYS = 30
SLEEP_WINDOW_DAYS = 7


def _iso(d: DateLike) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


def vitals_baseline_bounds(target: date) -> tuple[date, date]:
    """Inclusive ``[D - 30d, D - 1d]`` (strictly excludes ``target``)."""
    return target - timedelta(days=VITALS_BASELINE_DAYS), target - timedelta(days=1)


def sleep_window_bounds(target: date) -> tuple[date, date]:
    """Inclusive ``[D - 6d, D]`` (7 calendar days ending on ``target``)."""
    return target - timedelta(days=SLEEP_WINDOW_DAYS - 1), target


# --- Upserts ----------------------------------------------------------------------------


def upsert_sleep_stages(
    conn: sqlite3.Connection,
    day: DateLike,
    *,
    awake_min: int,
    light_min: int,
    deep_min: int,
    rem_min: int,
    external_id: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    to_fall_asleep_min: int | None = None,
    after_wake_up_min: int | None = None,
    commit: bool = True,
) -> None:
    conn.execute(
        """
        INSERT INTO sleep_stages (
            date, external_id, start_time, end_time, awake_min, light_min, deep_min, rem_min,
            to_fall_asleep_min, after_wake_up_min
        )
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
    if commit:
        conn.commit()


def upsert_respiratory_rate(
    conn: sqlite3.Connection, day: DateLike, breaths_per_min: float, *, commit: bool = True
) -> None:
    conn.execute(
        "INSERT INTO daily_respiratory_rate (date, breaths_per_min) VALUES (?, ?) "
        "ON CONFLICT (date) DO UPDATE SET breaths_per_min = excluded.breaths_per_min",
        (_iso(day), breaths_per_min),
    )
    if commit:
        conn.commit()


def upsert_spo2(
    conn: sqlite3.Connection,
    day: DateLike,
    avg_pct: float,
    *,
    lower_bound_pct: float | None = None,
    upper_bound_pct: float | None = None,
    stddev_pct: float | None = None,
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
    if commit:
        conn.commit()


def upsert_skin_temp(
    conn: sqlite3.Connection,
    day: DateLike,
    nightly_c: float,
    *,
    baseline_c: float | None = None,
    delta_c: float | None = None,
    relative_stddev_30d: float | None = None,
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
    if commit:
        conn.commit()


def clear_sleep_vitals_tables(conn: sqlite3.Connection, *, commit: bool = True) -> None:
    for table in SLEEP_VITALS_TABLES:
        conn.execute(f"DELETE FROM {table}")
    if commit:
        conn.commit()


# --- Point reads ------------------------------------------------------------------------------

_STAGES_COLS = (
    "date, external_id, start_time, end_time, awake_min, light_min, deep_min, rem_min, "
    "to_fall_asleep_min, after_wake_up_min"
)


def _stages(row: sqlite3.Row | tuple) -> SleepStagesRecord:
    return SleepStagesRecord(*tuple(row))


def get_sleep_stages(conn: sqlite3.Connection, day: DateLike) -> SleepStagesRecord | None:
    row = conn.execute(
        f"SELECT {_STAGES_COLS} FROM sleep_stages WHERE date = ?", (_iso(day),)
    ).fetchone()
    return None if row is None else _stages(row)


def get_respiratory_rate(conn: sqlite3.Connection, day: DateLike) -> RespiratoryRateRecord | None:
    row = conn.execute(
        "SELECT date, breaths_per_min FROM daily_respiratory_rate WHERE date = ?", (_iso(day),)
    ).fetchone()
    return None if row is None else RespiratoryRateRecord(row[0], float(row[1]))


def get_spo2(conn: sqlite3.Connection, day: DateLike) -> Spo2Record | None:
    row = conn.execute(
        "SELECT date, avg_pct, lower_bound_pct, upper_bound_pct, stddev_pct "
        "FROM daily_spo2 WHERE date = ?",
        (_iso(day),),
    ).fetchone()
    return None if row is None else Spo2Record(*tuple(row))


def get_skin_temp(conn: sqlite3.Connection, day: DateLike) -> SkinTempRecord | None:
    row = conn.execute(
        "SELECT date, nightly_c, baseline_c, delta_c, relative_stddev_30d "
        "FROM daily_skin_temp WHERE date = ?",
        (_iso(day),),
    ).fetchone()
    return None if row is None else SkinTempRecord(*tuple(row))


def effective_skin_temp_delta(record: SkinTempRecord | None) -> float | None:
    """Nightly deviation: ``delta_c``, else ``nightly_c - baseline_c``, else ``None``."""
    if record is None:
        return None
    if record.delta_c is not None:
        return record.delta_c
    if record.baseline_c is not None:
        return record.nightly_c - record.baseline_c
    return None


# --- Window reads (inclusive, ordered oldest -> newest) ----------------------------------------


def get_sleep_window(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> list[SleepRecord]:
    rows = conn.execute(
        "SELECT date, time_in_bed_min, time_asleep_min, sleep_need_min FROM daily_sleep "
        "WHERE date BETWEEN ? AND ? ORDER BY date ASC",
        (_iso(start_date), _iso(end_date)),
    ).fetchall()
    return [SleepRecord(*tuple(r)) for r in rows]


def get_sleep_stages_window(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> list[SleepStagesRecord]:
    rows = conn.execute(
        f"SELECT {_STAGES_COLS} FROM sleep_stages WHERE date BETWEEN ? AND ? ORDER BY date ASC",
        (_iso(start_date), _iso(end_date)),
    ).fetchall()
    return [_stages(r) for r in rows]


def _float_window(conn: sqlite3.Connection, sql: str, start: DateLike, end: DateLike) -> list[float]:
    return [float(r[0]) for r in conn.execute(sql, (_iso(start), _iso(end))).fetchall()]


def get_respiratory_rate_window(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> list[float]:
    return _float_window(
        conn,
        "SELECT breaths_per_min FROM daily_respiratory_rate "
        "WHERE date BETWEEN ? AND ? ORDER BY date ASC",
        start_date,
        end_date,
    )


def get_spo2_window(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> list[float]:
    return _float_window(
        conn,
        "SELECT avg_pct FROM daily_spo2 WHERE date BETWEEN ? AND ? ORDER BY date ASC",
        start_date,
        end_date,
    )


def get_skin_temp_delta_window(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> list[float]:
    return _float_window(
        conn,
        """
        SELECT delta FROM (
            SELECT date, COALESCE(
                delta_c,
                CASE WHEN baseline_c IS NOT NULL THEN nightly_c - baseline_c ELSE NULL END
            ) AS delta
            FROM daily_skin_temp
            WHERE date BETWEEN ? AND ?
        )
        WHERE delta IS NOT NULL
        ORDER BY date ASC
        """,
        start_date,
        end_date,
    )


# --- Deterministic seed ---------------------------------------------------------------------------


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def seed_sleep_vitals(
    conn: sqlite3.Connection,
    seeded_nights: Sequence[tuple[date, int, int]],
    *,
    seed: int,
    commit: bool = True,
) -> None:
    """Populate stages + nightly vitals for ``(day, time_in_bed_min, time_asleep_min)`` nights.

    Uses an isolated ``random.Random(f"{seed}:sleep_vitals")`` so Slice 1 rows are never
    perturbed. ``seeded_nights`` is ordered oldest -> newest (offset ``0 .. days - 1``).
    """
    rng = random.Random(f"{seed}:sleep_vitals")
    days = len(seeded_nights)
    overrides = days >= 10

    for day, time_in_bed, time_asleep in seeded_nights:
        awake = time_in_bed - time_asleep
        deep = round(time_asleep * rng.uniform(0.15, 0.23))
        rem = round(time_asleep * rng.uniform(0.20, 0.27))
        light = time_asleep - deep - rem
        to_fall = min(awake, rng.randint(5, 20))
        after_wake = min(awake - to_fall, rng.randint(2, 12))
        wake_offset = round(_clamp(rng.gauss(405.0, 22.0), 345.0, 495.0))
        end_local = datetime(
            day.year, day.month, day.day, wake_offset // 60, wake_offset % 60, tzinfo=APP_TZ
        )
        end_utc = end_local.astimezone(UTC)
        start_utc = end_utc - timedelta(minutes=time_in_bed)
        upsert_sleep_stages(
            conn,
            day,
            awake_min=awake,
            light_min=light,
            deep_min=deep,
            rem_min=rem,
            external_id=f"seed-sleep-{day.isoformat()}",
            start_time=format_utc_iso(start_utc),
            end_time=format_utc_iso(end_utc),
            to_fall_asleep_min=to_fall,
            after_wake_up_min=after_wake,
            commit=False,
        )

    for offset, (day, _in_bed, _asleep) in enumerate(seeded_nights):
        # Respiratory rate (every night)
        breaths = round(_clamp(rng.gauss(14.8, 0.5), 13.0, 16.5), 1)
        if overrides and offset == days - 3:
            breaths = 17.8
        upsert_respiratory_rate(conn, day, breaths, commit=False)

        # SpO2 (some nights missing, as Google Health filters low-confidence nights)
        skip_spo2 = offset % 9 == 4
        if overrides:
            if offset == days - 2:
                skip_spo2 = True
            if offset in (days - 4, days - 6):
                skip_spo2 = False
        if not skip_spo2:
            avg = round(_clamp(rng.gauss(97.2, 0.5), 95.5, 99.0), 1)
            stddev = round(rng.uniform(0.4, 0.9), 2)
            lower = round(max(90.0, avg - 1.5), 1)
            upper = round(min(100.0, avg + 1.5), 1)
            if overrides and offset == days - 4:
                avg, lower, upper, stddev = 89.2, 87.5, 91.5, 1.1
            elif overrides and offset == days - 6:
                avg, lower, upper, stddev = 95.9, 94.0, 97.5, 0.7
            upsert_spo2(
                conn,
                day,
                avg,
                lower_bound_pct=lower,
                upper_bound_pct=upper,
                stddev_pct=stddev,
                commit=False,
            )

        # Skin temperature deviation (every night)
        baseline_c = 33.8
        delta = round(_clamp(rng.gauss(0.0, 0.18), -0.45, 0.45), 2)
        nightly = round(baseline_c + delta, 2)
        if overrides and offset == days - 1:
            delta, nightly = 0.52, 34.32
        upsert_skin_temp(
            conn,
            day,
            nightly,
            baseline_c=baseline_c,
            delta_c=delta,
            relative_stddev_30d=0.2,
            commit=False,
        )

    if commit:
        conn.commit()
