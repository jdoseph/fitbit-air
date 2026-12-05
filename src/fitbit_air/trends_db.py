"""Slice 9 SQLite layer: bulk window reads, per-day metric evaluation, VO2 max & report cache.

Per-day scores reuse the exact existing pure scorers (``scoring.score_sleep``,
``scoring.score_strain``, ``scoring.score_recovery``, ``scoring.daily_trimp``,
``sleep_detail.score_sleep_need_and_debt`` and ``sleep_detail.score_readiness``) with the
same inputs as ``GET /today`` / ``GET /readiness``, so values match those routes exactly.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import date, timedelta

from fitbit_air import db, scoring
from fitbit_air.models import SleepRecord, UserProfile, WorkoutRecord
from fitbit_air.sleep_detail import SleepNightInput, score_readiness, score_sleep_need_and_debt
from fitbit_air.trends_models import ReportSummaryRecord, Vo2MaxRecord

DateLike = date | str

TRACKED_TABLES = ("daily_sleep", "daily_rhr", "daily_hrv", "daily_activity", "workouts")
LOOKBACK_DAYS = db.RECOVERY_BASELINE_DAYS  # recovery baseline [D-30d, D-1d]
SLEEP_DEBT_WINDOW_DAYS = 7  # readiness sleep-debt window [D-6d, D]


def _iso(d: DateLike) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


def _days(start_date: date, end_date: date) -> Iterable[date]:
    for i in range((end_date - start_date).days + 1):
        yield start_date + timedelta(days=i)


# --- Bulk window reads (inclusive bounds) ------------------------------------------------------


def get_tracked_dates(conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike) -> set[date]:
    """Dates with at least one row in any of sleep / RHR / HRV / activity / workouts."""
    union = " UNION ".join(f"SELECT date FROM {t} WHERE date BETWEEN ? AND ?" for t in TRACKED_TABLES)
    params = (_iso(start_date), _iso(end_date)) * len(TRACKED_TABLES)
    return {date.fromisoformat(r[0]) for r in conn.execute(union, params).fetchall()}


def get_sleep_by_date(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> dict[date, SleepRecord]:
    rows = conn.execute(
        "SELECT date, time_in_bed_min, time_asleep_min, sleep_need_min FROM daily_sleep "
        "WHERE date BETWEEN ? AND ? ORDER BY date",
        (_iso(start_date), _iso(end_date)),
    ).fetchall()
    return {
        date.fromisoformat(r[0]): SleepRecord(
            date=r[0], time_in_bed_min=r[1], time_asleep_min=r[2], sleep_need_min=r[3]
        )
        for r in rows
    }


def _float_by_date(
    conn: sqlite3.Connection, table: str, column: str, start_date: DateLike, end_date: DateLike
) -> dict[date, float]:
    rows = conn.execute(
        f"SELECT date, {column} FROM {table} WHERE date BETWEEN ? AND ? ORDER BY date",
        (_iso(start_date), _iso(end_date)),
    ).fetchall()
    return {date.fromisoformat(r[0]): float(r[1]) for r in rows if r[1] is not None}


def get_rhr_by_date(conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike) -> dict[date, float]:
    return _float_by_date(conn, "daily_rhr", "rhr_bpm", start_date, end_date)


def get_hrv_by_date(conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike) -> dict[date, float]:
    return _float_by_date(conn, "daily_hrv", "rmssd_ms", start_date, end_date)


def get_activity_by_date(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> dict[date, tuple[int | None, int | None]]:
    """``date -> (steps, azm_total)`` from ``daily_activity`` (either may be ``None``)."""
    rows = conn.execute(
        "SELECT date, steps, azm_total FROM daily_activity WHERE date BETWEEN ? AND ? ORDER BY date",
        (_iso(start_date), _iso(end_date)),
    ).fetchall()
    return {
        date.fromisoformat(r[0]): (
            None if r[1] is None else int(r[1]),
            None if r[2] is None else int(r[2]),
        )
        for r in rows
    }


def get_workouts_by_date(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> dict[date, list[WorkoutRecord]]:
    out: dict[date, list[WorkoutRecord]] = {}
    for w in db.get_workouts_window(conn, start_date, end_date):
        out.setdefault(date.fromisoformat(w.date), []).append(w)
    return out


_VO2_COLS = "date, vo2_max, cardio_fitness_level, estimated, vo2_max_covariance"


def _vo2(row: sqlite3.Row | tuple) -> Vo2MaxRecord:
    return Vo2MaxRecord(
        date=row[0],
        vo2_max=float(row[1]),
        cardio_fitness_level=row[2],
        estimated=None if row[3] is None else bool(row[3]),
        vo2_max_covariance=None if row[4] is None else float(row[4]),
    )


def get_vo2_max_by_date(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> dict[date, Vo2MaxRecord]:
    rows = conn.execute(
        f"SELECT {_VO2_COLS} FROM daily_vo2_max WHERE date BETWEEN ? AND ? ORDER BY date",
        (_iso(start_date), _iso(end_date)),
    ).fetchall()
    return {date.fromisoformat(r[0]): _vo2(r) for r in rows}


def get_latest_vo2_max_in_range(
    conn: sqlite3.Connection, start_date: DateLike, end_date: DateLike
) -> Vo2MaxRecord | None:
    row = conn.execute(
        f"SELECT {_VO2_COLS} FROM daily_vo2_max WHERE date BETWEEN ? AND ? ORDER BY date DESC LIMIT 1",
        (_iso(start_date), _iso(end_date)),
    ).fetchone()
    return None if row is None else _vo2(row)


# --- Per-day metric evaluation ------------------------------------------------------------------


class _DailyContext:
    """Bulk-fetches ``[start - 30d, end]`` once and evaluates per-day metrics with memoization."""

    def __init__(self, conn: sqlite3.Connection, start_date: date, end_date: date) -> None:
        lo = start_date - timedelta(days=LOOKBACK_DAYS)
        self.profile: UserProfile = db.get_user_profile(conn)
        self.tracked = get_tracked_dates(conn, start_date, end_date)
        self.sleep = get_sleep_by_date(conn, lo, end_date)
        self.rhr = get_rhr_by_date(conn, lo, end_date)
        self.hrv = get_hrv_by_date(conn, lo, end_date)
        self.workouts = get_workouts_by_date(conn, start_date, end_date)
        self._sleep_results: dict[date, scoring.SleepScoreResult] = {}
        self._strain_results: dict[date, scoring.StrainResult] = {}
        self._recovery_results: dict[date, scoring.RecoveryResult] = {}

    @property
    def max_hr(self) -> float:
        return float(self.profile.max_hr_bpm)

    def rhr_for_load(self, d: date) -> float:
        return self.rhr.get(d, self.profile.default_rhr_bpm)

    # -- raw scorer results (identical inputs to api.compute_* / sleep_vitals_api) --

    def sleep_result(self, d: date) -> scoring.SleepScoreResult:
        if d not in self._sleep_results:
            rec = self.sleep.get(d)
            if rec is None:
                result = scoring.score_sleep(None, None)
            else:
                need = rec.sleep_need_min
                if need is None:
                    need = self.profile.default_sleep_need_min
                result = scoring.score_sleep(rec.time_in_bed_min, rec.time_asleep_min, need)
            self._sleep_results[d] = result
        return self._sleep_results[d]

    def strain_result(self, d: date) -> scoring.StrainResult:
        if d not in self._strain_results:
            self._strain_results[d] = scoring.score_strain(
                self.workouts.get(d, []), rhr_bpm=self.rhr_for_load(d), max_hr_bpm=self.max_hr
            )
        return self._strain_results[d]

    def recovery_result(self, d: date) -> scoring.RecoveryResult:
        if d not in self._recovery_results:
            base_start, base_end = db.recovery_baseline_bounds(d)
            window = list(_days(base_start, base_end))
            self._recovery_results[d] = scoring.score_recovery(
                hrv_today=self.hrv.get(d),
                rhr_today=self.rhr.get(d),
                sleep_score=self.sleep_result(d).value,
                hrv_baseline=[self.hrv[x] for x in window if x in self.hrv],
                rhr_baseline=[self.rhr[x] for x in window if x in self.rhr],
            )
        return self._recovery_results[d]

    # -- trend values (None when not "ok" / untracked) --

    def sleep_score(self, d: date) -> float | None:
        res = self.sleep_result(d)
        return float(res.value) if res.status == "ok" and res.value is not None else None

    def strain(self, d: date) -> float | None:
        if d not in self.tracked:
            return None
        res = self.strain_result(d)
        return float(res.value) if res.status == "ok" and res.value is not None else None

    def recovery(self, d: date) -> float | None:
        res = self.recovery_result(d)
        return float(res.value) if res.status == "ok" and res.value is not None else None

    def readiness(self, d: date) -> float | None:
        recovery = self.recovery_result(d)
        if recovery.status != "ok":
            return None
        nights = [
            SleepNightInput(rec.time_asleep_min, rec.sleep_need_min)
            for x in _days(d - timedelta(days=SLEEP_DEBT_WINDOW_DAYS - 1), d)
            if (rec := self.sleep.get(x)) is not None
        ]
        today_sleep = self.sleep.get(d)
        need = score_sleep_need_and_debt(
            nights,
            default_sleep_need_min=float(self.profile.default_sleep_need_min),
            today_sleep_need_min=None if today_sleep is None else today_sleep.sleep_need_min,
            today_strain=self.strain_result(d).value,
        )
        res = score_readiness(recovery, need.debt_min)
        return float(res.value) if res.status == "ok" and res.value is not None else None

    def sleep_duration(self, d: date) -> float | None:
        rec = self.sleep.get(d)
        return None if rec is None else round(rec.time_asleep_min / 60.0, 2)

    def hrv_value(self, d: date) -> float | None:
        return self.hrv.get(d)

    def rhr_value(self, d: date) -> float | None:
        return self.rhr.get(d)

    def workouts_count(self, d: date) -> float | None:
        if d not in self.tracked:
            return None
        return float(len(self.workouts.get(d, [])))

    def workouts_minutes(self, d: date) -> float | None:
        if d not in self.tracked:
            return None
        return round(sum((w.duration_min for w in self.workouts.get(d, [])), 0.0), 1)

    def daily_trimp(self, d: date) -> float | None:
        if d not in self.tracked:
            return None
        return scoring.daily_trimp(self.workouts.get(d, []), self.rhr_for_load(d), self.max_hr)


_CONTEXT_METRICS = {
    "recovery": _DailyContext.recovery,
    "readiness": _DailyContext.readiness,
    "strain": _DailyContext.strain,
    "sleep_score": _DailyContext.sleep_score,
    "sleep_duration": _DailyContext.sleep_duration,
    "hrv": _DailyContext.hrv_value,
    "rhr": _DailyContext.rhr_value,
    "workouts_count": _DailyContext.workouts_count,
    "workouts_minutes": _DailyContext.workouts_minutes,
}


def compute_daily_metric_series(
    conn: sqlite3.Connection, metric: str, start_date: date, end_date: date
) -> dict[date, float | None]:
    """``date -> value`` for every day in ``[start_date, end_date]`` (``None`` = no data)."""
    days = list(_days(start_date, end_date))
    if metric in ("azm", "steps"):
        activity = get_activity_by_date(conn, start_date, end_date)
        idx = 0 if metric == "steps" else 1
        out: dict[date, float | None] = {}
        for d in days:
            row = activity.get(d)
            raw = None if row is None else row[idx]
            out[d] = None if raw is None else float(raw)
        return out
    if metric == "vo2max":
        vo2 = get_vo2_max_by_date(conn, start_date, end_date)
        return {d: (vo2[d].vo2_max if d in vo2 else None) for d in days}
    fn = _CONTEXT_METRICS.get(metric)
    if fn is None:
        raise ValueError(f"unknown trend metric: {metric!r}")
    ctx = _DailyContext(conn, start_date, end_date)
    return {d: fn(ctx, d) for d in days}


def compute_all_daily_metric_series(
    conn: sqlite3.Connection, metrics: Iterable[str], start_date: date, end_date: date
) -> dict[str, dict[date, float | None]]:
    """Like :func:`compute_daily_metric_series` for several metrics sharing one bulk fetch."""
    days = list(_days(start_date, end_date))
    ctx: _DailyContext | None = None
    out: dict[str, dict[date, float | None]] = {}
    for metric in metrics:
        fn = _CONTEXT_METRICS.get(metric)
        if fn is None:
            out[metric] = compute_daily_metric_series(conn, metric, start_date, end_date)
            continue
        if ctx is None:
            ctx = _DailyContext(conn, start_date, end_date)
        out[metric] = {d: fn(ctx, d) for d in days}
    return out


def compute_daily_trimp_series(
    conn: sqlite3.Connection, start_date: date, end_date: date
) -> list[float | None]:
    """Raw daily Banister TRIMP oldest -> newest (``None`` on untracked days, ``0.0`` rest days)."""
    ctx = _DailyContext(conn, start_date, end_date)
    return [ctx.daily_trimp(d) for d in _days(start_date, end_date)]


# --- report_summaries cache ----------------------------------------------------------------------

_SUMMARY_COLS = "period_type, period_start, period_end, summary_text, model, created_at"


def get_report_summary(
    conn: sqlite3.Connection, period_type: str, period_start: DateLike, period_end: DateLike
) -> ReportSummaryRecord | None:
    row = conn.execute(
        f"SELECT {_SUMMARY_COLS} FROM report_summaries "
        "WHERE period_type = ? AND period_start = ? AND period_end = ?",
        (period_type, _iso(period_start), _iso(period_end)),
    ).fetchone()
    return None if row is None else ReportSummaryRecord(*tuple(row))


def upsert_report_summary(
    conn: sqlite3.Connection,
    period_type: str,
    period_start: DateLike,
    period_end: DateLike,
    summary_text: str,
    model: str,
    created_at: str,
    *,
    commit: bool = True,
) -> ReportSummaryRecord:
    conn.execute(
        f"INSERT INTO report_summaries ({_SUMMARY_COLS}) VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (period_type, period_start, period_end) DO UPDATE SET "
        "summary_text = excluded.summary_text, model = excluded.model, created_at = excluded.created_at",
        (period_type, _iso(period_start), _iso(period_end), summary_text, model, created_at),
    )
    if commit:
        conn.commit()
    return ReportSummaryRecord(
        period_type=period_type,
        period_start=_iso(period_start),
        period_end=_iso(period_end),
        summary_text=summary_text,
        model=model,
        created_at=created_at,
    )
